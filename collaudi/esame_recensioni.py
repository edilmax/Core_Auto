# -*- coding: utf-8 -*-
"""⭐ L'ESAME DELLE RECENSIONI — chi puo' scriverne una, e dove si legge (Blocco 6).

La casella: «una recensione la scrive solo chi ha soggiornato davvero -- una prenotazione pagata
e conclusa -- e arriva fino alla pagina dell'annuncio, che dice come lo verifichiamo». I pezzi
avevano ciascuno le sue prove; nessuno percorreva la strada intera, dal preventivo alla pagina.

Qui si percorre dalle ROTTE, su un server acceso davvero (HTTP, archivi su file): c'e' chi non
paga, chi non paga in tempo, chi cancella, chi e' annullato dall'host e chi paga e soggiorna, uno
contento e uno no; piu' un ospite della casa accanto e uno in una casa a ovest. Il tempo passa
spostando gli orologi, non fabbricando un diritto comodo: quello presentato e' SEMPRE quello che
l'ospite ha in mano, dalla rotta della prenotazione o dalle due pagine che ne fanno uno loro.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se un ospite non prenota, non paga o non cancella, la premessa manca
     e l'esame si ferma ROSSO («NON ESEGUITO»), senza scrivere la casella;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDelleRecensioniNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_recensioni.py
    python collaudi/esame_recensioni.py --guasto non-pagata     <- deve diventare ROSSO
    python collaudi/esame_recensioni.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import base64
import datetime
import html.parser
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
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
from piano import BLOCCHI  # noqa: E402

BLOCCO = 6
MARCA = "una recensione la scrive solo chi ha soggiornato davvero"
COMANDO = "python collaudi/esame_recensioni.py --scrivi"
SLUG, ALTRA, LONTANA = "casa-recensioni", "casa-accanto", "casa-a-ovest"
SEGRETO_WEBHOOK = "whsec_banco"
NOTTI = 2
VOTO, VOTO_BASSO, VOTO_ALTRA = 4, 1, 5      # due voti sulla stessa casa: la media non e' tonda
TESTO = "Casa pulita, torneremo volentieri"

GUASTI = {
    "non-pagata": "la rotta non chiede piu' se la prenotazione e' stata pagata",
    "prima-del-soggiorno": "il diritto di recensire non aspetta piu' la partenza",
    "pagina-muta": "le pagine non dicono piu' come verifichiamo le recensioni",
    # i cinque che la chat che non l'ha scritto ha fatto passare sotto il primo esame (28/12)
    "dal-giorno-di-arrivo": "si recensisce dal giorno dell'arrivo e non da quello della partenza",
    "firma-non-controllata": "un diritto con la firma sbagliata vale lo stesso",
    "riga-nascosta": "la media c'e' nella pagina ma il browser non la mostra",
    "voti-di-altre-case": "la media di un annuncio conta anche i voti dati a un'altra casa",
    "archivio-guasto": "se non si sa se la prenotazione e' pagata, la recensione entra",
    # il difetto VERO trovato la sera stessa da quella chat, e curato (voce 420)
    "qualunque-gettone": "il pass della porta vale come diritto di recensire",
    # le rotture che quella chat ha fatto passare sotto il secondo esame
    "chiuse-ammesse": "recensisce chi non ha pagato in tempo e chi e' stato annullato dall'host",
    "diritto-eterno": "il diritto di recensire non scade mai",
    "media-gonfiata": "la media mostrata e' il voto piu' alto",
    # il difetto VERO trovato dalla terza porta: le due pagine ce l'avevano (voce 423)
    "ora-del-server": "il giorno della partenza comincia all'ora del server, non della casa",
}

NON_GUARDA = (
    "chi paga e non si presenta: per il sistema la prenotazione e' pagata e conclusa",
    "l'email dopo il soggiorno, e il modulo dei voti premuto in un browser: delle due pagine si "
    "guarda quando si aprono e che diritto danno (il resto in `test_pagina_recensione.py`)",
    "la prenotazione pagata in struttura: qui si paga tutto online",
    "se il testo di una recensione e' vero, offensivo o comprato: si verifica CHI scrive",
    "il disegno della finestra dell'annuncio nella home: si controlla che la riga ci sia e che "
    "la frase arrivi tradotta, non si apre un browser",
    "una riga nascosta in altri modi: foglio di stile, colore dello sfondo, trasparente, a "
    "grandezza zero, fuori dallo schermo, dentro un riquadro chiuso (`details`, `dialog`) o "
    "dentro video, canvas, iframe, datalist e svg. Si riconoscono solo `hidden`, "
    "`display:none`, `visibility:hidden` e i pezzi che un browser non mostra mai",
    "una prenotazione cancellata finita oltre le prime 500 della casa "
    "(`test_recensione_purga.py`)",
    "da quando la casella scade: `fase83_server` sta in un altro blocco, e se cambia lui lo vede "
    "solo la guardia nella suite, che rifa' questo esame a ogni richiesta di unione",
    "il sito in produzione: il server di questo esame gira sul computer che lo lancia",
)


class PremessaMancante(Exception):
    """Il banco non ha costruito lo stato: non c'e' niente da giudicare."""


def condizione(blocchi=None):
    """Il testo ESATTO della casella, trovato per MARCA. Se non e' una sola ci si ferma."""
    blocchi = BLOCCHI if blocchi is None else blocchi
    trovate = [c for b in blocchi if b["ordine"] == BLOCCO for c in b["finito_quando"]
               if MARCA in " ".join(str(c).split())]
    if len(trovate) != 1:
        raise LookupError("nel blocco %d le caselle che dicono «%s» sono %d, non 1: non si "
                          "indovina quale spuntare" % (BLOCCO, MARCA, len(trovate)))
    return trovate[0]


def _pretendi(vero, cosa):
    if not vero:
        raise PremessaMancante(cosa)


def _stripe_finto(indirizzo, corpo, _intestazioni):
    """Stripe che risponde sempre bene: qui si giudicano le recensioni, non i pagamenti."""
    if not corpo and "/checkout/sessions/" in indirizzo:
        return {"id": indirizzo.rsplit("/", 1)[-1], "payment_status": "paid"}
    return {"url": "https://stripe.invalid/cs", "id": "cs_banco"}


def _sistema(cartella):
    from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
    import dataclasses
    archivi = {f.name: os.path.join(cartella, f.name[3:] + ".db")
               for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
    return crea_sistema(ConfigCasaVIP(
        abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
        commissione_bps=1000, psp_bps=300, stripe_secret_key="sk_test_banco",
        stripe_webhook_secret=SEGRETO_WEBHOOK, stripe_success_url="https://banco.invalid/ok",
        stripe_cancel_url="https://banco.invalid/ko", **archivi))


class Sito:
    """Il server vero, acceso su una porta effimera, e il modo di parlargli."""

    def __init__(self, sistema):
        from fase83_server import servi
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            porta = s.getsockname()[1]
        self.base = "http://127.0.0.1:%d" % porta
        self._apri = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        threading.Thread(target=servi, args=(sistema,), daemon=True, kwargs={
            "host": "127.0.0.1", "porta": porta, "host_key": "hk", "admin_key": "ak",
            "base_url": self.base, "cartella_statica": os.path.join(REPO, "deploy")}).start()
        scadenza = time.monotonic() + 60        # e' un tetto: si esce appena il server risponde
        while time.monotonic() < scadenza:
            try:
                self.testo("/robots.txt")
                return
            except OSError:
                time.sleep(0.1)
        raise PremessaMancante("il server non si e' acceso")

    def testo(self, percorso, corpo=None, intestazioni=None):
        dati = corpo.encode("utf-8") if isinstance(corpo, str) else None
        richiesta = urllib.request.Request(
            self.base + percorso, data=dati,
            headers={"Content-Type": "application/json", **(intestazioni or {})})
        try:
            with self._apri(richiesta, timeout=30) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def json(self, percorso, corpo=None, intestazioni=None):
        stato, testo = self.testo(percorso, None if corpo is None else json.dumps(corpo),
                                  intestazioni)
        try:
            return stato, json.loads(testo)
        except ValueError:
            return stato, {}


def _pubblica(sito):
    """Un host con tre case: la seconda serve a vedere se i voti si mescolano, la terza se l'ora
    e' quella della casa: a New York la mezzanotte non e' quella di questo computer ne' della CI."""
    from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
    stato, c = sito.json("/api/host/registrazione", {
        "email": "host@banco-recensioni.it", "password": "passwordlunga1",
        "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
        "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
    _pretendi(stato == 201, "l'host non si registra: %s %s" % (stato, c))
    chi = {"X-Host-Token": c["token"]}
    oggi = datetime.date.today()
    for slug, dove in ((SLUG, {"citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG"}),
                       (ALTRA, {"citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC2DEFG"}),
                       (LONTANA, {"citta": "New York", "paese": "US"})):
        stato, c = sito.json("/api/host/pubblica", {
            "slug": slug, "titolo": "Casa delle recensioni", **dove,
            "prezzo_notte_cents": 10000, "capacita": 2}, chi)
        _pretendi(stato in (200, 201), "l'annuncio non va online: %s %s" % (stato, c))
        stato, c = sito.json("/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": oggi.isoformat(),
            "a": (oggi + datetime.timedelta(days=60)).isoformat(),
            "unita_totali": 1, "prezzo_netto_cents": 10000}, chi)
        _pretendi(stato == 200, "le notti non si aprono: %s %s" % (stato, c))
    return chi


def _prenota(sito, fra_giorni, nome, slug=SLUG):
    arrivo = datetime.date.today() + datetime.timedelta(days=fra_giorni)
    stato, p = sito.json("/api/concierge/quote", {
        "alloggio_id": slug, "check_in": arrivo.isoformat(),
        "check_out": (arrivo + datetime.timedelta(days=NOTTI)).isoformat(), "party": 2})
    _pretendi(p.get("quote_token"), "%s: niente preventivo: %s %s" % (nome, stato, p))
    stato, b = sito.json("/api/concierge/book", {
        "quote_token": p["quote_token"], "email": "%s@banco-recensioni.it" % nome})
    _pretendi(b.get("diritto_recensione") and b.get("riferimento"),
              "%s: la prenotazione non da' il diritto di recensire: %s %s" % (nome, stato, b))
    return {**b, "quote_token": p["quote_token"]}


def _paga(sito, sistema, b):
    from fase87_stripe_webhook import firma_di_test
    rif = b["riferimento"]
    corpo = json.dumps({"type": "checkout.session.completed", "data": {"object": {
        "id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
    sito.testo("/api/payments/webhook", corpo, {
        "Stripe-Signature": firma_di_test(corpo, SEGRETO_WEBHOOK, int(time.time()))})
    _pretendi((sistema.pagamenti_pendenti.info(rif) or {}).get("stato") == "pagato",
              "la prenotazione non risulta pagata")


def _recensisci(sito, diritto, voto=VOTO):
    stato, r = sito.json("/api/recensioni", {"token": diritto, "voto": voto, "testo": TESTO,
                                             "lingua": "it"})
    return stato, r.get("motivo", r.get("errore")), bool(r.get("verificata"))


def _diritti_in_pagina(sito, voucher, quando):
    """Il diritto che ognuna delle due pagine dell'ospite ha dentro, aperta a quell'ora."""
    fuori = {}
    with mock.patch("time.time", return_value=quando):
        for pagina in ("recensione", "voucher"):
            stato, testo = sito.testo("/%s/%s" % (pagina, urllib.parse.quote(voucher)))
            _pretendi(stato == 200, "la pagina /%s non si apre: %s" % (pagina, stato))
            trovato = re.search(r'"tok": "([^"]+)"', testo)
            fuori[pagina] = trovato.group(1) if trovato else ""
    return fuori


def _con_la_data_ritoccata(diritto):
    """Lo stesso diritto, leggibile e valido in tutto, con «da quando» cambiato e la firma VECCHIA.
    Cambiare una lettera a caso non basta: il testo non si legge piu' e il rifiuto arriva da li',
    anche con la firma non controllata."""
    corpo, firma = diritto.split(".")
    dati = {**json.loads(base64.urlsafe_b64decode(corpo)), "nbf": 1}
    return base64.urlsafe_b64encode(json.dumps(dati).encode("utf-8")).decode("ascii") + "." + firma


class _Lettore(html.parser.HTMLParser):
    """Tiene il testo che il browser mostra. I commenti HTML cadono da soli."""
    MUTI = {"head", "script", "style", "template", "noscript"}
    SENZA_FINE = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                  "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.testo, self._aperti = [], []       # gli elementi aperti, e se nascondono

    def handle_starttag(self, tag, attrs):
        if tag not in self.SENZA_FINE:
            a = dict(attrs)
            stile = "".join((a.get("style") or "").lower().split())
            self._aperti.append((tag, tag in self.MUTI or "hidden" in a or "display:none" in stile
                                 or "visibility:hidden" in stile))

    def handle_endtag(self, tag):
        while any(tag == t for t, _ in self._aperti) and self._aperti.pop()[0] != tag:
            pass                                # chiude anche quelli lasciati aperti dentro

    def handle_data(self, data):
        if not any(nasconde for _, nasconde in self._aperti):
            self.testo.append(data)


def _si_legge(pagina):
    """Quello che una persona legge: senza testata, script, pezzi nascosti ed etichette HTML."""
    lettore = _Lettore()
    lettore.feed(pagina)
    lettore.close()
    return " ".join(" ".join(lettore.testo).split())


def _applica(guasto):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import fase59_concierge
    import fase63_recensioni
    import fase83_server
    if guasto == "non-pagata":
        dove, nome = fase83_server.RouterHTTP, "_recensione_ammessa"
        rotto = lambda _s, _t: True  # noqa: E731
    elif guasto == "prima-del-soggiorno":
        dove, nome = fase63_recensioni.EmettitoreDiritto, "emetti"
        sano = dove.emetti
        rotto = lambda s, p, a, non_prima_ts=None: sano(s, p, a)  # noqa: E731
    elif guasto == "pagina-muta":
        dove, nome, testi = fase83_server, "_ui", fase83_server._ui
        rotto = lambda k, l: "" if k == "recensioni_verifica" else testi(k, l)  # noqa: E731
    elif guasto == "dal-giorno-di-arrivo":
        dove, nome, sera = fase83_server, "_mezzanotte_checkout", fase83_server._mezzanotte_checkout
        rotto = lambda giorno, fuso="": sera(giorno, fuso) - NOTTI * 86400  # noqa: E731
    elif guasto == "firma-non-controllata":
        dove, nome = fase59_concierge, "hmac"
        rotto = types.SimpleNamespace(new=dove.hmac.new, compare_digest=lambda _a, _b: True)
    elif guasto == "riga-nascosta":
        dove, nome, vista = fase83_server, "pagina_alloggio_html", fase83_server.pagina_alloggio_html
        rotto = lambda *a: vista(*a).replace("<p>Recensioni:", "<p hidden>Recensioni:")  # noqa: E731
    elif guasto == "voti-di-altre-case":
        dove, nome = fase63_recensioni.RegistroRecensioni, "riepilogo"
        una = dove.riepilogo

        def rotto(s, slug):
            conti = [una(s, casa) for casa in {slug, SLUG, ALTRA}]
            voti = sum(c["conteggio"] for c in conti)
            somma = sum(c["media_centesimi"] * c["conteggio"] for c in conti)
            return {**una(s, slug), "conteggio": voti,
                    "media_centesimi": somma // voti if voti else 0}
    elif guasto == "archivio-guasto":
        dove, nome = fase83_server.RouterHTTP, "_recensione_ammessa"
        chiede = dove._recensione_ammessa

        def rotto(s, token):
            try:
                return chiede(s, token)
            except Exception:
                return True
    elif guasto in ("qualunque-gettone", "diritto-eterno"):
        dove, nome = fase63_recensioni.RegistroRecensioni, "invia"
        scrive = dove.invia

        def rotto(s, token, *a, **k):
            dati = s._firma.decodifica(token)
            if dati and guasto == "qualunque-gettone":
                dati["tipo"] = fase63_recensioni.TIPO_DIRITTO
            elif dati:
                dati.pop("exp", None)
            return scrive(s, s._firma.codifica(dati) if dati else token, *a, **k)
    elif guasto == "chiuse-ammesse":
        dove, nome = fase83_server.RouterHTTP, "_recensione_ammessa"
        chiede = dove._recensione_ammessa

        def rotto(s, token):
            rif = (s._sys.firma.decodifica(token) or {}).get("prenotazione_id")
            stato = (s._sys.pagamenti_pendenti.info(rif) or {}).get("stato")
            return stato in ("scaduto", "cancellata_host") or chiede(s, token)
    elif guasto == "media-gonfiata":
        dove, nome = fase63_recensioni.RegistroRecensioni, "riepilogo"
        una = dove.riepilogo
        rotto = lambda s, slug: {**una(s, slug), "media_centesimi": VOTO * 100}  # noqa: E731
    elif guasto == "ora-del-server":
        dove, nome = fase83_server, "_mezzanotte_checkout"

        def rotto(partenza, _fuso=""):
            return int(datetime.datetime.fromisoformat(partenza).timestamp())
    else:
        return lambda: None
    originale = getattr(dove, nome)
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    from fase61_localizzazione import LINGUE_SUPPORTATE
    sistema = _sistema(cartella)
    sito = Sito(sistema)
    host = _pubblica(sito)
    pagamenti = sistema.pagamenti_pendenti
    scade = _prenota(sito, 5, "scade")
    non_paga = _prenota(sito, 10, "nonpaga")
    annullata = _prenota(sito, 15, "annullata")
    cancella = _prenota(sito, 20, "cancella")
    scontenta = _prenota(sito, 25, "scontenta")
    soggiorna = _prenota(sito, 30, "soggiorna")
    accanto = _prenota(sito, 30, "accanto", ALTRA)
    a_ovest = _prenota(sito, 30, "aovest", LONTANA)
    for pagante in (annullata, cancella, scontenta, soggiorna, accanto, a_ovest):
        _paga(sito, sistema, pagante)
    stato, c = sito.json("/api/concierge/cancella", {"voucher_token": cancella["voucher_token"]})
    _pretendi(stato == 200, "la cancellazione non riesce: %s %s" % (stato, c))
    stato, c = sito.json("/api/host/cancella", {"riferimento": annullata["riferimento"]}, host)
    _pretendi(pagamenti.info(annullata["riferimento"])["stato"] == "cancellata_host",
              "l'host non annulla: %s %s" % (stato, c))
    pagamenti.scadi(scade["riferimento"])       # il gesto del giro che chiude chi non paga in tempo
    _pretendi(pagamenti.info(scade["riferimento"])["stato"] == "scaduto", "il posto non scade")

    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    diritto = soggiorna["diritto_recensione"]
    anello("chi ha pagato non recensisce PRIMA della partenza", _recensisci(sito, diritto),
           (400, "troppo_presto", False))
    altri = {nome: g for nome, g in soggiorna.items()       # tutto cio' che l'ospite ha firmato da noi
             if nome != "diritto_recensione" and sistema.firma.decodifica(g)}
    _pretendi({"quote_token", "smart_pass", "voucher_token"} <= set(altri),
              "l'ospite non ha i gettoni attesi: %s" % sorted(altri))
    anello("...nemmeno con un altro dei gettoni che ha in mano",
           {nome: _recensisci(sito, g) for nome, g in altri.items()},
           {nome: (400, "diritto_non_valido", False) for nome in altri})
    sera = datetime.datetime.combine(       # le 21 di Greenwich: a Roma e' sera, non mezzanotte
        datetime.date.today() + datetime.timedelta(days=30 + NOTTI - 1), datetime.time(21),
        datetime.timezone.utc)
    sistema.recensioni._now = lambda: int(sera.timestamp())
    anello("...ne' DURANTE il soggiorno, fino all'ultima sera", _recensisci(sito, diritto),
           (400, "troppo_presto", False))
    # le due pagine dell'ospite fanno un diritto loro: l'ultima sera a New York, alle 23, qui la
    # partenza e' gia' cominciata; un'ora e un minuto dopo e' cominciata anche la'
    undici = int(datetime.datetime.combine(
        datetime.date.today() + datetime.timedelta(days=30 + NOTTI - 1), datetime.time(23),
        zoneinfo.ZoneInfo("America/New_York")).timestamp())
    voucher = a_ovest["voucher_token"]
    in_anticipo = _diritti_in_pagina(sito, voucher, undici)
    sistema.recensioni._now = lambda: undici
    anello("...nemmeno col diritto che danno le pagine, all'ora della casa",
           {p: _recensisci(sito, d, VOTO_ALTRA)[0] if d else "chiusa" for p, d in in_anticipo.items()},
           {"recensione": "chiusa", "voucher": "chiusa"})
    sistema.recensioni._now = lambda: undici + 3660
    puntuale = _diritti_in_pagina(sito, voucher, undici + 3660)
    anello("...che si aprono quando la partenza comincia la'",
           [_recensisci(sito, puntuale[p], VOTO_ALTRA) for p in ("recensione", "voucher")],
           [(201, "", True), (409, "gia_recensita", False)])
    sistema.recensioni._now = lambda: int(sera.timestamp()) + 92 * 86400
    anello("tre mesi dopo la partenza il diritto e' scaduto", _recensisci(sito, diritto),
           (400, "diritto_scaduto", False))

    dopo = int(time.time()) + 40 * 86400            # partiti tutti, diritti non ancora scaduti
    sistema.recensioni._now = lambda: dopo
    rifiuto = (402, "prenotazione_non_pagata", False)
    anello("chi non ha pagato non recensisce", _recensisci(sito, non_paga["diritto_recensione"]),
           rifiuto)
    anello("chi ha cancellato non recensisce", _recensisci(sito, cancella["diritto_recensione"]),
           rifiuto)
    anello("chi non ha pagato in tempo non recensisce",
           _recensisci(sito, scade["diritto_recensione"]), rifiuto)
    anello("chi e' stato annullato dall'host non recensisce",
           _recensisci(sito, annullata["diritto_recensione"]), rifiuto)
    _pretendi(pagamenti.rimuovi(cancella["riferimento"]),
              "la riga del pagamento cancellato non si toglie")
    anello("...nemmeno quando la riga del suo pagamento non c'e' piu'",
           _recensisci(sito, cancella["diritto_recensione"]), rifiuto)
    with mock.patch.object(sistema.inventario, "elenco_prenotazioni", side_effect=OSError("disco")):
        anello("...e se allora non si legge nemmeno l'archivio delle notti",
               _recensisci(sito, cancella["diritto_recensione"]),
               (503, "service_unavailable", False))
    anello("un diritto ritoccato non vale", _recensisci(sito, _con_la_data_ritoccata(diritto)),
           (400, "diritto_non_valido", False))
    with mock.patch.object(pagamenti, "info", side_effect=OSError("disco")):
        anello("se l'archivio dei pagamenti non si legge nessuno recensisce",
               _recensisci(sito, non_paga["diritto_recensione"]),
               (503, "service_unavailable", False))
    pubblica = "/api/recensioni/" + SLUG
    stato, r = sito.json(pubblica)
    anello("dopo tutti i rifiuti non e' stato scritto niente",
           (stato, (r.get("riepilogo") or {}).get("conteggio"),
            "Recensioni:" in _si_legge(sito.testo("/alloggio/" + SLUG)[1])), (200, 0, False))

    anello("chi ha pagato e soggiornato recensisce", _recensisci(sito, diritto), (201, "", True))
    anello("...anche per dire che e' andata male",
           _recensisci(sito, scontenta["diritto_recensione"], VOTO_BASSO), (201, "", True))
    anello("una sola recensione per prenotazione", _recensisci(sito, diritto),
           (409, "gia_recensita", False))
    altra = _recensisci(sito, accanto["diritto_recensione"], VOTO_ALTRA)
    _pretendi(altra[0] == 201, "la casa accanto non riceve il suo voto: %s" % (altra,))
    _, r = sito.json(pubblica)
    voci = r.get("recensioni") or []
    anello("si leggono tutte dall'annuncio, senza il codice della prenotazione",
           (sorted(v.get("voto") for v in voci), TESTO in json.dumps(voci, ensure_ascii=False),
            [b["riferimento"] in json.dumps(r) for b in (soggiorna, scontenta)]),
           ([VOTO_BASSO, VOTO], True, [False, False]))

    from fase83_server import ETICHETTE_UI
    frasi = ETICHETTE_UI["recensioni_verifica"]
    stato, pagina = sito.testo("/alloggio/" + SLUG)
    letto = _si_legge(pagina)
    anello("la pagina dell'annuncio mostra la media e dice come le verifichiamo",
           (stato, "Recensioni: %.2f / 5 (2)" % ((VOTO + VOTO_BASSO) / 2) in letto,
            frasi["it"] in letto),
           (200, True, True))
    _, casa = sito.testo("/")
    righe = [x for x in casa.splitlines() if "t('recensioni_verifica')" in x
             and not x.strip().startswith(("//", "*", "<!--"))]
    tradotte = {(sito.json("/api/i18n?lang=" + lg)[1].get("ui") or {}).get("recensioni_verifica")
                for lg in LINGUE_SUPPORTATE}
    anello("la finestra dell'annuncio lo dice in ogni lingua del sito",
           (len(righe), tradotte), (1, {frasi.get(lg) for lg in LINGUE_SUPPORTATE} - {None, ""}))
    anello("...e sono frasi diverse, una per lingua", len(tradotte), len(LINGUE_SUPPORTATE))

    anello("la recensione sopravvive a un riavvio",
           _sistema(cartella).recensioni.riepilogo(SLUG)["conteggio"], 2)
    return anelli


def giudica(anelli):
    """(tiene, denominatore, motivo). Zero anelli non e' un verde: e' un esame non eseguito."""
    if not anelli:
        return False, 0, "NON ESEGUITO: nessun anello misurato"
    rossi = [nome for nome, tiene, _ in anelli if not tiene]
    return not rossi, len(anelli), "; ".join(rossi)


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
    cartella = tempfile.mkdtemp(prefix="esame_recensioni_")
    rimetti = _applica(args.guasto)
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.object(fase182_riconciliazione, "_fetch_reale",
                                  lambda *_a: {"data": [], "has_more": False}), \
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

    print("⭐ L'ESAME DELLE RECENSIONI — dal preventivo alla pagina dell'annuncio")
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
