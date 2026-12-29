"""
CORE_AUTO - Fase 156: CANCELLAZIONE TOTALE di un host/attivita' + VERIFICA "da pertutto".

Il "tasto cancella tutto": rimuove un host e TUTTI i suoi dati da OGNI archivio (annunci,
inventario, messaggi, referral/crediti, account) e poi RI-CONTROLLA ogni archivio per
confermare che non sia rimasto NULLA. Diritto all'oblio (GDPR/PIPL/...) + pulizia dati di test
prima del lancio.

Resiliente: opera solo sugli store presenti che espongono i metodi (getattr) -> aggiungere un
nuovo store in futuro non richiede toccare questo file. Best-effort isolato per store: se uno
fallisce, gli altri proseguono e il residuo viene REGISTRATO (mai un falso "cancellato").
Vincitrice-del-benchmark: cancella-poi-verifica con report per-archivio, ok=True solo se 0
residui ovunque.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# ⛔ GLI ARCHIVI CHE TRATTENGONO IL DATO ANCHE DOPO L'OBLIO, CON IL PERCHE' SCRITTO.
#
# Non e' un elenco di eccezioni messo qui per far tornare il conto. E' il punto in cui due
# regole si contraddicono sullo stesso dato — il diritto alla cancellazione (GDPR art. 17)
# e l'obbligo di conservare (fisco, DAC7, difesa in giudizio) — e la scelta va SCRITTA una
# per una, col motivo, perche' nessun meccanismo la puo' dedurre.
#
# ⛔ E QUESTO ELENCO NON PUO' MARCIRE IN SILENZIO, che e' la differenza con la lista dei
# cinque archivi ricontrollati: un archivio che resta sporco e NON e' qui dentro fa uscire
# `ok=False` e lascia una riga d'ERRORE. Aggiungere un archivio domani non richiede di
# toccare questo file — ma se quell'archivio trattiene un dato, lo si scopre lo stesso
# giorno invece che mai.
#
# ⚠️ OGNI RIGA QUI DENTRO E' UNA POSIZIONE LEGALE, e va letta da un avvocato. Le due che
# ci sono oggi non sono inventate: ripetono cio' che l'informativa gia' DICHIARA al suo
# paragrafo 4, cioe' cio' che la persona ha letto prima di accettare.
# ⛔ LA CHIAVE E' LA TABELLA, NON IL FILE. Primo tentativo del 2026-09-12: era il nome del
# file (`accettazioni.db`), e nei banchi quello stesso archivio si chiama `a.db` o
# `db_accettazioni.db` — il nome dipende dalla CONFIGURAZIONE, non dal prodotto. Risultato:
# la dichiarazione non combaciava, l'oblio usciva `ok=False` e la rotta rispondeva 409 su
# un host pulito. Una posizione legale non puo' stare appesa a come qualcuno ha chiamato un
# file: la tabella sta nello schema ed e' la stessa ovunque.
# ⛔ E DEV'ESSERE UNA TABELLA CHE ESISTE. Il 2026-09-12, accendendo il sistema vero (23
# archivi, 35 tabelle), due chiavi su quattro nominavano tabelle inesistenti: si leggeva
# `note_credito` mentre la tabella si chiama `note`, e `debiti_host` mentre si chiama
# `debiti` — `debiti_host` e' il nome di un METODO di fase177, non di una tabella. Erano
# nomi presi dalla memoria invece che da un `grep` (sbaglio S2). Il danno non e' un dato
# che sopravvive di nascosto: e' il contrario. La tabella vera non combaciava con nessuna
# chiave, finiva fra le «non dichiarate», `ok` usciva False — e un host con una nota di
# credito si sentiva rispondere ERRORE a una richiesta di cancellazione che per legge deve
# andare a buon fine. Lo sorveglia `TestOgniPosizioneLegaleNOMINAUnaTabellaCHEESISTE` in
# `test_fase156_erasure.py`, che accende il sistema e interroga `sqlite_master`: una chiave
# nuova intestata a una tabella che non esiste diventa rossa lo stesso giorno.
TRATTENUTI_PER_LEGGE: Dict[str, str] = {
    "accettazioni":
        "prove di accettazione: conservate per la durata del rapporto e per il periodo di "
        "prescrizione (GDPR art. 17.3.e, difesa in giudizio). Cancellarle significherebbe "
        "distruggere la prova di cosa la persona ha accettato — cioe' la sua tutela oltre "
        "che la nostra. L'informativa lo dichiara al paragrafo 4.",
    "libro_giornale":
        "scritture contabili: 10 anni dall'ultima registrazione (art. 2220 c.c.), e oltre "
        "finche' non sono definiti gli accertamenti (art. 22 DPR 600/1973). "
        "L'informativa lo dichiara al paragrafo 4.",
    "note":
        "documenti contabili: stesso termine delle scritture (art. 2220 c.c.).",
    "debiti":
        "partite contabili aperte verso l'host: stesso termine delle scritture "
        "(art. 2220 c.c.); cancellarle farebbe sparire un credito o un debito.",
    # ⛔ LE DUE RIGHE CHE SEGUONO SONO SCRITTE DA NOI IL 2026-09-12 PER ANALOGIA, E NON DA UN
    # AVVOCATO. Stanno qui perche' senza di loro il diritto all'oblio NON FUNZIONAVA: un host
    # che aveva avuto una prenotazione poi rimborsata restava con righe in `payout` e
    # `pendenti` che nessuna legge dichiarava, `ok` usciva False e `fase83_server.py` lo
    # traduceva in un **409** — cioe' alla persona si rispondeva «errore» mentre la
    # cancellazione era riuscita su tutto il resto (misurato: i cinque residui mirati a
    # zero). Un dato che resta senza che nessuno sappia perche' non e' un oblio riuscito, e
    # dire «fatto» sarebbe stato peggio: quindi si dichiara il perche'.
    "payout":
        "registro dei bonifici all'host: importo, valuta e stato di ogni pagamento. E' un "
        "documento contabile come le scritture (art. 2220 c.c.), e cancellarlo farebbe "
        "sparire la prova di avere pagato. ⚠️ DA VALIDARE DA UN AVVOCATO: scritta per "
        "analogia con `libro_giornale`, non da un professionista.",
    "pendenti":
        "documenti della transazione commerciale: riferimento, date del soggiorno, importi "
        "e stato del pagamento; stesso termine delle scritture (art. 2220 c.c.). "
        "⚠️ DA VALIDARE DA UN AVVOCATO. ⛔ E porta con se' un secondo lavoro, aperto in "
        "`RIPRENDI_QUI.md`: questa tabella tiene anche l'email dell'OSPITE, il suo "
        "`quote_token` e il corpo della prenotazione — dati che alla contabilita' non "
        "servono e che vanno MINIMIZZATI, non conservati per il termine delle scritture. "
        "Conservare tutta la riga e' il modo piu' semplice, non il piu' giusto.",
    # ⛔ IL FASCICOLO DEL PROGRAMMA INVITI, dichiarato il 2026-09-14 («autorizzato» del
    # fondatore) E SCRITTO DA NOI PER ANALOGIA, NON DA UN AVVOCATO. Le tre tabelle di
    # `viral.db` nascono nella stessa transazione (`fase76_viral_loop.registra_referee`) e
    # si decidono insieme: cancellarne una sola sostituisce un errore rumoroso (409) con uno
    # muto — `referral_eventi.codice` conserva il token con dentro l'host_id, e ripulire
    # `crediti.motivo` rompe la chiave che impedisce di pagare due volte il premio.
    "referral_codici":
        "codice di invito dell'host: e' la chiave con cui si prova a CHI spetta un premio "
        "in denaro (`referral_premio_cents`) e per quale invito. Documento del rapporto "
        "economico, stesso termine delle scritture (art. 2220 c.c.). ⚠️ DA VALIDARE DA UN "
        "AVVOCATO: scritta per analogia con `payout`, non da un professionista.",
    "referral_eventi":
        "registro di chi si e' iscritto con quale invito: porta il dato di un TERZO "
        "(l'invitato) e l'anti-doppione che impedisce di incassare due volte il credito di "
        "benvenuto. Cancellarlo farebbe sparire la prova di un credito gia' maturato. "
        "⚠️ DA VALIDARE DA UN AVVOCATO: scritta per analogia con `payout`.",
    "crediti":
        "crediti in centesimi che riducono la commissione fatturata (`fase83`), con la "
        "chiave di deduplica del premio in `motivo`: e' denaro, e senza questa riga il "
        "premio si pagherebbe due volte. Documento contabile (art. 2220 c.c.). ⚠️ DA "
        "VALIDARE DA UN AVVOCATO: scritta per analogia con `payout`.",
    # ⛔ E il TERZO programma inviti (`fase109_referral_host`), che non e' una tabella ma un
    # file JSON: chi ha invitato chi, e i crediti maturati. Stessa natura, stessa analogia.
    # La chiave e' il NOME DEL FILE che la configurazione usa (`main_casavip.py`), e la
    # guardia `test_ogni_chiave_e_una_TABELLA_CHE_ESISTE_davvero` lo pretende uguale.
    "referral.json":
        "programma inviti su file (fase109): chi ha invitato chi, se l'invitato si e' "
        "qualificato, e i crediti maturati dal referente. Prova di un credito in denaro, "
        "stesso termine delle scritture (art. 2220 c.c.). ⚠️ DA VALIDARE DA UN AVVOCATO: "
        "scritta per analogia con `payout`, non da un professionista.",
}


def _slug_host(catalogo: Any, host_id: str) -> List[str]:
    """Le case dell'host. Voce 351 (26/12): se non si leggono SOLLEVA. «Zero case» voleva dire
    nessun ospite in arrivo e nessuna garanzia aperta, e l'host si cancellava con dentro i soldi."""
    el = catalogo.alloggi_host(host_id, limit=500) if catalogo else []
    return [a.get("slug") for a in (el or []) if isinstance(a, dict) and a.get("slug")]


def _safe(fn, *a) -> int:
    try:
        n = fn(*a)
        return int(n) if isinstance(n, int) and not isinstance(n, bool) else 0
    except Exception:
        logger.warning("erasure: passo fallito (ISOLATO)", exc_info=True)
        return 0


# Stati del payout che significano "soldi ancora IN BALLO" (dovuti all'host, non ancora
# arrivati sul suo conto). 'pagato' e' concluso, non blocca.
_PAYOUT_IN_BALLO = ("maturato", "in_transito")


def obblighi_pendenti(sistema: Any, host_id: Any) -> Dict[str, Any]:
    """Cosa impedisce di cancellare un host SENZA lasciare qualcuno a piedi o un conto
    aperto. Ritorna {} se e' pulito, altrimenti i motivi con i numeri.

    Tre pericoli, tutti su soldi o su una persona reale:
      · prenotazioni ATTIVE (un ospite che ha pagato e sta per arrivare, o e' dentro);
      · PAYOUT DOVUTO (soldi che dobbiamo ancora bonificare all'host: cancellarlo li
        renderebbe orfani);
      · ESCROW APERTO (soldi di un ospite ancora in custodia su un suo alloggio);
      · TRANSAZIONI IN SOSPESO (richieste da approvare).

    Read-only, isolato per archivio: un archivio che non risponde non deve trasformarsi
    in un falso 'tutto pulito' che poi fa cancellare sopra dei soldi. Per questo, se un
    controllo NON si puo' fare, lo si segna come dubbio ('_incerti') invece di ignorarlo.
    """
    import datetime as _dt
    motivi: Dict[str, Any] = {}
    incerti: List[str] = []
    hid = str(host_id)
    cat = getattr(sistema, "catalogo", None)
    inv = getattr(sistema, "inventario", None)
    pay = getattr(sistema, "payout", None)
    pend = getattr(sistema, "pagamenti_pendenti", None)
    gar = getattr(sistema, "garanzia", None)
    try:
        slugs = _slug_host(cat, hid)
    except Exception:
        slugs = []
        incerti.append("alloggi")
        logger.warning("obblighi: alloggi (ISOLATO)", exc_info=True)

    # 1) prenotazioni attive/future su uno qualunque dei suoi alloggi
    oggi = _dt.date.today().isoformat()
    if inv is not None and hasattr(inv, "elenco_prenotazioni"):
        attive = 0
        for s in slugs:
            try:
                for p in (inv.elenco_prenotazioni(alloggio_id=s, limit=200) or []):
                    if not p.get("rimborsato") and str(p.get("check_out", "")) >= oggi:
                        attive += 1
            except Exception:
                incerti.append("prenotazioni:%s" % s)
                logger.warning("obblighi: prenotazioni %s (ISOLATO)", s, exc_info=True)
        if attive:
            motivi["prenotazioni_attive"] = attive
    else:
        incerti.append("prenotazioni")

    # 2) payout dovuto (maturato o in transito), in qualunque valuta
    if pay is not None and hasattr(pay, "riepilogo"):
        try:
            dovuti = {}
            for valuta, per_stato in (pay.riepilogo(hid) or {}).items():
                tot = sum(int(per_stato.get(s, 0) or 0) for s in _PAYOUT_IN_BALLO)
                if tot > 0:
                    dovuti[valuta] = tot
            # voce 316 (25/12): la penale di un «paga in struttura» aspetta 'in_attesa' (o
            # 'trattenuto', se la banca la contesta) ma e' gia' dell'host: lo dice la garanzia. Gli
            # altri 'in_attesa' sono di chi non ha pagato. Contestazione persa: si usa `forza`
            for stato in ("in_attesa", "trattenuto"):
                for r in (pay.tutti(stato=stato) if hasattr(pay, "tutti") else ()):
                    if r["host_id"] == hid and str((gar.stato(r["prenotazione_id"]) or {}).get(
                            "motivo")).startswith("penale_struttura:"):
                        dovuti[r["valuta"]] = dovuti.get(r["valuta"], 0) + r["minori"]
            if dovuti:
                motivi["payout_dovuto"] = dovuti
        except Exception:
            incerti.append("payout")
            logger.warning("obblighi: payout (ISOLATO)", exc_info=True)
    else:
        incerti.append("payout")

    # 3) escrow aperto su uno dei suoi alloggi (soldi dell'ospite in custodia)
    if gar is not None and hasattr(gar, "aperte_per_alloggio"):
        aperte = 0
        for s in slugs:
            try:
                aperte += int(gar.aperte_per_alloggio(s) or 0)
            except Exception:
                incerti.append("escrow:%s" % s)
                logger.warning("obblighi: escrow %s (ISOLATO)", s, exc_info=True)
        if aperte:
            motivi["escrow_aperto"] = aperte
    else:
        incerti.append("escrow")

    # 4) transazioni in sospeso (richieste da approvare)
    if pend is not None and hasattr(pend, "da_approvare"):
        try:
            n = len(pend.da_approvare(hid, limit=200) or [])
            if n:
                motivi["in_sospeso"] = n
        except Exception:
            incerti.append("in_sospeso")
            logger.warning("obblighi: sospesi (ISOLATO)", exc_info=True)
    else:
        incerti.append("in_sospeso")

    if incerti:
        motivi["_incerti"] = sorted(set(incerti))
    return motivi


def cancella_attivita_host(sistema: Any, host_id: Any, *, forza: bool = False) -> Dict[str, Any]:
    """Cancella host_id da OGNI archivio del sistema e verifica. Ritorna report:
    {host_id, cancellati:{archivio:n}, residui:{archivio:n}, ok:bool}.

    RIFIUTA se l'host ha soldi o persone in ballo (prenotazioni attive, payout dovuto,
    escrow aperto, sospesi) — a meno di `forza=True`, che serve per un obbligo legale
    inderogabile ma **registra comunque** cosa c'era, cosi' nulla sparisce in silenzio.
    Prima questa funzione cancellava SEMPRE, lasciando ospiti paganti senza stanza e
    bonifici orfani: era il buco piu' grave dell'audit del 2026-07-22."""
    rep: Dict[str, Any] = {"host_id": host_id, "cancellati": {}, "residui": {}, "ok": False}
    if not (isinstance(host_id, str) and host_id):
        rep["errore"] = "host_id_non_valido"
        return rep

    obblighi = obblighi_pendenti(sistema, host_id)
    if obblighi and not forza:
        rep["errore"] = "obblighi_pendenti"
        rep["obblighi"] = obblighi
        return rep                                  # NON si cancella: prima si sistema

    # PRIMA di toccare qualcosa e PRIMA della riga «ERASURE FORZATA». Se le case non si leggono
    # ESPLODE qui, anche con `forza`: il pannello risponde 503 e si ripreme (voce 351)
    cat = getattr(sistema, "catalogo", None)
    slugs = _slug_host(cat, host_id)
    if obblighi and forza:
        rep["forzato_nonostante"] = obblighi        # tracciato: mai perso in silenzio
        # ⛔ `host_id` arriva dal CORPO della richiesta e questa riga finisce nel registro,
        # cioe' dove il Guardiano (fase186) cerca i guasti sui soldi: un a-capo qui dentro
        # fabbrica righe di allarme FALSE. E questa e' la riga che documenta la
        # CANCELLAZIONE FORZATA di un host che aveva obblighi pendenti -- l'ultima al mondo
        # che ci si puo' permettere di lasciar falsificare.
        # ⛔ Il rimedio NON si importa da `fase83_server`: questo modulo non lo importa, e
        # farlo per una riga di registro creerebbe una dipendenza fra un motore e il server
        # (D19: una difesa non deve dipendere dal comportamento di un altro). Sono due
        # chiamate, ed e' anche la forma che CodeQL riconosce come barriera
        # (`ReplaceLineBreaksSanitizer`, in `LogInjectionCustomizations.qll`).
        # (14/11) anche «\r»: i lettori del registro aprono il file in modo testo e dividono la
        # riga anche li' (misurato da PROTON, compito 26).
        _hid = str(host_id).replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\r")[:64]
        logger.critical("ERASURE FORZATA su host con obblighi: %s -> %s", _hid, obblighi)

    inv = getattr(sistema, "inventario", None)
    reg = getattr(sistema, "registro_host", None)
    msg = getattr(sistema, "messaggistica", None)

    # ANTI-RICICLO DELLA PROMOZIONE: le impronte si depositano ORA, finche' i dati esistono
    # ancora. Dopo il DELETE non c'e' piu' niente da impastare e una ri-registrazione
    # otterrebbe altri 90 giorni a commissione zero. Si conservano SOLO impronte
    # irreversibili (mai i dati): email, telefono, codice fiscale, P.IVA e il CIN degli
    # annunci -- CIN e codice fiscale li rilascia lo Stato, non si cambiano con una mail nuova.
    if reg is not None and hasattr(reg, "deposita_impronte"):
        cin, cin_non_letti = [], []
        for s in slugs:
            try:
                d = cat.dettaglio(s) if (cat is not None and hasattr(cat, "dettaglio")) else None
                if isinstance(d, dict) and d.get("cin"):
                    cin.append(str(d["cin"]))
            except Exception:
                # ⛔ NON SI INGOIA IN SILENZIO (2026-08-01). Qui si legge il CIN, cioe'
                # l'impronta che impedisce a un host di cancellarsi e ri-registrarsi per
                # riprendersi i 90 giorni a commissione zero. Se la lettura fallisce e
                # nessuno lo sa, quel buco resta aperto per sempre. Il `pass` nudo di prima
                # nascondeva anche i DIFETTI: nessun mutante di queste righe era uccidibile
                # dall'esterno, perche' qualunque cosa andasse storta finiva nello stesso
                # silenzio. L'isolamento resta (gli altri alloggi si leggono lo stesso):
                # cambia solo che ora il fallimento si vede.
                cin_non_letti.append(s)
                logger.warning("erasure: CIN non letto per %s (ISOLATO)", s, exc_info=True)
        if cin_non_letti:
            rep["cin_non_letti"] = cin_non_letti
        rep["impronte_depositate"] = _safe(lambda h: reg.deposita_impronte(h, extra=cin), host_id)

    # --- cancella in ordine sicuro ---
    # I confronti coi prezzi degli altri siti (voce 434) per PRIMI e SENZA `_safe`: portano solo il
    # nome della casa, e tolte le case non li trova piu' nessuno. Se non si cancellano ci si ferma
    # qui, con tutto il resto ancora al suo posto, e si riprova.
    parita = getattr(sistema, "parita", None)
    if hasattr(parita, "cancella_alloggio"):
        rep["cancellati"]["parita"] = sum(parita.cancella_alloggio(s) for s in slugs)
    if inv is not None and hasattr(inv, "cancella_alloggio"):
        rep["cancellati"]["inventario"] = sum(_safe(inv.cancella_alloggio, s) for s in slugs)
    if cat is not None and hasattr(cat, "cancella_alloggi_host"):
        rep["cancellati"]["alloggi"] = _safe(cat.cancella_alloggi_host, host_id)
    if msg is not None and hasattr(msg, "cancella_messaggi_host"):
        rep["cancellati"]["messaggi"] = _safe(msg.cancella_messaggi_host, host_id)
    # ⛔ Qui c'era un passo «referral» protetto da `hasattr(viral, "cancella_host")`: quel
    # metodo NON esiste su `ViralLoopEngine`, quindi il ramo non scattava mai e il rapporto
    # usciva senza nominarlo (misurato il 2026-09-14). Tolto: un passo che finge di esserci
    # e' peggio di un passo che manca, perche' nasconde che `viral.db` resta da decidere.
    # Lo sorveglia `test_nessun_hasattr_di_fase156_punta_a_un_metodo_che_il_sistema_VERO_non_ha`.
    if reg is not None and hasattr(reg, "cancella_host"):
        rep["cancellati"]["host"] = _safe(reg.cancella_host, host_id)
    # ⛔ IL CALENDARIO ESTERNO, che non vedeva nessuno. La tabella `ical_feed` porta
    # `alloggio_id` e `url` e NESSUN host_id — e l'host_id e' l'unico ago che cerca la
    # scansione degli archivi veri qui sotto. Quindi quella riga non veniva cancellata E non
    # veniva nemmeno DICHIARATA: il rapporto usciva `ok=True` con dentro l'indirizzo privato
    # del calendario Airbnb dell'host, cioe' alla persona si rispondeva «fatto». Misurato il
    # 2026-09-12 partendo dalla rotta vera. E' la stessa forma del buco che questo file
    # dichiara di aver chiuso — «un archivio nuovo viene saltato in silenzio» — chiusa per
    # gli archivi che nominano l'host, rimasta aperta per quelli che lo nominano di sbieco,
    # attraverso lo slug del suo alloggio. Si passa dagli `slugs`, che qui sono gia' noti.
    # ⛔ `_safe` non va bene qui: `rimuovi` torna un bool, e `_safe` converte i bool in 0.
    # ⛔ E SOLO SE L'HOST AVEVA ALLOGGI: `ical_feed` e' per alloggio, quindi un host senza
    # alloggi non ha feed, e il rapporto non deve nominare un archivio che non c'era motivo
    # di guardare — e' la stessa regola di tutti gli altri passi, e la pretende
    # `test_archivi_SENZA_METODI_non_fanno_esplodere_e_restano_DICHIARATI_come_dubbi`, che
    # e' diventata rossa al primo tentativo e aveva ragione lei.
    if slugs:
        try:
            from fase203_ical_orologio import archivio_di
            _feed = archivio_di(sistema)
            _tolti = 0
            for _slug in slugs:
                for _riga in (_feed.elenco(_slug) or []):
                    if _feed.rimuovi(_slug, _riga.get("url")):
                        _tolti += 1
            rep["cancellati"]["ical_feed"] = _tolti
        except Exception:
            logger.warning("erasure: cancellazione dei feed iCal fallita (ISOLATA)",
                           exc_info=True)

    # --- VERIFICA: ricontrolla OGNI archivio (deve essere 0) ---
    residui: Dict[str, int] = {}
    if cat is not None and hasattr(cat, "conta_alloggi_host"):
        residui["alloggi"] = _safe(cat.conta_alloggi_host, host_id)
    if inv is not None and hasattr(inv, "conta_alloggio"):
        residui["inventario"] = sum(_safe(inv.conta_alloggio, s) for s in slugs)
    if msg is not None and hasattr(msg, "conta_messaggi_host"):
        residui["messaggi"] = _safe(msg.conta_messaggi_host, host_id)
    if reg is not None and hasattr(reg, "esiste_host"):
        # il secondo `hasattr` che stava qui controllava la STESSA cosa dell'`if` qui sopra:
        # ramo morto, irraggiungibile. Tolto il 2026-08-01 (lo aveva scovato la mutazione,
        # che ci sbatteva contro un mutante impossibile da uccidere perche' impossibile da
        # raggiungere). Meno codice = meno posti dove nascondersi.
        residui["host"] = 1 if reg.esiste_host(host_id) else 0

    rep["residui"] = residui
    rep["verificato_archivi"] = list(residui.keys())

    # --- E ADESSO IL CONTROLLO CHE NON DIPENDE DA QUESTA LISTA ---------------------
    # ⛔ PERCHE' NON BASTAVA QUELLO SOPRA. Gli archivi qui sopra sono nominati A MANO
    # dentro questo file, e questo file DICHIARA di essere resiliente: opera solo sugli
    # archivi che espongono i metodi giusti, cosi' «aggiungere un archivio nuovo non
    # richiede toccare questo file». Letta dal lato in cui morde: un archivio nuovo viene
    # saltato IN SILENZIO e il rapporto dice `ok=True` lo stesso. Misurato il 2026-09-12
    # percorrendo il giro intero (`collaudi/esame_oblio.py`): il dato della persona era
    # rimasto in un archivio che questa lista non nomina, e il rapporto diceva ok=True.
    # ⇒ Qui non si chiede a una lista: si guarda negli archivi VERI, contati come li conta
    # la produzione (i file `*.db` della cartella dati, stesso criterio di fase202).
    rimasto = _dove_e_rimasto(sistema, host_id)
    sporchi = rimasto.get("sporchi", {})
    rep["archivi_totali"] = rimasto.get("totali", 0)
    rep["archivi_sporchi"] = sporchi
    trattenuti: Dict[str, Dict[str, str]] = {}
    non_dichiarati: Dict[str, List[str]] = {}
    for _nome, _tabelle in sporchi.items():
        _con_legge = {t: TRATTENUTI_PER_LEGGE[t] for t in _tabelle
                      if t in TRATTENUTI_PER_LEGGE}
        _senza = [t for t in _tabelle if t not in TRATTENUTI_PER_LEGGE]
        if _con_legge:
            trattenuti[_nome] = _con_legge
        if _senza:
            non_dichiarati[_nome] = _senza
    rep["trattenuti_per_legge"] = trattenuti
    rep["sporchi_non_dichiarati"] = non_dichiarati
    if rimasto.get("motivo"):
        # Senza cartella dati (archivi in memoria) la scansione non si puo' fare: si
        # DICHIARA, e chi legge il rapporto lo vede. ⛔ Ma NON si trasforma in un rosso:
        # legandoci `ok` (primo tentativo del 2026-09-12) ogni sistema in memoria usciva
        # `ok=False` — nove guardie sane diventate rosse, cioe' un falso allarme, che e' un
        # difetto quanto un allarme mancato (regola ferrea 10). «Non eseguito» e' una terza
        # cosa: non e' «pulito» e non e' «sporco», e va detta con la sua parola.
        rep["scansione_non_eseguita"] = rimasto["motivo"]
        # ⛔ `info`, non `warning`: non e' un allarme su un passo fallito — di quelli la
        # guardia `test_ogni_guasto_ISOLATO_lascia_la_traccia_dell_errore` pretende
        # giustamente la traccia dell'eccezione, e la mia riga non ne ha nessuna perche'
        # non e' successo niente di male. Scriverla come allarme rendeva rossa una guardia
        # sana: il livello sbagliato non e' un dettaglio, e' un'informazione falsa.
        logger.info("OBLIO | host %s | scansione degli archivi veri NON eseguita (%s): "
                    "`ok` parla solo dei controlli mirati",
                    _mascherato(host_id), rimasto["motivo"])
    rep["ok"] = (bool(residui)
                 and all(v == 0 for v in residui.values())
                 and not rep["sporchi_non_dichiarati"])
    if rep["sporchi_non_dichiarati"]:
        logger.error("OBLIO INCOMPLETO | host %s | il dato e' rimasto in %d archivi che "
                     "NESSUNA legge dichiara di trattenere (su %d): %s",
                     _mascherato(host_id), len(rep["sporchi_non_dichiarati"]),
                     rep["archivi_totali"], sorted(rep["sporchi_non_dichiarati"]))
    return rep


def _mascherato(host_id: Any) -> str:
    """Un identificativo sicuro da scrivere nel registro: il registro dell'oblio non deve
    diventare il posto dove il dato sopravvive.
    ⛔ E non puo' contenere a-capo: l'host_id arriva dal CORPO della richiesta (vedi
    `ERASURE FORZATA` sopra), e i primi 3 e gli ultimi 2 caratteri tenuti in chiaro bastano a
    fabbricare una riga finta (CodeQL #233 #234). Stessa forma riconosciuta di quella riga."""
    t = str(host_id or "").replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\r")
    return (t[:3] + "***" + t[-2:]) if len(t) > 6 else "***"


def _dove_e_rimasto(sistema: Any, host_id: Any) -> Dict[str, Any]:
    """Gli archivi VERI in cui l'identificativo della persona compare ancora, cercato in
    ogni tabella e in ogni colonna di testo. Isolato: non solleva mai, e un archivio che
    non si legge finisce fra i motivi, mai fra i puliti.

    ⚠️ LIMITE DICHIARATO: cerca l'identificativo dell'host, non ogni dato che lo riguarda —
    una riga che lo nomina in altro modo non viene vista. E' un pavimento, non un soffitto:
    quello che trova e' rimasto per certo.

    ⛔ DUE CECITA' CHIUSE IL 2026-09-14, misurate dal censimento delle 21 tabelle:
    (1) per FORMA — l'identificativo dentro un token `<base64>.<firma>` (i codici invito di
    fase76 finiscono cosi' in `referral_eventi.codice`) non e' una sottostringa in chiaro,
    e la scansione diceva «pulito»: ora il payload si decodifica (non serve nessuna chiave)
    e si cerca anche li'; (2) per ESTENSIONE — il programma inviti di fase109 non e' un
    `.db` ma un file JSON (`config.file_referral`), e `glob("*.db")` non lo apriva mai:
    ora si legge anche quello, con il nome del file come nome dell'archivio."""
    import base64 as _b64
    import glob as _glob
    import os as _os
    import re as _re
    import sqlite3 as _sq
    ago = str(host_id or "")
    if not ago:
        return {"sporchi": {}, "totali": 0, "motivo": "host_id vuoto"}
    _b64_ok = _re.compile(r"^[A-Za-z0-9_-]{16,}=*$")

    def _contiene(valore: str) -> bool:
        if ago in valore:
            return True
        testa = valore.split(".", 1)[0]
        if not _b64_ok.match(testa):
            return False
        try:
            dentro = _b64.urlsafe_b64decode(testa + "=" * (-len(testa) % 4))
        except Exception:
            return False
        return ago.encode("utf-8") in dentro
    fin = getattr(getattr(sistema, "config", None), "db_finanza", "") or ""
    if fin in ("", ":memory:"):
        return {"sporchi": {}, "totali": 0,
                "motivo": "archivi in memoria: la scansione non e' possibile"}
    dir_dati = _os.path.dirname(fin)
    sporchi: Dict[str, List[str]] = {}
    totali = 0
    for percorso in sorted(_glob.glob(_os.path.join(dir_dati, "*.db"))):
        totali += 1
        nome = _os.path.basename(percorso)
        try:
            con = _sq.connect("file:%s?mode=ro" % percorso, uri=True)
            con.row_factory = _sq.Row
        except _sq.Error:
            sporchi.setdefault(nome, []).append("(archivio illeggibile: non giudicato)")
            continue
        try:
            tabelle = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'")]
            for t in tabelle:
                try:
                    # ⛔ Cio' che si interpola e' un NOME DI TABELLA letto da `sqlite_master`
                    # dell'archivio stesso, virgolettato e con le virgolette raddoppiate:
                    # nessun dato dell'utente entra nel testo della query, e l'identificativo
                    # cercato passa come parametro piu' sotto. Stessa lettura una per una
                    # prescritta da `ruff.toml` e gia' usata in `fase202`, che mette
                    # ENTRAMBI i silenziatori — il solo `noqa` zittisce ruff e lascia bandit
                    # a gridare, e la CI se n'e' accorta il 2026-09-12.
                    q = 'SELECT * FROM "%s"' % t.replace('"', '""')  # nosec B608  # noqa: S608
                    for r in con.execute(q):
                        if any(isinstance(r[k], str) and _contiene(r[k]) for k in r.keys()):
                            sporchi.setdefault(nome, []).append(t)
                            break
                except _sq.Error:
                    sporchi.setdefault(nome, []).append("(tabella %s illeggibile)" % t)
        except _sq.Error:
            sporchi.setdefault(nome, []).append("(archivio illeggibile: non giudicato)")
        finally:
            con.close()
    # Il programma inviti su file (fase109): un archivio a tutti gli effetti, con il nome
    # del file come nome — ed e' quel nome che `TRATTENUTI_PER_LEGGE` deve dichiarare.
    fr = getattr(getattr(sistema, "config", None), "file_referral", "") or ""
    if fr and _os.path.exists(fr):
        totali += 1
        nome = _os.path.basename(fr)
        try:
            with open(fr, encoding="utf-8") as f:
                if _contiene(f.read()):
                    sporchi.setdefault(nome, []).append(nome)
        except OSError:
            sporchi.setdefault(nome, []).append("(archivio illeggibile: non giudicato)")
    return {"sporchi": {k: sorted(set(v)) for k, v in sporchi.items()}, "totali": totali,
            "motivo": ""}
