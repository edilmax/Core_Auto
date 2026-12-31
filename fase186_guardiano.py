"""
CORE_AUTO - Fase 186: IL GUARDIANO DEGLI STATI IMPOSSIBILI.

Nasce dall'audit del 2026-07-22, dove tre indagini indipendenti (doppio-addebito ·
riconciliazione con Stripe · integrita' fra i 21 archivi) hanno trovato che cio' che e'
costruito e' solido, ma mancava LA STESSA unica cosa: **nessun processo automatico
controlla gli stati che NON dovrebbero poter esistere, e nessuno grida quando li trova.**

Su un sistema di pagamenti "non dovrebbe poter succedere" succede: un messaggio di Stripe
si perde, il server muore a meta' di un'operazione, una cancellazione salta un invariante.
Il paracadute non e' prevedere ogni bug (impossibile) — e' accorgersi in fretta quando la
realta' e i nostri registri divergono.

COSA GUARDA, tutto READ-ONLY, senza toccare nulla:

  1. RICONCILIAZIONE con Stripe (riusa fase182, se Stripe e il giornale ci sono):
     addebiti su Stripe senza riga nel giornale (webhook perso), righe nel giornale senza
     Stripe, importi diversi, e i totali charge/refund/transfer che non tornano.
  2. ESCROW BLOCCATO: garanzie ancora 'in_garanzia' il cui rilascio automatico e' passato
     da piu' di 48h -> il giro orario che paga l'host ha fallito, o la riga e' orfana.
  3. BONIFICO FERMO: payout 'maturato' fermo da piu' di 7 giorni -> soldi dovuti all'host
     mai partiti.
  4. PAYOUT ORFANO: una riga di payout il cui host non esiste piu' -> residuo di una
     cancellazione forzata; soldi dovuti a nessuno.
  4b. BONIFICO A MANO MAI CONFERMATO (B1c-3): preso in carico con «Lo pago io a mano» e mai
     chiuso con «Bonifico fatto dalla banca» -> l'host potrebbe non essere stato pagato.
  5. SOLDI SU PRENOTAZIONE RIMBORSATA: un payout 'maturato'/'in_transito'/'pagato' o un escrow che
     sta per auto-rilasciarsi, ma la prenotazione risulta 'rimborsato'/'cancellata_host' ->
     staremmo per pagare l'host di soldi gia' resi all'ospite (la PERDITA PIENA di fase83,
     quando uno dei passi di sicurezza del rimborso e' fallito in isolamento).

`scansiona()` e' PURA (nessun invio, nessuna scrittura): ritorna il referto. E' il server
(giro giornaliero) a mandare l'email di allarme se il referto non e' pulito. Cosi' il
Guardiano si prova senza rete e senza effetti collaterali.

Soglie LARGHE di proposito: un allarme che grida per un ritardo normale e' un allarme che
si impara a ignorare, e allora il grido vero non lo guarda piu' nessuno. Larghe solo quanto
serve a non gridare sul caso sano: il fondatore (11/12) «prima anticipiamo e meno figure di
merda» -- dove il caso sano e' breve (un bonifico preso a mano) la soglia e' breve.
"""
from __future__ import annotations

import html as _html
import logging
import time
from typing import Any, Dict, List, Optional

from fase177_financial_controller import sconto_in_vigore

logger = logging.getLogger("core_auto.guardiano")

# Soglie: oltre queste, uno stato e' "impossibile" e va segnalato.
GRAZIA_ESCROW_ORE = 48          # un escrow gia' scaduto da 2 giorni non dovrebbe esistere
GIORNI_PAYOUT_FERMO = 7         # un bonifico 'maturato' fermo da una settimana e' bloccato
GIORNI_IN_VIAGGIO_SENZA_ESITO = 21  # B2 (10/12): partito e mai dato per arrivato. B1 scrive
#                                 'pagato' solo GIORNI_ESITO_PAYOUT giorni (fase101) dopo
#                                 l'arrivo del versamento, che arriva qualche giorno dopo il
#                                 bonifico: piu' corta, griderebbe su ogni bonifico sano
ORE_A_MANO_SENZA_CONFERMA = 2   # B1c-3 (11/12): preso in carico a mano e mai confermato
#                                 «fatto dalla banca». Deciso dal fondatore: «meglio saperlo
#                                 subito, massimo in un'ora, 2». Non si aspetta la banca: il
#                                 pulsante si preme appena fatto il bonifico. Lo guarda ogni ora
#                                 il passo orario di fase83 (`_a_mano_non_confermati_orari`)
TETTO_GARANZIE = 1999           # V1 (B1c): righe guardate per lettura; se ne chiede UNA in piu'
#                                 (`_al_tetto`). Il +1 deve stare nel massimo di fase160
#                                 (`aperte`/`aperte_scadute`: 2000; oltre, il limit torna 500 e
#                                 si leggerebbero MENO righe: /code-review dell'11/12)
TETTO_CONTROVERSIE = 499        # idem per fase160 `contestate` (massimo 500; oltre torna 100)
GRAZIA_HOLD_ORE = 1            # una notte occupata senza prenotazione da >1h e' una STANZA FANTASMA
GIORNI_RICONCILIAZIONE = 30     # finestra del confronto con Stripe
ORE_MARCA_FERMA = 48            # prove legali non piu' datate da un terzo: 2 giri giornalieri saltati
ORE_GUASTI_ISOLATI = 24         # finestra sugli ERROR del registro: i guasti ingoiati di proposito
MAX_GUASTI_MOSTRATI = 5         # nell'email si mostrano i primi N, non un muro di righe
ORE_CAMBIO_FERMO = 26           # cambio valuta (OXR): nessun tasso riuscito da >1 giorno NONOSTANTE
#                                 la sonda giornaliera = il terzo (OXR) e' giu'. Soglia >24h per
#                                 non gridare su un singolo blip che si riprende al giro dopo.

# Una prenotazione in questi stati e' CHIUSA a sfavore dell'host: l'ospite e' stato rimborsato
# o l'host ha annullato -> nessun soldo deve piu' incamminarsi verso l'host (stati di fase162).
_STATI_RIMBORSO = ("rimborsato", "cancellata_host")
# Payout in coda, in viaggio o ARRIVATI all'host. 'trattenuto' escluso di proposito: e' gia'
# corretto. 'pagato' DENTRO da B1 (9/12/2026, «autorizzato»): prima nessuno lo scriveva e ogni
# bonifico partito restava 'in_transito', cioe' sotto questo controllo per sempre; ora il giro
# orario porta in 'pagato' quelli arrivati in banca, e una perdita gia' realizzata va recuperata
# dall'host: si grida lo stesso.
_STATI_PAYOUT_VERSO_HOST = ("maturato", "in_transito", "pagato")

# «NON HO GUARDATO» non e' «TUTTO A POSTO», e nemmeno un'anomalia: e' un NON ESEGUITO, e va
# DICHIARATO (sbaglio S7). Senza questo marcatore `_riconciliazione` usciva con None sia
# quando Stripe non c'e' sia quando i conti tornano: due cose opposte, lo stesso valore. Chi
# chiama non poteva distinguerle, quindi il rapporto diceva «pulito» avendo saltato il
# controllo piu' importante che ha -- misurato il 2026-08-15 sul banco di `test_guardiano.py`:
# `pulito=True, conta=0, anomalie=[]` con la chiave Stripe vuota.
# ⚠️ Si confronta con `is` PRIMA del test di verita': qualunque marcatore non vuoto sarebbe
# VERO dentro `if ric:` e finirebbe fra le anomalie, cioe' diventerebbe un falso allarme
# (regola ferrea 10: grave quanto un allarme mancato, perche' insegna a ignorare i segnali).
NON_ESEGUITO = "__non_eseguito__"
# ...e «HO GUARDATO SOLO UN PEZZO» e' una TERZA cosa, e vuole un marcatore SUO. `fase182`
# legge Stripe a pagine, con un tetto anti-runaway, e il giornale INTERO: quando il tetto
# scatta, le sessioni non lette diventano `solo_giornale` -- il giro non PERDE fantasmi, li
# INVENTA, e grida su prenotazioni sane proprio quando i movimenti sono tanti, cioe' quando
# i soldi sono tanti. `fase182` lo dichiara apposta (`parziale`, `troncati`) perche' chi
# legge non scambi quel referto per un verdetto: fino a oggi non lo leggeva nessuno.
# ⛔ E NON si riusa NON_ESEGUITO: `scansiona` ha UNA riga sola per quel marcatore, e
# scriverebbe «manca la chiave Stripe» su un giro in cui la chiave C'ERA ED E' STATA USATA.
# Verde nei test e FALSO nel rapporto operativo: chi legge andrebbe a cercare una chiave che
# c'e' invece del tetto delle pagine. Le due situazioni restano distinguibili da chi LEGGE,
# come NON_ESEGUITO e None restano distinguibili da chi CHIAMA.
NON_FINITO = "__non_finito__"


def _ora(ora: Any) -> int:
    return int((ora or time.time)())


def _riconciliazione(sistema: Any, giorni: int) -> Optional[Dict[str, Any]]:
    """Confronto con Stripe (fase182), solo se Stripe e il giornale sono configurati.
    `NON_ESEGUITO` se manca la premessa -- e NON None, perche' None qui sotto significa gia'
    «ho guardato e tutto quadra»: i due casi devono restare distinguibili da chi chiama.
    `NON_FINITO` se il tetto delle pagine ha fermato la lettura di Stripe a meta'."""
    sk = getattr(getattr(sistema, "config", None), "stripe_secret_key", "") or ""
    fc = getattr(sistema, "finanza", None)
    if not sk or fc is None:
        return NON_ESEGUITO
    try:
        from fase182_riconciliazione import riconcilia
        rep = riconcilia(fc, sk, giorni=giorni)
    except Exception:
        logger.error("guardiano: riconciliazione fallita (ISOLATA)", exc_info=True)
        return {"errore": "riconciliazione_non_eseguita"}
    if rep.get("parziale"):
        # PRIMA di `ok`, e non e' un dettaglio: anche un «tutto quadra» costruito su meta'
        # Stripe non e' un verdetto. Un giro incompleto non e' un giro (fase182).
        return NON_FINITO
    if rep.get("ok"):
        return None                                  # tutto quadra: niente da segnalare
    # si tiene solo cio' che NON torna
    delta_non_zero = {}
    for cat, c in (rep.get("confronti") or {}).items():
        nz = {v: d for v, d in (c.get("delta") or {}).items() if d != 0}
        if nz:
            delta_non_zero[cat] = nz
    return {"solo_stripe": rep.get("solo_stripe") or [],
            "solo_giornale": rep.get("solo_giornale") or [],
            "importo_diverso": rep.get("importo_diverso") or [],
            # g2 (25/11): la stessa prenotazione pagata piu' volte, col nome delle sessioni
            "doppio_pagamento": rep.get("doppio_pagamento") or [],
            "delta_totali": delta_non_zero}


def _al_tetto(righe: List[Dict[str, Any]], tetto: int, cosa: str) -> List[Dict[str, Any]]:
    """V1 (B1c, 11/12): una lettura arrivata al suo tetto puo' aver lasciato fuori delle righe,
    e il controllo non puo' dirsi completo: lo dice un ERROR (lo portano al fondatore il giro dei
    guasti isolati e il watchdog), invece del silenzio. Le righe lette restano buone.
    Chi legge chiede UNA riga in piu' del tetto: solo quella dice che ce ne sono oltre (con
    esattamente `tetto` righe non c'e' niente di non guardato, e gridare sarebbe un falso
    allarme -- caccia agli errori silenziosi, 11/12)."""
    if len(righe) > tetto:
        logger.error("guardiano: LETTURA AL TETTO | codice: tetto_raggiunto | %s | lette %d: "
                     "le righe oltre NON sono state guardate", cosa, tetto)
    return righe[:tetto]


def _escrow_bloccati(sistema: Any, ora_ts: int, grazia_ore: int) -> List[Dict[str, Any]]:
    gar = getattr(sistema, "garanzia", None)
    if gar is None:          # V2 (B1c): un archivio senza la funzione e' CIECO via `_prova`
        return []
    # NIENTE except qui: un archivio guasto tornava [] = «nessun escrow bloccato», cioe'
    # una BUGIA travestita da controllo pulito. L'isolamento sta in `_prova` (scansiona),
    # che l'errore lo REGISTRA fra i controlli ciechi invece di farlo sparire.
    return _al_tetto(gar.aperte_scadute(ora_ts=ora_ts, grazia_ore=grazia_ore,
                                        limit=TETTO_GARANZIE + 1),
                     TETTO_GARANZIE, "garanzie scadute")


def _in_mano_a_una_persona(sistema: Any, r: Dict[str, Any]) -> bool:
    """Un bonifico 'in_transito' che solo una persona puo' chiudere («Lo pago io a mano», R1).
    CR2 (12/12): lo dice il registro dei bonifici (`a_mano`), scritto da fase83
    `_bonifico_a_mano` con lo stato, nella stessa scrittura. Prima lo si DEDUCEVA dal giornale
    (la riga «bonifico A MANO», e senza quella un rifiuto 'payout_manuale' o un host senza conto
    Stripe), e sbagliava: un bonifico Connect partito dopo un rifiuto, con la sua riga persa,
    passava per «a mano» (allarme che spinge a pagare due volte, e il controllo dei 21 giorni lo
    perdeva); e la risposta cambiava se l'host collegava un conto dopo. Decide SOLO il registro:
    anche un ripiego sulla riga «bonifico A MANO» sbagliava, perche' quella riga resta quando un
    bonifico preso a mano viene trattenuto e poi riparte con Connect (/code-review del 12/12).
    Sul VPS, il 12/12, nessun bonifico preso a mano prima della colonna (si rimisura prima del
    deploy). Una regola sola: la usa anche il pulsante «Bonifico fatto dalla banca» di fase83."""
    return bool(r.get("a_mano"))


def _payout_anomali(sistema: Any, ora_ts: int, giorni_fermo: int
                    ) -> Dict[str, List[Dict[str, Any]]]:
    """Bonifici 'maturato' fermi da troppo tempo (quelli di un host che non esiste piu' li
    dice `_payout_orfani`, e qui non si ripetono)."""
    pay = getattr(sistema, "payout", None)
    fermi: List[Dict[str, Any]] = []
    if pay is None:                        # V2 (B1c): un registro monco e' CIECO via `_prova`
        return {"bonifico_fermo": fermi}
    soglia = ora_ts - max(0, int(giorni_fermo)) * 86400
    orfani = {r.get("prenotazione_id") for r in _payout_orfani(sistema, _guasto_cieco=False)}
    # errore -> lo registra `_prova` come controllo CIECO
    for r in pay.tutti(stato="maturato", limit=5000):
        if r.get("prenotazione_id") not in orfani and int(r.get("ts", 0)) < soglia:
            fermi.append({**r, "giorni_fermo": int((ora_ts - r.get("ts", 0)) / 86400)})
    return {"bonifico_fermo": fermi}


def _payout_orfani(sistema: Any, _guasto_cieco: bool = True) -> List[Dict[str, Any]]:
    """Soldi ancora dovuti ('maturato'/'in_transito') a un host che non esiste piu'.
    V3 (B1c, 11/12): prima stava dentro `_payout_anomali` con `try ... except: pass` attorno a
    `esiste_host`: un registro degli host guasto faceva saltare gli orfani IN SILENZIO. Ora e'
    un controllo a parte, e il guasto lo dichiara CIECO (`_prova`) senza accecare i bonifici
    fermi, che lo leggono solo per non ripetere gli orfani (`_guasto_cieco=False`)."""
    pay = getattr(sistema, "payout", None)
    reg = getattr(sistema, "registro_host", None)
    if pay is None or reg is None:
        return []
    orfani: List[Dict[str, Any]] = []
    for stato in ("maturato", "in_transito"):
        for r in pay.tutti(stato=stato, limit=5000):
            try:
                if not reg.esiste_host(r.get("host_id", "")):
                    orfani.append(r)
            except Exception:
                if _guasto_cieco:
                    raise
                return []
    return orfani


def _payout_in_viaggio(sistema: Any, ora_ts: int) -> List[Dict[str, Any]]:
    """B2 (10/12): 'in_transito' da troppo = partito e mai arrivato in banca (fermo nel saldo
    dell'host, sotto il minimo dei versamenti, o il giro orario di B1 non gira).
    Controllo A PARTE (revisione della PR #388, 11/12); «preso a mano» lo dice il registro dei
    bonifici (`_in_mano_a_una_persona`, CR2), non piu' il giornale; e legge solo gli
    'in_transito', o i 'pagato' accumulati da B1 lo spingono fuori dal tetto."""
    pay = getattr(sistema, "payout", None)
    if pay is None:                        # un registro senza `tutti` -> CIECO via `_prova`
        return []
    soglia = ora_ts - GIORNI_IN_VIAGGIO_SENZA_ESITO * 86400
    return [{**r, "giorni_in_viaggio": int((ora_ts - r.get("ts", 0)) / 86400)}
            for r in pay.tutti(stato="in_transito", limit=5000)
            if int(r.get("ts", 0)) < soglia and not _in_mano_a_una_persona(sistema, r)]


def _presi_a_mano_mai_confermati(sistema: Any, ora_ts: int) -> List[Dict[str, Any]]:
    """B1c-3 (11/12): «Lo pago io a mano» toglie il bonifico a Stripe e a `_payout_in_viaggio`;
    se poi nessuno preme «Bonifico fatto dalla banca» (fase83 `_admin_bonifico_fatto`, che lo
    porta in 'pagato'), l'host puo' essere rimasto senza soldi e nessuno lo diceva. Soglia piu'
    corta di quella di Stripe: qui non c'e' nessun versamento da aspettare."""
    pay = getattr(sistema, "payout", None)
    if pay is None:                        # un registro senza `tutti` -> CIECO via `_prova`
        return []
    soglia = ora_ts - ORE_A_MANO_SENZA_CONFERMA * 3600
    return [{**r, "ore_senza_conferma": int((ora_ts - r.get("ts", 0)) / 3600)}
            for r in pay.tutti(stato="in_transito", limit=5000)
            if int(r.get("ts", 0)) < soglia and _in_mano_a_una_persona(sistema, r)]


def quota_dell_host(garanzie: Any, r: Dict[str, Any], stato_pendente: str,
                    finanza: Any = None) -> bool:
    """Voce 316 (25/12): True se il bonifico `r` su una prenotazione chiusa e' la penale di chi ha
    cancellato, che e' dell'host: non c'e' niente da recuperare, e un allarme insegnerebbe a
    ignorarli. La stessa regola di chi paga (fase83 `_trasferisci_sotto_chiave`): garanzia divisa,
    e mai oltre la quota che gli assegna. La usa anche `_segui_bonifici_in_viaggio`.
    Voce 461 (30/12): piu' il credito che l'host ha usato li' e che e' ancora sconto (`finanza`).
    Giornale illeggibile: si conta zero, meglio un grido in piu' che un bonifico troppo alto muto."""
    g = (garanzie.stato(r["prenotazione_id"]) if garanzie is not None else None) or {}
    if stato_pendente != "rimborsato" or g.get("stato") != "risolto":
        return False
    credito = 0
    try:
        if finanza is not None:
            credito = sconto_in_vigore(finanza.movimenti(r["prenotazione_id"]))
    except Exception:
        logger.warning("guardiano: giornale illeggibile, conto la quota dell'host senza il suo "
                       "credito", exc_info=True)
    return bool(r["minori"] <= g["host_riceve_cents"] + credito)


def _soldi_su_rimborsata(sistema: Any, ora_ts: int) -> Dict[str, List[Dict[str, Any]]]:
    """Soldi ancora incamminati verso l'host per una prenotazione che l'ospite si e' vista
    RIMBORSARE, o che l'host ha CANCELLATO. E' la PERDITA PIENA documentata in fase83: il
    rimborso mette in sicurezza i soldi in piu' passi (trattieni il payout, annulla l'escrow);
    se UNO fallisce in isolamento, il bonifico 'maturato' o l'auto-rilascio dell'escrow
    pagherebbe l'host di soldi gia' resi all'ospite. READ-ONLY: qui si GRIDA, non si ripara.
    Chiave condivisa: payout/escrow/pendente sono TUTTI sul 'riferimento' (fase83:3641)."""
    pp = getattr(sistema, "pagamenti_pendenti", None)
    if pp is None:                         # V2 (B1c): un archivio monco e' CIECO via `_prova`
        return {"payout_su_rimborsata": [], "escrow_su_rimborsata": []}

    def _stato_rimborso(rif: Any) -> Optional[str]:
        # None se la prenotazione NON e' chiusa a sfavore host: niente allarme. V2 (B1c,
        # 11/12): un archivio che non risponde SOLLEVA (CIECO via `_prova`): prima l'errore
        # diventava «non rimborsata», cioe' nessuna perdita, su ogni bonifico.
        if not (isinstance(rif, str) and rif):
            return None
        st = (pp.info(rif) or {}).get("stato")
        return st if st in _STATI_RIMBORSO else None

    payout_ko: List[Dict[str, Any]] = []
    pay = getattr(sistema, "payout", None)
    gar = getattr(sistema, "garanzia", None)
    if pay is not None:
        for stato in _STATI_PAYOUT_VERSO_HOST:
            # errore -> `_prova` lo registra come CIECO: qui tornare [] direbbe «nessun
            # bonifico verso l'host su prenotazione rimborsata», cioe' nessuna perdita.
            righe = pay.tutti(stato=stato, limit=5000)
            for r in righe:
                sr = _stato_rimborso(r.get("prenotazione_id"))
                if sr and not quota_dell_host(gar, r, sr, getattr(sistema, "finanza", None)):
                    payout_ko.append({**r, "stato_pendente": sr})

    escrow_ko: List[Dict[str, Any]] = []
    if gar is not None:
        # SEGNALAZIONE IN ANTICIPO: TUTTI gli escrow 'in_garanzia' (rilascio passato O FUTURO)
        # su una prenotazione rimborsata sono un'incoerenza -> il flusso di rimborso ha lasciato
        # la garanzia aperta. La prevenzione (auto_rilascia salta_se) evita comunque di pagare
        # l'host, ma qui lo si SEGNALA subito (anche giorni prima del rilascio) per trovare la
        # causa a monte. Ripiego su aperte_scadute (solo rilascio passato) se 'aperte' manca.
        # NIENTE except: un errore qui tornava [] = «nessun escrow sta per pagare l'host di una
        # rimborsata», la bugia piu' costosa che il Guardiano possa dire. Lo isola `_prova`.
        if hasattr(gar, "aperte"):
            aperte = gar.aperte(limit=TETTO_GARANZIE + 1)
        else:
            aperte = gar.aperte_scadute(ora_ts=ora_ts, grazia_ore=0, limit=TETTO_GARANZIE + 1)
        for g in _al_tetto(aperte, TETTO_GARANZIE, "garanzie aperte"):
            sr = _stato_rimborso(g.get("prenotazione_id"))
            if sr:
                # 'imminente' True se il rilascio e' gia' scattato (urgente); False se futuro (preavviso)
                _sb = g.get("sblocco_auto_ts")
                imminente = isinstance(_sb, int) and _sb <= ora_ts
                escrow_ko.append({**g, "stato_pendente": sr, "imminente": imminente})

    return {"payout_su_rimborsata": payout_ko, "escrow_su_rimborsata": escrow_ko}


def _cambio_valuta_fermo(sistema: Any, ora_ts: int,
                         soglia_ore: int) -> Optional[Dict[str, Any]]:
    """Il convertitore valuta (OXR, fase99) è configurato ma non prende i tassi da troppo tempo?
    È SOLO display (nessun addebito ne dipende: l'ospite paga sempre nella valuta dell'alloggio),
    ma se resta muto il fondatore deve saperlo — è "il terzo che cambia". `stato()` è READ-ONLY
    (nessuna rete qui): la sonda VERA la fa il giro giornaliero prima di chiamare scansiona.
    Nessuna chiave OXR → None (niente allarme: la funzione è semplicemente spenta)."""
    tassi = getattr(sistema, "tassi", None)
    if tassi is None:
        return None
    st = tassi.stato(ora_ts)
    if not st.get("configurato"):
        return None
    eta = st.get("eta_ore")
    fermo = bool(st.get("mai_riuscito")) or (eta is not None and eta > soglia_ore)
    if not fermo:
        return None
    return {"eta_ore": eta, "mai_riuscito": bool(st.get("mai_riuscito")),
            "ultimo_ok_ts": st.get("ultimo_ok_ts"), "soglia_ore": soglia_ore}


def _marca_temporale_ferma(sistema: Any, ora_ts: int,
                           soglia_ore: int) -> Optional[Dict[str, Any]]:
    """Le prove legali smettono di essere datate da un terzo? Il giro giornaliero riduce
    contratti e giornale a un'impronta e la fa datare da una TSA esterna (RFC 3161). Se la TSA
    tace, il giro archivia il tentativo e riprova IN SILENZIO: si potrebbero passare settimane
    senza prove datate e scoprirlo in causa. E' "il terzo che cambia" applicato all'asset legale.
    READ-ONLY (nessuna rete qui): si guarda solo l'ultima marca RIUSCITA in archivio."""
    arch = getattr(sistema, "marche", None)
    if arch is None:
        return None
    righe = arch.elenco(limit=1, solo_ok=True)
    if not righe:
        # Nessuna marca RIUSCITA: e' un guasto solo se ci sono stati TENTATIVI (archivio non
        # vuoto). Un archivio VUOTO e' un'installazione appena nata: gridare qui sarebbe un
        # falso allarme, e un falso allarme insegna a ignorare i rossi.
        if not arch.elenco(limit=1):
            return None
        return {"eta_ore": None, "mai_riuscita": True, "ultimo_giorno": "",
                "soglia_ore": soglia_ore}
    ultimo = righe[0]
    quando = int(ultimo.get("richiesto_ts") or ultimo.get("gen_time") or 0)
    eta = (ora_ts - quando) / 3600.0 if quando else None
    if eta is None or eta <= soglia_ore:
        return None
    return {"eta_ore": round(eta, 1), "mai_riuscita": False,
            "ultimo_giorno": ultimo.get("giorno", ""), "soglia_ore": soglia_ore}


def _hold_fantasma(sistema: Any, ora_ts: int, grazia_ore: int) -> List[Dict[str, Any]]:
    """STANZE FANTASMA: notti occupate nell'inventario SENZA prenotazione (idem_key non presente
    fra i pendenti), da un crash fra blocco e registrazione. Read-only (il tick fase83 le CHIUDE
    liberando le notti; qui si CONTANO perche' il guardiano gridi se ne restano)."""
    inv = getattr(sistema, "inventario", None)
    pp = getattr(sistema, "pagamenti_pendenti", None)
    if inv is None or pp is None:          # V2 (B1c): un archivio monco e' CIECO via `_prova`
        return []
    # errore -> lo registra `_prova` come controllo CIECO, non come «nessuna stanza fantasma»
    return inv.orfani(pp.idem_keys(), ora_ts=ora_ts, grazia_sec=max(1, int(grazia_ore)) * 3600)


def _guasti_isolati(sistema: Any, ora_ts: int, ore: int) -> Optional[Dict[str, Any]]:
    """GLI ERRORI CHE FINISCONO DOVE NESSUNO GUARDA.

    Nel solo `fase83_server.py` ci sono ~165 punti in cui un errore viene ingoiato di
    proposito (isolamento: un pezzo rotto non deve far cadere tutto) e finisce SOLO in
    `app.log`. In tutto il progetto quel file ha UN lettore: un pannello manuale dietro
    doppia chiave, ultime 300 righe di un rotante da 5MB. Un guasto isolato su denaro o
    serrature poteva restare invisibile per sempre. Qui il giro giornaliero lo legge.

    Guarda gli ERROR e i CRITICAL, mai i warning: i warning sono ~131 e riguardano anche cose
    innocue (una miniatura non salvata); ERROR e CRITICAL sono i casi gravi. Salta soltanto le
    righe che scriviamo NOI misurando -- la propria riga-riassunto e le sonde DICHIARATE dal
    giudice -- col criterio unico di `fase178.riga_di_rumore_nostro`.
    Registro assente = impianto appena nato -> silenzio (lezione del falso allarme marche).
    """
    import calendar
    import os
    # La cartella si ricava dalla CONFIGURAZIONE del sistema, come fanno gli altri controlli
    # (`_riconciliazione` legge `config.stripe_secret_key`), NON dall'ambiente: un ripiego su
    # una cartella relativa leggeva l'app.log dello SVILUPPATORE e gridava per i suoi test.
    # E' il modo-di-rompersi n.8 (locale != produzione), colto da
    # `test_su_tutto_pulito_il_guardiano_TACE`. In produzione db_finanza=/data/finanza.db.
    fin = getattr(getattr(sistema, "config", None), "db_finanza", "") or ""
    dati = os.path.dirname(fin) if fin and fin != ":memory:" else ""
    if not dati:
        return None
    percorso = os.path.join(dati, "app.log")
    if not os.path.isfile(percorso):
        return None
    soglia = ora_ts - max(1, int(ore)) * 3600
    # Il criterio di «rumore nostro» sta in UN posto solo (fase178, che non importa niente del
    # prodotto): la riga-riassunto di questo stesso Guardiano, che il 15/9 teneva acceso
    # l'allarme rileggendo se stesso, e le sonde DICHIARATE dal giudice.
    from fase178_watchdog import finestra_sonde_giudice, riga_di_rumore_nostro
    finestra = finestra_sonde_giudice(dati)
    conta, esempi = 0, []
    with open(percorso, encoding="utf-8", errors="replace") as f:
        for riga in f:
            # ⛔ ERROR *e* CRITICAL: il livello piu' grave che il codice sa scrivere (Bunker
            # violato, kill-switch, cancellazione forzata) era l'unico che questo lettore
            # saltava. Misurato il 2026-09-14 dal censimento «porta per un uomo solo».
            if " ERROR " not in riga and " CRITICAL " not in riga:
                continue
            try:
                # formato di main_casavip: "%(asctime)s %(levelname)s %(name)s %(message)s".
                # Le date sono nell'ora del container, che in produzione e' UTC.
                ts = calendar.timegm(time.strptime(riga[:19], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue                      # riga non databile (continuazione di traceback)
            if ts < soglia:
                continue
            if riga_di_rumore_nostro(riga, ts, finestra):
                continue
            # D22 (29/9): una controversia aperta non e' un guasto ingoiato. La segnala
            # `_controversie_aperte`, col suo nome e finche' resta aperta, dall'archivio.
            if "CONTROVERSIA APERTA |" in riga:
                continue
            conta += 1
            if len(esempi) < MAX_GUASTI_MOSTRATI:
                esempi.append(riga.strip()[:180])
    return {"conta": conta, "ore": int(ore), "esempi": esempi} if conta else None


def _controversie_aperte(sistema: Any) -> List[Dict[str, Any]]:
    """Le controversie che aspettano l'arbitro: il bonifico all'host e' fermo finche' qualcuno
    non decide dal pannello admin. Non sono un guasto, ma senza una persona non si chiudono."""
    gar = getattr(sistema, "garanzia", None)
    if gar is None:                           # V2 (B1c): un archivio monco e' CIECO via `_prova`
        return []
    # errore -> `_prova` lo registra come CIECO; al tetto lo dice `_al_tetto` (V1)
    return _al_tetto(gar.contestate(limit=TETTO_CONTROVERSIE + 1), TETTO_CONTROVERSIE,
                     "controversie aperte")


def scansiona(sistema: Any, *, ora: Any = None,
              giorni_riconciliazione: int = GIORNI_RICONCILIAZIONE,
              grazia_escrow_ore: int = GRAZIA_ESCROW_ORE,
              giorni_payout_fermo: int = GIORNI_PAYOUT_FERMO,
              ore_cambio_fermo: int = ORE_CAMBIO_FERMO) -> Dict[str, Any]:
    """Cerca tutti gli stati impossibili e li raccoglie. READ-ONLY. Ritorna:
    {pulito: bool, conta: N, anomalie: {categoria: [...]/{...}}, ts, ...}."""
    ora_ts = _ora(ora)
    anomalie: Dict[str, Any] = {}

    # Ogni controllo isolato: un archivio rotto non deve impedire agli altri di girare
    # ne' far sollevare il Guardiano (che gira in un thread daemon: se esplode, muore in
    # silenzio e non guarda piu' niente). getattr NON basta: un __getattr__ che solleva un
    # errore diverso da AttributeError buca il default -> serve un try/except vero.
    # ...ma un controllo fallito NON e' un controllo pulito: se sparisse e basta, `conta`
    # resterebbe 0 e il report direbbe «tutto a posto» mentre siamo CIECHI su quel fronte
    # (verificato: con un archivio guasto usciva pulito=True, conta=0, anomalie={}).
    ciechi: list = []
    # ...e i controlli che non hanno nemmeno POTUTO girare, per mancanza di premesse. Sono
    # una terza categoria: non anomalie (niente allarme) e non silenzio (niente «pulito»).
    non_eseguiti: list = []

    def _prova(f, *a):
        try:
            return f(*a)
        except Exception:
            logger.error("guardiano: un controllo e' fallito (ISOLATO)", exc_info=True)
            ciechi.append(getattr(f, "__name__", "sconosciuto"))
            return None

    ric = _prova(_riconciliazione, sistema, giorni_riconciliazione)
    if ric is NON_ESEGUITO:                    # `is`, e PRIMA di `if ric:` (vedi NON_ESEGUITO)
        non_eseguiti.append("riconciliazione_stripe: manca la chiave Stripe o il giornale, "
                            "i conti NON sono stati confrontati con la banca")
        ric = None
    elif ric is NON_FINITO:                    # stesso motivo, situazione diversa: la riga
        non_eseguiti.append(                   # che dichiara il perche' non puo' coincidere
            "riconciliazione_stripe: il tetto delle pagine ha fermato la lettura di Stripe, "
            "il confronto e' rimasto A META' e i fantasmi sarebbero inventati da lui")
        ric = None
    if ric:
        anomalie["riconciliazione_stripe"] = ric

    escrow = _prova(_escrow_bloccati, sistema, ora_ts, grazia_escrow_ore)
    if escrow:
        anomalie["escrow_bloccato"] = escrow

    pa = _prova(_payout_anomali, sistema, ora_ts, giorni_payout_fermo) or {}
    if pa.get("bonifico_fermo"):
        anomalie["bonifico_fermo"] = pa["bonifico_fermo"]
    po = _prova(_payout_orfani, sistema)
    if po:
        anomalie["payout_orfano"] = po
    iv = _prova(_payout_in_viaggio, sistema, ora_ts)
    if iv:
        anomalie["bonifico_in_viaggio_senza_esito"] = iv
    am = _prova(_presi_a_mano_mai_confermati, sistema, ora_ts)
    if am:
        anomalie["bonifico_a_mano_mai_confermato"] = am

    sr = _prova(_soldi_su_rimborsata, sistema, ora_ts) or {}
    if sr.get("payout_su_rimborsata"):
        anomalie["payout_su_rimborsata"] = sr["payout_su_rimborsata"]
    if sr.get("escrow_su_rimborsata"):
        anomalie["escrow_su_rimborsata"] = sr["escrow_su_rimborsata"]

    cv = _prova(_cambio_valuta_fermo, sistema, ora_ts, ore_cambio_fermo)
    if cv:
        anomalie["cambio_valuta_fermo"] = cv

    mt = _prova(_marca_temporale_ferma, sistema, ora_ts, ORE_MARCA_FERMA)
    if mt:
        anomalie["marca_temporale_ferma"] = mt

    hf = _prova(_hold_fantasma, sistema, ora_ts, GRAZIA_HOLD_ORE)
    if hf:
        anomalie["hold_fantasma"] = hf

    gi = _prova(_guasti_isolati, sistema, ora_ts, ORE_GUASTI_ISOLATI)
    if gi:
        anomalie["guasti_isolati"] = gi

    ca = _prova(_controversie_aperte, sistema)
    if ca:
        anomalie["controversia_aperta"] = ca

    if ciechi:
        anomalie["controllo_cieco"] = ciechi

    # ⛔ D21 (29/9): sommava OGNI campo di un riquadro -- UN errore nel registro diventava «3»
    # (il numero, le 24 ore, l'esempio), e il «7» del 15/9 erano 34 righe. Ora: un elenco
    # conta i suoi elementi; un riquadro col SUO numero (`conta`) usa quello; un riquadro fatto
    # di elenchi somma quelli; un riquadro senza elenchi e' UNA anomalia.
    def _conta(v: Any) -> int:
        if isinstance(v, list):
            return len(v)
        if isinstance(v, dict):
            if isinstance(v.get("conta"), int) and not isinstance(v.get("conta"), bool):
                return v["conta"]
            figli = [x for x in v.values() if isinstance(x, (list, dict))]
            return sum(_conta(x) for x in figli) if figli else 1
        return 1 if v else 0

    conta = sum(max(1, _conta(v)) for v in anomalie.values())
    # `non_eseguiti` sta FUORI da `anomalie` di proposito: non entra in `conta` e non tocca
    # `pulito`, cosi' una macchina sana senza Stripe non manda un allarme ogni giorno. Ma
    # adesso il rapporto lo PORTA, e chi lo legge sa su cosa non abbiamo guardato.
    return {"pulito": conta == 0, "conta": conta, "anomalie": anomalie,
            "non_eseguiti": non_eseguiti,
            "ts": ora_ts, "soglie": {"grazia_escrow_ore": grazia_escrow_ore,
                                     "giorni_payout_fermo": giorni_payout_fermo,
                                     "giorni_riconciliazione": giorni_riconciliazione}}


_TITOLI = {
    "riconciliazione_stripe": "I conti non tornano con Stripe",
    "escrow_bloccato": "Escrow bloccati (soldi ospite non rilasciati)",
    "bonifico_fermo": "Bonifici dovuti all'host, fermi da troppo tempo",
    "payout_orfano": "Bonifici dovuti a un host che non esiste piu'",
    "bonifico_in_viaggio_senza_esito": "Bonifici partiti verso l'host e mai arrivati in banca "
                                       "(fermi nel saldo Stripe dell'host o non seguiti)",
    "bonifico_a_mano_mai_confermato": "Bonifici presi in carico A MANO e mai confermati «fatto "
                                      "dalla banca»: l'host potrebbe non essere stato pagato",
    "payout_su_rimborsata": "Bonifico verso l'host per una prenotazione RIMBORSATA/annullata (perdita)",
    "escrow_su_rimborsata": "Escrow che sta per pagare l'host di una prenotazione RIMBORSATA (perdita)",
    "cambio_valuta_fermo": "Cambio valuta (OXR) fermo: la stima «≈ nella tua moneta» non si aggiorna",
    "marca_temporale_ferma": "Marca temporale ferma: contratti e giornale NON sono piu' datati da un terzo",
    "controllo_cieco": "Un controllo del Guardiano NON ha potuto girare: su quel fronte siamo CIECHI",
    "guasti_isolati": "Errori nel registro nelle ultime 24h: guasti ingoiati che nessuno leggerebbe",
    "controversia_aperta": "Controversie aperte (non un guasto): il bonifico all'host resta fermo "
                           "finche' l'arbitro non decide dal pannello admin",
    # M3 (16/11): la chiave la scrive fase202 (`CHIAVE_CORPO_ILLEGGIBILE`), una guardia le tiene insieme
    "corpo_illeggibile": "Prenotazioni coi dati salvati illeggibili: i loro passi sui soldi sono "
                         "fermi e vanno sistemate a mano",
}


def riassunto_html(report: Dict[str, Any]) -> str:
    """Corpo dell'email del Guardiano (XSS-safe): l'allarme se il report NON e' pulito, il
    rapporto del giorno se lo e' (parte ogni giorno, fase83)."""
    e = _html.escape
    an = report.get("anomalie") or {}
    righe = []
    for chiave, contenuto in an.items():
        titolo = _TITOLI.get(chiave, chiave)
        n = contenuto if isinstance(contenuto, int) else (
            len(contenuto) if isinstance(contenuto, list) else "")
        campione = ""
        if isinstance(contenuto, list) and contenuto:
            campione = "<br>".join(e(str(x)[:180]) for x in contenuto[:5])
            if len(contenuto) > 5:      # revisione M3 (16/11): il taglio si dice
                campione += "<br>... e altri %d non mostrati qui" % (len(contenuto) - 5)
        elif isinstance(contenuto, dict):
            campione = "<br>".join("%s: %s" % (e(str(k)), e(str(v)[:180]))
                                   for k, v in contenuto.items())
        righe.append(
            "<div style=\"margin:.8rem 0;padding:.6rem .9rem;border-left:3px solid #c0392b;"
            "background:#fdecec\"><strong>%s</strong>%s<div style=\"color:#5e6f8d;"
            "font-size:.85rem;margin-top:.3rem\">%s</div></div>"
            % (e(titolo), (" (%s)" % n if n != "" else ""), campione))
    # I NON ESEGUITI vanno nell'email, o restano un campo che non legge nessuno: costruito
    # non basta, dev'essere COLLEGATO a chi decide. Colore diverso dagli allarmi apposta --
    # non e' «qualcosa non va», e' «su questo fronte non sappiamo».
    ne = report.get("non_eseguiti") or []
    if ne:
        righe.append(
            "<div style=\"margin:.8rem 0;padding:.6rem .9rem;border-left:3px solid #b8860b;"
            "background:#fdf6e3\"><strong>Controlli NON ESEGUITI (%d)</strong>"
            "<div style=\"color:#5e6f8d;font-size:.85rem;margin-top:.3rem\">Non hanno trovato "
            "nulla perche' non hanno potuto guardare. Su questi fronti non sappiamo.<br>%s"
            "</div></div>"
            % (len(ne), "<br>".join(e(str(x)[:180]) for x in ne)))
    if report.get("pulito") and not an:
        # 16/11 («autorizzato» del fondatore, che ha visto la mail): dal 14/9 il rapporto parte
        # OGNI giorno anche quando tutto quadra (fase83, giro quotidiano), ma questo corpo era
        # rimasto l'allarme: titolo rosso «0 stato/i anomalo/i» e «non ricevi nulla», falso.
        # Con controlli non eseguiti non si dice «tutto quadra»: non hanno guardato.
        testa = ("<h2 style=\"color:#1e7e34\">&#10004; Il Guardiano: tutto quadra</h2>" if not ne
                 else "<h2 style=\"color:#b8860b\">Il Guardiano: nessuno stato anomalo, ma %d "
                      "controllo/i NON eseguito/i</h2>" % len(ne))
        return (
            "<div style=\"font-family:sans-serif;max-width:640px\">%s%s"
            "<p style=\"color:#5e6f8d;font-size:.8rem\">Guardiano automatico (fase186) - questo "
            "rapporto arriva ogni giorno: se un giorno non arriva, e' quello l'allarme.</p></div>"
        ) % (testa, "".join(righe))
    return (
        "<div style=\"font-family:sans-serif;max-width:640px\">"
        "<h2 style=\"color:#c0392b\">&#9888; Il Guardiano ha trovato %d stato/i anomalo/i</h2>"
        "<p>Sono situazioni che <strong>non dovrebbero poter esistere</strong>: i nostri "
        "registri e la realta' (Stripe, gli archivi fra loro) non tornano. Vanno guardate "
        "a mano. Nessuna azione automatica e' stata eseguita.</p>%s"
        "<p style=\"color:#5e6f8d;font-size:.8rem\">Guardiano automatico (fase186) - "
        "controllo giornaliero. Se questo elenco e' vuoto non ricevi nulla.</p></div>"
    ) % (report.get("conta", 0), "".join(righe))
