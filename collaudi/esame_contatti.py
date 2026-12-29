# -*- coding: utf-8 -*-
"""⭐ L'ESAME DEI CONTATTI — chi ha bisogno di noi ci trova, e qualcuno lo sa (Blocco 5).

La casella: «chiunque -- ospite, host, autorita' -- trova come contattarci e riceve una risposta».
Qui si percorre dalle ROTTE, su un server acceso davvero (HTTP, archivi su file), e si guarda la
posta che esce: un ospite legge la pagina dei contatti, segnala un annuncio e riceve la decisione;
un altro paga, scrive all'host dal voucher, riceve la risposta e il giorno dell'arrivo segnala un
problema. Un messaggio salvato che nessuno viene a sapere vale come un messaggio mai scritto.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se l'ospite non prenota o non paga la premessa manca e l'esame si
     ferma ROSSO («NON ESEGUITO»), senza scrivere la casella;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDeiContattiNonPuoBARARE` in `test_pipeline_ci.py`.

⛔ IL PASSAGGIO A CLAUDE. La casella lo chiede («prima un agente stretto sul suo compito, poi
Claude»), e nel prodotto non e' collegato. Finche' il testo della casella lo chiede, quell'anello
e' ROSSO e si dice: non si toglie da qui, lo decide il fondatore in `collaudi/piano.py`.

COME SI USA
    python collaudi/esame_contatti.py
    python collaudi/esame_contatti.py --guasto host-non-avvisato     <- deve nominare quell'anello
    python collaudi/esame_contatti.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import datetime
import html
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
import urllib.error
import urllib.request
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
from esame_recensioni import _si_legge  # noqa: E402
from piano import BLOCCHI  # noqa: E402

BLOCCO = 5
MARCA = "trova come contattarci e riceve una risposta"
CHIEDE_CLAUDE = "poi Claude"
ANELLO_CLAUDE = "dopo l'agente automatico il caso passa a Claude"
COMANDO = "python collaudi/esame_contatti.py --scrivi"
SLUG = "casa-contatti"
SEGRETO_WEBHOOK = "whsec_banco"
HOST, OSPITE, CHI_SEGNALA, NOI = ("host@banco-contatti.it", "ospite@banco-contatti.it",
                                  "segnala@banco-contatti.it", "avvisi@banco-contatti.it")
DIFFICOLTA = (("it", "sono chiuso fuori e l'host non risponde"),
              ("en", "I am locked out and the host is not answering"))

GUASTI = {
    "pagina-senza-gestore": "la pagina dei contatti non porta piu' i dati di chi gestisce il sito",
    "segnalazione-muta": "una segnalazione si salva e non avvisa nessuno",
    "chat-che-non-capisce": "la chat automatica non riconosce piu' chi e' in difficolta'",
    "host-non-avvisato": "un messaggio in chat si salva e chi lo riceve non lo sa (voce 308)",
    "soldi-non-fermi": "«Segnala un problema» non ferma piu' il bonifico all'host",
    # rotture provate su una copia il 28/12: il primo esame restava com'era con tutte e sei
    "dati-nascosti": "email, dati e modulo ci sono nella pagina ma il browser non li mostra",
    "modulo-nel-vuoto": "il modulo dei contatti manda la segnalazione a una porta che non esiste",
    "qualunque-chiave": "le segnalazioni le legge e le decide chi manda una chiave qualunque",
    "email-senza-strada": "l'email del messaggio non porta dove si risponde",
    "frase-dell-altro": "l'email dice all'host quello che va detto all'ospite, e viceversa",
    "un-avviso-e-basta": "dopo il primo messaggio in chat non si avvisa piu' nessuno",
}

# (pagina, porta che il suo pulsante deve chiamare, quante volte): le stesse porte provate qui.
# Il voucher si aggiunge in corsa, perche' il suo indirizzo porta il codice dell'ospite.
PULSANTI = (("/", "api('/api/chatbot'", 1),
            ("/contatti", "fetch('/api/segnalazioni'", 1),
            ("/host.html", "post('/api/messaggi'", 2))
PULSANTI_VOUCHER = (("fetch('/api/voucher/messaggio'", 1), ("call('/api/garanzia/contesta'", 1))

NON_GUARDA = (
    "se il pulsante si preme davvero: non si apre un browser, si controlla che la pagina chiami "
    "la stessa porta provata qui",
    "la foto di prova mandata dal voucher e le due email nello stesso quarto d'ora "
    "(`TestUnMessaggioInChatAvvisaChiLoRiceve`)",
    "in quanto tempo una PERSONA risponde: si misura che l'avviso parta e a chi arriva",
    "se l'email arriva davvero in casella: qui la posta e' finta e si guarda cosa esce",
    "il Telegram dell'host: per i messaggi in chat l'avviso e' solo per email",
    "le risposte della chat nelle altre lingue: oggi risponde in italiano o in inglese",
    "se i dati del gestore sono ancora quelli veri al registro delle imprese",
    "il sito in produzione: il server di questo esame gira sul computer che lo lancia",
)


class PremessaMancante(Exception):
    """Il banco non ha costruito lo stato: non c'e' niente da giudicare."""


class Posta:
    """La posta che esce: si conserva, non si spedisce."""

    def __init__(self):
        self.lettere = []

    def invia(self, destinatario, oggetto, corpo_html):
        self.lettere.append((destinatario, oggetto, corpo_html))
        return True

    def arrivata(self, destinatario, *parole, quante=1):
        """Una lettera con TUTTE le parole. Partono da un filo a parte: si aspetta, con un tetto."""
        scadenza = time.monotonic() + 10
        while time.monotonic() < scadenza:
            if sum(a == destinatario and all(p in o + c for p in parole)
                   for a, o, c in list(self.lettere)) >= quante:
                return True
            time.sleep(0.05)
        return False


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
    """Stripe che risponde sempre bene: qui si giudicano i contatti, non i pagamenti."""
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
        stripe_cancel_url="https://banco.invalid/ko", email_alert=NOI, **archivi))


class Sito:
    """Il server vero, acceso su una porta effimera, e il modo di parlargli."""

    def __init__(self, sistema):
        from fase83_server import servi
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            porta = s.getsockname()[1]
        self.base = "http://127.0.0.1:%d" % porta
        self.biglietti = []     # i cookie che il server da' a chi si registra: aprono `/host.html`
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
                self.biglietti += [b.split(";")[0] for b in r.headers.get_all("Set-Cookie") or []]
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
    from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
    stato, c = sito.json("/api/host/registrazione", {
        "email": HOST, "password": "passwordlunga1", "accetta_termini": True,
        "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
        "versione": CONTRATTO_HOST_VERSIONE})
    _pretendi(stato == 201, "l'host non si registra: %s %s" % (stato, c))
    chi = {"X-Host-Token": c["token"]}
    stato, c = sito.json("/api/host/pubblica", {
        "slug": SLUG, "titolo": "Casa dei contatti", "citta": "Roma", "paese": "IT",
        "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 10000, "capacita": 2}, chi)
    _pretendi(stato in (200, 201), "l'annuncio non va online: %s %s" % (stato, c))
    oggi = datetime.date.today()
    stato, c = sito.json("/api/host/disponibilita_range", {
        "alloggio_id": SLUG, "da": oggi.isoformat(),
        "a": (oggi + datetime.timedelta(days=60)).isoformat(),
        "unita_totali": 1, "prezzo_netto_cents": 10000}, chi)
    _pretendi(stato == 200, "le notti non si aprono: %s %s" % (stato, c))
    return chi


def _prenota_e_paga(sito, sistema):
    from fase87_stripe_webhook import firma_di_test
    arrivo = datetime.date.today() + datetime.timedelta(days=10)
    stato, p = sito.json("/api/concierge/quote", {
        "alloggio_id": SLUG, "check_in": arrivo.isoformat(),
        "check_out": (arrivo + datetime.timedelta(days=2)).isoformat(), "party": 2})
    _pretendi(p.get("quote_token"), "niente preventivo: %s %s" % (stato, p))
    stato, b = sito.json("/api/concierge/book", {"quote_token": p["quote_token"],
                                                 "email": OSPITE, "lang": "it"})
    _pretendi(b.get("voucher_token") and b.get("riferimento"),
              "l'ospite non prenota: %s %s" % (stato, b))
    rif = b["riferimento"]
    corpo = json.dumps({"type": "checkout.session.completed", "data": {"object": {
        "id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
    sito.testo("/api/payments/webhook", corpo, {
        "Stripe-Signature": firma_di_test(corpo, SEGRETO_WEBHOOK, int(time.time()))})
    _pretendi((sistema.pagamenti_pendenti.info(rif) or {}).get("stato") == "pagato",
              "la prenotazione non risulta pagata")
    _pretendi((sistema.garanzia.stato(rif) or {}).get("stato") == "in_garanzia",
              "i soldi dell'host non sono in garanzia")
    return b


def _applica(guasto):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import fase139_chatbot_guest
    import fase205_segnalazioni
    import fase83_server
    import fase86_email
    pagina, lettera = fase205_segnalazioni.pagina_contatti_html, fase86_email.corpo_messaggio_html
    avvisa, avvisati = fase83_server.RouterHTTP._avvisa_messaggio, set()
    if guasto == "pagina-senza-gestore":
        dove, nome = fase205_segnalazioni, "pagina_contatti_html"
        rotto = lambda lg, g: pagina(lg, dict(g, indirizzo="", piva=""))  # noqa: E731
    elif guasto == "dati-nascosti":
        dove, nome = fase205_segnalazioni, "pagina_contatti_html"
        rotto = lambda lg, g: pagina(lg, g).replace("<section", "<section hidden")  # noqa: E731
    elif guasto == "modulo-nel-vuoto":
        dove, nome = fase205_segnalazioni, "pagina_contatti_html"
        rotto = lambda lg, g: pagina(lg, g).replace("/api/segnalazioni", "/api/niente")  # noqa: E731
    elif guasto == "qualunque-chiave":
        dove, nome = fase83_server.RouterHTTP, "_auth_admin"
        rotto = lambda _s, h: any(k.lower() == "x-admin-key" for k in h)  # noqa: E731
    elif guasto == "email-senza-strada":
        dove, nome = fase86_email, "corpo_messaggio_html"
        rotto = lambda cod, _link, lg, **k: lettera(cod, "https://banco.invalid/", lg, **k)  # noqa: E731
    elif guasto == "frase-dell-altro":
        dove, nome = fase86_email, "corpo_messaggio_html"

        def rotto(cod, link, lg, *, dall_ospite):
            return lettera(cod, link, lg, dall_ospite=not dall_ospite)
    elif guasto == "un-avviso-e-basta":
        dove, nome = fase83_server.RouterHTTP, "_avvisa_messaggio"

        def rotto(s, rif, host_id):
            if (rif, host_id) not in avvisati:
                avvisati.add((rif, host_id))
                avvisa(s, rif, host_id)
    elif guasto == "segnalazione-muta":
        dove, nome, spedisci = fase83_server, "_spedisci_email", fase83_server._spedisci_email

        def rotto(prov, dest, oggetto, corpo, template="", riferimento=""):
            if template != "segnalazione_avviso":
                spedisci(prov, dest, oggetto, corpo, template, riferimento)
    elif guasto == "chat-che-non-capisce":
        dove, nome = fase139_chatbot_guest, "classifica_intento"
        rotto = lambda _t: "sconosciuto"  # noqa: E731
    elif guasto == "host-non-avvisato":
        dove, nome = fase83_server.RouterHTTP, "_avvisa_messaggio"
        rotto = lambda _s, _r, _h: None  # noqa: E731
    elif guasto == "soldi-non-fermi":
        dove, nome = fase83_server, "_bonifico_fermato"
        rotto = lambda _p, _r: True  # noqa: E731
    else:
        return lambda: None
    originale = getattr(dove, nome)
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def _la_pagina(sito, anello):
    from fase185_testi_legali import GESTORE
    from fase205_segnalazioni import LINGUE, testo
    dati = [GESTORE[k] for k in ("ragione_sociale", "indirizzo", "piva", "email")]
    mancano, frasi = [], set()
    for lg in LINGUE:
        stato, pagina = sito.testo("/contatti?lang=" + lg)
        letto = _si_legge(pagina)
        frasi.add(testo("punto", lg))
        if stato != 200 or 'href="mailto:%s"' % GESTORE["email"] not in pagina \
                or not all(x in letto for x in dati + [testo("punto", lg), testo("s_titolo", lg)]):
            mancano.append(lg)
    anello("la pagina dei contatti dice chi siamo, dove scriverci e il punto di contatto unico, "
           "in ogni lingua del sito", (mancano, len(frasi)), ([], len(LINGUE)))
    _, casa = sito.testo("/")
    anello("ci si arriva dal fondo della home e da ogni annuncio",
           [bool(re.search(r'<a id="%s"[^>]*href="/contatti' % x, casa))
            for x in ("footContatti", "mSegnala")], [True, True])


def _la_segnalazione(sito, sistema, posta, anello):
    corpo = {"tipo": "truffa", "dove": sito.base + "/alloggio/" + SLUG, "nome": "Chi Segnala",
             "motivo": "La casa delle foto non esiste a questo indirizzo.",
             "email": CHI_SEGNALA, "buona_fede": True, "lang": "it"}
    stato, r = sito.json("/api/segnalazioni", corpo)
    ident = r.get("id") or "-"
    anello("chi segnala un annuncio riceve la conferma col numero",
           (stato, posta.arrivata(CHI_SEGNALA, ident)), (201, True))
    anello("...e noi lo sappiamo subito", posta.arrivata(NOI, ident), True)
    anello("una segnalazione senza motivo si rifiuta e lo dice",
           sito.json("/api/segnalazioni", dict(corpo, motivo="no")),
           (422, {"errore": "motivo_troppo_corto"}))
    decisione = {"id": ident, "esito": "accolta", "sospendi": SLUG,
                 "motivazione": "Le foto sono di un'altra casa: l'annuncio si ferma."}
    anello("chi non e' dei nostri non legge e non decide, ne' senza chiave ne' con una sbagliata",
           [(sito.json("/api/admin/segnalazioni", None, k)[0],
             sito.json("/api/admin/segnalazioni/decidi", decisione, k)[0])
            for k in ({}, {"X-Admin-Key": "sbagliata"})], [(401, 401)] * 2)
    stato, _ = sito.json("/api/admin/segnalazioni/decidi", decisione, {"X-Admin-Key": "ak"})
    anello("accolta: l'annuncio si ferma, e chi segnala e l'host ricevono il motivo",
           (stato, sito.testo("/alloggio/" + SLUG)[0],
            posta.arrivata(CHI_SEGNALA, "Le foto sono di"), posta.arrivata(HOST, "Le foto sono di")),
           (200, 404, True, True))


def _la_chat_automatica(sito, anello):
    visti = []
    for lg, frase in DIFFICOLTA:
        _, r = sito.json("/api/chatbot", {"testo": frase, "lang": lg})
        detto = r.get("risposta") or ""
        visti.append((r.get("intento"), [x for x in ("voucher", "112", {
            "it": "nessuna persona", "en": "nobody"}[lg], {"it": "Contatti", "en": "Contact"}[lg])
            if x not in detto]))
    anello("la chat automatica riconosce chi e' in difficolta', dice che da li' non avvisa nessuno "
           "e manda dove c'e' una persona", visti, [("contatto", [])] * len(DIFFICOLTA))


def _l_ospite_e_l_host(sito, sistema, posta, chi, b, anello):
    from fase59_concierge import codice_prenotazione
    from fase86_email import T, oggetto
    vt, rif, codice = b["voucher_token"], b["riferimento"], codice_prenotazione(b["riferimento"])
    nuovo, testi = oggetto("ms_ogg", "it"), ["Sono chiuso fuori", "Arrivo subito", "Ancora fuori"]
    all_host, all_ospite = [html.escape(T(k, "it") % codice) for k in ("ms_ospite", "ms_host")]
    pannello, voucher = sito.base + "/host.html", sito.base + "/voucher/" + vt
    _, pagina = sito.testo("/voucher/" + vt)
    entrato = {"Cookie": "; ".join(sito.biglietti)}
    visti = [(p, sito.testo(p, None, entrato)[1].count(porta)) for p, porta, _ in PULSANTI]
    anello("i pulsanti delle pagine chiamano le stesse porte provate qui",
           (visti, [pagina.count(porta) for porta, _ in PULSANTI_VOUCHER]),
           ([(p, n) for p, _, n in PULSANTI], [n for _, n in PULSANTI_VOUCHER]))
    stato, _ = sito.json("/api/voucher/messaggio", {"voucher_token": vt, "testo": testi[0]})
    anello("l'ospite scrive all'host dal voucher e l'host riceve un'email che porta al pannello",
           (stato, posta.arrivata(HOST, nuovo, all_host, pannello)), (201, True))
    stato, _ = sito.json("/api/messaggi", {"prenotazione_id": rif, "guest_id": "ospite",
                                           "testo": testi[1]}, chi)
    anello("l'host risponde e l'ospite riceve un'email col suo voucher",
           (stato, posta.arrivata(OSPITE, nuovo, all_ospite, voucher)), (201, True))
    with mock.patch("time.time", return_value=time.time() + 1800):
        stato, _ = sito.json("/api/voucher/messaggio", {"voucher_token": vt, "testo": testi[2]})
    anello("mezz'ora dopo l'ospite riscrive e l'host lo sa di nuovo",
           (stato, posta.arrivata(HOST, nuovo, quante=2)), (201, True))
    _, m = sito.json("/api/voucher/messaggi?voucher_token=" + vt)
    anello("tutti i messaggi si rileggono", [x.get("testo") for x in m.get("messaggi") or []], testi)
    anello("nelle email c'e' il codice della prenotazione, non il testo del messaggio",
           [(codice in c, any(t in c for t in testi)) for _, o, c in posta.lettere if o == nuovo],
           [(True, False)] * len(testi))

    problema = {"voucher_token": vt, "motivo": "non si entra in casa"}
    fuori_tempo = sito.json("/api/garanzia/contesta", problema)[0]
    nella_finestra = int(sistema.garanzia.stato(rif)["sblocco_auto_ts"]) - 3600
    with mock.patch("time.time", return_value=float(nella_finestra)):
        stato, _ = sito.json("/api/garanzia/contesta", problema)
    anello("all'arrivo «Segnala un problema» ferma i soldi dell'host (prima dell'arrivo no)",
           (fuori_tempo, stato, sistema.garanzia.stato(rif)["stato"], sistema.payout.stato_di(rif)),
           (409, 200, "contestato", "trattenuto"))
    anello("...e a noi arriva la richiesta di decidere",
           posta.arrivata(NOI, "Controversia aperta"), True)


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    sistema = _sistema(cartella)
    posta = sistema.email_provider = Posta()
    sito = Sito(sistema)
    chi = _pubblica(sito)
    b = _prenota_e_paga(sito, sistema)

    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    _la_pagina(sito, anello)
    _la_chat_automatica(sito, anello)
    _l_ospite_e_l_host(sito, sistema, posta, chi, b, anello)
    _la_segnalazione(sito, sistema, posta, anello)      # per ultima: sospende l'annuncio
    rinato = _sistema(cartella)
    anello("messaggi e segnalazioni sopravvivono a un riavvio",
           (len(rinato.messaggistica.thread(b["riferimento"], "ospite")),
            [s["stato"] for s in rinato.segnalazioni.elenco()]), (3, ["accolta"]))
    if CHIEDE_CLAUDE in " ".join(condizione().split()):
        anello(ANELLO_CLAUDE, "non collegato nel prodotto", "collegato")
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
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 5). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    import fase182_riconciliazione
    from fase85_pagamenti_stripe import ProviderStripe
    cartella = tempfile.mkdtemp(prefix="esame_contatti_")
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

    print("⭐ L'ESAME DEI CONTATTI — chi ha bisogno di noi ci trova, e qualcuno lo sa")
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
