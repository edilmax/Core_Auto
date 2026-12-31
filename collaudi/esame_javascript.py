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
  2. le pagine di `deploy/`: i blocchi <script>, gli attributi (onclick=...), gli indirizzi `javascript:`;
  3. le pagine che i moduli Python scrivono da soli (voucher, questura, recensione, accesso): il modulo non si
     esegue, si leggono le sue stringhe in tutte le varianti che puo' comporre.
Ogni pezzo diventa un file .js con gli STESSI numeri di riga del suo originale, e lo legge semgrep con le
regole di REGOLE. Zero rilievi non spiegati, zero file non guardati, zero spiegazioni rimaste senza il
loro rilievo.

⛔ CIO' CHE NON SI SA LEGGERE FERMA L'ESAME, non passa muto: uno script mai chiuso, preso da un altro sito, o
   composto con un valore che non sta in BUCHI_DICHIARATI. E un `nosemgrep` scritto nella pagina non conta.

UN RILIEVO SI CURA O SI SPIEGA. Le spiegazioni stanno in SPIEGATI, una per rilievo, legate all'impronta
della riga: se la riga cambia, o se la stessa riga compare due volte, la spiegazione cade e si rilegge.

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
import string
import sys
import tempfile
import urllib.parse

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
    "nelle pagine scritte dai moduli Python un valore di BUCHI_DICHIARATI diventa uno 0: che non porti codice "
    "lo dice chi l'ha dichiarato, non una macchina. E un valore calcolato che finisce nella pagina FUORI da "
    "uno script, o che fa da nome di un tag, qui non si guarda: lo guardano le prove del server",
    "un tag spezzato subito dopo il «<» (`'<'` in una stringa, `'b onclick=...'` in due altre): un «<» da solo e' "
    "anche un segno di minore, e non ferma l'esame",
    "chi nasconde del codice APPOSTA: le forme storte che conosciamo fermano l'esame, un'altra che nessuno ha "
    "ancora pensato no. Serve contro gli sbagli di chi scrive le pagine, e chi scrive le pagine siamo noi",
    "cinque strade che oggi il prodotto non usa: un `.js` mandato da un modulo Python, un'immagine svg scritta in "
    "base64, uno script a entita' dentro un `.svg`, «javascript:» preso da una tabella o da una funzione, un evento "
    "che non sta nell'elenco dei nomi (e' quello di Chromium: Firefox e Safari ne hanno gia' di loro, come "
    "`ongesturestart`, e i browser ne aggiungeranno)",
    "la pagina di un altro sito aperta dentro la nostra (`object`, `iframe`) e lo script altrui solo precaricato: "
    "quel codice non gira nella nostra pagina. Oggi non ce n'e'",
    "una spiegazione e' legata al file, alla regola e al testo della sua riga, non al posto ne' a cio' che la riga "
    "chiama: se cambia `t()` o `esc()`, o se la riga si sposta in un altro punto dello stesso file, l'impronta "
    "resta uguale (copiata due volte invece torna da leggere). Da dove arrivano i valori lo segue CodeQL",
    "se un pacchetto di regole arriva vuoto e gli altri no, il giro non se ne accorge da solo: lo dicono "
    "l'autoprova e le spiegazioni rimaste senza rilievo, per le regole che toccano",
    "`app.py` (il vecchio sito, spento) e gli attrezzi di `collaudi/`: non girano nel browser di nessuno",
    "le regole si scaricano a ogni giro: una regola nuova puo' vedere una cosa vecchia. E' un segnale "
    "vero, si legge e si cura o si spiega",
    "non dimostra che le pagine sono sicure: dimostra che le regole di questi pacchetti non hanno "
    "trovato altro",
)

# (file, espressione): perche' quel valore, che il server calcola e scrive DENTRO uno script, non puo' portare
# codice. Un valore che non sta qui ferma l'esame: e' cosi' che non passa muto cio' che non si sa leggere.
_DAL_DIZIONARIO = ("`json.dumps` di parole del nostro dizionario (`ETICHETTE_UI`), nessuna con «<», e della lingua "
                   "scelta fra quelle che parliamo: niente che scrivano un host o un ospite")
BUCHI_DICHIARATI = {
    ("fase83_server.py", "_js_txt"): _DAL_DIZIONARIO,
    ("fase83_server.py", "_cats"): _DAL_DIZIONARIO,
    ("fase83_server.py", "cats"): _DAL_DIZIONARIO,
    ("fase83_server.py", "_txt"): _DAL_DIZIONARIO + "; piu' il gettone firmato della recensione, che e' base64",
    ("fase83_server.py", "txt"): _DAL_DIZIONARIO + "; piu' il gettone firmato della recensione, che e' base64",
    ("fase83_server.py", "_dsha"): "impronta sha256 del contratto: solo cifre esadecimali, la calcola fase163",
    ("fase83_server.py", "_cver"): "versione del contratto: costante scritta in fase163, nessuno la manda da fuori",
    ("fase83_server.py", "_clang"): "lingua del contratto servito: `lingua_contratto_servita` la sceglie dalla sua "
                                    "tabella chiusa, qualunque cosa arrivi dall'indirizzo",
    ("fase83_server.py", "_pin_esposto"): "la riga del PIN che si TOGLIE da un voucher non pagato: due costanti e le "
                                          "cifre del PIN calcolate dalla firma, non sta dentro nessuno script",
    ("fase83_server.py", "riga_pin_voucher('\U0001F512')"): "la stessa riga col lucchetto al posto del PIN: testo fisso",
    ("fase205_segnalazioni.py", "txt"): "`json.dumps` di tre frasi fisse di TESTI e della lingua, con «</» gia' reso "
                                        "innocuo: niente che scriva chi segnala",
}

_ESTENSIONI_JS = (".js", ".mjs", ".cjs")
# Un pezzo di pagina. Qui NON si imita il browser fino in fondo: si legge di piu' (anche nei commenti) e
# quello che non si sa leggere FERMA l'esame. Muto non resta niente.
_SCRIPT = re.compile(r"<script(?=[\s/>])(?P<opzioni>[^>]*)>(?P<corpo>.*?)</script(?=[\s/>])[^>]*>", re.S | re.I)
_SCRIPT_CHE_NON_FINISCE = re.compile(r"<!--.*<script[\s/>]", re.S | re.I)      # il browser salta il primo </script>
_ATTRIBUTO = re.compile(r"[\s/]*([\w:-]+)(?:\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?")
_EVENTO = r"on(?!(?:e|ce|ly)\s*=)[a-z]+\s*=\s*"          # onclick= e i suoi fratelli; one=, once=, only= sono parole
_MANICO = re.compile("(?:\\A|(?<=[\\s\"'/\ue001]))" + _EVENTO, re.I)
# Nel JavaScript invece l'elenco dei nomi e' chiuso (Chromium, piu' i vecchi di Safari): li' `online` e `onere`
# sono parole. Nelle pagine resta aperto: un `on...=` in piu' si legge e basta.
_NOMI_DI_EVENTO = "(?:" + "|".join("""
    abort afterprint animationcancel animationend animationiteration animationstart appinstalled auxclick beforecopy
    beforecut beforeinput beforeinstallprompt beforematch beforepaste beforeprint beforetoggle beforeunload
    beforexrselect begin blur bounce cancel canplay canplaythrough change click close command
    contentvisibilityautostatechange contextlost contextmenu contextrestored copy cuechange cut dblclick drag dragend
    dragenter dragleave dragover dragstart drop durationchange emptied encrypted end ended enterpictureinpicture error
    finish focus focusin focusout formdata freeze fullscreenchange fullscreenerror gotpointercapture hashchange input
    invalid keydown keypress keyup languagechange leavepictureinpicture load loadeddata loadedmetadata loadstart
    lostpointercapture message messageerror mousedown mouseenter mouseleave mousemove mouseout mouseover mouseup
    mousewheel offline online pagehide pagereveal pageshow pageswap paste pause play playing pointercancel pointerdown
    pointerenter pointerleave pointerlockchange pointerlockerror pointermove pointerout pointerover pointerrawupdate
    pointerup popstate prerenderingchange progress ratechange readystatechange rejectionhandled repeat reset resize
    resume scroll scrollend scrollsnapchange scrollsnapchanging search securitypolicyviolation seeked seeking select
    selectionchange selectstart show slotchange stalled start storage submit suspend timeupdate toggle touchcancel
    touchend touchmove touchstart transitioncancel transitionend transitionrun transitionstart unhandledrejection unload
    visibilitychange volumechange waiting waitingforkey webkitanimationend webkitanimationiteration webkitanimationstart
    webkitfullscreenchange webkitfullscreenerror webkittransitionend wheel zoom""".split()) + ")"
_EVENTO_JS = "on" + _NOMI_DI_EVENTO + r"\s*=(?![=>])"
_VALORE = re.compile(r"\"(?P<a>[^\"]*)\"|'(?P<b>[^']*)'|(?P<c>[^\s\"'>][^\s>]*)")
_NON_SI_LEGGE = re.compile(
    r"</?script|\ssrcdoc\s*=|<base\b"
    "|[\\s\"'/\ue001]on[a-z]*\ue000[^\\s=<>]*\\s*="                 # mezzo nome dell'attributo e' calcolato
    "|<[^<>]*[\\s\"'/\ue001]\ue000\\d+\ue001\\s*="                 # lo e' tutto il nome
    r"|\A" + _NOMI_DI_EVENTO + r"\s*=\s*[\"']", re.I)               # la seconda meta' di `<b on` + `click="..."`
# `<b on` in una stringa e `click="..."` in un'altra: nessuna delle due, da sola, e' codice. Insieme si'.
_FINISCE_DENTRO_UN_TAG = re.compile("<[a-z\ue000](?:[^<>\"']|\"[^\"]*\"|'[^']*')*(?:\"[^\"]*|'[^']*)?\\Z", re.I)
_PAGINA_IN_UN_INDIRIZZO = re.compile(r"data:(?:text/html|application/xhtml|[a-z/+-]*(?:java|ecma)script)", re.I)
_SERVITO_COME_SCRIPT = re.compile(r"(?:text|application)/(?:x-)?(?:java|ecma)script", re.I)
_DOPO = r"(?:[\s\"'`/}]|\\[nrtf])"                                # cio' che puo' stare prima di un attributo
_LEAFLET = r"\s*'script'\);\s*js\.src='https://unpkg\.com/leaflet@[\d.]+/dist/leaflet\.js';"     # la mappa: l'unico
# Le forme con cui un JavaScript scrive altro JavaScript, e che il prodotto NON usa. Non si inseguono: fermano, e chi
# ne ha bisogno la scrive in una forma che si legge. «onerror=...» coi tre puntini e' un commento che ne parla.
_JS_CHE_NON_SI_LEGGE = tuple((che_cosa, re.compile(forma, re.I)) for che_cosa, forma in (
    ("un attributo `on...=` senza virgolette",
     r"(?<!const)(?<!let)(?<!var)" + _DOPO + _EVENTO_JS + r"(?!\s*\\?[\"'])(?!\s*\.\.\.)"),
    ("un attributo col nome calcolato", r"[\s\"'`/}]on[a-z]*\$\{|(?:\}|\+\s*[\"'`])\s*=\s*\\?[\"']"),
    ("un tag spezzato fra due stringhe",
     r"<[a-z][^<>\n]*[\s\"'/}]on[a-z]*[\"'`]\s*[+;,)]|[\"'`]" + _NOMI_DI_EVENTO + r"\s*=\s*\\?[\"']"),
    ("un attributo messo con `setAttribute` che non so quale sia, o che e' un evento",
     r"\bsetAttribute(?!\s*\(\s*[\"'`](?!on)[a-z][a-z0-9-]*[\"'`]\s*,)"),
    ("una pagina o uno script dentro una stringa",
     r"\bdocument\s*\.\s*write|<\\?/?script|\bsrcdoc\b|" + _PAGINA_IN_UN_INDIRIZZO.pattern),
    ("uno script creato, o un elemento che non so quale sia",
     r"\bcreateElement(?:NS)?\s*\((?!" + _LEAFLET + r")"
     r"(?!\s*(?:[\"'`][^\"'`]*[\"'`]\s*,\s*)?[\"'`](?!script\b)[a-z0-9:-]+[\"'`]\s*\))"),
    ("un indirizzo «javascript:»", r"(?:java|[\"'`;]\w{0,9})script:(?!»)"),
    ("codice preso da una stringa o da un altro sito",
     r"\bset(?:Timeout|Interval)\s*\(\s*[\"'`]|\bnew\s+(?:Function|(?:Shared)?Worker)\b|"
     r"\bimport(?:Scripts)?\b[^;\n]{0,200}[\"'`](?:[a-z]+:)?//"),
))
_EVENTO_SCRITTO = re.compile(r"(?:(?<=[\s\"'`/}])|(?<=\\[nrtf]))" + _EVENTO_JS + r"\s*\\?(?P<q>[\"'])", re.I)
_FORMATO = re.compile(r"%(?:\((?P<nome>[^)]*)\))?[-#0 +]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[hlL]?[diouxXeEfFgGcrsa%]")
_BUCO = re.compile("\ue000(\\d+)\ue001")                                     # un valore calcolato, col suo numero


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
def _attributi(opzioni):
    """{nome: valore} dell'apertura di uno script (vale il primo, come nel browser); None se non si legge tutta."""
    fuori, i = {}, 0
    while opzioni[i:].strip(" \t\r\n\f/"):
        m = _ATTRIBUTO.match(opzioni, i)
        if not m:
            return None
        valore = m.group(2) or ""
        fuori.setdefault(m.group(1).lower(), html.unescape(valore.strip(valore[:1]) if valore[:1] in "\"'" else valore))
        i = m.end()
    return fuori


def _manico(codice):
    return "(function(event){%s%s})()" % (codice, "\n" if "//" in codice else "")


def pezzi_di_pagina(pagina, nostri=()):
    """[(posizione, codice)] di cio' che il browser esegue in una pagina. `nostri` = i .js che serviamo.
    Solleva NonHaGuardatoTutto se la pagina esegue qualcosa che qui non si sa leggere."""
    if "<" not in pagina and "=" not in pagina:
        return []
    fuori, resto, fine = [], [], 0
    for m in _SCRIPT.finditer(pagina):
        attributi, corpo = _attributi(m.group("opzioni")), m.group("corpo")
        if attributi is None or _SCRIPT_CHE_NON_FINISCE.search(corpo):
            raise NonHaGuardatoTutto("uno script scritto in un modo che non so leggere: %r" % m.group()[:120])
        for nome in ("src", "href", "xlink:href"):
            if nome in attributi and re.sub(r"\A/|\?.*\Z", "", attributi[nome].strip(), flags=re.S) not in nostri:
                raise NonHaGuardatoTutto("uno script preso da un indirizzo che non e' un nostro file: %r"
                                         % attributi[nome][:120])
        tipo = attributi.get("type", "").strip().lower()
        if tipo == "importmap":
            raise NonHaGuardatoTutto("una tabella che cambia da dove si prendono gli script: %r" % m.group()[:120])
        if corpo.strip() and tipo != "application/ld+json":
            fuori.append((m.start("corpo"), corpo))
        resto += [pagina[fine:m.start()], re.sub(r"[^\n]", " ", m.group())]
        fine = m.end()
    resto = "".join(resto) + pagina[fine:]               # la pagina senza gli script, con le stesse posizioni
    piatto = re.sub(r"[\t\r\n]", "", html.unescape(resto))
    non_si_legge = _NON_SI_LEGGE.search(resto) or _PAGINA_IN_UN_INDIRIZZO.search(piatto)
    if non_si_legge:
        raise NonHaGuardatoTutto("una forma che il browser esegue e che non so leggere: %r"
                                 % non_si_legge.string[max(0, non_si_legge.start() - 40):][:120])
    for m in _MANICO.finditer(resto):
        v = _VALORE.match(resto, m.end())
        if not v:
            raise NonHaGuardatoTutto("un attributo mai chiuso: %r" % resto[m.start():][:120])
        fuori.append((m.start(), _manico(html.unescape(next(g for g in v.groups() if g is not None)))))
    monco = _FINISCE_DENTRO_UN_TAG.search(resto)
    if monco:
        raise NonHaGuardatoTutto("un tag aperto qui e finito in un'altra stringa: si scriva in un pezzo solo: %r"
                                 % monco.group()[-120:])
    indirizzi = 0
    for m in re.finditer(r"=\s*", resto):
        v = _VALORE.match(resto, m.end())
        v = v and re.sub(r"[\t\r\n]", "", html.unescape(next(g for g in v.groups() if g is not None)))
        eseguito = v and re.match(r"[\x00-\x20]*javascript:", v, re.I)
        if eseguito:
            indirizzi += 1
            fuori.append((m.start(), _manico(urllib.parse.unquote(v[eseguito.end():]))))
    if len(re.findall(r"javascript:", piatto, re.I)) != indirizzi:
        raise NonHaGuardatoTutto("un indirizzo «javascript:» in un posto che non so leggere")
    return sorted(fuori)


def pezzi_nelle_stringhe(codice):
    """[(posizione, codice)] degli attributi `on...=` che il JavaScript scrive nella pagina dentro una stringa:
    per semgrep sono testo, per il browser sono codice. I valori calcolati li' dentro diventano 0."""
    for che_cosa, forma in _JS_CHE_NON_SI_LEGGE:
        storta = forma.search(codice)
        if storta:
            raise NonHaGuardatoTutto("il JavaScript scrive codice in un modo che non so leggere, %s: %r"
                                     % (che_cosa, codice[max(0, storta.start() - 40):storta.end() + 40]))
    fuori = []
    for m in _EVENTO_SCRITTO.finditer(codice):
        fine = codice.find(m.group("q"), m.end())
        dentro = codice[m.end():fine].rstrip("\\") if fine >= 0 else None
        if dentro == "...":                              # un commento che ne parla
            continue
        scritto = _senza_calcoli(dentro) if dentro is not None else None
        if scritto is None:
            raise NonHaGuardatoTutto("un attributo scritto dal JavaScript che non so leggere: %r"
                                     % codice[m.start():][:120])
        fuori.append((m.start(), _manico(html.unescape(scritto))))
    return fuori


def _senza_calcoli(dentro):
    """`f(\\''+esc(x)+'\\',${i})` -> `f('0',0)`; None se non si capisce dove finisce un calcolo."""
    girati, fuori, i = "\\'" in dentro, [], 0            # apici girati: la stringa che lo scrive e' fra apici
    while i < len(dentro):
        apre = dentro.startswith("${", i)
        if apre or (girati and dentro[i] == "'"):
            fondo, j = 0, i + (2 if apre else 1)
            while j < len(dentro) and not (fondo == 0 and (
                    dentro[j] == "}" if apre else re.match(r"\+\s*'", dentro[j:]))):
                if dentro[j] in "'\"`":                  # una stringa dentro il calcolo: si salta intera
                    j = dentro.find(dentro[j], j + 1)
                    if j < 0:
                        return None
                fondo += {"(": 1, "{": 1, "[": 1, ")": -1, "}": -1, "]": -1}.get(dentro[j], 0)
                j += 1
            if j >= len(dentro):
                return None
            fuori.append("0")
            i = j + (1 if apre else re.match(r"\+\s*'", dentro[j:]).end())
        else:
            i += dentro[i] == "\\"
            fuori.append(dentro[i:i + 1])
            i += 1
    return "".join(fuori)


def in_righe(pezzi, pagina):
    """Un testo .js coi pezzi alle stesse righe che hanno nella pagina."""
    fuori, emesse = [], 0
    for inizio, codice in pezzi:
        mancano = pagina.count("\n", 0, inizio) - emesse
        while mancano < 0 and codice[:1] == "\n":        # un a capo messo qui sotto: si riassorbe
            codice, mancano = codice[1:], mancano + 1
        pezzo = ("\n" * mancano + codice + ("\n;" if "//" in codice.rsplit("\n", 1)[-1]
                                            else "" if codice.rstrip().endswith(";") else ";"))
        fuori.append(pezzo)
        emesse += pezzo.count("\n")
    return "".join(fuori)


class Modulo:
    """Le stringhe che un modulo Python compone, lette senza eseguirlo. Di ogni stringa si danno le VARIANTI:
    prima la strada principale, poi una per ogni altro ramo (`a if x else b`, `x or b`, un nome scritto piu'
    volte). Un valore calcolato resta un buco numerato: `self.buchi` dice quale espressione era."""

    _AMBITI = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    TROPPE = 2000

    def __init__(self, sorgente, dichiarato=lambda espressione: False):
        self.albero, self.dichiarato = ast.parse(sorgente), dichiarato
        self.buchi, self.usati, self.aperti = [], set(), []
        self.ambiti, self.legami = {}, {}                # nodo -> i suoi ambiti; (ambito, nome) -> i valori
        self.in_corso, self.gia_letti = {}, {}           # il nome che si sta componendo; i nomi gia' composti
        self.sparsi = {x for n in ast.walk(self.albero) if isinstance(n, (ast.Global, ast.Nonlocal)) for x in n.names}
        self._censisci()

    def _lega(self, ambiti, nome, valore, dove, in_coda=False):
        """Un valore di quel nome, nell'ordine in cui sta scritto; `in_coda`: con «+=» si aggiunge al precedente."""
        for a in (ambiti if nome in self.sparsi else ambiti[-1:]):
            elenco = self.legami.setdefault((id(a), nome), [])
            elenco.append((dove.lineno, dove.col_offset, len(elenco), valore, in_coda))
            elenco.sort(key=lambda x: x[:3])

    def _censisci(self):
        """Dove nasce ogni nome e con quale valore (None: calcolato, o arrivato da fuori)."""
        gia, coda = set(), [(self.albero, (self.albero,))]
        for n, ambiti in coda:                           # in ampiezza: chi assegna prima dei nomi assegnati
            self.ambiti[id(n)] = ambiti
            coppie = []
            if isinstance(n, ast.Assign):
                coppie = [(t, n.value) for t in n.targets]
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                coppie = [(n.target, n.value)]
            elif isinstance(n, ast.AugAssign) and isinstance(n.op, ast.Add) and isinstance(n.target, ast.Name):
                gia.add(id(n.target))
                self._lega(ambiti, n.target.id, n.value, n, in_coda=True)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    self._lega(ambiti, (a.asname or a.name).split(".")[0], None, n)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                self._lega(ambiti, n.name, None, n)
            for t, v in coppie:
                if (isinstance(t, (ast.Tuple, ast.List)) and isinstance(v, (ast.Tuple, ast.List))
                        and len(t.elts) == len(v.elts)
                        and not any(isinstance(x, ast.Starred) for x in t.elts + v.elts)):
                    coppie.extend(zip(t.elts, v.elts))
                elif isinstance(t, ast.Name):
                    gia.add(id(t))
                    self._lega(ambiti, t.id, v, t)
            if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load) and id(n) not in gia:
                self._lega(ambiti, n.id, None, n)
            if isinstance(n, self._AMBITI):
                if not isinstance(n, ast.Lambda):
                    self._lega(ambiti, n.name, None, n)
                ambiti = ambiti + (n,)
                if not isinstance(n, ast.ClassDef):
                    a = n.args
                    for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]:
                        if arg:
                            self._lega(ambiti, arg.arg, None, arg)
                    con_valore = (a.posonlyargs + a.args)[len(a.posonlyargs + a.args) - len(a.defaults):]
                    for arg, v in zip(con_valore + a.kwonlyargs, a.defaults + a.kw_defaults):
                        if v is not None:
                            self._lega(ambiti, arg.arg, v, arg)
            coda.extend((f, ambiti) for f in ast.iter_child_nodes(n))

    def _legame(self, n):
        """La chiave del nome `n` nell'ambito che lo definisce, o None se arriva da fuori."""
        ambiti = self.ambiti[id(n)]
        for a in reversed(ambiti):
            if isinstance(a, ast.ClassDef) and a is not ambiti[-1]:
                continue                                 # i nomi di una classe non li vedono i suoi metodi
            if (id(a), n.id) in self.legami:
                return (id(a), n.id)
        return None

    def _buco(self, n):
        if isinstance(n, ast.Constant):                  # un numero scritto li' non e' un valore calcolato
            return str(n.value)
        self.buchi.append(" ".join(ast.unparse(n).split()))
        return "\ue000%d\ue001" % (len(self.buchi) - 1)

    def _in_fila(self, parti):
        """Le varianti di piu' pezzi uno dietro l'altro: tutte le prime, poi un'altra strada alla volta."""
        prime = [p[0] for p in parti]
        fuori = ["".join(prime)] + ["".join(prime[:i] + [altra] + prime[i + 1:])
                                    for i, p in enumerate(parti) for altra in p[1:]]
        if len(fuori) > self.TROPPE:
            raise NonHaGuardatoTutto("una stringa con piu' di %d varianti" % self.TROPPE)
        return fuori

    def _o_buco(self, n):
        return self.varianti(n) or [self._buco(n)]

    def _non_segnato(self, n):
        """Le varianti di `n`, che pero' si rilegge anche da solo: chi lo riceve potrebbe non usarlo."""
        self.aperti.append(n)
        try:
            return self.varianti(n)
        finally:
            self.aperti.pop()

    def _a_parte(self, n):
        return self._non_segnato(n) or [self._buco(n)]

    def varianti(self, n):
        """Le stringhe che `n` puo' valere, o None se non e' una stringa che si sappia leggere. Quando torna
        None nessun pezzo di `n` e' segnato come letto: i pezzi si leggono da soli."""
        if isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)):
            self._segna(n)
            v = n.value if isinstance(n.value, str) else n.value.decode("utf-8", "replace")
            if "\ue000" in v:
                raise NonHaGuardatoTutto("una stringa usa il segno dei valori calcolati")
            return [v]
        if isinstance(n, ast.JoinedStr):
            self._segna(n)
            return self._in_fila([[""]] + [
                [self._buco(v)] if isinstance(v, ast.FormattedValue) and (v.conversion != -1 or v.format_spec)
                else self._o_buco(getattr(v, "value", v) if isinstance(v, ast.FormattedValue) else v)
                for v in n.values])
        if isinstance(n, ast.Name):
            return self._varianti_del_nome(n)
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            pezzi, somme, a = [], [], n                  # una fila lunga di «+» si srotola: niente ricorsione
            while isinstance(a, ast.BinOp) and isinstance(a.op, ast.Add):
                pezzi.append(a.right)
                somme.append(a)
                a = a.left
            fuori = self._fra(n, [a] + pezzi[::-1], self._in_fila)
            for s in somme if fuori else ():
                self._segna(s)                           # le somme a meta' non sono pagine
            return fuori
        if isinstance(n, ast.IfExp):
            return self._fra(n, [n.body, n.orelse], lambda parti: [t for p in parti for t in p])
        if isinstance(n, ast.BoolOp):
            return self._fra(n, n.values, lambda parti: [t for p in parti for t in p])
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod):
            base = self.varianti(n.left)
            return None if base is None else self._segna(n) or self._percento(base, n.right)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            return self._chiamata(n, n.func.attr)
        return None

    def _segna(self, n):
        if not self.aperti:                              # dentro un nome no: il suo valore si legge anche da solo
            self.usati.add(id(n))

    def _fra(self, n, nodi, unisci):
        valori = [self.varianti(x) for x in nodi]
        if all(v is None for v in valori):
            return None
        self._segna(n)
        return unisci([v or [self._buco(x)] for x, v in zip(nodi, valori)])

    def _varianti_del_nome(self, n):
        """I valori di un nome, uno dopo l'altro come sono scritti: `p = p + x` e `p += x` allungano quello di prima
        (che allora non si rilegge monco), ogni altro valore e' una strada in piu'."""
        chiave = self._legame(n)
        if chiave is None:
            return None
        if chiave in self.in_corso:                      # si richiama da solo: vale quello composto fin qui
            self.in_corso[chiave][1] = True
            return self.in_corso[chiave][0]
        if chiave in self.gia_letti:
            return self.gia_letti[chiave]
        da_solo = not self.in_corso
        ora = self.in_corso[chiave] = [None, False]
        tratti = []
        try:
            for _riga, _colonna, _n, v, in_coda in self.legami[chiave]:
                prima, ora[1] = ora[0], in_coda
                t = None if v is None else self._non_segnato(v)
                if in_coda and not (t is None and prima is None):
                    t = self._in_fila([prima or [self._buco(n)], t or [self._buco(v)]])
                if ora[1] and prima and t and all(any(x in y for y in t) for x in prima):
                    tratti.pop()
                ora[0] = t
                tratti.append(t)
        finally:
            del self.in_corso[chiave]
        fuori = None if not any(tratti) else list(dict.fromkeys(
            x for t in tratti for x in (t or [self._buco(n)])))
        if da_solo:
            self.gia_letti[chiave] = fuori
        return fuori

    def _percento(self, base, destra):
        """`base % destra`: ogni posto prende il suo valore; se non si sa quale, un buco."""
        per_nome, in_ordine, ignoto = {}, None, [self._buco(destra)]
        if isinstance(destra, ast.Dict):
            per_nome = {k.value: self._a_parte(v) for k, v in zip(destra.keys, destra.values)
                        if isinstance(k, ast.Constant)}
        elif isinstance(destra, ast.Tuple):
            in_ordine = [self._a_parte(x) for x in destra.elts]
        else:
            in_ordine = [self._a_parte(destra)]
        fuori = []
        for t in base:
            posti = [m for m in _FORMATO.finditer(t) if not m.group().endswith("%")]
            tornano = in_ordine is not None and len(posti) == len(in_ordine) and not any(
                m.group("nome") or "*" in m.group() for m in posti)
            parti, fine, k = [[""]], 0, 0
            for m in _FORMATO.finditer(t):
                parti.append([t[fine:m.start()]])
                fine = m.end()
                if m.group().endswith("%"):
                    parti.append(["%"])
                else:
                    parti.append(in_ordine[k] if tornano else per_nome.get(m.group("nome"), ignoto))
                    k += 1
            fuori += self._in_fila(parti + [[t[fine:]]])
        return fuori

    def _chiamata(self, n, metodo):
        if metodo == "join" and len(n.args) == 1:
            elenco = n.args[0]
            if not isinstance(elenco, (ast.List, ast.Tuple)) or any(isinstance(x, ast.Starred) for x in elenco.elts):
                return None
            fra = self.varianti(n.func.value)
            if fra is None:
                return None
            self._segna(n)
            parti = [[""]]
            for x in elenco.elts:
                parti += ([fra] if len(parti) > 1 else []) + [self._o_buco(x)]
            return self._in_fila(parti)
        if metodo not in ("replace", "format", "strip", "lstrip", "rstrip", "encode"):
            return None
        base = self.varianti(n.func.value)
        if base is None:
            return None
        self._segna(n)
        if metodo == "replace" and len(n.args) >= 2:
            vecchi, nuovi, fuori = self.varianti(n.args[0]), self._a_parte(n.args[1]), []
            if vecchi is None or any(_BUCO.search(v) for v in vecchi):
                calcolati = [x for x, v in ((n.args[0], None), (n.args[1], nuovi))
                             if v is None or any(_BUCO.search(t) for t in v)]
                for x in calcolati if any(_SCRIPT.search(t) or _MANICO.search(t) for t in base) else ():
                    if not self.dichiarato(" ".join(ast.unparse(x).split())):
                        raise NonHaGuardatoTutto("un `replace` calcolato su una pagina con JavaScript, e nessuno "
                                                 "l'ha dichiarato: %s" % ast.unparse(x)[:80])
                return base
            for t in base:
                fuori += list(dict.fromkeys(t.replace(v, nuovo) for v in vecchi for nuovo in nuovi))
            return fuori
        if metodo == "format":
            return self._format(base, n)
        return base

    def _format(self, base, n):
        per_nome = {k.arg: k.value for k in n.keywords if k.arg}
        noti, fuori = {}, []
        for t in base:
            parti, k = [[""]], 0
            try:
                campi = list(string.Formatter().parse(t))
            except ValueError as e:
                raise NonHaGuardatoTutto("un `format` che non si legge (%s): %r" % (e, t[:80])) from e
            for fisso, campo, _spec, _conv in campi:
                parti.append([fisso])
                if campo is None:
                    continue
                campo, k = (str(k), k + 1) if campo == "" else (campo, k)
                v = (n.args[int(campo)] if campo.isdigit() and int(campo) < len(n.args)
                     and not any(isinstance(x, ast.Starred) for x in n.args) else per_nome.get(campo))
                if campo not in noti:
                    noti[campo] = [self._buco(n)] if v is None else self._a_parte(v)
                parti.append(noti[campo])
            fuori += self._in_fila(parti)
        return fuori

    def pagine(self):
        """[(riga, testo)] di ogni stringa del modulo, intera. Le spiegazioni in testa e le parole con cui si
        confronta qualcosa (`tipo in ("a", "b")`) non sono pagine."""
        non_pagine, fuori = set(), []
        for n in ast.walk(self.albero):
            if isinstance(n, ast.Expr):
                non_pagine.add(id(n.value))
            elif isinstance(n, ast.Compare):
                for x in [n.left] + n.comparators:
                    non_pagine.update(map(id, [x] + list(getattr(x, "elts", ()))))
        for n in ast.walk(self.albero):                  # in ampiezza: la stringa intera prima dei suoi pezzi
            if id(n) in self.usati or (id(n) in non_pagine and isinstance(n, ast.Constant)):
                continue
            if isinstance(n, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.IfExp, ast.BoolOp, ast.Call)):
                fuori += [(n.lineno, t) for t in self.varianti(n) or ()]
        return fuori


def javascript_del_modulo(nome, sorgente, nostri):
    """[(nome, testo .js, quanti pezzi)] del JavaScript che un modulo Python scrive nelle sue pagine."""
    visti, fuori = set(), []

    def dichiarato(espressione):
        return bool(str(BUCHI_DICHIARATI.get((nome, espressione)) or "").strip())

    try:
        modulo = Modulo(sorgente, dichiarato)
        pagine = modulo.pagine()
    except NonHaGuardatoTutto as e:
        raise NonHaGuardatoTutto("%s: %s" % (nome, e)) from e

    def zero(m):
        espressione = modulo.buchi[int(m.group(1))]
        if not dichiarato(espressione):
            raise NonHaGuardatoTutto("dentro uno script entra un valore che nessuno ha dichiarato: %s"
                                     % espressione[:200])
        return "0"

    for riga, pagina in pagine:
        try:
            if _SERVITO_COME_SCRIPT.search(pagina) and "<script" not in pagina.lower():
                raise NonHaGuardatoTutto("JavaScript servito come file da un modulo: %r" % pagina[:80])
            pezzi = [(p, _BUCO.sub(zero, codice)) for p, codice in pezzi_di_pagina(pagina, nostri)]
            pezzi += [(p, scritto) for p, codice in pezzi for _q, scritto in pezzi_nelle_stringhe(codice)]
        except NonHaGuardatoTutto as e:
            raise NonHaGuardatoTutto("%s:%d %s" % (nome, riga, e)) from e
        nuovi = [(p, c) for p, c in pezzi if not (c in visti or visti.add(c))]
        if nuovi:
            fuori.append((nome, "\n" * (riga - 1) + in_righe(nuovi, pagina), len(nuovi)))
    return fuori


def _leggi(percorso):
    with io.open(percorso, encoding="utf-8", newline="") as f:
        return f.read()


def javascript_di_deploy(radice, nostri):
    """[(origine, testo .js, quanti pezzi)] dei file che il browser riceve cosi' come sono."""
    fuori = []
    for cartella, _sotto, nomi in sorted(os.walk(os.path.join(radice, PAGINE))):
        for nome in sorted(nomi):
            percorso = os.path.join(cartella, nome)
            origine = os.path.relpath(percorso, radice).replace(os.sep, "/")
            try:
                if nome.lower().endswith(_ESTENSIONI_JS):
                    testo = _leggi(percorso).replace("\r\n", "\n")
                    pezzi = [(0, testo)]
                elif nome.lower().endswith((".html", ".htm", ".xhtml", ".xht", ".shtml", ".svg", ".xml")):
                    testo = _leggi(percorso).replace("\r\n", "\n")
                    pezzi = pezzi_di_pagina(testo, nostri)
                else:
                    with io.open(percorso, encoding="latin-1") as f:
                        testo = "".join(r for r in f if not r.lstrip().startswith("#"))
                    if re.search(r"<script|sub_filter|[\s\"'/]" + _EVENTO_JS, testo, re.I):
                        raise NonHaGuardatoTutto("mette codice nelle pagine da un file che non e' una pagina")
                    continue
                scritti = [(p + q, c) for p, script in pezzi for q, c in pezzi_nelle_stringhe(script)]
            except NonHaGuardatoTutto as e:
                raise NonHaGuardatoTutto("%s: %s" % (origine, e)) from e
            fuori += [(origine, in_righe(gruppo, testo), len(gruppo))      # due testi: ognuno tiene le sue righe
                      for gruppo in (pezzi, scritti) if gruppo]
    return fuori


def raccogli(radice=RADICE, solo_moduli=False):
    """[(origine, testo .js, quanti pezzi)] di tutto il JavaScript del prodotto. Solleva NonHaGuardatoTutto se
    ce n'e' in una forma che non si sa leggere."""
    nostri = {nome for nome in os.listdir(os.path.join(radice, PAGINE)) if nome.lower().endswith(_ESTENSIONI_JS)}
    fuori = [] if solo_moduli else javascript_di_deploy(radice, nostri)
    for nome in sorted(os.listdir(radice)):
        if (nome.startswith("fase") and nome.endswith(".py")) or nome == "main_casavip.py":
            fuori += javascript_del_modulo(nome, _leggi(os.path.join(radice, nome)), nostri)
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
        # --disable-nosem: un commento «nosemgrep» dentro una pagina non deve poter spegnere un rilievo
        comando += ["--disable-nosem", "--timeout", TIMEOUT_REGOLA_SEMGREP, "--max-target-bytes", TETTO_BYTE_SEMGREP,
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
    """(rilievi senza spiegazione, spiegazioni senza rilievo). Una spiegazione vale per UNA riga: se la stessa
    riga e' copiata altrove, li' i valori possono essere altri, e tornano da leggere tutte."""
    spiegati = SPIEGATI if spiegati is None else spiegati
    righe = {}
    for origine, riga, regola, impronta, _m in voci:
        righe.setdefault((origine, regola, impronta), set()).add(riga)
    return ([v for v in voci if not str(spiegati.get((v[0], v[2], v[3])) or "").strip()
             or len(righe[(v[0], v[2], v[3])]) > 1],
            sorted(set(spiegati) - set(righe)))


# ---------------------------------------------------------------------------
#  IL METRO SI PROVA DA SOLO
# ---------------------------------------------------------------------------
_GUASTI = {
    "deploy/blocco.html": "<p>a</p>\n<script>\neval(location.hash);\n</script>\n",
    "deploy/attributo.html": "<p>a</p>\n<button onclick=\"eval(location.hash)\">a</button>\n",
    "deploy/file.js": "\neval(location.hash);\n",
    "deploy/zittito.js": "\neval(location.hash); // nosemgrep\n",
    "deploy/scritto.js": "\ndocument.title = '<b onclick=\"eval(location.hash)\">a</b>';\n",
    "fase00_prova.py": "PAGINA = '''<p>a</p>\n<script>eval(location.hash + '%s');</script>''' % 1\n",
    "fase01_prova.py": "def pagina(x):\n    codice = 'eval(location.hash)' if x else 'fermo()'\n"
                       "    return '<script>' + codice + '</script>'\n",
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
    """(grida in tutti i posti e sulla riga giusta, tace sulle stesse pagine curate, non scambia per pulita
    una pagina che semgrep non sa leggere)."""
    visti = {(v[0], v[1]) for v in _su_misura(_GUASTI)}
    grida = visti == {("deploy/blocco.html", 3), ("deploy/attributo.html", 2), ("deploy/file.js", 2),
                      ("deploy/zittito.js", 2), ("deploy/scritto.js", 2), ("fase00_prova.py", 2),
                      ("fase01_prova.py", 3)}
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
