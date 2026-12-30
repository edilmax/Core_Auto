# -*- coding: utf-8 -*-
"""⭐ L'ESAME DEI REGALI — a chi arrivano, quando si usano, e se ci restiamo dentro (Blocco 4).

La casella: chi invita un host prende il suo credito solo dopo i giorni di soggiorno veri del nuovo
host; il nuovo host usa il suo dal quarto mese; dopo una penale l'ospite non riceve piu' credito; e
nessuna pagina, post o risposta della chat promette altro.
Qui gli host si iscrivono con l'invito, pubblicano, e gli ospiti prenotano, pagano e annullano su un
server acceso davvero (HTTP, archivi su file, Stripe finto), con la configurazione che
`main_casavip.py` da' alla produzione. Il giro dei premi e' quello del server, con l'orologio
spostato avanti fino alla fine dei soggiorni.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se un host non si iscrive, un soggiorno non risulta pagato o una penale
     non nasce, la premessa manca e l'esame si ferma ROSSO («NON ESEGUITO»), senza scrivere niente;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDeiRegaliNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_regali.py
    python collaudi/esame_regali.py --guasto premio-a-prenotazioni   <- deve nominare quell'anello
    python collaudi/esame_regali.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import dataclasses
import datetime
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import conti_stripe  # noqa: E402
import scheda  # noqa: E402
from esame_contatti import (PremessaMancante, Sito, _pretendi, _stripe_finto,  # noqa: E402
                            giudica)
from piano import BLOCCHI  # noqa: E402

BLOCCO = 4
MARCA = "i regali sono quelli decisi"
COMANDO = "python collaudi/esame_regali.py --scrivi"
PROVE_DEI_TESTI = "test_trasparenza_costi.TestIRegaliScrittiSonoQuelliDelMotore"
SEGRETO_WEBHOOK = "whsec_banco"
PIVA = "IT00000000002"

# scritti a mano dalla casella e dalla decisione del fondatore, NON presi dal motore che si giudica
PREMIO, BENVENUTO = 4000, 1000      # centesimi: a chi invita, e al nuovo host
GIORNI = 40                         # giorni di soggiorno veri prima del premio
PRIMI_GIORNI = 90                   # il quarto mese comincia dopo questi
PREZZO = 10000                      # centesimi a notte nel banco
AVVIO, FASE1 = 300, 800             # commissione su PREZZO: tariffa d'avvio, e dal quarto mese
BUONO_VECCHIO = 300                 # un codice dato prima, che sta dentro la commissione piena
RIPAGATO_DA = 5000                  # centesimi a notte da cui i due regali sono ripagati
MESI = 3                            # quanti mesi di costi fissi Stripe si contano nel caso peggiore

GUASTI = {
    "premio-a-prenotazioni": "il premio scatta alla terza prenotazione, come una volta",
    "cancellati-contano": "le notti annullate valgono come giorni di soggiorno",
    "soglia-corta": "bastano meno giorni di quelli decisi",
    "soggiorni-da-finire": "contano anche i soggiorni che non sono ancora finiti",
    "resi-contano": "contano anche i soggiorni i cui soldi sono tornati all'ospite",
    "banca-ignorata": "contano anche i pagamenti che la banca contesta",
    "premio-doppio": "a ogni giro chi ha invitato riprende il premio",
    "premio-gonfiato": "il premio e' dieci volte quello deciso",
    "benvenuto-subito": "il nuovo host spende il suo credito dal primo giorno",
    "benvenuto-mai": "il quarto mese non arriva mai",
    "pannello-muto": "il pannello non dice al nuovo host che cosa lo aspetta",
    "tecnica-scontata": "il credito dell'host si mangia anche la tariffa tecnica",
    "credito-viaggio-acceso": "chi annulla con una penale riceve di nuovo il credito",
    "codici-vecchi-buttati": "un codice dato prima non sconta piu' niente",
    "pagina-monca": "la pagina dell'host promette il premio e tace dopo quanti giorni",
}

NON_GUARDA = (
    "una notte sotto la cifra che l'anello dei conti scrive: li' i due regali costano piu' di quanto "
    "quei soggiorni hanno reso. E' commissione futura a cui si rinuncia, non denaro che esce",
    "le imposte su quello che ci resta, i rimborsi e le contestazioni della banca",
    "due conti della stessa persona che si invitano e si prenotano le notti da soli: si riconosce "
    "solo lo stesso conto (voce 448)",
    "un rimborso o una contestazione della banca arrivati dopo il premio: il premio resta",
    "i 5 euro della lista d'attesa, che hanno le loro prove (`test_fase158_domanda.py`)",
    "il secondo programma di inviti (`fase109`), che nessuna pagina mostra e che non si spende",
    "le pagine disegnate: i testi si leggono, non si apre un browser",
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
    import main_casavip
    from fase59_concierge import ProtocolloConcierge
    from fase76_viral_loop import ViralLoopEngine
    from fase83_server import RouterHTTP
    from fase162_pagamenti_pendenti import PagamentiPendenti
    from fase204_eventi_stripe import ArchivioEventiStripe
    notti = PagamentiPendenti.notti_concluse

    def righe(archivio, host_id, stato):
        con = archivio._apri()
        try:
            return con.execute("SELECT check_in, check_out FROM pendenti WHERE host_id=? AND "
                               "stato=?", (host_id, stato)).fetchall()
        finally:
            con.close()

    configurazione = {"soglia-corta": {"referral_soglia_giorni": GIORNI - 5},
                      "premio-gonfiato": {"referral_premio_cents": 10 * PREMIO},
                      "credito-viaggio-acceso": {"credito_viaggio_attivo": True}}
    if guasto in configurazione:
        dove, nome, vera = main_casavip, "config_da_ambiente", main_casavip.config_da_ambiente
        rotto = lambda: dataclasses.replace(vera(), **configurazione[guasto])  # noqa: E731
    elif guasto == "premio-a-prenotazioni":
        dove, nome = PagamentiPendenti, "notti_concluse"
        rotto = lambda s, h, *_a: GIORNI * (len(righe(s, h, "pagato")) >= 3)  # noqa: E731
    elif guasto == "cancellati-contano":
        dove, nome = PagamentiPendenti, "notti_concluse"
        giorno = datetime.date.fromisoformat
        rotto = lambda s, h, oggi, vale: notti(s, h, oggi, vale) + sum(  # noqa: E731
            (giorno(r[1]) - giorno(r[0])).days for r in righe(s, h, "rimborsato"))
    elif guasto == "soggiorni-da-finire":
        dove, nome = PagamentiPendenti, "notti_concluse"
        rotto = lambda s, h, oggi, vale: notti(  # noqa: E731
            s, h, oggi + datetime.timedelta(days=365), vale)
    elif guasto == "resi-contano":
        dove, nome = PagamentiPendenti, "notti_concluse"
        rotto = lambda s, h, oggi, _vale: notti(s, h, oggi, lambda *_a: True)  # noqa: E731
    elif guasto == "banca-ignorata":
        dove, nome, rotto = ArchivioEventiStripe, "pagamenti_contestati", lambda _s: set()
    elif guasto == "premio-doppio":
        dove, nome, vero = ViralLoopEngine, "invitati_senza_premio", \
            ViralLoopEngine.invitati_senza_premio

        def rotto(s, tipo="host"):
            con = s._apri()
            try:
                con.execute("UPDATE crediti SET motivo=motivo||'-vecchio' WHERE motivo LIKE "
                            "'referral_qualifica:%'")
                con.commit()
            finally:
                con.close()
            return vero(s, tipo)
    elif guasto == "benvenuto-subito":
        dove, nome, rotto = ViralLoopEngine, "_dal", lambda *_a: 0
    elif guasto == "benvenuto-mai":
        dove, nome, rotto = ViralLoopEngine, "_dal", lambda *_a: None
    elif guasto == "pannello-muto":
        dove, nome, rotto = ViralLoopEngine, "benvenuto_in_attesa", lambda *_a: (0, None)
    elif guasto == "tecnica-scontata":
        dove, nome = RouterHTTP, "_commissione_regalabile"
        rotto = staticmethod(lambda corpo: (corpo.get("commissione_cents", 0)
                                            + corpo.get("costo_pagamento_cents", 0)))
    elif guasto == "codici-vecchi-buttati":
        dove, nome, rotto = ProtocolloConcierge, "_sconto_credito", lambda *_a, **_k: (0, "")
    elif guasto == "pagina-monca":
        import test_trasparenza_costi
        dove, nome, leggi = test_trasparenza_costi, "_leggi", test_trasparenza_costi._leggi
        rotto = lambda file: (re.sub(r"(?<!\d)%d(?!\d)" % GIORNI, "", leggi(file))  # noqa: E731
                              if file == "deploy/host.html" else leggi(file))
    else:
        return lambda: None
    originale = dove.__dict__[nome]
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def _sistema(cartella):
    """Il sistema con la configurazione di PRODUZIONE (ambiente vuoto = i valori di serie), gli
    archivi nella cartella del banco e niente che esca dal computer."""
    import main_casavip
    from fase81_bootstrap_casavip import crea_sistema
    with mock.patch.dict(os.environ, {}, clear=True):
        config = main_casavip.config_da_ambiente()
    archivi = {f.name: os.path.join(cartella, f.name[3:] + ".db")
               for f in dataclasses.fields(config) if f.name.startswith("db_")}
    return crea_sistema(dataclasses.replace(
        config, segreto_hmac=b"S" * 32, con_geocoding=False, con_poi=False,
        stripe_secret_key="sk_test_banco", stripe_webhook_secret=SEGRETO_WEBHOOK,
        stripe_success_url="https://banco.invalid/ok", stripe_cancel_url="https://banco.invalid/ko",
        file_referral=os.path.join(cartella, "referral.json"), **archivi))


class Banco:
    """Gli host che invitano e pubblicano, e gli ospiti che prenotano, pagano e annullano."""

    def __init__(self, cartella):
        self.sistema = _sistema(cartella)
        self.sito = Sito(self.sistema)
        self.archivio = os.path.join(cartella, "registro_host.db")
        self.oggi, self.quante, self.avvisi = datetime.date.today(), 0, 0

    def avviso(self, tipo, oggetto):
        """Un avviso di Stripe, firmato, alla porta del server."""
        from fase87_stripe_webhook import firma_di_test
        self.avvisi += 1
        corpo = json.dumps({"id": "evt_%d" % self.avvisi, "type": tipo, "data": {"object": oggetto}})
        stato, _testo = self.sito.testo("/api/payments/webhook", corpo, {
            "Stripe-Signature": firma_di_test(corpo, SEGRETO_WEBHOOK, int(time.time()))})
        _pretendi(stato == 200, "il server rifiuta l'avviso %s: %s" % (tipo, stato))

    def iscrivi(self, nome, invito=""):
        from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
        corpo = {"email": nome + "@banco.local", "password": "passwordlunga1",
                 "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                 "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE}
        codice, c = self.sito.json("/api/host/registrazione",
                                   dict(corpo, codice_referral=invito) if invito else corpo)
        _pretendi(codice == 201, "l'host non si iscrive: %s %s" % (codice, c))
        return c["host_id"], {"X-Host-Token": c["token"]}

    def pannello(self, chi):
        codice, c = self.sito.json("/api/host/referral", None, chi)
        _pretendi(codice == 200 and c.get("codice"), "il pannello degli inviti non si apre: %s" % codice)
        return c

    def regali(self, chi):
        """(quello che si spende adesso, quello che aspetta, da che giorno): cio' che l'host legge."""
        c = self.pannello(chi)
        return c["credito_cents"], c["benvenuto_cents"], c["benvenuto_dal"]

    def pubblica(self, chi, politica="flessibile"):
        self.quante += 1
        slug = "casa-regali-%d" % self.quante
        codice, c = self.sito.json("/api/host/pubblica", {
            "slug": slug, "titolo": "Casa dei regali", "citta": "Milano", "paese": "IT",
            "cin": "IT015146B4ABC1D%03d" % self.quante, "prezzo_notte_cents": PREZZO, "capacita": 2,
            "politica_cancellazione": politica, "paga_in_struttura": True}, chi)
        _pretendi(codice == 201, "la casa non va online: %s %s" % (codice, c))
        codice, c = self.sito.json("/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": self.oggi.isoformat(),
            "a": (self.oggi + datetime.timedelta(days=90)).isoformat(),
            "unita_totali": 3, "prezzo_netto_cents": PREZZO}, chi)
        _pretendi(codice == 200, "le date non si aprono: %s %s" % (codice, c))
        return slug

    def impresa(self, host_id):
        """La partita IVA che il VIES ha confermato: da qui l'ospite puo' pagare online."""
        registro = self.sistema.registro_host
        _pretendi(registro.imposta_dati_fiscali(host_id, {"partita_iva": PIVA,
                                                          "tipo_soggetto": "societa"})
                  and registro.registra_verifica_piva(host_id, PIVA, "valida"),
                  "la partita IVA dell'host non si conferma")

    def preventivo(self, slug, tra, notti, codice=""):
        stato, q = self.sito.json("/api/concierge/quote", {
            "alloggio_id": slug, "check_in": (self.oggi + datetime.timedelta(days=tra)).isoformat(),
            "check_out": (self.oggi + datetime.timedelta(days=tra + notti)).isoformat(),
            "party": 2, "credito_token": codice})
        _pretendi(stato == 200 and q.get("quote_token"), "niente preventivo: %s %s" % (stato, q))
        return q

    def soggiorno(self, slug, tra, notti, in_struttura=True):
        """Prenotato e pagato: (preventivo, prenotazione)."""
        q = self.preventivo(slug, tra, notti)
        corpo = {"quote_token": q["quote_token"], "email": "ospite@banco.local", "lang": "it"}
        if in_struttura:
            corpo["modo_pagamento"] = "in_struttura"
        stato, b = self.sito.json("/api/concierge/book", corpo)
        _pretendi(b.get("riferimento") and b.get("voucher_token"),
                  "l'ospite non prenota: %s %s" % (stato, b))
        rif = b["riferimento"]
        self.avviso("checkout.session.completed", {
            "id": "cs_" + rif, "payment_intent": "pi_" + rif, "metadata": {"riferimento": rif}})
        _pretendi((self.sistema.pagamenti_pendenti.info(rif) or {}).get("stato") == "pagato",
                  "la prenotazione non risulta pagata")
        return q, b

    def annulla(self, b):
        stato, c = self.sito.json("/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        _pretendi(stato == 200 and c.get("stato") == "cancellata",
                  "l'ospite non riesce ad annullare: %s %s" % (stato, c))
        return c

    def giro_dei_premi(self, tra):
        """I giri del server a mezzogiorno di `tra` giorni da oggi: si chiudono le garanzie arrivate
        a fine finestra, poi si danno i premi."""
        import fase83_server
        giorno = datetime.datetime.combine(self.oggi + datetime.timedelta(days=tra),
                                           datetime.time(12), datetime.timezone.utc)
        self.sistema.garanzia.auto_rilascia(ora_ts=int(giorno.timestamp()))
        esito = fase83_server.premi_invito_una_passata(self.sistema, ora_ts=giorno.timestamp())
        _pretendi("premiati" in esito, "il giro dei premi non e' partito: %s" % esito)

    def reso_all_ospite(self, b):
        """Il soggiorno contestato dall'ospite e deciso tutto a suo favore."""
        garanzia, rif = self.sistema.garanzia, b["riferimento"]
        importo = (garanzia.stato(rif) or {}).get("importo_host_cents", 0)
        _pretendi(importo > 0 and garanzia.contesta(rif, motivo="casa diversa").get("ok")
                  and garanzia.risolvi(rif, rimborso_ospite_cents=importo).get("ok"),
                  "i soldi del soggiorno non tornano all'ospite")

    def contestato_dalla_banca(self, b):
        """La banca dell'ospite si riprende i soldi quando la garanzia e' gia' chiusa per l'host."""
        rif = b["riferimento"]
        _pretendi((self.sistema.garanzia.stato(rif) or {}).get("stato") == "rilasciato",
                  "la garanzia del soggiorno non e' chiusa")
        self.avviso("charge.dispute.created", {
            "id": "dp_" + rif, "payment_intent": "pi_" + rif, "amount": 1000, "currency": "eur",
            "reason": "fraudulent", "status": "needs_response"})

    def online_da(self, host_id, giorni=None):
        """Il giorno UTC della prima casa online, letto nel file; con `giorni` lo si sposta indietro."""
        con = sqlite3.connect(self.archivio)
        try:
            with con:
                if giorni is not None:
                    con.execute("UPDATE lancio_host SET inizio_ts=CAST(strftime('%s','now') AS "
                                "INTEGER)-? WHERE host_id=?", (giorni * 86400, host_id))
                riga = con.execute("SELECT inizio_ts FROM lancio_host WHERE host_id=?",
                                   (host_id,)).fetchone()
        finally:
            con.close()
        _pretendi(riga is not None, "la prima casa online dell'host non e' in archivio")
        return datetime.datetime.fromtimestamp(riga[0], tz=datetime.timezone.utc).date()

    def in_piu_all_host(self, q, b):
        """Quanto ha preso l'host oltre il netto del preventivo: lo sconto del suo credito."""
        riga = self.sistema.payout.info(b["riferimento"])
        _pretendi(riga is not None, "la prenotazione non ha la riga del bonifico")
        return riga["minori"] - q["netto_host_cents"]


def _ci_resta(prezzo, config):
    """Quello che ci resta di UNA notte da sola a commissione zero, pagata con la carta europea
    standard: la tariffa tecnica, tolti il costo della carta e quello del bonifico all'host."""
    _nome, bps, fisso, _cambio = conti_stripe.CARTA_DEI_FISSI
    tecnica = prezzo * config.psp_bps // 10000 + config.psp_fisso_cents
    return (tecnica - conti_stripe.costo_stripe(prezzo, bps, fisso)
            - conti_stripe.VERSAMENTO_FISSO_CENTS
            - conti_stripe._percento_versamento(prezzo - tecnica))


def ripagati_da(regalati, config):
    """Da quanti centesimi a notte i giorni del premio, tutti di una notte e a commissione zero,
    rendono almeno i regali dati piu' i costi fissi di Stripe. Il caso peggiore per noi."""
    fissi = MESI * (conti_stripe.CONNECT_CONTO_ATTIVO_CENTS + conti_stripe.RADAR_CONTO_ATTIVO_CENTS)
    for prezzo in range(100, 100001, 100):
        if GIORNI * _ci_resta(prezzo, config) - fissi >= regalati:
            return prezzo
    return None


def _i_testi(anello):
    """Le prove che leggono il pannello, i post, la chat, le pagine e il libro."""
    prove = unittest.TestLoader().loadTestsFromName(PROVE_DEI_TESTI)
    _pretendi(prove.countTestCases() >= 6, "le prove dei testi non si caricano")
    esito = unittest.TextTestRunner(stream=io.StringIO()).run(prove)
    rosse = sorted({t.id().rsplit(".", 1)[-1] for t, _ in esito.failures + esito.errors})
    anello("pannello, post, chat, pagine e libro dicono le stesse cose del motore",
           (rosse, len(esito.skipped)), ([], 0))


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    b = Banco(cartella)
    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    # l'invito
    chi_invita, a = b.iscrivi("invita")
    nuovo, n = b.iscrivi("nuovo", invito=b.pannello(a)["codice"])
    anello("all'iscrizione chi invita non prende niente e il nuovo host vede il suo credito in attesa",
           (b.regali(a), b.regali(n)), ((0, 0, None), (0, BENVENUTO, None)))
    casa, seconda = b.pubblica(n), b.pubblica(n)
    quarto_mese = b.online_da(nuovo) + datetime.timedelta(days=PRIMI_GIORNI)
    anello("il pannello dice al nuovo host da che giorno usa il suo credito, e prima non lo usa",
           b.regali(n), (0, BENVENUTO, quarto_mese.isoformat()))

    # i giorni di soggiorno: due case, tre soggiorni finiti che non bastano, uno annullato
    b.soggiorno(casa, 5, 20)
    b.soggiorno(seconda, 5, 14)
    b.soggiorno(casa, 26, GIORNI - 20 - 14 - 1)
    b.annulla(b.soggiorno(seconda, 32, 6)[1])
    ultimo = 45
    b.giro_dei_premi(ultimo - 5)
    anello("tre soggiorni pagati e finiti, ma un giorno in meno del dovuto: niente premio",
           b.regali(a)[0], 0)
    b.soggiorno(seconda, ultimo - 1, 1)
    preso = []
    for giorno in (ultimo - 1, ultimo, ultimo + 1):
        b.giro_dei_premi(giorno)
        preso.append(b.regali(a)[0])
    anello("il premio arriva a chi ha invitato quando l'ultimo giorno e' finito, una volta sola",
           preso, [0, PREMIO, PREMIO])
    premio = preso[-1]

    # chi ha invitato lo usa: scende la commissione, mai la tariffa tecnica
    b.impresa(chi_invita)
    sua = b.pubblica(a, politica="moderata")
    q, pren = b.soggiorno(sua, 2, 1, in_struttura=False)
    _pretendi(q["commissione_cents"] == AVVIO, "la commissione di chi invita non e' quella d'avvio")
    anello("il credito sconta solo la commissione, mai la tariffa tecnica",
           (b.in_piu_all_host(q, pren), premio - b.regali(a)[0]), (AVVIO, AVVIO))

    # l'ospite che annulla tardi, e quello che ha un codice di prima
    c = b.annulla(b.soggiorno(sua, 2, 1, in_struttura=False)[1])
    _pretendi(c.get("trattenuto_cents", 0) > 0, "l'annullo non ha una penale: %s" % c)
    anello("chi annulla con una penale non riceve nessun credito, e nessuno glielo dice",
           (c["credito_viaggio_cents"], c["credito_viaggio_token"], "credito" in c["nota"].lower()),
           (0, "", False))
    b.online_da(chi_invita, 400)
    vecchio = b.sistema.firma.codifica({
        "tipo": "credito_fondatore", "email": "", "citta": "", "credito_cents": BUONO_VECCHIO,
        "valuta": "EUR", "exp": int(time.time()) + 86400, "nonce": "dato-prima"})
    anello("un codice dato prima si spende ancora",
           b.preventivo(sua, 3, 1, vecchio)["sconto_credito_cents"], BUONO_VECCHIO)

    # il quarto mese del nuovo host
    b.impresa(nuovo)
    b.online_da(nuovo, PRIMI_GIORNI)
    aperto = b.regali(n)[:2]
    q, pren = b.soggiorno(casa, 2, 1, in_struttura=False)
    _pretendi(q["commissione_cents"] == FASE1, "la commissione del quarto mese non e' quella attesa")
    anello("dal quarto mese il nuovo host usa il suo credito sulla commissione",
           (aperto, b.in_piu_all_host(q, pren), b.regali(n)[0]),
           ((BENVENUTO, 0), FASE1, BENVENUTO - FASE1))

    # un altro invitato: meta' dei giorni buoni, e il resto prima reso, poi conteso, poi buono
    terzo, t = b.iscrivi("terzo", invito=b.pannello(a)["codice"])
    b.impresa(terzo)
    altra, prima, preso = b.pubblica(t), b.regali(a)[0], []
    b.soggiorno(altra, 5, GIORNI // 2, in_struttura=False)
    b.reso_all_ospite(b.soggiorno(altra, 26, GIORNI // 2, in_struttura=False)[1])
    b.giro_dei_premi(47)
    preso.append(b.regali(a)[0] - prima)
    pren = b.soggiorno(altra, 26, GIORNI // 2, in_struttura=False)[1]
    b.giro_dei_premi(40)                     # la garanzia si chiude, il soggiorno non e' finito
    b.contestato_dalla_banca(pren)
    b.giro_dei_premi(47)
    preso.append(b.regali(a)[0] - prima)
    b.soggiorno(altra, 48, GIORNI // 2, in_struttura=False)
    b.giro_dei_premi(69)
    preso.append(b.regali(a)[0] - prima)
    anello("un soggiorno reso all'ospite o conteso dalla banca non fa giorni: il premio aspetta "
           "quelli rimasti all'host", preso, [0, 0, PREMIO])

    # i conti: quello che si e' visto dare, contro quello che i giorni del premio ci lasciano
    da = ripagati_da(premio + BENVENUTO, b.sistema.config)
    anelli.append((
        "i giorni del premio ripagano i due regali da %d euro a notte in su, anche a commissione zero"
        % (RIPAGATO_DA // 100), da is not None and da <= RIPAGATO_DA,
        "ripagati da %s centesimi a notte, atteso al piu' %d" % (da, RIPAGATO_DA)))
    print("  I CONTI: regalati %d centesimi; %d notti da sole, a commissione zero e con %d mesi di "
          "costi fissi, li ripagano da %s centesimi a notte" % (premio + BENVENUTO, GIORNI, MESI, da))
    _i_testi(anello)
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 4). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    from fase85_pagamenti_stripe import ProviderStripe
    cartella = tempfile.mkdtemp(prefix="esame_regali_")
    rimetti = _applica(args.guasto)
    print("⭐ L'ESAME DEI REGALI — a chi arrivano, quando si usano, e se ci restiamo dentro")
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0",
                                             "PAGA_STRUTTURA_ATTIVO": "1"}):    # come in produzione
            anelli = misura(cartella)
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
