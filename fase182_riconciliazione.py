"""FASE 182 — RICONCILIAZIONE STRIPE (l'ultimo fantasma del pre-mortem: "re-sync").

L'Audit Console (fase181) controlla UNA prenotazione contro Stripe; questa controlla
TUTTO IL PERIODO: ogni sessione PAGATA che Stripe conosce contro ogni 'incasso' del
giornale immutabile (match per metadata[riferimento], che fase85 mette in ogni
sessione), al centesimo e per valuta. In più confronta i TOTALI del periodo
(charge/refund/transfer di Stripe vs incasso/rimborso/payout del giornale).

Segnala i FANTASMI:
  - solo_stripe:    Stripe ha incassato e il giornale non lo sa (webhook perso!);
  - solo_giornale:  il giornale dice incassato ma Stripe non ha la sessione pagata;
  - importo_diverso: stessa prenotazione, cifre diverse (al centesimo).

READ-ONLY totale (mai una scrittura, né da noi né su Stripe). GATED dalla chiave.
`fetch` iniettabile per i test; paginazione con tetto anti-runaway — e se il tetto scatta
il report lo DICHIARA (`parziale`): un giro incompleto non e' un giro.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("core_auto.riconciliazione")

_MAX_PAGINE = 20          # 20 x 100 = 2000 record per giro: tetto anti-runaway onesto


def _fetch_reale(percorso: str, params: Dict[str, Any], chiave: str) -> Dict[str, Any]:
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    import json as _j
    url = "https://api.stripe.com/v1/" + percorso
    if params:
        url += "?" + urlencode(params)
    req = Request(url, headers={"Authorization": "Bearer " + chiave})
    with urlopen(req, timeout=10) as r:
        return _j.loads(r.read().decode("utf-8"))


def _pagina(percorso: str, chiave: str, da_ts: int, fetch: Callable,
            extra: Optional[Dict[str, Any]] = None,
            tronchi: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Scarica TUTTE le pagine (tetto _MAX_PAGINE) di una lista Stripe dal ts dato.
    Se il tetto scatta il giro e' INCOMPLETO e il percorso finisce in `tronchi`: prima
    quel canale non esisteva, la parzialita' restava nei log e chi legge il report non
    poteva saperlo."""
    out: List[Dict[str, Any]] = []
    dopo = None
    for _ in range(_MAX_PAGINE):
        params: Dict[str, Any] = {"limit": 100, "created[gte]": int(da_ts)}
        if extra:
            params.update(extra)
        if dopo:
            params["starting_after"] = dopo
        blocco = fetch(percorso, params, chiave)
        dati = blocco.get("data") or []
        out.extend(dati)
        if not blocco.get("has_more") or not dati:
            return out
        dopo = dati[-1].get("id")
    logger.warning("riconciliazione: tetto pagine raggiunto su %s (%d record: "
                   "risultato PARZIALE, indicato nel report)", percorso, len(out))
    if tronchi is not None:
        tronchi.append(percorso)
    return out


def stripe_sessioni_pagate(chiave: str, da_ts: int, *, fetch: Any = None,
                           tronchi: Optional[List[str]] = None
                           ) -> List[Dict[str, Any]]:
    """Le checkout session PAGATE del periodo: [{riferimento, cents, valuta, id}].
    Le non pagate (link creati e abbandonati) NON sono incassi: filtrate.
    ⛔ IL BLOCCO SULLA CARTA (consegne 19): una sessione chiusa col pagamento solo AUTORIZZATO
    e' `unpaid` («i fondi non sono ancora disponibili»); quando noi lo INCASSIAMO a fine finestra
    il PaymentIntent diventa `succeeded`, e che la sessione passi a `paid` la documentazione non
    lo dice. Quindi si espande il pagamento e vale anche lui: incassato = incasso vero, ancora
    bloccato = non ancora (e nemmeno il giornale lo ha)."""
    f = fetch or _fetch_reale
    out = []
    for s in _pagina("checkout/sessions", chiave, da_ts, f,
                     extra={"expand[]": "data.payment_intent"}, tronchi=tronchi):
        pi = s.get("payment_intent")
        incassata_dopo = isinstance(pi, dict) and pi.get("status") == "succeeded"
        if s.get("payment_status") != "paid" and not incassata_dopo:
            continue
        rif = ((s.get("metadata") or {}).get("riferimento") or "").strip()
        out.append({"riferimento": rif, "cents": int(s.get("amount_total") or 0),
                    "valuta": str(s.get("currency") or "").upper(),
                    "id": s.get("id", ""),
                    # g2 (25/11): QUALE pagamento, per riconoscere un secondo pagamento
                    "pi": str((pi.get("id") if isinstance(pi, dict) else pi) or "")})
    return out


def stripe_somme_balance(chiave: str, da_ts: int, *, fetch: Any = None,
                         tronchi: Optional[List[str]] = None,
                         conversioni: Optional[Dict[str, int]] = None
                         ) -> Dict[str, Dict[str, int]]:
    """Somme delle balance transaction per categoria e valuta:
    {'charge': {'EUR': cents}, 'refund': {...}, 'transfer': {...}, 'dispute': {...}}.
    refund/transfer/dispute arrivano NEGATIVI da Stripe: qui in valore assoluto.
    DA5 (8/11): una riga con `exchange_rate` e' un importo convertito, non confrontabile con
    la moneta del giornale: non si somma, si conta in `conversioni` per categoria."""
    f = fetch or _fetch_reale
    out: Dict[str, Dict[str, int]] = {}
    for t in _pagina("balance_transactions", chiave, da_ts, f, tronchi=tronchi):
        cat = str(t.get("reporting_category") or t.get("type") or "")
        if t.get("exchange_rate") is not None and conversioni is not None:
            conversioni[cat] = conversioni.get(cat, 0) + 1
            continue
        val = str(t.get("currency") or "").upper()
        out.setdefault(cat, {})
        out[cat][val] = out[cat].get(val, 0) + abs(int(t.get("amount") or 0))
    return out


def riconcilia(fc: Any, chiave: str, *, giorni: int = 30, fetch: Any = None,
               ora: Any = None) -> Dict[str, Any]:
    """Il confronto del periodo. Ritorna il report col verdetto:
    ok = nessun fantasma e delta zero sui totali confrontabili.
    `parziale` dice se il tetto delle pagine ha fermato la lettura di Stripe: in quel caso
    il verdetto e' costruito su una parte sola, e i fantasmi possono essere inventati."""
    adesso = int((ora or time.time)())
    g = giorni if isinstance(giorni, int) and 0 < giorni <= 365 else 30
    da_ts = adesso - g * 86400
    tronchi: List[str] = []
    sessioni = stripe_sessioni_pagate(chiave, da_ts, fetch=fetch, tronchi=tronchi)
    conversioni: Dict[str, int] = {}
    balance = stripe_somme_balance(chiave, da_ts, fetch=fetch, tronchi=tronchi,
                                   conversioni=conversioni)
    incassi = fc.incassi_periodo(da_ts) if fc is not None else {}
    somme = fc.somme_periodo(da_ts) if fc is not None else {}
    # ── g2 (25/11, «autorizzato»): DUE pagamenti sullo stesso riferimento ────
    # Il confronto qui sotto guarda un incasso per riferimento: la seconda sessione pagata
    # passava in silenzio. Quelle che il giornale conosce (riga `secondo_pagamento` col SUO
    # pagamento, scritta dal webhook di fase83) non sono il soggiorno: escono dal confronto e
    # tornano nei totali, entrate e da rendere all'ospite. Ogni altra sessione in piu' e' un
    # fantasma: un pagamento che nessuna lista di lavoro conosce.
    per_rif: Dict[str, List[Dict[str, Any]]] = {}
    for s in sessioni:
        if s["riferimento"]:
            per_rif.setdefault(s["riferimento"], []).append(s)
    doppio: List[Dict[str, Any]] = []
    secondi_noti: List[Dict[str, Any]] = []
    noti = set()
    secondi_cents: Dict[str, int] = {}
    resi_noti: List[Dict[str, Any]] = []
    resi_cents: Dict[str, int] = {}
    for rif, gruppo in sorted(per_rif.items()):
        # anche con UNA sessione nel periodo: il primo pagamento puo' esserne fuori (la notte ne
        # guarda 2 giorni), e il secondo gia' in lista non e' un fantasma (silent-failure-hunter)
        try:
            movs = list(fc.movimenti(rif)) if fc is not None else []
        except Exception:
            # ISOLATA come `incassi_periodo`: nel dubbio nessun secondo pagamento e' noto, e il
            # doppione resta un fantasma (si grida)
            logger.warning("riconciliazione: secondi pagamenti illeggibili per %s", rif,
                           exc_info=True)
            movs = []
        registrati = {str(m.get("evento_id") or ""): m for m in movs
                      if m.get("tipo") == "secondo_pagamento"}
        for s in gruppo:
            m = registrati.get("secondo_pagamento:" + s["pi"]) if s["pi"] else None
            if m is not None:
                noti.add(s["id"])
                secondi_noti.append(s)
                val = str(m.get("valuta") or "").upper()
                secondi_cents[val] = secondi_cents.get(val, 0) + int(m.get("importo_cents") or 0)
        # g3-v2b (6/12, «autorizzato»): un pagamento su una prenotazione NON confermabile o
        # rifiutato dal lock della carta (fase83) ha nel giornale solo la riga «rimborso» col suo
        # evento, mai l'incasso: e' la sessione pagata di quella prenotazione, entrata e da rendere,
        # non un webhook perso (si gridava ogni notte). Una sessione per riga, fra quelle non gia'
        # note, per prenotazione e non per importo (code-review: l'anticipo o lo sconto la fanno
        # diversa dalla riga, e lo scarto deve restare nei totali dei rimborsi). Negli incassi va
        # l'importo di Stripe; la riga del rimborso e' gia' fra i rimborsi.
        # g3-v2b-v1 (6/12): anche il pagamento tardivo su stanza gia' presa (online o anticipo),
        # le altre due strade di fase83 che scrivono la riga senza l'incasso.
        resi = [m for m in movs if m.get("tipo") == "rimborso" and str(m.get("evento_id") or "")
                .startswith(("rimborso_non_confermabile:", "lock_carta:", "rimborso_tardivo:",
                             "rimborso_anticipo_tardivo:"))]
        liberi = [s for s in gruppo if s["id"] not in noti] if rif not in incassi else []
        for s in liberi[:len(resi)]:
            noti.add(s["id"])
            resi_noti.append(s)
            resi_cents[s["valuta"]] = resi_cents.get(s["valuta"], 0) + s["cents"]
        if len([s for s in gruppo if s["id"] not in noti]) > 1:
            doppio.append({"riferimento": rif, "sessioni": [s["id"] for s in gruppo],
                           "cents": [s["cents"] for s in gruppo], "valuta": gruppo[0]["valuta"],
                           "nota": "piu' sessioni pagate sulla stessa prenotazione"})
    # ── match per riferimento (al centesimo) ─────────────────────────────────
    solo_stripe: List[Dict[str, Any]] = []
    importo_diverso: List[Dict[str, Any]] = []
    visti = set()
    for s in sessioni:
        rif = s["riferimento"]
        if s["id"] in noti:
            continue
        if not rif:
            solo_stripe.append({**s, "nota": "sessione senza riferimento nei metadata"})
            continue
        visti.add(rif)
        nostro = incassi.get(rif)
        if nostro is None:
            solo_stripe.append(s)                    # Stripe incassato, giornale MUTO
        elif (nostro["cents"] != s["cents"]
              or nostro["valuta"].upper() != s["valuta"]):
            importo_diverso.append({"riferimento": rif, "stripe_cents": s["cents"],
                                    "giornale_cents": nostro["cents"],
                                    "valuta_stripe": s["valuta"],
                                    "valuta_giornale": nostro["valuta"]})
    solo_giornale = [{"riferimento": r, **v} for r, v in sorted(incassi.items())
                     if r not in visti]
    # ── totali per categoria e valuta ────────────────────────────────────────
    def _tot(cat_stripe: str, tipi_giornale: List[str],
             secondi: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
        s_tot = dict(balance.get(cat_stripe, {}))
        g_tot: Dict[str, int] = {}
        # i secondi pagamenti noti (g2) seguono la STESSA regola DA5 delle somme del giornale
        for fonte in [somme.get(t) or {} for t in tipi_giornale] + [secondi or {}]:
            for val, c in fonte.items():
                # DA5: moneta straniera che Stripe ha convertito: ogni prenotazione resta
                # confrontata al centesimo qui sopra, i totali non si possono confrontare
                if conversioni.get(cat_stripe) and val.upper() != "EUR" and val.upper() not in s_tot:
                    continue
                g_tot[val.upper()] = g_tot.get(val.upper(), 0) + int(c)
        valute = sorted(set(s_tot) | set(g_tot))
        return {"stripe": s_tot, "giornale": g_tot,
                "delta": {v: s_tot.get(v, 0) - g_tot.get(v, 0) for v in valute}}
    # C53-B1-4: una contestazione di carta toglie dal saldo importo E commissione, e il
    # giornale non ha righe che la raccontino: nel periodo e' sempre un delta da guardare.
    # g2: un secondo pagamento noto e' entrato (charge) ed e' dovuto all'ospite (refund), come
    # un rimborso deciso dalla cancellazione: finche' non torna, il delta dei rimborsi lo dice
    entrati = dict(secondi_cents)
    for val, c in resi_cents.items():
        entrati[val] = entrati.get(val, 0) + c
    # voce 316 (25/12): la penale di un «paga in struttura» e' un addebito senza pagina di
    # pagamento: non sta fra le sessioni, ma nei totali si'
    confronti = {"incassi": _tot("charge", ["incasso", "penale_struttura"], entrati),
                 "rimborsi": _tot("refund", ["rimborso"], secondi_cents),
                 "transfer": _tot("transfer", ["payout_host"]),
                 # (f) 13/12: un bonifico stornato torna nel saldo con la sua categoria
                 "storni_bonifici": _tot("transfer_reversal", ["bonifico_tornato"]),
                 "contestazioni": _tot("dispute", [])}
    fantasmi = len(solo_stripe) + len(solo_giornale) + len(importo_diverso) + len(doppio)
    ok = (fantasmi == 0
          and all(d == 0 for c in confronti.values() for d in c["delta"].values()))
    return {"ok": ok, "giorni": g, "da_ts": da_ts,
            # ⛔ Il tetto ferma SOLO il lato Stripe: il giornale si legge intero. Quindi un
            # giro troncato fa CRESCERE i fantasmi (le sessioni mai lette diventano
            # 'solo_giornale') e grida su prenotazioni sane. Chi legge deve saperlo dal
            # report, non dai log: un allarme falso si impara a ignorare (ferrea 10).
            "parziale": bool(tronchi),
            "troncati": sorted(set(tronchi)),
            "conversioni": conversioni,
            # il totale VERO dei fantasmi: gli elenchi qui sotto escono TAGLIATI, e chi
            # conta le righe rimaste (il registro del server, l'email del Guardiano)
            # sottostima il guaio senza avere modo di accorgersene (ferrea 9).
            "fantasmi": fantasmi,
            "sessioni_pagate": len(sessioni),
            "incassi_giornale": len(incassi),
            "solo_stripe": solo_stripe[:50],
            "solo_giornale": solo_giornale[:50],
            "importo_diverso": importo_diverso[:50],
            "doppio_pagamento": doppio[:50],
            "secondi_pagamenti_noti": secondi_noti[:50],
            "non_confermabili_noti": resi_noti[:50],
            "confronti": confronti}
