# -*- coding: utf-8 -*-
"""⭐ L'ESAME DEI BONIFICI ALL'HOST — quale prenotazione, quanto, quando, a che punto (Blocco 7).

La casella: l'host legge ogni bonifico col suo dettaglio: quale prenotazione, quanto, quando e'
partito, a che punto e', e gli stessi numeri li dice Stripe.
Qui gli host si iscrivono e pubblicano, gli ospiti prenotano e pagano, il giro orario chiude le
garanzie e fa partire i bonifici, su un server acceso davvero (HTTP, archivi su file). Stripe e'
finto ma tiene un SUO libro (bonifici, versamenti in banca, movimenti) e un SUO orologio, giorni
avanti al nostro: un numero o un'ora presi da noi non possono sembrare i suoi. Lo stesso bonifico
passa per tutte le tappe, e a ogni tappa la pagina vera (`host.html`, eseguita con node) riceve la
risposta vera del server.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se una prenotazione non risulta pagata, un bonifico non parte o node
     manca, la premessa manca e l'esame si ferma ROSSO («NON ESEGUITO»), senza scrivere niente;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDeiBonificiDellHostNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_bonifici_host.py
    python collaudi/esame_bonifici_host.py --guasto ora-nostra   <- deve nominare quell'anello
    python collaudi/esame_bonifici_host.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import datetime
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import scheda  # noqa: E402
from esame_contatti import PremessaMancante, _pretendi, _stripe_finto, giudica  # noqa: E402
from esame_regali import Banco  # noqa: E402
from piano import BLOCCHI  # noqa: E402

BLOCCO = 7
MARCA = "l'host legge ogni bonifico col suo dettaglio"
COMANDO = "python collaudi/esame_bonifici_host.py --scrivi"
LINGUE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
MESI = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
        "settembre", "ottobre", "novembre", "dicembre")
GIORNO = 86400

GUASTI = {
    "numeri-nostri": "quando Stripe tace, l'host legge la nostra cifra come se fosse la sua",
    "ora-nostra": "la partenza e' l'ora in cui l'abbiamo scritta noi, non quella di Stripe",
    "quello-di-un-altro": "col numero giusto un host legge il bonifico di un altro",
    "scambiato": "il dettaglio prende da Stripe il primo bonifico del conto, non il suo",
    "silenzio-arrivato": "se Stripe tace il bonifico risulta arrivato",
    "prima-dei-dieci-giorni": "un versamento appena pagato vale gia' come arrivato in banca",
    "totale-zoppo": "l'elenco perde un bonifico",
    "ricerca-cieca": "la ricerca per codice torna tutti i bonifici, qualunque cosa si scriva",
    "codice-inventato": "l'host legge un codice diverso da quello che ha l'ospite",
    "errore-come-vuoto": "un archivio che non si legge sembra «nessun bonifico»",
    "conto-muto": "un conto Stripe non finito non viene detto",
    "fermo-muto": "un bonifico fermato da noi si legge come uno che parte da solo",
    "rifatto-muto": "un versamento fallito e forse rifatto si legge come fallito e basta",
    "diverso-muto": "se Stripe dice un'altra cifra nessuno lo fa notare",
    "giro-cieco": "il giro orario non guarda piu' dove sono i bonifici partiti",
    "pagina-senza-stripe": "la pagina tiene per se' la cifra che dice Stripe",
    "pagina-arrivato": "la pagina scrive «arrivato» di un versamento fallito",
    "pagina-errore-vuoto": "la pagina scrive «nessun incasso» quando il server ha un guasto",
}

NON_GUARDA = (
    "lo Stripe vero e quello di prova: qui Stripe e' finto, e fa quello che c'e' scritto nella sua "
    "documentazione",
    "le valute senza centesimi, i fusi orari e la data d'arrivo gia' passata (`test_app_js.py`)",
    "la penale restituita, il bonifico pagato a mano e quello fermo per una contestazione, la partita "
    "IVA o i dati fiscali che mancano (`test_fase83_server.py`)",
    "quando un bonifico puo' partire: lo decidono le regole dei soldi, che hanno le loro prove",
    "la pagina disegnata: le sue funzioni si eseguono, non si apre un browser ne' un telefono",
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


def _applica(guasto):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import test_app_js
    from fase83_server import RouterHTTP
    from fase101_stripe_connect import ProviderConnect
    from fase131_payout_dashboard import PayoutDashboard
    pagina, leggi = PayoutDashboard.pagina_host, test_app_js._leggi
    dettaglio, righe = RouterHTTP._host_bonifico, RouterHTTP._bonifici_di_chi_chiede
    versamento, chiede = ProviderConnect.stato_versamento, RouterHTTP._dettaglio_da_stripe

    def nel_dettaglio(cambia):
        def rotto(s, query, headers):
            stato, corpo = dettaglio(s, query, headers)
            if corpo.get("stripe"):
                cambia(corpo, corpo["bonifico"], corpo["stripe"])
            return stato, corpo
        return RouterHTTP, "_host_bonifico", rotto

    def da_stripe(cambia):
        def rotto(s, *a, **k):
            esito = versamento(s, *a, **k)
            cambia(esito)
            return esito
        return ProviderConnect, "stato_versamento", rotto

    def nella_pagina(vecchio, nuovo):
        def rotto(nome):
            testo = leggi(nome)
            _pretendi(nome != "host.html" or vecchio in testo, "nella pagina non c'e' «%s»" % vecchio)
            return testo.replace(vecchio, nuovo)
        return test_app_js, "_leggi", rotto

    def di_chiunque(s, host_id, *, rif=None, **k):
        riga = s.info(rif) if rif else None
        return pagina(s, riga["host_id"] if riga else host_id, rif=rif, **k)

    def zoppa(s, host_id, **k):
        intera = pagina(s, host_id, **k)
        return intera if k.get("rif") or k.get("cerca") else dict(intera, righe=intera["righe"][:-1])

    def vuota(s, host_id, **k):
        try:
            return pagina(s, host_id, **k)
        except Exception:
            return {"totale": 0, "righe": []}

    def inventato(s, *a, **k):
        hid, p, errore = righe(s, *a, **k)
        for r in (p or {}).get("righe", ()):
            r["codice"] = "BVIP-" + r["riferimento"][-9:].upper()
        return hid, p, errore

    def fermo_muto(s, *a, **k):
        hid, p, errore = righe(s, *a, **k)
        for r in (p or {}).get("righe", ()):
            r["aspetta"] = "" if r["aspetta"] == "controllo" else r["aspetta"]
        return hid, p, errore

    def il_primo(s, conto, _rif):
        connect = s._sys.connect
        libro = connect._fetch_get(connect.TRANSFERS + "?destination=" + conto, {})["data"]
        return chiede(s, conto, libro[-1]["metadata"]["riferimento"])

    dove, nome, rotto = {
        "numeri-nostri": lambda: nel_dettaglio(lambda c, b, s: s["stato"] or s.update(
            importo_cents=b["importo_cents"], valuta=b["valuta"])),
        "ora-nostra": lambda: nel_dettaglio(lambda c, b, s: s.update(partito_ts=b["ts"])),
        "diverso-muto": lambda: nel_dettaglio(lambda c, b, s: c.update(combacia=True)),
        "quello-di-un-altro": lambda: (PayoutDashboard, "pagina_host", di_chiunque),
        "totale-zoppo": lambda: (PayoutDashboard, "pagina_host", zoppa),
        "ricerca-cieca": lambda: (PayoutDashboard, "pagina_host",
                                  lambda s, host_id, **k: pagina(s, host_id, **dict(k, cerca=""))),
        "errore-come-vuoto": lambda: (PayoutDashboard, "pagina_host", vuota),
        "codice-inventato": lambda: (RouterHTTP, "_bonifici_di_chi_chiede", inventato),
        "fermo-muto": lambda: (RouterHTTP, "_bonifici_di_chi_chiede", fermo_muto),
        "scambiato": lambda: (RouterHTTP, "_dettaglio_da_stripe", il_primo),
        "silenzio-arrivato": lambda: da_stripe(
            lambda e: e["stato"] or e.update(stato="arrivato", motivo="")),
        "rifatto-muto": lambda: da_stripe(lambda e: e.update(forse_ripartito=False)),
        "prima-dei-dieci-giorni": lambda: (ProviderConnect, "GIORNI_ESITO_PAYOUT", 0),
        "conto-muto": lambda: (RouterHTTP, "_stato_conto_stripe", lambda _s, _conto: "pronto"),
        "giro-cieco": lambda: (RouterHTTP, "_segui_bonifici_in_viaggio", lambda _s: 0),
        "pagina-senza-stripe": lambda: nella_pagina("if(s.importo_cents) voci.push(", "if(false) voci.push("),
        "pagina-arrivato": lambda: nella_pagina("fallito:'bon_f_fal'", "fallito:'bon_f_arr'"),
        "pagina-errore-vuoto": lambda: nella_pagina("if(d.errore || mancano)", "if(false)"),
    }.get(guasto, lambda: (None, "", None))()
    if dove is None:
        return lambda: None
    originale = dove.__dict__[nome]
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def _incassi(indirizzo, corpo, intestazioni):
    """La parte di Stripe che incassa dagli ospiti: ogni pagamento ha il suo addebito. Senza, il
    bonifico all'host aspetta (voce 414) e qui non ci sarebbe niente da misurare."""
    if not corpo and "/payment_intents/" in indirizzo:
        pagamento = urllib.parse.urlsplit(indirizzo).path.rsplit("/", 1)[-1]
        return {"id": pagamento, "status": "succeeded", "latest_charge": "ch_" + pagamento[3:]}
    return _stripe_finto(indirizzo, corpo, intestazioni)


class _Orologio:
    """L'ora di Stripe: la nostra, `avanti` secondi piu' in la'. Il resto e' il modulo `time`."""
    avanti = 0

    def time(self):
        return time.time() + self.avanti

    def __getattr__(self, nome):
        return getattr(time, nome)


class _Stripe:
    """Uno Stripe finto col suo libro. Le forme sono quelle di `_StripeDeiVersamenti` in
    `test_fase101_stripe_connect.py`, prese dalle letture vere e dalla documentazione."""

    def __init__(self):
        self.orologio, self.muto = _Orologio(), False
        self.conti, self.bonifici, self.versamenti, self.inattesi = {}, [], [], []

    def adesso(self):
        return int(self.orologio.time())

    def __call__(self, url, corpo, intestazioni):
        if self.muto:
            raise TimeoutError("The read operation timed out")
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query if corpo is None else corpo.decode("utf-8")))
        conto, dal = intestazioni.get("Stripe-Account"), int(q.get("created[gte]", 0))
        if corpo is None and u.path.startswith("/v1/accounts/"):
            return dict(self.conti[u.path.rsplit("/", 1)[-1]])
        if corpo is None and u.path.startswith("/v1/transfers/"):
            return next(dict(b) for b in self.bonifici if u.path.endswith("/" + b["id"]))
        if corpo is None and u.path in ("/v1/transfers", "/v1/payouts", "/v1/balance_transactions"):
            dati = ([b for b in self.bonifici if b["destination"] == q.get("destination")
                     and b["created"] >= dal] if u.path == "/v1/transfers" else
                    [v for v in self.versamenti if v["conto"] == conto and v["created"] >= dal]
                    if u.path == "/v1/payouts" else
                    [m for v in self.versamenti if v["id"] == q.get("payout") and v["conto"] == conto
                     for m in v["movimenti"]])
            return {"object": "list", "data": [dict(d) for d in reversed(dati)], "has_more": False}
        if corpo is not None and u.path == "/v1/accounts":
            nuovo = "acct_BANCO%d" % (len(self.conti) + 1)
            self.conti[nuovo] = {"id": nuovo, "payouts_enabled": False, "details_submitted": False}
            return dict(self.conti[nuovo])
        if corpo is not None and u.path == "/v1/account_links":
            return {"url": "https://stripe.invalid/collega"}
        if corpo is not None and u.path == "/v1/transfers":
            n = len(self.bonifici) + 1
            self.bonifici.append({
                "id": "tr_BANCO%d" % n, "object": "transfer", "amount": int(q["amount"]),
                "currency": q["currency"], "destination": q["destination"],
                "metadata": {"riferimento": q["metadata[riferimento]"]}, "created": self.adesso() + n,
                "destination_payment": "py_BANCO%d" % n, "reversed": False, "amount_reversed": 0})
            return dict(self.bonifici[-1])
        self.inattesi.append(url)
        raise ValueError("chiamata inattesa")

    def del_soggiorno(self, rif):
        """Il bonifico di quella prenotazione, letto nel libro di Stripe."""
        suoi = [b for b in self.bonifici if b["metadata"]["riferimento"] == rif]
        _pretendi(len(suoi) == 1, "su Stripe i bonifici della prenotazione sono %d" % len(suoi))
        return suoi[0]

    def versa(self, bonifico, stato, fra_giorni, ritorno="", spiegato=True):
        """Un versamento dal conto dell'host alla sua banca, atteso `fra_giorni`. `ritorno`: contiene
        i soldi tornati da uno fallito; `spiegato=False`: a mano, Stripe non ne elenca i movimenti."""
        n = len(self.versamenti) + 1
        fonte = {"source": bonifico["destination_payment"]} if not ritorno else {}
        self.versamenti.append({
            "id": "po_BANCO%d" % n, "object": "payout", "status": stato, "automatic": spiegato,
            "reconciliation_status": "completed" if spiegato else "not_applicable",
            "created": self.adesso(), "failure_code": None, "failure_balance_transaction": None,
            "arrival_date": self.adesso() // GIORNO * GIORNO + fra_giorni * GIORNO,
            "conto": bonifico["destination"],
            "movimenti": [dict(fonte, id=ritorno or "txn_BANCO%d" % n)] if spiegato else []})
        return self.versamenti[-1]

    @staticmethod
    def rifiuta(versamento):
        """La banca lo rifiuta: i soldi tornano nel saldo con un movimento loro, che si restituisce."""
        versamento.update(status="failed", failure_code="account_closed",
                          failure_balance_transaction="txn_ritorno_" + versamento["id"])
        return versamento["failure_balance_transaction"]


class _BancoDeiBonifici(Banco):
    """Il banco dei regali (iscrizione, casa, soggiorno pagato) col router del server in mano, per
    chiamare il giro orario, e le foto di quello che l'host legge a ogni tappa."""

    def __init__(self, cartella, stripe):
        import fase83_server
        vera, router = fase83_server.crea_router, []

        def spia(*a, **k):
            router.append(vera(*a, **k))
            return router[-1]

        with mock.patch.object(fase83_server, "crea_router", spia):
            super().__init__(cartella)
        self.router, self.stripe, self.foto = router[-1], stripe, []
        self.registro_bonifici = os.path.join(cartella, "payout.db")
        _pretendi(os.path.exists(self.registro_bonifici), "il registro dei bonifici non e' un file")

    def host(self, nome):
        """Un host con partita IVA confermata (gli ospiti gli pagano online)."""
        host_id, chi = self.iscrivi(nome)
        self.impresa(host_id)
        return host_id, chi

    def casa(self, chi, titolo):
        self.quante += 1
        slug = "casa-bonifici-%d" % self.quante
        stato, c = self.sito.json("/api/host/pubblica", {
            "slug": slug, "titolo": titolo, "citta": "Milano", "paese": "IT",
            "cin": "IT015146B4ABC1D%03d" % self.quante, "prezzo_notte_cents": 10000, "capacita": 2,
            "paga_in_struttura": True}, chi)
        _pretendi(stato == 201, "la casa non va online: %s %s" % (stato, c))
        stato, c = self.sito.json("/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": self.oggi.isoformat(),
            "a": (self.oggi + datetime.timedelta(days=15)).isoformat(),
            "unita_totali": 1, "prezzo_netto_cents": 10000}, chi)
        _pretendi(stato == 200, "le date non si aprono: %s %s" % (stato, c))
        return slug

    def passa(self, giorni):
        """Passano i giorni, per Stripe e per chi gli chiede a che punto e' un versamento."""
        self.stripe.orologio.avanti += giorni * GIORNO

    def leggi(self, percorso, chi):
        """Quello che risponde il server, senza le risposte di Stripe ricordate per un minuto."""
        self.router._dettagli_stripe.clear()
        self.router.__dict__.pop("_stato_stripe_ricordato", None)
        return self.sito.json(percorso, None, chi)

    def elenco(self, chi, cerca=""):
        return self.leggi("/api/host/bonifici?page=1&cerca=" + urllib.parse.quote(cerca), chi)

    def dettaglio(self, chi, rif):
        return self.leggi("/api/host/bonifico?rif=" + urllib.parse.quote(rif), chi)

    def fotografa(self, tappa, chi, rif, frase):
        """L'elenco e il dettaglio di adesso, tenuti per la pagina. `frase`: il testo che l'host deve
        leggere a questa tappa, scritto a mano qui. -> (stato nell'elenco, corpo del dettaglio)."""
        elenco, corpo = self.elenco(chi)[1], self.dettaglio(chi, rif)[1]
        dove = [n for n, r in enumerate(elenco.get("bonifici", ())) if r["riferimento"] == rif]
        self.foto.append({"tappa": tappa, "frase": frase, "adesso": self.stripe.adesso(),
                          "riga": dove[0] if dove else -1, "corpo": corpo, "risposte": {
                              "/api/host/bonifici?page=1&cerca=": elenco,
                              "/api/host/bonifico?rif=" + rif: corpo}})
        return elenco["bonifici"][dove[0]]["stato"] if dove else "", corpo


def _euro(centesimi):
    return "€ %d.%02d" % divmod(centesimi, 100)


def _giorno(ts):
    g = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return "%d %s %d" % (g.day, MESI[g.month - 1], g.year)


def _la_pagina(b, anello, numeri):
    """Le foto date alle funzioni vere di `host.html`: l'elenco si carica, la riga si apre."""
    from test_app_js import TestOgniBonificoColSuoDettaglio
    copione = """const tappe = %s, letto = {};
  let quale; risponde = p => quale.risposte[p] || {errore: 'percorso_inatteso'};
  for (const lingua of %s) { LANG = lingua; letto[lingua] = [];
    for (quale of tappe) {
      Date.now = () => quale.adesso * 1000;
      await caricaBonifici(1);
      const box = document.getElementById('bon_lista'), riga = box.figli[quale.riga];
      if (riga) { riga.open = true; await riga.ontoggle(); }
      letto[lingua].push([testo(box.innerHTML), riga ? testo(riga.lastElementChild.innerHTML) : '',
                          quale.frase ? T(quale.frase) : '']);
    } }
  return letto;""" % (json.dumps(b.foto), json.dumps(LINGUE))
    try:
        letto = TestOgniBonificoColSuoDettaglio()._esegui("it", copione, fuso="UTC")
    except unittest.SkipTest as e:
        raise PremessaMancante("la pagina non si puo' eseguire: %s" % e) from e
    except AssertionError as e:
        anello("la pagina dell'host si esegue senza errori", str(e)[-300:], "")
        return
    storte = []
    for lingua in LINGUE:
        frasi = {}
        for f, (_elenco, aperto, frase) in zip(b.foto, letto[lingua]):
            if f["frase"] and not (frase and frase != f["frase"] and aperto.startswith(frase)):
                storte.append("%s, %s: %s" % (lingua, f["tappa"], aperto[:90]))
            frasi.setdefault(frase, set()).add(f["frase"])
        storte += ["%s: una frase sola per %s" % (lingua, sorted(k)) for k in frasi.values() if len(k) > 1]
    anello("a ogni tappa la pagina dice, in tutte le lingue, a che punto e' quel bonifico", storte, [])
    mancano = []
    for f, (_elenco, aperto, _frase) in zip(b.foto, letto["it"]):
        for scritta in numeri.get(f["tappa"], ()):
            if scritta not in aperto:
                mancano.append("%s: manca «%s» in: %s" % (f["tappa"], scritta, aperto[:200]))
    anello("aperto un bonifico, la pagina scrive la cifra nostra, quella di Stripe, il suo numero e i "
           "giorni di partenza e d'arrivo", mancano, [])
    guasto = letto["it"][[f["tappa"] for f in b.foto].index("archivio rotto")][0]
    anello("con un archivio che non si legge la pagina mostra un guasto, non «nessun incasso»",
           guasto[:2], "⚠️")


def misura(cartella, stripe):
    """Gli anelli della casella, in ordine: [(nome, tiene, dettaglio)]."""
    import fase83_server
    b = _BancoDeiBonifici(cartella, stripe)
    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "atteso %r, visto %r" % (atteso, visto)))

    # due case dello stesso host e una di un altro: tre soggiorni pagati, tre cifre diverse
    anna, a = b.host("anna")
    _bruno, altro = b.host("bruno")
    soggiorni = []
    for chi, titolo, tra, notti in ((a, "Casa del faro", 5, 2), (a, "Casa del bosco", 9, 3),
                                    (altro, "Casa del ponte", 6, 4)):
        q, pren = b.soggiorno(b.casa(chi, titolo), tra, notti, in_struttura=False)
        voucher = b.sito.testo("/voucher/" + urllib.parse.quote(pren["voucher_token"]))[1]
        codice = re.search(r"BVIP-[0-9A-Z]{4}-[0-9A-Z]{4}", voucher)
        _pretendi(codice, "sul voucher dell'ospite il codice non si legge")
        soggiorni.append({"riferimento": pren["riferimento"], "codice": codice.group(),
                          "alloggio": titolo, "importo_cents": q["netto_host_cents"], "valuta": "EUR",
                          "check_in": (b.oggi + datetime.timedelta(days=tra)).isoformat(),
                          "check_out": (b.oggi + datetime.timedelta(days=tra + notti)).isoformat()})
    faro, bosco, ponte = soggiorni
    _pretendi(len({s["importo_cents"] for s in soggiorni}) == 3, "le tre cifre non sono diverse")

    stato, elenco = b.elenco(a)
    _pretendi(stato == 200, "l'elenco dei bonifici non si apre: %s" % stato)
    visti = sorted(({k: r[k] for k in faro} for r in elenco["bonifici"]), key=lambda r: r["check_in"])
    anello("di ogni bonifico l'host legge la casa, le date, la cifra e il codice che l'ospite ha sul "
           "voucher", visti, [faro, bosco])
    riquadro = b.sito.json("/api/host/payout", None, a)[1]["payout"]
    anello("le cifre dell'elenco, sommate, sono quelle del riquadro dei suoi soldi",
           sum(r["importo_cents"] for r in elenco["bonifici"]), sum(riquadro.get("EUR", {}).values()))
    anello("col codice che ha in mano l'ospite, l'host trova quel bonifico e solo quello",
           [[r["riferimento"] for r in b.elenco(a, s["codice"])[1]["bonifici"]] for s in soggiorni],
           [[faro["riferimento"]], [bosco["riferimento"]], []])

    # i soggiorni finiscono: la garanzia si chiude e il giro orario vuole pagare, ma manca Stripe
    b.passa(20)
    b.router._sblocca_garanzie_scadute(ora_ts=stripe.adesso())
    rif, secondo = faro["riferimento"], bosco["riferimento"]
    motivi = [b.fotografa("senza Stripe", a, rif, "bon_p_conto")[1]["bonifico"]["aspetta"]]
    stato, c = b.sito.json("/api/host/stripe_link", None, a)
    conto = c.get("account_id", "")
    _pretendi(stato == 200 and conto in stripe.conti, "l'host non collega Stripe: %s %s" % (stato, c))
    motivi.append(b.fotografa("conto non finito", a, rif, "bon_p_conto")[1]["bonifico"]["aspetta"])
    stripe.conti[conto]["details_submitted"] = True
    motivi.append(b.fotografa("Stripe controlla", a, rif, "bon_p_str")[1]["bonifico"]["aspetta"])
    stripe.muto = True
    motivi.append(b.fotografa("conto muto", a, rif, "bon_p_boh")[1]["bonifico"]["aspetta"])
    stripe.muto, stripe.conti[conto]["payouts_enabled"] = False, True
    motivi.append(b.fotografa("pronto a partire", a, rif, "bon_f_mat")[1]["bonifico"]["aspetta"])
    anello("finche' il bonifico non parte l'host legge che cosa si aspetta: il conto Stripe, che lo "
           "finisca, che Stripe lo controlli", motivi, ["conto", "conto", "stripe_controlla", "non_lo_so", ""])

    # la riga dice piu' di quello che gli spetta: il giro non paga, e il freno (voce 457) lo scrive
    registro, giusta = b.sistema.payout, faro["importo_cents"]
    _pretendi(registro.imposta_importo(rif, giusta + 1000), "l'importo del bonifico non cambia")
    b.router._ritenta_bonifici_fermi()
    fermi = registro.fermi_aperti()
    _pretendi([f["chi"] for f in fermi] == [rif], "il freno non ha fermato quel bonifico: %s" % fermi)
    visto = [b.fotografa("lo controlliamo noi", a, rif, "bon_p_noi")[1]["bonifico"]["aspetta"],
             sum(t["metadata"]["riferimento"] == rif for t in stripe.bonifici)]
    _pretendi(registro.imposta_importo(rif, giusta) and registro.fermo_guardato(fermi[0]["id"]),
              "il conto rimesso a posto non si segna guardato")
    visto.append(b.dettaglio(a, rif)[1]["bonifico"]["aspetta"])
    anello("se i suoi conti non tornano il bonifico non parte, e l'host legge che lo stiamo "
           "controllando noi finche' una persona ha guardato", visto, ["controllo", 0, ""])

    # partono
    b.router._ritenta_bonifici_fermi()
    libro = {r: stripe.del_soggiorno(r) for r in (rif, secondo)}
    risposte = [b.fotografa("partito", a, rif, "bon_f_saldo")[1], b.dettaglio(a, secondo)[1]]
    anello("partito: numero, cifra e ora sono quelli del libro di Stripe, di ogni bonifico i suoi",
           [(r["stripe"]["numero"], r["stripe"]["importo_cents"], r["stripe"]["valuta"],
             r["stripe"]["partito_ts"], r["stripe"]["nel_saldo"], r["combacia"]) for r in risposte],
           [(t["id"], t["amount"], "EUR", t["created"], True, True) for t in libro.values()])
    _pretendi([t["amount"] for t in libro.values()] == [faro["importo_cents"], bosco["importo_cents"]],
              "a Stripe non sono arrivate le cifre dell'elenco")
    anello("un altro host non lo vede, nemmeno col suo numero",
           [b.dettaglio(altro, rif)[0], [r["riferimento"] for r in b.elenco(altro)[1]["bonifici"]]],
           [404, [ponte["riferimento"]]])

    # il primo arriva in banca: in viaggio, pagato oggi, pagato da giorni
    b.passa(1)
    primo, punti = stripe.versa(libro[rif], "in_transit", 2), []
    for tappa, dopo, com_e, frase in (("in viaggio", 0, "in_transit", "bon_f_via"),
                                      ("pagato oggi", 2, "paid", "bon_f_via"),
                                      ("arrivato", 12, "paid", "bon_f_arr")):
        b.passa(dopo)
        primo["status"] = com_e
        b.router._segui_bonifici_in_viaggio()
        nell_elenco, corpo = b.fotografa(tappa, a, rif, frase)
        punti.append((nell_elenco, corpo["stripe"]["stato"], corpo["stripe"]["arrivo_ts"]))
    anello("in viaggio, pagato oggi, arrivato: il punto e il giorno sono quelli di Stripe, e «arrivato» "
           "si dice solo quando la banca non puo' piu' rifiutarlo", punti,
           [("in_transito", "in_viaggio", primo["arrival_date"]),
            ("in_transito", "in_viaggio", primo["arrival_date"]),
            ("pagato", "arrivato", primo["arrival_date"])])

    # il secondo torna indietro, forse riparte a mano, poi riparte davvero
    tornato = stripe.versa(libro[secondo], "paid", 1)
    b.passa(2)
    ritorno, punti = stripe.rifiuta(tornato), []
    with mock.patch.object(fase83_server.logger, "error") as gridi:
        for tappa, frase, prima in (
                ("fallito", "bon_f_fal", lambda: None),
                ("forse rifatto", "bon_f_rif",
                 lambda: stripe.versa(libro[secondo], "in_transit", 2, spiegato=False)),
                ("ripartito", "bon_f_via",
                 lambda: stripe.versa(libro[secondo], "in_transit", 2, ritorno=ritorno))):
            b.passa(1)
            prima()
            gridi.reset_mock()
            b.router._segui_bonifici_in_viaggio()
            corpo = b.fotografa(tappa, a, secondo, frase)[1]
            punti.append((corpo["stripe"]["stato"],
                          sum("NON ARRIVATO" in g.args[0] % g.args[1:] for g in gridi.call_args_list)))
    anello("se la banca lo rifiuta l'host lo legge e noi pure, a ogni giro; se forse e' gia' ripartito "
           "non lo si manda a cambiare IBAN", punti,
           [("fallito", 1), ("forse_ripartito", 1), ("in_viaggio", 0)])

    # quello che Stripe non dice, o dice diverso
    stripe.muto = True
    corpo = b.fotografa("Stripe tace", a, secondo, "bon_f_boh")[1]
    stripe.muto = False
    anello("se Stripe non risponde l'host legge «non lo so», senza numeri nostri al posto dei suoi",
           (corpo["stripe"], corpo["combacia"]),
           ({"stato": "", "numero": "", "nel_saldo": False, "importo_cents": 0, "valuta": "",
             "partito_ts": 0, "arrivo_ts": 0}, None))
    t, giusta = libro[secondo], libro[secondo]["amount"]
    t["amount"] = giusta - 100
    with mock.patch.object(fase83_server.logger, "error") as gridi:
        corpo = [b.fotografa("altra cifra", a, secondo, "bon_f_via")[1], b.dettaglio(a, secondo)[1]][0]
    anello("se Stripe dice un'altra cifra l'host le vede tutte e due, e noi lo leggiamo una volta sola",
           (corpo["bonifico"]["importo_cents"], corpo["stripe"]["importo_cents"], corpo["combacia"],
            sum("bonifico_diverso_su_stripe" in g.args[0] for g in gridi.call_args_list)),
           (giusta, giusta - 100, False, 1))
    t.update(amount=giusta, amount_reversed=giusta, reversed=True)
    punti = [b.fotografa("stornato", a, secondo, "bon_f_sto")[1]["stripe"]["stato"]]
    _pretendi(b.sistema.registro_host.imposta_stripe_account(anna, "acct_NUOVO"), "il conto non cambia")
    punti.append(b.fotografa("altro conto", a, rif, "bon_f_conto")[1]["stripe"]["stato"])
    anello("un bonifico stornato, o partito verso un conto che l'host ha poi cambiato, si dice com'e'",
           punti, ["stornato", "altro_conto"])

    # per ultimo: il registro dei bonifici che non si legge
    os.replace(b.registro_bonifici, b.registro_bonifici + ".vero")
    with open(b.registro_bonifici, "wb") as f:
        f.write(b"non e' un archivio" * 300)
    stati = [b.elenco(a)[0], b.dettaglio(a, rif)[0]]
    b.fotografa("archivio rotto", a, rif, "")
    anello("un registro che non si legge e' un guasto, non «nessun bonifico»", stati, [503, 503])
    _pretendi(not stripe.inattesi, "Stripe finto non sa rispondere a %s" % stripe.inattesi[:2])

    noi, partenza = _euro(faro["importo_cents"]), _giorno(libro[rif]["created"])
    arrivo, numero = _giorno(primo["arrival_date"]), libro[rif]["id"]
    _la_pagina(b, anello, {
        "senza Stripe": (noi,), "partito": (noi, numero, partenza),
        "in viaggio": (noi, numero, partenza, arrivo), "arrivato": (noi, numero, partenza, arrivo),
        "altra cifra": (_euro(giusta), _euro(giusta - 100), "⚠️")})
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 7). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    import fase101_stripe_connect
    from fase85_pagamenti_stripe import ProviderStripe
    connect, stripe = fase101_stripe_connect.ProviderConnect, _Stripe()
    cartella = tempfile.mkdtemp(prefix="esame_bonifici_host_")
    rimetti = _applica(args.guasto)
    print("⭐ L'ESAME DEI BONIFICI ALL'HOST — quale prenotazione, quanto, quando, a che punto")
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_incassi)), \
                mock.patch.object(connect, "_fetch_reale", lambda _s, u, c, i: stripe(u, c, i)), \
                mock.patch.object(connect, "_fetch_get_reale", lambda _s, u, i: stripe(u, None, i)), \
                mock.patch.object(fase101_stripe_connect, "time", stripe.orologio), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0",
                                             "PAGA_STRUTTURA_ATTIVO": "1"}):    # come in produzione
            anelli = misura(cartella, stripe)
    except PremessaMancante as e:
        print("⛔ PREMESSA MANCANTE: %s" % e)
        print("   Senza il banco non si misura niente: NON ESEGUITO, mai verde.")
        return 1
    finally:
        rimetti()
        shutil.rmtree(cartella, ignore_errors=True)
        logging.disable(logging.NOTSET)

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
