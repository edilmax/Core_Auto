"""L'ESAME DELLA CASELLA DELLE SCHERMATE DEI SOLDI (blocco 1) — «le pagine dove si leggono i soldi
(pagamento dell'ospite, guadagni dell'host, conti dell'admin) si confrontano con una schermata di
riferimento in un browser vero: una cifra, una valuta o un pulsante cambiati fanno fallire la prova».

    python collaudi/esame_schermate.py            misura e stampa, NON scrive
    python collaudi/esame_schermate.py --scrivi   misura e SCRIVE nella scheda (anche un rosso)
    python collaudi/esame_schermate.py --aggiorna rifa' i RIFERIMENTI (solo a mano, dopo aver
                                                  guardato le foto nuove: il diff le mostra)

COSA FA. Fa girare `collaudi/schermate_soldi.spec.js` (Playwright Test) DENTRO l'immagine ufficiale
mcr.microsoft.com/playwright della versione scritta in package.json, col banco del PIN acceso nello
stesso contenitore: lo stesso ambiente sul PC (Docker di WSL) e in CI, come chiede la
documentazione di Playwright per le foto. Verde solo se:
  · le precondizioni reggono (Docker c'e', versioni uguali, sei riferimenti presenti, passo in CI);
  · l'AUTOPROVA: con una cifra, una valuta e un pulsante cambiati apposta la prova diventa ROSSA,
    e su OGNI zona cambiata cadono TUTTI E DUE i giudici (testo e foto) — D18 punto 1; e cambiando
    l'altezza di cio' che sta INTORNO alle zone la prova resta VERDE;
  · il giro vero passa: 3 zone, 6 confronti, nessun errore.
"""
import json
import os
import re
import shutil
import ntpath
import subprocess
import sys
import tempfile

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
sys.path.insert(0, QUI)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import scheda  # noqa: E402
from piano import BLOCCHI  # noqa: E402

BLOCCO_SOLDI = 1
PASSO_CI = "python collaudi/esame_schermate.py"
COMANDO = PASSO_CI + " --scrivi"
JOB_CI = "browser"
CI_YML = os.path.join(RADICE, ".github", "workflows", "ci.yml")
RIFERIMENTI = os.path.join(QUI, "schermate_soldi_riferimento")
ZONE = ("ospite-preventivo", "host-incassi", "admin-scheda-contabile")
TITOLI = {"ospite: il preventivo del checkout": "ospite-preventivo",
          "host: i suoi incassi": "host-incassi",
          "admin: la scheda contabile della prenotazione": "admin-scheda-contabile"}
# quali zone ogni falsificazione DEVE toccare: cifre e valute stanno in tutte e tre; un pulsante
# nel preventivo dell'ospite e nella scheda dell'admin (gli incassi dell'host non ne hanno)
FALSIFICAZIONI = {"cifra": set(ZONE), "valuta": set(ZONE),
                  "pulsante": {"ospite-preventivo", "admin-scheda-contabile"}}
# l'altra direzione: cambia qualcosa FUORI dalle zone e la prova deve restare verde (28/12: due rossi
# in CI a zona identica, per l'altezza di cio' che sta sopra)
INNOCUE = ("fuori",)
# un giro misurato il 17/12 sul PC: circa 15 s (quattro giri in 58 s, immagine gia' scaricata).
# Tutti i giri al tetto devono stare nel job `browser` (timeout-minutes) con i suoi altri passi.
TETTO_GIRO_SEC = 180

NON_GUARDA = (
    "le date, le ore, il riferimento della prenotazione, il conto alla rovescia e il nome "
    "dell'errore di rete verso Stripe: cambiano da soli e si riscrivono con testi fissi prima dei "
    "due giudici (le guardano altre prove)",
    "cio' che sta FUORI dalle zone: per la foto cio' che le precede nella pagina esce dal disegno, "
    "quindi un riquadro di quelli che coprisse una zona qui non si vede",
    "una sola lingua (italiano), uno schermo (1280x900, desktop), un browser (Chromium)",
    "un pulsante cambiato si prova nel preventivo dell'ospite e nella scheda dell'admin: gli "
    "incassi dell'host non hanno pulsanti; «Vedi ogni bonifico» nella foto e' chiuso, quello che "
    "c'e' dentro lo guarda `esame_bonifici_host.py`",
    "il banco e' quello del PIN (gateway finto, webhook firmato): niente Stripe di prova. Le cifre "
    "sono quelle del banco (commissione fissa al 10%, tariffa tecnica accesa con la sua quota "
    "fissa), non quelle di un host vero nei primi 90 giorni",
    "la falsificazione dell'autoprova cambia la PAGINA nel browser, come un errore nel codice; non "
    "cambia il server",
    "il Python del banco e' quello dell'immagine di Playwright, non il 3.11 del server: conta per "
    "le pagine, non per i calcoli (quelli li guardano le altre caselle)",
    "nel banco non c'e' la TASSA DI SOGGIORNO: un totale che la perde o la conta due volte qui non "
    "si vede (visto il 18/12/2026 ricontrollando la casella con un guasto vero)",
    "la scheda dell'admin non scrive le cifre con `BV.money` di `deploy/app.js`: un guasto in "
    "quella funzione cambia le zone dell'ospite e dell'host, non la sua (visto il 18/12/2026, "
    "l'host dal 31/12/2026)",
)


def _versioni_package():
    with open(os.path.join(RADICE, "package.json"), encoding="utf-8") as f:
        dip = json.load(f).get("dependencies", {})
    return dip.get("playwright"), dip.get("@playwright/test")


def immagine():
    v, _ = _versioni_package()
    return "mcr.microsoft.com/playwright:v%s-noble" % v


def docker_cmd():
    """Il comando docker: su Windows quello di WSL, altrove quello del sistema. `wsl -e` lo lancia
    SENZA la shell di Linux: con `wsl docker` la shell ri-spezzava lo script del contenitore
    (misurato il 17/12: «syntax error near unexpected token»)."""
    if os.name == "nt":
        return ["wsl", "-e", "docker"] if shutil.which("wsl") else None
    return ["docker"] if shutil.which("docker") else None


def cartella_per_docker(percorso):
    """La cartella del progetto come la vede docker (su Windows: /mnt/c/...)."""
    if os.name != "nt":
        return percorso
    p = ntpath.abspath(percorso).replace("\\", "/")  # ntpath: la stessa risposta anche se provata da Linux
    return "/mnt/%s%s" % (p[0].lower(), p[2:])


def riferimenti_mancanti():
    return [n for z in ZONE for n in (z + "-testo.txt", z + ".png")
            if not os.path.isfile(os.path.join(RIFERIMENTI, n))]


def giro(falsifica="", aggiorna=False):
    """(codice d'uscita, esito JSON di Playwright o None, ultime righe). Un contenitore nuovo a ogni
    giro: banco nuovo, archivi vuoti."""
    esito = "schermate_soldi_esito_%s.json" % (falsifica or ("aggiorna" if aggiorna else "vero"))
    dentro = (
        "set -e; npm install --no-audit --no-fund >/tmp/npm.log 2>&1 || { cat /tmp/npm.log; exit 3; }; "
        "STRIPE_SECRET_KEY=sk_test_visivo STRIPE_FINTO=1 PAGAMENTO_BPS=500 PAGAMENTO_FISSO_CENTS=25 VISIVO_TTL=%d "
        "python3 collaudi/avvia_server_visivo.py 8095 >/tmp/server.log 2>&1 & "
        "for i in $(seq 1 60); do curl -fsS --max-time 3 http://127.0.0.1:8095/api/health >/dev/null && break; "
        "sleep 1; done; curl -fsS --max-time 3 http://127.0.0.1:8095/api/health >/dev/null "
        "|| { echo BANCO_MUTO; cat /tmp/server.log; exit 4; }; "
        "npx playwright test -c collaudi/schermate_soldi.config.js %s"
        % (TETTO_GIRO_SEC, "--update-snapshots=all" if aggiorna else ""))
    percorso = os.path.join(RADICE, esito)
    # un rapporto rimasto da un giro interrotto si leggerebbe come quello di questo giro
    if os.path.exists(percorso):
        os.remove(percorso)
    # il contenitore ha un nome: allo scadere del tetto si ferma lui, non solo il client di docker
    nome = "esame-schermate-%s-%d" % (falsifica or "giro", os.getpid())
    # la scheda dell'admin chiede a Stripe: con la rete vera l'esame usciva verde o rosso secondo la
    # linea (26/12). Qui quel nome porta al contenitore stesso: rifiuto immediato, uguale a ogni giro
    cmd = docker_cmd() + ["run", "--rm", "--name", nome, "--ipc=host",
                          "--add-host", "api.stripe.com:127.0.0.1",
                          "-v","%s:/w" % cartella_per_docker(RADICE), "-w", "/w",
                          "-e", "FALSIFICA=%s" % falsifica, "-e", "ESITO_JSON=/w/%s" % esito,
                          immagine(), "bash", "-c", dentro]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TETTO_GIRO_SEC)  # nosec B603 - comando fisso, nessun ingresso esterno
    except subprocess.TimeoutExpired:
        subprocess.run(docker_cmd() + ["rm", "-f", nome], capture_output=True,
                       timeout=60)  # nosec B603 - comando fisso
        return None, None, ["il giro non e' finito entro %d s: contenitore %s fermato" % (TETTO_GIRO_SEC, nome)]
    righe = (proc.stdout + proc.stderr).splitlines()
    registro = os.path.join(tempfile.gettempdir(), esito.replace(".json", ".log"))
    with open(registro, "w", encoding="utf-8") as f:
        f.write("\n".join(righe))
    righe.append("(registro intero: %s)" % registro)
    dati = None
    if os.path.isfile(percorso):
        try:
            with open(percorso, encoding="utf-8") as f:
                dati = json.load(f)
        except ValueError as e:
            righe.append("rapporto illeggibile: %s" % e)
        finally:
            os.remove(percorso)
    return proc.returncode, dati, righe[-15:]


def leggi_esito(dati):
    """{zona: (stato, testo degli errori)} dal rapporto JSON di Playwright (l'ultimo tentativo)."""
    fuori = {}

    def giu(suite):
        for s in suite.get("suites", []) or []:
            giu(s)
        for spec in suite.get("specs", []) or []:
            zona = TITOLI.get(spec.get("title"))
            for t in spec.get("tests", []) or []:
                risultati = t.get("results") or [{}]
                r = risultati[-1]
                errori = " ".join(str(e.get("message", "")) for e in (r.get("errors") or []))
                fuori[zona or spec.get("title")] = (r.get("status"), errori)
    for s in (dati or {}).get("suites", []) or []:
        giu(s)
    return fuori


def giudica_falsificato(esiti, attese):
    """(ok, motivo): ogni zona attesa e' fallita con TUTTI E DUE i giudici; le altre non contano."""
    motivi = []
    for z in sorted(attese):
        stato, errori = esiti.get(z, (None, ""))
        if stato != "failed":
            motivi.append("%s: %s, non rossa" % (z, stato))
            continue
        for giudice in ("TESTO di " + z, "FOTO di " + z):
            if giudice not in errori:
                motivi.append("%s: il giudice «%s» non e' caduto" % (z, giudice.split(" di ")[0]))
    return not motivi, "; ".join(motivi)


def giudica_vero(esiti):
    motivi = ["%s: %s %s" % (z, esiti.get(z, ("mancante", ""))[0], esiti.get(z, ("", ""))[1][:300])
              for z in ZONE if esiti.get(z, (None,))[0] != "passed"]
    motivi += ["zona sconosciuta: %s" % z for z in esiti if z not in ZONE]
    return not motivi, motivi


def condizioni_blocco():
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    return blocco[0]["finito_quando"] if len(blocco) == 1 else ()


def indice_casella():
    trovate = [i for i, t in enumerate(condizioni_blocco()) if "schermata di riferimento" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def passo_ci_bloccante(testo_ci):
    """(ok, dettaglio): il job JOB_CI esegue PASSO_CI esattamente, senza nulla che ne spenga
    l'esito, e il gate lo aspetta (stesse regole di esame_crosshair)."""
    try:
        import yaml
        doc = yaml.safe_load(testo_ci)
    except Exception as e:
        return False, "ci.yml non si legge come YAML: %s" % e
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    job = jobs.get(JOB_CI) if isinstance(jobs, dict) else None
    if not isinstance(job, dict):
        return False, "il job %r non c'e'" % JOB_CI
    for chiave in ("if", "continue-on-error"):
        if chiave in job:
            return False, "il job %r ha %r" % (JOB_CI, chiave)
    passi = [s for s in job.get("steps") or [] if isinstance(s, dict) and PASSO_CI in str(s.get("run", ""))]
    if len(passi) != 1:
        return False, "il job %r esegue %r %d volte, non una" % (JOB_CI, PASSO_CI, len(passi))
    if str(passi[0].get("run", "")).strip() != PASSO_CI:
        return False, "il comando dev'essere esattamente %r" % PASSO_CI
    for chiave in ("if", "continue-on-error", "shell", "working-directory"):
        if chiave in passi[0]:
            return False, "il passo ha %r" % chiave
    needs = (jobs.get("gate") or {}).get("needs")
    needs = [needs] if isinstance(needs, str) else needs
    if not isinstance(needs, list) or JOB_CI not in needs:
        return False, "il job %r non e' fra quelli che il gate aspetta" % JOB_CI
    return True, "%s esegue %r, bloccante, aspettato dal gate" % (JOB_CI, PASSO_CI)


def autoprova():
    """[(nome, ok, motivo)]: ogni falsificazione fa cadere i due giudici sulle sue zone, e cio' che
    cambia fuori dalle zone non ne fa cadere nessuno."""
    fuori = []
    for falsa, attese in sorted(FALSIFICAZIONI.items()):
        rc, dati, coda = giro(falsifica=falsa)
        if dati is None:
            fuori.append(("AUTOPROVA %s" % falsa, False, "nessun esito (uscita %s): %s" % (rc, coda)))
            continue
        ok, motivo = giudica_falsificato(leggi_esito(dati), attese)
        # 1 = Playwright ha eseguito i test e qualcuno e' fallito; 3, 4, 125... = caduto prima
        if rc != 1:
            ok, motivo = False, "uscita %s: il giro non e' arrivato ai test. %s" % (rc, motivo)
        fuori.append(("AUTOPROVA %s: la prova diventa rossa" % falsa, ok,
                      motivo or "rossa su %s, testo e foto" % ", ".join(sorted(attese))))
    for innocua in INNOCUE:
        verde, motivi = giro_base(innocua)
        fuori.append(("AUTOPROVA %s: la prova resta verde" % innocua, verde,
                      "; ".join(motivi) or "%d zone uguali al riferimento" % len(ZONE)))
    return fuori


def precondizioni():
    fuori = []
    i = indice_casella()
    fuori.append(("UNA condizione del blocco nomina la schermata di riferimento", i is not None, "indice %s" % i))
    v, vt = _versioni_package()
    fuori.append(("playwright e @playwright/test hanno la stessa versione fissa", bool(v) and v == vt and
                  bool(re.fullmatch(r"\d+\.\d+\.\d+", v or "")), "%s / %s" % (v, vt)))
    fuori.append(("docker c'e'", docker_cmd() is not None, " ".join(docker_cmd() or ["non trovato"])))
    manc = riferimenti_mancanti()
    fuori.append(("i sei riferimenti ci sono", not manc, ", ".join(manc)))
    try:
        with open(CI_YML, encoding="utf-8") as f:
            fuori.append(("il passo della CI esiste e blocca",) + passo_ci_bloccante(f.read()))
    except OSError as e:
        fuori.append(("il passo della CI esiste e blocca", False, str(e)))
    return all(b for _, b, _ in fuori), fuori


def giro_base(innocua=""):
    """(verde, motivi) di un giro che dev'essere verde: quello vero, o con un cambio INNOCUO."""
    rc, dati, coda = giro(falsifica=innocua)
    verde, motivi = giudica_vero(leggi_esito(dati)) if dati is not None else (False, ["nessun esito: %s" % coda])
    if rc != 0 and not motivi:
        motivi.append("uscita %s senza un motivo letto: %s" % (rc, coda))
        verde = False
    return verde, motivi


def main(argv):
    print("=" * 86)
    print("ESAME DELLE SCHERMATE DEI SOLDI — ospite, host, admin contro il riferimento")
    print("=" * 86)
    if "--aggiorna" in argv:
        rc, dati, coda = giro(aggiorna=True)
        # una pagina caduta (errore, riquadro vuoto) non diventa il riferimento
        passate, motivi = giudica_vero(leggi_esito(dati)) if dati is not None else (False, ["nessun esito"])
        print("RIFERIMENTI RIFATTI (uscita %s): guardali nel diff prima di salvarli" % rc)
        print("\n".join(coda + ["   NON PASSATA: %s" % m for m in motivi]))
        return 0 if rc == 0 and passate else 1
    ok, pre = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, buono, motivo in pre:
        print("  %-9s %-58s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
    if not ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        return 2
    verde, motivi = giro_base()
    if verde:
        # l'autoprova DOPO la base verde: con un riferimento sempre rosso ogni falsificazione
        # «passerebbe» senza provare niente. Un rosso non ha bisogno di autoprova, un verde si'.
        prove = autoprova()
        for nome, buono, motivo in prove:
            print("  %-9s %-58s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
        if not all(b for _, b, _ in prove):
            print("VERDETTO: ⛔ FERMO — la base e' verde ma l'autoprova no: quel verde non prova niente.")
            return 2
    print("VERDETTO: %s — %d zone, %d confronti, %d rossi" % ("✅ VERDE" if verde else "⛔ ROSSO",
                                                           len(ZONE), 2 * len(ZONE), len(motivi)))
    for m in motivi:
        print("   perche': %s" % m)
    if "--scrivi" in argv:
        riga = scheda.registra(condizioni_blocco()[indice_casella()], esito=verde, denominatore=2 * len(ZONE),
                               comando=COMANDO, ordine=BLOCCO_SOLDI, motivo="; ".join(motivi) or None)
        print("SCRITTA: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    else:
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    print("⛔ COSA QUESTO ESAME NON GUARDA (D18 punto 3)")
    for n in NON_GUARDA:
        print("   · %s" % n)
    print("=" * 86)
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
