"""Collaudo FINANCIAL CONTROLLER Scatto ② — DEBT STATUS (riscossione alla fonte).

Chiude la falda "noi in perdita": un debito 'aperto' (penale non coperta al momento
della cancellazione) si RISCUOTE DA SOLO sui payout futuri dell'host, PRIMA di ogni
bonifico. E il bonifico parte SEMPRE per la verità del ledger payout (fix overpay:
prima l'importo veniva dalla garanzia, che non sa delle compensazioni).
Invarianti:
  1. riscuoti_debiti: salda FIFO dai maturato, stessa valuta, giornale-prima,
     nota->'saldata', debito->'saldato', catena hash intatta;
  2. parziale: payout consumato, debito resta 'aperto' col residuo; il maturato
     successivo lo estingue;
  3. IDEMPOTENTE: ri-chiamare non riconta (evento_id nel giornale);
  4. valuta diversa MAI toccata; il payout della prenotazione del debito stesso escluso;
  5. FIX OVERPAY (integrazione): dopo l'offset di Scatto ① su un altro payout, la
     conferma ospite bonifica l'importo RIDOTTO dal ledger, non il pieno della garanzia;
  6. riscossione LIVE: debito aperto + nuova prenotazione pagata -> al rilascio parte
     netto-debito, debito saldato, DEBT_COLLECTED;
  7. trasparenza: l'host vede il debito in /api/host/payout; il Bunker in /integrita.
"""
import contextlib
import datetime
import html as html_std
import json
import logging
import os
import shutil
import sqlite3
import subprocess  # nosec B404 - lancia solo node con lo script scritto nella prova
import tempfile
import time
import types
import unittest
from unittest import mock

import fase83_server
import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import doc_sha256, CONTRATTO_HOST_VERSIONE
from test_fase160_escrow_garanzia import nella_finestra


class ConnectFinto:
    def __init__(self):
        self.transfers = []

    def trasferisci(self, acct, amount, currency, rif):
        self.transfers.append((acct, amount, currency, rif))
        return "tr_%d" % len(self.transfers)

    risposte: dict = {}                             # PR4: rif -> risposta di Stripe

    def bonifico_di(self, acct, rif):
        return self.risposte.get(rif, {"ok": True, "bonifico": None})


class TestDebtStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(
            lambda u, b, h: {"id": u.rsplit("/", 1)[-1], "payment_status": "paid"}
            if not b and "/checkout/sessions/" in u
            else {"url": "https://checkout.stripe.test/cs", "id": "cs_1"})

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_accettazioni=f"{d}/acc.db",
            db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db", db_garanzia=f"{d}/g.db",
            db_finanza=f"{d}/fin.db", bunker_password="SuperPw@1",
            commissione_bps=1000, psp_bps=300,
            stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x",
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/ko"))
        self.fcn = ConnectFinto()
        self.sis.connect = self.fcn
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@debt.it", "password": "password1",
                       "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.hid, self.tok = c["host_id"], c["token"]
        self.sis.registro_host.imposta_stripe_account(self.hid, "acct_test")
        self.fc = self.sis.finanza
        self.pd = self.sis.payout

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None,
                               h or {})

    def _pubblica(self, slug):
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": slug, "titolo": "Casa D", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 10000, "capacita": 2}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=60)).isoformat(),
                "unita_totali": 1, "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})

    def _book_paga(self, slug, giorni=30):
        oggi = datetime.date.today()
        ci = (oggi + datetime.timedelta(days=giorni)).isoformat()
        co = (oggi + datetime.timedelta(days=giorni + 2)).isoformat()
        _, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@debt.it"})
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"id": "cs_" + b["riferimento"], "metadata":
                                                  {"riferimento": b["riferimento"]}}}})
        sig = firma_di_test(payload, "whsec_x", int(time.time()))
        self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                        {"Stripe-Signature": sig})
        self.assertEqual(self.sis.pagamenti_pendenti.info(b["riferimento"])["stato"],
                         "pagato")
        return b

    def _debito_diretto(self, rif="B-DEB", cents=2550, valuta="EUR"):
        """Debito 'aperto' pieno: penale processata con ledger payout VUOTO."""
        out = self.fc.processa_penale(riferimento=rif, host_id=self.hid,
                                      penale_cents=cents, valuta=valuta,
                                      payout=fase83_server._NessunaRigaDaCompensare(self.pd))
        self.assertEqual(out["residuo_cents"], cents)
        return out

    # ── 1) riscossione piena ───────────────────────────────────────────────────
    def test_riscossione_salda_e_riduce(self):
        self._debito_diretto(cents=2550)
        self.pd.registra_maturato("A2", self.hid, 17000, "EUR")
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(ris["riscossi_cents"], 2550)
        self.assertEqual(ris["debiti_saldati"], 1)
        self.assertEqual(ris["debiti_aperti"], 0)
        self.assertEqual(self.pd.info("A2")["minori"], 14450)      # 17000 - 2550
        self.assertEqual(self.fc.debiti_host(self.hid, stato="aperto"), [])
        tipi = [m["tipo"] for m in self.fc.movimenti("B-DEB")]
        self.assertIn("penale_offset", tipi)
        self.assertTrue(self.fc.verifica_catena()["ok"])

    # ── 2) parziale FIFO + estinzione col maturato successivo ──────────────────
    def test_riscossione_parziale_poi_estinta(self):
        self._debito_diretto(cents=5000)
        self.pd.registra_maturato("A2", self.hid, 3000, "EUR")
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(ris["riscossi_cents"], 3000)
        self.assertEqual(ris["debiti_aperti"], 1)                  # residuo 2000
        self.assertIsNone(self.pd.info("A2"))                      # consumato intero
        deb = self.fc.debiti_host(self.hid, stato="aperto")[0]
        self.assertEqual(deb["residuo_cents"], 2000)
        self.pd.registra_maturato("A3", self.hid, 10000, "EUR")
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(ris["riscossi_cents"], 2000)
        self.assertEqual(ris["debiti_saldati"], 1)
        self.assertEqual(self.pd.info("A3")["minori"], 8000)
        self.assertTrue(self.fc.verifica_catena()["ok"])

    # ── 3) idempotenza ─────────────────────────────────────────────────────────
    def test_riscuotere_di_nuovo_non_riconta(self):
        self._debito_diretto(cents=2000)
        self.pd.registra_maturato("A2", self.hid, 9000, "EUR")
        self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(ris["riscossi_cents"], 0)                 # niente doppioni
        self.assertEqual(self.pd.info("A2")["minori"], 7000)

    # ── 4) valuta diversa e prenotazione del debito: MAI toccate ───────────────
    def test_valuta_diversa_e_stessa_prenotazione_escluse(self):
        self._debito_diretto(rif="B-DEB", cents=5000)
        self.pd.registra_maturato("USD1", self.hid, 9000, "USD")   # valuta diversa
        self.pd.registra_maturato("B-DEB", self.hid, 9000, "EUR")  # la prenotazione stessa
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(ris["riscossi_cents"], 0)
        self.assertEqual(self.pd.info("USD1")["minori"], 9000)
        self.assertEqual(self.pd.info("B-DEB")["minori"], 9000)

    # ── 5) FIX OVERPAY: dopo l'offset ①, la conferma paga il RIDOTTO ───────────
    def test_conferma_paga_il_ledger_non_la_garanzia(self):
        self._pubblica("casa-a")
        self._pubblica("casa-b")
        a = self._book_paga("casa-a", giorni=30)
        b = self._book_paga("casa-b", giorni=40)
        netto_a = self.pd.info(a["riferimento"])["minori"]
        # host cancella B -> penale 15%: Scatto ① la compensa dal maturato di A
        s, out = self.g("POST", "/api/host/cancella",
                        {"riferimento": b["riferimento"]}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, out)
        ridotto = self.pd.info(a["riferimento"])["minori"]
        self.assertLess(ridotto, netto_a)                          # offset avvenuto su A
        penale = netto_a - ridotto
        self.assertGreater(penale, 0)
        # ospite di A conferma il check-in: la garanzia passa l'importo PIENO,
        # ma il bonifico DEVE partire per il residuo del ledger (fix overpay)
        with nella_finestra(self.sis, a["voucher_token"]):
            s, c = self.g("POST", "/api/garanzia/conferma",
                          {"voucher_token": a["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(len(self.fcn.transfers), 1)
        self.assertEqual(self.fcn.transfers[-1][1], ridotto)       # MAI il pieno
        self.assertTrue(self.fc.verifica_catena()["ok"])

    def _penale_con_bonifico_incerto(self, risposta):
        """PR4 (8/11), l'altra strada: la penale si compensava subito sulle righe maturate."""
        self._pubblica("casa-a")
        self._pubblica("casa-b")
        a = self._book_paga("casa-a", giorni=30)
        b = self._book_paga("casa-b", giorni=40)
        netto_a = self.pd.info(a["riferimento"])["minori"]
        self.fcn.risposte = {a["riferimento"]: risposta}
        s, out = self.g("POST", "/api/host/cancella",
                        {"riferimento": b["riferimento"]}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, out)
        self.assertEqual(self.pd.info(a["riferimento"])["minori"], netto_a,
                         "penale compensata su soldi forse gia' usciti")
        self.assertEqual(len(self.fc.debiti_host(self.hid, stato="aperto")), 1)

    def test_PR4_la_penale_non_compensa_un_bonifico_gia_partito(self):
        self._penale_con_bonifico_incerto({"ok": True, "bonifico": {"id": "tr_x"}})

    def test_PR4_la_penale_non_compensa_se_stripe_non_risponde(self):
        self._penale_con_bonifico_incerto({"ok": False, "motivo": "rete"})

    def test_PR4_anche_la_ripresa_dello_sweeper_non_compensa_un_bonifico_incerto(self):
        """Revisione 9/11: la seconda strada della penale non aveva una prova sua."""
        import fase83_server
        self._pubblica("casa-a")
        a = self._book_paga("casa-a", giorni=30)
        netto_a = self.pd.info(a["riferimento"])["minori"]
        self.fcn.risposte = {a["riferimento"]: {"ok": True, "bonifico": {"id": "tr_x"}}}
        rec = {"riferimento": "B-RIPRESA", "host_id": self.hid,
               "corpo_json": json.dumps({"penale_host_cents": 500, "valuta": "EUR"})}
        with mock.patch.object(fase83_server, "_cancellazione_host_a_meta", return_value=False):
            fase83_server._riprendi_cancellazione_host(self.sis, self.r, rec)
        self.assertEqual(self.pd.info(a["riferimento"])["minori"], netto_a,
                         "penale compensata su soldi forse gia' usciti")
        self.assertEqual(len(self.fc.debiti_host(self.hid, stato="aperto")), 1)

    # ── 6) riscossione LIVE sul payout nuovo (end-to-end) ──────────────────────
    def test_riscossione_live_alla_conferma(self):
        self._pubblica("casa-a")
        self._pubblica("casa-b")
        b = self._book_paga("casa-b", giorni=40)
        # unica prenotazione: la penale non ha maturato da compensare -> debito APERTO
        s, out = self.g("POST", "/api/host/cancella",
                        {"riferimento": b["riferimento"]}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, out)
        aperti = self.fc.debiti_host(self.hid, stato="aperto")
        self.assertEqual(len(aperti), 1)
        debito = aperti[0]["residuo_cents"]
        self.assertGreater(debito, 0)
        # nuova prenotazione pagata -> alla conferma il debito si riscuote ALLA FONTE
        a = self._book_paga("casa-a", giorni=30)
        netto_a = self.pd.info(a["riferimento"])["minori"]
        with nella_finestra(self.sis, a["voucher_token"]):
            s, c = self.g("POST", "/api/garanzia/conferma",
                          {"voucher_token": a["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(self.fcn.transfers[-1][1], netto_a - debito)
        self.assertEqual(self.fc.debiti_host(self.hid, stato="aperto"), [])
        self.assertTrue(self.fc.verifica_catena()["ok"])

    # ── 7) trasparenza host + Bunker ───────────────────────────────────────────
    def test_host_e_bunker_vedono_il_debito(self):
        self._debito_diretto(cents=3000)
        s, d = self.g("GET", "/api/host/payout", None, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, d)
        self.assertEqual(d["debiti_aperti_cents"]["EUR"], 3000)
        s, out = self.g("POST", "/api/bunker/login", {"codice": "SuperPw@1"},
                        {"X-Admin-Key": "ak", "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(s, 200, out)
        hb = {"X-Admin-Key": "ak", "X-Forwarded-For": "203.0.113.9",
              "X-Bunker-Session": out["sessione"]}
        s, rep = self.g("GET", "/api/bunker/integrita", None, hb)
        self.assertEqual(s, 200, rep)
        self.assertEqual(rep["debiti"]["aperti"], 1)
        self.assertEqual(rep["debiti"]["totale_cents"], 3000)
        self.assertIn(self.hid, rep["debiti"]["host"])
        # dopo la riscossione, il debito sparisce da entrambe le viste
        self.pd.registra_maturato("A9", self.hid, 9000, "EUR")
        self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        s, d = self.g("GET", "/api/host/payout", None, {"X-Host-Token": self.tok})
        self.assertEqual(d["debiti_aperti_cents"], {})

    # ── 8) voce 139: un bonifico FERMATO mentre la penale gira non paga la penale ─
    def _fermato_al_primo_tocco(self, pid):
        """Avvolge `rimuovi` e `imposta_importo` del ledger VERO: al primo tocco su `pid` lo mette
        'trattenuto' (l'ospite apre una contestazione proprio adesso), poi scrive davvero."""
        fermati = []

        def avvolgi(vero):
            def f(p, *a, **k):
                if p == pid and not fermati:
                    fermati.append(p)
                    self.assertTrue(self.pd.aggiorna_stato(pid, "trattenuto"),
                                    "PREMESSA: il bonifico doveva poter essere fermato")
                return vero(p, *a, **k)
            return f
        self.pd.rimuovi = avvolgi(self.pd.rimuovi)
        self.pd.imposta_importo = avvolgi(self.pd.imposta_importo)
        return fermati

    def test_139_la_penale_non_cancella_un_bonifico_fermato_nel_frattempo(self):
        self.pd.registra_maturato("B1", self.hid, 1000, "EUR")
        fermati = self._fermato_al_primo_tocco("B1")
        out = self.fc.processa_penale(riferimento="A-PEN", host_id=self.hid,
                                      penale_cents=5000, valuta="EUR", payout=self.pd)
        self.assertEqual(fermati, ["B1"], "PREMESSA: la compensazione doveva toccare B1")
        self.assertEqual((self.pd.stato_di("B1"), (self.pd.info("B1") or {}).get("minori")),
                         ("trattenuto", 1000),
                         "LA PENALE HA CANCELLATO UN BONIFICO FERMATO DA UNA CONTESTAZIONE")
        self.assertEqual(out["residuo_cents"], 5000,
                         "la penale conta come riscossi soldi fermati da una contestazione: %r"
                         % (out,))
        self.assertEqual(self.fc.debiti_host(self.hid, stato="aperto")[0]["residuo_cents"], 5000)

    def test_139_la_riscossione_non_riduce_un_bonifico_fermato_nel_frattempo(self):
        self._debito_diretto(cents=2550)
        self.pd.registra_maturato("B2", self.hid, 17000, "EUR")
        fermati = self._fermato_al_primo_tocco("B2")
        ris = self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual(fermati, ["B2"], "PREMESSA: la riscossione doveva toccare B2")
        self.assertEqual((self.pd.stato_di("B2"), self.pd.info("B2")["minori"]),
                         ("trattenuto", 17000),
                         "LA RISCOSSIONE HA RIDOTTO UN BONIFICO FERMATO DA UNA CONTESTAZIONE")
        self.assertEqual(ris["riscossi_cents"], 0, "%r" % (ris,))
        self.assertEqual(self.fc.debiti_host(self.hid, stato="aperto")[0]["residuo_cents"], 2550)

    # ── 9) voce 374: un registro che non si legge non vuol dire «nessun bonifico partito» ──
    def _con_letture_bloccate(self, archivio, pezzo, volte):
        """(guasti scattati, contesto): le prime `volte` letture con `pezzo` trovano il database
        occupato, le altre riescono. E' il caso vero: «database is locked» dura un istante."""
        vera, scattati = archivio._apri, []

        class _Con:
            def __init__(self, con):
                self._con = con

            def execute(self, sql, *a):
                if pezzo in sql and len(scattati) < volte:
                    scattati.append(sql)
                    raise sqlite3.OperationalError("database is locked")
                return self._con.execute(sql, *a)

            def __enter__(self):
                return self._con.__enter__()

            def __exit__(self, *a):
                return self._con.__exit__(*a)

            def close(self):
                self._con.close()

        return scattati, mock.patch.object(archivio, "_apri", lambda: _Con(vera()))

    def _debito_e_un_bonifico_con_la_risposta_persa(self, volte):
        """Il bonifico della VECCHIA e' su Stripe ma la riga dice ancora 'maturato'; l'host ha un
        debito e gli si paga la NUOVA."""
        self._debito_diretto(cents=2550)
        self._pubblica("casa-a")
        self._pubblica("casa-b")
        vecchia = self._book_paga("casa-a", giorni=30)["riferimento"]
        with mock.patch("fase131_payout_dashboard.time.time", return_value=time.time() + 60):
            nuova = self._book_paga("casa-b", giorni=40)["riferimento"]
        self.assertEqual([r["prenotazione_id"] for r in self.pd.elenca(self.hid)],
                         [vecchia, nuova], "PREMESSA: la piu' vecchia si compensa per prima")
        pieno, dovuto = self.pd.info(vecchia)["minori"], self.pd.info(nuova)["minori"]
        self.fcn.risposte = {vecchia: {"ok": True, "bonifico": {"id": "tr_perso"}}}
        scattati, rotto = self._con_letture_bloccate(
            self.pd, "FROM payout WHERE host_id=? AND stato=?", volte)
        with rotto:
            self.r._trasferisci_all_host(nuova, dovuto)
        self.assertEqual(volte, len(scattati), "PREMESSA: il guasto scatta solo se richiesto")
        self.assertEqual((pieno, [2550]),
                         (self.pd.info(vecchia)["minori"],
                          [d["residuo_cents"] for d in self.fc.debiti_host(self.hid, stato="aperto")]),
                         "DEBITO SALDATO CON SOLDI GIA' USCITI")
        # voce 457: finche' non si sa se un altro bonifico e' gia' uscito non parte niente; il giro
        # dopo il registro si legge, e parte intero (il debito aspetta un altro bonifico).
        self.assertEqual([] if volte else [dovuto], [t[1] for t in self.fcn.transfers])
        if volte:
            self.assertEqual("maturato", self.pd.stato_di(nuova))
            self.r._trasferisci_all_host(nuova, dovuto)
            self.assertEqual([dovuto], [t[1] for t in self.fcn.transfers])

    def test_374_un_registro_illeggibile_non_salda_il_debito_su_soldi_gia_usciti(self):
        self._debito_e_un_bonifico_con_la_risposta_persa(volte=1)

    def test_374_CONTROLLO_col_registro_sano_il_bonifico_perso_ferma_gia_la_riscossione(self):
        self._debito_e_un_bonifico_con_la_risposta_persa(volte=0)

    # ── 10) voce 372: un debito si salda solo coi soldi che spettano davvero all'host ──────
    def _rimborsata_con_la_riga_rimasta(self, resta=True):
        """L'ospite cancella entro 48 ore (rimborso pieno) ma la riga del bonifico non si toglie:
        l'archivio era occupato. Torna (riferimento, importo pieno della riga)."""
        self._pubblica("casa-a")
        b = self._book_paga("casa-a", giorni=30)
        rif = b["riferimento"]
        pieno = self.pd.info(rif)["minori"]
        scattati, rotto = self._con_letture_bloccate(self.pd, "DELETE FROM payout", int(resta))
        with rotto, self.assertLogs("core_auto.server", level="ERROR") as reg:
            logging.getLogger("core_auto.server").error("segnale della prova")
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual((200, "rimborsato", "annullato", "maturato" if resta else "", int(resta)),
                         (s, self.sis.pagamenti_pendenti.info(rif)["stato"],
                          self.sis.garanzia.stato(rif)["stato"], self.pd.stato_di(rif),
                          len(scattati)), "PREMESSA: rimborso pieno, riga rimasta=%s %r" % (resta, c))
        self.assertEqual(1 + int(resta), len(reg.output),
                         "la riga rimasta si grida, e a macchina sana si tace: %r" % (reg.output,))
        self.assertIs(resta, "payout_non_tolto" in reg.output[-1])
        return rif, pieno

    def _paga_un_altra(self):
        """Una prenotazione piu' giovane dello stesso host, col bonifico lanciato adesso."""
        self._pubblica("casa-b")
        with mock.patch("fase131_payout_dashboard.time.time", return_value=time.time() + 60):
            nuova = self._book_paga("casa-b", giorni=40)["riferimento"]
        dovuto = self.pd.info(nuova)["minori"]
        self.r._trasferisci_all_host(nuova, dovuto)
        return dovuto

    def _aperti(self):
        return [d["residuo_cents"] for d in self.fc.debiti_host(self.hid, stato="aperto")]

    def test_372_il_debito_non_si_salda_coi_soldi_di_una_rimborsata(self):
        self._debito_diretto(cents=2550)
        rif, pieno = self._rimborsata_con_la_riga_rimasta()
        dovuto = self._paga_un_altra()
        self.assertEqual([dovuto - 2550], [t[1] for t in self.fcn.transfers],
                         "DEBITO SALDATO COI SOLDI DI UNA RIMBORSATA: all'host va tutto il resto")
        self.assertEqual((pieno, []), (self.pd.info(rif)["minori"], self._aperti()))

    def test_372_CONTROLLO_con_la_riga_tolta_il_conto_e_gia_giusto(self):
        self._debito_diretto(cents=2550)
        self._rimborsata_con_la_riga_rimasta(resta=False)
        dovuto = self._paga_un_altra()
        self.assertEqual(([dovuto - 2550], []), ([t[1] for t in self.fcn.transfers], self._aperti()))

    def _penale_nuova(self):
        """L'host cancella un'altra prenotazione pagata: nasce una penale da compensare."""
        self._pubblica("casa-c")
        c = self._book_paga("casa-c", giorni=50)["riferimento"]
        s, out = self.g("POST", "/api/host/cancella", {"riferimento": c}, {"X-Host-Token": self.tok})
        self.assertEqual(200, s, out)
        self.assertGreater(out["penale_host_cents"], 0, "PREMESSA")
        return out["penale_host_cents"]

    def test_374_col_registro_illeggibile_non_si_rende_all_ospite_cio_che_l_host_ha_gia(self):
        """Il freno «bonifico gia' partito» col registro occupato rispondeva «non partito»: la
        cancellazione rendeva TUTTO all'ospite con l'host gia' pagato, e l'avviso diceva di
        togliere la riga. Non si sa = non si tocca niente, l'ospite riprova."""
        self._pubblica("casa-a")
        b = self._book_paga("casa-a", giorni=30)
        rif = b["riferimento"]
        self.assertTrue(self.pd.aggiorna_stato(rif, "in_transito"), "PREMESSA")
        scattati, rotto = self._con_letture_bloccate(self.pd, "SELECT stato FROM payout", 99)
        with rotto, self.assertLogs("core_auto.server", level="ERROR") as reg:
            logging.getLogger("core_auto.server").error("segnale della prova")
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertTrue(scattati, "PREMESSA: il guasto e' scattato")
        self.assertEqual((503, {"errore": "service_unavailable"}, "pagato", 0, "in_transito"),
                         (s, c, self.sis.pagamenti_pendenti.info(rif)["stato"], self._reso(rif),
                          self.pd.stato_di(rif)))
        self.assertIn("codice: bonifico_illeggibile", reg.output[-1])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual((409, {"errore": "escrow_gia_liquidato"}), (s, c))

    def test_374_la_cancellazione_morta_dopo_il_bonifico_della_quota_si_finisce(self):
        """L'altro verso del freno: qui il bonifico partito e' la quota che QUESTA cancellazione ha
        dato all'host prima di morire. Il clic dopo la finisce, con la parte decisa allora."""
        self._pubblica("casa-a")
        b = self._book_paga("casa-a", giorni=30)
        rif = b["riferimento"]
        quota = self.sis.garanzia.stato(rif)["importo_host_cents"] // 2
        self.assertTrue(self.sis.garanzia.chiudi_proporzionale(
            rif, quota, motivo="cancellazione:%s|rimborso=9000|trattenuto=11000" % rif)["ok"])
        self.assertTrue(self.pd.aggiorna_stato(rif, "in_transito"), "PREMESSA")
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual((200, 9000, 9000, "rimborsato", quota),
                         (s, c.get("rimborso_soggiorno_cents"), self._reso(rif),
                          self.sis.pagamenti_pendenti.info(rif)["stato"],
                          self.sis.garanzia.stato(rif)["host_riceve_cents"]), c)

    def test_372_nemmeno_la_penale_appena_nata_si_compensa_su_una_rimborsata(self):
        rif, pieno = self._rimborsata_con_la_riga_rimasta()
        penale = self._penale_nuova()
        self.assertEqual((pieno, [penale]), (self.pd.info(rif)["minori"], self._aperti()))

    def test_372_nemmeno_la_penale_ripresa_dal_giro_orario(self):
        rif, pieno = self._rimborsata_con_la_riga_rimasta()
        rec = {"riferimento": "B-RIPRESA", "host_id": self.hid,
               "corpo_json": json.dumps({"penale_host_cents": 500, "valuta": "EUR"})}
        with mock.patch.object(fase83_server, "_cancellazione_host_a_meta", return_value=False):
            fase83_server._riprendi_cancellazione_host(self.sis, self.r, rec)
        self.assertEqual((pieno, [500]), (self.pd.info(rif)["minori"], self._aperti()))

    def test_372_i_soldi_resi_all_host_da_una_penale_stornata_si_compensano_ancora(self):
        """La riga di uno storno non ha una prenotazione dietro, ma sono soldi dell'host."""
        self.pd.registra_maturato("stornoND-X", self.hid, 9000, "EUR")
        penale = self._penale_nuova()
        self.assertEqual((9000 - penale, []), (self.pd.info("stornoND-X")["minori"], self._aperti()))

    def test_372_se_non_si_sa_se_e_pagata_il_debito_resta_aperto(self):
        self._debito_diretto(cents=2550)
        self._pubblica("casa-a")
        rif = self._book_paga("casa-a", giorni=30)["riferimento"]
        dovuto = self.pd.info(rif)["minori"]
        pp, vera = self.sis.pagamenti_pendenti, self.sis.pagamenti_pendenti.info
        letture = []

        def info(r):
            letture.append(r)
            if len(letture) == 2:             # la prima e' di chi paga, la seconda di chi compensa
                raise sqlite3.OperationalError("database is locked")
            return vera(r)
        with mock.patch.object(pp, "info", info), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.r._trasferisci_all_host(rif, dovuto)
        self.assertIn("compensazione_rinviata", "\n".join(reg.output))
        self.assertEqual(([dovuto], [2550]), ([t[1] for t in self.fcn.transfers], self._aperti()))

    def test_329_i_bonifici_o_i_debiti_illeggibili_non_diventano_una_pagina_vuota(self):
        """L'host leggeva «nessun incasso» (o «nessun debito») mentre l'archivio non rispondeva."""
        self._debito_diretto(cents=2550)
        self.pd.registra_maturato("A2", self.hid, 17000, "EUR")
        for archivio, pezzo in ((self.pd, "SUM(minori)"), (self.fc, "SELECT * FROM debiti")):
            with self.subTest(pezzo=pezzo):
                scattati, rotto = self._con_letture_bloccate(archivio, pezzo, 1)
                with rotto:
                    s, d = self.g("GET", "/api/host/payout", None, {"X-Host-Token": self.tok})
                self.assertTrue(scattati, "PREMESSA: il guasto finto non e' scattato")
                self.assertEqual((503, {"errore": "service_unavailable"}), (s, d))
        self._debito_diretto(rif="B-YEN", cents=3000, valuta="JPY")   # ogni debito nella sua moneta
        s, d = self.g("GET", "/api/host/payout", None, {"X-Host-Token": self.tok})
        self.assertEqual((200, {"EUR": {"maturato": 17000}}, {"EUR": 2550, "JPY": 3000}),
                         (s, d["payout"], d["debiti_aperti_cents"]))

    # ── 11) voce 373: la regola di cancellazione e' quella del preventivo che l'ospite accetta ──
    def _regola(self, slug, politica, **altro):
        s, c = self.g("POST", "/api/host/pubblica", dict({
            "slug": slug, "titolo": "Casa D", "citta": "Roma", "paese": "IT",
            "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 10000, "capacita": 2,
            "politica_cancellazione": politica}, **altro), {"X-Host-Token": self.tok})
        self.assertEqual(201, s, c)

    def _quota(self, slug, notti=2):
        oggi = datetime.date.today()
        return self.g("POST", "/api/concierge/quote", {
            "alloggio_id": slug, "party": 2,
            "check_in": (oggi + datetime.timedelta(days=30)).isoformat(),
            "check_out": (oggi + datetime.timedelta(days=30 + notti)).isoformat()})

    def _prenota(self, token, **altro):
        return self.g("POST", "/api/concierge/book",
                      dict({"quote_token": token, "email": "c@x.it", "lang": "en"}, **altro))

    def _paga(self, rif):
        corpo = json.dumps({"type": "checkout.session.completed", "data": {"object": {
            "id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, corpo,
                        {"Stripe-Signature": firma_di_test(corpo, "whsec_x", int(time.time()))})
        self.assertEqual("pagato", self.sis.pagamenti_pendenti.info(rif)["stato"], "PREMESSA")

    def _cancella_dopo_tre_giorni(self, voucher_token):
        """Oltre le 48 ore del ripensamento: conta solo la regola dell'host."""
        with mock.patch("time.time", return_value=time.time() + 3 * 86400):
            return self.g("POST", "/api/concierge/cancella", {"voucher_token": voucher_token})

    def _reso(self, rif):
        return sum(m["importo_cents"] for m in self.fc.movimenti(rif) if m["tipo"] == "rimborso")

    def _regola_scritta(self, html):
        """Quali regole legge l'ospite in quel testo (la frase vera, nella sua lingua)."""
        testo = html_std.unescape(html)
        return [p for p in ("flessibile", "moderata", "rigida", "non_rimborsabile")
                if fase83_server._ui("pol_" + p, "en") in testo]

    def test_373_l_host_cambia_la_regola_dopo_il_preventivo_e_vale_quella_del_preventivo(self):
        self.sis.email_provider = types.SimpleNamespace(invia=lambda *_a: True)
        for prima, dopo, reso in (("flessibile", "non_rimborsabile", 20000),
                                  ("non_rimborsabile", "flessibile", 0)):
            with self.subTest(prima=prima, dopo=dopo):
                slug, posta = "casa-" + prima[:3], {}
                self._pubblica(slug)
                self._regola(slug, prima)
                s, q = self._quota(slug)
                self.assertEqual(200, s, q)
                self._regola(slug, dopo)
                with mock.patch.object(
                        fase83_server, "_spedisci_email",
                        lambda _p, _d, _o, html, nome, _r, posta=posta: posta.update({nome: html})):
                    s, b = self._prenota(q["quote_token"])
                    self.assertEqual(201, s, b)
                    self._paga(b["riferimento"])
                voucher = self.sis.firma.decodifica(b["voucher_token"])
                pagina = fase83_server.pagina_voucher_html(self.sis, b["voucher_token"], "en")
                s, c = self._cancella_dopo_tre_giorni(b["voucher_token"])
                self.assertEqual(200, s, c)
                self.assertEqual(
                    {"preventivo": prima, "voucher": prima, "pagina": [prima], "email": [prima],
                     "email_pagamento": [prima], "rimborso": reso},
                    {"preventivo": q.get("politica_cancellazione"), "voucher": voucher["politica"],
                     "pagina": self._regola_scritta(pagina),
                     "email": self._regola_scritta(posta["voucher"]),
                     "email_pagamento": self._regola_scritta(posta["pagamento_confermato"]),
                     "rimborso": self._reso(b["riferimento"])})

    def test_373_l_email_del_preventivo_dice_la_regola_e_in_struttura_non_si_promette_il_rimborso(self):
        """In struttura l'anticipo non si rende: scrivere «cancellazione gratuita» sarebbe falso."""
        posta = {}
        self.sis.email_provider = types.SimpleNamespace(
            invia=lambda _d, _o, html: posta.update(preventivo=html) or True)
        self._pubblica("casa-a")
        self._regola("casa-a", "moderata")
        s, q = self._quota("casa-a")
        s, c = self.g("POST", "/api/preventivo/email", {
            "alloggio_id": "casa-a", "check_in": q["check_in"], "check_out": q["check_out"],
            "party": 2, "email": "c@x.it", "lang": "en"})
        self.assertEqual((200, ["moderata"]), (s, self._regola_scritta(posta["preventivo"])), c)
        with mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "1"}), \
                mock.patch.object(fase83_server, "_spedisci_email",
                                  lambda _p, _d, _o, html, nome, _r: posta.update({nome: html})):
            s, b = self._prenota(q["quote_token"], modo_pagamento="in_struttura")
            self.assertEqual((201, "in_struttura"), (s, b.get("modo_pagamento")), "PREMESSA")
            self._paga(b["riferimento"])
        self.assertEqual("moderata", self.sis.firma.decodifica(b["voucher_token"])["politica"],
                         "la penale si conta lo stesso con la regola dell'host")
        pagina = fase83_server.pagina_voucher_html(self.sis, b["voucher_token"], "en")
        self.assertEqual([[], [], []], [self._regola_scritta(h) for h in (
            pagina, posta["voucher"], posta["pagamento_confermato"])])

    def test_373_la_pagina_mostra_la_regola_del_preventivo_e_non_ne_inventa_una(self):
        """«Prenotando accetti la politica di cancellazione mostrata sopra»: sopra ci deve essere
        quella firmata. La funzione vera della pagina si ESEGUE (node) con risposte finte.
        Voce 316: se la casa si paga solo in struttura l'anticipo non torna e il saldo l'host lo
        prende all'arrivo, quindi spariscono «cancellazione gratuita» e «pagato solo DOPO»; alla
        casa aperta subito dopo tornano."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "index.html"),
                  encoding="utf-8") as f:
            sorgente = f.read()
        inizio = sorgente.index("async function apri(slug){")
        prova = """
const pezzi = {}, document = {getElementById: id => pezzi[id] = pezzi[id] ||
  {style: {}, dataset: {}, classList: {add() {}}, setAttribute() {}, value: '1', textContent: '', innerHTML: ''}};
const t = k => k, mt = t, esc = String, money = String, stelle = () => '', fmtCentro = String;
const fraseErrore = String, valutaOspite = () => 'EUR', conScudo = () => {}, LANG = 'it';
const window = {}, location = {search: ''}, setInterval = () => 0, clearInterval = () => 0;
let BUONO = '', QUOTE = null, LB_IMGS = [], annuncio, preventivo, errori = [];
const alert = m => errori.push(m);
const api = async u => u.startsWith('/api/catalogo/') ? annuncio
  : u === '/api/concierge/quote' ? preventivo : {};
%s
(async () => {
  const visti = [], ok = {quote_token: 'q', prezzo_guest_cents: 1, scade_a: 9e9};
  for (const [a, q, solo] of [
      ['flessibile', {...ok, politica_cancellazione: 'non_rimborsabile'}],
      ['non_rimborsabile', {...ok, politica_cancellazione: 'moderata'}],
      ['flessibile', {...ok, politica_cancellazione: 'flessibile', solo_in_struttura: true}, true],
      ['rigida', {errore: 'non_disponibile', _http: 409}],
      ['flessibile', {errore: 'casa_non_prenotabile', _http: 409}, true],
      [undefined, {errore: 'service_unavailable', _http: 503}]]) {
    annuncio = {titolo: 'x', politica_cancellazione: a, solo_in_struttura: solo === true};
    preventivo = q;
    await apri('x');
    visti.push(pezzi.mPolitica.textContent + '|' + ((pezzi.mGaranzia || {style: {}}).style.display || ''));
  }
  console.log(JSON.stringify([visti, errori]));
})();
""" % sorgente[inizio:sorgente.index("async function prenota(){", inizio)]
        esito = subprocess.run([node, "-e", prova], capture_output=True, text=True,  # nosec B603  # noqa: S603
                               encoding="utf-8", timeout=60)
        self.assertEqual([["pol_non_rimborsabile|", "pol_moderata|", "|none", "pol_rigida|", "|none",
                           "|"], []],
                         json.loads(esito.stdout or "null"), esito.stderr[-600:])
        self.assertRegex(sorgente, r'<div id="mGaranzia">[^<]*<span data-t="regola_garanzia">')

    def test_373_anche_su_richiesta_vale_la_regola_del_preventivo(self):
        for prima, dopo in (("flessibile", "non_rimborsabile"), ("non_rimborsabile", "flessibile")):
            with self.subTest(prima=prima, dopo=dopo):
                slug = "rich-" + prima[:3]
                self._pubblica(slug)
                self._regola(slug, prima, modalita_prenotazione="su_richiesta")
                s, b = self._prenota(self._quota(slug)[1]["quote_token"])
                self.assertEqual((201, "in_attesa_host"), (s, b.get("stato")), "PREMESSA")
                self._regola(slug, dopo, modalita_prenotazione="su_richiesta")
                s, d = self.g("POST", "/api/host/richieste/approva",
                              {"riferimento": b["riferimento"]}, {"X-Host-Token": self.tok})
                self.assertEqual(200, s, d)
                self.assertEqual(prima, self.sis.firma.decodifica(
                    d["prenotazione"]["voucher_token"])["politica"])

    def test_373_un_preventivo_firmato_prima_della_messa_online_fissa_la_regola_quando_si_prenota(self):
        """Il gettone di prima non porta la regola. Lasciata vuota, l'host la cambiava DOPO la
        prenotazione e l'ospite perdeva il rimborso: si fissa quella di quel momento."""
        for slug, modo in (("casa-b", "su_richiesta"), ("casa-a", "immediata")):
            with self.subTest(modo=modo):
                self._pubblica(slug)
                self._regola(slug, "flessibile", modalita_prenotazione=modo)
                gettone = self.sis.firma.decodifica(self._quota(slug)[1]["quote_token"])
                self.assertEqual("flessibile", gettone.pop("politica"), "PREMESSA")
                s, b = self._prenota(self.sis.firma.codifica(gettone))
                self.assertEqual(201, s, b)
                if modo == "su_richiesta":
                    self.assertEqual("in_attesa_host", b["stato"], "PREMESSA")
                    s, d = self.g("POST", "/api/host/richieste/approva",
                                  {"riferimento": b["riferimento"]}, {"X-Host-Token": self.tok})
                    self.assertEqual(200, s, d)
                    b = d["prenotazione"]
                self._regola(slug, "non_rimborsabile", modalita_prenotazione=modo)
                self.assertEqual("flessibile",
                                 self.sis.firma.decodifica(b["voucher_token"])["politica"])
        # se in quel momento non si legge la prenotazione vale lo stesso: la rilegge la cancellazione
        self._regola(slug, "flessibile")
        gettone["check_in"], gettone["check_out"] = (
            (datetime.date.today() + datetime.timedelta(days=g)).isoformat() for g in (50, 52))
        scattati, rotto = self._con_letture_bloccate(
            self.sis.catalogo, "SELECT politica_cancellazione", 1)
        with rotto:
            s, b = self._prenota(self.sis.firma.codifica(gettone))
        self.assertEqual((201, 1, ""), (s, len(scattati), self.sis.firma.decodifica(
            b["voucher_token"])["politica"]), b)

    def test_373_un_voucher_senza_regola_non_diventa_flessibile_se_la_regola_non_si_legge(self):
        """Il voucher di prima non la portava: la si legge dall'annuncio. Se non si legge, l'ospite
        riprova e intanto non si tocca niente: prima partiva un rimborso pieno mai pattuito."""
        self._pubblica("casa-a")
        self._regola("casa-a", "non_rimborsabile")
        s, b = self._prenota(self._quota("casa-a")[1]["quote_token"])
        self.assertEqual(201, s, b)
        rif = b["riferimento"]
        self._paga(rif)
        dati = self.sis.firma.decodifica(b["voucher_token"])
        dati.pop("politica")
        vecchio = self.sis.firma.codifica(dati)
        scattati, rotto = self._con_letture_bloccate(
            self.sis.catalogo, "SELECT politica_cancellazione", 1)
        with rotto, self.assertLogs("core_auto.server", level="ERROR") as reg:
            logging.getLogger("core_auto.server").error("segnale della prova")
            s, c = self._cancella_dopo_tre_giorni(vecchio)
        self.assertEqual(1, len(scattati), "PREMESSA: il guasto e' scattato")
        self.assertEqual((503, {"errore": "service_unavailable"}, "pagato", 0),
                         (s, c, self.sis.pagamenti_pendenti.info(rif)["stato"], self._reso(rif)))
        self.assertIn("codice: politica_illeggibile", "\n".join(reg.output))
        s, c = self._cancella_dopo_tre_giorni(vecchio)
        self.assertEqual((200, 0), (s, self._reso(rif)), c)

    def test_373_la_ricerca_non_promette_la_cancellazione_gratuita_se_la_regola_non_si_legge(self):
        self._pubblica("casa-a")
        self._regola("casa-a", "non_rimborsabile")

        def scheda():
            s, d = self.g("GET", "/api/catalogo", q={"citta": "Roma"})
            self.assertEqual(200, s, d)
            return [(c["politica_cancellazione"], c["cancellazione_gratuita"])
                    for c in d["risultati"]]
        scattati, rotto = self._con_letture_bloccate(
            self.sis.catalogo, "SELECT politica_cancellazione", 1)
        with rotto:
            vista = scheda()
        self.assertEqual((1, [("", False)]), (len(scattati), vista))
        self.assertEqual([("non_rimborsabile", False)], scheda())

    # ── 12) voce 375: sconto, regola e tassa che non si leggono non valgono zero ────────────
    def test_375_sconto_regola_o_tassa_illeggibili_fermano_il_preventivo(self):
        """Prima il preventivo si firmava lo stesso senza quel pezzo: tassa del Comune sparita,
        sconto promesso non dato, tariffa non rimborsabile venduta a prezzo pieno."""
        self._pubblica("casa-a")
        self._regola("casa-a", "non_rimborsabile", tassa_pp_notte_cents=200,
                     sconto_settimana_bps=1000)
        voci = ("sconto_soggiorno_lungo_cents", "sconto_non_rimborsabile_cents",
                "tassa_soggiorno_cents", "totale_cents")
        giusto = [7000, 7560, 2800, 70000 - 7000 - 7560 + 2800]      # sette notti, due persone
        spedite = []
        self.sis.email_provider = types.SimpleNamespace(invia=lambda *a: spedite.append(a) or True)
        for pezzo in ("SELECT sconto_settimana_bps", "SELECT politica_cancellazione",
                      "SELECT tassa_pp_notte_cents"):
            with self.subTest(pezzo=pezzo):
                scattati, rotto = self._con_letture_bloccate(self.sis.catalogo, pezzo, 1)
                with rotto:
                    s, q = self._quota("casa-a", notti=7)
                    self.assertEqual(1, len(scattati), "PREMESSA: il guasto e' scattato")
                    self.assertEqual((503, {"errore": "service_unavailable"}),
                                     (s, {k: q[k] for k in ("errore",) + voci if k in q}))
                    s, q = self._quota("casa-a", notti=7)            # «riprova»: adesso si legge
                self.assertEqual((200, giusto), (s, [q.get(k) for k in voci]), q)
                _, rotto = self._con_letture_bloccate(self.sis.catalogo, pezzo, 1)
                with rotto:             # e per email: «riprova», non «date non disponibili»
                    s, c = self.g("POST", "/api/preventivo/email", {
                        "alloggio_id": "casa-a", "check_in": q["check_in"], "party": 2,
                        "check_out": q["check_out"], "email": "c%d@x.it" % len(pezzo)})
                self.assertEqual((503, {"errore": "service_unavailable"}, []), (s, c, spedite))

    def test_373_la_penale_in_struttura_si_mostra_con_la_stessa_regola_del_preventivo(self):
        """L'anteprima rileggeva la regola: una lettura fallita mostrava mezza penale."""
        self._pubblica("casa-a")
        self._regola("casa-a", "non_rimborsabile")
        letture, vera = [], self.sis.catalogo.politica_cancellazione_di

        def legge(slug):
            letture.append(slug)
            if len(letture) > 1:                  # la prima e' del preventivo
                raise sqlite3.OperationalError("database is locked")
            return vera(slug)
        with mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "1"}), \
                mock.patch.object(self.sis.catalogo, "politica_cancellazione_di", legge):
            s, q = self._quota("casa-a", notti=1)
        self.assertEqual((200, True), (s, q["paga_in_struttura"]["accettato"]), "PREMESSA")
        self.assertEqual(q["prezzo_guest_cents"], q["paga_in_struttura"]["penale_cents"],
                         "«non rimborsabile»: chi cancella perde la notte intera, non la meta'")

    # ── 13) voce 466: la macchina si spegne mentre prende un debito ──────────────────────────
    # Una quota si scrive in tre posti: il giornale, il bonifico, la tabella dei debiti. Le prove
    # spengono la macchina prima e dopo OGNI scrittura, poi riprendono: ognuno il suo.
    def _orologio_fermo(self):
        self.avanti, base = 0, int(time.time())
        self.fc._now = self.pd._now = lambda: base + self.avanti

    @contextlib.contextmanager
    def _spegni(self, alla=None, modo="prima"):
        """La scrittura numero `alla` non arriva in fondo: la macchina muore «prima» o «dopo» di
        lei, oppure (guasto) l'archivio la rifiuta come fa quello vero e si va avanti."""
        viste = []

        def avvolgi(nome, vera):
            def scrive(*a, **k):
                viste.append(nome)
                if len(viste) - 1 != alla:
                    return vera(*a, **k)
                if modo == "guasto" and nome != "_debito_scrivi":
                    return None if nome == "registra" else False
                if modo == "guasto":
                    raise sqlite3.OperationalError("database is locked")
                if modo == "dopo":
                    vera(*a, **k)
                raise SystemExit("macchina spenta")
            return scrive
        with contextlib.ExitStack() as pila:
            for archivio, nome in ((self.fc, "registra"), (self.pd, "imposta_importo"),
                                   (self.pd, "rimuovi"), (self.fc, "_debito_scrivi")):
                pila.enter_context(mock.patch.object(
                    archivio, nome, avvolgi(nome, getattr(archivio, nome))))
            try:
                yield viste
            except (SystemExit, sqlite3.OperationalError):
                self.assertIsNotNone(alla)
        if alla is not None:
            self.assertGreater(len(viste), alla, "PREMESSA: la scrittura %d c'e'" % alla)

    def _tolto(self, valevano):
        """Quanto manca davvero dai bonifici; e per ognuno il giornale deve dire lo stesso."""
        manca = {p: v - int((self.pd.info(p) or {}).get("minori") or 0)
                 for p, v in valevano.items()}
        self.assertEqual(manca, {p: self.fc.compensato_su_payout(p) for p in valevano},
                         "il giornale non dice quello che e' uscito dai bonifici")
        self.assertTrue(self.fc.verifica_catena()["ok"])
        return sum(manca.values())

    def _ogni_spegnimento(self, opera, debiti=()):
        """Per ogni scrittura di `opera` e per ogni modo di fermarsi: un host nuovo coi suoi debiti
        e tre bonifici, e la macchina che si ferma li'. Rende (host, bonifici) dopo la ripartenza."""
        vuoto = fase83_server._NessunaRigaDaCompensare(self.pd)
        self._orologio_fermo()
        casi, fatti = [(None, "sana")], 0
        while casi:
            alla, modo = casi.pop(0)
            fatti += 1
            hid = "h%d" % fatti
            for i, cents in enumerate(debiti):
                self.fc.processa_penale(riferimento="D%d-%s" % (i, hid), host_id=hid,
                                        penale_cents=cents, valuta="EUR", payout=vuoto)
            valevano = {"P%d-%s" % (i, hid): v for i, v in enumerate((1500, 2500, 9000))}
            for pid, v in valevano.items():
                self.assertTrue(self.pd.registra_maturato(pid, hid, v, "EUR"))
            with self._spegni(alla, modo) as viste:
                opera(hid)
            if alla is None:
                casi = [(k, m) for k in range(len(viste)) for m in ("prima", "dopo", "guasto")]
                self.assertIn("imposta_importo", viste, "PREMESSA")
                self.assertIn("rimuovi", viste, "PREMESSA")
            self.avanti += 3600                                  # la macchina e' ripartita
            with self.subTest(scrittura=alla, modo=modo, quale=viste[alla or 0]):
                yield hid, valevano

    def _penale_di(self, hid):
        return self.fc.processa_penale(riferimento="R-" + hid, host_id=hid, penale_cents=5000,
                                       valuta="EUR", payout=self.pd)

    def _riprende(self, hid, valevano, opera):
        """La ripresa, un bonifico nuovo, e due giri in piu' che non devono cambiare niente."""
        opera(hid)
        self.assertLessEqual(self._tolto(valevano), 5000, "PRESO PIU' DEL DEBITO")
        nuovo = "P9-" + hid
        self.pd.registra_maturato(nuovo, hid, 9000, "EUR")
        valevano[nuovo] = 9000
        for giro in range(3):
            self.fc.riscuoti_debiti(host_id=hid, payout=self.pd)
            self.assertEqual((5000, []), (self._tolto(valevano),
                                          self.fc.debiti_host(hid, stato="aperto")),
                             "giro %d: il debito va preso tutto, una volta sola" % giro)
        self.assertEqual({"saldata"}, {n["stato"] for d in self.fc.debiti_host(hid)
                                       for n in self.fc.note_per_riferimento(d["riferimento"])})

    def test_466_spenta_mentre_riscuote_il_debito_si_prende_una_volta_sola(self):
        def riscuoti(hid):
            self.fc.riscuoti_debiti(host_id=hid, payout=self.pd)
        for hid, valevano in self._ogni_spegnimento(riscuoti, debiti=(3000, 2000)):
            self._riprende(hid, valevano, riscuoti)

    def test_466_spenta_mentre_prende_la_penale_si_prende_una_volta_sola(self):
        for hid, valevano in self._ogni_spegnimento(self._penale_di):
            self._riprende(hid, valevano, self._penale_di)

    def test_466_dopo_uno_spegnimento_lo_storno_rende_solo_quello_che_era_uscito(self):
        stornate = 0
        for hid, valevano in self._ogni_spegnimento(self._penale_di):
            uscito = sum(v - int((self.pd.info(p) or {}).get("minori") or 0)
                         for p, v in valevano.items())
            for nota in self.fc.note_per_riferimento("R-" + hid):
                esito = self.fc.storna_penale(nota_id=nota["nota_id"], motivo="x", payout=self.pd)
                stornate += 1
                self.assertEqual((uscito, uscito), (esito["riscosso_cents"],
                                                    esito["restituito_in_da_pagare"]))
                self.assertEqual(0, self.fc.riscuoti_debiti(host_id=hid,
                                                            payout=self.pd)["riscossi_cents"])
            self.assertEqual(uscito, self._tolto(valevano))
        self.assertGreater(stornate, 9, "PREMESSA")

    class _CartaCheConta:
        def __init__(self):
            self.prese = []

        def addebita(self, **k):
            self.prese.append(k["importo_cents"])
            return {"stato": "riuscito", "pi": "pi_%d" % len(self.prese)}

    def test_466_la_carta_paga_solo_quello_che_i_bonifici_non_hanno_gia_dato(self):
        def riscuoti(hid):
            self.fc.riscuoti_debiti(host_id=hid, payout=self.pd)
        for hid, valevano in self._ogni_spegnimento(riscuoti, debiti=(3000, 2000)):
            carta = self._CartaCheConta()
            for _giro in range(2):
                self.fc.riscuoti_da_carta(host_id=hid, provider_carta=carta, customer="cus_1",
                                          payment_method="pm_1", payout=self.pd)
                self.assertEqual((5000, []), (self._tolto(valevano) + sum(carta.prese),
                                              self.fc.debiti_host(hid, stato="aperto")))

    def test_466_spenta_dopo_il_giornale_della_carta_non_si_addebita_di_nuovo(self):
        self._orologio_fermo()
        self._debito_diretto()
        carta = self._CartaCheConta()
        dati = dict(host_id=self.hid, provider_carta=carta, customer="cus_1",
                    payment_method="pm_1", payout=self.pd)
        with self._spegni(0, "dopo"):
            self.fc.riscuoti_da_carta(**dati)
        self.assertEqual(([2550], [2550]), (carta.prese, self._aperti()), "PREMESSA")
        self.avanti += 2 * 86400                    # la chiave di Stripe non ricorda piu'
        esito = self.fc.riscuoti_da_carta(**dati)
        self.assertEqual(([2550], [], 0, 1), (carta.prese, self._aperti(),
                                              esito["incassati_cents"], esito["debiti_saldati"]))
        self.assertEqual("saldata", self.fc.note_per_riferimento("B-DEB")[0]["stato"])

    def _a_meta(self, valeva=9000):
        """Il giornale dice presa la quota di P1, il bonifico ce l'ha ancora."""
        self._orologio_fermo()
        self._debito_diretto()
        self.pd.registra_maturato("P1", self.hid, valeva, "EUR")
        with self._spegni(0, "dopo"):
            self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual((2550, valeva), (self.fc.compensato_su_payout("P1"),
                                          self.pd.info("P1")["minori"]), "PREMESSA")

    def test_466_il_giro_della_carta_sa_dei_bonifici(self):
        self._a_meta()
        carta = self.sis.carta = self._CartaCheConta()
        self.sis.registro_host.imposta_carta(self.hid, "cus_1", "pm_1")
        self.avanti += 3600
        with mock.patch.dict(os.environ, {"SCATTO3_ATTIVO": "1"}):
            self.r.riscuoti_debiti_carta()
        self.assertEqual(([2550], [], 0), (carta.prese, self._aperti(),
                                           self.fc.compensato_su_payout("P1")))

    def test_466_la_penale_ripresa_vede_la_quota_a_meta_anche_se_non_puo_compensare(self):
        """Col bonifico forse gia' partito su Stripe la penale va tutta a debito: ma quella a meta'
        resta da disfare, o risulta pagata."""
        self._orologio_fermo()
        self.pd.registra_maturato("P1", self.hid, 9000, "EUR")
        with self._spegni(1, "dopo"):
            self._penale_di(self.hid)
        self.assertEqual(5000, self.fc.compensato_su_payout("P1"), "PREMESSA")
        self.avanti += 3600
        self.fcn.risposte = {"P1": {"ok": False}}
        esito = self.fc.processa_penale(
            riferimento="R-" + self.hid, host_id=self.hid, penale_cents=5000, valuta="EUR",
            payout=fase83_server._payout_per_penale(self.sis, self.hid))
        self.assertEqual((0, 5000, [5000], 9000), (
            esito["offset_cents"], esito["residuo_cents"], self._aperti(),
            self.pd.info("P1")["minori"]))

    def _errori(self, fa):
        """(esito, testo degli ERROR di fase177)"""
        registro = logging.getLogger("core_auto.financial_controller")
        with self.assertLogs(registro, level="ERROR") as reg:
            registro.error("segnale della prova")
            esito = fa()
        return esito, "\n".join(reg.output[1:])

    def test_466_se_il_giornale_non_si_legge_non_si_prende_niente(self):
        self._orologio_fermo()
        self._debito_diretto()
        self.pd.registra_maturato("P1", self.hid, 9000, "EUR")
        carta = self._CartaCheConta()

        def tutti():
            self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
            self.fc.riscuoti_da_carta(host_id=self.hid, provider_carta=carta, customer="cus_1",
                                      payment_method="pm_1", payout=self.pd)
        for pezzo in ("SELECT * FROM libro_giornale WHERE riferimento",
                      "SELECT * FROM note WHERE nota_id"):
            with self.subTest(pezzo=pezzo):
                scattati, rotto = self._con_letture_bloccate(self.fc, pezzo, 2)
                with rotto:
                    _, errori = self._errori(tutti)
                self.assertEqual((2, [2550], 9000, []), (
                    len(scattati), self._aperti(), self.pd.info("P1")["minori"], carta.prese))
                self.assertEqual(2, errori.count("codice: debito_da_rileggere"), errori)
        _, errori = self._errori(tutti)                         # al giro dopo si legge
        self.assertEqual(([], 9000 - 2550, [], ""), (
            self._aperti(), self.pd.info("P1")["minori"], carta.prese, errori))

    def test_466_se_non_si_sa_com_e_andata_l_ultima_quota_ci_si_ferma(self):
        """L'ultima quota del giornale va riletta sul bonifico. Se non si legge, o e' di un attimo
        fa (un altro processo la sta scrivendo adesso), non si prende, non si storna, non si
        addebita: lo dice un ERROR e ci si riprova."""
        self._a_meta()
        self.pd.registra_maturato("P2", self.hid, 9000, "EUR")
        nota = self.fc.note_per_riferimento("B-DEB")[0]["nota_id"]
        carta = self._CartaCheConta()
        lettura = "FROM payout WHERE prenotazione_id=?"

        def tutti():
            return (self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)["riscossi_cents"],
                    self._penale_di(self.hid),
                    self.fc.storna_penale(nota_id=nota, motivo="x", payout=self.pd),
                    self.fc.riscuoti_da_carta(
                        host_id=self.hid, provider_carta=carta, customer="cus_1",
                        payment_method="pm_1", payout=self.pd)["incassati_cents"])
        # -86400: l'orologio del server torna indietro di un giorno dopo la scrittura
        for avanti, rotte in ((119, 0), (-86400, 0), (3600, 4)):
            with self.subTest(avanti=avanti, rotte=rotte):
                self.avanti = avanti
                _, rotto = self._con_letture_bloccate(self.pd, lettura, rotte)
                with rotto:
                    esito, errori = self._errori(tutti)
                self.assertEqual((0, None, None, 0), esito)
                self.assertEqual(4, errori.count("codice: compensazione_da_verificare | NOTA: %s | "
                                                 "PAYOUT: P1 |" % nota), errori)
                self.assertEqual(([2550], 9000, 9000, [], []), (
                    self._aperti(), self.pd.info("P1")["minori"], self.pd.info("P2")["minori"],
                    carta.prese, self.fc.note_per_riferimento("R-" + self.hid)))
        self.avanti = 120
        esito, errori = self._errori(
            lambda: self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd))
        self.assertEqual((2550, "", [], 9000, 9000 - 2550), (
            esito["riscossi_cents"], errori, self._aperti(), self.pd.info("P1")["minori"],
            self.pd.info("P2")["minori"]))

    def test_466_se_lo_storno_della_quota_a_meta_non_si_scrive_ci_si_ferma(self):
        self._a_meta()
        self.pd.registra_maturato("P2", self.hid, 9000, "EUR")
        self.avanti += 3600
        with self._spegni(0, "guasto"):
            esito, errori = self._errori(
                lambda: self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd))
        self.assertEqual((0, 9000, [2550]), (esito["riscossi_cents"], self.pd.info("P2")["minori"],
                                             self._aperti()))
        self.assertIn("codice: compensazione_da_verificare", errori)

    def test_466_la_quota_a_meta_si_riconosce_anche_se_il_bonifico_ha_cambiato_stato(self):
        """Prima che qualcuno la guardi, il bonifico parte per intero, o lo ferma una contestazione
        (e poi torna pagabile): l'host ha ancora quei soldi, quindi il debito resta tutto suo."""
        partito = ("in_transito", "pagato")
        for numero, passi in enumerate(((), ("trattenuto",), partito[:1], partito,
                                        ("trattenuto", "di nuovo pagabile"))):
            with self.subTest(passi=passi):
                hid, pid = "s%d" % numero, "PS%d" % numero
                self._orologio_fermo()
                self._debito_di(hid, 2550)
                self.pd.registra_maturato(pid, hid, 9000, "EUR")
                with self._spegni(0, "dopo"):
                    self.fc.riscuoti_debiti(host_id=hid, payout=self.pd)
                for passo in passi:
                    self.avanti += 30
                    self.assertTrue(self.pd.riallinea_maturato(pid, 9000, se_minori=9000)
                                    if passo == "di nuovo pagabile"
                                    else self.pd.aggiorna_stato(pid, passo))
                self.assertEqual(2550, self.fc.compensato_su_payout(pid), "PREMESSA")
                self.avanti += 3600
                self.pd.registra_maturato("N" + pid, hid, 9000, "EUR")
                nota = self.fc.debiti_host(hid)[0]["debito_id"]
                with self.assertLogs("core_auto.financial_controller", level="WARNING") as reg:
                    self.fc.riscuoti_debiti(host_id=hid, payout=self.pd)
                self.assertEqual((0, 2550, 9000 - 2550, []), (
                    self.fc.compensato_su_payout(pid), self.fc.compensato_su_payout("N" + pid),
                    self.pd.info("N" + pid)["minori"], self.fc.debiti_host(hid, stato="aperto")))
                self.assertIn("QUOTA A META' STORNATA | NOTA: %s | PAYOUT: %s" % (nota, pid),
                              "\n".join(reg.output))

    def test_466_la_quota_a_meta_si_riconosce_anche_fra_centinaia_di_bonifici_pagati(self):
        """Un host di un anno ha piu' bonifici pagati di quanti `elenca` ne rende (i piu' vecchi):
        quello appena partito per intero va cercato col suo numero."""
        self._a_meta()
        con = self.pd._apri()
        with con:
            con.executemany("INSERT INTO payout (prenotazione_id, host_id, minori, valuta, stato, ts)"
                            " VALUES (?, ?, 100, 'EUR', 'pagato', 1000)",
                            [("VECCHIO%d" % i, self.hid) for i in range(600)])
        con.close()
        for passo in ("in_transito", "pagato"):
            self.assertTrue(self.pd.aggiorna_stato("P1", passo))
        self.avanti += 3600
        self.pd.registra_maturato("P2", self.hid, 9000, "EUR")
        self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual((0, 2550, 9000 - 2550, []), (
            self.fc.compensato_su_payout("P1"), self.fc.compensato_su_payout("P2"),
            self.pd.info("P2")["minori"], self._aperti()))

    def _debito_di(self, hid, cents):
        self.fc.processa_penale(riferimento="B-%s-%d" % (hid, cents), host_id=hid,
                                penale_cents=cents, valuta="EUR",
                                payout=fase83_server._NessunaRigaDaCompensare(self.pd))

    def test_466_due_debiti_sullo_stesso_bonifico_nello_stesso_secondo(self):
        """L'orologio e' fermo: la seconda quota si scrive nello stesso secondo in cui la prima ha
        abbassato la riga, e deve dire com'era DOPO la prima."""
        self._orologio_fermo()
        self._debito_di(self.hid, 3000)
        self._debito_di(self.hid, 2000)
        self.pd.registra_maturato("P1", self.hid, 9000, "EUR")
        with self._spegni(3, "dopo") as viste:
            self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual((["registra", "imposta_importo", "_debito_scrivi", "registra"], 6000, 5000),
                         (viste, self.pd.info("P1")["minori"], self.fc.compensato_su_payout("P1")),
                         "PREMESSA")
        self.avanti += 3600
        self.pd.registra_maturato("P2", self.hid, 9000, "EUR")
        self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.assertEqual((6000, 7000, 3000, 2000, []), (
            self.pd.info("P1")["minori"], self.pd.info("P2")["minori"],
            self.fc.compensato_su_payout("P1"), self.fc.compensato_su_payout("P2"),
            self._aperti()))

    def test_466_una_quota_presa_davvero_non_si_disfa(self):
        """Il bonifico puo' cambiare importo dopo, per un altro motivo (il credito dell'host): la
        quota era uscita e resta contata. E una riga scritta prima di questa versione, che non dice
        com'era il bonifico, conta come presa."""
        self._orologio_fermo()
        self._debito_diretto()
        self.pd.registra_maturato("P1", self.hid, 9000, "EUR")
        self.fc.riscuoti_debiti(host_id=self.hid, payout=self.pd)
        self.avanti += 60
        self.assertTrue(self.pd.aumenta_payout("P1", 1000))
        self._debito_diretto("B-VECCHIA", 1000)
        nota = self.fc.note_per_riferimento("B-VECCHIA")[0]["nota_id"]
        for passo in ("il bonifico e' risalito", "riga di prima"):
            with self.subTest(passo=passo):
                self.avanti += 3600
                prima = self.fc.verifica_catena()["righe"]
                self._penale_di("un-altro-host")
                self.fc.riscuoti_debiti(host_id="un-altro-host", payout=self.pd)
                self.assertEqual(2550, self.fc.compensato_su_payout("P1"))
                self.assertLessEqual(self.fc.verifica_catena()["righe"], prima + 1)
            self.pd.registra_maturato("P2", self.hid, 1000, "EUR")
            self.fc.registra(evento_id="offset:%s:P2" % nota, tipo="penale_offset",
                             riferimento="B-VECCHIA", soggetto="host:" + self.hid,
                             conto_dare="debiti_vs_host_payout", conto_avere="crediti_vs_host",
                             importo_cents=1000, valuta="EUR", emittente="sistema",
                             causale="riscossione debito su payout P2")
        self.assertEqual(1000, self.fc.compensato_su_payout("P2"))


if __name__ == "__main__":
    unittest.main()
