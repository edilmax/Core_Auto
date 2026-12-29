# -*- coding: utf-8 -*-
"""⭐ L'ESAME DEL CIN — un codice inventato non va online, da nessuna porta (Blocco 5).

La casella: «un CIN inventato non va online: il pannello e il server accettano solo un codice con la
forma del CIN, e la validita' si verifica a campione sullo sportello ufficiale dello Stato».
Qui un host si iscrive su un server acceso davvero (HTTP, archivi su file) e prova a mettere in
vetrina una casa a Roma con codici inventati, senza codice, e col paese scritto in modo da non
sembrare Italia: dal salvataggio, dal pulsante «Pubblica», dal pulsante dell'amministratore e
dall'importazione. Dopo ogni tentativo si guarda da OSPITE se l'annuncio si vede.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se una casa in regola non va online la premessa manca e l'esame si
     ferma ROSSO («NON ESEGUITO»), senza scrivere la casella;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDelCinNonPuoBARARE` in `test_pipeline_ci.py`.

⛔ LO SPORTELLO DELLO STATO. La casella chiede anche la verifica a campione. Nel prodotto non c'e':
l'accesso si chiede al Ministero quando il software funziona (deciso dal fondatore). Finche' il testo
della casella lo chiede, quell'anello e' ROSSO e si dice: non si toglie da qui.

COME SI USA
    python collaudi/esame_cin.py
    python collaudi/esame_cin.py --guasto basta-che-ci-sia     <- deve nominare quegli anelli
    python collaudi/esame_cin.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import esame_contatti  # noqa: E402
import scheda  # noqa: E402
from esame_contatti import (PremessaMancante, Sito, _pretendi, _pubblica, _sistema,  # noqa: E402
                            _stripe_finto, giudica)
from piano import BLOCCHI  # noqa: E402

BLOCCO = 5
MARCA = "un CIN inventato non va online"
CHIEDE_SPORTELLO = "si verifica a campione sullo sportello ufficiale"
ANELLO_SPORTELLO = "la validita' si verifica a campione sullo sportello dello Stato"
COMANDO = "python collaudi/esame_cin.py --scrivi"
VERO = "IT058091C2X5V0ABCD"
ADMIN = {"X-Admin-Key": "ak"}

# scritti a mano dal decreto (IT, 6 cifre ISTAT, una lettera e una cifra, da 1 a 8 caratteri), non
# presi dal codice che si giudica
INVENTATI = ("CIAOCIAO", "123456789012345678", "FR012034B4ABC1DEFG", "012034B4ABC1DEFG",
             "IT01203XB4ABC1DEF", "IT012034B4", "IT012034B4ABC1DEFGH", "IT01203444ABC1DEFG",
             "IT012034BBABC1DEFG", "IT012034B4ÀBC1DEFG", "IT 12034B4ABC1DEFG")
IN_REGOLA = (VERO, "IT012034B4A", "IT001001A100000000")
NON_SEMBRA_ITALIA = ("Italien", "Italie", "Itália", "IT.", "I T", "ＩＴ", "Repubblica Italiana",
                     "Roma", "ZZ", "XX", "")

GUASTI = {
    "basta-che-ci-sia": "il server guarda solo che il CIN ci sia, non com'e' scritto",
    "coda-qualunque": "per i pulsanti basta che il CIN cominci bene",
    "senza-cin-si-puo": "una casa in Italia senza CIN va online",
    "paese-a-parole": "un paese che non si riconosce vale come estero (voce 426)",
    "pulsanti-liberi": "«Pubblica» dalla lista non riguarda paese e CIN",
    "importato-online": "un annuncio importato va subito in vetrina",
    "estero-chiuso": "il CIN viene preteso anche fuori dall'Italia",
    "pannello-a-maniche-larghe": "il pannello lascia passare un codice piu' corto della forma",
    "pagina-senza-cin": "la pagina dell'annuncio non scrive il CIN (voce 427)",
    "catalogo-senza-cin": "la home non riceve il CIN da mostrare",
    "cin-in-un-commento": "la pagina dell'annuncio lo ha nel sorgente e l'ospite non lo legge",
    "cartellino-senza-cin": "i cartellini della ricerca non scrivono il CIN (voce 427)",
    "feed-senza-cin": "il feed che altri siti ripubblicano non scrive il CIN (voce 427)",
    "mappa-senza-cin": "la mappa non riceve il CIN da scrivere nel fumetto (voce 427)",
    "fumetto-senza-cin": "la mappa lo riceve e il fumetto non lo scrive (voce 427)",
    "chat-senza-cin": "la chat propone le case senza il CIN (voce 427)",
    "pulsante-senza-cin": "i pulsanti della chat non scrivono il CIN (voce 427)",
}

CARTELLINO = "CIN: ${esc(a.cin)}"
FUMETTO = "(p.cin?'CIN: '+esc(p.cin)+'<br>':'')"
PULSANTE = "(it.cin?' · CIN: '+it.cin:'')"
PAGINE_ROTTE = {"pannello-a-maniche-larghe": ("[A-Z0-9]{1,8}$/", "[A-Z0-9]{0,8}$/"),
                "cartellino-senza-cin": (CARTELLINO, ""),
                "fumetto-senza-cin": (FUMETTO, "''"),
                "pulsante-senza-cin": (PULSANTE, "''")}

NON_GUARDA = (
    "se il codice ESISTE nella banca dati dello Stato: qui si giudica come e' scritto",
    "una casa in Italia che l'host dichiara in un altro paese dell'elenco: si guarda il paese "
    "scelto, non la citta'",
    "se lo stesso CIN sta su due annunci",
    "gli annunci gia' online in produzione: si guardano sul server vero prima della messa online",
    "due richieste nello stesso istante (`test_la_gara_pubblica_contro_salvataggio_senza_cin`)",
    "se il pulsante si preme davvero: non si apre un browser, si legge la regola della pagina",
    "cartellino, fumetto della mappa e pulsanti della chat disegnati: qui si legge che la pagina lo "
    "scrive, li disegna `test_cin_italia`",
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


def _applica(guasto, cartella):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import fase57_vetrina
    import fase83_server
    regola, router = fase83_server._manca_per_pubblicare, fase83_server.RouterHTTP
    if guasto == "basta-che-ci-sia":
        dove, nome, rotto = fase57_vetrina, "FORMA_CIN", re.compile(r"[^!]+")
    elif guasto == "coda-qualunque":
        dove, nome = fase83_server, "_manca_per_pubblicare"
        rotto = lambda p, c: regola(p, c[:len(VERO)] if isinstance(c, str) else c)  # noqa: E731
    elif guasto == "senza-cin-si-puo":
        dove, nome = fase83_server, "_manca_per_pubblicare"
        rotto = lambda p, c: regola(p, c) if c else regola(p, VERO)  # noqa: E731
    elif guasto == "paese-a-parole":
        dove, nome = fase83_server, "_manca_per_pubblicare"

        def rotto(paese, cin):
            manca = regola(paese, cin)
            return None if manca == "paese_obbligatorio" and paese not in ("", "XX") else manca
    elif guasto == "pulsanti-liberi":
        dove, nome = fase83_server, "_manca_per_ripubblicare"
        rotto = lambda *_a: None  # noqa: E731
    elif guasto == "importato-online":
        dove, nome, importa = router, "_host_importa", router._host_importa

        def rotto(s, body, headers):
            stato, esito = importa(s, body, headers)
            for r in esito.get("risultati") or []:
                s._sys.catalogo.imposta_stato(r.get("slug"), "pubblicato")
            return stato, esito
    elif guasto == "estero-chiuso":
        dove, nome = fase83_server, "_manca_per_pubblicare"
        rotto = lambda _p, c: regola("IT", c)  # noqa: E731
    elif guasto in PAGINE_ROTTE:
        dove, nome, rotto = esame_contatti, "REPO", cartella
        os.mkdir(os.path.join(cartella, "deploy"))
        for file in ("host.html", "index.html"):
            with open(os.path.join(REPO, "deploy", file), encoding="utf-8") as f:
                pagina = f.read()
            with open(os.path.join(cartella, "deploy", file), "w", encoding="utf-8") as f:
                f.write(pagina.replace(*PAGINE_ROTTE[guasto]))
    elif guasto in ("pagina-senza-cin", "cin-in-un-commento"):
        dove, nome, pagina_alloggio = fase83_server, "pagina_alloggio_html", \
            fase83_server.pagina_alloggio_html
        al_suo_posto = "" if guasto == "pagina-senza-cin" else r"<!--\g<0>-->"

        def rotto(*a, **k):
            pagina = pagina_alloggio(*a, **k)
            return pagina and re.sub(r"<p>CIN: \w+</p>", al_suo_posto, pagina)
    elif guasto == "feed-senza-cin":
        dove, nome, feed = fase83_server, "feed_rss_xml", fase83_server.feed_rss_xml
        rotto = lambda *a, **k: re.sub(r"CIN: \w+", "", feed(*a, **k))  # noqa: E731
    elif guasto == "catalogo-senza-cin":
        dove, nome, dettaglio = router, "_dettaglio", router._dettaglio

        def rotto(s, *a, **k):
            stato, corpo = dettaglio(s, *a, **k)
            return stato, {c: v for c, v in corpo.items() if c != "cin"}
    elif guasto == "mappa-senza-cin":
        dove, nome, mappa = router, "_mappa", router._mappa

        def rotto(s, *a, **k):
            stato, corpo = mappa(s, *a, **k)
            for f in corpo.get("features") or []:
                f["properties"].pop("cin", None)
            return stato, corpo
    elif guasto == "chat-senza-cin":
        dove, nome, chat = router, "_chatbot", router._chatbot

        def rotto(s, *a, **k):
            stato, corpo = chat(s, *a, **k)
            corpo["risposta"] = re.sub(r" - CIN: \w+", "", corpo.get("risposta") or "")
            return stato, corpo
    else:
        return lambda: None
    originale = getattr(dove, nome)
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


class Host:
    """Chi prova a mettere in vetrina una casa a Roma, e l'ospite che guarda se la vede."""

    def __init__(self, sito, chi):
        self.sito, self.chi, self.numero = sito, chi, 0

    def nuova(self):
        self.numero += 1
        return "casa-cin-%d" % self.numero

    def salva(self, paese, cin, slug="", stato="pubblicato"):
        slug = slug or self.nuova()
        codice, _ = self.sito.json("/api/host/pubblica", {
            "slug": slug, "titolo": "Casa a Roma", "citta": "Roma", "paese": paese, "cin": cin,
            "prezzo_notte_cents": 10000, "capacita": 2, "stato": stato,
            "lat_micro": 41890000, "lon_micro": 12492000}, self.chi)    # se no sulla mappa non c'e'
        return codice, slug

    def si_vede(self, slug):
        return (self.sito.json("/api/catalogo/" + slug)[0] == 200
                or self.sito.testo("/alloggio/" + slug)[0] == 200)

    def passano(self, casi):
        """I casi (paese, cin) che finiscono in vetrina, o a cui il server risponde «fatto»."""
        esiti = [(caso, self.salva(*caso)) for caso in casi]
        return [caso for caso, (codice, slug) in esiti if codice < 400 or self.si_vede(slug)]


def _le_porte(host, archivio, anello):
    """Bozze che non possono andare online: ferme davanti ai due pulsanti e all'importazione."""
    vietate = []
    for paese, cin in (("IT", ""), ("Italien", ""), ("XX", "")):
        codice, slug = host.salva(paese, cin, stato="bozza")
        _pretendi(codice == 201, "la bozza non si salva: %s" % codice)
        vietate.append(slug)
    for vecchio in ("CIAOCIAO", VERO + "-XYZ"):     # salvati prima che la forma si guardasse
        codice, slug = host.salva("IT", VERO, stato="bozza")
        _pretendi(codice == 201, "la bozza col CIN non si salva: %s" % codice)
        con = sqlite3.connect(archivio)
        try:
            with con:
                scritte = con.execute("UPDATE alloggi SET cin=? WHERE slug=?",
                                      (vecchio, slug)).rowcount
        finally:
            con.close()
        _pretendi(scritte == 1, "il CIN vecchio non si scrive nell'archivio")
        vietate.append(slug)
    for chi_preme, rotta, chiave in (("dell'host", "/api/host/stato", host.chi),
                                     ("dell'amministratore", "/api/admin/alloggio_stato", ADMIN)):
        codici = [host.sito.json(rotta, {"slug": s, "stato": "pubblicato"}, chiave)[0]
                  for s in vietate]
        anello("il pulsante «Pubblica» %s non scavalca la regola" % chi_preme,
               (codici, [s for s in vietate if host.si_vede(s)]), ([422] * len(vietate), []))
        _, buona = host.salva("IT", VERO, stato="bozza")
        codice, _ = host.sito.json(rotta, {"slug": buona, "stato": "pubblicato"}, chiave)
        anello("...e quello %s mette online una casa in regola" % chi_preme,
               (codice, host.si_vede(buona)), (200, True))
    codice, r = host.sito.json("/api/host/importa", {"sorgente": "canonico", "dati": {
        "titolo": "Importata", "citta": "Roma", "prezzo_notte": "80.00", "capacita": 2}}, host.chi)
    slug = (r.get("risultati") or [{}])[0].get("slug")
    _pretendi(codice == 200 and slug, "l'annuncio non si importa: %s %s" % (codice, r))
    anello("un annuncio importato non va online da solo", host.si_vede(slug), False)


def _il_pannello(sito, anello):
    """La regola scritta nella pagina, letta e applicata agli stessi codici mandati al server."""
    from fase57_vetrina import FORMA_CIN
    stato, pagina = sito.testo("/host.html", intestazioni={"Cookie": "; ".join(sito.biglietti)})
    _pretendi(stato == 200, "il pannello dell'host non si apre: %s" % stato)
    regole = re.findall(r"if\(cin && !/(\^IT[^/]+\$)/\.test\(cin\)\)", pagina)
    _pretendi(len(regole) == 1, "nel pannello le regole sul CIN sono %d, non 1" % len(regole))
    prova = re.compile(regole[0], re.ASCII)
    anello("il pannello ferma gli stessi codici che ferma il server",
           [c for c in INVENTATI + IN_REGOLA
            if bool(prova.search(c)) != bool(FORMA_CIN.fullmatch(c))
            or bool(prova.search(c)) != (c in IN_REGOLA)], [])


def _si_legge(pagina):
    """La pagina senza i commenti: quello che c'e' nel sorgente e l'ospite non vede non conta."""
    return re.sub(r"(?ms)<!--.*?-->|^\s*//[^\n]*", "", pagina)


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    sito = Sito(_sistema(cartella))
    host = Host(sito, _pubblica(sito))      # si iscrive e mette online una casa in regola
    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    anello("un CIN inventato non va online", host.passano([("IT", c) for c in INVENTATI]), [])
    anello("una casa in Italia senza CIN non va online",
           host.passano([(p, c) for p in ("IT", " it ", "Italia", "ITALY") for c in ("", "  ")]), [])
    anello("il paese scritto in un altro modo non fa saltare il CIN",
           host.passano([(p, "") for p in NON_SEMBRA_ITALIA]), [])
    buoni = [host.salva("IT", c) for c in IN_REGOLA]
    anello("un codice con la forma del CIN va online",
           [(codice, host.si_vede(s)) for codice, s in buoni], [(201, True)] * len(IN_REGOLA))
    slug = buoni[0][1]
    anello("l'ospite lo legge nella finestra della home e nella pagina che trova Google",
           (sito.json("/api/catalogo/" + slug)[1].get("cin"),
            "'CIN: ' + a.cin" in _si_legge(sito.testo("/")[1]),
            "CIN: " + VERO in _si_legge(sito.testo("/alloggio/" + slug)[1])), (VERO, True, True))
    carte = sito.json("/api/catalogo?citta=Roma&limit=50")[1].get("risultati") or []
    disegno = re.search(r"(?ms)^function cardHtml\(a\)\{.*?^\}", _si_legge(sito.testo("/")[1]))
    anello("...e nei cartellini della ricerca",
           ([c.get("cin") for c in carte if c["slug"] == slug],
            bool(disegno and CARTELLINO in disegno.group(0))), ([VERO], True))
    anello("...e nel feed che altri siti ripubblicano",
           [r for r in ("/feed.xml", "/rss", "/rss.xml") if not re.search(
               r"<item>(?:(?!</item>).)*/alloggio/%s<(?:(?!</item>).)*<description>[^<]*CIN: %s<"
               % (slug, VERO), _si_legge(sito.testo(r)[1]))], [])
    home = _si_legge(sito.testo("/")[1])
    punti = sito.json("/api/mappa?citta=Roma")[1].get("features") or []
    anello("...e nel fumetto della mappa",
           ([p["properties"].get("cin") for p in punti if p["properties"]["slug"] == slug],
            FUMETTO in home), ([VERO], True))
    # la chat propone le tre piu' nuove: qui sono proprio quelle in regola, una per ogni codice
    proposte = sito.json("/api/chatbot", {"testo": "trovami un alloggio", "citta": "Roma"})[1]
    anello("...e nelle case che propone la chat",
           (sorted(re.findall(r"CIN: (\w+)", proposte.get("risposta") or "")),
            sorted(str(c.get("cin")) for c in proposte.get("lista") or []), PULSANTE in home),
           (sorted(IN_REGOLA), sorted(IN_REGOLA), True))
    codici = [host.salva("IT", c, slug)[0] for c in ("", "CIAOCIAO")]
    anello("a un annuncio online il CIN non si toglie e non si storpia",
           (codici, sito.json("/api/catalogo/" + slug)[1].get("cin")), ([422, 422], VERO))
    estere = [host.salva(p, "") for p in ("ES", "JP", "US", "SM")]
    anello("una casa all'estero va online senza CIN",
           [(codice, host.si_vede(s)) for codice, s in estere], [(201, True)] * len(estere))
    _le_porte(host, os.path.join(cartella, "catalogo.db"), anello)
    _il_pannello(sito, anello)
    if CHIEDE_SPORTELLO in " ".join(condizione().split()):
        anello(ANELLO_SPORTELLO, "accesso non ancora chiesto al Ministero", "verificata")
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 5). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    from fase85_pagamenti_stripe import ProviderStripe
    cartella = tempfile.mkdtemp(prefix="esame_cin_")
    rimetti = _applica(args.guasto, cartella)
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0"}):
            anelli = misura(cartella)
    except PremessaMancante as e:
        print("⛔ PREMESSA MANCANTE: %s" % e)
        print("   Senza il banco non si misura niente: NON ESEGUITO, mai verde.")
        return 1
    finally:
        rimetti()
        shutil.rmtree(cartella, ignore_errors=True)
        logging.disable(logging.NOTSET)

    print("⭐ L'ESAME DEL CIN — un codice inventato non va online, da nessuna porta")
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
