"""
ANTI-FAKE recensioni (bug provato 2026-07-16).

Il diritto di recensione e' emesso al BOOK, PRIMA del pagamento. Senza controllo si poteva
recensire GRATIS creando un hold mai pagato -> recensioni "verificate" finte a costo zero
(gonfiare la propria vetrina / bombardare un rivale / manipolare il ranking 'consigliati').
Fix: /api/recensioni richiede una prenotazione PAGATA. Qui: (1) non pagata -> 402 bloccata;
(2) pagata -> ammessa (nessuna regressione sul flusso legittimo).
"""
import json
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256

WH = "whsec_rec"


def _fake_fetch(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    return {"url": "https://t/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class TestRecensioniAntiFake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_recensioni=f"{d}/rec.db",
            stripe_secret_key="sk", stripe_webhook_secret=WH,
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sys, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@rec.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.tok = c["token"]
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa", "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 50000,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "capacita": 4, "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        # ⛔ RELATIVA: `test_recensione_pagata_ammessa` pretende `troppo_presto`, cioe' un
        # soggiorno che deve ANCORA arrivare. Con le date cablate (2026-09-15/18) sarebbe
        # diventato rosso da solo il **2026-09-18** -- misurato il 2026-08-13.
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": self._fra(1), "a": self._fra(60),
                "unita_totali": 2, "prezzo_netto_cents": 50000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    @staticmethod
    def _fra(giorni):
        """Una data scritta come INTENZIONE, non come cifra sul calendario."""
        import datetime
        return (datetime.date.today() + datetime.timedelta(days=giorni)).isoformat()

    def _book(self, ci, co):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rec.it"})
        return b

    def _paga(self, rif):
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    def test_recensione_senza_pagamento_bloccata(self):
        b = self._book(self._fra(10), self._fra(13))         # hold NON pagato
        s, res = self.g("POST", "/api/recensioni",
                        {"token": b["diritto_recensione"], "voto": 5, "testo": "finta"})
        self.assertEqual(s, 402, res)
        self.assertEqual(res.get("motivo"), "prenotazione_non_pagata")
        self.assertEqual(self.sys.recensioni.riepilogo("casa")["conteggio"], 0,
                         "REGRESSIONE: recensione finta senza pagamento entrata")

    def test_recensione_pagata_ammessa(self):
        b = self._book(self._fra(20), self._fra(23))
        self._paga(b["riferimento"])                         # ora e' pagata
        # NBF (2026-07-20, stile Booking/Agoda): pagata MA soggiorno non ancora fatto ->
        # il diritto emesso al book (nbf=check-out) rifiuta con troppo_presto
        s, res = self.g("POST", "/api/recensioni",
                        {"token": b["diritto_recensione"], "voto": 4, "testo": "soggiorno vero"})
        self.assertEqual(s, 400, res)
        self.assertEqual(res.get("motivo"), "troppo_presto")
        # DOPO il check-out (stessa firma di sistema, nbf passato): ammessa
        import time as _t
        from fase63_recensioni import EmettitoreDiritto
        maturo = EmettitoreDiritto(self.sys.firma).emetti(
            b["riferimento"], "casa", non_prima_ts=int(_t.time()) - 60)
        s, res = self.g("POST", "/api/recensioni",
                        {"token": maturo, "voto": 4, "testo": "soggiorno vero"})
        self.assertEqual(s, 201, res)
        self.assertTrue(res.get("ok") and res.get("verificata"))
        rie = self.sys.recensioni.riepilogo("casa")
        self.assertEqual(rie["conteggio"], 1)
        self.assertEqual(rie["media_centesimi"], 400)

    def _diritto_maturo(self, rif):
        """Il diritto di chi e' gia' ripartito (stessa firma di sistema, check-out passato)."""
        from fase63_recensioni import EmettitoreDiritto
        return EmettitoreDiritto(self.sys.firma).emetti(rif, "casa",
                                                        non_prima_ts=int(time.time()) - 60)

    def test_se_non_si_sa_se_ha_pagato_la_recensione_aspetta(self):
        """27/12: con l'archivio dei pagamenti, o quello delle date, che non risponde la recensione
        entrava lo stesso, e «verificata», anche da chi non aveva pagato. Non si sa = si riprova."""
        b = self._book(self._fra(10), self._fra(13))         # hold NON pagato
        corpo = {"token": self._diritto_maturo(b["riferimento"]), "voto": 5, "testo": "finta"}

        def guasto(*_a, **_k):
            guasti.append(1)
            raise sqlite3.OperationalError("database is locked")

        for archivio, metodo in ((self.sys.pagamenti_pendenti, "info"),
                                 (self.sys.inventario, "elenco_prenotazioni")):
            with self.subTest(metodo=metodo):
                guasti = []
                if metodo == "elenco_prenotazioni":          # ci si arriva a riga gia' tolta
                    self.assertTrue(self.sys.pagamenti_pendenti.rimuovi(b["riferimento"]))
                with mock.patch.object(archivio, metodo, guasto), \
                        self.assertLogs("core_auto.server", level="ERROR") as reg:
                    s, res = self.g("POST", "/api/recensioni", corpo)
                self.assertTrue(guasti, "PREMESSA: il guasto e' scattato")
                self.assertEqual((503, {"errore": "service_unavailable"}, 0),
                                 (s, res, self.sys.recensioni.riepilogo("casa")["conteggio"]))
                self.assertIn("codice: pagamento_illeggibile", reg.output[-1])
        # l'altra direzione: chi ha pagato, tornato l'archivio, recensisce
        c = self._book(self._fra(20), self._fra(23))
        self._paga(c["riferimento"])
        corpo["token"] = self._diritto_maturo(c["riferimento"])
        with mock.patch.object(self.sys.pagamenti_pendenti, "info", guasto):
            self.assertEqual(503, self.g("POST", "/api/recensioni", corpo)[0])
        self.assertEqual(201, self.g("POST", "/api/recensioni", corpo)[0])

    def test_una_cancellata_si_riconosce_anche_dietro_a_tante_prenotazioni(self):
        """27/12: tolta la riga del pagamento, la cancellata si cercava solo fra le ultime 500
        prenotazioni della casa: piu' indietro tornava recensibile come «verificata»."""
        b = self._book(self._fra(10), self._fra(13))
        self._paga(b["riferimento"])
        s, _ = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(200, s)
        self.assertTrue(self.sys.pagamenti_pendenti.rimuovi(b["riferimento"]))
        con = sqlite3.connect(f"{self.dir}/i.db")
        try:
            with con:
                con.executemany(
                    "INSERT INTO movimenti (idem_key, alloggio_id, tipo, esito, check_in, "
                    "check_out, origine, ts) SELECT ?, alloggio_id, tipo, esito, check_in, "
                    "check_out, origine, '9999-01-01T00:00:00' FROM movimenti "
                    "WHERE tipo='blocco' AND substr(idem_key,1,24)=?",
                    [("altra-%04d" % i, b["riferimento"]) for i in range(501)])
        finally:
            con.close()
        self.assertNotIn(b["riferimento"], [
            p["idem_key"][:24] for p in self.sys.inventario.elenco_prenotazioni(
                alloggio_id="casa", limit=500)], "PREMESSA: e' oltre le prime 500")
        s, res = self.g("POST", "/api/recensioni", {
            "token": self._diritto_maturo(b["riferimento"]), "voto": 5, "testo": "mai stato"})
        self.assertEqual((402, 0), (s, self.sys.recensioni.riepilogo("casa")["conteggio"]), res)


if __name__ == "__main__":
    unittest.main(verbosity=2)
