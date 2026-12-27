"""L'ESAME DELLA CASELLA DEL CARICO DEL BLOCCO SOLDI — «sotto carico (Locust: molti ospiti che
pagano e molti webhook nello stesso momento, numero e durata dichiarati) nessun pagamento si duplica
o si perde, nessuna risposta e' un errore 5xx non gestito, e i conti tornano al centesimo».

    python collaudi/esame_carico.py                misura e MOSTRA (numeri dichiarati qui sotto)
    python collaudi/esame_carico.py --scrivi       misura e SCRIVE nella scheda (anche un rosso)
    python collaudi/esame_carico.py --piccolo      3 ospiti per 20 secondi: prova in piccolo, NON scrive
    python collaudi/esame_carico.py --con-guasto   due guasti nel server: deve gridare, NON scrive mai
    python collaudi/esame_carico.py --autoprova    il giudizio sui registri, nelle due direzioni, senza rete

I NUMERI, DICHIARATI (la casella li pretende): `OSPITI` ospiti accesi tutti nello stesso secondo,
per `DURATA_S` secondi, ognuno ricomincia ogni `PACING_S` secondi: preventivo, prenotazione, paga
su Stripe di PROVA (una carta su `RIFIUTATA_OGNI` e' rifiutata), poi la notifica di Stripe DUE volte
nello stesso istante e una seconda notifica diversa per lo stesso fatto. Il tetto e' quello di
Stripe in prova (25 richieste al secondo, docs.stripe.com/rate-limits, letto il 14/12/2026): ogni
ospite costa a Stripe circa cinque richieste, quindi 30 ospiti ogni 10 secondi stanno sotto.

COME E' FATTO. Il server e' quello di produzione (`fase83_server.servi`, con le sue spazzole
accese) su un sistema vero in una cartella temporanea, in un PROCESSO a parte; gli ospiti li guida
Locust 2.48.0 (`strumenti_verifica\\locust_venv`, Python 3.11, fuori dal repository) da un altro
processo, solo via HTTP (`collaudi/locust_carico.py`). Finito il carico si fa quello che fa Stripe:
ogni notifica che non ha avuto un 2xx si rimanda, lo stesso evento, fino a cinque volte. Poi il
server si spegne e si giudica dagli ARCHIVI, rileggendo ogni pagamento da Stripe:
  · nessun 5xx non gestito (un 503 col suo codice e' gestito: Stripe ritenta) e nessuna connessione
    rotta;
  · ogni pagamento riuscito su Stripe ha la SUA prenotazione pagata (nessuno perso);
  · nessuna prenotazione pagata senza un pagamento riuscito, e tante pagate quanti pagamenti
    riusciti (nessuno doppio);
  · Stripe ha incassato, al centesimo, la somma delle prenotazioni pagate;
  · il giudice esterno `fase202` (gli invarianti degli archivi I1-I5) non vede violazioni.

LA RILETTURA. Il Checkout vero non si completa senza browser: la sessione e' `cs_` + il pagamento
vero, e la lettura di quella sessione si risponde dal PaymentIntent vero (come `esame_orologi`), al
livello di `_fetch`: la rilettura e i suoi errori restano quelli di produzione.

⛔ LA CHIAVE NON SI STAMPA MAI; con una chiave viva si ferma (`e2e_rimborso_stripe.leggi_chiave`).
⛔ Mai sul sito vero: il server e' acceso qui, su 127.0.0.1.
⛔ D18: `precondizioni()` ferma il giro; `--autoprova` e `--con-guasto`; `NON_GUARDA`; guardia
   `test_pipeline_ci.TestLEsameDelCaricoNonPuoBARARE`.
"""
import calendar
import json
import os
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
import e2e_rimborso_stripe as e2e  # noqa: E402

BLOCCO_SOLDI = 1
COMANDO = "python collaudi/esame_carico.py --scrivi"
RAMI = ("carico", "conti")
OSPITI, DURATA_S, PACING_S, RIFIUTATA_OGNI = 30, 120, 10, 8
PICCOLO = (3, 20)
RITENTATIVI = 5
# Quanto Stripe aspetta la risposta a una notifica: NON e' pubblicato (support.stripe.com «Webhooks:
# how to investigate and fix "Timed out"»: rispondere subito); le misure riportate vanno da 10 a 20
# secondi (hookdeck.com, 2026). Si prende la piu' prudente: oltre, per Stripe e' una consegna fallita.
ATTESA_STRIPE_S = 10
ALLOGGI, UNITA, GIORNI = 10, 50, 60
INIZIO = "2027-07-01"
WH = "whsec_esame_orologi"              # il segreto delle notifiche del banco (`esame_orologi.Banco.WH`)
FILE_CHIAVE = e2e.FILE_CHIAVE
# CARICO-2 (15/12): sul PC quello di `strumenti_verifica`; se li' non c'e' (giro di GitHub
# `carico.yml`, che mette il suo ambiente di Locust fra i programmi del sistema) quello che il
# sistema trova. Il percorso NON si legge da una variabile d'ambiente: semgrep lo segnala come
# comando deciso da fuori (giro 49473297689). La versione la controllano comunque le precondizioni.
_LOCUST_PC = os.path.join(
    os.path.expanduser("~"), "strumenti_verifica", "locust_venv", "Scripts", "locust.exe")
LOCUST = _LOCUST_PC if os.path.isfile(_LOCUST_PC) else (shutil.which("locust") or _LOCUST_PC)
VERSIONE_LOCUST = "2.48.0"
LOCUSTFILE = os.path.join(QUI, "locust_carico.py")
VARIABILI_PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY")

NON_GUARDA = (
    "la modalita' viva: tutto e' in PROVA (`sk_test`), e l'esame si rifiuta con una chiave viva",
    "il sito vero e il suo nginx: il server e' acceso su 127.0.0.1, senza nginx davanti",
    "il Checkout vero (la pagina di Stripe): la sessione e' simulata e si rilegge dal "
    "PaymentIntent vero, come negli altri esami col banco",
    "i rimborsi, i bonifici e le contestazioni sotto carico: qui si paga e si conferma",
    "un carico oltre il tetto dello Stripe di prova (25 richieste al secondo): i numeri sono "
    "dichiarati sotto quel tetto; i 429 di Stripe, se arrivano, li gestisce la produzione",
    "piu' processi server insieme: in produzione ce n'e' uno solo per sito, e qui uno",
    "le altre caselle del blocco: non le tocca",
)

PASSI = []
GUASTI = (("conti", "nessuna prenotazione pagata senza"),
          ("conti", "ha la SUA prenotazione pagata"))


MUTO = [False]


def passo(ramo, nome, ok, dettaglio=""):
    PASSI.append((ramo, nome, bool(ok), dettaglio))
    if not MUTO[0]:
        print("  %s  [%s] %s%s" % ("OK  " if ok else "ROSSO", ramo, nome,
                                    ("  -> " + dettaglio) if dettaglio else ""))
    return bool(ok)


def giudica(passi, rami=RAMI):
    """Verde SOLO se ogni ramo ha almeno un passo e nessun passo e' rosso."""
    motivi = []
    for ramo in rami:
        suoi = [p for p in passi if p[0] == ramo]
        if not suoi:
            motivi.append("ramo «%s» NON misurato" % ramo)
            continue
        for _r, nome, ok, dettaglio in suoi:
            if not ok:
                motivi.append("[%s] %s%s" % (ramo, nome, (" (%s)" % dettaglio) if dettaglio else ""))
    fuori = [p for p in passi if p[0] not in rami]
    if fuori:
        motivi.append("passi fuori dai rami: %d" % len(fuori))
    return (not motivi), motivi, len(passi)


def guasti_non_visti(passi):
    rossi = [(p[0], p[1]) for p in passi if not p[2]]
    return [g for g in GUASTI if not any(r == g[0] and g[1] in n for r, n in rossi)]


def indice_casella():
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    cond = blocco[0]["finito_quando"] if len(blocco) == 1 else ()
    trovate = [i for i, t in enumerate(cond) if "Locust" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def precondizioni(con_rete=True):
    fuori = []
    try:
        i = indice_casella()
        fuori.append(("UNA condizione del blocco nomina Locust", i is not None, "indice %s" % i))
    except Exception as e:
        fuori.append(("la casella esiste nel piano", False, "%s: %s" % (type(e).__name__, e)))
    try:
        from fase83_server import servi  # noqa: F401
        from fase202_invarianti_archivi import leggi_archivi, scansiona_archivi  # noqa: F401
        fuori.append(("il server di produzione (`servi`) e il giudice `fase202` si importano", True, ""))
    except Exception as e:
        fuori.append(("il server e il giudice si importano", False, "%s: %s" % (type(e).__name__, e)))
    impostate = [v for v in VARIABILI_PROXY if os.environ.get(v)]
    fuori.append(("nessun proxy nell'ambiente", not impostate, ", ".join(impostate) or "nessuna"))
    if con_rete:
        versione = ""
        if os.path.isfile(LOCUST):
            try:
                versione = subprocess.run([LOCUST, "--version"], stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, timeout=120).stdout.decode(
                                              "utf-8", "replace")
            except Exception as e:
                versione = "%s: %s" % (type(e).__name__, e)
        fuori.append(("Locust %s c'e' e risponde" % VERSIONE_LOCUST,
                      ("locust " + VERSIONE_LOCUST) in versione, versione.strip()[:80] or LOCUST))
        fuori.append(("la chiave di PROVA esiste (non si legge qui, non si stampa mai)",
                      os.path.isfile(FILE_CHIAVE), FILE_CHIAVE))
    return all(ok for _, ok, _ in fuori), fuori


# --------------------------------------------------------------------------------------
# IL SERVER (processo a parte): `python collaudi/esame_carico.py --servi CARTELLA PORTA`
# --------------------------------------------------------------------------------------
def foto_dei_fili(percorso, ogni_s):
    """Ogni `ogni_s` secondi scrive dove sta ogni filo (file, riga, funzione). Torna il gesto che
    smette. ⛔ La scatta un filo NORMALE di Python, che mentre scrive tiene fermi gli altri. La
    sveglia di `faulthandler` li legge mentre corrono: sotto carico, con Python 3.11 su Linux,
    ha fatto cadere il server a meta' dell'esame (giro 52132126710 del 27/12, riprodotto a parte
    senza codice nostro)."""
    import faulthandler
    import threading
    fermo = threading.Event()

    def scatta():
        with open(percorso, "w", encoding="utf-8") as f:
            while not fermo.wait(ogni_s):
                f.write("=== %s\n" % time.strftime("%H:%M:%S"))
                f.flush()
                faulthandler.dump_traceback(file=f, all_threads=True)
    filo = threading.Thread(target=scatta, daemon=True)
    filo.start()

    def smetti():
        fermo.set()
        filo.join(10)
    return smetti


def servi_banco(cartella, porta, con_guasto=False):
    import esame_orologi
    import fase83_server
    import fase85_pagamenti_stripe as f85
    chiave = e2e.leggi_chiave()
    if os.environ.get("CARICO_PILE_S"):     # diagnosi: dove stanno fermi i fili, ogni N secondi
        foto_dei_fili(os.path.join(cartella, "pile.txt"), int(os.environ["CARICO_PILE_S"]))
    b =esame_orologi.Banco(chiave, cartella)
    if b.WH != WH:                  # firmare con un altro segreto = notifiche tutte rifiutate (400)
        raise SystemExit("il segreto delle notifiche del banco non e' quello dell'esame")
    # ⛔ COME LA PRODUZIONE, OGNI ARCHIVIO SU FILE (14/12, misurato): il banco degli orologi
    #    lascia in memoria gli archivi che non usa, e `:memory:` ha UNA connessione per tutti i
    #    fili: sotto carico l'archivio degli eventi cadeva («cannot commit transaction - SQL
    #    statements in progress»), un guasto che in produzione (file, una connessione per
    #    chiamata: main_casavip.py) non esiste. Il carico misurava il banco, non il prodotto.
    import dataclasses
    from fase81_bootstrap_casavip import crea_sistema
    from fase83_server import crea_router
    cfg = dataclasses.replace(b.cfg, **{c.name: os.path.join(cartella, c.name + ".db")
                                        for c in dataclasses.fields(b.cfg)
                                        if c.name.startswith("db_")
                                        and getattr(b.cfg, c.name) == ":memory:"})
    in_memoria = [c.name for c in dataclasses.fields(cfg)
                  if c.name.startswith("db_") and getattr(cfg, c.name) == ":memory:"]
    b.cfg, b.sis = cfg, crea_sistema(cfg)
    b.router = crea_router(b.sis, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")
    b.sis.marche = None             # la marca temporale chiede a un'Autorita' esterna: non qui
    b.host()
    slugs = ["villa-carico-%02d" % i for i in range(ALLOGGI)]
    fine = time.strftime("%Y-%m-%d", time.gmtime(_ts(INIZIO) + (GIORNI + 3) * 86400))
    for s in slugs:
        b.alloggio(s, unita=UNITA, politica="flessibile", da=INIZIO, a=fine)
    prov = b.sis.stripe
    prov.__dict__.pop("stato_sessione", None)       # torna la rilettura di PRODUZIONE
    vero = prov._fetch
    prefisso = f85.STRIPE_URL + "/cs_pi_"

    def fetch(url, body, headers):
        if body is None and isinstance(url, str) and url.startswith(prefisso):
            pi_ = url[len(f85.STRIPE_URL) + 4:]
            p = vero(f85.PAGAMENTI_URL + "/" + pi_, None, headers)
            pagato = isinstance(p, dict) and p.get("status") == "succeeded"
            if con_guasto:          # GUASTO 1: «la pagina dice pagato» anche a carta rifiutata
                pagato = True
            return {"id": "cs_" + pi_, "object": "checkout.session", "payment_intent": pi_,
                    "status": "complete", "payment_status": "paid" if pagato else "unpaid"}
        return vero(url, body, headers)
    prov._fetch = fetch
    if con_guasto:                  # GUASTO 2: le notifiche di una prenotazione su 3 ricevono 200
        crea = fase83_server.crea_router   # e spariscono (Stripe non ritenta: pagamento perso)
        visti = {}

        def crea_col_guasto(*a, **k):
            r = crea(*a, **k)
            originale = r.gestisci

            def gestisci(metodo, path, *resto):
                if path == "/api/payments/webhook":
                    try:
                        rif = json.loads(resto[1])["data"]["object"]["metadata"]["riferimento"]
                    except Exception:
                        rif = ""
                    if rif and visti.setdefault(rif, len(visti)) % 3 == 0:
                        return 200, {"ricevuto": True}
                return originale(metodo, path, *resto)
            r.gestisci = gestisci
            return r
        fase83_server.crea_router = crea_col_guasto
    with open(os.path.join(cartella, "banco.json"), "w", encoding="utf-8") as f:
        json.dump({"slug": slugs, "inizio_ts": _ts(INIZIO), "giorni": GIORNI,
                   "in_memoria": in_memoria}, f)
    fase83_server.servi(b.sis, host="127.0.0.1", porta=int(porta), host_key="hk", admin_key="ak",
                        base_url="https://bookinvip.com", cartella_statica=os.path.join(RADICE, "deploy"))


def _ts(giorno):
    return calendar.timegm(time.strptime(giorno, "%Y-%m-%d"))


def _porta_libera():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _apri():
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _aspetta_salute(porta, proc, secondi=120):
    fine = time.time() + secondi
    while time.time() < fine:
        if proc.poll() is not None:
            return False
        try:
            if _apri()("http://127.0.0.1:%d/api/health" % porta, timeout=5).status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _spegni(proc):
    try:
        proc.terminate()
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)


def _rimanda(porta, payload):
    """Lo STESSO evento, firmato adesso, come lo rimanda Stripe. Torna lo stato HTTP (0 = rete)."""
    from fase87_stripe_webhook import firma_di_test
    req = urllib.request.Request("http://127.0.0.1:%d/api/payments/webhook" % porta,
                                 data=payload.encode("utf-8"), method="POST",
                                 headers={"Stripe-Signature": firma_di_test(payload, WH, int(time.time())),
                                          "Content-Type": "application/json"})
    try:
        return _apri()(req, timeout=ATTESA_STRIPE_S).status
    except urllib.error.HTTPError as e:
        return e.code
    except (socket.timeout, TimeoutError):
        return -1
    except urllib.error.URLError as e:
        return -1 if isinstance(e.reason, (socket.timeout, TimeoutError)) else 0
    except Exception:
        return 0


def leggi_registro(percorso):
    righe = []
    with open(percorso, encoding="utf-8") as f:
        for r in f:
            r = r.strip()
            if r:
                righe.append(json.loads(r))
    return righe


def ritenta_come_stripe(porta, righe, giri=RITENTATIVI):
    """Ogni evento senza un 2xx si rimanda finche' lo ha (al massimo `giri` volte)."""
    for _ in range(giri):
        mancanti = [e for r in righe for e in (r.get("eventi") or [])
                    if not any(200 <= (s or 0) < 300 for s in e["stati"])]
        if not mancanti:
            return 0
        for e in mancanti:
            e["stati"].append(_rimanda(porta, e["payload"]))
            time.sleep(0.1)
        time.sleep(3)
    return sum(1 for r in righe for e in (r.get("eventi") or [])
               if not any(200 <= (s or 0) < 300 for s in e["stati"]))


# --------------------------------------------------------------------------------------
# IL GIUDIZIO (puro sui dati: si prova senza rete in `--autoprova` e nella guardia)
# --------------------------------------------------------------------------------------
def giudica_carico(righe, ospiti, senza_2xx, uscita_locust, in_memoria, server_uscito):
    """`server_uscito`: il codice d'uscita del server PRIMA che l'esame lo spenga; None = vivo."""
    passo("carico", "PREMESSA: il server e' rimasto acceso fino alla fine del carico",
          server_uscito is None, "" if server_uscito is None else
          "morto da solo, uscita=%s: i passi rossi qui sotto possono venire da qui" % server_uscito)
    passo("carico", "PREMESSA: il server aveva OGNI archivio su file, come la produzione",
          in_memoria == [], "in memoria: %s" % (in_memoria if in_memoria is not None else "non letto"))
    prenotate = [r for r in righe if r.get("rif")]
    passo("carico", "PREMESSA: il carico c'e' stato (almeno una prenotazione per ospite dichiarato)",
          len(prenotate) >= ospiti, "prenotazioni=%d ospiti=%d righe=%d" % (len(prenotate), ospiti, len(righe)))
    risposte = [x for r in righe for x in (r.get("risposte") or [])]
    rotte = [x for x in risposte if x[1] == 0 or (x[1] >= 500 and not x[2])]
    passo("carico", "nessuna risposta e' un 5xx non gestito o una connessione rotta",
          bool(risposte) and not rotte,
          "risposte=%d rotte=%d %s" % (len(risposte), len(rotte), sorted(set((x[0], x[1]) for x in rotte))[:5]))
    gestite = {}
    for x in risposte:
        if x[1] == 503 and x[2]:
            perche = "%s:%s" % (x[0], x[3] if len(x) > 3 else "?")
            gestite[perche] = gestite.get(perche, 0) + 1
    lente = [x for x in risposte if x[1] == -1]
    passo("carico", "ogni notifica risponde prima che Stripe smetta di aspettare (%ss)" % ATTESA_STRIPE_S,
          not lente, "oltre il tempo=%d su %d notifiche"
          % (len(lente), sum(1 for x in risposte if x[0] == "webhook")))
    passo("carico", "ogni notifica di Stripe ha avuto il suo 2xx (dopo i ritentativi, come fa Stripe)",
          senza_2xx == 0, "senza 2xx=%d; 503 gestiti durante il carico=%s" % (senza_2xx, gestite or 0))
    passo("carico", "Locust e' arrivato in fondo senza errori suoi", uscita_locust in (0, 1),
          "uscita=%s" % uscita_locust)


def giudica_conti(righe, stato_di, rif_del_pi, pagate_in_archivio, incassato_su_stripe, giudice):
    """`stato_di(rif)`, `rif_del_pi(pi)`: dagli archivi. `pagate_in_archivio`: i riferimenti che
    l'archivio dice pagati. `incassato_su_stripe(pi)`: (stato, incassato) riletto da Stripe."""
    con_pi = [r for r in righe if (r.get("pagamento") or {}).get("pi", "").startswith("pi_")]
    riusciti, falliti = [], []
    for r in con_pi:
        stato, incassato = incassato_su_stripe(r["pagamento"]["pi"])
        (riusciti if stato == "succeeded" else falliti).append((r, incassato))
    passo("conti", "PREMESSA: ci sono pagamenti riusciti E carte rifiutate da giudicare",
          bool(riusciti) and bool(falliti), "riusciti=%d rifiutati=%d" % (len(riusciti), len(falliti)))
    persi = [r["rif"] for r, _ in riusciti if stato_di(r["rif"]) != "pagato"]
    passo("conti", "ogni pagamento riuscito su Stripe ha la SUA prenotazione pagata (nessuno perso)",
          not persi, "persi=%d %s" % (len(persi), persi[:3]))
    scambiati = [r["rif"] for r, _ in riusciti if rif_del_pi(r["pagamento"]["pi"]) != r["rif"]]
    passo("conti", "e il pagamento salvato e' QUEL pagamento (nessuno scambiato)", not scambiati,
          "scambiati=%d %s" % (len(scambiati), scambiati[:3]))
    abusive = [r["rif"] for r, _ in falliti if stato_di(r["rif"]) == "pagato"]
    nostri = set(r["rif"] for r in righe if r.get("rif"))
    estranee = sorted(set(pagate_in_archivio) - nostri)
    passo("conti", "nessuna prenotazione pagata senza un pagamento riuscito",
          not abusive and not estranee, "con carta rifiutata=%d fuori dal registro=%d" % (len(abusive), len(estranee)))
    passo("conti", "tante prenotazioni pagate quanti pagamenti riusciti (nessuno doppio)",
          len(set(pagate_in_archivio)) == len(riusciti) and len(pagate_in_archivio) == len(set(pagate_in_archivio)),
          "pagate=%d distinte=%d riusciti=%d" % (len(pagate_in_archivio), len(set(pagate_in_archivio)), len(riusciti)))
    dovuto = sum(int(r["totale"]) for r, _ in riusciti if stato_di(r["rif"]) == "pagato")
    incassato = sum(int(i or 0) for _r, i in riusciti)
    passo("conti", "Stripe ha incassato, al centesimo, la somma delle prenotazioni pagate",
          dovuto == incassato and incassato > 0, "stripe=%d prenotazioni=%d" % (incassato, dovuto))
    verificati, violazioni = giudice
    passo("conti", "il giudice esterno (invarianti I1-I5 sugli archivi) non vede violazioni",
          "I1" in verificati and "I2" in verificati and not violazioni,
          "verificati=%s violazioni=%r" % (",".join(sorted(verificati)), violazioni))


# --------------------------------------------------------------------------------------
# AUTOPROVA (D18 punto 2): il giudizio grida sui registri rotti e tace su quelli sani
# --------------------------------------------------------------------------------------
def _righe_finte(n=4):
    out = []
    for i in range(n):
        out.append({"rif": "R%d" % i, "totale": 1000 + i, "carta": "buona" if i % 2 == 0 else "rifiutata",
                    "pagamento": {"pi": "pi_%d" % i}, "risposte": [["book", 201, False], ["webhook", 200, False]],
                    "eventi": [{"evt": "e%d" % i, "payload": "{}", "stati": [200]}]})
    return out


def _conti_finti(righe, rotto=None):
    stripe = {r["pagamento"]["pi"]: ("succeeded", r["totale"]) if r["carta"] == "buona"
              else ("requires_payment_method", 0) for r in righe}
    pagate = [r["rif"] for r in righe if r["carta"] == "buona"]
    stato = {r: "pagato" for r in pagate}
    rif_pi = {r["pagamento"]["pi"]: r["rif"] for r in righe}
    if rotto == "perso":
        stato.pop(pagate[0])
        pagate = pagate[1:]
    elif rotto == "abusivo":
        stato["R1"] = "pagato"
        pagate = pagate + ["R1"]
    elif rotto == "doppio":
        pagate = pagate + [pagate[0]]
    elif rotto == "centesimo":
        stripe[righe[0]["pagamento"]["pi"]] = ("succeeded", righe[0]["totale"] - 1)
    elif rotto == "scambiato":
        rif_pi[righe[0]["pagamento"]["pi"]] = "R2"
    giudice = (["I1", "I2", "I3", "I4", "I5"], {"I2": ["x"]} if rotto == "invariante" else {})
    return (stato.get, rif_pi.get, pagate, stripe.get, giudice)


def autoprova():
    risultati = []
    salvati = list(PASSI)
    MUTO[0] = True
    try:
        for rotto in (None, "perso", "abusivo", "doppio", "centesimo", "scambiato", "invariante"):
            del PASSI[:]
            righe = _righe_finte()
            giudica_carico(righe, 4, 0, 0, [], None)
            giudica_conti(righe, *_conti_finti(righe, rotto))
            verde = giudica(PASSI)[0]
            risultati.append((rotto or "sano", verde == (rotto is None)))
        for nome, memoria, senza in (("5xx non gestito", [], 0), ("notifica senza 2xx", [], 1),
                                     ("notifica oltre il tempo di Stripe", [], 0),
                                     ("archivio in memoria", ["db_eventi_stripe"], 0),
                                     ("archivi non letti", None, 0),
                                     ("server morto a meta'", [], 0)):
            del PASSI[:]
            righe = _righe_finte()
            if nome == "5xx non gestito":
                righe[0]["risposte"].append(["webhook", 500, False])
            if nome == "notifica oltre il tempo di Stripe":
                righe[0]["risposte"].append(["webhook", -1, False, "oltre 10s"])
            giudica_carico(righe, 4, senza, 0, memoria, -11 if nome.startswith("server") else None)
            giudica_conti(righe, *_conti_finti(righe))
            risultati.append((nome, not giudica(PASSI)[0]))
    finally:
        MUTO[0] = False
        del PASSI[:]
        PASSI.extend(salvati)
    return all(ok for _, ok in risultati), risultati


# --------------------------------------------------------------------------------------
# IL GIRO
# --------------------------------------------------------------------------------------
def giro(chiave, ospiti, durata, con_guasto):
    import esame_orologi
    from fase202_invarianti_archivi import leggi_archivi, scansiona_archivi
    cartella = tempfile.mkdtemp(prefix="esame_carico_")
    porta = _porta_libera()
    print("CARTELLA: %s · PORTA 127.0.0.1:%d" % (cartella, porta))
    comando = [sys.executable, os.path.abspath(__file__), "--servi", cartella, str(porta)]
    if con_guasto:
        comando.append("--con-guasto")
    err = open(os.path.join(cartella, "server.err"), "wb")
    srv = subprocess.Popen(comando, cwd=RADICE, stdout=err, stderr=subprocess.STDOUT)
    registro = os.path.join(cartella, "registro.jsonl")
    try:
        if not _aspetta_salute(porta, srv):
            raise SystemExit("il server non risponde su /api/health (vedi %s)" % err.name)
        ambiente = dict(os.environ, CARICO_CHIAVE=chiave, CARICO_WH=WH, CARICO_REGISTRO=registro,
                        CARICO_BANCO=os.path.join(cartella, "banco.json"),
                        CARICO_RIFIUTATA_OGNI=str(RIFIUTATA_OGNI if ospiti >= OSPITI else 3),
                        CARICO_PACING_S=str(PACING_S), CARICO_ATTESA_STRIPE_S=str(ATTESA_STRIPE_S))
        for v in VARIABILI_PROXY:
            ambiente.pop(v, None)
        print("LOCUST: %d ospiti accesi insieme, %d secondi, uno ogni %d secondi per ospite"
              % (ospiti, durata, PACING_S))
        t0 = time.time()
        loc = subprocess.run([LOCUST, "-f", LOCUSTFILE, "--headless", "-u", str(ospiti),
                              "-r", str(ospiti), "-t", "%ds" % durata, "--stop-timeout", "60",
                              "--host", "http://127.0.0.1:%d" % porta, "--only-summary",
                              "--csv", os.path.join(cartella, "locust")],
                             cwd=RADICE, env=ambiente, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=durata + 600)
        with open(os.path.join(cartella, "locust.out"), "wb") as f:
            f.write(loc.stdout)
        print("LOCUST finito in %.0f s, uscita %d" % (time.time() - t0, loc.returncode))
        righe = leggi_registro(registro) if os.path.isfile(registro) else []
        senza_2xx = ritenta_come_stripe(porta, righe)
        server_uscito = srv.poll()      # prima di spegnerlo noi: dopo, un codice c'e' sempre
    finally:
        _spegni(srv)
        err.close()
    try:
        with open(os.path.join(cartella, "banco.json"), encoding="utf-8") as f:
            in_memoria = json.load(f).get("in_memoria")
    except Exception:
        in_memoria = None
    giudica_carico(righe, ospiti, senza_2xx, loc.returncode, in_memoria, server_uscito)
    b = esame_orologi.Banco(chiave, cartella)
    pp = b.sis.pagamenti_pendenti
    pagate = [p.get("rif") for p in leggi_archivi(cartella)["prenotazioni"]
              if p.get("stato") == "pagato"]
    cache = {}

    def su_stripe(pi_):
        if pi_ not in cache:
            p = e2e._chiama(chiave, "payment_intents/" + urllib.parse.quote(pi_))
            time.sleep(0.08)        # sotto il tetto di Stripe in prova
            cache[pi_] = ((p.get("status"), p.get("amount_received")) if "_errore" not in p
                          else ("errore %s" % p["_errore"].get("http"), 0))
        return cache[pi_]
    r = scansiona_archivi(cartella, ora=lambda: int(time.time()))
    giudica_conti(righe, lambda rif: (pp.info(rif) or {}).get("stato"),
                  lambda pi_: (pp.per_payment_intent(pi_) or {}).get("riferimento"),
                  pagate, su_stripe, (r.get("verificati") or [], r.get("violazioni") or {}))
    return cartella


def _stampa_non_guarda():
    print("-" * 86)
    print("⛔ COSA QUESTO ESAME NON HA ESAMINATO (D18 punto 3)")
    for r in NON_GUARDA:
        print("   · %s" % r)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--servi" in argv:
        i = argv.index("--servi")
        servi_banco(argv[i + 1], argv[i + 2], con_guasto="--con-guasto" in argv)
        return 0
    print("=" * 86)
    print("🧾 ESAME DEL BLOCCO SOLDI — il carico (Locust): molti ospiti pagano, molte notifiche insieme")
    print("=" * 86)
    if "--autoprova" in argv:
        ok, risultati = autoprova()
        for nome, buono in risultati:
            print("  %s  %s" % ("OK " if buono else "NO ", nome))
        print("VERDETTO: %s" % ("✅ il giudizio grida sui registri rotti e tace sui sani" if ok
                                else "⛔ il giudizio NON distingue"))
        return 0 if ok else 1
    con_guasto = "--con-guasto" in argv
    piccolo = "--piccolo" in argv
    if (con_guasto or piccolo) and "--scrivi" in argv:
        print("⛔ FERMO: `--con-guasto` e `--piccolo` non scrivono: sarebbe una misura parziale.")
        return 2
    ok, pre = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, buono, motivo in pre:
        print("  %-9s %-70s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
    if not ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        return 2
    chiave = e2e.leggi_chiave()
    print("GIUDICE ESTERNO: STRIPE di PROVA (chiave %s..., %d caratteri)" % (chiave[:8], len(chiave)))
    ospiti, durata = PICCOLO if piccolo else (OSPITI, DURATA_S)
    if con_guasto:
        print("⚠️  PASSATA COL GUASTO DENTRO: una carta rifiutata vale «pagato», e una notifica su 5 "
              "riceve 200 e sparisce. L'esame DEVE diventare rosso.")
    del PASSI[:]
    try:
        giro(chiave, ospiti, durata, con_guasto)
    except Exception as e:
        passo("carico", "l'esame e' ESPLOSO prima del giudizio", False, "%s: %s" % (type(e).__name__, e))
    verde, motivi, denominatore = giudica(PASSI)
    print("")
    print("VERDETTO: %s — passi %d, rossi %d, denominatore %d · dichiarati: %d ospiti, %d s, "
          "uno ogni %d s" % ("✅ VERDE" if verde else "⛔ ROSSO", len(PASSI),
                             sum(1 for p in PASSI if not p[2]), denominatore, ospiti, durata, PACING_S))
    for m in motivi:
        print("   perche': %s" % m)
    if con_guasto:
        non_visti = guasti_non_visti(PASSI)
        for g in GUASTI:
            print("   %s  %s" % ("⛔ NON VISTO" if g in non_visti else "✅ visto", g[1]))
        if non_visti:
            print("⛔ Un guasto messo non si e' visto: questo giro non prova niente (uscita 3).")
            return 3
    if "--scrivi" in argv:
        indice = indice_casella()
        condizioni = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI][0]["finito_quando"]
        motivo = "; ".join(motivi) or None
        riga = scheda.registra(condizioni[indice], esito=verde, denominatore=denominatore,
                               comando=COMANDO, ordine=BLOCCO_SOLDI, motivo=motivo)
        print("SCRITTA: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    else:
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    _stampa_non_guarda()
    print("=" * 86)
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main())
