"""L'ESAME DELLA CASELLA CROSSHAIR DEL BLOCCO SOLDI — «CrossHair cerca controesempi sulle funzioni
che calcolano gli importi ... e non ne trova nessuno entro il tempo dichiarato».

    python collaudi/esame_crosshair.py            misura e stampa, NON scrive
    python collaudi/esame_crosshair.py --scrivi   misura e SCRIVE nella scheda (anche un rosso)

COSA FA. Lancia `crosshair check --analysis_kind=asserts` su `collaudi/contratti_crosshair.py`:
ogni funzione `contratto_*` chiama la funzione VERA di produzione e scrive le sue condizioni.
CrossHair cerca un ingresso che ne faccia fallire una. Verde solo se:
  · l'AUTOPROVA passa: su una condizione sbagliata apposta CrossHair TROVA il controesempio
    (un CrossHair che non trova niente nemmeno li' non sta guardando: D18 punto 1);
  · OGNI contratto del file compare nel rapporto (un contratto saltato non e' «senza errori»: S7);
  · nessun contratto ha un controesempio o un errore.
«Confirmed over all paths» = dimostrato su TUTTO il dominio dichiarato; «Not confirmed» = nessun
controesempio entro il tempo dichiarato (`SECONDI_PER_CONDIZIONE`), non una dimostrazione: la casella
chiede esattamente questo, e l'esame stampa quali sono gli uni e gli altri.

I NUMERI, DICHIARATI: `SECONDI_PER_CONDIZIONE` secondi per condizione; i domini (tetti di importi,
notti, ospiti) stanno in testa a ogni contratto.
"""
import ast
import os
import re
import shutil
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
PASSO_CI = "python collaudi/esame_crosshair.py"
COMANDO = PASSO_CI + " --scrivi"
CONTRATTI = os.path.join(QUI, "contratti_crosshair.py")
EXE = ".exe" if os.name == "nt" else ""
# 300 e non 120 (16/12): con 60 s CrossHair NON trovava l'errore messo apposta nel preventivo
# online, con 300 s si' (in circa 100 s). Lo stesso tempo vale per l'autoprova e per l'esame vero:
# l'autoprova prova proprio che in QUESTO tempo CrossHair arriva dentro le funzioni grandi.
SECONDI_PER_CONDIZIONE = 300
# la versione su cui l'esame e' stato provato: con un'altra si FERMA (il formato del rapporto e il
# modo di cercare possono cambiare; si riprova e si aggiorna qui, insieme alla riga della CI)
VERSIONE_PROVATA = "0.0.118"

# L'AUTOPROVA (silent-failure-hunter, 16/12): una condizione FALSA su ognuna delle tre famiglie di
# funzioni -- una piccola (commissione) e le due grandi, dove CrossHair potrebbe non arrivare
# (preventivo online e paga in struttura). Ognuna deve cadere SULLA RIGA segnata «DEVE CADERE», non
# su una precondizione: cosi' si prova che CrossHair entra davvero nei rami che i contratti
# guardano. Scritta qui e copiata in una cartella a parte, mai nel progetto.
AUTOPROVA = '''import sys
sys.path.insert(0, %r)
sys.path.insert(0, %r)
from fase98_policy_commissione import commissione_cents
from contratti_crosshair import calcola, fase59_quota


def contratto_sbagliato_commissione(prezzo: int, bps: int) -> int:
    assert 0 <= prezzo <= 10 ** 9
    assert 0 <= bps <= 10000
    c = commissione_cents(prezzo, bps)
    assert c < prezzo  # DEVE CADERE: a prezzo 0 la commissione e' 0
    return c


def contratto_sbagliato_preventivo(notte: int, psp_bps: int) -> int:
    assert 1 <= notte <= 10 ** 8
    assert 0 <= psp_bps <= 1000
    r = fase59_quota(notte, 0, psp_bps, 25)
    if r.status == 200:
        # falsa su OGNI preventivo accettato: prova che CrossHair ENTRA nel ramo, non che ci
        # scavi a fondo (vedi NON_GUARDA: misurato il 16/12)
        assert r.corpo["netto_host_cents"] > r.corpo["prezzo_netto_cents"]  # DEVE CADERE
    return r.status


def contratto_sbagliato_paga_in_struttura(prezzo: int, comm: int) -> int:
    assert 0 <= prezzo <= 10 ** 8
    assert 0 <= comm <= prezzo
    r = calcola(prezzo, 1, comm)
    assert r["gateway_cents"] < 20000  # DEVE CADERE: la copertura carta di un soggiorno caro
    return r["gateway_cents"]
''' % (RADICE, QUI)
MARCA_AUTOPROVA = "# DEVE CADERE"

NON_GUARDA = (
    "importi oltre i tetti dichiarati nei contratti (10 milioni di euro; 1 milione per la paga in "
    "struttura e per il preventivo online), oltre 60 notti, oltre 20 ospiti",
    "«Not confirmed» non e' una dimostrazione: e' «nessun controesempio entro il tempo»",
    "DENTRO IL PREVENTIVO ONLINE (fase59, un metodo lungo con firma, date e testi) CrossHair cerca "
    "POCO A FONDO: misurato il 16/12, una condizione falsa solo sopra i 5.000 EUR a notte l'ha "
    "trovata in un giro su due, in 300 s. L'autoprova li' prova solo che CrossHair entra nel ramo "
    "«accettato»; il giudice che scava e' Hypothesis (test_contratti_crosshair.py). Il rimedio e' "
    "in RIPRENDI_QUI.md: il calcolo del preventivo in una funzione da sola",
    "il preventivo online e' esaminato con UNA notte, un ospite, senza tassa, sconti o credito, "
    "in euro: le altre strade del preventivo le guardano le prove di fase59",
    "i bonifici VERI (l'importo che parte verso Stripe) non si chiamano: si esamina il netto "
    "dell'host che il preventivo fissa e da cui il bonifico nasce",
    "CrossHair ragiona sul codice Python: le parti in C (sqlite, Decimal di CPython) le esegue con "
    "valori concreti, quindi su quelle cerca meno a fondo",
    "il contratto della RIPARTIZIONE controlla la COERENZA (le parti tornano al totale), non il "
    "VALORE: con un tetto sbagliato messo apposta nella commissione restava «dimostrato» (visto il "
    "18/12/2026); il valore lo guarda il contratto della commissione, che l'ha preso",
)


def crosshair_cmd():
    """Il programma `crosshair`: prima accanto a questo Python, poi nel PATH."""
    vicino = os.path.join(os.path.dirname(sys.executable), "crosshair" + EXE)
    return vicino if os.path.exists(vicino) else shutil.which("crosshair")


def ambiente_crosshair(cmd=None):
    """(versione di crosshair-tool, (maggiore, minore) del Python) chiesti al Python CHE ESEGUE
    `crosshair`, non a quello di questo esame: nel job `caselle` l'esame gira su 3.9 e CrossHair
    in un ambiente 3.11 a parte (su 3.9 CrossHair 0.0.118 non parte, misurato il 16/12).
    (None, None) se quel Python non si trova o non risponde."""
    cmd = cmd or crosshair_cmd()
    if not cmd:
        return None, None
    py = os.path.join(os.path.dirname(os.path.realpath(cmd)), "python" + EXE)
    if not os.path.exists(py):
        return None, None
    domanda = ("import sys, importlib.metadata as m; "
               "print(m.version('crosshair-tool'), sys.version_info[0], sys.version_info[1])")
    try:
        r = subprocess.run([py, "-c", domanda], capture_output=True, text=True, timeout=120)  # nosec B603
        v, mag, mino = r.stdout.split()
        return v, (int(mag), int(mino))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None, None


def _albero(percorso):
    with open(percorso, encoding="utf-8") as f:
        return ast.parse(f.read())


def contratti_dichiarati(percorso=CONTRATTI, albero=None):
    """{numero di riga: nome} delle funzioni `contratto_*` (lette dall'albero, non dal testo)."""
    albero = albero or _albero(percorso)
    return {n.lineno: n.name for n in albero.body
            if isinstance(n, ast.FunctionDef) and n.name.startswith("contratto_")}


def contratti_nascosti(percorso=CONTRATTI):
    """I `contratto_*` che NON stanno al primo livello come `def` semplice (dentro un `if`, una
    classe, o `async`): CrossHair o l'esame potrebbero non vederli, e un contratto non visto
    sembrerebbe «senza errori». Devono essere zero."""
    albero = _albero(percorso)
    tutti = {n.name for n in ast.walk(albero)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("contratto_")}
    return sorted(tutti - set(contratti_dichiarati(percorso, albero).values()))


def rami_raggiunti():
    """[(nome, ok, dettaglio)]: con ingressi scritti qui i contratti ENTRANO nei rami che
    guardano (silent-failure-hunter, 16/12): se il preventivo rispondesse sempre «rifiutato» o
    l'anticipo fosse sempre tagliato, le condizioni di quei rami non sarebbero mai eseguite e
    CrossHair direbbe «confermato» senza aver guardato niente."""
    import contratti_crosshair as C

    def preventivo():
        # una notte, commissione e tariffa tecnica scelte QUI (non lette dal sito): il netto
        # dell'host atteso e' il prezzo meno le due
        netto = C.contratto_preventivo_online(10000, 1000, 500, 25)
        return netto == 8475, "netto dell'host %r (atteso 8475)" % (netto,)

    def paga_in_struttura():
        r = C.contratto_paga_in_struttura(100000, 2, 10000, 500, False)
        a, t = r["anticipo_online_cents"], r["ospite_paga_totale_cents"]
        return a < t, "anticipo %d, totale %d" % (a, t)

    def assert_accesi():
        try:
            C.contratto_commissione(-1, 0)
        except AssertionError:
            return True, ""
        return False, "un ingresso fuori dominio e' passato"

    fuori = []
    for nome, prova in (("il preventivo online arriva al ramo «accettato»", preventivo),
                        ("la paga in struttura arriva al ramo «anticipo sotto il totale»", paga_in_struttura),
                        ("le condizioni `assert` sono accese (niente python -O)", assert_accesi)):
        try:
            ok, dettaglio = prova()
        except Exception as e:
            ok, dettaglio = False, "%s: %s" % (type(e).__name__, e)
        fuori.append((nome, ok, dettaglio))
    return fuori


JOB_CI = "qualita"
CI_YML = os.path.join(RADICE, ".github", "workflows", "ci.yml")
# i job che fanno girare l'esame: `qualita` a ogni PR, `caselle` quando la PR riscrive la casella.
# In `caselle` l'esame gira su Python 3.9, dove CrossHair 0.0.118 NON parte (AttributeError su
# base64._b32encode, misurato il 16/12): li' CrossHair sta in un ambiente 3.11 a parte, e
# `ambiente_crosshair` chiede versione e Python al suo interprete
JOB_CHE_INSTALLANO = ("qualita", "caselle")
PYTHON_MINIMO = (3, 10)


def passo_ci_bloccante(testo_ci):
    """(ok, dettaglio): il job JOB_CI esegue PASSO_CI ESATTAMENTE, il gate lo aspetta, niente ne
    spegne l'esito, e ogni job che fa girare l'esame installa CrossHair alla VERSIONE_PROVATA (la
    revisione del 16/12: senza il passo, una PR che rompe un calcolo non fa girare CrossHair).
    Le stesse regole di `esame_tla.passo_ci_bloccante`."""
    try:
        import yaml
    except Exception as e:
        return False, "PyYAML non si importa: il file della CI non si puo' leggere (%s)" % e
    try:
        doc = yaml.safe_load(testo_ci)
    except Exception as e:
        return False, "ci.yml illeggibile come YAML: %s" % e
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not isinstance(jobs.get(JOB_CI), dict):
        return False, "il job %r non c'e' in ci.yml" % JOB_CI
    job = jobs[JOB_CI]
    for chiave in ("if", "continue-on-error"):
        if chiave in job:
            return False, "il job %r ha %r: %r" % (JOB_CI, chiave, job[chiave])
    passi = [s for s in (job.get("steps") or [])
             if isinstance(s, dict) and PASSO_CI in str(s.get("run", ""))]
    if len(passi) != 1:
        return False, "il job %r esegue %r %d volte, non una" % (JOB_CI, PASSO_CI, len(passi))
    passo = passi[0]
    comando = str(passo.get("run", "")).strip()
    if comando != PASSO_CI:
        return False, "il comando del passo dev'essere esattamente %r, e' %r" % (PASSO_CI, comando)
    for chiave in ("if", "continue-on-error", "shell", "working-directory"):
        if chiave in passo:
            return False, "il passo ha %r: %r" % (chiave, passo[chiave])
    gate = jobs.get("gate")
    needs = gate.get("needs") if isinstance(gate, dict) else None
    if isinstance(needs, str):
        needs = [needs]
    if not isinstance(needs, list) or JOB_CI not in needs:
        return False, "il job %r non e' fra quelli che il gate aspetta" % JOB_CI
    pin = "crosshair-tool==%s" % VERSIONE_PROVATA
    for nome in JOB_CHE_INSTALLANO:
        passi_job = (jobs.get(nome) or {}).get("steps") or []
        testo = " ".join(str(s.get("run", "")) for s in passi_job if isinstance(s, dict))
        if not re.search(r"pip\"?\s+install [^\n]*" + re.escape(pin) + r"(\s|$)", testo):
            return False, "il job %r non installa %s" % (nome, pin)
    return True, "%s esegue %r, bloccante, aspettato dal gate; %s in %s" % (
        JOB_CI, PASSO_CI, pin, " e ".join(JOB_CHE_INSTALLANO))


def condizioni_blocco():
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    return blocco[0]["finito_quando"] if len(blocco) == 1 else ()


def indice_casella():
    trovate = [i for i, t in enumerate(condizioni_blocco()) if "CrossHair" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def lancia(percorso, secondi, condizioni):
    """(codice d'uscita, righe) di `crosshair check` su un file. Uscita letta diretta. Con un
    tetto al TEMPO TOTALE (silent-failure-hunter: il tempo per condizione non limita il giro):
    oltre, uscita None e il giro e' rosso, non appeso."""
    try:
        proc = subprocess.run([crosshair_cmd(), "check", "--analysis_kind=asserts",
                               "--per_condition_timeout=%d" % secondi, "--report_all", percorso],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              cwd=RADICE, timeout=secondi * condizioni * 2 + 600)
    except subprocess.TimeoutExpired as e:
        return None, ["crosshair non ha finito entro %d s" % e.timeout]
    return proc.returncode, (proc.stdout + proc.stderr).splitlines()


_RIGA = re.compile(r"^(?P<file>.+?):(?P<riga>\d+): (?P<tipo>info|error): (?P<testo>.*)$")


def leggi_rapporto(righe, percorso):
    """{riga: (tipo, testo)} delle righe del rapporto che parlano di QUESTO file. Se due voci
    cadono sulla stessa riga vince l'errore (un «info» non copre mai un «error»)."""
    fuori = {}
    nome = os.path.normcase(os.path.abspath(percorso))
    for r in righe:
        m = _RIGA.match(r.strip())
        if m and os.path.normcase(os.path.abspath(os.path.join(RADICE, m.group("file")))) == nome:
            riga = int(m.group("riga"))
            if fuori.get(riga, ("info",))[0] != "error":
                fuori[riga] = (m.group("tipo"), m.group("testo"))
    return fuori


def righe_di_guasto(righe):
    """Le righe che NON sono voci del rapporto ma parlano di un guasto (un errore che CrossHair
    stampa fuori formato, uno strascico di Python): fanno rosso invece di cadere in silenzio."""
    return [r.strip() for r in righe
            if r.strip() and not _RIGA.match(r.strip()) and re.search(r"Error|Traceback|Exception", r)]


def autoprova():
    """(ok, motivo): CrossHair deve TROVARE ogni controesempio messo apposta, sulla sua riga."""
    cartella = tempfile.mkdtemp(prefix="autoprova_crosshair_")
    try:
        percorso = os.path.join(cartella, "autoprova_crosshair.py")
        with open(percorso, "w", encoding="utf-8") as f:
            f.write(AUTOPROVA)
        attese = {i + 1 for i, r in enumerate(AUTOPROVA.splitlines()) if MARCA_AUTOPROVA in r}
        rc, righe = lancia(percorso, SECONDI_PER_CONDIZIONE, len(attese))
        rap = leggi_rapporto(righe, percorso)
        cadute = {riga for riga, (tipo, t) in rap.items() if tipo == "error" and "AssertionError" in t}
        if rc not in (0, None) and attese and cadute == attese:
            return True, "%d controesempi su %d, ognuno sulla sua riga" % (len(cadute), len(attese))
        return False, ("uscita %s, attesi sulle righe %s, trovati su %s: %s"
                       % (rc, sorted(attese), sorted(cadute), righe[-3:]))
    finally:
        shutil.rmtree(cartella, ignore_errors=True)


def precondizioni():
    fuori = []
    i = indice_casella()
    fuori.append(("UNA condizione del blocco nomina CrossHair", i is not None, "indice %s" % i))
    cmd = crosshair_cmd()
    fuori.append(("il programma crosshair c'e'", bool(cmd), cmd or "non trovato"))
    v, py = ambiente_crosshair(cmd)
    fuori.append(("la versione di CrossHair e' quella provata", v == VERSIONE_PROVATA,
                  "%s (provato su %s)" % (v, VERSIONE_PROVATA)))
    fuori.append(("il Python di CrossHair e' almeno %d.%d (su 3.9 non parte)" % PYTHON_MINIMO,
                  py is not None and py >= PYTHON_MINIMO, "%s" % (py and "%d.%d" % py)))
    dich = contratti_dichiarati()
    fuori.append(("il file dei contratti ne dichiara almeno uno", len(dich) > 0, "%d contratti" % len(dich)))
    nascosti = contratti_nascosti()
    fuori.append(("nessun contratto nascosto (dentro un if, una classe, async)", not nascosti,
                  ", ".join(nascosti)))
    fuori.extend(rami_raggiunti())
    try:
        with open(CI_YML, encoding="utf-8") as f:
            ok_ci, dettaglio_ci = passo_ci_bloccante(f.read())
    except OSError as e:
        ok_ci, dettaglio_ci = False, "ci.yml non si legge: %s" % e
    fuori.append(("il passo della CI esiste e blocca", ok_ci, dettaglio_ci))
    if all(b for _, b, _ in fuori):
        ok, motivo = autoprova()
        fuori.append(("AUTOPROVA: CrossHair trova l'errore messo apposta", ok, motivo))
    return all(b for _, b, _ in fuori), fuori


def giudica(dichiarati, rapporto, rc, guasti=()):
    """(verde, motivi, confermati, non_confermati). `guasti`: le righe di `righe_di_guasto`.

    Un controesempio CrossHair lo scrive sulla riga della CONDIZIONE che cade, non su quella del
    `def`: un errore va al contratto che comincia piu' vicino SOPRA quella riga."""
    motivi, confermati, non_confermati = [], [], []
    rapporto = dict(rapporto)
    for riga, (tipo, _testo) in sorted(rapporto.items()):
        sopra = [d for d in dichiarati if d < riga]
        if tipo == "error" and riga not in dichiarati and sopra and max(sopra) not in rapporto:
            rapporto[max(sopra)] = rapporto.pop(riga)
    for riga, nome in sorted(dichiarati.items()):
        voce = rapporto.get(riga)
        if voce is None:
            motivi.append("%s: CrossHair non lo ha esaminato" % nome)
        elif voce[0] == "error":
            motivi.append("%s: %s" % (nome, voce[1]))
        elif voce[1].startswith("Confirmed over all paths"):
            confermati.append(nome)
        elif voce[1].startswith("Not confirmed"):
            non_confermati.append(nome)
        else:
            motivi.append("%s: esito che non conosco: %s" % (nome, voce[1]))
    for riga, (tipo, testo) in sorted(rapporto.items()):
        if riga not in dichiarati and tipo == "error":
            motivi.append("riga %d: %s" % (riga, testo))
    motivi.extend("fuori formato: %s" % g for g in guasti)
    if rc != 0 and not motivi:
        motivi.append("crosshair e' uscito con %s senza dire perche'" % rc)
    return not motivi, motivi, confermati, non_confermati


def main(argv):
    print("=" * 86)
    print("ESAME CROSSHAIR — le condizioni degli importi del blocco soldi")
    print("=" * 86)
    ok, pre = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, buono, motivo in pre:
        print("  %-9s %-55s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
    if not ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        return 2
    dichiarati = contratti_dichiarati()
    rc, righe = lancia(CONTRATTI, SECONDI_PER_CONDIZIONE, len(dichiarati))
    verde, motivi, confermati, non_confermati = giudica(dichiarati, leggi_rapporto(righe, CONTRATTI), rc,
                                                        righe_di_guasto(righe))
    print("")
    print("dimostrati su tutto il dominio: %s" % (", ".join(confermati) or "nessuno"))
    print("nessun controesempio in %d s:   %s" % (SECONDI_PER_CONDIZIONE, ", ".join(non_confermati) or "nessuno"))
    print("VERDETTO: %s — %d contratti, %d dimostrati, %d senza controesempio, %d rossi"
          % ("✅ VERDE" if verde else "⛔ ROSSO", len(dichiarati), len(confermati),
             len(non_confermati), len(motivi)))
    for m in motivi:
        print("   perche': %s" % m)
    if "--scrivi" in argv:
        riga = scheda.registra(condizioni_blocco()[indice_casella()], esito=verde, denominatore=len(dichiarati),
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
