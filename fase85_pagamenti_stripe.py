"""
CORE_AUTO - Fase 85: Provider Pagamento Stripe (l'ultimo pezzo del money-path).

Finora la prenotazione (concierge fase59) conferma e blocca l'inventario, ma NON incassa:
il `link_pagamento` era un'astrazione iniettabile mai cablata. Questo modulo la riempie
con Stripe Checkout, a ZERO dipendenze (chiamata REST via urllib stdlib - niente libreria
`stripe`). E' GATED dalla chiave: se la chiave non c'e', il sistema si comporta come ora
(nessun link); appena metti STRIPE_SECRET_KEY, ogni prenotazione produce un link di
pagamento reale - SENZA toccare il codice.

Il prezzo arriva GIA' firmato dal CORE (fase59, mai dall'IA) e qui viene solo passato a
Stripe in CENTESIMI interi (unit_amount). Riferimento e email viaggiano nei metadata per
la riconciliazione. La chiamata e' ISOLATA: se Stripe e' giu', `crea_link` ritorna None e
la prenotazione resta valida (il link si rigenera) - non si propaga mai un errore.

VINCITRICE DEL BENCHMARK (4 modi di cablare i pagamenti):
  V3 'provider iniettato gated da env + chiamata REST stdlib isolata'. Zero dipendenze,
  accensione senza modifiche, fail-safe. Le altre perdono: V1 'libreria stripe' = una
  dipendenza in piu' (contro "zero spese/dipendenze"); V2 'hardcode la chiave' = segreto
  nel codice; V4 'redirect lato client' = il prezzo passerebbe dal browser (manomettibile).

SOPRAVVIVENZA TOTALE: `crea_link` non solleva MAI (eccezione -> None); cents non validi ->
None; `fetch` iniettabile (test deterministici senza chiamare Stripe davvero); nessuna
chiave -> provider non creato. Denaro in centesimi interi.
"""
from __future__ import annotations

import datetime
import http.client
import io
import json
import logging
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("core_auto.pagamenti_stripe")

# g10-v6: la pausa prima dell'UNICO ritentativo della creazione di una pagina, la stessa della
# libreria ufficiale di Stripe (stripe-python, `HTTPClient.INITIAL_DELAY`).
_PAUSA_PRIMA_DEL_RITENTATIVO = 0.5
# g10-v6: quanto aspetta OGNI tentativo di creare una pagina (le altre chiamate: 15 s). Il conto:
# rilettura del calendario prima della conferma (fase203, 5 s) + due tentativi + la pausa = 25,5 s,
# sotto i 30 s di `proxy_read_timeout` di nginx. Lo tiene la prova
# `test_i_due_tentativi_stanno_dentro_l_attesa_di_nginx`.
ATTESA_PAGINA_SECONDI = 10

# CARICO-3 (15/12, «autorizzato» del fondatore per i lavori del carico): LA RISERVA DELLE
# CONNESSIONI A STRIPE. `urlopen` apriva una connessione cifrata nuova a OGNI domanda (una
# notifica ne fa 4-5): sotto carico i fili restavano fermi ad aprirle (esame del carico, giro
# 49495598111: 96 notifiche su 1071 oltre i 10 s di Stripe; pile: 2664 su ~2800 fotografie in
# `socket.create_connection`). Come la libreria ufficiale (stripe-python 11.4, `RequestsClient`:
# una sessione che riusa le connessioni), ma con la sola libreria standard: l'immagine di
# produzione non installa niente. Una connessione la usa un filo alla volta (la si toglie
# dalla riserva per usarla); ferma da piu' di `_RISERVA_FERMA_S` si butta, prima che Stripe la
# chiuda da se' (la libreria Ruby di Stripe le tiene 30 s). Guardia: `TestCarico3...` in
# test_fase85_pagamenti_stripe.
_RISERVA_STRIPE: List[Tuple[str, Any, float]] = []    # (host, connessione, libera da quando)
_RISERVA_LOCK = threading.Lock()
_RISERVA_MAX = 16
# Il TETTO: mai piu' di `_RISERVA_MAX` domande a Stripe insieme; chi arriva dopo aspetta una
# connessione libera (come la riserva «a blocco» di urllib3) invece di aprirne un'altra. Senza,
# sul PC sotto carico: fino a 100 domande aperte insieme, tutte ferme ad APRIRE connessioni.
_RISERVA_POSTI = threading.BoundedSemaphore(_RISERVA_MAX)
_RISERVA_FERMA_S = 20
_CONTESTO_TLS: List[ssl.SSLContext] = []              # uno solo: costruirlo legge i certificati


def _contesto_tls() -> ssl.SSLContext:
    with _RISERVA_LOCK:
        if not _CONTESTO_TLS:
            _CONTESTO_TLS.append(ssl.create_default_context())
        return _CONTESTO_TLS[0]


def _connessione_nuova(host: str) -> Any:
    return http.client.HTTPSConnection(host, timeout=15, context=_contesto_tls())


def _prendi_connessione(host: str) -> Tuple[Any, bool]:
    """-> (connessione, riusata). La piu' recente fra quelle libere dello stesso host; quelle
    ferme da troppo si chiudono."""
    adesso = time.monotonic()
    trovata = None
    vecchie = []
    with _RISERVA_LOCK:
        for i in range(len(_RISERVA_STRIPE) - 1, -1, -1):
            h, conn, libera_da = _RISERVA_STRIPE[i]
            if adesso - libera_da >= _RISERVA_FERMA_S:
                vecchie.append(_RISERVA_STRIPE.pop(i)[1])
            elif trovata is None and h == host:
                trovata = _RISERVA_STRIPE.pop(i)[1]
    for conn in vecchie:
        conn.close()
    if trovata is not None:
        return trovata, True
    return _connessione_nuova(host), False


def _rimetti_connessione(host: str, conn: Any) -> None:
    # Piena non puo' diventare: le connessioni vive sono al piu' quanti i posti del tetto.
    with _RISERVA_LOCK:
        _RISERVA_STRIPE.append((host, conn, time.monotonic()))

# ⛔ IL BLOCCO SULLA CARTA (consegne 19, 2026-09-28, «autorizzato» del fondatore). Il link chiede
# a Stripe di AUTORIZZARE la carta senza incassare quando le 48 ore di ripensamento possono
# servire: un annullo prima dell'incasso costa zero, un rimborso dopo costa la commissione di
# Stripe, che non la restituisce (docs.stripe.com/refunds) e che per l'art. 6-ter paghiamo noi.
# Misurato su Stripe di prova il 28/9: blocco `requires_capture` senza movimenti di saldo,
# annullo `canceled` con zero movimenti, incasso `succeeded` con la sua commissione.
# SEI GIORNI, e il conto e' questo: il diritto alle 48 ore chiede l'arrivo a >= 3 giorni nel fuso
# dell'alloggio (fase83 `_entro_ripensamento`); dentro le 48 ore la data cambia al massimo DUE
# volte; e qui si conta col giorno UTC, che dal fuso dell'alloggio dista al piu' UN giorno.
# 3 + 2 + 1 = 6: con l'arrivo ad almeno 6 giorni, OGNI cancellazione dentro la finestra ha
# diritto al rimborso pieno, quindi il blocco si chiude sempre con un annullo, mai con un incasso
# parziale. E l'autorizzazione dura 7 giorni (docs.stripe.com/payments/place-a-hold-on-a-payment-
# method, transazioni avviate dal cliente): l'incasso a fine finestra (48 ore) ci sta dentro.
GIORNI_MINIMI_BLOCCO = 6

# I METODI CHE REGGONO IL BLOCCO (consegne 35, 2026-10-03, «autorizzato» del fondatore). Il 3/10
# il fondatore ha pagato con Link un arrivo a 7 giorni ed e' stato incassato SUBITO: il blocco era
# chiesto solo per la carta. Regola del fondatore: nelle 48 ore, dal voucher, la cancellazione deve
# essere immediata su ogni metodo. Quindi con il blocco la cassa propone SOLO questi, e lo chiede su
# OGNUNO. Sono i metodi accesi sul conto (letti dall'API il 3/10) che Stripe dichiara capaci di
# blocco («Manual capture», docs.stripe.com/payments/payment-method-support, e le pagine di
# satispay e amazon-pay); Apple Pay e Google Pay passano dentro «card». Misurato su Stripe di prova
# (versione 2026-05-27, la stessa del conto vivo): un valore fuori dalla lista di Stripe fa
# rifiutare la sessione (400); con usd, gbp e jpy Stripe toglie da solo i metodi che non vanno.
METODI_COL_BLOCCO = ("card", "link", "klarna", "amazon_pay", "satispay")


def blocco_sulla_carta(check_in: Any, *, oggi: Optional[datetime.date] = None) -> bool:
    """Vero se il pagamento di una prenotazione con questo arrivo va BLOCCATO sulla carta invece
    che incassato subito. Una data che non si legge dice False: si resta sul flusso di sempre
    (incasso subito), che e' quello provato da mesi."""
    if not isinstance(check_in, str):
        return False
    try:
        arrivo = datetime.date.fromisoformat(check_in)
    except ValueError:
        return False
    oggi = oggi or datetime.datetime.now(datetime.timezone.utc).date()
    return (arrivo - oggi).days >= GIORNI_MINIMI_BLOCCO


def _motivo_errore(exc: BaseException) -> str:
    """Il motivo di un fallimento verso Stripe con codice e messaggio (regola ferrea 9): «HTTP Error
    400» da solo non distingue «gia' incassato» da «autorizzazione scaduta», che hanno rimedi
    opposti. Il corpo della risposta d'errore si legge TUTTO dentro un `try`: una diagnostica che
    solleva e' peggio di nessuna (la lezione di fase101, 2026-08-08)."""
    try:
        testo = "%s: %s" % (exc.__class__.__name__, exc)
    except Exception:
        testo = exc.__class__.__name__
    try:
        leggi = getattr(exc, "read", None)
        if callable(leggi):
            err = (json.loads(leggi().decode("utf-8", "replace") or "{}") or {}).get("error")
            if isinstance(err, dict) and (err.get("code") or err.get("message")):
                testo += " | codice: %s | messaggio: %s" % (err.get("code") or "-",
                                                             err.get("message") or "-")
    except Exception:
        # Un corpo che non si legge (un proxy, una pagina HTML) si DICE, non si tace: e' un
        # osservabile anche lui (ferrea 9), e un `pass` qui lo cancellerebbe (bandit B110).
        testo += " | corpo dell'errore illeggibile"
    return testo


def _in_breve(x: Any) -> str:
    """F12 (11/11, security-reviewer): di una risposta inattesa di Stripe, nel motivo (che finisce
    nel registro) va solo COSA e' arrivato -- id, tipo, stato -- mai l'oggetto intero, che porta i
    dati dell'ospite (email, nome, indirizzo). Un errore di Stripe tiene codice e messaggio
    (regola ferrea 9)."""
    if not isinstance(x, dict):
        return type(x).__name__

    def _v(v: Any, n: int = 80) -> str:
        return str(v)[:n] if isinstance(v, (str, int, float)) else type(v).__name__
    err = x.get("error")
    if isinstance(err, dict):
        return "{error code=%s message=%s}" % (_v(err.get("code")), _v(err.get("message"), 200))
    return "{id=%s object=%s status=%s}" % tuple(_v(x.get(k)) for k in ("id", "object", "status"))


_NUMERO_DELLA_PAGINA = re.compile(r"cs_[A-Za-z0-9_]+")


def _e_una_pagina(numero: Any) -> bool:
    """Il numero di una pagina di pagamento (Checkout Session, `cs_...`): solo quello va
    nell'indirizzo di Stripe e si salva col blocco. GRUPPO H (11/11): era scritto in quattro
    copie come `len > 3` (`> 3` -> `!= 3` sopravviveva: S1, S2, S15), e in altri sei punti col
    solo `startswith("cs_")`. Ora un controllo solo, con la forma dei numeri veri di Stripe
    (`cs_test_...`, `cs_live_...`: lettere, cifre, `_`): nient'altro entra nell'indirizzo che
    parte con la nostra chiave -- `cs_../../customers` passava (security-reviewer)."""
    return isinstance(numero, str) and _NUMERO_DELLA_PAGINA.fullmatch(numero) is not None


# `\A`: con `fullmatch` non cambia niente, ma CodeQL per Python non sa che `fullmatch` parte
# dall'inizio e senza `\A` la segnala come polynomial-redos (allarme #243, 25/11).
_NUMERO_DI_STRIPE = re.compile(r"\A[a-z]+_[A-Za-z0-9_]+")


def _e_un_numero_di_stripe(numero: Any, prefisso: str = "") -> bool:
    """I4 (12/11): ogni altro numero che entra in un indirizzo di Stripe (`pi_`, `ch_`, `txn_`,
    `seti_`, anche quelli letti da una risposta) ha la forma dei numeri veri -- lettere
    minuscole, `_`, poi solo lettere, cifre e `_` -- e il prefisso atteso. Il solo
    `startswith("pi_")` lasciava entrare `pi_x/../../customers`, come `_e_una_pagina` per i `cs_`."""
    return (isinstance(numero, str) and numero.startswith(prefisso)
            and _NUMERO_DI_STRIPE.fullmatch(numero) is not None)


def _esito_sconosciuto(exc: BaseException) -> bool:
    """⛔ PILASTRO ZERO (19/10/2026). Una chiamata a Stripe finita in errore ha l'esito SCONOSCIUTO
    -- puo' essere stata ESEGUITA -- salvo un rifiuto certo: una risposta 4xx, tranne 409 (la
    stessa chiave e' ancora in lavorazione). Timeout, connessione caduta, 5xx e una risposta che
    non si legge restano sconosciuti (docs.stripe.com/error-low-level, letta il 19/10/2026:
    «Considera indeterminato l'esito di una richiesta che restituisce 500»). Il codice si legge
    da `code` come fa la diagnostica di `_post` (l'HTTPError vero e gli errori finti delle prove),
    dentro un `try`: nel dubbio e' sconosciuto, perche' un rifiuto inventato fa pagare due volte.
    Sta QUI dal 25/10 (pacco 1): la usano il bonifico (fase101, che la importa) e il rimborso."""
    try:
        if _e_non_partita(exc):                             # niente e' uscito (`_non_partita`)
            return False
        codice = getattr(exc, "code", None)
        return not (isinstance(codice, int) and not isinstance(codice, bool)
                    and 400 <= codice < 500 and codice != 409)
    except Exception:
        return True


def _non_partita(motivo: str) -> urllib.error.URLError:
    """Un errore di rete per una domanda che NON e' partita verso Stripe (nessuna connessione
    aperta, niente mandato): per `_esito_sconosciuto` e' un esito certo, non un allarme."""
    errore = urllib.error.URLError(motivo + ": niente e' partito")
    errore.non_partita = True  # type: ignore[attr-defined]
    return errore


def _e_non_partita(exc: BaseException) -> bool:
    """Solo fra gli attributi dell'errore: un `HTTPError` senza corpo gira i nomi sconosciuti
    al file che non ha ed esplode (KeyError 'file', misurato su Python 3.9)."""
    return getattr(exc, "__dict__", {}).get("non_partita") is True

STRIPE_URL = "https://api.stripe.com/v1/checkout/sessions"
RIMBORSI_URL = "https://api.stripe.com/v1/refunds"
# Le tre tappe per sapere quanto si e' preso Stripe DAVVERO (vedi `commissione_effettiva`):
# pagamento -> addebito -> movimento di saldo, dove vive il campo `fee`.
PAGAMENTI_URL = "https://api.stripe.com/v1/payment_intents"
ADDEBITI_URL = "https://api.stripe.com/v1/charges"
MOVIMENTI_URL = "https://api.stripe.com/v1/balance_transactions"


def _intero_pos(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


class ProviderStripe:
    """Crea una Checkout Session Stripe. `fetch(url, body_bytes, headers) -> dict` e'
    iniettabile (default: urllib reale) per testare senza chiamare Stripe."""

    def __init__(self, secret_key: str, success_url: str, cancel_url: str, *,
                 valuta: str = "eur",
                 fetch: Optional[Callable[[str, Optional[bytes], Dict[str, str]],
                                          Dict[str, Any]]]
                 = None) -> None:
        self._key = secret_key
        self._ok = success_url
        self._ko = cancel_url
        self._valuta = (valuta or "eur").lower()
        self._fetch = fetch or self._fetch_reale

    def crea_link(self, dati: Dict[str, Any]) -> Optional[str]:
        """Da un dict prenotazione (prezzo_guest_cents, riferimento, email) -> URL di
        pagamento Stripe, o None (chiave/cents invalidi o Stripe non raggiungibile)."""
        sessione = self.crea_sessione(dati)
        return sessione["url"] if sessione else None

    def crea_sessione(self, dati: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """Come `crea_link`, ma torna {'url', 'id'}: il NUMERO della pagina (`cs_...`) serve allo
        spazzino per chiuderla quando scade il blocco della stanza (piano dei 2 minuti, 11/11).
        Un numero che non e' di una sessione resta '' (chi lo legge non puo' chiuderla)."""
        try:
            if not isinstance(dati, dict):
                return None
            # addebita il TOTALE (soggiorno + tassa di soggiorno); fallback al solo soggiorno
            cents = dati.get("totale_cents")
            if not _intero_pos(cents):
                cents = dati.get("prezzo_guest_cents")
            if not _intero_pos(cents):
                return None
            ref = str(dati.get("riferimento", ""))
            # VALUTA della PRENOTAZIONE (like-for-like): l'host prezza in X -> l'ospite paga X.
            # Senza questo si addebitava sempre nella valuta FISSA del provider (EUR) anche su
            # annunci JPY/USD/GBP -> valuta sbagliata e importo errato (bug provato). Fallback
            # alla valuta del provider se la prenotazione non la specifica.
            valuta = dati.get("valuta")
            valuta = valuta.lower() if isinstance(valuta, str) and valuta.strip() else self._valuta
            import time as _t
            # scadenza sessione: default 30 min (instant-book, minimo Stripe). Il chiamante può
            # chiedere di più via 'scade_secondi' (es. su-richiesta approvata: il cliente non è
            # online, gli si dà fino a ~24h — massimo Stripe). Clamp nei limiti Stripe.
            scade_sec = dati.get("scade_secondi")
            if not (isinstance(scade_sec, int) and not isinstance(scade_sec, bool)):
                scade_sec = 1800
            scade_sec = max(1800, min(86100, scade_sec))
            scade_at = int(_t.time()) + scade_sec
            params: List[Tuple[str, str]] = [
                ("mode", "payment"),
                ("expires_at", str(scade_at)),   # urgenza + auto-scadenza allineata all'hold stanza
                ("success_url", self._ok or "https://bookinvip.com/grazie.html"),
                ("cancel_url", self._ko or "https://bookinvip.com/annullato.html"),
                ("line_items[0][quantity]", "1"),
                ("line_items[0][price_data][currency]", valuta),
                ("line_items[0][price_data][unit_amount]", str(cents)),
                ("line_items[0][price_data][product_data][name]",
                 "BookinVIP " + (ref or "prenotazione")),
                ("client_reference_id", ref),
                ("metadata[riferimento]", ref),
            ]
            # IL BLOCCO, metodo per metodo (vedi METODI_COL_BLOCCO): `allowed_payment_method_types`
            # e' un FILTRO sui metodi idonei (un metodo spento sul conto sparisce invece di far
            # fallire la cassa), e il blocco si chiede per OGNI metodo proposto: chiesto solo per
            # la carta, Link e gli altri incassavano subito. Senza blocco la cassa resta com'era.
            if blocco_sulla_carta(dati.get("check_in")):
                for i, metodo in enumerate(METODI_COL_BLOCCO):
                    params.append(("allowed_payment_method_types[%d]" % i, metodo))
                    params.append(("payment_method_options[%s][capture_method]" % metodo,
                                   "manual"))
            email = dati.get("email")
            if isinstance(email, str) and "@" in email:
                params.append(("customer_email", email))
            from urllib.parse import urlencode
            resp = self._crea_pagina(urlencode(params).encode("utf-8"))
            url = resp.get("url") if isinstance(resp, dict) else None
            if not (isinstance(url, str) and url):
                return None
            cs: Any = resp.get("id")
            return {"url": url, "id": cs if _e_una_pagina(cs) else ""}
        except Exception:
            logger.warning("Stripe: creazione link fallita (ISOLATA -> None)",
                           exc_info=True)
            return None

    def _crea_pagina(self, body: bytes) -> Any:
        """g10-v6 (1/12): crea la pagina di pagamento con una CHIAVE ANTI-DOPPIONE nuova
        (`Idempotency-Key`, uuid4 senza dati dell'ospite) e, se l'esito e' SCONOSCIUTO (rete,
        risposta illeggibile, 409, 5xx: `_esito_sconosciuto`), la richiede UNA volta con la stessa
        chiave e lo stesso corpo: se la prima era nata, Stripe ridà QUELLA (docs.stripe.com/api/
        idempotent_requests: «Retries with the same key return the saved response»), e l'ospite
        riceve la pagina invece di un errore. Prima, con un tentativo solo e senza chiave, la pagina
        nata durante un timeout restava aperta senza che nessuno ne avesse l'indirizzo. Un rifiuto
        certo (4xx tranne 409) non si ritenta: ripetuto, sarebbe rifiutato uguale. Prima del codice
        decide l'intestazione `Stripe-Should-Retry` di Stripe, se c'e' (un 500 salvato con la
        chiave torna uguale: Stripe lo dice con `false`). Il guasto del ritentativo sale a chi
        chiama, che lo scrive e ritorna None come prima; la chiave sta nel WARNING, perche' una
        pagina forse nata si ritrova su Stripe solo da quella. Le regole sono quelle della
        libreria ufficiale (stripe-python `_should_retry`), con la sua prima pausa. Ogni tentativo
        aspetta al massimo ATTESA_PAGINA_SECONDI (vedi il conto la' sopra). Misurato su Stripe di
        prova il 1/12: la stessa chiave col corpo identico ridà la stessa pagina
        (`Idempotent-Replayed: true`), un corpo diverso e' rifiutato (`idempotency_error`), e una
        scadenza fino a 60 s sotto i 30 minuti e' accettata (120 s no): il corpo del ritentativo,
        con la scadenza calcolata prima del primo tentativo, resta valido."""
        chiave = "pagina-" + uuid.uuid4().hex
        headers = {"Authorization": "Bearer " + self._key,
                   "Content-Type": "application/x-www-form-urlencoded",
                   "Idempotency-Key": chiave}
        try:
            return self._fetch(STRIPE_URL, body, headers)
        except Exception as exc:
            try:
                consiglio = str(exc.headers.get("Stripe-Should-Retry") or "")  # type: ignore[attr-defined]
            except Exception:
                consiglio = ""
            if consiglio == "false" or (consiglio != "true" and not _esito_sconosciuto(exc)):
                raise
            logger.warning("Stripe | codice: pagina_ritentata | chiave: %s | messaggio: creazione "
                           "della pagina di pagamento senza esito, la richiedo UNA volta con la "
                           "stessa chiave -> %s", chiave,
                           _motivo_errore(exc).replace("\r", "\\r").replace("\n", "\\n"))
        time.sleep(_PAUSA_PRIMA_DEL_RITENTATIVO)
        return self._fetch(STRIPE_URL, body, headers)

    def chiudi_sessione(self, sessione: Any) -> Dict[str, Any]:
        """PIANO DEI 2 MINUTI, pezzo 3 (11/11): chiude la pagina di pagamento (POST .../expire)
        prima che la stanza si liberi. {'ok', 'stato', 'motivo'}: 'expired' = chiusa, da li' non
        puo' piu' arrivare un pagamento; 'complete' = l'ospite ha GIA' pagato; ok=False = NON LO
        SO (rete, 5xx, risposta illeggibile). Misurato su Stripe di prova (11/11): una sessione
        aperta risponde 200 'expired', una non aperta 400; dopo un rifiuto certo si rilegge la
        sessione per sapere com'e'. Il corpo non e' vuoto apposta: vuoto, `_fetch` fa una GET."""
        if not _e_una_pagina(sessione):
            return {"ok": False, "stato": "", "motivo": "sessione_assente"}
        intestazione = {"Authorization": "Bearer " + self._key}
        rifiuto = ""
        try:
            try:
                s = self._fetch(STRIPE_URL + "/" + sessione + "/expire",
                                b"expand[]=payment_intent",
                                dict(intestazione,
                                     **{"Content-Type": "application/x-www-form-urlencoded"}))
            except Exception as exc:
                if _esito_sconosciuto(exc):
                    raise
                rifiuto = _motivo_errore(exc)
                if getattr(exc, "code", None) in (401, 403):
                    # F9 (11/11): una chiave che non puo' chiudere le pagine non guarisce da sola
                    logger.error("Stripe | codice: chiusura_pagina_negata | sottocodice: %s | "
                                 "messaggio: la chiave non puo' chiudere le pagine di pagamento, le "
                                 "stanze scadute restano tenute fino a un giorno -> %s",
                                 getattr(exc, "code", None),
                                 rifiuto.replace("\r\n", "\\n").replace("\n", "\\n")
                                 .replace("\r", "\\r"))   # testo di Stripe: PR #320, come PR #317
                s = self._fetch(STRIPE_URL + "/" + sessione, None, intestazione)
            if not (isinstance(s, dict) and s.get("id") == sessione
                    and isinstance(s.get("status"), str) and s.get("status")):
                return {"ok": False, "stato": "", "motivo": "risposta_inattesa: " + _in_breve(s)}
            # F8 (11/11): rifiutata e ancora aperta (403 chiave senza permesso, 429): il motivo
            # del rifiuto resta, o nel registro c'e' solo «open» per un giorno intero
            return {"ok": True, "stato": s["status"],
                    "motivo": rifiuto if s["status"] not in ("expired", "complete") else ""}
        except Exception as exc:
            motivo = _motivo_errore(exc)
            # numero e motivo arrivano da fuori (pendente, testo di Stripe): un a-capo farebbe
            # una riga finta nel registro (PR #317, come fase86:237)
            logger.warning("Stripe: pagina di pagamento non chiusa cs=%s -> %s",
                           *(str(x).replace("\r\n", "\\n").replace("\n", "\\n")
                             .replace("\r", "\\r") for x in (sessione, motivo)))
            return {"ok": False, "stato": "", "motivo": motivo}

    def pagamento_della_sessione(self, sessione: Any) -> Dict[str, Any]:
        """IL PAGAMENTO DIETRO UNA SESSIONE CHIUSA SENZA SOLDI DISPONIBILI (`unpaid`): e' BLOCCATO
        sulla carta (`requires_capture`, i soldi sono garantiti) o sta ancora arrivando (Pix)?
        Due letture: la sessione, per sapere QUALE pagamento c'e' dietro, e il PaymentIntent. Il
        pagamento non si prende dal corpo dell'evento (casella 10: l'evento e' una fotografia).

        Ritorna sempre un dict {'ok', 'pi', 'stato', 'incassabile_cents', 'motivo'}.
        `ok=False` vuol dire «NON LO SO» (rete, risposta di un altro oggetto): chi chiama non
        conferma e fa ritentare. Una sessione senza pagamento dietro e' `ok=True` con `pi` vuoto:
        niente e' bloccato."""
        vuoto: Dict[str, Any] = {"ok": False, "pi": "", "stato": "", "incassabile_cents": 0,
                                 "motivo": ""}
        if not _e_una_pagina(sessione):
            return dict(vuoto, motivo="sessione_assente")
        intestazione = {"Authorization": "Bearer " + self._key}
        try:
            s = self._fetch(STRIPE_URL + "/" + sessione, None, intestazione)
            if not isinstance(s, dict) or s.get("id") != sessione:
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(s))
            pi = s.get("payment_intent")
            if not pi:
                return dict(vuoto, ok=True)
            if not _e_un_numero_di_stripe(pi, "pi_"):
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(s))
            p = self._fetch(PAGAMENTI_URL + "/" + pi, None, intestazione)
            if not (isinstance(p, dict) and p.get("id") == pi
                    and isinstance(p.get("status"), str) and p.get("status")):
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(p))
            importo = p.get("amount_capturable")
            return {"ok": True, "pi": pi, "stato": p["status"],
                    "incassabile_cents": importo if _intero_pos(importo) else 0, "motivo": ""}
        except Exception as exc:
            motivo = _motivo_errore(exc)
            logger.warning("Stripe: pagamento della sessione non riletto cs=%s -> %s",
                           sessione, motivo)
            return dict(vuoto, motivo=motivo)

    def stato_pagamento(self, payment_intent: Any) -> Dict[str, Any]:
        """LO STATO DI UN PAGAMENTO riletto dall'API: serve a capire un gesto che Stripe ha
        rifiutato. «Gia' incassato» (`succeeded`) e «scaduto o annullato» (`canceled`) sono due
        fatti opposti, e la risposta d'errore non basta a distinguerli con certezza.
        Ritorna {'ok', 'stato', 'motivo'}; `ok=False` = NON LO SO."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return {"ok": False, "stato": "", "motivo": "payment_intent_assente"}
        try:
            p = self._fetch(PAGAMENTI_URL + "/" + payment_intent, None,
                            {"Authorization": "Bearer " + self._key})
            if not (isinstance(p, dict) and p.get("id") == payment_intent
                    and isinstance(p.get("status"), str) and p.get("status")):
                return {"ok": False, "stato": "", "motivo": "risposta_inattesa: " + _in_breve(p)}
            return {"ok": True, "stato": p["status"], "motivo": ""}
        except Exception as exc:
            motivo = _motivo_errore(exc)
            logger.warning("Stripe: stato del pagamento non riletto pi=%s -> %s",
                           payment_intent, motivo)
            return {"ok": False, "stato": "", "motivo": motivo}

    def incassa(self, payment_intent: Any, chiave_idem: Any) -> Dict[str, Any]:
        """INCASSA un pagamento BLOCCATO sulla carta (POST .../capture), a fine finestra di
        ripensamento. Tutto l'importo autorizzato: mai un incasso parziale, che rilascerebbe il
        resto per sempre (docs.stripe.com, «place a hold»: una sola acquisizione per pagamento).
        ⛔ `chiave_idem` stabile per quel pagamento: un ritentativo non puo' fare due incassi.
        ok solo se Stripe risponde `succeeded` su QUEL pagamento."""
        return self._gesto(payment_intent, chiave_idem, "capture",
                           [("metadata[origine]", "bookinvip")], "succeeded", "INCASSO")

    def annulla(self, payment_intent: Any, chiave_idem: Any) -> Dict[str, Any]:
        """ANNULLA un pagamento BLOCCATO sulla carta (POST .../cancel): i soldi tornano
        disponibili all'ospite e non paga nessuno. Su un pagamento NON incassato e' l'unica
        strada: Stripe rifiuta il rimborso («You must cancel the PaymentIntent to reverse the
        authorization instead of refunding the Charge directly», misurato il 28/9).
        ok solo se Stripe risponde `canceled` su QUEL pagamento."""
        return self._gesto(payment_intent, chiave_idem, "cancel",
                           [("cancellation_reason", "requested_by_customer")], "canceled",
                           "ANNULLO")

    def _gesto(self, payment_intent: Any, chiave_idem: Any, suffisso: str,
               params: List[Tuple[str, str]], stato_atteso: str, nome: str) -> Dict[str, Any]:
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return {"ok": False, "id": "", "motivo": "payment_intent_assente"}
        if not (isinstance(chiave_idem, str) and chiave_idem.strip()):
            return {"ok": False, "id": "", "motivo": "chiave_idempotenza_assente"}
        try:
            from urllib.parse import urlencode
            # ⛔ IL CORPO NON E' MAI VUOTO: `_fetch_reale` sceglie il metodo dal corpo, e un corpo
            # vuoto diventerebbe un GET -- cioe' una lettura al posto dell'incasso, senza errore.
            body = urlencode(params).encode("utf-8")
            headers = {"Authorization": "Bearer " + self._key,
                       "Content-Type": "application/x-www-form-urlencoded",
                       "Idempotency-Key": chiave_idem.strip()}
            resp = self._fetch(PAGAMENTI_URL + "/" + payment_intent + "/" + suffisso, body,
                               headers)
            if (isinstance(resp, dict) and resp.get("id") == payment_intent
                    and resp.get("status") == stato_atteso):
                return {"ok": True, "id": payment_intent, "motivo": stato_atteso}
            return {"ok": False, "id": "", "motivo": "risposta_inattesa: " + _in_breve(resp)}
        except Exception as exc:
            motivo = _motivo_errore(exc)
            logger.error("Stripe: %s FALLITO pi=%s -> %s", nome, payment_intent, motivo,
                         exc_info=True)
            return {"ok": False, "id": "", "motivo": motivo}

    def rimborsa(self, payment_intent: Any, importo_cents: Any,
                 chiave_idem: Any) -> Dict[str, Any]:
        """RESTITUISCE i soldi all'ospite. E' l'unica funzione del progetto che fa uscire
        denaro verso un cliente, e fino al 2026-08-16 non esisteva: il pannello admin faceva
        tutti i passi di sicurezza e poi diceva *«il rimborso va eseguito A MANO»*.

        ⛔ `chiave_idem` NON e' un dettaglio: senza `Idempotency-Key` un ritentativo di rete
        (o un doppio clic) restituisce i soldi DUE volte, ed e' il rovescio esatto del doppio
        pagamento -- con la differenza che questa volta a perderci siamo noi. La documentazione
        Stripe la indica come pratica obbligatoria proprio sui rimborsi. La chiave dev'essere
        **stabile per quel rimborso**: la sceglie il chiamante, che sa qual e' la prenotazione.

        ⚠️ NIENTE `reverse_transfer` qui, ed e' una scelta misurata, non una dimenticanza:
        l'ospite paga con `crea_link` (Checkout normale, incassa la PIATTAFORMA) e all'host si
        bonifica dopo, allo sblocco dell'escrow (fase101). Al momento del rimborso il
        trasferimento all'host non e' ancora partito -- e il chiamante deve averlo trattenuto
        PRIMA di chiamare qui. Se un giorno si passasse agli addebiti con destinazione
        (`transfer_data[destination]`), questa riga diventerebbe una perdita piena: la
        documentazione Stripe avverte che rimborsare un addebito NON tocca i trasferimenti.

        Ritorna sempre un dict, mai None: `{'ok': bool, 'id': 're_...', 'motivo': str}`.
        Il motivo c'e' anche quando va male, perche' un osservabile debole e' un difetto
        (regola ferrea 9): «rimborso fallito» senza il perche' non si sa nemmeno se ritentare.

        ⛔ PACCO 1 (25/10, «autorizzato»): `ok` e' True SOLO se Stripe dice 'succeeded'. Prima
        bastava un `re_`, e un rimborso 'failed' o 'canceled' diventava «eseguito» nel pannello
        mentre all'ospite non arrivava niente. Fuori da 'succeeded' due campi in piu':
          `in_corso`    True = 'pending'/'requires_action'/senza stato: puo' ancora riuscire, NON
                        si rifa' a mano (l'id `re_` resta nella risposta per ritrovarlo);
          `sconosciuto` True = timeout, 5xx, 409: la richiesta puo' essere stata ESEGUITA
                        (`_esito_sconosciuto`, la stessa regola del bonifico)."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return {"ok": False, "id": "", "motivo": "payment_intent_assente"}
        if not _intero_pos(importo_cents):
            return {"ok": False, "id": "", "motivo": "importo_non_valido"}
        if not (isinstance(chiave_idem, str) and chiave_idem.strip()):
            return {"ok": False, "id": "", "motivo": "chiave_idempotenza_assente"}
        try:
            from urllib.parse import urlencode
            params: List[Tuple[str, str]] = [
                ("payment_intent", payment_intent),
                ("amount", str(int(importo_cents))),
                ("metadata[origine]", "bookinvip_admin"),
            ]
            body = urlencode(params).encode("utf-8")
            headers = {"Authorization": "Bearer " + self._key,
                       "Content-Type": "application/x-www-form-urlencoded",
                       "Idempotency-Key": chiave_idem.strip()}
            resp = self._fetch(RIMBORSI_URL, body, headers)
            rid = resp.get("id") if isinstance(resp, dict) else None
            if isinstance(rid, str) and rid.startswith("re_"):
                stato = resp.get("status")
                if stato == "succeeded":
                    return {"ok": True, "id": rid, "motivo": stato}
                return {"ok": False, "id": rid, "motivo": str(stato or "senza_stato"),
                        "in_corso": stato not in ("failed", "canceled")}
            # Non e' un'eccezione: Stripe ha risposto qualcosa che non e' un rimborso.
            # Va detto per intero, non ridotto a un booleano. E una risposta che non so leggere
            # NON prova che il rimborso non sia partito (Kimi K12 sulla #279): e' sconosciuto,
            # salvo l'oggetto `error` di Stripe, che e' un rifiuto certo (come fase101).
            return {"ok": False, "id": "", "motivo": "risposta_inattesa: " + _in_breve(resp),
                    "sconosciuto": not (isinstance(resp, dict)
                                        and isinstance(resp.get("error"), dict))}
        except Exception as exc:
            logger.error("Stripe: RIMBORSO FALLITO pi=%s importo=%r -> %s: %s",
                         payment_intent, importo_cents, exc.__class__.__name__, exc,
                         exc_info=True)
            esito = {"ok": False, "id": "",
                     "motivo": "%s: %s" % (exc.__class__.__name__, exc),
                     "sconosciuto": _esito_sconosciuto(exc)}
            if _e_non_partita(exc):
                esito["non_partito"] = True   # 15/12: niente e' uscito, si riprova dalla lista
            return esito

    def impronta_carta(self, payment_intent: Any) -> str:
        """LOCK 1-CARTA=1-SCONTO: l'impronta STABILE della carta usata in un pagamento.
        Stripe la calcola dal numero di carta: e' la stessa a distanza di mesi e da
        qualunque account -- cio' che il lock usa per riconoscere LA CARTA senza mai
        vedere (ne' conservare) il numero.

        LETTURA SOLA: GET del PaymentIntent con `expand` del charge, perche' l'oggetto
        vero si chiede all'API e il contenuto del webhook non e' verita' sullo stato
        (METODO 3.4). Ritorna l'impronta, o "" se non ottenibile (input assente,
        risposta inattesa, errore di rete): il chiamante dichiara il fail-open e lo
        scrive nel registro; qui niente ERROR perche' in un'interruzione di Stripe
        diventerebbe posta quotidiana che nessuno legge piu' (ferrea 10)."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return ""
        try:
            from urllib.parse import urlencode
            url = (PAGAMENTI_URL + "/" + payment_intent + "?"
                   + urlencode([("expand[]", "latest_charge")]))
            resp = self._fetch(url, None, {"Authorization": "Bearer " + self._key})
            charge = resp.get("latest_charge") if isinstance(resp, dict) else None
            if not isinstance(charge, dict):
                return ""
            pm = charge.get("payment_method_details")
            pm = pm if isinstance(pm, dict) else {}
            carta = pm.get("card")
            carta = carta if isinstance(carta, dict) else {}
            fp = carta.get("fingerprint")
            return fp if isinstance(fp, str) else ""
        except Exception as exc:
            logger.warning("Stripe: impronta carta non letta pi=%s -> %s: %s",
                           payment_intent, exc.__class__.__name__, exc)
            return ""

    def addebito_di(self, payment_intent: Any) -> str:
        """L'ADDEBITO dietro un pagamento (`latest_charge`: ch_..., o py_... per i metodi non a
        carta), che il bonifico all'host usa come `source_transaction` (Compito 41: «Get the
        PaymentIntent's latest_charge attribute», docs.stripe.com/connect/separate-charges-and-
        transfers, letto l'11/10/2026). LETTURA SOLA. "" = «non lo so», mai un id inventato: il
        bonifico allora parte come prima, dal saldo disponibile, e fase83 lo dice. Un AVVISO e
        non un ERROR, come `impronta_carta`: a ogni interruzione di Stripe sarebbe posta del
        Guardiano che nessuno legge piu' (ferrea 10)."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return ""
        try:
            resp = self._fetch(PAGAMENTI_URL + "/" + payment_intent, None,
                               {"Authorization": "Bearer " + self._key})
            addebito = resp.get("latest_charge") if isinstance(resp, dict) else None
            if isinstance(addebito, dict):              # risposta con `expand`
                addebito = addebito.get("id")
            return addebito if isinstance(addebito, str) and addebito.startswith(("ch_", "py_")) \
                else ""
        except Exception as exc:
            logger.warning("Stripe: addebito non letto pi=%s -> %s: %s",
                           payment_intent, exc.__class__.__name__, exc)
            return ""

    # I tre valori che Stripe dichiara per `payment_status` della Checkout Session.
    STATI_SESSIONE = ("paid", "unpaid", "no_payment_required")

    def stato_sessione(self, sessione: Any) -> str:
        """CASELLA 10 del blocco SOLDI: lo stato del pagamento si chiede all'API, non si
        legge dall'evento. GET della Checkout Session e il suo `payment_status`, come
        prescrive la guida di Stripe per la consegna (docs.stripe.com/checkout/fulfillment:
        «Recupera la sessione di Checkout dalla API ... Controlla la proprieta'
        payment_status»). Con i metodi a conferma differita (Pix, acceso sul conto) la
        sessione si chiude `unpaid` e i soldi arrivano dopo.

        LETTURA SOLA. Ritorna uno di `STATI_SESSIONE`, o "" se la risposta non si puo'
        credere: input che non e' una sessione, rete, risposta di un altro oggetto, valore
        mai dichiarato da Stripe. Il chiamante tratta "" come «non so» e non conferma."""
        if not _e_una_pagina(sessione):
            return ""
        try:
            resp = self._fetch(STRIPE_URL + "/" + sessione, None,
                               {"Authorization": "Bearer " + self._key})
            if not isinstance(resp, dict) or resp.get("id") != sessione:
                return ""
            stato = resp.get("payment_status")
            return stato if stato in self.STATI_SESSIONE else ""
        except Exception as exc:
            logger.warning("Stripe: sessione non riletta cs=%s -> %s: %s",
                           sessione, exc.__class__.__name__, exc)
            return ""

    # Rimborsi che valgono come denaro GIA' USCITO (o in uscita). Un rimborso 'failed' o
    # 'canceled' NON ha restituito niente: contarlo come fatto toglierebbe la riga dalla lista
    # di chi aspetta lasciando l'ospite senza i suoi soldi E senza nessuno che lo sappia --
    # il peggiore dei due errori possibili. Gli stati sono quelli dichiarati dalla
    # documentazione Stripe (oggetto Refund, campo `status`: pending, requires_action,
    # succeeded, failed, canceled).
    STATI_RIMBORSO_VIVO = ("succeeded", "pending", "requires_action")

    def rimborsi_di(self, payment_intent: Any) -> Dict[str, Any]:
        """CHIEDE A STRIPE se su quel pagamento e' gia' uscito un rimborso. E' la meta' LETTA
        del rimborso, e senza di essa la lista dei rimborsi dovuti dovrebbe fidarsi del nostro
        database -- che il 2026-08-16 diceva 'rimborsato' su una prenotazione dove non era
        partito un centesimo. La verita' su dove sono i soldi ce l'ha chi li muove.

        ⛔ `ok=False` NON SIGNIFICA «nessun rimborso»: significa «NON LO SO». Confondere le due
        cose e' il modo esatto in cui si rimborsa due volte la stessa persona, o in cui una
        lista vuota si legge come «niente da fare» mentre nessuno ha potuto guardare. Percio'
        l'esito della domanda (`ok`) e la risposta (`rimborsi`) stanno in campi diversi, e chi
        chiama e' costretto a distinguerli.

        ⚠️ DICHIARATO (D18 condizione 3): si leggono i primi 100 rimborsi di quel pagamento e
        NON si segue la paginazione. Una prenotazione con piu' di 100 rimborsi parziali non
        esiste nel nostro prodotto; se un giorno esistesse, questa funzione ne vedrebbe solo
        una parte -- e la sottostima porta a rimborsare di nuovo, quindi va rifatta prima.

        Ritorna sempre un dict: {'ok', 'rimborsi', 'rimborsato_cents', 'motivo'}, e con ok=True
        anche 'in_corso_cents' (rimborsi 'pending'/'requires_action': non ancora restituiti)."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return {"ok": False, "rimborsi": [], "rimborsato_cents": 0,
                    "motivo": "payment_intent_assente"}
        try:
            from urllib.parse import urlencode
            url = RIMBORSI_URL + "?" + urlencode([("payment_intent", payment_intent),
                                                  ("limit", "100")])
            resp = self._fetch(url, None, {"Authorization": "Bearer " + self._key})
            if not (isinstance(resp, dict) and isinstance(resp.get("data"), list)):
                # Stripe ha risposto qualcosa che non e' un elenco: non e' «nessun rimborso»,
                # e' una risposta che non so leggere. Si dice cosa e' (regola ferrea 9), senza
                # l'oggetto intero coi dati dell'ospite (F12, 11/11).
                return {"ok": False, "rimborsi": [], "rimborsato_cents": 0,
                        "motivo": "risposta_inattesa: " + _in_breve(resp)}
            vivi = [r for r in resp["data"] if isinstance(r, dict)
                    and str(r.get("status") or "") in self.STATI_RIMBORSO_VIVO]
            # ⛔ PACCO 1 (25/10, «autorizzato»): RESTITUITO e' solo 'succeeded'. Un 'pending'
            # (col saldo Stripe negativo un rimborso con carta resta li') faceva dire alla lista
            # «Stripe conferma che i soldi sono gia' tornati» e la riga spariva. Ora sta a parte,
            # in `in_corso_cents`: la riga resta col pulsante spento finche' Stripe decide.
            return {"ok": True, "rimborsi": vivi, "motivo": "",
                    "rimborsato_cents": sum(int(r.get("amount") or 0) for r in vivi
                                            if r.get("status") == "succeeded"),
                    "in_corso_cents": sum(int(r.get("amount") or 0) for r in vivi
                                          if r.get("status") != "succeeded")}
        except Exception as exc:
            logger.error("Stripe: LETTURA RIMBORSI FALLITA pi=%s -> %s: %s",
                         payment_intent, exc.__class__.__name__, exc, exc_info=True)
            return {"ok": False, "rimborsi": [], "rimborsato_cents": 0,
                    "motivo": "%s: %s" % (exc.__class__.__name__, exc)}

    def contestazione_di(self, payment_intent: Any) -> Dict[str, Any]:
        """CHIEDE A STRIPE se la banca dell'ospite ha contestato quel pagamento (S4, 16/10).

        ⛔ PERCHE' ESISTE. «Non puoi emettere un rimborso al di fuori della procedura di
        contestazione quando ce n'e' una» (docs.stripe.com/disputes/how-disputes-work, letta il
        16/10/2026), e Stripe lo rifiuta con `charge_disputed`. Il pulsante dei rimborsi dovuti
        lo scopriva solo premendo, con un 502; e il bottone restava acceso. Il nostro database
        non lo sa sempre: se l'host aveva gia' cancellato, la garanzia e' chiusa e il webhook
        della contestazione non trova niente da fermare. La verita' ce l'ha chi muove i soldi.

        LETTURA SOLA: GET del PaymentIntent con `expand` dell'addebito, e il suo campo
        `disputed` («Whether the charge has been disputed», oggetto Charge). Senza addebito
        (`latest_charge` nullo) non c'e' niente da contestare.

        ⛔ `ok=False` vuol dire «NON LO SO», mai «non contestato»: come `rimborsi_di`, e chi
        chiama deve tenere i soldi fermi.

        Ritorna sempre un dict: {'ok', 'contestato', 'motivo'}."""
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return {"ok": False, "contestato": False, "motivo": "payment_intent_assente"}
        try:
            from urllib.parse import urlencode
            url = (PAGAMENTI_URL + "/" + payment_intent + "?"
                   + urlencode([("expand[]", "latest_charge")]))
            resp = self._fetch(url, None, {"Authorization": "Bearer " + self._key})
            if not (isinstance(resp, dict) and resp.get("id") == payment_intent):
                return {"ok": False, "contestato": False,
                        "motivo": "risposta_inattesa: " + _in_breve(resp)}
            if "latest_charge" not in resp:
                # le versioni API precedenti al 2022-11-15 non hanno il campo: ASSENTE non e'
                # «nessun addebito», e' una forma che non so leggere (il codice non fissa la
                # versione; il conto di prova il 16/10 rispondeva 2026-05-27.dahlia)
                return {"ok": False, "contestato": False, "motivo": "latest_charge_assente"}
            addebito = resp["latest_charge"]
            if addebito is None:
                # (f2) 13/12: «nessun addebito» si dice. Per un rimborso e' «niente da contestare»;
                # per ripagare un host e' un pagamento sbagliato (un blocco annullato), non un «no»
                return {"ok": True, "contestato": False, "motivo": "", "addebito": False}
            if not (isinstance(addebito, dict) and isinstance(addebito.get("disputed"), bool)):
                # un addebito senza `disputed` leggibile non e' «non contestato»: non lo so
                return {"ok": False, "contestato": False,
                        # variante di F12 (11/11): solo cosa e' arrivato, mai l'addebito intero
                        "motivo": "addebito_senza_disputed: " + _in_breve(addebito)}
            return {"ok": True, "contestato": addebito["disputed"], "motivo": "", "addebito": True}
        except Exception as exc:
            logger.error("Stripe: LETTURA CONTESTAZIONE FALLITA pi=%s -> %s: %s",
                         payment_intent, exc.__class__.__name__, exc, exc_info=True)
            return {"ok": False, "contestato": False,
                    "motivo": "%s: %s" % (exc.__class__.__name__, exc)}

    def commissione_effettiva(self, payment_intent: Any) -> Dict[str, Any]:
        """QUANTO SI E' PRESO STRIPE DAVVERO su quel pagamento — la META' che ci mancava.

        ⛔ PERCHE' ESISTE (2026-08-17). Il prospetto per il commercialista dichiarava come
        «commissione Stripe non restituita» la NOSTRA tariffa tecnica (5% + 0,25). Sono due
        voci contabili diverse -- **costo sostenuto** contro **ricavo mancato** -- e i due
        numeri si sono separati il 2026-08-09, quando la tariffa ha smesso di essere «3% a
        margine zero». Misurato sul primo pagamento vero (1,00 EUR): noi dichiaravamo **30**,
        Stripe si era presa **27**. Su 200 EUR lo scarto diventa **~7 EUR**.

        ⛔ E NON SI STIMA. Se Stripe non risponde, questa funzione dice **«non lo so»**
        (`ok=False` col motivo), e chi chiama deve dirlo invece di ripiegare sulla nostra
        percentuale: rimettere dentro il numero sbagliato con l'aria di averlo verificato
        sarebbe peggio del difetto di partenza. E' la stessa distinzione di `rimborsi_di`:
        `ok=False` non significa «zero», significa «nessuno ha potuto guardare» (sbaglio S7).

        LA STRADA, provata con chiamate vere sul conto LIVE il 2026-08-17:
            pi_3U53Is... -> latest_charge ch_3U53Is... -> balance_transaction txn_3U53Is...
            -> fee = 27  ·  net = 73
        ⚠️ NON passa dai metadata del charge: sono **vuoti** (misurato). Il riferimento della
        prenotazione vive nella sessione di Checkout — chi ci si fosse appoggiato avrebbe
        costruito un legame che non lega niente. Si parte dallo `stripe_pi`, che `fase162`
        salva gia' sul record.

        Ritorna sempre un dict: {'ok', 'fee_cents', 'netto_cents', 'valuta', 'motivo'}.
        """
        vuoto = {"ok": False, "fee_cents": 0, "netto_cents": 0, "valuta": "", "motivo": ""}
        if not _e_un_numero_di_stripe(payment_intent, "pi_"):
            return dict(vuoto, motivo="payment_intent_assente")
        intestazione = {"Authorization": "Bearer " + self._key}
        try:
            pi = self._fetch(PAGAMENTI_URL + "/" + payment_intent, None, intestazione)
            addebito = (pi or {}).get("latest_charge")
            if not addebito:
                # Non e' «commissione zero»: e' un pagamento senza addebito (non catturato,
                # fallito, o gia' annullato). Dirlo e' l'unica risposta onesta.
                return dict(vuoto, motivo="nessun addebito sul pagamento (stato %r)"
                            % ((pi or {}).get("status"),))
            if not _e_un_numero_di_stripe(addebito):
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(pi))
            ch = self._fetch(ADDEBITI_URL + "/" + addebito, None, intestazione)
            movimento = (ch or {}).get("balance_transaction")
            if not movimento:
                return dict(vuoto, motivo="addebito senza balance_transaction: la commissione "
                                          "non e' ancora stata calcolata da Stripe")
            if not _e_un_numero_di_stripe(movimento):
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(ch))
            bt = self._fetch(MOVIMENTI_URL + "/" + movimento, None, intestazione)
            if not isinstance(bt, dict) or "fee" not in bt:
                return dict(vuoto, motivo="risposta_inattesa: " + _in_breve(bt))
            return {"ok": True, "fee_cents": int(bt.get("fee") or 0),
                    "netto_cents": int(bt.get("net") or 0),
                    "valuta": str(bt.get("currency") or "").upper(), "motivo": ""}
        except Exception as exc:
            logger.error("Stripe: LETTURA COMMISSIONE EFFETTIVA FALLITA pi=%s -> %s: %s",
                         payment_intent, exc.__class__.__name__, exc, exc_info=True)
            return dict(vuoto, motivo="%s: %s" % (exc.__class__.__name__, exc))

    def crea_link_anticipo(self, dati: Dict[str, Any]) -> Optional[str]:
        """Come `crea_sessione_anticipo`, ma torna solo l'URL (o None)."""
        sessione = self.crea_sessione_anticipo(dati)
        return sessione["url"] if sessione else None

    def crea_sessione_anticipo(self, dati: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """PAGA IN STRUTTURA: Checkout Session che addebita SUBITO solo l'ANTICIPO
        (commissione + servizio + copertura carta = tutto NOSTRO, fase188) E salva la carta per la
        penale no-show/tardiva (FASE 3). La carta va dall'ospite a Stripe, MAI da noi (hosted).
        Il SALDO **non** si incassa qui: lo paga l'ospite all'host DI PERSONA -> nessun escrow,
        nessun payout, nessun auto-rilascio. Il webhook riconosce la prenotazione dai metadata
        (`modo=in_struttura`, `anticipo_cents`, `saldo_cents`). Ritorna {'url', 'id'} o None:
        il NUMERO e' quello della pagina che l'ospite ha in mano, ed e' questa che lo spazzino
        chiude (piano dei 2 minuti, difetto A, 11/11); un numero che non e' di una sessione
        resta '' come in `crea_sessione`.

        Deliberatamente SEPARATO da `crea_link` (flusso online LIVE): lo lasciamo intatto."""
        try:
            if not isinstance(dati, dict):
                return None
            anticipo: Any = dati.get("anticipo_cents")
            if not _intero_pos(anticipo):
                return None
            saldo = dati.get("saldo_cents")
            saldo = saldo if (isinstance(saldo, int) and not isinstance(saldo, bool)
                              and saldo >= 0) else 0
            ref = str(dati.get("riferimento", ""))
            valuta = dati.get("valuta")
            valuta = valuta.lower() if isinstance(valuta, str) and valuta.strip() else self._valuta
            import time as _t
            scade_sec = dati.get("scade_secondi")
            if not (isinstance(scade_sec, int) and not isinstance(scade_sec, bool)):
                scade_sec = 1800
            scade_sec = max(1800, min(86100, scade_sec))
            scade_at = int(_t.time()) + scade_sec
            params: List[Tuple[str, str]] = [
                ("mode", "payment"),
                # SALVA LA CARTA insieme all'incasso dell'anticipo (una sola pagina hosted):
                # servira' off-session per la penale no-show (FASE 3). customer_creation=always
                # crea il customer a cui Stripe lega la carta.
                ("customer_creation", "always"),
                ("payment_intent_data[setup_future_usage]", "off_session"),
                ("payment_intent_data[metadata][riferimento]", ref),
                ("payment_intent_data[metadata][scopo]", "anticipo_paga_struttura"),
                ("expires_at", str(scade_at)),
                ("success_url", self._ok or "https://bookinvip.com/grazie.html"),
                ("cancel_url", self._ko or "https://bookinvip.com/annullato.html"),
                ("line_items[0][quantity]", "1"),
                ("line_items[0][price_data][currency]", valuta),
                ("line_items[0][price_data][unit_amount]", str(int(anticipo))),
                ("line_items[0][price_data][product_data][name]",
                 "BookinVIP anticipo " + (ref or "prenotazione")),
                ("client_reference_id", ref),
                ("metadata[riferimento]", ref),
                ("metadata[modo]", "in_struttura"),
                ("metadata[anticipo_cents]", str(int(anticipo))),
                ("metadata[saldo_cents]", str(int(saldo))),
            ]
            email = dati.get("email")
            if isinstance(email, str) and "@" in email:
                params.append(("customer_email", email))
            from urllib.parse import urlencode
            resp = self._crea_pagina(urlencode(params).encode("utf-8"))
            url = resp.get("url") if isinstance(resp, dict) else None
            if not (isinstance(url, str) and url):
                return None
            cs: Any = resp.get("id")
            return {"url": url, "id": cs if _e_una_pagina(cs) else ""}
        except Exception:
            logger.warning("Stripe: creazione link ANTICIPO fallita (ISOLATA -> None)",
                           exc_info=True)
            return None

    @staticmethod
    def _fetch_reale(url: str, body: Optional[bytes],
                     headers: Dict[str, str]) -> Dict[str, Any]:
        # g10-v6: la creazione di una pagina (POST all'indirizzo esatto delle pagine) aspetta
        # ATTESA_PAGINA_SECONDI, tutto il resto 15 s. Si sceglie QUI dall'indirizzo e non con un
        # argomento in piu': le prove sostituiscono `_fetch_reale` con finti a tre argomenti.
        attesa = ATTESA_PAGINA_SECONDI if (body and url == STRIPE_URL) else 15
        # Il metodo lo decide il CORPO, non il chiamante: con un corpo si scrive (POST), senza
        # si legge (GET). Serve a `rimborsi_di`, che INTERROGA Stripe invece di muovere denaro.
        # Cablarlo a POST manderebbe una scrittura vuota all'elenco dei rimborsi.
        metodo = "POST" if body else "GET"
        parti = urllib.parse.urlsplit(url)
        host = parti.hostname or ""
        percorso = parti.path + ("?" + parti.query if parti.query else "")
        # CARICO-3: la connessione si prende dalla riserva (vedi `_RISERVA_STRIPE`). Gli errori
        # restano quelli di `urlopen`, che `_esito_sconosciuto` e la diagnostica leggono: guasto
        # mentre si MANDA -> `URLError` col motivo; mentre si legge -> l'errore com'e'; risposta
        # non 2xx -> `HTTPError` col codice e il corpo di Stripe.
        # carico-4 (/code-review della PR #399): il posto aspettato si toglie dal tempo della
        # domanda (una pagina fa due tentativi e nginx ne aspetta 30 in tutto); senza abbastanza
        # tempo non si parte, e l'errore dice che niente e' partito (`_esito_sconosciuto`).
        resto = float(attesa)
        if not _RISERVA_POSTI.acquire(blocking=False):
            inizio = time.monotonic()
            if not _RISERVA_POSTI.acquire(timeout=attesa):
                raise _non_partita("nessuna connessione libera verso Stripe in %s s" % attesa)
            resto = attesa - (time.monotonic() - inizio)
        try:
            if resto < 1:
                raise _non_partita("connessione libera verso Stripe trovata troppo tardi")
            # Una SCRITTURA mai su una connessione riusata: se Stripe l'avesse gia' chiusa il
            # rimborso diventerebbe «sconosciuto» senza essere partito, e non si puo' rifare.
            if body:
                conn, riusata = _connessione_nuova(host), False
            else:
                conn, riusata = _prendi_connessione(host)
            while True:
                conn.timeout = resto
                if conn.sock is not None:
                    conn.sock.settimeout(resto)
                mandata = False
                try:
                    conn.request(metodo, percorso, body=body, headers=headers)
                    mandata = True
                    r = conn.getresponse()
                    dati = r.read()
                except Exception as err:
                    conn.close()
                    # Una connessione RIUSATA trovata chiusa da Stripe: una LETTURA si rifa' una
                    # volta su una nuova. Una SCRITTURA mai (potrebbe partire due volte: l'esito
                    # resta sconosciuto e decide chi chiama); un'attesa scaduta nemmeno.
                    # `riusata` basta: una scrittura non la prende mai dalla riserva (sopra), e
                    # un secondo «e' una lettura» qui rendeva quella regola non sorvegliata
                    # (mutante vivo nel job caselle della PR #399, riga 963 a 6c2c7b7).
                    if riusata and isinstance(err, ConnectionError):
                        conn, riusata = _connessione_nuova(host), False
                        continue
                    if not mandata and isinstance(err, OSError):
                        raise urllib.error.URLError(err) from err
                    raise
                break
            if r.will_close or body:
                conn.close()
            else:
                _rimetti_connessione(host, conn)
        finally:
            _RISERVA_POSTI.release()
        if not 200 <= r.status < 300:
            raise urllib.error.HTTPError(url, r.status, r.reason, r.headers, io.BytesIO(dati))
        return json.loads(dati)


def crea_provider_stripe(secret_key: Optional[str], success_url: str = "",
                         cancel_url: str = "", *, valuta: str = "eur",
                         fetch: Any = None) -> Optional[ProviderStripe]:
    """Factory GATED: ritorna un provider solo se c'e' una chiave; altrimenti None
    (il sistema resta senza link di pagamento, come oggi)."""
    if not (isinstance(secret_key, str) and secret_key.strip()):
        return None
    return ProviderStripe(secret_key.strip(), success_url, cancel_url, valuta=valuta,
                          fetch=fetch)
