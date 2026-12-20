"""VERIFICA DI PRODUZIONE — il sito VERO, interrogato da fuori come farebbe un utente.

I test girano sul computer: provano il codice, non il SITO. Qui si interroga bookinvip.com
dall'esterno, in SOLA LETTURA, e si pretende che ogni cosa importante risponda giusto:

  P1  LE PAGINE        - tutto quello che un utente puo' aprire risponde 200 (o 302 se riservato)
  P2  LE PORTE APERTE  - le API pubbliche rispondono e dicono la verita' sulle tariffe
  P3  LE PORTE CHIUSE  - ogni porta riservata risponde 401/403, MAI 200
  P4  LA CORAZZA       - HTTPS, certificato, intestazioni di sicurezza, niente http in chiaro
  P5  LA COERENZA      - le percentuali dette al pubblico sono quelle del motore
  P6  ROBUSTEZZA       - input assurdi non fanno cadere niente

NON crea prenotazioni, NON tocca denaro, NON scrive nulla SUL SITO. L'unica cosa che scrive
sta sul disco del server: la DICHIARAZIONE delle proprie sonde con credenziali finte
(`giudice_ultima_sonda` nella cartella dei dati, vedi `_dichiara_le_sonde`), perche' i due
lettori del registro (fase186, fase178) non le contino come intrusioni. Sull'host la scrive
direttamente; dal PC la scrive per ssh con l'ORA DEL SERVER, come gli altri attrezzi.
"""
import json
import re
import ssl
import os
import subprocess  # nosec B404 - una riga sul server via ssh, argomenti in lista, mai input esterno
import sys

try:  # Windows: console cp1252 non regge box-drawing/emoji -> uscita UTF-8 tollerante
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import time
import urllib.error
import urllib.request

BASE = "https://bookinvip.com"


def _tariffa_tecnica_del_motore():
    """La tariffa tecnica in percento, LETTA dal default di `main_casavip.py`.

    ⛔ Non si scrive a mano qui. Questa e' la sonda che si usa per DIRE SE IL DEPLOY E'
    ANDATO BENE: con la cifra incisa dentro, il giorno che la tariffa cambia dichiara
    ROTTO un sito giusto -- e si perde tempo a cercare un guasto che non c'e'.
    Successo il 2026-08-10: cercava "3%" mentre la tariffa era diventata 5%.
    Se non riesce a leggerla NON tira a indovinare: solleva, e il giro si ferma."""
    import io as _io
    percorso = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "main_casavip.py")
    with _io.open(percorso, encoding="utf-8", errors="replace") as f:
        src = f.read()
    m = re.search(r'PAGAMENTO_BPS["\']\s*,\s*["\'](\d+)["\']', src)
    if not m:
        raise RuntimeError("PAGAMENTO_BPS non trovato in main_casavip.py: questa sonda "
                           "non e' in condizione di misurare e si ferma invece di indovinare")
    return int(m.group(1)) // 100
VIOL = []
CONTA = {"n": 0}


def check(liv, regola, ok, dett=""):
    CONTA["n"] += 1
    if not ok:
        VIOL.append("[%s] %s %s" % (liv, regola, dett))


def chiedi(percorso, metodo="GET", testate=None, timeout=25, segui=False):
    """Ritorna (stato, testate, corpo). Mai solleva."""
    req = urllib.request.Request(BASE + percorso, method=metodo,
                                 headers=testate or {"User-Agent": "BookinVIP-Verifica/1.0"})
    op = urllib.request.build_opener() if segui else urllib.request.build_opener(
        _NoRedirect)
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(400000)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), (e.read(80000) or b"")
    except Exception as e:
        return -1, {}, str(e).encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


# ═══════════════════════════════════════════════════════════════════════════════
def p1_pagine():
    pubbliche = ["/", "/index.html", "/commissioni.html", "/termini.html",
                 "/privacy.html", "/contratto-host.html", "/app.js", "/robots.txt",
                 "/sitemap.xml"]
    for p in pubbliche:
        st, _, corpo = chiedi(p)
        check("P1", "pagina-pubblica-%s" % p, st == 200, "stato %d" % st)
        if st == 200 and p.endswith(".html"):
            check("P1", "pagina-non-vuota-%s" % p, len(corpo) > 1500,
                  "%d byte" % len(corpo))
    # le pagine riservate devono RIMANDARE al login, non aprirsi
    for p in ["/host.html", "/admin.html", "/bunker.html", "/guida-operativa.html",
              "/kit-marketing.html"]:
        st, testate, _ = chiedi(p)
        check("P1", "pagina-riservata-protetta-%s" % p, st in (302, 303, 401, 403),
              "stato %d (200 = APERTA A CHIUNQUE!)" % st)


def p2_porte_aperte():
    st, _, corpo = chiedi("/api/trasparenza")
    check("P2", "trasparenza-risponde", st == 200, "stato %d" % st)
    if st == 200:
        try:
            d = json.loads(corpo)
            check("P2", "trasparenza-e-json", isinstance(d, dict))
            check("P2", "trasparenza-ha-i-due-scenari",
                  "scenario_nostro" in d and "scenario_ota" in d, str(list(d)[:6]))
        except Exception as e:
            check("P2", "trasparenza-json-valido", False, str(e))
    for rotta, atteso in [("/api/catalogo", (200,)), ("/api/health", (200,)),
                          ("/api/lingue", (200,)), ("/api/mappa", (200, 400)),
                          ("/api/domanda/conta", (200,)),
                          ("/api/legale/contratto-host?lang=it", (200,))]:
        st, _, corpo = chiedi(rotta)
        check("P2", "porta-pubblica-%s" % rotta.split("?")[0], st in atteso,
              "stato %d" % st)
        if rotta.startswith("/api/catalogo") and st == 200:
            try:
                d = json.loads(corpo)
                check("P2", "catalogo-e-una-struttura-valida",
                      isinstance(d, (list, dict)))
            except Exception as e:
                check("P2", "catalogo-json-valido", False, str(e))


_PRIMA_SONDA = None     # l'inizio della PRIMA sonda P3 di questo processo, nell'ora del server:
                        # con --giri=N la finestra dichiarata copre tutti i giri, non solo l'ultimo


def p3_porte_chiuse():
    global _PRIMA_SONDA
    if _PRIMA_SONDA is None:        # le sonde di questo blocco si DICHIARANO (vedi in fondo)
        _PRIMA_SONDA = _ora_del_server()
    riservate = [
        "/api/bunker/stato", "/api/bunker/prove_legali", "/api/bunker/scaglioni_host",
        "/api/bunker/costi_tecnici", "/api/bunker/marche_temporali",
        "/api/bunker/marca.tsr?id=1", "/api/bunker/export_legale",
        "/api/bunker/export_contabile", "/api/bunker/integrita", "/api/bunker/log",
        "/api/bunker/riconciliazione",
        "/api/admin/prenotazioni", "/api/admin/diagnosi", "/api/admin/audit",
        "/api/admin/verifiche",
    ]
    for p in riservate:
        st, _, corpo = chiedi(p)
        check("P3", "porta-chiusa-%s" % p, st in (401, 403), "stato %d" % st)
        check("P3", "niente-dati-nella-risposta-%s" % p, len(corpo) < 800,
              "%d byte trapelati" % len(corpo))
    # con una chiave/sessione inventata deve restare chiusa
    for testate in [{"X-Admin-Key": "inventata"}, {"X-Bunker-Session": "falsa"},
                    {"X-Bunker-Session": "a" * 200}]:
        st, _, _ = chiedi("/api/bunker/prove_legali", testate=dict(
            testate, **{"User-Agent": "V"}))
        check("P3", "chiave-inventata-respinta", st in (401, 403), "stato %d" % st)
    # le azioni che scrivono, senza credenziali
    for p in ["/api/bunker/marca_ora", "/api/admin/rimborso"]:
        st, _, _ = chiedi(p, metodo="POST")
        check("P3", "scrittura-riservata-bloccata-%s" % p,
              st in (401, 403, 404, 405), "stato %d" % st)
    _dichiara_le_sonde(_PRIMA_SONDA)


# Dove sta la cartella dei dati sul server (la stessa di `deploy/watchdog.sh`), e come ci si
# arriva dal PC: le stesse variabili e la stessa chiave di `collaudi/esame_produzione.py`.
CARTELLA_DATI_VPS = os.environ.get("DATA_DIR", "/var/lib/docker/volumes/bookinvip_casavip_data/_data")
CARTELLA_VPS = "/var/www/bookinvip"
VPS = os.environ.get("BOOKINVIP_VPS", "root@76.13.44.167")
CHIAVE_SSH = os.environ.get("BOOKINVIP_CHIAVE_SSH",
                            os.path.join(os.path.expanduser("~"), ".ssh", "id_ed25519"))


def _sul_server():
    """True se questo processo gira DOVE sta la cartella dei dati (l'host del deploy)."""
    return os.path.isdir(CARTELLA_DATI_VPS)


def _ssh(comando):
    """Una riga sul server, senza domande (BatchMode): (uscita, stdout). Mai solleva."""
    try:
        e = subprocess.run(["ssh", "-i", CHIAVE_SSH, "-o", "IdentitiesOnly=yes",  # nosec B603 B607
                            "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", VPS, comando],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        return e.returncode, e.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as ex:
        return -1, "%s: %s" % (type(ex).__name__, ex)


def _ora_del_server():
    """L'ora con cui si dichiara e' quella della macchina che SCRIVE il registro: sull'host e'
    questa (il contenitore ha lo stesso orologio); dal PC si chiede al server, cosi' uno scarto
    fra i due orologi non sposta la finestra. None = non misurabile, e allora non si dichiara."""
    if _sul_server():
        return int(time.time())
    rc, out = _ssh("date +%s")
    return int(out) if rc == 0 and out.isdigit() else None


def _dichiara_le_sonde(inizio):
    """Le porte chiuse si provano anche con credenziali FINTE, e il server le scrive CRITICAL,
    com'e' giusto per il mondo. Ma quelle righe le leggono DUE nostri lettori (fase186 una
    volta al giorno, fase178 ogni 10 minuti) e il 14/9 sono diventate «7 stati anomali» e un
    Telegram: un falso allarme fabbricato da noi (ferrea 10). Qui il giudice DICHIARA la
    finestra delle sue sonde nella cartella dei dati e i lettori la onorano
    (`fase178.riga_di_rumore_nostro`). A scriverla e' SEMPRE `fase178.dichiara_sonde_giudice`,
    un solo scrittore: sull'host direttamente, dal PC facendolo girare sul server via ssh.
    Se non si riesce, lo si dice: quelle sonde conteranno come intrusioni finche' invecchiano."""
    if inizio is None:
        print("  ⚠ sonde P3 NON dichiarate: l'ora del server non si e' potuta leggere (ssh). "
              "Watchdog e Guardiano conteranno queste sonde come intrusioni finche' non invecchiano.")
        return
    percorso = CARTELLA_DATI_VPS.rstrip("/") + "/giudice_ultima_sonda"
    if _sul_server():
        radice = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if radice not in sys.path:
            sys.path.insert(0, radice)
        from fase178_watchdog import NOME_SONDE_GIUDICE, dichiara_sonde_giudice
        percorso = os.path.join(CARTELLA_DATI_VPS, NOME_SONDE_GIUDICE)
        ok = dichiara_sonde_giudice(CARTELLA_DATI_VPS, inizio=inizio, fine=int(time.time()))
        print("  sonde P3 dichiarate in %s: %s" % (percorso, ok))
        return
    rc, out = _ssh("cd %s && python3 -c \"import time; from fase178_watchdog import "
                   "dichiara_sonde_giudice as d; print(d('%s', inizio=%d, fine=int(time.time())))\""
                   % (CARTELLA_VPS, CARTELLA_DATI_VPS, inizio))
    if rc == 0 and out.endswith("True"):
        print("  sonde P3 dichiarate via ssh in %s: True" % percorso)
    else:
        ultima = (out.strip().splitlines() or ["(nessuna uscita)"])[-1][:200]
        print("  ⚠ sonde P3 NON dichiarate via ssh (uscita %d: %s). Watchdog e Guardiano "
              "conteranno queste sonde come intrusioni finche' non invecchiano." % (rc, ultima))


def p4_corazza():
    st, testate, _ = chiedi("/")
    check("P4", "home-200", st == 200, "stato %d" % st)
    csp = testate.get("Content-Security-Policy", "")
    check("P4", "csp-presente", bool(csp), "manca l'intestazione CSP")
    check("P4", "csp-blocca-oggetti-esterni",
          "default-src" in csp, csp[:120])
    hsts = testate.get("Strict-Transport-Security", "")
    check("P4", "hsts-presente", "max-age" in hsts, hsts or "assente")
    check("P4", "niente-sniffing", testate.get("X-Content-Type-Options", "").lower()
          == "nosniff", testate.get("X-Content-Type-Options", "assente"))
    # http deve mandare a https
    try:
        req = urllib.request.Request("http://bookinvip.com/",
                                     headers={"User-Agent": "V"})
        op = urllib.request.build_opener(_NoRedirect)
        try:
            with op.open(req, timeout=20) as r:
                st2, loc = r.status, r.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            st2, loc = e.code, e.headers.get("Location", "")
        check("P4", "http-rimanda-a-https", st2 in (301, 302, 308)
              and loc.startswith("https://"), "stato %d loc %s" % (st2, loc))
    except Exception as e:
        check("P4", "http-raggiungibile", False, str(e))
    # certificato: quanto manca alla scadenza
    try:
        ctx = ssl.create_default_context()
        import socket
        with socket.create_connection(("bookinvip.com", 443), timeout=20) as s:
            with ctx.wrap_socket(s, server_hostname="bookinvip.com") as ss:
                cert = ss.getpeercert()
        scad = ssl.cert_time_to_seconds(cert["notAfter"])
        giorni = (scad - time.time()) / 86400.0
        check("P4", "certificato-non-in-scadenza", giorni > 15,
              "mancano %.1f giorni" % giorni)
        print("      certificato valido ancora %.0f giorni" % giorni)
    except Exception as e:
        check("P4", "certificato-leggibile", False, str(e))


def p5_coerenza():
    """Le percentuali dette al pubblico devono essere quelle vere del motore."""
    st, _, corpo = chiedi("/commissioni.html")
    testo = corpo.decode("utf-8", "replace") if st == 200 else ""
    check("P5", "pagina-commissioni-viva", st == 200 and len(testo) > 1000)
    if testo:
        # La tariffa tecnica DEVE essere dichiarata (era la bugia scoperta il 20/07).
        # ⛔ La cifra si prende DAL MOTORE, non si scrive qui: fino al 2026-08-10 questa
        # sonda cercava "3%" a mano, e il giorno che la tariffa e' passata al 5% avrebbe
        # dichiarato ROTTO un sito giusto -- proprio mentre la si usa per verificare il
        # deploy. Un controllo con la cifra incisa dentro invecchia col primo cambio.
        _tec = _tariffa_tecnica_del_motore()
        check("P5", "tariffa-tecnica-dichiarata",
              re.search(r"%d\s*%%" % _tec, testo) is not None,
              "la pagina non nomina il %d%%" % _tec)
        check("P5", "promo-zero-dichiarata",
              re.search(r"0\s*%", testo) is not None)
    st, _, _ = chiedi("/contratto-host.html")
    check("P5", "guscio-contratto-vivo", st == 200, "stato %d" % st)
    # la pagina e' un GUSCIO: il testo arriva dall'API, quindi si controlla LI'
    st, _, corpo = chiedi("/api/legale/contratto-host?lang=it")
    check("P5", "api-contratto-risponde", st == 200, "stato %d" % st)
    if st == 200:
        try:
            d = json.loads(corpo)
            testo = d.get("testo", "")
            check("P5", "contratto-completo", len(testo) > 5000, "%d caratteri" % len(testo))
            # ⛔ QUI C'ERA UN `3` SCRITTO A MANO, E IL 2026-08-10 HA DATO UN ROSSO FALSO
            # esattamente al deploy che portava online il 5%: la sonda cercava «3 %» nel
            # contratto vivo, non lo trovava piu' (giustamente) e gridava «ART. 6-BIS
            # assente». Il nome del controllo diceva perfino la cifra. Ora la prende dal
            # motore, come le altre due sonde di questo blocco: cambia il motore, cambia
            # la pretesa. Un controllo che nomina un numero invecchia col numero.
            _tec_it = _tariffa_tecnica_del_motore()
            check("P5", "contratto-nomina-la-tariffa-tecnica",
                  re.search(r"%d\s*%%" % _tec_it, testo) is not None,
                  "ART. 6-BIS non nomina il %d%%!" % _tec_it)
            check("P5", "contratto-ha-lart-6-bis", "6-BIS" in testo)
            check("P5", "contratto-ha-le-clausole-vessatorie",
                  "1341" in testo and "1342" in testo)
            check("P5", "contratto-ha-versione-e-impronta",
                  bool(d.get("versione")) and len(d.get("doc_sha256") or "") == 64,
                  str(d.get("versione")))
            check("P5", "contratto-versione-aggiornata",
                  str(d.get("versione")) >= "2026-07-20", str(d.get("versione")))
        except Exception as e:
            check("P5", "contratto-json-valido", False, str(e))
    # anche in inglese
    st, _, corpo = chiedi("/api/legale/contratto-host?lang=en")
    if st == 200:
        try:
            t = json.loads(corpo).get("testo", "")
            _tec_en = _tariffa_tecnica_del_motore()
            check("P5", "contratto-inglese-nomina-la-tariffa",
                  re.search(r"%d\s*%%" % _tec_en, t) is not None,
                  "versione EN senza %d%%" % _tec_en)
        except Exception:
            pass
    # coerenza fra pagina tariffe e API trasparenza
    st, _, corpo = chiedi("/api/trasparenza")
    if st == 200:
        try:
            d = json.loads(corpo)
            nostro = d.get("scenario_nostro", {})
            check("P5", "trasparenza-espone-il-psp", "psp_cents" in nostro,
                  str(list(nostro)[:6]))
        except Exception:
            pass


def p6_robustezza():
    """Input assurdi: nessuna risposta 500, nessun crash, niente tracce interne."""
    cattivi = [
        "/api/catalogo?citta=%00%01%02",
        "/api/catalogo?citta=%27%20OR%201%3D1--",
        "/api/catalogo?citta=%3Cscript%3Ealert(1)%3C/script%3E",
        "/api/catalogo?citta=" + "A" * 3000,
        "/api/dettaglio?slug=../../etc/passwd",
        "/api/dettaglio?slug=" + "%2e%2e%2f" * 40,
        "/voucher/" + "x" * 800,
        "/recensione/token-inventato",
        "/ricevuta/000",
        "/api/trasparenza?prezzo=-999999999",
        "/api/trasparenza?prezzo=abc",
        "/" + "a" * 1500,
    ]
    for p in cattivi:
        # nessun carattere di controllo grezzo: altrimenti urllib rifiuta PRIMA di
        # partire e il collaudo non prova niente (errore trovato il 2026-07-21)
        check("P6", "richiesta-inviabile",
              all(ord(c) > 32 for c in p),
              "input non percent-encoded: %s" % p[:50])
        st, _, corpo = chiedi(p)
        check("P6", "niente-errore-interno", st != 500,
              "%s -> 500" % p[:60])
        check("P6", "risposta-arriva", st != -1, "%s -> %s" % (p[:50], corpo[:60]))
        testo = corpo.decode("utf-8", "replace")[:4000].lower()
        for spia in ["traceback", "file \"/app", "sqlite3.", "stripe_secret",
                     "sk_live", "whsec_"]:
            check("P6", "niente-interni-esposti", spia not in testo,
                  "%s rivela '%s'" % (p[:40], spia))


if __name__ == "__main__":
    giri = 1
    for a in sys.argv:
        if a.startswith("--giri="):
            giri = int(a.split("=")[1])
    print("=" * 78)
    print("VERIFICA DI PRODUZIONE — %s  (%d giri, SOLA LETTURA)" % (BASE, giri))
    print("=" * 78)
    t0 = time.time()
    for g in range(1, giri + 1):
        print("\n-- giro %d di %d --" % (g, giri))
        for nome, fn in [("P1 pagine", p1_pagine), ("P2 porte aperte", p2_porte_aperte),
                         ("P3 porte chiuse", p3_porte_chiuse), ("P4 corazza", p4_corazza),
                         ("P5 coerenza tariffe", p5_coerenza),
                         ("P6 robustezza", p6_robustezza)]:
            prima = len(VIOL)
            fn()
            print("   %-22s %s" % (nome, "OK" if len(VIOL) == prima
                                   else "%d VIOLAZIONI" % (len(VIOL) - prima)))
    print("\n" + "=" * 78)
    print("controlli: %d in %.1fs" % (CONTA["n"], time.time() - t0))
    if VIOL:
        print("VIOLAZIONI: %d" % len(VIOL))
        visti = set()
        for v in VIOL:
            if v not in visti:
                print("  X", v)
                visti.add(v)
        sys.exit(1)
    print("VIOLAZIONI: 0 — il sito vero si comporta come deve")
    sys.exit(0)
