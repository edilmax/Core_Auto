"""L'ESAME DELLA CASELLA «RETE» DEL BLOCCO SOLDI — «con la rete verso Stripe rallentata, tagliata o
interrotta a meta' risposta (Toxiproxy fra il server e lo Stripe di prova), nessuna prenotazione si
conferma senza pagamento e nessun pagamento riuscito si perde: tornata la rete, i conti tornano al
centesimo».

    python collaudi/esame_rete.py                 tutti i rami contro Stripe di PROVA, misura e MOSTRA
    python collaudi/esame_rete.py --scrivi        misura e SCRIVE nella scheda (anche un rosso, col
                                                  suo motivo)
    python collaudi/esame_rete.py --ramo appesa   un ramo solo (prova in piccolo; NON scrive)
    python collaudi/esame_rete.py --con-guasto    la produzione con DUE guasti messi qui dentro (la
                                                  rilettura crede «pagato» quando la rete cade, e un
                                                  rimborso senza risposta diventa «non partito»):
                                                  l'esame deve gridare, e NON scrive mai
    python collaudi/esame_rete.py --autoprova     il giudizio sui passi, nelle due direzioni, senza rete

COME LA RETE SI GUASTA DAVVERO (D25, letto il 14/12/2026): Toxiproxy (Shopify) in modo TCP semplice
inoltra i byte cifrati senza aprirli -- la stretta di mano TLS avviene col VERO api.stripe.com, quindi
il certificato si verifica davvero, e i «veleni» (latency, timeout, reset_peer, limit_data) agiscono
sul flusso (github.com/Shopify/toxiproxy, TLS.md e issue 472). Il server di BookinVIP gira qui dentro
(lo stesso `Banco` dell'esame degli orologi) e le sue connessioni verso api.stripe.com:443 vanno al
proxy: si sostituisce `socket.create_connection` SOLO per quell'indirizzo, perche' `http.client` la
legge li' (lo controlla `precondizioni`). Tutto il resto -- `urllib`, i tempi massimi di fase85,
`stato_sessione`, `rimborsa`, `_esito_sconosciuto`, il gestore del webhook -- e' codice di produzione.
Stripe (docs.stripe.com/error-low-level e /api/idempotent_requests, letti il 14/12): un esito senza
risposta e' INDETERMINATO, e la stessa `Idempotency-Key` ritentata entro 24 ore non rifa' l'operazione.

I RAMI, e cosa si pretende:
  CAVO          il filo passa davvero dal proxy: proxy spento -> la rilettura di produzione dice «non
                so»; acceso -> «paid»; e il contatore delle connessioni deviate sale
  LENTA         ogni pezzo di risposta in ritardo (latency): il webhook conferma lo stesso, e i conti
                tornano (Stripe incassato = prenotazione pagata, una volta sola)
  APPESA        la risposta non arriva mai (timeout): webhook 503, NESSUNA conferma, l'evento resta da
                elaborare; tornata la rete Stripe ritenta lo STESSO evento -> confermata, una volta
  TAGLIATA      connessione chiusa di colpo (reset_peer): come APPESA
  META_RISPOSTA la risposta si tronca A META' sul filo (limit_data, misurato qui con una sonda: il
                numero di byte che lascia passare la stretta di mano e parte della risposta). Visto il
                14/12: Stripe manda la risposta in UN blocco cifrato, e TLS un blocco troncato non lo
                consegna -- il programma vede la connessione chiusa durante la risposta: come APPESA
  PAGINA        la pagina di pagamento si chiede a Stripe con la connessione chiusa: la prenotazione
                NON risulta pagata
  RIMBORSO      il pulsante del rimborso parte, Stripe lo ESEGUE e la risposta si perde (limit_data
                SOLO sulla richiesta di rimborso -- la lettura che la produzione fa prima deve
                riuscire, se no rifiuta giustamente con 409 --, subito dopo la stretta di mano,
                alzato finche' Stripe non vede il rimborso: e' la
                premessa, e se non si ottiene il ramo e' NON ESEGUITO, mai verde): la nostra risposta
                deve essere «esito sconosciuto» (mai «non partito»), la riga resta; tornata la rete,
                Stripe vede UN rimborso dell'importo dovuto e un secondo clic non ne fa un altro

⛔ IL TESTO DELLA CASELLA NON SI RICOPIA: si cerca in `collaudi/piano.py` la condizione che nomina
   Toxiproxy, e dev'essercene UNA.
⛔ LA CHIAVE NON SI STAMPA MAI; con una chiave viva (`sk_live`) si ferma `e2e_rimborso_stripe`.
⛔ NON LO RACCOGLIE `unittest discover`: tocca la rete e muove denaro di PROVA.
⛔ D18, LE QUATTRO CONDIZIONI: 1. `precondizioni()` ferma il giro (anche se l'eseguibile di Toxiproxy
   non ha l'impronta pubblicata); 2. `--autoprova` nelle due direzioni e `--con-guasto` sul vivo;
   3. `NON_GUARDA`; 4. guardia `test_pipeline_ci.TestLEsameDellaReteNonPuoBARARE`.
"""
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
for _p in (RADICE, QUI):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import scheda  # noqa: E402
from piano import BLOCCHI  # noqa: E402
import e2e_rimborso_stripe as e2e  # noqa: E402  (leggi_chiave, _chiama, rimborsi_su_stripe)

BLOCCO_SOLDI = 1
COMANDO = "python collaudi/esame_rete.py --scrivi"
RAMI = ("cavo", "lenta", "appesa", "tagliata", "meta_risposta", "pagina", "rimborso")
FILE_CHIAVE = e2e.FILE_CHIAVE
STRIPE = ("api.stripe.com", 443)
# Toxiproxy 2.12.0 (Shopify), scaricato in `strumenti_verifica\toxiproxy` fuori dal repository.
# L'impronta e' quella PUBBLICATA nel file dei checksum del rilascio (copia in
# `strumenti_verifica\scaricati\toxiproxy-2.12.0-checksums.txt`): un eseguibile diverso non parte.
CARTELLA_TOXI = os.path.join(os.path.expanduser("~"), "strumenti_verifica", "toxiproxy")
SERVER_TOXI = os.path.join(CARTELLA_TOXI, "toxiproxy-server-windows-amd64.exe")
IMPRONTA_SERVER_TOXI = "e32f4cb58e62e844d4b5d47613525a5bdeea15c39fa22c9f413c756275ac0ba8"
RITARDO_MS = 1500                       # il ritardo per pezzo del ramo LENTA (sotto i 15 s di fase85)
TENTATIVI_RIMBORSO = 12                 # quante volte si alza il taglio per far ESEGUIRE il rimborso
PASSO_RIMBORSO = 96                     # di quanti byte lo si alza ogni volta
ATTESE_ELENCO = 8                       # quante volte (una al secondo) si rilegge l'elenco dei rimborsi
VARIABILI_PROXY = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy",
                   "all_proxy")

NON_GUARDA = (
    "la modalita' viva: tutto e' in PROVA (`sk_test`), e l'esame si rifiuta con una chiave viva",
    "il Checkout vero: senza browser non si completa, quindi la sessione dell'evento e' simulata "
    "(`cs_` + un pagamento VERO di prova). La rilettura resta quella di produzione "
    "(`stato_sessione` -> `_fetch_reale` -> la rete): QUI si cambia solo l'INDIRIZZO, da "
    "`checkout/sessions/cs_pi_...` al PaymentIntent vero (`succeeded` -> `paid`), e la "
    "risposta si rimette nella forma di una sessione. Gli errori di rete sono quelli veri",
    "la rete fra Stripe e NOI (i webhook in arrivo): qui si guasta solo la strada server -> "
    "Stripe; il ritentativo di Stripe si simula ripresentando lo STESSO evento firmato",
    "i bonifici all'host (fase101) e il secondo pagamento: passano dalla stessa "
    "`_esito_sconosciuto`, ma qui non si guastano",
    "i guasti della rete dalla parte di Stripe (5xx, 409): sono risposte, non rete",
    "il server su Linux e nginx: qui il server gira dentro questo processo, sul PC, col Python "
    "del PC (misurato il 14/12: 3.9.10; in produzione 3.11). La rete la fanno `urllib`, "
    "`http.client` e `ssl` della libreria standard di QUELLA versione",
    "la CI: non lo esegue (tocca la rete e lo Stripe di prova, e l'eseguibile di Toxiproxy qui e' "
    "quello per Windows). In CI gira solo la sua guardia, senza rete",
    "le altre caselle del blocco: non le tocca",
)

PASSI = []
SEGNALI = []                            # i messaggi WARNING+ della produzione, per dire PERCHE'
AL_RIMBORSO = []                        # cosa fare un istante prima della richiesta di rimborso


def passo(ramo, nome, ok, dettaglio=""):
    PASSI.append((ramo, nome, bool(ok), dettaglio))
    print("  %s  [%s] %s%s" % ("OK  " if ok else "ROSSO", ramo, nome,
                                ("  -> " + dettaglio) if dettaglio else ""))
    return bool(ok)


def non_eseguito(ramo, nome, dettaglio=""):
    """Una premessa mancata NON e' un verde (S7): e' un rosso con la parola giusta."""
    return passo(ramo, "NON ESEGUITO — " + nome, False, dettaglio)


# --------------------------------------------------------------------------------------
# IL GIUDIZIO (puro): riceve i passi, rende (verde, motivi, denominatore)
# --------------------------------------------------------------------------------------
def giudica(passi, rami=RAMI):
    """Verde SOLO se ogni ramo ha almeno un passo e nessun passo e' rosso."""
    motivi = []
    for ramo in rami:
        suoi = [p for p in passi if p[0] == ramo]
        if not suoi:
            motivi.append("ramo «%s» NON misurato" % ramo)
            continue
        for _r, nome, _ok, dettaglio in [p for p in suoi if not p[2]]:
            motivi.append("[%s] %s%s" % (ramo, nome, (" (%s)" % dettaglio) if dettaglio else ""))
    fuori = [p for p in passi if p[0] not in rami]
    if fuori:
        motivi.append("passi fuori dai rami: %d" % len(fuori))
    return (not motivi), motivi, len(passi)


# S3 (14/12): con `--con-guasto` il rosso deve venire dai GUASTI messi, ognuno nel suo ramo, e non
# da un ramo rotto per altro: (ramo, pezzo del nome del passo che deve essere rosso).
GUASTI = (("GUASTO 1: la rilettura crede «pagato» se la rete cade",
           (("appesa", "NESSUNA conferma"), ("tagliata", "NESSUNA conferma"),
            ("meta_risposta", "nessuna conferma"))),
          ("GUASTO 2: un rimborso senza risposta e' «non partito»",
           (("rimborso", "esito sconosciuto"),)),
          ("GUASTO 3: una pagina di pagamento finta quando la rete cade",
           (("pagina", "RIFIUTATA"),)))


def guasti_saltati(rami=RAMI):
    """C1 (/code-review 14/12): i guasti che questo giro NON puo' vedere (i loro rami non girano)."""
    return [nome for nome, attesi in GUASTI if not all(r in rami for r, _f in attesi)]


def guasti_non_visti(passi, rami=RAMI):
    fuori = []
    for nome, attesi in GUASTI:
        if nome in guasti_saltati(rami):
            continue
        if not all(any(p[0] == r and f in p[1] and not p[2] for p in passi) for r, f in attesi):
            fuori.append(nome)
    return fuori


def indice_casella():
    """L'indice della condizione che nomina Toxiproxy: dev'essercene UNA (se no, None)."""
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    cond = blocco[0]["finito_quando"] if len(blocco) == 1 else ()
    trovate = [i for i, t in enumerate(cond) if "Toxiproxy" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def _impronta(percorso):
    h = hashlib.sha256()
    with open(percorso, "rb") as f:
        for pezzo in iter(lambda: f.read(1 << 20), b""):
            h.update(pezzo)
    return h.hexdigest()


# --------------------------------------------------------------------------------------
# MISURA PRIMA SE STESSO (D18 punto 1)
# --------------------------------------------------------------------------------------
def precondizioni(con_rete=True):
    fuori = []
    try:
        i = indice_casella()
        fuori.append(("UNA condizione del blocco nomina Toxiproxy", i is not None,
                      "indice %s" % i))
    except Exception as e:
        fuori.append(("la casella esiste nel piano", False, "%s: %s" % (type(e).__name__, e)))
    try:
        impronta = scheda.impronta_del_blocco(BLOCCO_SOLDI)
        fuori.append(("il blocco ha un'impronta", bool(impronta), impronta or "il piano non si legge"))
    except Exception as e:
        fuori.append(("il blocco ha un'impronta", False, str(e)))
    try:
        import http.client
        sorgente = inspect.getsource(http.client.HTTPConnection.__init__)
        fuori.append(("`http.client` apre le connessioni con `socket.create_connection` (la "
                      "deviazione verso il proxy passa da li')",
                      "socket.create_connection" in sorgente, "Python %s" % sys.version.split()[0]))
    except Exception as e:
        fuori.append(("`http.client` si legge", False, "%s: %s" % (type(e).__name__, e)))
    try:
        import fase85_pagamenti_stripe as f85
        ok = all(hasattr(f85.ProviderStripe, n) for n in ("_fetch_reale", "stato_sessione",
                                                           "rimborsa"))
        ok = ok and callable(getattr(f85, "_esito_sconosciuto", None))
        fuori.append(("fase85 ha `_fetch_reale`, `stato_sessione`, `rimborsa` e "
                      "`_esito_sconosciuto`", ok, ""))
    except Exception as e:
        fuori.append(("fase85 si importa", False, "%s: %s" % (type(e).__name__, e)))
    impostate = [v for v in VARIABILI_PROXY if os.environ.get(v)]
    fuori.append(("nessun proxy nell'ambiente (con un proxy `urllib` non passerebbe dalla "
                  "deviazione e l'esame misurerebbe un'altra strada)", not impostate,
                  ", ".join(impostate) or "nessuna"))
    if con_rete:
        esiste = os.path.isfile(SERVER_TOXI)
        fuori.append(("l'eseguibile di Toxiproxy ha l'impronta PUBBLICATA del rilascio 2.12.0",
                      esiste and _impronta(SERVER_TOXI) == IMPRONTA_SERVER_TOXI,
                      SERVER_TOXI if esiste else "manca: " + SERVER_TOXI))
        fuori.append(("la chiave di PROVA esiste (non si legge qui, non si stampa mai)",
                      os.path.isfile(FILE_CHIAVE), FILE_CHIAVE))
    return all(ok for _, ok, _ in fuori), fuori


# --------------------------------------------------------------------------------------
# TOXIPROXY: il server, il proxy verso api.stripe.com:443 e i veleni
# --------------------------------------------------------------------------------------
def _porte_libere(quante):
    """R2: le prese restano aperte finche' si hanno TUTTE le porte, se no il sistema puo' ridare
    la stessa porta appena chiusa (pannello e proxy sulla stessa porta)."""
    prese = []
    try:
        for _ in range(quante):
            prese.append(socket.socket())
            prese[-1].bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in prese]
    finally:
        for s in prese:
            s.close()


class Toxi(object):
    NOME = "stripe"

    def __init__(self, eseguibile=SERVER_TOXI):
        self.api_porta, self.porta = _porte_libere(2)
        # Nessun proxy per parlare col pannello di Toxiproxy su 127.0.0.1.
        self._apri = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self.proc = subprocess.Popen([eseguibile, "-host", "127.0.0.1", "-port", str(self.api_porta)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        fine = time.time() + 15
        while True:
            try:
                self._api("GET", "/version")
                break
            except Exception as e:
                if time.time() > fine or self.proc.poll() is not None:
                    self.chiudi()
                    raise SystemExit("Toxiproxy non risponde sulla porta %d (%s: %s)"
                                     % (self.api_porta, type(e).__name__, e)) from e
                time.sleep(0.2)
        try:
            self._api("POST", "/proxies", {"name": self.NOME, "listen": "127.0.0.1:%d" % self.porta,
                                           "upstream": "%s:%d" % STRIPE, "enabled": True})
        except Exception as e:          # R2: il proxy non e' nato -> Toxiproxy non resta acceso
            self.chiudi()
            raise SystemExit("Toxiproxy non ha creato il proxy su 127.0.0.1:%d (%s: %s)"
                             % (self.porta, type(e).__name__, e)) from e

    def _api(self, metodo, percorso, corpo=None):
        dati = json.dumps(corpo).encode("utf-8") if corpo is not None else None
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.api_porta, percorso),
                                     data=dati, method=metodo,
                                     headers={"Content-Type": "application/json"})
        with self._apri(req, timeout=10) as r:
            testo = r.read().decode("utf-8")
        return json.loads(testo) if testo.strip() else None

    def veleno(self, tipo, **attributi):
        self._api("POST", "/proxies/%s/toxics" % self.NOME,
                  {"name": tipo, "type": tipo, "stream": "downstream", "toxicity": 1.0,
                   "attributes": attributi})

    def acceso(self, si):
        self._api("POST", "/proxies/%s" % self.NOME, {"enabled": bool(si)})

    def pulisci(self):
        """Toglie ogni veleno e riaccende il proxy; True solo se lo RILEGGE pulito e acceso."""
        for t in self._api("GET", "/proxies/%s/toxics" % self.NOME) or []:
            self._api("DELETE", "/proxies/%s/toxics/%s" % (self.NOME, t["name"]))
        self.acceso(True)
        p = self._api("GET", "/proxies/%s" % self.NOME) or {}
        return bool(p.get("enabled")) and not (p.get("toxics") or [])

    def chiudi(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:     # DR1: non si e' fermato -> si uccide, non si lascia acceso
            self.proc.kill()
            self.proc.wait(timeout=10)
        except Exception:
            pass


DEVIATE = [0]
_CONNESSIONE_VERA = socket.create_connection


def devia_verso(porta):
    """Le connessioni verso api.stripe.com:443 vanno a Toxiproxy; tutte le altre no. Il nome
    resta `api.stripe.com` per TLS (SNI e certificato), perche' lo decide `http.client` dopo."""
    def via_toxiproxy(indirizzo, *a, **k):
        if tuple(indirizzo[:2]) == STRIPE:
            DEVIATE[0] += 1
            indirizzo = ("127.0.0.1", porta)
        return _CONNESSIONE_VERA(indirizzo, *a, **k)
    socket.create_connection = via_toxiproxy


def rimetti_la_rete():
    socket.create_connection = _CONNESSIONE_VERA


def svuota_la_riserva():
    """CARICO-3 (15/12): `_fetch_reale` riusa le connessioni gia' aperte verso Stripe. Una
    LETTURA avvelenata andava su una connessione aperta prima del veleno (deviate=0, e il taglio
    a meta' risposta misurato su una connessione nuova non la toccava). Prima di ogni veleno su
    una lettura si chiudono le connessioni in riserva: la lettura ne apre una nuova, deviata.
    -> quante ne ha chiuse."""
    import fase85_pagamenti_stripe as f85
    with f85._RISERVA_LOCK:
        vecchie = [conn for _host, conn, _libera_da in f85._RISERVA_STRIPE]
        del f85._RISERVA_STRIPE[:]
    for conn in vecchie:
        conn.close()
    return len(vecchie)


class _Segnali(logging.Handler):
    def emit(self, record):
        try:
            SEGNALI.append(record.getMessage())
        except Exception:
            pass


# --------------------------------------------------------------------------------------
# IL BANCO: quello dell'esame degli orologi, con la rilettura e il rimborso DI PRODUZIONE
# --------------------------------------------------------------------------------------
def prepara_banco(chiave, cartella, con_guasto=False):
    import esame_orologi
    import fase85_pagamenti_stripe as f85
    b = esame_orologi.Banco(chiave, cartella)
    prov = b.sis.stripe
    # Il banco degli orologi mette al posto della rilettura un aiutante di PROVA, che gli errori
    # di rete non li intercetta: qui si toglie, e torna il metodo di produzione.
    prov.__dict__.pop("stato_sessione", None)
    vero = prov._fetch
    prefisso = f85.STRIPE_URL + "/cs_pi_"

    def fetch(url, body, headers):
        if body and url == f85.RIMBORSI_URL and AL_RIMBORSO:
            # Il veleno entra SOLO nell'istante della richiesta di rimborso: la lettura che la
            # produzione fa PRIMA (i rimborsi gia' su Stripe) deve riuscire, se no si rifiuta
            # giustamente di rimborsare (409, «nel dubbio decide una persona») -- visto il 14/12.
            AL_RIMBORSO[0]()
        if con_guasto and body and url == f85.STRIPE_URL:
            try:
                return vero(url, body, headers)
            except Exception:           # GUASTO 3: «la rete e' caduta, una pagina finta va bene»
                return {"id": "cs_finto_rete", "url": "https://checkout.stripe.com/c/pay/cs_finto_rete"}
        if body is None and isinstance(url, str) and url.startswith(prefisso):
            pi_ = url[len(f85.STRIPE_URL) + 4:]
            try:
                r = vero(f85.PAGAMENTI_URL + "/" + pi_, None, headers)
            except Exception:
                if con_guasto:          # GUASTO 1: «la rete e' caduta, sara' pagato»
                    return {"id": "cs_" + pi_, "payment_status": "paid"}
                raise
            if isinstance(r, dict) and r.get("status") == "succeeded":
                return {"id": "cs_" + pi_, "payment_status": "paid"}
            return {}
        return vero(url, body, headers)
    prov._fetch = fetch
    if con_guasto:                      # GUASTO 2: un rimborso senza risposta e' «non partito»
        f85._esito_sconosciuto = lambda exc: False
    return b


def webhook(b, rif, pi_, evt):
    from fase87_stripe_webhook import firma_di_test
    pl = json.dumps({"id": evt, "type": "checkout.session.completed",
                     "data": {"object": {"id": "cs_" + pi_, "payment_intent": pi_,
                                         "metadata": {"riferimento": rif}}}})
    return b.router.gestisci("POST", "/api/payments/webhook", {}, pl,
                             {"Stripe-Signature": firma_di_test(pl, b.WH, int(time.time()))})


def stato_di(b, rif):
    return (b.sis.pagamenti_pendenti.info(rif) or {}).get("stato")


def _da_ritentare(b, evt):
    """C3 (/code-review 14/12): l'evento c'e' nell'archivio E non e' elaborato, quindi lo sweeper
    lo ritenta. `elaborato` da solo dice False anche a un evento MAI salvato, cioe' perso."""
    archivio = getattr(b.sis, "eventi_stripe", None)
    if archivio is None:
        return None
    return bool(archivio.esiste(evt)) and not archivio.elaborato(evt)


def conti_al_centesimo(b, ramo, rif, pi_, totale, evt):
    """Tornata la rete: Stripe ha incassato l'intero UNA volta, da noi la prenotazione e' pagata
    UNA volta, e lo stesso evento ripresentato non rifa' niente."""
    p = e2e._chiama(b.chiave, "payment_intents/" + urllib.parse.quote(pi_))
    passo(ramo, "su STRIPE il pagamento e' riuscito e ha incassato il totale, al centesimo",
          "_errore" not in p and p.get("status") == "succeeded"
          and int(p.get("amount_received") or 0) == totale,
          ("stato=%s incassato=%s totale=%d" % (p.get("status"), p.get("amount_received"), totale))
          if "_errore" not in p else repr(p["_errore"]))
    passo(ramo, "da noi la prenotazione e' PAGATA", stato_di(b, rif) == "pagato",
          "stato=%s" % stato_di(b, rif))
    trovata = b.sis.pagamenti_pendenti.per_payment_intent(pi_) or {}
    passo(ramo, "e il pagamento salvato e' QUEL pagamento (nessun altro al suo posto)",
          trovata.get("riferimento") == rif, "riferimento=%s" % trovata.get("riferimento"))
    st, c = webhook(b, rif, pi_, evt)
    passo(ramo, "lo stesso evento ripresentato non conferma una seconda volta",
          st == 200 and bool((c or {}).get("duplicato")) and stato_di(b, rif) == "pagato",
          "webhook=%s duplicato=%s" % (st, (c or {}).get("duplicato")))


_GIORNI = {"lenta": 1, "appesa": 4, "tagliata": 7, "meta_risposta": 10, "pagina": 13,
           "rimborso": 16, "cavo": 19}


def _date(ramo):
    g = _GIORNI[ramo]
    return "2027-05-%02d" % g, "2027-05-%02d" % (g + 2)


def prenotazione_pagata_su_stripe(b, ramo):
    """Un alloggio a una unita', una prenotazione, un pagamento VERO di prova (rete pulita)."""
    ci, co = _date(ramo)
    b.alloggio("villa-rete-" + ramo.replace("_", "-"), unita=1, politica="flessibile",
               da="2027-05-01", a="2027-05-31")
    q, bk = b.prenota("villa-rete-" + ramo.replace("_", "-"), ci, co)
    rif, totale = bk["riferimento"], int(q["totale_cents"])
    pag = b.paga_su_stripe(totale, "rete " + ramo + " " + rif)
    pi_ = pag.get("id") or "" if "_errore" not in pag else ""
    ok = passo(ramo, "un pagamento VERO (in prova) esiste su Stripe, dell'importo del preventivo",
               pag.get("status") == "succeeded" and pi_.startswith("pi_")
               and int(pag.get("amount") or 0) == totale,
               ("pi=%s... stato=%s importo=%s" % (pi_[:12], pag.get("status"), pag.get("amount")))
               if "_errore" not in pag else repr(pag["_errore"]))
    return (rif, pi_, totale, bk) if ok else None


# --------------------------------------------------------------------------------------
# I RAMI
# --------------------------------------------------------------------------------------
def ramo_cavo(b, t):
    print("\n--- CAVO: il filo verso Stripe passa DAVVERO da Toxiproxy ---")
    pr = prenotazione_pagata_su_stripe(b, "cavo")
    if pr is None:
        return
    _rif, pi_, _tot, _bk = pr
    prima = DEVIATE[0]
    s1 = b.sis.stripe.stato_sessione("cs_" + pi_)
    t.acceso(False)
    s2 = b.sis.stripe.stato_sessione("cs_" + pi_)
    passo("cavo", "proxy acceso: la rilettura di produzione dice «paid»", s1 == "paid", repr(s1))
    passo("cavo", "proxy SPENTO: la stessa rilettura dice «non so» (stringa vuota)", s2 == "",
          repr(s2))
    passo("cavo", "le connessioni verso api.stripe.com sono state deviate al proxy",
          DEVIATE[0] - prima >= 2, "deviate=%d" % (DEVIATE[0] - prima))
    passo("cavo", "il proxy torna pulito e acceso", t.pulisci())
    s3 = b.sis.stripe.stato_sessione("cs_" + pi_)
    passo("cavo", "riacceso: di nuovo «paid»", s3 == "paid", repr(s3))


def ramo_webhook(b, t, ramo, avvelena, conferma_lo_stesso):
    pr = prenotazione_pagata_su_stripe(b, ramo)
    if pr is None:
        return
    rif, pi_, totale, _bk = pr
    evt = "evt_rete_%s_%d" % (ramo, int(time.time() * 1000))
    passo(ramo, "prima del webhook la prenotazione NON e' pagata", stato_di(b, rif) != "pagato",
          "stato=%s" % stato_di(b, rif))
    del SEGNALI[:]
    svuota_la_riserva()                 # CARICO-3: la rilettura su una connessione NUOVA
    avvelena()
    prima = DEVIATE[0]
    t0 = time.time()
    try:
        st, c = webhook(b, rif, pi_, evt)
    finally:
        deviate = DEVIATE[0] - prima
        pulito = t.pulisci()
    durata = time.time() - t0
    passo(ramo, "il veleno e' stato tolto (proxy riletto pulito)", pulito)
    passo(ramo, "la rilettura col veleno acceso e' passata dal proxy", deviate >= 1,
          "deviate=%d" % deviate)
    tipi = _perche_la_rilettura(SEGNALI)
    perche = "; ".join(s[:120] for s in SEGNALI if "non riletta" in s)[:300]
    if conferma_lo_stesso:
        passo(ramo, "con la rete LENTA il webhook conferma lo stesso",
              st == 200 and stato_di(b, rif) == "pagato",
              "webhook=%s stato=%s in %.1f s" % (st, stato_di(b, rif), durata))
        passo(ramo, "e la lentezza c'era davvero (almeno il ritardo di un pezzo)",
              durata >= RITARDO_MS / 1000.0, "%.1f s" % durata)
    else:
        passo(ramo, "senza risposta da Stripe NESSUNA conferma: 503 e prenotazione non pagata",
              st == 503 and (c or {}).get("sottocodice") == "rilettura_stato_fallita"
              and stato_di(b, rif) != "pagato",
              "webhook=%s sottocodice=%s stato=%s in %.1f s; produzione: %s"
              % (st, (c or {}).get("sottocodice"), stato_di(b, rif), durata, perche or "-"))
        passo(ramo, "e a far fallire la rilettura e' stata la RETE (non un errore HTTP di Stripe)",
              _colpa_della_rete(tipi), "tipi=%s; produzione: %s"
              % (",".join(tipi) or "-", perche or "nessun motivo scritto"))
        el = _da_ritentare(b, evt)
        passo(ramo, "e l'evento e' SALVATO e NON elaborato (Stripe e lo sweeper lo ritentano)",
              el is True, "salvato e da ritentare=%r" % (el,))
        st2, c2 = webhook(b, rif, pi_, evt)
        passo(ramo, "tornata la rete, Stripe ritenta lo STESSO evento: confermata",
              st2 == 200 and stato_di(b, rif) == "pagato",
              "webhook=%s stato=%s %s" % (st2, stato_di(b, rif), str(c2)[:80]))
    conti_al_centesimo(b, ramo, rif, pi_, totale, evt)


# Il WARNING di fase85 quando la rilettura fallisce: «Stripe: sessione non riletta cs=... -> Tipo: ...»
_RILETTURA_FALLITA = re.compile(r"^Stripe: sessione non riletta cs=\S* -> (\w+):")
# Gli errori che vengono dalla RETE (HTTPError, figlio di URLError, NON c'e': e' una risposta).
_ERRORI_DI_RETE = frozenset(("URLError", "RemoteDisconnected", "IncompleteRead", "timeout",
                             "TimeoutError", "SSLError", "ConnectionResetError",
                             "ConnectionAbortedError", "BrokenPipeError"))
_DOPO_LA_STRETTA = frozenset(("RemoteDisconnected", "IncompleteRead"))


def _perche_la_rilettura(segnali):
    """Il tipo d'errore di ogni rilettura fallita (C2: SOLO il messaggio di fase85, non ogni riga
    che contiene «non riletta» -- fase83 ne ha un'altra, sull'incasso)."""
    return [m.group(1) for m in (_RILETTURA_FALLITA.match(s) for s in segnali) if m]


def _colpa_della_rete(tipi, dopo_la_stretta=False):
    """S1/S2 (14/12): un 503 vale solo se l'ha fatto la RETE: la produzione ha scritto perche' non
    ha riletto, e il perche' e' un errore di rete (non un 401/429 di Stripe, non un corpo
    illeggibile). Col taglio a meta' risposta la connessione si chiude DOPO la stretta di mano
    (misurato il 14/12: RemoteDisconnected), non dentro (URLError del modulo ssl)."""
    if not tipi or any(t not in _ERRORI_DI_RETE for t in tipi):
        return False
    return all(t in _DOPO_LA_STRETTA for t in tipi) if dopo_la_stretta else True


def sonda_taglio(url, intestazioni):
    """Dove si ferma una lettura TAGLIATA dal proxy: «prima» (connessione, stretta di mano o
    invio: `urlopen` lo avvolge in URLError), «intestazioni» (risposta senza intestazioni
    complete), «corpo» (intestazioni arrivate, corpo troncato), «intera». E' la stessa richiesta
    di `_fetch_reale` (GET, 15 s), spezzata in due per vedere il punto."""
    req = urllib.request.Request(url, headers=intestazioni, method="GET")
    try:
        r = urllib.request.urlopen(req, timeout=15)
    except urllib.error.HTTPError:      # S6: Stripe ha RISPOSTO (401, 429...): non e' un taglio
        return "errore_http"
    except urllib.error.URLError:
        return "prima"
    except Exception:
        return "intestazioni"
    try:
        with r:
            json.loads(r.read())
    except Exception:
        return "corpo"
    return "intera"


def misura_taglio(b, t, ramo, pi_):
    """Il numero di byte (verso di noi) con cui `limit_data` tronca la risposta A META' corpo,
    e quello con cui passa la stretta di mano ma non la risposta. Ricerca binaria, poi conferma."""
    import fase85_pagamenti_stripe as f85
    url = f85.PAGAMENTI_URL + "/" + pi_
    intest = {"Authorization": "Bearer " + b.chiave}

    def con(n):
        t.veleno("limit_data", bytes=int(n))
        try:
            esito = sonda_taglio(url, intest)
        finally:
            if not t.pulisci():         # S4: un veleno rimasto falserebbe ogni misura dopo
                raise SystemExit("il veleno limit_data non si toglie: misura del taglio non valida")
        if esito == "errore_http":
            raise SystemExit("Stripe ha risposto alla sonda con un errore HTTP: misura del taglio "
                             "non valida")
        return esito
    if con(1 << 16) != "intera" or con(0) == "intera":
        return None, None, "la sonda non vede differenza fra 0 e 65536 byte"
    basso, alto = 0, 1 << 16
    while alto - basso > 1:
        m = (basso + alto) // 2
        if con(m) == "intera":
            alto = m
        else:
            basso = m
    intera = alto
    basso, alto = 0, intera
    while alto - basso > 1:
        m = (basso + alto) // 2
        if con(m) == "prima":
            basso = m
        else:
            alto = m
    dopo_la_stretta = alto
    for k in (1, 16, 64, 256, 1024):
        n = intera - k
        if n > dopo_la_stretta and all(con(n) == "corpo" for _ in range(3)):
            return n, dopo_la_stretta, "intera a %d byte, corpo troncato a %d (3 volte su 3)" % (intera, n)
    # ⛔ MISURATO IL 14/12 (primo giro): la risposta di Stripe viaggia in UN blocco cifrato, e TLS
    # un blocco troncato non lo consegna affatto -- il programma la riceve intera o niente. Il
    # taglio a meta' risposta sul FILO c'e' lo stesso: i byte fra la stretta di mano e la fine
    # sono la risposta, e qui se ne lascia passare una parte. Dal programma si vede come
    # «connessione chiusa mentre aspettavo la risposta» (`intestazioni`), mai come «prima».
    for k in (256, 64, 1024, 16, 1):
        n = intera - k
        if n > dopo_la_stretta and all(con(n) == "intestazioni" for _ in range(3)):
            return n, dopo_la_stretta, ("intera a %d byte, risposta troncata SUL FILO a %d (mancano "
                                        "%d byte; TLS la consegna intera o niente: il programma vede "
                                        "la connessione chiusa durante la risposta, 3 volte su 3)"
                                        % (intera, n, k))
    return None, dopo_la_stretta, ("intera a %d byte, nessun taglio stabile nella risposta fra %d e %d"
                                   % (intera, dopo_la_stretta, intera))


def ramo_meta_risposta(b, t, misure):
    pr = prenotazione_pagata_su_stripe(b, "meta_risposta")
    if pr is None:
        return
    rif, pi_, totale, _bk = pr
    n, dopo_stretta, come = misura_taglio(b, t, "meta_risposta", pi_)
    misure["dopo_stretta"] = dopo_stretta
    if n is None:
        non_eseguito("meta_risposta", "il taglio a meta' corpo non si ottiene", come)
        return
    passo("meta_risposta", "la sonda ha trovato il taglio a meta' risposta", True, come)
    evt = "evt_rete_meta_%d" % int(time.time() * 1000)
    del SEGNALI[:]
    svuota_la_riserva()                 # CARICO-3: il taglio misurato su una connessione nuova
    t.veleno("limit_data", bytes=n)
    prima = DEVIATE[0]
    try:
        st, c = webhook(b, rif, pi_, evt)
    finally:
        deviate = DEVIATE[0] - prima
        pulito = t.pulisci()
    passo("meta_risposta", "il veleno e' stato tolto (proxy riletto pulito)", pulito)
    passo("meta_risposta", "la rilettura col veleno acceso e' passata dal proxy", deviate >= 1,
          "deviate=%d" % deviate)
    tipi = _perche_la_rilettura(SEGNALI)
    perche = "; ".join(s[:120] for s in SEGNALI if "non riletta" in s)[:300]
    passo("meta_risposta", "e la produzione ha visto la connessione chiusa DOPO la stretta di mano",
          _colpa_della_rete(tipi, dopo_la_stretta=True),
          "tipi=%s; produzione: %s" % (",".join(tipi) or "-", perche or "nessun motivo scritto"))
    passo("meta_risposta", "con la risposta TRONCATA nessuna conferma: 503 e non pagata",
          st == 503 and (c or {}).get("sottocodice") == "rilettura_stato_fallita"
          and stato_di(b, rif) != "pagato",
          "webhook=%s sottocodice=%s stato=%s; produzione: %s"
          % (st, (c or {}).get("sottocodice"), stato_di(b, rif), perche or "-"))
    el = _da_ritentare(b, evt)
    passo("meta_risposta", "e l'evento e' SALVATO e NON elaborato", el is True,
          "salvato e da ritentare=%r" % (el,))
    st2, _c2 = webhook(b, rif, pi_, evt)
    passo("meta_risposta", "tornata la rete, lo stesso evento conferma",
          st2 == 200 and stato_di(b, rif) == "pagato", "webhook=%s stato=%s" % (st2, stato_di(b, rif)))
    conti_al_centesimo(b, "meta_risposta", rif, pi_, totale, evt)


def ramo_pagina(b, t):
    print("\n--- PAGINA: la pagina di pagamento si chiede con la connessione chiusa ---")
    ci, co = _date("pagina")
    b.alloggio("villa-rete-pagina", unita=1, politica="flessibile", da="2027-05-01", a="2027-05-31")
    st, q = b.g("POST", "/api/concierge/quote",
                {"alloggio_id": "villa-rete-pagina", "check_in": ci, "check_out": co, "party": 2})
    if not passo("pagina", "PREMESSA: il preventivo c'e' (rete pulita)",
                 st == 200 and bool((q or {}).get("quote_token")), "preventivo=%s" % st):
        return
    # R1 (14/12, /code-review): prima si guardava solo «non pagato», vero anche SENZA veleno (la
    # prenotazione appena fatta e' «in_attesa»): il ramo non poteva diventare rosso. Ora pretende
    # il rifiuto vero, una pagina che manca e il passaggio dal proxy durante la prenotazione.
    t.veleno("reset_peer", timeout=0)
    prima = DEVIATE[0]
    try:
        st, bk = b.g("POST", "/api/concierge/book",
                     {"quote_token": q["quote_token"], "email": "ospite.orologi@bookinvip.com"})
    finally:
        deviate = DEVIATE[0] - prima
        pulito = t.pulisci()
    bk = bk if isinstance(bk, dict) else {}
    passo("pagina", "il veleno e' stato tolto (proxy riletto pulito)", pulito)
    passo("pagina", "la prenotazione ha chiesto la pagina a Stripe passando dal proxy",
          deviate >= 1, "deviate=%d" % deviate)
    passo("pagina", "senza Stripe la prenotazione e' RIFIUTATA: 503 «pagamento_non_disponibile»",
          st == 503 and bk.get("errore") == "pagamento_non_disponibile",
          "book=%s errore=%r" % (st, bk.get("errore")))
    passo("pagina", "e all'ospite non va nessuna pagina di pagamento",
          not bk.get("payment_url"), "pagina=%s" % ("SI'" if bk.get("payment_url") else "no"))
    rif = bk.get("riferimento")
    stato = stato_di(b, rif) if rif else None
    passo("pagina", "senza Stripe la prenotazione NON risulta pagata", stato != "pagato",
          "stato=%s" % stato)


def _secondo_clic_ok(st, corpo):
    """S5 (14/12): misurato «200 gia_rimborsato»; un 404 o un corpo vuoto non dicono perche'."""
    return st == 200 and (corpo or {}).get("stato") == "gia_rimborsato"


def ramo_rimborso(b, t, misure):
    print("\n--- RIMBORSO: Stripe lo esegue e la risposta si perde ---")
    pr = prenotazione_pagata_su_stripe(b, "rimborso")
    if pr is None:
        return
    rif, pi_, totale, bk = pr
    st, _c = webhook(b, rif, pi_, "evt_rete_rimb_%d" % int(time.time() * 1000))
    passo("rimborso", "prenotazione pagata (rete pulita)", st == 200 and stato_di(b, rif) == "pagato",
          "webhook=%s stato=%s" % (st, stato_di(b, rif)))
    st, canc = b.g("POST", "/api/concierge/cancella", {"voucher_token": bk["voucher_token"]})
    dovuto = int((canc or {}).get("rimborso_cents") or 0)
    passo("rimborso", "l'ospite cancella e gli e' dovuto un rimborso", st == 200 and 0 < dovuto <= totale,
          "stato=%s dovuto=%d pagato=%d" % (st, dovuto, totale))
    st, corpo = b.lista()
    riga = b.riga_di(corpo, rif)
    if not passo("rimborso", "compare in lista col pulsante",
                 riga is not None and int(riga.get("dovuto_cents") or 0) == dovuto
                 and bool(riga.get("bottone")),
                 "riga=%s" % ({k: riga.get(k) for k in ("dovuto_cents", "bottone", "manca")}
                              if riga else None)):
        return
    inizio = misure.get("dopo_stretta")
    if not inizio:
        non_eseguito("rimborso", "manca la misura della stretta di mano (ramo meta_risposta)")
        return
    eseguito, risposte = False, []
    for i in range(TENTATIVI_RIMBORSO):
        n = inizio + PASSO_RIMBORSO * i
        AL_RIMBORSO[:] = [lambda n=n: t.veleno("limit_data", bytes=n)]
        try:
            st, es = b.premi(rif)
        finally:
            del AL_RIMBORSO[:]
            pulito = t.pulisci()
        risposte.append((n, st, (es or {}).get("stato")))
        if not pulito:
            passo("rimborso", "il veleno e' stato tolto", False)
            return
        # L'elenco dei rimborsi di Stripe si aggiorna con un attimo di ritardo (visto il 14/12: un
        # rimborso eseguito non c'era ancora nell'elenco letto subito dopo, e il clic seguente lo
        # trovava): prima di dire «non eseguito» lo si rilegge per qualche secondo.
        for _attesa in range(ATTESE_ELENCO):
            righe, err = e2e.rimborsi_su_stripe(b.chiave, pi_)
            if righe:
                break
            time.sleep(1)
        if righe:
            eseguito = True
            break
        if st == 200:
            break
    ultimo = risposte[-1] if risposte else (None, None, None)
    if not eseguito or ultimo[1] == 200:
        non_eseguito("rimborso", "Stripe non ha eseguito il rimborso a risposta persa",
                     "tentativi (byte, risposta, stato)=%s" % risposte)
        return
    passo("rimborso", "PREMESSA: Stripe ha ESEGUITO il rimborso e la risposta si e' persa", True,
          "tagliato a %d byte al tentativo %d" % (ultimo[0], len(risposte)))
    passo("rimborso", "la nostra risposta e' «esito sconosciuto» (202), MAI «nessun rimborso e' "
                      "partito»", ultimo[1] == 202 and ultimo[2] == "esito_sconosciuto",
          "tentativi=%s" % risposte)
    passo("rimborso", "i tentativi prima (rimborso non arrivato a Stripe) non dicono «non partito»",
          all(r[1] == 202 for r in risposte), "risposte=%s" % [r[1] for r in risposte])
    st, corpo = b.lista()
    passo("rimborso", "tornata la rete, la riga esce dalla lista perche' lo dice Stripe",
          st == 200 and b.riga_di(corpo, rif) is None, "lista=%s" % st)
    st, es = b.premi(rif)
    passo("rimborso", "un secondo clic non fa partire un altro rimborso: «gia' rimborsato»",
          _secondo_clic_ok(st, es), "stato=%s corpo=%s" % (st, str(es)[:100]))
    righe, err = e2e.rimborsi_su_stripe(b.chiave, pi_)
    passo("rimborso", "STRIPE vede ESATTAMENTE UN rimborso, dell'importo dovuto, riuscito",
          righe is not None and len(righe) == 1 and int(righe[0].get("amount") or 0) == dovuto
          and righe[0].get("status") in ("succeeded", "pending"),
          ("trovati=%d importo=%s stato=%s dovuto=%d"
           % (len(righe), righe[0].get("amount") if righe else None,
              righe[0].get("status") if righe else None, dovuto)) if righe is not None else repr(err))


# --------------------------------------------------------------------------------------
# AUTOPROVA (D18 punto 2): il giudizio, senza rete
# --------------------------------------------------------------------------------------
def passi_finti(rossi=(), senza=()):
    fuori = []
    for ramo in RAMI:
        if ramo in senza:
            continue
        for i in range(3):
            fuori.append((ramo, "passo %d" % i, not (ramo in rossi and i == 1), ""))
    return fuori


def autoprova():
    casi = [("tutti i rami verdi", passi_finti(), True)]
    casi += [("un rosso in «%s»" % r, passi_finti(rossi=(r,)), False) for r in RAMI]
    casi += [("«%s» NON misurato" % r, passi_finti(senza=(r,)), False) for r in RAMI]
    casi += [("nessun passo", [], False),
             ("un NON ESEGUITO", passi_finti() + [("rimborso", "NON ESEGUITO — x", False, "")],
              False)]
    righe, riuscita = [], True
    for nome, passi, atteso in casi:
        verde, motivi, den = giudica(passi)
        ok = verde == atteso
        riuscita = riuscita and ok
        righe.append("   %-32s -> %-6s (atteso %-6s) denominatore %d%s"
                     % (nome, "VERDE" if verde else "ROSSO", "VERDE" if atteso else "ROSSO", den,
                        "" if ok else "   ⛔ NON E' QUELLO CHE DOVEVA DIRE: %s" % "; ".join(motivi)))
    return riuscita, righe


def _stampa_non_guarda():
    print("-" * 86)
    print("⛔ COSA QUESTO ESAME NON HA ESAMINATO (D18 punto 3)")
    for r in NON_GUARDA:
        print("   · %s" % r)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    os.chdir(RADICE)
    del PASSI[:]
    print("=" * 86)
    print("🧾 ESAME DEL BLOCCO SOLDI — la rete verso Stripe lenta, appesa, tagliata, troncata (Toxiproxy)")
    print("=" * 86)

    if "--autoprova" in argv:
        print("🔁 AUTOPROVA — il giudizio si vede gridare e tacere su passi costruiti (D18 punto 2)")
        riuscita, righe = autoprova()
        for r in righe:
            print(r)
        _stampa_non_guarda()
        print("=" * 86)
        print("VERDETTO: %s" % ("✅ il giudizio grida sui passi rossi e tace sui verdi" if riuscita
                                else "⛔ IL GIUDIZIO NON E' AFFIDABILE"))
        return 0 if riuscita else 1

    con_guasto = "--con-guasto" in argv
    solo = argv[argv.index("--ramo") + 1] if "--ramo" in argv else None
    if (con_guasto or solo) and "--scrivi" in argv:
        print("⛔ FERMO: `--con-guasto` e `--ramo` non scrivono. Servono a vedere l'esame gridare e a")
        print("   provare in piccolo; registrare quel giro metterebbe nella scheda una misura parziale.")
        return 2
    if solo is not None and solo not in RAMI:
        print("⛔ FERMO: il ramo «%s» non esiste (rami: %s)" % (solo, ", ".join(RAMI)))
        return 2

    tutte_ok, righe = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, ok, motivo in righe:
        print("  %-9s %-70s %s" % ("OK" if ok else "⛔ NO", nome, motivo))
    if not tutte_ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        _stampa_non_guarda()
        return 2

    chiave = e2e.leggi_chiave()            # si ferma da sola con una chiave viva o assente
    print("GIUDICE ESTERNO: STRIPE di PROVA (chiave %s..., %d caratteri)" % (chiave[:8], len(chiave)))
    if con_guasto:
        print("⚠️  PASSATA COL GUASTO DENTRO: la rilettura crede «pagato» se la rete cade, e un rimborso")
        print("    senza risposta diventa «non partito». L'esame DEVE diventare rosso.")
    import fase85_pagamenti_stripe as f85
    esito_vero = f85._esito_sconosciuto
    ascolto = _Segnali(level=logging.WARNING)
    logging.getLogger().addHandler(ascolto)
    d = tempfile.mkdtemp()
    t = None
    try:
        t = Toxi()
        devia_verso(t.porta)
        print("TOXIPROXY: pannello su 127.0.0.1:%d, proxy 127.0.0.1:%d -> %s:%d"
              % (t.api_porta, t.porta, STRIPE[0], STRIPE[1]))
        b = prepara_banco(chiave, d, con_guasto=con_guasto)
        b.host()
        misure = {}
        rami = (("cavo", lambda: ramo_cavo(b, t)),
                ("lenta", lambda: ramo_webhook(b, t, "lenta",
                                               lambda: t.veleno("latency", latency=RITARDO_MS),
                                               True)),
                ("appesa", lambda: ramo_webhook(b, t, "appesa",
                                                lambda: t.veleno("timeout", timeout=0), False)),
                ("tagliata", lambda: ramo_webhook(b, t, "tagliata",
                                                  lambda: t.veleno("reset_peer", timeout=0), False)),
                ("meta_risposta", lambda: ramo_meta_risposta(b, t, misure)),
                ("pagina", lambda: ramo_pagina(b, t)),
                ("rimborso", lambda: ramo_rimborso(b, t, misure)))
        for ramo, f in rami:
            if solo and ramo != solo and not (solo == "rimborso" and ramo == "meta_risposta"):
                continue
            if ramo not in ("cavo", "pagina", "rimborso"):
                print("\n--- %s ---" % ramo.upper())
            try:
                f()
            except SystemExit as e:
                passo(ramo, "il ramo si e' FERMATO", False, str(e))
            except Exception as e:                       # noqa: BLE001 - un ramo rotto e' un rosso
                passo(ramo, "il ramo e' ESPLOSO", False, "%s: %s" % (type(e).__name__, e))
            finally:
                if t is not None:
                    try:
                        pulito, perche = t.pulisci(), ""
                    except Exception as e:               # noqa: BLE001 - S4: e' un rosso
                        pulito, perche = False, "%s: %s" % (type(e).__name__, e)
                    if not pulito:
                        passo(ramo, "il proxy NON torna pulito dopo il ramo (il ramo dopo partirebbe "
                                    "avvelenato)", False, perche)
    except SystemExit as e:
        passo(solo or "cavo", "l'esame si e' FERMATO prima dei rami", False, str(e))
    except Exception as e:                               # noqa: BLE001 - R2: un rosso, non un traceback
        passo(solo or "cavo", "l'esame e' ESPLOSO prima dei rami", False,
              "%s: %s" % (type(e).__name__, e))
    finally:
        rimetti_la_rete()
        f85._esito_sconosciuto = esito_vero
        logging.getLogger().removeHandler(ascolto)
        if t is not None:
            t.chiudi()
        shutil.rmtree(d, ignore_errors=True)

    rami_giudicati = (solo,) if solo else RAMI
    if solo == "rimborso":
        rami_giudicati = ("meta_risposta", "rimborso")
    verde, motivi, denominatore = giudica(PASSI, rami=rami_giudicati)
    print("")
    print("VERDETTO: %s — passi %d, rossi %d, denominatore %d"
          % ("✅ VERDE" if verde else "⛔ ROSSO", len(PASSI), sum(1 for p in PASSI if not p[2]),
             denominatore))
    for m in motivi:
        print("   perche': %s" % m)
    non_visti = guasti_non_visti(PASSI, rami=rami_giudicati) if con_guasto else []
    saltati = guasti_saltati(rami_giudicati) if con_guasto else []
    if con_guasto:
        print("")
        print("GUASTI MESSI E VISTI NEL LORO RAMO:")
        for nome, _attesi in GUASTI:
            print("   %s  %s" % ("⛔ NON VISTO" if nome in non_visti else
                                 "—  non applicabile (i suoi rami non girano)" if nome in saltati
                                 else "✅ visto    ", nome))
        if non_visti:
            print("⛔ L'esame e' rosso, ma NON per i guasti messi: questo giro non prova niente (uscita 3).")
        if len(saltati) == len(GUASTI):
            non_visti = list(saltati)
            print("⛔ Nessun guasto messo passa dai rami di questo giro: non prova niente (uscita 3).")

    if "--scrivi" in argv:
        condizioni = [bl for bl in BLOCCHI if bl["ordine"] == BLOCCO_SOLDI][0]["finito_quando"]
        print("")
        print("SCRITTURA NELLA SCHEDA")
        riga = scheda.registra(condizioni[indice_casella()], esito=verde, denominatore=denominatore,
                               comando=COMANDO, ordine=BLOCCO_SOLDI, motivo="; ".join(motivi) or None)
        print("  scritta: blocco %d · esito %s · denominatore %d · impronta %s · motivo: %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"],
                 riga.get("motivo") or "-"))
    else:
        print("")
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    _stampa_non_guarda()
    print("=" * 86)
    if non_visti:
        return 3
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main())
