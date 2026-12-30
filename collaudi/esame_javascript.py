"""L'ESAME DELLA CASELLA «IL JAVASCRIPT DELLE PAGINE LO LEGGE UN ANALIZZATORE DI SICUREZZA» — blocco 3.

    python collaudi/esame_javascript.py               misura e MOSTRA, senza scrivere (cosi' gira in CI)
    python collaudi/esame_javascript.py --scrivi      misura e SCRIVE la casella (anche falsa)
    python collaudi/esame_javascript.py --autoprova   si vede gridare e tacere (D18 punto 2)
    python collaudi/esame_javascript.py --estrai-moduli CARTELLA
                                                      scrive li' il JavaScript nascosto nei moduli Python,
                                                      perche' lo legga anche CodeQL (codeql.yml)

⛔ IL TESTO DELLA CASELLA NON SI RICOPIA: si cerca in `piano.py` per contenuto e deve comparire
   UNA volta sola; se sparisce o si sdoppia, l'esame si ferma.

COME MISURA. Voce 313 di RIPRENDI_QUI.md: semgrep girava con le sole regole Python e senza `deploy/`,
CodeQL solo su Python, quindi il codice che gira nel browser di ospiti, host e fondatore non lo leggeva
nessuno. Il JavaScript sta in tre posti, e si leggono tutti e tre:
  1. i file `.js` di `deploy/`;
  2. le pagine `.html` di `deploy/`: i blocchi <script> e quello scritto negli attributi (onclick=...);
  3. le pagine che i moduli Python scrivono da soli (voucher, questura, recensione, accesso).
Ogni pezzo diventa un file .js con gli STESSI numeri di riga del suo originale, e lo legge semgrep con le
regole di REGOLE. Zero rilievi non spiegati, zero file non guardati, zero spiegazioni rimaste senza il
loro rilievo.

UN RILIEVO SI CURA O SI SPIEGA. Le spiegazioni stanno in SPIEGATI, una per rilievo, legate all'impronta
della riga: se la riga cambia, la spiegazione cade e qualcuno la deve rileggere.

⛔ PERCHE' CHI BLOCCA E' SEMGREP e non solo CodeQL: CodeQL su GitHub e' gratis finche' il progetto e'
   pubblico, e il fondatore ha deciso di renderlo privato dopo i primi 10 host. I due non vedono le stesse
   cose (misurato il 30/12/2026: sei punti li vedeva solo CodeQL, undici solo semgrep): si tengono tutti e due.

⛔ D18: precondizioni che fermano il giro, autoprova nelle due direzioni su pagine costruite apposta,
   NON_GUARDA stampato a ogni giro, e la guardia `TestLEsameDelJavaScriptNonPuoBARARE` in test_pipeline_ci.py.
"""
import ast
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import tempfile

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
for _p in (RADICE, QUI):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from cricchetto_statico import (AttrezzoAssente, NonHaGuardatoTutto, TETTO_BYTE_SEMGREP,  # noqa: E402
                                TIMEOUT_REGOLA_SEMGREP, _esegui, _pretendi_tutto_guardato)
from esame_mypy import passo_ci_bloccante  # noqa: E402
from piano import BLOCCHI  # noqa: E402
import scheda  # noqa: E402

BLOCCO_SICUREZZA = 3
SEGNALE = "il JavaScript delle pagine lo legge a ogni richiesta di unione"
COMANDO = "python collaudi/esame_javascript.py --scrivi"
CI = os.path.join(RADICE, ".github", "workflows", "ci.yml")
PASSO_CI = "python collaudi/esame_javascript.py"
PAGINE = "deploy"
REGOLE = ("p/javascript", "p/security-audit", "p/xss")

# (file, regola, impronta della riga): perche' quel rilievo non e' un pericolo. Se la riga cambia, l'impronta
# cambia e il rilievo torna da leggere: e' voluto.
_PREZZI = ("deploy/index.html", "raw-html-concat")      # il riquadro dei prezzi della home, tutto in `apri(slug)`
_PAROLE = "ci entrano solo parole del nostro dizionario, `t()` e `mt()`, che nessun host e nessun ospite scrive"
_CIFRE = ("importi passati da `BV.money`, che li rende numeri con `toFixed`, e il simbolo della valuta "
          "dell'annuncio, che `fase57_vetrina` accetta solo di tre lettere")
SPIEGATI = {
    _PREZZI + ("5e25a9811d7d",): "riga del buono: " + _PAROLE + "; " + _CIFRE,
    _PREZZI + ("5b5722c0f0b4",): "riga della tassa di soggiorno: " + _PAROLE + "; " + _CIFRE,
    _PREZZI + ("51c9d27e69c5",): "riga del totale: " + _PAROLE + "; " + _CIFRE,
    _PREZZI + ("6cfdf40a05a1",): "cambio indicativo: " + _PAROLE + "; la valuta e' quella chiesta dalla pagina, "
                                 "presa dalla tabella chiusa di `valutaOspite()` e rimandata uguale dal server",
    _PREZZI + ("43b80f7c291c",): "avviso «il buono qui non vale»: " + _PAROLE,
    _PREZZI + ("c3e87c9128b8",): "riquadro «paga in struttura»: i testi passano da `esc()`; " + _CIFRE,
    _PREZZI + ("667e20698814",): "sconto non rimborsabile: " + _PAROLE + "; " + _CIFRE,
    _PREZZI + ("e6dd707410e3",): "sconto soggiorno lungo: " + _PAROLE + "; " + _CIFRE,
    _PREZZI + ("b1ba09743251",): "dividi con gli amici: " + _PAROLE + "; i numeri da uno a dieci sono scritti li'",
    _PREZZI + ("988a67d57bdb",): "riquadro vuoto del conto alla rovescia: e' testo fisso, non ci entra nessun valore",
    _PREZZI + ("4d1d2033ad7e",): "pulsante «mandami il preventivo»: " + _PAROLE,
}

NON_GUARDA = (
    "semgrep legge un file alla volta: un dato che passa da `app.js` a una pagina non lo segue. Quella "
    "strada la guarda CodeQL (`.github/workflows/codeql.yml`), che pero' non sta nel gate",
    "nelle pagine scritte dai moduli Python ogni valore calcolato diventa uno 0: si legge il JavaScript "
    "fisso, non che cosa il server ci mette dentro (quello lo guardano le prove del server)",
    "`app.py` (il vecchio sito, spento) e gli attrezzi di `collaudi/`: non girano nel browser di nessuno",
    "le regole si scaricano a ogni giro: una regola nuova puo' vedere una cosa vecchia. E' un segnale "
    "vero, si legge e si cura o si spiega",
    "non dimostra che le pagine sono sicure: dimostra che le regole di questi pacchetti non hanno "
    "trovato altro",
)

_PEZZI = re.compile(
    r"<!--.*?-->"
    r"|<script\b(?P<opzioni>[^>]*)>(?P<corpo>.*?)(?:</script\s*>|\Z)"
    r"|<[a-z][a-z0-9-]*\b(?P<tag>(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)>", re.S | re.I)
_ATTRIBUTI = re.compile(
    r"\son[a-z]+\s*=\s*(?:\"(?P<a>[^\"]*)\"|'(?P<b>[^']*)')"
    r"|\s(?:href|src|action|formaction)\s*=\s*(?:\"\s*javascript:(?P<c>[^\"]*)\"|'\s*javascript:(?P<d>[^']*)')",
    re.I)
_PORTA_JAVASCRIPT = re.compile(
    r"<script\b|<[a-z][^<>]*\son[a-z]+\s*=\s*[\"']|=\s*[\"']\s*javascript:", re.I)
_FORMATO = re.compile(r"%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdrfxi]")
_BUCO = "0"


def testo_casella():
    """Il testo della casella DAL PIANO, cercato per contenuto e preteso UNICO."""
    condizioni = BLOCCHI[BLOCCO_SICUREZZA - 1]["finito_quando"]
    trovate = [" ".join(str(c).split()) for c in condizioni if SEGNALE in " ".join(str(c).split())]
    if len(trovate) != 1:
        raise ValueError("nel blocco %d le caselle che nominano %r sono %d, non 1: il piano e' "
                         "cambiato e questo esame non sa piu' a cosa punta"
                         % (BLOCCO_SICUREZZA, SEGNALE, len(trovate)))
    return trovate[0]


# ---------------------------------------------------------------------------
#  DOVE STA IL JAVASCRIPT
# ---------------------------------------------------------------------------
def javascript_di_pagina(pagina):
    """(testo .js con gli stessi numeri di riga della pagina, quanti pezzi)."""
    pagina = pagina.replace("\r\n", "\n")
    fuori, emesse, quanti = [], 0, 0

    def aggiungi(inizio, codice):
        nonlocal emesse, quanti
        mancano = pagina.count("\n", 0, inizio) - emesse
        while mancano < 0 and codice[:1] == "\n":        # un a capo messo qui sotto: si riassorbe
            codice, mancano = codice[1:], mancano + 1
        pezzo = ("\n" * mancano + codice
                 + ("\n;" if "//" in codice.rsplit("\n", 1)[-1] else ";"))
        fuori.append(pezzo)
        emesse += pezzo.count("\n")
        quanti += 1

    for m in _PEZZI.finditer(pagina):
        if m.group("corpo") is not None:
            if m.group("corpo").strip() and "ld+json" not in m.group("opzioni"):
                aggiungi(m.start("corpo"), m.group("corpo"))
        elif m.group("tag"):
            for a in _ATTRIBUTI.finditer(m.group("tag")):
                codice = html.unescape(next(g for g in a.groups() if g is not None))
                aggiungi(m.start("tag") + a.start() + 1,
                         "(function(event){%s%s})()" % (codice, "\n" if "//" in codice else ""))
    return "".join(fuori), quanti


def _stringa(n, nomi):
    """La stringa che quel pezzo di sorgente produce, coi valori calcolati a _BUCO; None se non lo e'."""
    if isinstance(n, ast.Constant):
        return n.value if isinstance(n.value, str) else None
    if isinstance(n, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else _BUCO for v in n.values)
    if isinstance(n, ast.Name):
        return nomi.get(n.id)
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        a, b = _stringa(n.left, nomi), _stringa(n.right, nomi)
        if a is None and b is None:
            return None
        return (_BUCO if a is None else a) + (_BUCO if b is None else b)
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod):
        a = _stringa(n.left, nomi)
        return None if a is None else _FORMATO.sub(_BUCO, a).replace("%%", "%")
    if isinstance(n, ast.IfExp):
        return _stringa(n.body, nomi)
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr in ("replace", "strip", "format")):
        return _stringa(n.func.value, nomi)
    return None


def pagine_del_modulo(sorgente):
    """[(riga, pagina)] delle stringhe di un modulo Python che portano JavaScript. Non lo esegue."""
    albero = ast.parse(sorgente)
    gia, nomi = set(), {}
    for n in ast.walk(albero):
        corpo = getattr(n, "body", None)
        if (isinstance(corpo, list) and corpo and isinstance(corpo[0], ast.Expr)
                and isinstance(corpo[0].value, ast.Constant)):
            gia.add(id(corpo[0].value))                  # la spiegazione in testa: non e' una pagina
    for n in albero.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            t = _stringa(n.value, nomi)
            if t is not None:
                nomi[n.targets[0].id] = t
    fuori = []
    for n in ast.walk(albero):                           # in ampiezza: la stringa intera prima dei pezzi
        if id(n) in gia or not isinstance(n, ast.expr) or isinstance(n, ast.Name):
            continue
        t = _stringa(n, nomi)
        if t is None:
            continue
        gia.update(id(figlio) for figlio in ast.walk(n))
        if _PORTA_JAVASCRIPT.search(t):
            fuori.append((n.lineno, t))
    return fuori


def _leggi(percorso):
    with io.open(percorso, encoding="utf-8", newline="") as f:
        return f.read()


def raccogli(radice=RADICE, solo_moduli=False):
    """[(origine, testo .js, quanti pezzi)] di tutto il JavaScript del prodotto."""
    fuori = []
    for cartella, _sotto, nomi in ([] if solo_moduli else sorted(os.walk(os.path.join(radice, PAGINE)))):
        for nome in sorted(nomi):
            percorso = os.path.join(cartella, nome)
            origine = os.path.relpath(percorso, radice).replace(os.sep, "/")
            if nome.endswith((".js", ".mjs")):
                fuori.append((origine, _leggi(percorso).replace("\r\n", "\n"), 1))
            elif nome.endswith((".html", ".htm", ".svg")):
                testo, quanti = javascript_di_pagina(_leggi(percorso))
                if quanti:
                    fuori.append((origine, testo, quanti))
    for nome in sorted(os.listdir(radice)):
        if (nome.startswith("fase") and nome.endswith(".py")) or nome == "main_casavip.py":
            for riga, pagina in pagine_del_modulo(_leggi(os.path.join(radice, nome))):
                testo, quanti = javascript_di_pagina(pagina)
                if quanti:
                    fuori.append((nome, "\n" * (riga - 1) + testo, quanti))
    return fuori


def scrivi_in(cartella, pezzi):
    """{nome del .js: (origine, testo)}. Un file per pezzo, col nome che dice da dove viene."""
    mappa = {}
    for i, (origine, testo, _quanti) in enumerate(pezzi):
        nome = "%03d_%s.js" % (i, re.sub(r"[^A-Za-z0-9]+", "_", origine))
        with io.open(os.path.join(cartella, nome), "w", encoding="utf-8", newline="\n") as f:
            f.write(testo)
        mappa[nome] = (origine, testo)
    return mappa


# ---------------------------------------------------------------------------
#  CHI LO LEGGE
# ---------------------------------------------------------------------------
def rilievi(pezzi):
    """[(origine, riga, regola, impronta, messaggio)] di semgrep. Solleva se qualcosa non l'ha guardato."""
    exe = shutil.which("semgrep")
    if not exe:
        raise AttrezzoAssente("semgrep non e' nel PATH")
    lavoro = tempfile.mkdtemp(prefix="esame_javascript_")
    try:
        cartella = os.path.join(lavoro, "pagine")
        os.makedirs(cartella)
        mappa = scrivi_in(cartella, pezzi)
        esito = os.path.join(lavoro, "esito.json")
        comando = [exe, "scan"]
        for r in REGOLE:
            comando += ["--config", r]
        comando += ["--timeout", TIMEOUT_REGOLA_SEMGREP, "--max-target-bytes", TETTO_BYTE_SEMGREP,
                    "--jobs", "2", "--no-git-ignore", "--json", "--quiet", "--metrics", "off",
                    "--output", esito, cartella]
        rc, fuori, errori = _esegui(comando)
        if not os.path.isfile(esito):
            raise AttrezzoAssente("semgrep rc=%s %s" % (rc, (errori or fuori)[:400]))
        with io.open(esito, encoding="utf-8", errors="replace") as f:
            dati = json.load(f)
    finally:
        shutil.rmtree(lavoro, ignore_errors=True)
    aperti = {os.path.basename(p) for p in dati.get("paths", {}).get("scanned", [])}
    _pretendi_tutto_guardato(
        ["%s: %s" % (mappa.get(os.path.basename(str(e.get("path"))), (e.get("path"),))[0],
                     e.get("message") or e.get("type"))
         for e in dati.get("errors", []) if "IncompatibleRule" not in str(e.get("type"))]
        + ["%s: mai aperto" % origine for nome, (origine, _t) in mappa.items() if nome not in aperti])
    voci = []
    for v in dati.get("results", []):
        origine, testo = mappa[os.path.basename(v["path"])]
        inizio, fine = v["start"]["line"], v["end"]["line"]
        righe = "\n".join(r.strip() for r in testo.split("\n")[inizio - 1:fine])
        voci.append((origine, inizio, v["check_id"].split(".")[-1],
                     hashlib.sha256(righe.encode("utf-8")).hexdigest()[:12],
                     " ".join(str(v.get("extra", {}).get("message", "")).split())[:120]))
    return sorted(voci)


def da_leggere(voci, spiegati=None):
    """(rilievi senza spiegazione, spiegazioni senza rilievo)."""
    spiegati = SPIEGATI if spiegati is None else spiegati
    viste = {(origine, regola, impronta) for origine, _r, regola, impronta, _m in voci}
    return ([v for v in voci if not str(spiegati.get((v[0], v[2], v[3]), "")).strip()],
            sorted(set(spiegati) - viste))


# ---------------------------------------------------------------------------
#  IL METRO SI PROVA DA SOLO
# ---------------------------------------------------------------------------
_GUASTI = {
    "deploy/blocco.html": "<p>a</p>\n<script>\neval(location.hash);\n</script>\n",
    "deploy/attributo.html": "<p>a</p>\n<button onclick=\"eval(location.hash)\">a</button>\n",
    "deploy/file.js": "\neval(location.hash);\n",
    "fase00_prova.py": "PAGINA = '''<p>a</p>\n<script>eval(location.hash + '%s');</script>''' % 1\n",
}
_ILLEGGIBILE = {"deploy/rotta.html": "<script>\nfunction ( { ]\n</script>\n"}


def _su_misura(file):
    """I rilievi su un prodotto finto fatto di quei soli file."""
    radice = tempfile.mkdtemp(prefix="esame_javascript_prova_")
    try:
        os.makedirs(os.path.join(radice, PAGINE))
        for nome, testo in file.items():
            with io.open(os.path.join(radice, *nome.split("/")), "w", encoding="utf-8", newline="\n") as f:
                f.write(testo)
        return rilievi(raccogli(radice))
    finally:
        shutil.rmtree(radice, ignore_errors=True)


def autoprova():
    """(grida su tutti e quattro i posti e sulla riga giusta, tace sulle stesse pagine curate, non
    scambia per pulita una pagina che semgrep non sa leggere)."""
    visti = {(v[0], v[1]) for v in _su_misura(_GUASTI)}
    grida = visti == {("deploy/blocco.html", 3), ("deploy/attributo.html", 2), ("deploy/file.js", 2),
                      ("fase00_prova.py", 2)}
    tace = _su_misura({n: t.replace("eval(", "String(") for n, t in _GUASTI.items()}) == []
    try:
        _su_misura(_ILLEGGIBILE)
        cieco = False
    except NonHaGuardatoTutto:
        cieco = True
    return grida, tace, cieco


def precondizioni():
    """[(nome, ok, dettaglio)]. Un metro storto va scoperto dal metro (D18 punto 1)."""
    righe = []
    try:
        testo_casella()
        righe.append(("la casella si legge dal piano, una volta sola", True, SEGNALE))
    except Exception as e:
        righe.append(("la casella si legge dal piano, una volta sola", False, str(e)))
    try:
        origini = {p[0] for p in raccogli()}
        mancano = sorted({"deploy/app.js", "deploy/index.html", "deploy/host.html", "deploy/admin.html",
                          "fase83_server.py"} - origini)
        righe.append(("il JavaScript si trova in tutti e tre i posti", not mancano,
                      "mancano: %s" % mancano if mancano else "%d file" % len(origini)))
    except Exception as e:
        righe.append(("il JavaScript si trova in tutti e tre i posti", False, repr(e)[:200]))
    try:
        with io.open(CI, encoding="utf-8") as f:
            ok, dettaglio = passo_ci_bloccante(f.read(), PASSO_CI)
    except Exception as e:
        ok, dettaglio = False, str(e)
    righe.append(("in CI il controllo BLOCCA", ok, dettaglio))
    return righe


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--estrai-moduli"]:
        if len(argv) != 2:
            print("uso: --estrai-moduli CARTELLA (nuova)")
            return 2
        os.makedirs(argv[1])
        mappa = scrivi_in(argv[1], raccogli(solo_moduli=True))
        for nome, (origine, _t) in sorted(mappa.items()):
            print("  %s <- %s" % (nome, origine))
        print("scritti %d file" % len(mappa))
        return 0 if mappa else 1
    righe = precondizioni()
    print("=" * 86)
    print("🌐 ESAME JAVASCRIPT — «il codice delle pagine lo legge un analizzatore, e la CI blocca» (blocco 3)")
    print("=" * 86)
    for nome, ok, dettaglio in righe:
        print("  %-6s %s  %s" % ("OK" if ok else "ROSSO", nome, dettaglio))
    if not all(ok for nome, ok, _ in righe if nome != "in CI il controllo BLOCCA"):
        print("VERDETTO: ⛔ NON ESEGUIBILE — le precondizioni non reggono (S7): niente scritture, niente numeri")
        return 2
    try:
        grida, tace, cieco = autoprova()
        print("  %-6s il metro si prova da solo  grida col guasto=%s · tace a macchina sana=%s · una pagina "
              "illeggibile lo ferma=%s" % ("OK" if (grida and tace and cieco) else "ROSSO", grida, tace, cieco))
        if "--autoprova" in argv:
            return 0 if (grida and tace and cieco) else 1
        if not (grida and tace and cieco):
            print("VERDETTO: ⛔ NON ESEGUIBILE — l'autoprova non regge: niente scritture, niente numeri")
            return 2
        pezzi = raccogli()
        voci = rilievi(pezzi)
    except (AttrezzoAssente, NonHaGuardatoTutto) as e:
        print("VERDETTO: ⛔ NON ESEGUIBILE — %s: %s" % (type(e).__name__, str(e)[:600]))
        return 2
    nuovi, orfane = da_leggere(voci)
    ci_ok, ci_dettaglio = [(ok, d) for n, ok, d in righe if n == "in CI il controllo BLOCCA"][0]
    denominatore = sum(p[2] for p in pezzi)
    for origine, riga, regola, impronta, messaggio in nuovi:
        print("  DA LEGGERE %s:%d  %s  %s  %s" % (origine, riga, regola, impronta, messaggio))
    for chiave in orfane:
        print("  SPIEGAZIONE SENZA RILIEVO (la riga e' cambiata, si toglie o si rilegge): %s %s %s" % chiave)
    motivo = "; ".join(x for x in (
        "%d rilievi da leggere" % len(nuovi) if nuovi else "",
        "%d spiegazioni senza rilievo" % len(orfane) if orfane else "",
        "" if ci_ok else "in CI il controllo NON blocca: %s" % ci_dettaglio) if x)
    esito = not motivo
    print("  casella %s  (denominatore %d pezzi di JavaScript in %d file, %d rilievi spiegati)%s"
          % ("☑" if esito else "☐", denominatore, len({p[0] for p in pezzi}), len(voci) - len(nuovi),
             ("\n     perche': %s" % motivo) if motivo else ""))
    print("  ⛔ COSA NON GUARDA:")
    for r in NON_GUARDA:
        print("     · %s" % r)
    if "--scrivi" in argv:
        scheda.registra(testo_casella(), esito=esito, denominatore=denominatore,
                        comando=COMANDO, ordine=BLOCCO_SICUREZZA, motivo=motivo or None)
        print("  🗂️  casella scritta%s" % ("" if esito else " (falsa, col motivo)"))
    print("VERDETTO: %s — %d rilievi da leggere, CI %s"
          % ("✅" if esito else "⛔", len(nuovi), "bloccante" if ci_ok else "NON bloccante"))
    return 0 if esito else 1


if __name__ == "__main__":
    sys.exit(main())
