# -*- coding: utf-8 -*-
"""⭐ L'ESAME DELLA CHAT — giorno e ora su ogni messaggio, uguali per tutti (Blocco 6, voce 306).

La casella: «ogni messaggio fra ospite e host mostra il giorno e l'ora in cui e' stato scritto,
uguali nelle tre pagine (ospite, host, admin), e nessuna conversazione vecchia sparisce dall'elenco
senza che la pagina lo dica». Il fondatore, 23/12: «e' una prova se qualcosa va storto».

Qui le tre pagine si prendono dal server acceso e il LORO programma si esegue con Node: e' la
pagina che chiede i messaggi al server, via HTTP, e si legge quello che scrive. L'ora attesa non la
da' il programma sotto esame: si rilegge l'istante dal file dell'archivio e lo si converte qui. Una
casa e' a New York, dove l'ora non e' quella di questo computer ne' della CI, e i due messaggi sono
uno d'estate e uno d'inverno.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: senza Node, senza una prenotazione pagata o senza i pezzi di pagina
     che deve eseguire la premessa manca e l'esame si ferma ROSSO («NON ESEGUITO»);
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDellaChatNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_chat.py
    python collaudi/esame_chat.py --guasto ora-del-server     <- deve diventare ROSSO
    python collaudi/esame_chat.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import datetime
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
import tempfile
import urllib.error
import urllib.request
import zoneinfo
from unittest import mock

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import scheda  # noqa: E402
from esame_recensioni import (LONTANA, SLUG, PremessaMancante, Sito, _paga,  # noqa: E402
                              _prenota, _pretendi, _pubblica, _si_legge, _sistema, _stripe_finto,
                              giudica)
from piano import BLOCCHI  # noqa: E402

BLOCCO = 6
MARCA = "ogni messaggio fra ospite e host mostra il giorno e l'ora"
COMANDO = "python collaudi/esame_chat.py --scrivi"
# i fusi delle due case scritti QUI: se il programma ne deduce un altro, l'esame lo vede
FUSI = {LONTANA: "America/New_York", SLUG: "Europe/Rome"}
ESTATE, INVERNO = 1782907500, 1766840700       # 1/7/2026 12:05 UTC e 27/12/2025 13:05 UTC
DOMANDA, RISPOSTA = "arrivo dopo le undici di sera", "va bene, la chiave e' nella cassetta"
IN_PIU = 230                                   # conversazioni vecchie, oltre ogni taglio di prima
ORA_SCRITTA = r"\d{4}-\d\d-\d\d \d\d:\d\d \([^)]*\)"

GUASTI = {
    "senza-ora": "il server non manda piu' l'ora dei messaggi",
    "ora-del-server": "l'ora e' quella di Londra, non quella della casa",
    "ospite-muta": "la pagina dell'ospite non scrive l'ora",
    "host-muta": "la pagina dell'host non scrive l'ora",
    "riquadro-muto": "il riquadro dell'host per riferimento non scrive l'ora",
    "riquadro-firma": "il riquadro dell'host per riferimento firma «ospite» quello che ha scritto l'host",
    "admin-muta": "la pagina di chi decide non scrive l'ora",
    "taglio-muto": "il server manda solo le prime cinquanta conversazioni e non lo dice",
    "pulsante-muto": "la pagina ne mostra cinquanta e non dice che ce ne sono altre",
    "archivio-guasto": "se l'archivio non si legge l'elenco sembra vuoto",
    "chat-muta": "l'host apre una chat, l'archivio non si legge e gli sembra che nessuno abbia scritto",
}
# (pagina, pezzo del suo programma, con che cosa si rompe)
RITOCCHI = {
    "ospite-muta": ("ospite", "+esc(m.quando||'')+", "+''+"),
    "host-muta": ("host", "${escH(m.quando||'')}</div></div>`", "</div></div>`"),
    "riquadro-muto": ("host", "</b> ${escH(m.quando||'')}<br>", "</b><br>"),
    "riquadro-firma": ("host", "${m.mittente==='ospite'?T('ospite'):T('tu')}</b>",
                       "${m.mittente==='host'?T('tu'):T('ospite')}</b>"),
    "admin-muta": ("admin", "${esc(m.quando||'')}", ""),
    "pulsante-muto": ("host", "lst.length>viste.length?", "false?"),
    "chat-muta": ("host", "if(d.errore){ b.textContent=", "if(false){ b.textContent="),
}

NON_GUARDA = (
    "il disegno: se l'ora si legge bene, il colore e la grandezza dei caratteri. Il programma della "
    "pagina si esegue in Node, non in un browser",
    "le foto mandate come prova: sono messaggi come gli altri, ma qui si scrivono solo parole",
    "i messaggi di Telegram e delle email: portano l'ora di chi li consegna",
    "se l'orologio del server e' giusto: si controlla che la pagina dica l'istante salvato",
    "la cancellazione delle chat dopo gli anni promessi (`test_fase113_messaggistica.py`)",
    "la ricerca fra le conversazioni: non c'e', l'elenco le mostra tutte dalla piu' recente",
    "da quando la casella scade: `fase83_server` e le pagine stanno in altri blocchi, e se cambiano "
    "loro lo vede solo la guardia nella suite, che rifa' questo esame a ogni richiesta di unione",
    "il sito in produzione: il server di questo esame gira sul computer che lo lancia",
)


def condizione(blocchi=None):
    """Il testo ESATTO della casella, trovato per MARCA. Se non e' una sola ci si ferma."""
    blocchi = BLOCCHI if blocchi is None else blocchi
    trovate = [c for b in blocchi if b["ordine"] == BLOCCO for c in b["finito_quando"]
               if MARCA in " ".join(str(c).split())]
    if len(trovate) != 1:
        raise LookupError("nel blocco %d le caselle che dicono «%s» sono %d, non 1: non si "
                          "indovina quale spuntare" % (BLOCCO, MARCA, len(trovate)))
    return trovate[0]


# il minimo di un browser: i nodi si creano quando la pagina li chiede, la rete e' quella vera
BANCO = """
const BASE = %(base)s, nodi = {}, rete = globalThis.fetch;
globalThis.window = globalThis;
globalThis.document = {getElementById: id => nodi[id] || (nodi[id] = {style: {display: 'none'}, innerHTML: '', textContent: ''})};
globalThis.fetch = (dove, come) => rete(BASE + dove, {...come, headers: {...(come || {}).headers, connection: 'close'}});
const scritto = id => { const n = document.getElementById(id); return n.innerHTML || n.textContent; };
const finche = async pronto => { for (let i = 0; i < 400 && !pronto(); i++) await new Promise(r => setTimeout(r, 25)); };
const esci = cosa => { console.log(JSON.stringify(cosa)); };
"""
COMUNE = """
const BV = window.BV, API = '', T = k => k, LANG = 'it', codRete = BV.codRete;
const esc = BV.esc, escH = BV.esc, fraseErrore = c => BV.fraseErrore(c, LANG);
const fetchTempo = BV.fetchTempo, getJson = BV.getJson, key = () => 'ak';
const authHeaders = () => (%(host)s);
"""


def _node(programma):
    node = shutil.which("node")
    _pretendi(node, "Node non c'e': il programma delle pagine non si puo' eseguire")
    e = subprocess.run([node, "-"], input=programma, capture_output=True,  # nosec B603  # noqa: S603
                       text=True, encoding="utf-8", timeout=60)
    _pretendi(e.returncode == 0, "il programma della pagina si ferma: %s" % e.stderr[-600:])
    return json.loads(e.stdout)


def _entra(sito, dove, corpo, intestazioni):
    """Il lasciapassare della pagina riservata, come lo riceve il browser di chi fa l'accesso."""
    richiesta = urllib.request.Request(
        sito.base + dove, data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json", **intestazioni})
    try:
        with sito._apri(richiesta, timeout=30) as r:
            return {"Cookie": (r.headers.get("Set-Cookie") or "").split(";")[0]}
    except urllib.error.HTTPError as e:
        raise PremessaMancante("non si entra da %s: %s" % (dove, e.code)) from e


def _pagine(sito, voucher, ritocco):
    """{pagina: il suo testo}, come il server le manda al browser."""
    esiti = {}
    padrone = _entra(sito, "/api/host/login", {"email": "host@banco-recensioni.it",
                                               "password": "passwordlunga1"}, {})
    arbitro = _entra(sito, "/api/admin/login", {}, {"X-Admin-Key": "ak"})
    for nome, dove, chi in (("comune", "/app.js", {}), ("host", "/host.html", padrone),
                            ("admin", "/admin.html", arbitro),
                            ("ospite", "/voucher/" + voucher, {})):
        stato, testo = sito.testo(dove, None, chi)
        _pretendi(stato == 200, "la pagina %s non arriva: %s" % (nome, stato))
        esiti[nome] = testo
    if ritocco:
        nome, sano, rotto = ritocco
        _pretendi(esiti[nome].count(sano) == 1,
                  "il pezzo da rompere nella pagina %s non c'e' una volta sola" % nome)
        esiti[nome] = esiti[nome].replace(sano, rotto)
    return esiti


def _pezzo(pagina, regola):
    trovati = re.findall(regola, pagina)
    _pretendi(len(trovati) == 1, "nella pagina i pezzi %s sono %d, non 1" % (regola, len(trovati)))
    return trovati[0]


def _scritto_da(sito, pagine, voucher, host, riferimento):
    """{pagina: quello che una persona ci legge}, eseguendo il programma di ognuna."""
    base = {"base": json.dumps(sito.base), "host": json.dumps(host)}
    comune = BANCO % base + pagine["comune"] + COMUNE % base
    return {nome: _si_legge(_node(programma)) for nome, programma in {
        "ospite": BANCO % base + "const BVL = new Proxy({}, {get: (_, k) => String(k)});\n"
                  "globalThis.location = {pathname: '/voucher/' + %s};\n" % json.dumps(voucher)
                  + _pezzo(pagine["ospite"], r"(?s)<script>(\(function\(\)\{var tk=(?:(?!</script>).)*?"
                                             r"function rendi\(.*?)</script>")
                  + "\n(async () => { await finche(() => scritto('chBox')); esci(scritto('chBox')); })();",
        "host": comune + "let CV_RIF = null;\n"
                + _pezzo(pagine["host"], r"(?ms)^async function apriConv\(.*?^\}")
                + "\napriConv(%s).then(() => esci(scritto('cv_msgs')));" % json.dumps(riferimento),
        "riquadro": comune + _pezzo(pagine["host"], r"(?ms)^async function caricaThread\(.*?^\}")
                    + "\nnodi.msg_pren = {value: %s};" % json.dumps(riferimento)
                    + "\ncaricaThread().then(() => esci(scritto('msgThread')));",
        "admin": comune + _pezzo(pagine["admin"], r"(?ms)^async function vediChat\(.*?^\}")
                 + "\nvediChat(%s, 0).then(() => esci(scritto('chat_0')));" % json.dumps(riferimento),
    }.items()}


def _elenco_dell_host(sito, pagine, host):
    """(quello che si legge aprendo il pannello, quello che si legge dopo il pulsante)."""
    base = {"base": json.dumps(sito.base), "host": json.dumps(host)}
    prima, dopo = _node(
        BANCO % base + pagine["comune"] + COMUNE % base
        + _pezzo(pagine["host"], r"(?ms)^let CV_RIF=null.*?^async function caricaConversazioni\(.*?^\}")
        + """
(async () => {
  await caricaConversazioni();
  const prima = scritto('cv_lista'), tasto = /<button[^>]*onclick="([^"]+)"/.exec(prima);
  if (tasto) { nodi.cv_lista.innerHTML = ''; eval(tasto[1]); await finche(() => scritto('cv_lista')); }
  esci([prima, scritto('cv_lista')]);
})();""")
    return _si_legge(prima), _si_legge(dopo)


def _applica(guasto):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import fase83_server
    from fase113_messaggistica import Messaggistica
    if guasto == "senza-ora":
        dove, nome = fase83_server, "giorno_e_ora"
        rotto = lambda _ts, _fuso: ""  # noqa: E731
    elif guasto == "ora-del-server":
        dove, nome, vera = fase83_server, "giorno_e_ora", fase83_server.giorno_e_ora
        rotto = lambda ts, _fuso: vera(ts, None)  # noqa: E731
    elif guasto == "taglio-muto":
        dove, nome, tutte = Messaggistica, "conversazioni_host", Messaggistica.conversazioni_host
        rotto = lambda s, host_id: tutte(s, host_id)[:50]  # noqa: E731
    elif guasto == "archivio-guasto":
        dove, nome, legge = Messaggistica, "conversazioni_host", Messaggistica.conversazioni_host

        def rotto(s, host_id):
            try:
                return legge(s, host_id)
            except Exception:
                return []
    else:
        return lambda: None                    # le pagine si rompono in `_pagine`
    sano = getattr(dove, nome)
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, sano)


def _attesi(cartella, riferimento, fuso):
    """[(testo, ora)] rifatti da zero: l'istante si rilegge dal file, l'ora si converte qui."""
    con = sqlite3.connect(os.path.join(cartella, "messaggi.db"))
    try:
        righe = con.execute("SELECT testo, ts FROM messaggi WHERE prenotazione_id=? ORDER BY id",
                            (riferimento,)).fetchall()
    finally:
        con.close()
    zona = zoneinfo.ZoneInfo(fuso)
    return [(testo, "%s (%s)" % (
        datetime.datetime.fromtimestamp(ts, zona).isoformat(" ", "minutes")[:16],
        fuso.split("/")[-1].replace("_", " "))) for testo, ts in righe]


def misura(cartella, ritocco=None):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    sistema = _sistema(cartella)
    sito = Sito(sistema)
    host = _pubblica(sito)
    chat = sistema.messaggistica
    scritte = {}
    for slug, giorni in ((SLUG, 10), (LONTANA, 20)):
        b = _prenota(sito, giorni, "ospite" + slug, slug)
        _paga(sito, sistema, b)
        orologio = chat._now
        chat._now = lambda: ESTATE
        stato, c = sito.json("/api/voucher/messaggio",
                             {"voucher_token": b["voucher_token"], "testo": DOMANDA})
        _pretendi(stato == 201, "l'ospite non riesce a scrivere: %s %s" % (stato, c))
        chat._now = lambda: INVERNO
        stato, c = sito.json("/api/messaggi", {"prenotazione_id": b["riferimento"],
                                               "guest_id": "ospite", "testo": RISPOSTA}, host)
        _pretendi(stato == 201, "l'host non riesce a rispondere: %s %s" % (stato, c))
        chat._now = orologio
        scritte[slug] = b

    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    ospite = scritte[LONTANA]
    rif, voucher = ospite["riferimento"], ospite["voucher_token"]
    attesi = _attesi(cartella, rif, FUSI[LONTANA])
    _pretendi([t for t, _ in attesi] == [DOMANDA, RISPOSTA], "nell'archivio c'e' altro: %s" % attesi)
    pagine = _pagine(sito, voucher, ritocco)
    scritte_da = _scritto_da(sito, pagine, voucher, host, rif)
    riquadro = scritte_da.pop("riquadro")
    for nome, scritto in scritte_da.items():
        visti = [(t, ora) for t, ora in re.findall(
            r"(%s|%s)\W+(%s)" % (re.escape(DOMANDA), re.escape(RISPOSTA), ORA_SCRITTA), scritto)]
        anello("la pagina %s scrive accanto a ogni messaggio il giorno e l'ora della casa"
               % {"ospite": "dell'ospite", "host": "dell'host", "admin": "di chi decide"}[nome],
               visti, attesi)
    anello("...e il riquadro dell'host per riferimento, che dice anche chi ha scritto",
           re.findall(r"(ospite|tu)\W+(%s)\W+(%s|%s)" % (ORA_SCRITTA, re.escape(DOMANDA),
                                                         re.escape(RISPOSTA)), riquadro),
           [(chi, ora, t) for chi, (t, ora) in zip(("ospite", "tu"), attesi)])

    uid = chat.conversazioni_host(sistema.catalogo.host_di_alloggio(SLUG))
    _pretendi(len(uid) == 2, "le conversazioni di partenza sono %d, non 2" % len(uid))
    chat._now = lambda: ESTATE
    padrone = sistema.catalogo.host_di_alloggio(SLUG)
    for i in range(IN_PIU):                    # le piu' vecchie sono le due con la prenotazione
        _pretendi(chat.invia("altra%04d" % i, padrone, "ospite", "ospite", "ciao"),
                  "una conversazione in piu' non si scrive")
    tutte = IN_PIU + 2
    prima, dopo = _elenco_dell_host(sito, pagine, host)
    viste = len(re.findall(r"\bBVIP-", prima))
    altre = re.findall(r"cv_altre \((\d+)\)", prima)
    anello("l'elenco dell'host dice quante conversazioni non sta mostrando",
           (viste < tutte, [viste + int(n) for n in altre]), (True, [tutte]))
    anello("...e col pulsante si leggono tutte, senza che ne manchi una",
           (len(re.findall(r"\bBVIP-", dopo)), re.findall(r"cv_altre", dopo)), (tutte, []))
    ora = _attesi(cartella, rif, FUSI[LONTANA])[-1][1]
    ora_qui = _attesi(cartella, scritte[SLUG]["riferimento"], FUSI[SLUG])[-1][1]
    anello("...e la piu' vecchia dice l'ora della sua casa",
           [o for o in re.findall(ORA_SCRITTA, dopo) if "UTC" not in o], [ora, ora_qui])

    riavviato = _sistema(cartella).messaggistica.thread(rif, "ospite")
    anello("dopo un riavvio i messaggi hanno ancora il loro istante",
           [m["ts"] for m in riavviato], [ESTATE, INVERNO])

    apre = chat._cf
    chat._cf = lambda: sqlite3.connect(":memory:")       # si apre e dentro non c'e' niente
    muta = _elenco_dell_host(sito, pagine, host)[0]
    aperte = _scritto_da(sito, pagine, voucher, host, rif)
    chat._cf = apre
    anello("se l'archivio non si legge l'elenco lo dice, non sembra vuoto",
           ("⚠️" in muta, "cv_vuoto" in muta), (True, False))
    anello("...e lo dice anche la chat aperta, in tutte e tre le pagine",
           {nome: re.findall("⚠️|❌|riprova|no_msg|nessun_msg|Nessun messaggio", scritto)
            for nome, scritto in aperte.items()},
           {"ospite": ["riprova"], "host": ["⚠️"], "riquadro": ["⚠️"], "admin": ["❌"]})
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve diventare rosso")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 6). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    import fase182_riconciliazione
    from fase85_pagamenti_stripe import ProviderStripe
    cartella = tempfile.mkdtemp(prefix="esame_chat_")
    rimetti = _applica(args.guasto)
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.object(fase182_riconciliazione, "_fetch_reale",
                                  lambda *_a: {"data": [], "has_more": False}), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0"}):
            anelli = misura(cartella, RITOCCHI.get(args.guasto))
    except PremessaMancante as e:
        print("⛔ PREMESSA MANCANTE: %s" % e)
        print("   Senza il banco non si misura niente: NON ESEGUITO, mai verde.")
        return 1
    finally:
        rimetti()
        shutil.rmtree(cartella, ignore_errors=True)
        logging.disable(logging.NOTSET)

    print("⭐ L'ESAME DELLA CHAT — giorno e ora di ogni messaggio nelle tre pagine")
    if args.guasto:
        print("  ⚠️  GUASTO INIETTATO: %s" % GUASTI[args.guasto])
    for nome, tiene, dettaglio in anelli:
        print("  %s  %s%s" % ("OK   " if tiene else "ROSSO", nome,
                              "" if tiene else "\n         " + dettaglio))
    print("⛔ COSA QUESTO ESAME NON HA ESAMINATO (D18 punto 3)")
    for voce in NON_GUARDA:
        print("   · " + voce)
    tiene, quanti, motivo = giudica(anelli)
    if args.scrivi:
        riga = scheda.registra(condizione(), esito=tiene, denominatore=quanti, comando=COMANDO,
                               ordine=BLOCCO, motivo=motivo[:600] or None)
        print("  SCRITTA nella scheda: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    if not tiene:
        print("VERDETTO: ⛔ ROSSO su %d anelli: %s" % (quanti, motivo))
        return 1
    print("VERDETTO: ✅ VERDE — anelli %d su %d" % (quanti, quanti))
    return 0


if __name__ == "__main__":
    sys.exit(principale())
