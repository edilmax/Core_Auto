"""Collaudo ramo RECENSIONE POST-SOGGIORNO (2026-07-16, metodo libro) — 3 difetti:

(a) BUG PROVATO: la guardia anti-fake (`_recensione_ammessa`) reggeva sul record
    pendente, ma l'housekeeping PURGA i 'rimborsato' dopo ~26h -> da quel momento la
    guardia falliva-APERTA e una prenotazione CANCELLATA tornava recensibile
    "verificata" (5 stelle per un soggiorno mai avvenuto — stessa classe del bug
    credito #95: guardia che muore con la purga). Fix: segnale DUREVOLE dal flag
    `rimborsato` dei movimenti INVENTARIO (la purga dei pendenti non li tocca).
(b) CHIAVE SBAGLIATA: fase58 espone `rimborsato`, ma `_host_prenotazioni` leggeva
    `rilasciato` (sempre None) -> OGNI prenotazione appariva "Confermata" nel pannello,
    anche le rimborsate (host che prepara la casa per ospiti che non arriveranno).
(c) STESSA chiave sbagliata in `_host_alloggio_elimina` -> le prenotazioni GIA'
    rimborsate bloccavano per sempre l'eliminazione di un annuncio.
"""
import datetime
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
from fase163_accettazioni import doc_sha256, CONTRATTO_HOST_VERSIONE


class TestRecensionePurga(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(
            lambda u, b, h: {"id": u.rsplit("/", 1)[-1], "payment_status": "paid"}
            if not b and "/checkout/sessions/" in u
            else {"url": "https://x/cs", "id": "cs_1"})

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
            db_recensioni=f"{d}/rec.db", commissione_bps=1000, psp_bps=300,
            stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x",
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/ko"))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@rp.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.tok = c["token"]
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa-rp", "titolo": "Casa RP", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 10000, "capacita": 2}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa-rp", "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=40)).isoformat(),
                "unita_totali": 1, "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None,
                               h or {})

    def _book_paga_cancella(self):
        oggi = datetime.date.today()
        _, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-rp",
                       "check_in": (oggi + datetime.timedelta(days=10)).isoformat(),
                       "check_out": (oggi + datetime.timedelta(days=12)).isoformat(),
                       "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rp.it"})
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + b["riferimento"], "metadata": {"riferimento": b["riferimento"]}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, "whsec_x", int(time.time()))})
        s, _ = self.g("POST", "/api/concierge/cancella",
                      {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200)
        return b

    def test_recensione_bloccata_anche_dopo_la_purga(self):
        b = self._book_paga_cancella()
        s, _ = self.g("POST", "/api/recensioni",
                      {"token": b["diritto_recensione"], "voto": 5, "testo": "mai stato"})
        self.assertEqual(s, 402)                       # guardia normale
        # Il record pendente sparisce. ⚠️ Dal 2026-08-17 la pulizia di routine NON tocca piu'
        # lo stato 'rimborsato' (con lui se ne andava lo `stripe_pi` di chi aspetta i soldi):
        # qui si toglie direttamente, perche' cio' che questo collaudo protegge non e' la
        # politica di ritenzione, e' che la guardia sulle recensioni non fallisca-aperta
        # quando il record NON c'e', da qualunque causa venga.
        self.assertTrue(self.sis.pagamenti_pendenti.rimuovi(b["riferimento"]))
        self.assertIsNone(self.sis.pagamenti_pendenti.info(b["riferimento"]))
        s, o = self.g("POST", "/api/recensioni",
                      {"token": b["diritto_recensione"], "voto": 5, "testo": "mai stato"})
        self.assertEqual(s, 402, "PURGA = la guardia non deve fallire-aperta: %r" % (o,))
        _, rec = self.g("GET", "/api/recensioni/casa-rp")
        self.assertEqual(rec["riepilogo"]["conteggio"], 0)

    def test_recensione_pagata_resta_ammessa(self):
        oggi = datetime.date.today()
        _, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-rp",
                       "check_in": (oggi + datetime.timedelta(days=20)).isoformat(),
                       "check_out": (oggi + datetime.timedelta(days=22)).isoformat(),
                       "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rp.it"})
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + b["riferimento"], "metadata": {"riferimento": b["riferimento"]}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, "whsec_x", int(time.time()))})
        # NBF (2026-07-20): prima del check-out il diritto del book dice troppo_presto;
        # per il "pagata resta ammessa" si usa un diritto maturo (stessa firma di sistema)
        s, o = self.g("POST", "/api/recensioni",
                      {"token": b["diritto_recensione"], "voto": 4, "testo": "bello"})
        self.assertEqual(s, 400, o)
        self.assertEqual(o.get("motivo"), "troppo_presto")
        import time as _t
        from fase63_recensioni import EmettitoreDiritto
        maturo = EmettitoreDiritto(self.sis.firma).emetti(
            b["riferimento"], "casa", non_prima_ts=int(_t.time()) - 60)
        s, o = self.g("POST", "/api/recensioni", {"token": maturo, "voto": 4, "testo": "bello"})
        self.assertEqual(s, 201, o)
        self.assertTrue(o["verificata"])

    def _recensisci(self, rif, alloggio="casa-rp"):
        """Manda una recensione con un diritto FIRMATO da noi, anche monco: (stato, motivo)."""
        token = self.sis.firma.codifica({"tipo": "recensione", "prenotazione_id": rif,
                                         "alloggio_id": alloggio, "exp": int(time.time()) + 3600})
        s, o = self.g("POST", "/api/recensioni", {"token": token, "voto": 4, "testo": "bello"})
        return s, o.get("motivo", o.get("errore"))

    def test_una_cancellata_si_riconosce_anche_dietro_a_tante_prenotazioni(self):
        """27/12: tolta la riga del pagamento, la cancellata si cercava solo fra le ultime 500
        prenotazioni della casa: piu' indietro tornava recensibile come «verificata»."""
        rif = self._book_paga_cancella()["riferimento"]
        self.assertTrue(self.sis.pagamenti_pendenti.rimuovi(rif))
        con = sqlite3.connect(f"{self.dir}/i.db")
        try:
            with con:
                con.executemany(
                    "INSERT INTO movimenti (idem_key, alloggio_id, tipo, esito, check_in, "
                    "check_out, origine, ts) SELECT ?, alloggio_id, tipo, esito, check_in, "
                    "check_out, origine, '9999-01-01T00:00:00' FROM movimenti "
                    "WHERE tipo='blocco' AND substr(idem_key,1,24)=?",
                    [("altra-%04d" % i, rif) for i in range(501)])
        finally:
            con.close()
        prime = self.sis.inventario.elenco_prenotazioni(alloggio_id="casa-rp", limit=500)
        self.assertEqual((500, False), (len(prime), rif in [p["idem_key"][:24] for p in prime]),
                         "PREMESSA: e' oltre le prime 500")
        self.assertEqual((402, "prenotazione_non_pagata"), self._recensisci(rif))
        self.assertEqual(0, self.sis.recensioni.riepilogo("casa-rp")["conteggio"])

    def test_senza_un_pagamento_atteso_la_recensione_entra(self):
        """Nessuna riga di pagamento e nessuna traccia fra le date = conferma senza pagamento: chi
        ha il diritto firmato recensisce. Vale anche dove l'inventario non c'e'."""
        self.assertEqual((201, ""), self._recensisci("mai-vista-1"))
        with mock.patch.object(self.sis, "inventario", None):
            self.assertEqual((201, ""), self._recensisci("mai-vista-2"))
        self.assertEqual(2, self.sis.recensioni.riepilogo("casa-rp")["conteggio"])

    def test_un_diritto_monco_si_respinge_senza_chiedere_agli_archivi(self):
        """Un diritto senza prenotazione o senza casa non e' buono, e non serve un archivio per
        saperlo: con l'archivio fermo la risposta resta «corrotto», non «riprova»."""
        def fermo(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")

        for monco in ("", 7, None):
            with self.subTest(prenotazione=monco), \
                    mock.patch.object(self.sis.pagamenti_pendenti, "info", fermo):
                self.assertEqual((400, "diritto_corrotto"), self._recensisci(monco))
            with self.subTest(casa=monco), \
                    mock.patch.object(self.sis.inventario, "elenco_prenotazioni", fermo):
                self.assertEqual((400, "diritto_corrotto"), self._recensisci("mai-vista", monco))
        # l'altra direzione: con un diritto intero l'archivio fermo conta, e si riprova
        with mock.patch.object(self.sis.inventario, "elenco_prenotazioni", fermo), \
                self.assertLogs("core_auto.server", level="ERROR"):
            self.assertEqual((503, "service_unavailable"), self._recensisci("mai-vista"))

    def test_pannello_host_marca_rimborsata(self):
        self._book_paga_cancella()
        # dal 2026-07-18 le annullate vivono nella vista ARCHIVIO (paginazione server):
        # la vista di default resta pulita, la rimborsata deve stare nell'archivio.
        s, pr = self.g("GET", "/api/host/prenotazioni", h={"X-Host-Token": self.tok},
                       q={"vista": "archivio"})
        self.assertEqual(s, 200)
        stati = [p["stato"] for p in pr["prenotazioni"]]
        self.assertIn("rimborsata", stati,
                      "chiave 'rimborsato': la cancellata deve apparire RIMBORSATA")
        s, pr = self.g("GET", "/api/host/prenotazioni", h={"X-Host-Token": self.tok})
        self.assertNotIn("rimborsata", [p["stato"] for p in pr["prenotazioni"]],
                         "la vista di default NON deve contenere le annullate")

    def test_elimina_annuncio_con_sole_rimborsate_future(self):
        self._book_paga_cancella()
        s, o = self.g("POST", "/api/host/alloggio_elimina", {"slug": "casa-rp"},
                      {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, "le rimborsate non devono bloccare l'eliminazione: %r" % (o,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
