"""
CORE_AUTO - Fase 98: Policy commissione (RAMPA DI LANCIO per anzianità).

⚠️ NOTA DI COERENZA (2026-07-20): in questo file esiste anche un modello LEGACY "split
asimmetrico 2%/8%" (HOST_BPS/GUEST_BPS) mai cablato nel prodotto: il modello VIVO è
"0% ospite, tutto dedotto dall'host" (fase59). Le costanti 2%/8% restano solo per
compatibilità storica: NON descrivono il tariffario applicato.

STRATEGIA VINCENTE: batti i colossi (~15-20% tutto incluso) con ~10% a regime, e conquista
copertura SUBITO con una rampa temporale (land-grab), NON con un privilegio ordinale.
  - RAMPA DI LANCIO (`stato_scaglione`): la commissione marketplace dipende dai giorni passati
    da quando l'host ha messo ONLINE LA PRIMA CASA. Lo zero dei primi mesi e' solo per chi ha
    preso uno dei `LANCIO_POSTI_ZERO` posti della REGIONE APERTA dal fondatore; gli altri
    pagano per gli stessi giorni la tariffa d'avvio; poi la rampa e' uguale per tutti.
    Fail-safe: anzianità ignota → tariffa a regime, posto ignoto → tariffa d'avvio (non si
    regala lo zero per errore).
  - MODULO 4 (commissione asimmetrica): il 10% totale si ripartisce host 2% + ospite 8%.
    L'host trattiene poco (copre i costi carta, bassa barriera d'ingresso), l'ospite paga la
    guest service fee (stile Airbnb). CONSERVAZIONE ESATTA al centesimo: quanto incassiamo =
    host_fee + guest_fee; quanto paga l'ospite = prezzo + guest_fee; quanto prende l'host =
    prezzo - host_fee. Niente float, solo centesimi interi (per-valuta, valuta-agnostico).
  - LEGACY (`commissione_bps_per_host`): la vecchia regola ordinale "primi 1000" è mantenuta
    per compatibilità ma NEUTRA (default = 10% come il resto): la leva strategica è la rampa.

PURO (nessun I/O, nessuna dipendenza): tutto testabile. La % a regime è 10% sia piatta sia
come split (`ripartisci_host_guest`, host_bps+guest_bps=1000). Nessuna regola fiscale qui.
"""
from __future__ import annotations

from typing import Any, Dict, cast

# Parametri della strategia (configurabili dal chiamante; default = blindatura 15%).
SOGLIA_FONDATORI = 1000          # (legacy) soglia ordinale storica; la strategia ora e' a rampa temporale
BPS_FONDATORI = 1000             # 10% (nessuno sconto ordinale: la leva e' la rampa di lancio per anzianita')
BPS_DOPO = 1000                  # 10% a regime
HOST_BPS = 200                   # 2% trattenuto all'host
GUEST_BPS = 800                  # 8% aggiunto all'ospite  (2% + 8% = 10%)
# Tariffa PER FONTE (modello 0% ospite, commissione DEDOTTA dall'host):
BPS_DIRETTO = 500                # 5% sulle prenotazioni DIRETTE dell'host (no-loss: copre Stripe)
BPS_MARKETPLACE = 1000           # 10% a regime sulle prenotazioni portate da BookinVIP (vetrina/SEO)

# ----------------------------------------------------------------------------------
# LA TARIFFA TECNICA — il ripiego vive QUI, e in nessun altro posto del prodotto
# ----------------------------------------------------------------------------------
#  Fino al 2026-08-29 quattro file se lo scrivevano da soli, con TRE numeri diversi:
#  `main_casavip` e `fase185_testi_legali` dicevano uno, `fase89_jurisdiction_outreach`
#  (l'email che va agli host VERI) ne diceva uno piu' basso, `fase188_paga_struttura`
#  teneva ancora quello vecchio, misurato SOTTO COSTO il 2026-08-09.
#  ⛔ Non era teoria: `collaudi/audit/16_ambiente_vps.md` ha misurato il 2026-08-25 che in
#  produzione la variabile d'ambiente NON e' impostata. Quindi valeva il ripiego, e
#  l'email prometteva una cifra che la cassa non pratica.
#  🔑 Il ripiego e' il posto dove un numero muore in silenzio: se la variabile c'e',
#  nessuno lo esegue mai -- e nessuno si accorge che e' sbagliato finche' la variabile
#  sparisce, cioe' esattamente quando conta.
#  Guardie: `test_LA_TARIFFA_TECNICA_NON_HA_RIPIEGHI_SPARSI` e le tre sorelle in
#  `test_fase59_costo_pagamento.py`. Diventano rosse se qualcuno ne riscrive uno da
#  un'altra parte.
PAGAMENTO_BPS_DEFAULT = 500         # copre il caso peggiore della carta, non la media
PAGAMENTO_BPS_ESTERA_DEFAULT = 700  # il caso peggiore PIU' la conversione del gateway
PAGAMENTO_FISSO_CENTS_DEFAULT = 25  # quota fissa che il gateway prende a OGNI transazione


def tariffa_tecnica_bps(valuta_estera: Any = False) -> int:
    """La tariffa tecnica in bps: dall'ambiente se c'e', altrimenti l'UNICO ripiego.

    ⛔ Nessun chiamante deve rileggersi la variabile d'ambiente per conto suo: e' cosi'
    che sono nati i tre numeri diversi. Chi la vuole, chiama questa."""
    import os
    nome = "PAGAMENTO_BPS_ESTERA" if valuta_estera else "PAGAMENTO_BPS"
    ripiego = PAGAMENTO_BPS_ESTERA_DEFAULT if valuta_estera else PAGAMENTO_BPS_DEFAULT
    return _intero_bps_env(os.environ.get(nome), ripiego)


def tariffa_tecnica_fisso_cents() -> int:
    """La quota fissa per transazione in centesimi, dalla stessa unica fonte."""
    import os
    return _intero_bps_env(os.environ.get("PAGAMENTO_FISSO_CENTS"),
                           PAGAMENTO_FISSO_CENTS_DEFAULT)


def _intero_bps_env(grezzo: Any, ripiego: int) -> int:
    """Un valore d'ambiente illeggibile NON diventa zero: torna il ripiego.

    Zero sarebbe il guasto peggiore possibile -- tariffa a zero vuol dire incassare
    sotto costo su ogni pagamento -- e arriverebbe in silenzio da una variabile scritta
    male sul server."""
    if grezzo is None:
        return ripiego
    try:
        v = int(str(grezzo).strip())
    except (TypeError, ValueError):
        return ripiego
    return v if v >= 0 else ripiego


def _intero(v: Any, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def commissione_bps_per_host(numero_host: Any, *, bps_fondatori: int = BPS_FONDATORI,
                             soglia: int = SOGLIA_FONDATORI,
                             bps_dopo: int = BPS_DOPO) -> int:
    """(LEGACY, ordinale) bps della commissione per un host dato il suo ORDINALE (1-based).
    Mantenuta per compatibilità: con i default a 10% NON concede alcuno sconto ordinale.
    La leva strategica attuale è la rampa temporale (`commissione_bps_lancio`)."""
    n = _intero(numero_host, 0)
    bf = max(0, min(10000, _intero(bps_fondatori, BPS_FONDATORI)))
    bd = max(0, min(10000, _intero(bps_dopo, BPS_DOPO)))
    s = max(0, _intero(soglia, SOGLIA_FONDATORI))
    if n < 1:
        return bd
    return bf if n <= s else bd


def commissione_bps_fonte(fonte: Any, numero_host: Any = 0, *,
                          bps_diretto: int = BPS_DIRETTO,
                          bps_marketplace: int = BPS_MARKETPLACE,
                          soglia: int = SOGLIA_FONDATORI) -> int:
    """bps secondo la FONTE della prenotazione (modello 0% ospite):
    'diretto' (cliente dell'host) → 5% (copre solo i costi di pagamento, no-loss);
    altro/'marketplace' (cliente portato da BookinVIP) → 10% a regime (o rampa lancio)."""
    if str(fonte).lower() == "diretto":
        return max(0, min(10000, _intero(bps_diretto, BPS_DIRETTO)))
    bm = max(0, min(10000, _intero(bps_marketplace, BPS_MARKETPLACE)))
    return commissione_bps_per_host(numero_host, bps_fondatori=bm, bps_dopo=bm, soglia=soglia)


# --- RAMPA DI LANCIO (land-grab): riempire SUBITO la copertura host globale ---
LANCIO_GIORNI_GRATIS = 90        # primi ~3 mesi: zero a chi ha un posto, la tariffa d'avvio agli altri
LANCIO_BPS_FASE1 = 800           # poi 8%
LANCIO_GIORNI_FASE1 = 365        # fino a 1 anno di anzianità
LANCIO_BPS_REGIME = 1000         # oltre: 10% a regime (sempre < 15,5% dei colossi)
LANCIO_POSTI_ZERO = 20           # quanti host per regione hanno lo zero nei primi mesi (voce 322)
LANCIO_BPS_AVVIO = 300           # chi non ha il posto paga questa, per gli stessi giorni

# Regione di ogni provincia: le tre cifre che nel CIN vengono subito dopo «IT».
# Fonte: ISTAT, «Codici statistici delle unita' amministrative territoriali» (elenco dei comuni
# letto il 29/12/2026), coi codici storici di province e citta' metropolitane. La Sardegna ha
# cambiato TUTTI i codici dal 1/1/2026: ci sono i vecchi (i CIN gia' rilasciati) e i nuovi.
_PROVINCE_ISTAT: Dict[str, str] = {
    "Piemonte": "001 002 003 004 005 006 096 103",
    "Valle d'Aosta": "007",
    "Liguria": "008 009 010 011",
    "Lombardia": "012 013 014 015 016 017 018 019 020 097 098 108",
    "Trentino-Alto Adige": "021 022",
    "Veneto": "023 024 025 026 027 028 029",
    "Friuli-Venezia Giulia": "030 031 032 093",
    "Emilia-Romagna": "033 034 035 036 037 038 039 040 099",
    "Marche": "041 042 043 044 109",
    "Toscana": "045 046 047 048 049 050 051 052 053 100",
    "Umbria": "054 055",
    "Lazio": "056 057 058 059 060",
    "Campania": "061 062 063 064 065",
    "Abruzzo": "066 067 068 069",
    "Molise": "070 094",
    "Puglia": "071 072 073 074 075 110",
    "Basilicata": "076 077",
    "Calabria": "078 079 080 101 102",
    "Sicilia": "081 082 083 084 085 086 087 088 089",
    "Sardegna": "090 091 092 095 104 105 106 107 111 "
                "112 113 114 115 116 117 118 119",
}
REGIONI = tuple(_PROVINCE_ISTAT)
_REGIONE_DI = {codice: regione for regione, codici in _PROVINCE_ISTAT.items()
               for codice in codici.split()}


def regione_da_cin(cin: Any) -> str:
    """Regione della casa, letta dal suo CIN. '' se il CIN manca, non e' italiano o la
    provincia non e' in tabella: allora niente zero (mai regalarlo per errore)."""
    if not isinstance(cin, str):
        return ""
    c = cin.strip().upper()
    return _REGIONE_DI.get(c[2:5], "") if c.startswith("IT") else ""


def commissione_bps_lancio(giorni_da_registrazione: Any, *,
                           giorni_gratis: int = LANCIO_GIORNI_GRATIS,
                           bps_fase1: int = LANCIO_BPS_FASE1,
                           giorni_fase1: int = LANCIO_GIORNI_FASE1,
                           bps_regime: int = LANCIO_BPS_REGIME) -> int:
    """(LEGACY: la usano solo le prove; chi addebita e chi mostra passa da `stato_scaglione`,
    che sa anche a chi spetta lo zero.) Commissione a RAMPA per anzianità dell'host:
    0% i primi ~3 mesi → 8% fino a 1 anno → 10% a regime. Fail-safe: giorni ignoti/non validi
    → tariffa a regime (non si regala lo 0% per errore)."""
    g = giorni_da_registrazione if isinstance(giorni_da_registrazione, int) and \
        not isinstance(giorni_da_registrazione, bool) and giorni_da_registrazione >= 0 else 10**9
    gg = max(0, _intero(giorni_gratis, LANCIO_GIORNI_GRATIS))
    gf = max(gg, _intero(giorni_fase1, LANCIO_GIORNI_FASE1))
    b1 = max(0, min(10000, _intero(bps_fase1, LANCIO_BPS_FASE1)))
    br = max(0, min(10000, _intero(bps_regime, LANCIO_BPS_REGIME)))
    if g < gg:
        return 0
    if g < gf:
        return b1
    return br


def stato_scaglione(giorni_online: Any, *, promo_attiva: bool = True,
                    posto_zero: bool = False,
                    bps_regime_config: Any = LANCIO_BPS_REGIME,
                    bps_diretto: int = BPS_DIRETTO,
                    giorni_gratis: int = LANCIO_GIORNI_GRATIS,
                    giorni_fase1: int = LANCIO_GIORNI_FASE1) -> Dict[str, Any]:
    """FONTE UNICA della fotografia commissionale di un host (2026-07-21).

    Nasce per un motivo preciso: la stessa rampa era calcolata in DUE punti (il motore che
    ADDEBITA in fase81 e la vetrina che MOSTRA in fase83) con parametri diversi -> potevano
    divergere in silenzio (il motore al 15% configurato, la pagina ferma al 10%). Da qui in
    poi entrambi passano di qua, quindi la divergenza e' impossibile per costruzione.

    `giorni_online`: giorni da quando l'host ha messo online la prima casa. `posto_zero`: ha
    uno dei posti a zero della regione aperta (li assegna `fase88.prima_casa_online`).

    Ritorna: scaglione attivo (bps + etichetta), giorni mancanti al prossimo scatto, quale
    sara' la tariffa dopo, e la tariffa del canale DIRETTO (che la rampa non tocca mai).
    Fail-safe: anzianita' ignota/non valida -> regime; posto non detto -> tariffa d'avvio.
    NB: `bps_fase1` viene clampato al regime -> la rampa non supera mai la tariffa a regime.
    """
    regime = max(0, min(10000, _intero(bps_regime_config, LANCIO_BPS_REGIME)))
    fase1 = min(LANCIO_BPS_FASE1, regime)
    gg = max(0, _intero(giorni_gratis, LANCIO_GIORNI_GRATIS))
    gf = max(gg, _intero(giorni_fase1, LANCIO_GIORNI_FASE1))
    valido = isinstance(giorni_online, int) \
        and not isinstance(giorni_online, bool) and giorni_online >= 0
    g = giorni_online if valido else None
    if not promo_attiva:
        return {"bps": regime, "scaglione": "regime", "promo_attiva": False,
                "giorni_anzianita": g, "giorni_al_prossimo": None, "prossimo_bps": None,
                "bps_diretto": max(0, min(10000, _intero(bps_diretto, BPS_DIRETTO))),
                "anzianita_nota": valido}
    if not valido:                      # anzianita' sconosciuta -> regime, nessuna promessa
        return {"bps": regime, "scaglione": "regime", "promo_attiva": True,
                "giorni_anzianita": None, "giorni_al_prossimo": None, "prossimo_bps": None,
                "bps_diretto": max(0, min(10000, _intero(bps_diretto, BPS_DIRETTO))),
                "anzianita_nota": False}
    # cast: qui g e' un intero, lo garantisce `valido` qui sopra (mypy non lega due nomi
    # diversi). Nessun controllo a tempo di esecuzione -- serve solo a mypy (esame_mypy, 22/11)
    g = cast(int, g)
    if g < gg and posto_zero is True:
        scaglione, bps, al_prossimo, prossimo = "promo", 0, gg - g, fase1
    elif g < gg:
        scaglione, bps, al_prossimo, prossimo = ("avvio", min(LANCIO_BPS_AVVIO, regime),
                                                 gg - g, fase1)
    elif g < gf:
        scaglione, bps, al_prossimo, prossimo = "fase1", fase1, gf - g, regime
    else:
        scaglione, bps, al_prossimo, prossimo = "regime", regime, None, None
    return {"bps": bps, "scaglione": scaglione, "promo_attiva": True,
            "giorni_anzianita": g, "giorni_al_prossimo": al_prossimo,
            "prossimo_bps": prossimo,
            "bps_diretto": max(0, min(10000, _intero(bps_diretto, BPS_DIRETTO))),
            "anzianita_nota": True}


def e_fondatore(numero_host: Any, *, soglia: int = SOGLIA_FONDATORI) -> bool:
    n = _intero(numero_host, 0)
    return 1 <= n <= max(0, _intero(soglia, SOGLIA_FONDATORI))


def commissione_cents(prezzo_cents: Any, bps: Any) -> int:
    """Commissione in centesimi interi da prezzo (cents) e bps. Floor, mai negativa."""
    p = max(0, _intero(prezzo_cents, 0))
    b = max(0, min(10000, _intero(bps, 0)))
    return p * b // 10000


def ripartisci_host_guest(prezzo_cents: Any, *, host_bps: int = HOST_BPS,
                          guest_bps: int = GUEST_BPS) -> Dict[str, int]:
    """MODULO 4. Ripartisce il 10% in host_bps (trattenuto) + guest_bps (aggiunto).
    Tutto in centesimi interi; conservazione esatta:
        totale_ospite = prezzo + guest_fee   (quanto paga l'ospite)
        netto_host    = prezzo - host_fee     (quanto incassa l'host)
        nostra_commissione = host_fee + guest_fee = totale_ospite - netto_host
    """
    p = max(0, _intero(prezzo_cents, 0))
    fee_host = commissione_cents(p, host_bps)
    fee_guest = commissione_cents(p, guest_bps)
    return {
        "prezzo": p,
        "host_fee": fee_host,                 # 2% trattenuto all'host
        "guest_fee": fee_guest,               # 8% pagato dall'ospite
        "nostra_commissione": fee_host + fee_guest,   # il nostro 10% totale
        "netto_host": p - fee_host,           # l'host incassa
        "totale_ospite": p + fee_guest,       # l'ospite paga
    }


def fattura_startup_cents(prezzo_cents: Any, *, host_bps: int = HOST_BPS,
                          guest_bps: int = GUEST_BPS) -> int:
    """MODULO 3 (tutela forfettario): SOLO la nostra commissione è fatturato della startup
    (intermediario puro). NON il lordo. Serve a calcolare il consumo della soglia 85k:
    GMV_max ≈ 85k / (10%) ≈ €850k. Il 90% non transita come nostro ricavo."""
    r = ripartisci_host_guest(prezzo_cents, host_bps=host_bps, guest_bps=guest_bps)
    return r["nostra_commissione"]
