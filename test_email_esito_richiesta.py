"""Collaudo BUG #17 (2026-07-16, metodo libro - attore cliente/email): la richiesta
su-richiesta finiva nel SILENZIO o nella BUGIA.
  (a) host RIFIUTA -> il cliente non riceveva NIENTE (aspettava a vuoto un esito
      che non sarebbe mai arrivato);
  (b) host NON RISPONDE entro 24h -> lo sweeper mandava l'email di recupero hold
      'Il pagamento non e' andato a buon fine' — FALSA e allarmante: per una
      richiesta mai approvata il cliente non doveva pagare niente.

Fix: `_email_esito_richiesta` (rifiutata/scaduta, 'nessun addebito', onesta) chiamata
dal rifiuto e dallo sweep (che ora distingue 'in_attesa_host' da un vero hold di
pagamento). L'email di recupero classica per l'instant-book non pagato e' INVARIATA.
"""
import contextlib
import json
import shutil
import tempfile
import threading
import time
import unittest

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router, sweep_hold_una_passata
from fase163_accettazioni import doc_sha256, CONTRATTO_HOST_VERSIONE
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (lotto D, 2026-10-10): il passato non si vende piu',
# e le date fisse di questo file si quotano con l'orologio del preventivo fermo al 1 gennaio 2026,
# prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()


class EmailFinta:
    def __init__(self):
        self.inviate, self.arrivo = [], threading.Condition()

    def invia(self, a, oggetto, corpo):
        with self.arrivo:
            self.inviate.append((a, oggetto, corpo))
            self.arrivo.notify_all()
        return True


class TestEmailEsitoRichiesta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(
            # 2 minuti (11/11): lo spazzino chiude la pagina prima di liberare la stanza
            lambda u, b, h: {"id": u.rsplit("/", 2)[-2], "status": "expired"}
            if u.endswith("/expire")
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
            commissione_bps=1000, psp_bps=300,
            stripe_secret_key="sk_test_x", stripe_webhook_secret="whsec_x",
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/ko"))
        self.sis.email_provider = EmailFinta()
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@er.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.tok = c["token"]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None,
                               h or {})

    def _pubblica(self, slug, modalita):
        self.g("POST", "/api/host/pubblica",
               {"slug": slug, "titolo": "Casa ER", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 10000, "capacita": 2,
                "modalita_prenotazione": modalita}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 1, "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})

    def _book(self, slug, buono=None):
        _, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": "2026-09-10",
                       "check_out": "2026-09-12", "party": 2, "credito_token": buono})
        prima = len(self.sis.email_provider.inviate)
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cliente@er.it"})
        if self.sis.pagamenti_pendenti.info(b["riferimento"])["stato"] == "in_attesa":
            self._al_cliente(prima)     # «completa il pagamento»: in ritardo passerebbe per la prossima
        return b["riferimento"]

    def _al_cliente(self, da=0, entro=30):
        """Le email le manda un filo a parte: si aspetta il SEGNALE che una è arrivata, non un tempo
        (voce 464). Il limite scade solo se non parte davvero."""
        posta = self.sis.email_provider

        def nuove():
            return [e for e in posta.inviate[da:] if e[0] == "cliente@er.it"]
        with posta.arrivo:
            self.assertTrue(posta.arrivo.wait_for(nuove, timeout=entro),
                            "al cliente nessuna email nuova in %s secondi" % entro)
            return nuove()

    def _scadenza_passata(self, ref):
        pp = self.sis.pagamenti_pendenti
        con = pp._apri()
        try:
            with con:
                con.execute("UPDATE pendenti SET scadenza_ts=? WHERE riferimento=?",
                            (int(time.time()) - 10, ref))
        finally:
            con.close()

    def test_rifiuto_avvisa_il_cliente(self):
        self._pubblica("casa-r", "su_richiesta")
        ref = self._book("casa-r")
        prima = len(self.sis.email_provider.inviate)
        s, c = self.g("POST", "/api/host/richieste/rifiuta",
                      {"riferimento": ref}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, c)
        got = self._al_cliente(prima)
        self.assertEqual(len(got), 1, "il cliente DEVE sapere che e' stata rifiutata")
        _, ogg, corpo = got[0]
        self.assertIn("non ha potuto accettare", ogg)
        self.assertIn("Nessun addebito", corpo)
        self.assertNotIn("pagamento non", corpo.lower())

    def test_l_host_approva_ma_il_buono_e_gia_speso_il_cliente_lo_sa(self):
        """25/12/2026: fra la richiesta e l'approvazione passano fino a 24 ore. Se intanto il buono
        e' stato speso altrove la richiesta si chiudeva, l'host leggeva 409 e il cliente aspettava
        per sempre. Il buono speso e' vero, e la stanza torna prenotabile; il guasto si finge."""
        buono = self.sis.domanda.emette_credito_fondatore("cliente@er.it", "Roma")
        guasto = mock.patch.object(self.r, "_consuma_credito", return_value="errore")
        for slug, detto, durante in (("casa-b", "il buono", contextlib.nullcontext()),
                                     ("casa-c", "tecnico", guasto)):
            with self.subTest(slug=slug):
                self._pubblica(slug, "su_richiesta")
                ref = self._book(slug, buono if slug == "casa-b" else None)
                if slug == "casa-b":
                    self.assertEqual(json.loads(self.sis.pagamenti_pendenti.info(ref)["corpo_json"])
                                     ["sconto_credito_cents"], 500)             # la premessa
                    self._pubblica("altrove", "immediata")
                    self._book("altrove", buono)                                # speso qui
                prima = len(self.sis.email_provider.inviate)
                with durante:
                    s, c = self.g("POST", "/api/host/richieste/approva",
                                  {"riferimento": ref}, {"X-Host-Token": self.tok})
                self.assertEqual(s, 409, c)
                got = self._al_cliente(prima)
                self.assertEqual(len(got), 1)
                self.assertIn(detto, got[0][2])
                self.assertIn("Nessun addebito", got[0][2])
                self.assertNotIn("non ha risposto", got[0][1] + got[0][2])
                self.assertNotEqual(self._book(slug), ref)                      # date libere

    def test_scadenza_richiesta_email_onesta_non_pagamento_fallito(self):
        self._pubblica("casa-s", "su_richiesta")
        ref = self._book("casa-s")
        self._scadenza_passata(ref)
        prima = len(self.sis.email_provider.inviate)
        sweep_hold_una_passata(self.sis, self.r)
        got = self._al_cliente(prima)
        self.assertEqual(len(got), 1)
        _, ogg, corpo = got[0]
        self.assertIn("non ha risposto", ogg)
        self.assertIn("Nessun addebito", corpo)
        # MAI piu' la bugia 'il pagamento non e' andato a buon fine' su una richiesta
        self.assertNotIn("pagamento non", corpo.lower())
        self.assertEqual(self.sis.pagamenti_pendenti.info(ref)["stato"], "scaduto")

    def test_hold_instant_scaduto_email_recupero_invariata(self):
        # NESSUNA regressione: l'instant-book non pagato riceve ancora il recupero classico
        self._pubblica("casa-i", "immediata")
        ref = self._book("casa-i")
        self.assertEqual(self.sis.pagamenti_pendenti.info(ref)["stato"], "in_attesa")
        self._scadenza_passata(ref)
        prima = len(self.sis.email_provider.inviate)
        sweep_hold_una_passata(self.sis, self.r)
        got = self._al_cliente(prima)
        self.assertEqual(len(got), 1)
        _, ogg, corpo = got[0]
        self.assertIn("di nuovo libere", ogg)
        self.assertIn("pagamento non", corpo.lower())     # qui il pagamento c'era davvero

    def test_397_approvata_a_casa_sospesa_restano_comune_e_nome(self):
        """Voce 397: l'host sospende l'annuncio e poi approva la richiesta di prima. Il comune
        serve alla tassa di soggiorno, il nome a chi legge."""
        self._pubblica("casa-p", "su_richiesta")
        ref = self._book("casa-p")
        self.assertTrue(self.sis.catalogo.imposta_stato("casa-p", "sospeso"))
        avvisi = mock.Mock()
        avvisi.attivo.return_value = True
        prima = len(self.sis.email_provider.inviate)
        with mock.patch.object(self.sis, "notificatore_prenotazione", avvisi):
            s, c = self.g("POST", "/api/host/richieste/approva",
                          {"riferimento": ref}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, c)
        rec = self.sis.pagamenti_pendenti.info(ref)
        self.assertEqual((rec["comune"], json.loads(rec["corpo_json"])["titolo"]),
                         ("Roma", "Casa ER"))
        got = self._al_cliente(prima)
        self.assertEqual(len(got), 1)
        self.assertIn("Casa ER", got[0][2])
        self.assertEqual(avvisi.avvisa.call_count, 1)
        self.assertIn("Casa ER", str(avvisi.avvisa.call_args))

    def test_397_rifiutata_o_scaduta_a_casa_sospesa_l_email_dice_il_nome(self):
        for slug, modalita in (("casa-q", "su_richiesta"), ("casa-t", "immediata")):
            with self.subTest(modalita=modalita):
                self._pubblica(slug, modalita)
                self._scadenza_passata(self._book(slug))
                self.assertTrue(self.sis.catalogo.imposta_stato(slug, "sospeso"))
                prima = len(self.sis.email_provider.inviate)
                sweep_hold_una_passata(self.sis, self.r)
                got = self._al_cliente(prima)
                self.assertEqual(len(got), 1)
                self.assertIn("Casa ER", got[0][2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
