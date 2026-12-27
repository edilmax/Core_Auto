"""
COERENZA denaro del RIMBORSO ADMIN (bug provato 2026-07-16).

Il bottone "Rimborsa" del pannello admin (`/api/admin/rimborso`) liberava SOLO le date, ma —
a differenza della cancellazione ospite/host — NON metteva in sicurezza i soldi: l'host restava
'maturato' e l'escrow si auto-rilasciava a 24h -> PAGAVAMO L'HOST mentre rimborsavamo l'ospite
= PERDITA PIENA. Fix: il rimborso admin trattiene il payout, chiude l'escrow, invalida il
pendente (riferimento = idem_key[:24]). Qui si prova che dopo il rimborso l'host NON viene pagato.
"""
import json
import shutil
import tempfile
import time
import unittest

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
from test_fase160_escrow_garanzia import nella_finestra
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

WH = "whsec_ar"


def _fake_fetch(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    return {"url": "https://t/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class TestAdminRimborsoMoney(unittest.TestCase):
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
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
            commissione_bps=1000, psp_bps=0, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok",
            stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@ar.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.tok, self.hid = c["token"], c["host_id"]
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa", "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 50000,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "capacita": 4, "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 1, "prezzo_netto_cents": 50000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _maturato(self):
        return self.sys.payout.riepilogo(self.hid).get("EUR", {}).get("maturato", 0)

    def test_rimborso_admin_non_paga_l_host(self):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-05",
                       "check_out": "2026-09-08", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        rif = b["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        self.assertGreater(self._maturato(), 0, "setup: la prenotazione dev'essere pagata")
        # l'admin recupera l'idem_key come nel pannello, poi rimborsa
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = adm["prenotazioni"][0]["idem_key"]
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-05",
                         "check_out": "2026-09-08", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        # DOPO il rimborso: l'host non incassa piu' e l'escrow non si auto-rilascia
        self.assertEqual(self._maturato(), 0, "REGRESSIONE: payout host non trattenuto -> doppia perdita")
        self.assertEqual(self.sys.garanzia.stato(rif).get("stato"), "annullato",
                         "REGRESSIONE: escrow ancora aperto -> si auto-rilascia all'host")
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif).get("stato"), "rimborsato")
        # l'auto-rilascio a 24h NON deve pagare l'host
        ril = self.sys.garanzia.auto_rilascia(ora_ts=int(time.time()) + 10**9, dettagli=True)
        self.assertEqual(ril, [], "REGRESSIONE: l'host viene pagato su prenotazione rimborsata")

    def _pagata_col_corpo(self, ci, co, corpo):
        """Una prenotazione PAGATA il cui corpo salvato poi si rompe (o non e' un oggetto)."""
        import sqlite3
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        rif = b["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + rif, "payment_intent": "pi_" + rif,
                                             "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif).get("stato"), "pagato",
                         "premessa: pagata")
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?", (corpo, rif))
        con.close()
        return rif

    def test_I9_corpo_rotto_rimborso_admin_e_cancellazione_host_si_fermano(self):
        """I9 (decisione A del fondatore, 12/11): col corpo illeggibile il rimborso admin
        restituiva 0 senza debito e la cancellazione dell'host chiudeva con penale 0 e
        rimborso 0; con un JSON che non e' un oggetto (I8) cadevano in 500. Ora si fermano
        con 503 «corpo_illeggibile» PRIMA di toccare date e soldi, e lo gridano."""
        pp = self.sys.pagamenti_pendenti
        casi = (("{rotto", "admin", "2026-09-05", "2026-09-08"),
                ("[1]", "admin", "2026-09-10", "2026-09-12"),
                ("{rotto", "host", "2026-09-14", "2026-09-16"),
                ("[1]", "host", "2026-09-18", "2026-09-20"))
        for corpo, chi, ci, co in casi:
            with self.subTest(corpo=corpo, chi=chi):
                rif = self._pagata_col_corpo(ci, co, corpo)
                maturato = self._maturato()
                with self.assertLogs("core_auto.server", level="ERROR") as log:
                    if chi == "admin":
                        s, res = self.g("POST", "/api/admin/rimborso",
                                        {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                                         "idem_key": pp.info(rif)["idem_key"]},
                                        {"X-Admin-Key": "ak"})
                    else:
                        s, res = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                                        {"X-Host-Token": self.tok})
                self.assertEqual((s, res.get("errore")), (503, "corpo_illeggibile"), res)
                info = pp.info(rif)
                self.assertEqual((info["stato"], info["corpo_json"]), ("pagato", corpo),
                                 "su un corpo rotto qualcosa e' cambiato")
                self.assertEqual(self._maturato(), maturato, "il bonifico dell'host e' cambiato")
                self.assertTrue(any("corpo_illeggibile" in r.getMessage() for r in log.records
                                    if r.levelname == "ERROR"), log.output)

    def test_I9_corpo_rotto_il_webhook_di_pagamento_fa_ritentare_stripe(self):
        """I9 (decisione A): col corpo rotto la conferma del pagamento passava a 'pagato' e poi
        calcolava bonifico, garanzia e rimborsi dovuti su {} (0, niente host). Ora risponde
        5xx PRIMA di cambiare stato: Stripe ritenta, e il giro dei webhook pendenti avvisa."""
        import sqlite3
        pp = self.sys.pagamenti_pendenti
        for corpo, ci, co in (("{rotto", "2026-09-05", "2026-09-08"),
                              ("[1]", "2026-09-10", "2026-09-12")):
            with self.subTest(corpo=corpo):
                s, q = self.g("POST", "/api/concierge/quote",
                              {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                               "party": 2})
                s, b = self.g("POST", "/api/concierge/book",
                              {"quote_token": q["quote_token"], "email": "cli@ar.it"})
                rif = b["riferimento"]
                con = sqlite3.connect(self.dir + "/p.db")
                with con:
                    con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                                (corpo, rif))
                con.close()
                pl = json.dumps({"type": "checkout.session.completed",
                                 "data": {"object": {"id": "cs_" + rif,
                                                     "payment_intent": "pi_" + rif,
                                                     "metadata": {"riferimento": rif}}}})
                with self.assertLogs("core_auto.server", level="ERROR") as log:
                    s, _r = self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                                            {"Stripe-Signature":
                                             firma_di_test(pl, WH, int(time.time()))})
                self.assertGreaterEqual(s, 500, "Stripe deve ritentare: %r" % (_r,))
                info = pp.info(rif)
                self.assertEqual((info["stato"], info["corpo_json"]), ("in_attesa", corpo))
                self.assertTrue(any("corpo_illeggibile" in r.getMessage()
                                    for r in log.records if r.levelname == "ERROR"), log.output)

    def test_I9_corpo_rotto_il_blocco_sulla_carta_non_si_segna_da_incassare_subito(self):
        """I9 parte 3: col corpo rotto la fine della finestra diventava «adesso» (l'ospite
        perdeva le 48 ore di ripensamento). Ora il blocco non si segna e lo si grida."""
        pp = self.sys.pagamenti_pendenti
        rec = {"riferimento": "BVIP-I9B", "stato": "pagato", "corpo_json": "{rotto"}
        with mock.patch.object(pp, "info", return_value=rec), \
                mock.patch.object(pp, "segna_blocco") as segna, \
                self.assertLogs("core_auto.server", level="ERROR") as log:
            self.assertIs(self.r._segna_blocco_aperto("BVIP-I9B", "pi_1"), False)
        segna.assert_not_called()
        self.assertTrue(any("corpo illeggibile" in r.getMessage() for r in log.records
                            if r.levelname == "ERROR"), log.output)

    def test_I9_corpo_rotto_la_cancellazione_host_a_meta_non_si_chiude_come_non_pagata(self):
        """I9 parte 3: la ripresa di una 'cancellata_host' a meta' leggeva {} -> «non pagata»:
        niente rimborso all'ospite e niente penale. Ora non riprende e lo grida."""
        import fase83_server
        rec = {"riferimento": "BVIP-I9C", "stato": "cancellata_host", "corpo_json": "[1]"}
        sistema, router = mock.Mock(), mock.Mock()
        with self.assertLogs("core_auto.server", level="ERROR") as log:
            fase83_server._riprendi_cancellazione_host(sistema, router, rec)
        self.assertEqual(sistema.mock_calls + router.mock_calls, [],
                         "su un corpo rotto la ripresa ha toccato qualcosa")
        self.assertTrue(any("corpo_illeggibile" in r.getMessage() for r in log.records
                            if r.levelname == "ERROR"), log.output)

    def test_I9_corpo_rotto_approvazione_e_arbitro_si_fermano(self):
        rec = {"riferimento": "BVIP-I9", "stato": "in_attesa_host", "alloggio_id": "casa",
               "host_id": self.hid}
        # (e) e (g) di PROTON (12/11): il rosso deve cadere sull'asserzione, non su un int(Mock)
        # o su un 503 qualunque perche' Stripe nella prova non c'e'. L'arbitro e Stripe sono
        # spie che GRIDANO se vengono chiamati; la rimozione dal registro idem.
        arbitro = mock.Mock()
        arbitro.risolvi.side_effect = AssertionError("arbitro chiamato su un corpo rotto")
        stripe = mock.Mock()
        stripe.crea_sessione.side_effect = AssertionError("pagamento creato su un corpo rotto")
        stripe.crea_link.side_effect = AssertionError("pagamento creato su un corpo rotto")
        for corpo in ("{rotto", "[1]"):
            with self.subTest(corpo=corpo), mock.patch.object(
                    self.sys.pagamenti_pendenti, "info", return_value=dict(rec, corpo_json=corpo)), \
                    mock.patch.object(self.sys, "stripe", stripe), \
                    mock.patch.object(self.sys.pagamenti_pendenti, "rimuovi_se_stato") as rimuovi:
                with self.assertLogs("core_auto.server", level="ERROR"):
                    self.assertEqual(self.r._decidi_richiesta("BVIP-I9", None, True),
                                     (503, {"errore": "corpo_illeggibile"}))
                stripe.crea_sessione.assert_not_called()
                stripe.crea_link.assert_not_called()
                rimuovi.assert_not_called()
                with self.assertLogs("core_auto.server", level="ERROR"):
                    s, res = self.r._admin_controversia_risolvi_sotto_chiave(
                        "BVIP-I9", arbitro, 1000, 1000, {}, persa=False, dp="", banca="-",
                        motivo_letto=None)
                self.assertEqual((s, res), (503, {"errore": "corpo_illeggibile"}))
                arbitro.risolvi.assert_not_called()

    def test_I6_pagata_senza_pi_non_chiede_il_rimborso_a_stripe_e_grida(self):
        """I6 (V1 di Proton, 11/11): rimborso admin di una prenotazione PAGATA senza
        `stripe_pi`. Il ramo «da restituire A MANO» + ERROR c'era, ma nessuna prova lo
        pretendeva: togliendolo si chiamava `rimborsa("")` e il messaggio cambiava."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-05",
                       "check_out": "2026-09-08", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        rif = b["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif).get("stato"), "pagato",
                         "premessa: pagata")
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = adm["prenotazioni"][0]["idem_key"]
        with mock.patch.object(self.sys.stripe, "rimborsa") as rimborsa, \
                self.assertLogs("core_auto.server", level="ERROR") as log:
            s, res = self.g("POST", "/api/admin/rimborso",
                            {"alloggio_id": "casa", "check_in": "2026-09-05",
                             "check_out": "2026-09-08", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        rimborsa.assert_not_called()
        self.assertTrue(str(res.get("rimborso_stripe")).startswith(
            "PAGATA ma pagamento non identificabile"), res)
        self.assertTrue(any("senza stripe_pi" in r.getMessage() for r in log.records),
                        log.output)
        # buco I6-2 di PROTON (12/11): senza questo la risposta poteva dire «nessun passo
        # fallito» mentre i soldi all'ospite non sono partiti.
        self.assertIn("soldi_restituiti", res.get("passi_falliti") or [], res)

    def test_se_un_passo_di_sicurezza_FALLISCE_la_risposta_NON_dice_fatto(self):
        """IL RIMBORSO NON PUO' DICHIARARE COSE CHE NON SONO AVVENUTE.

        `_admin_rimborso` esegue i passi che impediscono la PERDITA PIENA -- trattenere il
        payout, stornare la tassa, REVOCARE il check-in, chiudere l'escrow, invalidare il
        pendente -- e ognuno e' isolato in un `except` che scrive solo nel log. Poi la
        funzione ritornava INCONDIZIONATAMENTE 200 con la nota «payout trattenuto ed escrow
        chiuso»: una frase che poteva essere FALSA.

        Il pezzo che nessun altro copre e' la SERRATURA: se la revoca del check-in fallisce,
        lo smart-pass resta valido su una prenotazione rimborsata -> la porta si apre a un
        ospite che ha gia' riavuto i soldi. Il Guardiano (fase186) sorveglia bonifici ed
        escrow, non le serrature: qui non arriva.

        VISTO ROSSO sul codice vecchio: rispondeva 200 «rimborsato ... payout trattenuto ed
        escrow chiuso» senza una parola sui due passi esplosi.
        """
        class _Rotto:
            def __getattr__(self, nome):
                def _boom(*a, **k):
                    raise RuntimeError("componente guasto: %s" % nome)
                return _boom

        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-20",
                       "check_out": "2026-09-22", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        rif = b["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = [p for p in adm["prenotazioni"] if p.get("check_in") == "2026-09-20"][0]["idem_key"]

        # ROMPO due passi: la serratura e il payout. Il rilascio delle date resta sano.
        self.sys.checkin = _Rotto()
        self.sys.payout = _Rotto()

        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-20",
                         "check_out": "2026-09-22", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "le date sono state liberate davvero: %r" % (res,))
        falliti = res.get("passi_falliti") or []
        self.assertIn("checkin_revocato", falliti,
                      "la revoca della serratura e' esplosa e la risposta tace: %r" % (res,))
        self.assertIn("payout_trattenuto", falliti,
                      "il payout non e' stato trattenuto e la risposta tace: %r" % (res,))
        self.assertNotIn("payout trattenuto", (res.get("nota") or "").lower(),
                         "la nota dichiara un passo NON avvenuto: %r" % (res,))

    def test_quando_va_tutto_bene_NON_inventa_fallimenti(self):
        """Prova di rimozione: la lista dei falliti dev'essere vuota sul percorso sano,
        altrimenti la nuova segnalazione sarebbe un falso allarme (difetto quanto il buco)."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-25",
                       "check_out": "2026-09-27", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = [p for p in adm["prenotazioni"] if p.get("check_in") == "2026-09-25"][0]["idem_key"]
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-25",
                         "check_out": "2026-09-27", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        self.assertEqual(res.get("passi_falliti"), [],
                         "grida su un rimborso perfettamente riuscito: %r" % (res,))

    def test_rimborso_admin_idempotente(self):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-15",
                       "check_out": "2026-09-17", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ar.it"})
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = adm["prenotazioni"][0]["idem_key"]
        body = {"alloggio_id": "casa", "check_in": "2026-09-15",
                "check_out": "2026-09-17", "idem_key": idem}
        s1, _ = self.g("POST", "/api/admin/rimborso", body, {"X-Admin-Key": "ak"})
        s2, r2 = self.g("POST", "/api/admin/rimborso", body, {"X-Admin-Key": "ak"})
        self.assertEqual((s1, s2), (200, 200), "il rimborso ripetuto non deve fallire")
        self.assertTrue(r2.get("idempotente"))


CHIAMATE = []


def _fetch_registrante(url, body, headers):
    """Finto Stripe che REGISTRA cosa gli e' stato chiesto: senza questo non si puo'
    distinguere «ho rimborsato» da «ho scritto rimborsato nel database»."""
    import secrets
    CHIAMATE.append({"url": url,
                     "body": (body or b"").decode("utf-8", "replace"),
                     "headers": dict(headers or {})})
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    if "/refunds" in url:
        return {"id": "re_" + secrets.token_hex(4), "status": "succeeded",
                "amount": 1, "object": "refund"}
    return {"url": "https://t/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class TestIlRimborsoARRIVADavveroAllOspite(unittest.TestCase):
    """⛔ IL BUCO PIU' GRAVE RIMASTO SUL PRODOTTO: I SOLDI NON TORNAVANO INDIETRO DA SOLI.

    `_admin_rimborso` faceva tutto tranne la cosa che il suo nome promette: liberava le date,
    tratteneva il payout, stornava la tassa, revocava lo smart-pass, chiudeva l'escrow,
    marcava il pendente e scriveva la riga a giornale -- e poi rispondeva, testualmente,
    *«il rimborso va eseguito A MANO dal pannello admin»*. `grep v1/refunds` su tutto il
    progetto dava **zero**: nessuno ha mai chiesto a Stripe di restituire un euro.

    Per l'ospite la differenza non e' tecnica: il database diceva «rimborsato» e sul suo conto
    non arrivava niente finche' una persona non se ne ricordava. Ed e' l'unico difetto del
    progetto che non si ripara con una correzione: si ripara con un bonifico.

    ⛔ PERCHE' QUESTE GUARDIE GUARDANO LA CHIAMATA E NON IL DATABASE. Lo stato 'rimborsato'
    era gia' verde PRIMA di questa riparazione: un collaudo che controlla lo stato sarebbe
    stato verde su una macchina che non restituiva un centesimo. L'unica prova che i soldi
    partono e' **cosa arriva a Stripe** -- percio' il finto provider REGISTRA le chiamate.
    """

    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fetch_registrante)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        del CHIAMATE[:]
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
            commissione_bps=1000, psp_bps=0, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok",
            stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@rb.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.tok, self.hid = c["token"], c["host_id"]
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa", "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 50000,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "capacita": 4, "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 1, "prezzo_netto_cents": 50000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _prenota_e_paga(self, ci, co, pi_id="pi_test_ospite"):
        """Prenotazione pagata davvero, col webhook che porta il payment_intent (mode=payment:
        la documentazione Stripe lo dichiara presente sulla Checkout Session)."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rb.it"})
        rif = b["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_test_1", "payment_intent": pi_id,
                                             "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = [p for p in adm["prenotazioni"] if p.get("check_in") == ci][0]["idem_key"]
        return rif, idem

    @staticmethod
    def _rimborsi():
        return [c for c in CHIAMATE if "/refunds" in c["url"]]

    def _totale_ospite(self, rif):
        rec = self.sys.pagamenti_pendenti.info(rif) or {}
        dj = json.loads(rec.get("corpo_json") or "{}")
        return int(dj.get("totale_cents", 0) or dj.get("prezzo_guest_cents", 0) or 0)

    def test_I_SOLDI_PARTONO_DAVVERO_VERSO_L_OSPITE(self):
        """La guardia che mancava: non «lo stato dice rimborsato», ma «a Stripe e' arrivata la
        richiesta di restituire i soldi», con l'importo giusto e sul pagamento giusto."""
        rif, idem = self._prenota_e_paga("2026-09-05", "2026-09-08")
        atteso = self._totale_ospite(rif)
        self.assertGreater(atteso, 0, "setup: il totale ospite dev'essere noto")
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-05",
                         "check_out": "2026-09-08", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        rimborsi = self._rimborsi()
        self.assertEqual(len(rimborsi), 1,
                         "a Stripe NON e' arrivata nessuna richiesta di rimborso: il database "
                         "dice 'rimborsato' e sul conto dell'ospite non arriva niente. "
                         "Chiamate viste: %r" % [c["url"] for c in CHIAMATE])
        corpo = rimborsi[0]["body"]
        self.assertIn("payment_intent=pi_test_ospite", corpo,
                      "il rimborso non e' agganciato al pagamento vero: %r" % corpo)
        self.assertIn("amount=%d" % atteso, corpo,
                      "importo rimborsato diverso dal totale pagato dall'ospite "
                      "(atteso %d): %r" % (atteso, corpo))

    def _rimborso_che_muore_alla_marcatura(self, ci, co, marca_prima):
        """VA3 (8/11): il processo muore intorno a `marca_da_rimborsare`."""
        class _Morto(BaseException):
            pass

        rif, idem = self._prenota_e_paga(ci, co)
        pp = self.sys.pagamenti_pendenti
        vero = pp.marca_da_rimborsare

        def muore(r):
            if marca_prima:
                vero(r)
            raise _Morto()

        pp.marca_da_rimborsare = muore
        corpo = {"alloggio_id": "casa", "check_in": ci, "check_out": co, "idem_key": idem}
        try:
            with self.assertRaises(_Morto):
                self.g("POST", "/api/admin/rimborso", corpo, {"X-Admin-Key": "ak"})
        finally:
            del pp.marca_da_rimborsare
        return rif, corpo

    def _righe_rimborso(self, rif):
        return [m for m in self.sys.finanza.movimenti(rif) if m["tipo"] == "rimborso"]

    def test_VA3_morto_alla_marcatura_il_debito_verso_l_ospite_resta_scritto(self):
        rif, _ = self._rimborso_che_muore_alla_marcatura("2026-09-14", "2026-09-16", True)
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif)["stato"], "rimborsato")   # premessa
        self.assertEqual(len(self._righe_rimborso(rif)), 1)

    def test_VA3_ritentando_il_rimborso_parte_una_volta_e_una_riga_sola(self):
        rif, corpo = self._rimborso_che_muore_alla_marcatura("2026-09-16", "2026-09-18", False)
        s, res = self.g("POST", "/api/admin/rimborso", corpo, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        self.assertEqual(len(self._rimborsi()), 1)
        self.assertEqual(len(self._righe_rimborso(rif)), 1)

    def test_LA_CHIAVE_DI_IDEMPOTENZA_C_E_ED_E_STABILE(self):
        """Senza `Idempotency-Key` un ritentativo di rete rimborsa DUE volte: e' il rovescio
        esatto del doppio pagamento, e i soldi escono da noi."""
        rif, idem = self._prenota_e_paga("2026-09-10", "2026-09-12")
        self.g("POST", "/api/admin/rimborso",
               {"alloggio_id": "casa", "check_in": "2026-09-10",
                "check_out": "2026-09-12", "idem_key": idem}, {"X-Admin-Key": "ak"})
        rimborsi = self._rimborsi()
        self.assertEqual(len(rimborsi), 1, "nessun rimborso inviato")
        intest = {k.lower(): v for k, v in rimborsi[0]["headers"].items()}
        chiave = intest.get("idempotency-key", "")
        self.assertTrue(chiave,
                        "il rimborso parte SENZA chiave di idempotenza: un ritentativo di rete "
                        "restituisce i soldi due volte. Intestazioni: %r" % (intest,))
        self.assertIn(rif, chiave,
                      "la chiave non e' legata alla prenotazione (%r): due rimborsi diversi "
                      "potrebbero condividerla, oppure lo stesso rimborso cambiarla a ogni "
                      "tentativo -- in tutti e due i casi non protegge" % chiave)

    def test_il_rimborso_chiude_la_pagina_di_pagamento_solo_se_non_era_pagata(self):
        """Non pagata: la pagina aperta si chiude su Stripe, o l'ospite paga una stanza gia' libera.
        Pagata: si e' chiusa da se', e richiuderla grida «pagata senza prenotazione» a vuoto."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-10",
                       "check_out": "2026-09-12", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rb.it"})
        pagata, _idem = self._prenota_e_paga("2026-09-14", "2026-09-16")
        for rif, ci, co, stato, chiuse in (
                (b["riferimento"], "2026-09-10", "2026-09-12", "in_attesa", 1),
                (pagata, "2026-09-14", "2026-09-16", "pagato", 0)):
            with self.subTest(stato=stato):
                rec = self.sys.pagamenti_pendenti.info(rif)
                pagina = json.loads(rec["corpo_json"]).get("stripe_cs")
                self.assertEqual((rec["stato"], bool(pagina)), (stato, True), "setup")
                del CHIAMATE[:]
                s, res = self.g("POST", "/api/admin/rimborso",
                                {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                                 "idem_key": rec["idem_key"]}, {"X-Admin-Key": "ak"})
                self.assertEqual(s, 200, res)
                self.assertEqual(self.sys.pagamenti_pendenti.info(rif)["stato"], "rimborsato")
                viste = [c["url"] for c in CHIAMATE if c["url"].endswith("/expire")]
                self.assertEqual([u.split("/")[-2] for u in viste], [pagina] * chiuse)

    def test_SE_UN_PASSO_DI_SICUREZZA_FALLISCE_I_SOLDI_NON_PARTONO(self):
        """⛔ LA REGOLA DEL DENARO (D16): se non siamo riusciti a trattenere il payout, l'host
        potrebbe essere gia' stato pagato. Rimborsare li' significa pagare DUE VOLTE la stessa
        prenotazione, e la seconda la paghiamo noi. Nel dubbio i soldi NON partono da soli: si
        grida e decide una persona."""
        class _Rotto:
            def __getattr__(self, nome):
                def _boom(*a, **k):
                    raise RuntimeError("componente guasto: %s" % nome)
                return _boom

        rif, idem = self._prenota_e_paga("2026-09-20", "2026-09-22")
        self.sys.payout = _Rotto()
        with self.assertLogs("core_auto.server", level="WARNING") as registro:
            s, res = self.g("POST", "/api/admin/rimborso",
                            {"alloggio_id": "casa", "check_in": "2026-09-20",
                             "check_out": "2026-09-22", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        # Il freno (`_garanzia_gia_divisa`) non decide su un payout illeggibile, ma lo DICE, con
        # la traccia: altrimenti il guasto si vedrebbe solo nel passo dopo.
        freno = [r for r in registro.records
                 if "freno rimborso: payout illeggibile" in r.getMessage()]
        self.assertEqual(len(freno), 1, [r.getMessage() for r in registro.records])
        self.assertIsInstance((freno[0].exc_info or (None, None))[1], RuntimeError,
                              "la riga del freno non porta la traccia dell'errore")
        self.assertIn("payout_trattenuto", res.get("passi_falliti") or [],
                      "setup: il passo doveva fallire")
        self.assertEqual(self._rimborsi(), [],
                         "i soldi sono partiti mentre il payout NON era trattenuto: l'host "
                         "puo' essere gia' stato pagato -> paghiamo due volte la stessa "
                         "prenotazione, e la seconda la paghiamo noi")

    def test_SE_IL_BONIFICO_ALL_HOST_E_GIA_PARTITO_RIMBORSA_SI_FERMA(self):
        """⛔ D16, il caso senza componenti rotte (Compito 23 di GML, 3/10): soggiorno finito,
        garanzia `rilasciato`, trasferimento all'host gia' partito (`in_transito`, come lo scrive
        `_trasferisci_all_host`). «Rimborsa» non deve restituire all'ospite: l'host ha gia'
        incassato e la seconda volta la pagheremmo noi. I passi di sicurezza qui NON falliscono
        da soli -- `annulla` sulla garanzia rilasciata risponde `ok: False` senza sollevare e
        `in_transito -> trattenuto` e' una transizione permessa -- quindi il freno deve guardare
        la garanzia e il payout PRIMA di toccare date e soldi, come `rimborsa_dovuto`."""
        rif, idem = self._prenota_e_paga("2026-09-24", "2026-09-26", "pi_host_gia_pagato")
        self.assertEqual((self.sys.garanzia.stato(rif) or {}).get("stato"), "in_garanzia",
                         "setup: dopo il pagamento la garanzia doveva essere aperta")
        self.assertTrue(self.sys.garanzia.conferma_ospite(rif).get("ok"), "setup: rilascio")
        stato_payout = self.sys.payout.stato_di(rif)
        self.assertIn(stato_payout, ("in_attesa", "maturato"),
                      "setup: dopo il pagamento il bonifico all'host doveva esistere")
        if stato_payout == "in_attesa":
            self.assertTrue(self.sys.payout.aggiorna_stato(rif, "maturato"), "setup: maturato")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup: partito")
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        riga = [p for p in adm["prenotazioni"] if p.get("idem_key") == idem][0]
        self.assertFalse(riga.get("rimborsabile"),
                         "il pannello offre «Rimborsa» su una prenotazione il cui trasferimento "
                         "all'host e' gia' partito: %r" % ({k: riga.get(k) for k in
                                                           ("stato", "rimborsabile")},))
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-24",
                         "check_out": "2026-09-26", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(self._rimborsi(), [],
                         "PERDITA PIENA: rimborsato l'ospite su una prenotazione il cui "
                         "trasferimento all'host era gia' partito. Risposta: %r %r" % (s, res))
        self.assertEqual((s, res.get("errore")), (409, "escrow_gia_liquidato"),
                         "la rotta doveva rifiutare prima di toccare date e soldi: %r" % (res,))
        self.assertEqual(self.sys.payout.stato_di(rif), "in_transito",
                         "l'etichetta del bonifico e' cambiata: «trattenuto» su soldi gia' usciti")

    def test_IL_FRENO_GUARDA_GARANZIA_E_BONIFICO_OGNUNO_DA_SOLO(self):
        """Il freno ha due occhi e ognuno deve bastare da solo: senza questi casi separati, togliere
        uno dei due lascerebbe verde la prova qui sopra (che li accende tutti e due insieme).
        Garanzia rilasciata col bonifico non ancora partito: e' la regola della cancellazione
        dell'host (soggiorno confermato = soldi dell'host, si passa dall'arbitrato). Bonifico
        partito con la garanzia ancora aperta: i soldi sono fuori comunque."""
        casi = (("2026-09-27", "2026-09-28", True, ("maturato",)),
                ("2026-09-28", "2026-09-29", False, ("maturato", "in_transito")),
                ("2026-09-29", "2026-09-30", False, ("maturato", "in_transito", "pagato")))
        for ci, co, rilascia, passi in casi:
            with self.subTest(garanzia_rilasciata=rilascia, bonifico=passi[-1]):
                del CHIAMATE[:]
                rif, idem = self._prenota_e_paga(ci, co, "pi_freno_" + ci[-2:])
                if rilascia:
                    self.assertTrue(self.sys.garanzia.conferma_ospite(rif).get("ok"), "setup")
                for p in passi:
                    if self.sys.payout.stato_di(rif) != p:
                        self.assertTrue(self.sys.payout.aggiorna_stato(rif, p), "setup: " + p)
                s, res = self.g("POST", "/api/admin/rimborso",
                                {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                                 "idem_key": idem}, {"X-Admin-Key": "ak"})
                self.assertEqual((s, res.get("errore"), self._rimborsi()),
                                 (409, "escrow_gia_liquidato", []),
                                 "il freno non ha fermato «Rimborsa»: %r" % (res,))

    def test_RIMBORSO_RIPETUTO_NON_RESTITUISCE_DUE_VOLTE(self):
        """Doppio clic dell'operatore. Lo stato e' gia' 'rimborsato': non deve partire una
        seconda richiesta."""
        rif, idem = self._prenota_e_paga("2026-09-15", "2026-09-17")
        corpo = {"alloggio_id": "casa", "check_in": "2026-09-15",
                 "check_out": "2026-09-17", "idem_key": idem}
        self.g("POST", "/api/admin/rimborso", corpo, {"X-Admin-Key": "ak"})
        self.g("POST", "/api/admin/rimborso", corpo, {"X-Admin-Key": "ak"})
        self.assertEqual(len(self._rimborsi()), 1,
                         "due richieste di rimborso per la stessa prenotazione: l'ospite "
                         "riceve il doppio e la differenza la mettiamo noi")

    def test_SENZA_IL_PAGAMENTO_NON_INVENTA_UN_RIMBORSO(self):
        """Prenotazione mai pagata (nessun webhook, nessun payment_intent): non c'e' niente da
        restituire. Deve NON chiamare Stripe e NON dichiarare un rimborso avvenuto (S7: se
        manca la premessa il controllo non e' verde, e' non eseguito)."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-25",
                       "check_out": "2026-09-27", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rb.it"})
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = [p for p in adm["prenotazioni"] if p.get("check_in") == "2026-09-25"][0]["idem_key"]
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-25",
                         "check_out": "2026-09-27", "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        self.assertEqual(self._rimborsi(), [],
                         "ha chiesto a Stripe di rimborsare una prenotazione mai pagata")


# ─────────────────────────────────────────────────────────────────────────────
# LA LISTA DEI RIMBORSI DOVUTI — le guardie del progetto in 6 punti (2026-08-16)
# ─────────────────────────────────────────────────────────────────────────────

import threading

STRIPE_FINTO = {"rimborsi_per_pi": {}, "per_chiave": {}, "esplode": False,
                "barriera_rimborso": None,
                # S4 (16/10): i pagamenti che la banca ha contestato, e quelli su cui la domanda
                # «contestato?» non ha risposta (Stripe tace solo su quella lettura)
                "contestati": set(), "muti_sulla_contestazione": set()}
CHIAMATE_LISTA = []
_SERRATURA_FINTO_STRIPE = threading.Lock()


# ── L'ORACOLO INDIPENDENTE (collaudo 5) ─────────────────────────────────────────
# ⛔ Scritto QUI a mano dalla politica PUBBLICA (100% / 50% / 0% a scaglioni di giorni),
# NON importato da `fase111`: importarlo non sarebbe un secondo calcolo, sarebbe lo stesso
# calcolo chiamato due volte -- e due volte lo stesso errore da' lo stesso risultato.
# Anche l'aritmetica e' scritta diversa apposta: `fase111` lavora in bps (x/10000), qui in
# percento (x/100). Se un giorno una delle due divergesse, il confronto lo direbbe.
POLITICHE_ORACOLO = {
    "flessibile": ((1, 100), (0, 50)),
    "moderata": ((5, 100), (1, 50), (0, 0)),
    "rigida": ((30, 100), (7, 50), (0, 0)),
}


def _oracolo_rimborso(pagato_cents, giorni_all_arrivo, politica, entro_ripensamento):
    """SECONDO CALCOLO, scritto separatamente, che ricalcola da zero quanto spetta.

    Serve a rispondere a una domanda che nessun altro collaudo fa: *«e se fosse il MOTORE a
    sbagliare?»*. Tutti gli altri test confrontano il prodotto con se stesso; questo lo
    confronta con un conto fatto da un'altra parte."""
    if pagato_cents <= 0:
        return 0
    # La finestra di ripensamento vince su qualunque politica dell'host, ma non su un
    # soggiorno ormai imminente (arrivo sotto i 3 giorni).
    if entro_ripensamento and giorni_all_arrivo >= 3:
        return pagato_cents
    for soglia, percento in POLITICHE_ORACOLO[politica]:
        if giorni_all_arrivo >= soglia:
            return pagato_cents * percento // 100
    return 0


def _fetch_stripe_con_memoria(url, body, headers):
    """Finto Stripe che sa rispondere anche alla DOMANDA «esiste gia' un rimborso su questo
    pagamento?», e che RICORDA i rimborsi creati.

    Senza la lettura, «la verita' la dice Stripe» (punto 2) non e' collaudabile: un finto
    provider che risponde solo alle scritture costringerebbe la lista a fidarsi del nostro
    database, cioe' esattamente il difetto del 16 agosto (database 'rimborsato', Stripe zero).
    E senza la MEMORIA non si potrebbe distinguere «la riga sparisce perche' e' stata
    rimborsata» da «la riga sparisce perche' l'abbiamo tolta noi»."""
    import secrets
    from urllib.parse import urlparse, parse_qs
    CHIAMATE_LISTA.append({"url": url, "body": (body or b"").decode("utf-8", "replace"),
                           "headers": dict(headers or {})})
    if STRIPE_FINTO["esplode"]:
        raise RuntimeError("Stripe irraggiungibile: rete assente")
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    if not body and "/payment_intents/" in url:
        # LETTURA — GET /v1/payment_intents/pi_...?expand[]=latest_charge: «la banca ha
        # contestato?» (S4, 16/10). `disputed` c'e' sempre nell'oggetto Charge vero
        # (docs.stripe.com/api/charges/object); qui nessuna contestazione.
        pi = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if pi in STRIPE_FINTO["muti_sulla_contestazione"]:
            raise RuntimeError("Stripe irraggiungibile sulla lettura del pagamento")
        return {"id": pi, "latest_charge": {"id": "ch_" + pi[3:],
                                            "disputed": pi in STRIPE_FINTO["contestati"]}}
    if "/refunds" in url and not body:
        # LETTURA — GET /v1/refunds?payment_intent=pi_...
        pi = (parse_qs(urlparse(url).query).get("payment_intent") or [""])[0]
        return {"object": "list",
                "data": list(STRIPE_FINTO["rimborsi_per_pi"].get(pi, []))}
    if "/refunds" in url:
        # SCRITTURA — POST /v1/refunds
        # ⛔ QUI IL FINTO STRIPE DEDUPLICA SULL'`Idempotency-Key`, come quello vero: senza
        # questo comportamento il collaudo sulla concorrenza direbbe «due rimborsi partiti»
        # e accuserebbe un innocente. La documentazione (docs.stripe.com/api/idempotent_
        # requests) e' esplicita: richieste successive con la stessa chiave tornano lo STESSO
        # risultato. ⚠️ E dichiara anche il limite: l'esito viene salvato solo DOPO che
        # l'esecuzione e' iniziata, quindi due richieste davvero simultanee possono
        # confliggere ed essere ritentabili -- non e' una rete perfetta, e' una rete.
        campi = parse_qs(body.decode("utf-8"))
        pi = (campi.get("payment_intent") or [""])[0]
        chiave = {k.lower(): v for k, v in (headers or {}).items()}.get("idempotency-key", "")
        # ⛔ IL CANCELLETTO CHE FORZA LA GARA VERA. Senza, i due fili non si incontrano mai:
        # il primo finisce tutto il giro (chiedi a Stripe -> rimborsa) prima che il secondo
        # arrivi, il secondo vede «gia' rimborsato» e non chiama nemmeno. Il collaudo passava
        # perche' la gara NON AVVENIVA, non perche' la protezione reggeva -- e infatti il
        # Giudice della mutazione l'ha smascherato: la chiave resa instabile sopravviveva.
        # Qui i due fili si aspettano DENTRO la creazione del rimborso, cioe' tutti e due
        # hanno gia' chiesto «esiste?» e si sono sentiti dire di no. E' la finestra vera.
        barriera = STRIPE_FINTO.get("barriera_rimborso")
        if barriera is not None:
            try:
                barriera.wait()
            except Exception:
                pass
        if STRIPE_FINTO.get("esplode_sul_rimborso"):
            # pacco 1 (25/10): la risposta non arriva. Come un timeout vero, senza `code`.
            raise TimeoutError("The read operation timed out")
        # pacco 1 (25/10): lo stato con cui Stripe crea il rimborso ('pending' col saldo negativo)
        stato = STRIPE_FINTO.get("stato_rimborso") or "succeeded"
        with _SERRATURA_FINTO_STRIPE:
            if chiave and chiave in STRIPE_FINTO["per_chiave"]:
                return dict(STRIPE_FINTO["per_chiave"][chiave])
            rid = "re_" + secrets.token_hex(4)
            risposta = {"id": rid, "status": stato, "object": "refund"}
            if chiave:
                STRIPE_FINTO["per_chiave"][chiave] = risposta
            STRIPE_FINTO["rimborsi_per_pi"].setdefault(pi, []).append(
                {"id": rid, "status": stato,
                 "amount": int((campi.get("amount") or ["0"])[0] or 0)})
        return dict(risposta)
    return {"url": "https://t/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class TestLaListaDeiRimborsiDovuti(unittest.TestCase):
    """🔴🔴 IL DIFETTO PIU' GRAVE APERTO: LA CANCELLAZIONE DELL'OSPITE NON RESTITUISCE I SOLDI.

    Il 2026-08-16 e' stata riparata UNA delle due strade che portano a un rimborso: quella del
    pannello admin. L'altra -- l'ospite che cancella da solo -- calcola il dovuto secondo la
    politica (fase111), LIBERA le date, risponde «cancellata», e i soldi restano fermi finche'
    una persona non entra nel pannello e li manda a mano. Misurato: `grep "\\.rimborsa("` in
    produzione da' UN SOLO punto, dentro `_admin_rimborso`.

    ⛔ PERCHE' IL COLLAUDO SU SOLDI VERI NON POTEVA VEDERLO: il rimborso di prova e' stato
    fatto DAL PANNELLO, cioe' sull'unica strada che funzionava. La lezione e' nel registro:
    non basta «questa strada funziona?», serve «QUANTE strade portano qui?».

    🗣️ DECISIONE DEL FONDATORE: all'inizio il rimborso si fa A MANO, con una lista nel
    pannello e un pulsante. NON automatico -- *«se la macchina sbaglia ci rimetto conti,
    fiducia, credibilita'»*. L'automatico si accende dopo: prima si guadagna la fiducia.

    ⛔ E IL PEZZO CHE REGGE TUTTO IL RESTO: **la lista non si scrive, si CALCOLA.** Se la
    cancellazione INSERISSE una riga in una coda, il fallimento di quel passo (errore,
    riavvio, blocco) farebbe sparire la riga e nessuno lo saprebbe mai: il cliente aspetta per
    sempre. Invece la lista e' una DOMANDA rifatta a ogni apertura -- *«quali prenotazioni
    pagate e poi cancellate non hanno ancora un rimborso su Stripe?»* -- e una riga non puo'
    mancare, perche' nessuno deve ricordarsi di scriverla.

    Queste guardie sono state scritte PRIMA della riparazione (D20) e viste rosse.
    """

    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fetch_stripe_con_memoria)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        del CHIAMATE_LISTA[:]
        STRIPE_FINTO["rimborsi_per_pi"] = {}
        STRIPE_FINTO["per_chiave"] = {}
        STRIPE_FINTO["esplode"] = False
        STRIPE_FINTO["barriera_rimborso"] = None
        STRIPE_FINTO["contestati"] = set()
        STRIPE_FINTO["muti_sulla_contestazione"] = set()
        STRIPE_FINTO["stato_rimborso"] = None
        STRIPE_FINTO["esplode_sul_rimborso"] = False
        self.dir = tempfile.mkdtemp()
        d = self.dir
        # ⛔ `db_finanza` NON e' un dettaglio del banco: il giornale immutabile e' la sola
        # fonte che non perde una riga (i pendenti li cancella `pulisci_vecchi` a 26 ore).
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db", db_finanza=f"{d}/fin.db",
            commissione_bps=1000, psp_bps=0, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok",
            stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@ld.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.tok, self.hid = c["token"], c["host_id"]
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa", "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 50000,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "capacita": 4, "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 1, "prezzo_netto_cents": 50000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    # ── attrezzi ────────────────────────────────────────────────────────────
    def _prenota_e_paga(self, ci, co, pi_id):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ld.it"})
        # il numero della pagina c'e' sempre, anche senza `payment_intent`: con `pi_id=""` qui
        # nasceva «cs_» da solo, che dal gruppo H (_e_una_pagina) non e' una pagina
        cs = "cs_" + (pi_id or "nopi_" + b["riferimento"])
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": cs, "payment_intent": pi_id,
                                             "metadata": {"riferimento": b["riferimento"]}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        return b["riferimento"], b["voucher_token"]

    def _segnala(self, vt):
        """«C'e' un problema» premuto dall'ospite dentro le sue 24 ore (`nella_finestra`)."""
        with nella_finestra(self.sys, vt):
            return self.g("POST", "/api/garanzia/contesta", {"voucher_token": vt})

    def _cancella_da_ospite(self, ci, co, pi_id):
        """La strada che NON restituisce i soldi: `POST /api/concierge/cancella`."""
        rif, vt = self._prenota_e_paga(ci, co, pi_id)
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "setup: la cancellazione ospite deve riuscire: %r" % (canc,))
        return rif, canc

    def _lista(self):
        s, corpo = self.g("GET", "/api/admin/rimborsi_dovuti", None, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "la lista dei rimborsi dovuti non risponde: %r" % (corpo,))
        return corpo

    @staticmethod
    def _riga(corpo, rif):
        for r in (corpo.get("rimborsi") or []):
            if r.get("riferimento") == rif:
                return r
        return None

    def test_I5_una_pagata_senza_pi_non_spegne_il_bottone_di_tutti(self):
        """I5 (b3 di Proton, 11/11): nel giro degli allarmi una prenotazione PAGATA e viva
        senza `stripe_pi` si salta. Senza quel salto si chiedeva a Stripe `rimborsi_di("")`,
        la risposta «non lo so» rendeva la lista non controllabile, e il bottone si spegneva
        su TUTTE le righe: nessun ospite rimborsabile. Nessuna prova lo vedeva."""
        # buco I5-2 di PROTON (12/11): «continue» -> «break» restava verde. Serve una pagata
        # CON pi_ esaminata DOPO quella senza: Stripe dice di averla rimborsata e l'allarme
        # deve comparire. `pagati_recenti` va dal piu' nuovo (creato_ts DESC): la pagata senza
        # pi_ si fa piu' nuova di proposito, cosi' l'ordine non dipende dal secondo dell'orologio.
        rif_dopo, _ = self._prenota_e_paga("2026-09-24", "2026-09-26", "pi_b3_dopo")
        STRIPE_FINTO["rimborsi_per_pi"]["pi_b3_dopo"] = [
            {"id": "re_b3", "status": "succeeded", "amount": 30000}]
        rif_senza, _ = self._prenota_e_paga("2026-09-20", "2026-09-22", "")
        con = self.sys.pagamenti_pendenti._apri()
        try:
            con.execute("UPDATE pendenti SET creato_ts = creato_ts + 1000 WHERE riferimento=?",
                        (rif_senza,))
            con.commit()
        finally:
            con.close()
        ordine = [r.get("riferimento") for r in self.sys.pagamenti_pendenti.pagati_recenti()]
        self.assertLess(ordine.index(rif_senza), ordine.index(rif_dopo),
                        "premessa: la pagata senza pi_ va esaminata per prima: %r" % (ordine,))
        rif = self._paga_tardi_su_stanza_rubata("2026-09-18", "2026-09-20", "pi_b3_1")
        corpo = self._lista()
        self.assertIs(corpo.get("controllabile"), True,
                      "una pagata senza pi_ rende la lista non controllabile: %r" % (corpo,))
        self.assertTrue((self._riga(corpo, rif) or {}).get("bottone"),
                        "il bottone dell'ospite da rimborsare si e' spento: %r" % (corpo,))
        self.assertIn(rif_dopo, [a.get("riferimento") for a in corpo.get("allarmi") or []],
                      "dopo una pagata senza pi_ il giro degli allarmi si e' fermato: %r"
                      % (corpo,))

    def _paga_tardi_su_stanza_rubata(self, ci, co, pi_id):
        """STRADA 5: il cliente prenota, l'attesa scade, un ALTRO si prende la stanza, e solo
        dopo arriva il suo pagamento. Il re-blocco fallisce -- ed e' GIUSTO che fallisca, e'
        il sistema anti-doppia-prenotazione che fa il suo dovere -- ma il cliente resta con i
        soldi fuori e senza stanza."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ld.it"})
        self.assertEqual(s, 201, b)
        rif = b["riferimento"]
        pp = self.sys.pagamenti_pendenti
        rec = pp.info(rif)
        self.assertIsNotNone(rec, "setup: il pendente deve esistere")
        # lo sweeper: attesa scaduta -> 'scaduto', e le date tornano libere
        pp.scadi(rif)
        pp.scadenza_finita(rif)    # FB5: lo sweeper vero finisce i passi nello stesso giro
        self.sys.inventario.rilascia("casa", ci, co,
                                     idem_key=(rec.get("idem_key") or ("hold_" + rif)))
        # un altro cliente si prende la stanza, e ne ha pieno diritto
        ladro = self.sys.inventario.blocca("casa", ci, co, idem_key="veloce_" + rif)
        self.assertTrue(getattr(ladro, "ok", False),
                        "setup: dopo il rilascio la stanza doveva essere libera")
        # ...e solo ADESSO arriva il pagamento del primo
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + pi_id, "payment_intent": pi_id,
                                             "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        self.assertEqual(pp.info(rif)["stato"], "rimborsato",
                         "setup: stanza presa da altri -> il pagatore tardivo va rimborsato")
        return rif

    # ── LE STRADE CHE NON ARRIVANO IN LISTA ─────────────────────────────────
    # Contate il 2026-08-17 su ordine del fondatore («conta tutti i percorsi, senza fare lo
    # sbaglio che vedevate solo uno e ignoravate il resto»): SETTE strade portano a «il
    # cliente ha dei soldi da riavere», TRE ci arrivano. Queste sono le altre.
    def test_STRADA_5_PAGAMENTO_TARDIVO_SU_STANZA_GIA_PRESA_FINISCE_NELLA_LISTA(self):
        """⛔ Il sistema anti-doppia-prenotazione FUNZIONA, e non e' quello il difetto: e'
        proprio perche' si rifiuta di dare la stessa stanza due volte che il cliente resta
        pagante e senza stanza. Il sovra-affitto e' evitato, il RIMBORSO e' quello che avanza.

        Oggi quel punto marca il pendente e scrive `logger.error("RIMBORSARE: ...")` -- ma NON
        scrive nel giornale immutabile, e la lista dei rimborsi dovuti nasce dal giornale.
        Quel cliente non compare da nessuna parte: nessuno gli restituira' i soldi, perche'
        nessuno sa che aspetta. Un registro che qualcuno deve RICORDARSI di leggere non e'
        una coda di lavoro.

        VISTO ROSSO sul codice di produzione: la riga in lista non c'e'."""
        rif = self._paga_tardi_su_stanza_rubata("2026-09-18", "2026-09-20", "pi_tardivo_1")
        pagato = self._totale_ospite(rif)
        self.assertGreater(pagato, 0, "setup: il cliente deve aver pagato qualcosa")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "ha PAGATO, non ha la stanza, e non compare fra chi aspetta un rimborso")
        self.assertEqual(riga.get("dovuto_cents"), pagato,
                         "non ha avuto NIENTE in cambio: gli spetta tutto quello che ha "
                         "pagato, non una parte. Riga: %r" % (riga,))
        self.assertTrue(riga.get("bottone"),
                        "la riga c'e' ma non si puo' premere: %r" % (riga,))

    def test_STRADA_7_PAGAMENTO_SU_PRENOTAZIONE_NON_CONFERMABILE_FINISCE_NELLA_LISTA(self):
        """⛔ LA PIU' SILENZIOSA DELLE QUATTRO. Il cliente cancella PRIMA di pagare -- quindi
        non gli spetta niente, e infatti nel giornale non finisce nessuna riga -- ma il suo
        link di pagamento e' ancora vivo e il pagamento arriva lo stesso. Adesso i soldi sono
        da noi e la prenotazione non c'e' piu': non si puo' confermare (e giustamente non si
        conferma), quindi gli spetta tutto indietro.

        Oggi quel punto scrive SOLO `logger.error("RIMBORSARE: ...")` e torna: niente
        marchio, niente giornale, niente lista. E' l'unica delle sette che non lascia nemmeno
        un segno nel database -- l'unica traccia e' una riga di registro.

        VISTO ROSSO sul codice di produzione: la riga in lista non c'e'."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-22",
                       "check_out": "2026-09-24", "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ld.it"})
        self.assertEqual(s, 201, b)
        rif, vt = b["riferimento"], b["voucher_token"]
        # cancella PRIMA di pagare: non ha versato niente, non gli spetta niente
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, canc)
        self.assertIsNone(self._riga(self._lista(), rif),
                          "setup: senza aver pagato non deve esserci nessun rimborso dovuto")
        # ...ma il link di pagamento era ancora vivo, e il pagamento arriva lo stesso
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_tardi7", "payment_intent": "pi_tardi7",
                                             "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "i soldi sono arrivati su una prenotazione che non esiste piu', e chi li ha "
                  "versati non compare fra chi aspetta un rimborso: l'unica traccia e' una "
                  "riga di registro che qualcuno deve ricordarsi di leggere")
        self.assertGreater(riga.get("dovuto_cents", 0), 0,
                           "gli spetta indietro tutto quello che e' arrivato: %r" % (riga,))

    def test_STRADA_6_ANTICIPO_TARDIVO_SU_STANZA_GIA_PRESA_FINISCE_NELLA_LISTA(self):
        """⛔ COME LA 5, MA CON UNA CIFRA DIVERSA -- ed e' la cifra il punto. Nella «paga in
        struttura» online arriva SOLO l'anticipo: il saldo lo incassa l'host di persona.
        Restituire il totale renderebbe denaro che non abbiamo mai ricevuto, cioe' una
        perdita nostra su un disguido che non e' colpa di nessuno.

        VISTO ROSSO sul codice di produzione: la riga in lista non c'e'."""
        import os
        prec = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        try:
            ci, co = "2026-09-25", "2026-09-27"
            s, q = self.g("POST", "/api/concierge/quote",
                          {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
            self.assertEqual(s, 200, q)
            s, b = self.g("POST", "/api/concierge/book",
                          {"quote_token": q["quote_token"], "email": "cli@ld.it",
                           "modo_pagamento": "in_struttura"})
            self.assertEqual(s, 201, b)
            self.assertEqual(b.get("modo_pagamento"), "in_struttura",
                             "setup: doveva essere una prenotazione in struttura: %r" % (b,))
            anticipo = int(b["anticipo_online_cents"])
            self.assertGreater(anticipo, 0, "setup: l'anticipo dev'essere > 0")
            self.assertLess(anticipo, int(q["totale_cents"]),
                            "setup: l'anticipo dev'essere MENO del totale, altrimenti la "
                            "prova non distingue le due cifre e non prova niente")
            rif = b["riferimento"]
            pp = self.sys.pagamenti_pendenti
            rec = pp.info(rif)
            self.assertIsNotNone(rec, "setup: il pendente deve esistere")
            pp.scadi(rif)
            pp.scadenza_finita(rif)    # FB5: lo sweeper vero finisce i passi nello stesso giro
            self.sys.inventario.rilascia("casa", ci, co,
                                         idem_key=(rec.get("idem_key") or ("hold_" + rif)))
            ladro = self.sys.inventario.blocca("casa", ci, co, idem_key="veloce_ps_" + rif)
            self.assertTrue(getattr(ladro, "ok", False),
                            "setup: dopo il rilascio la stanza doveva essere libera")
            pl = json.dumps({"type": "checkout.session.completed",
                             "data": {"object": {"id": "cs_ps", "payment_intent": "pi_ps",
                                                 "metadata": {"riferimento": rif}}}})
            self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                            {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
            riga = self._riga(self._lista(), rif)
            self.assertIsNotNone(
                riga, "ha versato l'anticipo, non ha la stanza, e non compare fra chi aspetta "
                      "un rimborso")
            self.assertEqual(
                riga.get("dovuto_cents"), anticipo,
                "l'importo non e' l'anticipo: restituire il totale rende denaro mai incassato "
                "online -- il saldo lo avrebbe preso l'host di persona. Riga: %r" % (riga,))
        finally:
            if prec is None:
                os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
            else:
                os.environ["PAGA_STRUTTURA_ATTIVO"] = prec

    # ── g11-v2 (7/12, «autorizzato»): il segno «da rimborsare» che non si scrive ──────────
    # Nel pagamento tardivo su una stanza gia' presa `marca_da_rimborsare` stava dentro
    # `except Exception: pass` e il suo False non si guardava: la prenotazione restava 'pagato'
    # su una stanza di un altro, la riga del rimborso nasceva senza pulsante («date_liberate»
    # manca) e il webhook rispondeva 200, cioe' Stripe non ritentava mai piu'.
    def _tardivo_su_stanza_presa(self, ci, co, pi_id, marca, in_struttura=False):
        """STRADA 5 (o 6 con `in_struttura`) col PRIMO pagamento che passa da `marca` al posto
        di `marca_da_rimborsare`. Torna (rif, evento, stato, corpo, righe ERROR)."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        prenota = {"quote_token": q["quote_token"], "email": "cli@ld.it"}
        if in_struttura:
            prenota["modo_pagamento"] = "in_struttura"
        s, b = self.g("POST", "/api/concierge/book", prenota)
        self.assertEqual(s, 201, b)
        self.assertEqual(in_struttura, b.get("modo_pagamento") == "in_struttura",
                         "PREMESSA: modo di pagamento sbagliato: %r" % (b,))
        rif = b["riferimento"]
        pp = self.sys.pagamenti_pendenti
        rec = pp.info(rif)
        pp.scadi(rif)
        pp.scadenza_finita(rif)
        self.sys.inventario.rilascia("casa", ci, co,
                                     idem_key=(rec.get("idem_key") or ("hold_" + rif)))
        self.assertTrue(getattr(self.sys.inventario.blocca("casa", ci, co,
                                                           idem_key="veloce_" + rif), "ok", False),
                        "PREMESSA: dopo il rilascio la stanza doveva essere libera")
        # con l'«id» dell'evento (code-review 7/12): il ritentativo passa dall'archivio degli
        # eventi come in produzione, e un evento finito a 503 non deve risultare gia' fatto
        pl = json.dumps({"id": "evt_" + pi_id, "type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + pi_id, "payment_intent": pi_id,
                                             "metadata": {"riferimento": rif}}}})
        with mock.patch.object(pp, "marca_da_rimborsare", marca), \
                self.assertLogs("core_auto.server", level="WARNING") as log:
            s, c = self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                                   {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        return rif, pl, s, c, [r for r in log.output if r.startswith("ERROR")]

    def _ritenta(self, pl):
        return self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                               {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    def test_g11v2_marcatura_ESPLOSA_il_webhook_non_dice_gestito_e_il_ritentativo_sana(self):
        import sqlite3

        def esplode(rif):
            raise sqlite3.OperationalError("database is locked")
        rif, pl, s, c, errori = self._tardivo_su_stanza_presa(
            "2026-09-10", "2026-09-12", "pi_g11v2_a", esplode)
        pp = self.sys.pagamenti_pendenti
        self.assertEqual("pagato", pp.info(rif)["stato"], "PREMESSA: la marcatura non e' avvenuta")
        self.assertEqual(503, s, "segno «da rimborsare» NON scritto e risposta %r: Stripe non "
                                 "ritenta piu' e la prenotazione resta 'pagato' senza stanza -- "
                                 "%r" % (s, c))
        self.assertTrue([e for e in errori if "marcatura_rimborso_fallita" in e],
                        "nessun ERROR col suo codice: %r" % (errori,))
        s2, c2 = self._ritenta(pl)
        self.assertEqual(200, s2, "Stripe ritenta con l'archivio di nuovo in piedi: %r" % (c2,))
        self.assertEqual("rimborsato", pp.info(rif)["stato"])
        riga = self._riga(self._lista(), rif)
        self.assertTrue((riga or {}).get("bottone"),
                        "dopo il ritentativo il rimborso deve potersi premere: %r" % (riga,))

    def test_g11v2_marcatura_RIFIUTATA_in_silenzio_e_un_rosso(self):
        rif, _pl, s, c, errori = self._tardivo_su_stanza_presa(
            "2026-09-13", "2026-09-15", "pi_g11v2_b", lambda rif: False)
        self.assertEqual("pagato", self.sys.pagamenti_pendenti.info(rif)["stato"], "PREMESSA")
        self.assertEqual(503, s, "marcatura rifiutata e prenotazione ancora 'pagato': %r" % (c,))
        self.assertTrue([e for e in errori if "marcatura_rimborso_fallita" in e],
                        "nessun ERROR col suo codice: %r" % (errori,))

    def test_g11v2_gia_chiusa_da_un_altra_decisione_nessun_allarme_ne_ritentativo(self):
        """L'altra direzione (ferrea 10): la cancellazione dell'host vinta un istante prima. La
        marcatura vera risponde False (non retrocede un 'cancellata_host') e va bene cosi':
        niente ERROR di marcatura e niente 503, o Stripe ritenterebbe per tre giorni."""
        pp = self.sys.pagamenti_pendenti
        vera, esiti = pp.marca_da_rimborsare, []

        def chiusa_da_altri(rif):
            self.assertTrue(pp.marca_cancellata_host(rif), "PREMESSA: l'host chiude per primo")
            esiti.append(vera(rif))
            return esiti[-1]
        rif, _pl, s, c, errori = self._tardivo_su_stanza_presa(
            "2026-09-16", "2026-09-18", "pi_g11v2_c", chiusa_da_altri)
        self.assertEqual([False], esiti, "PREMESSA: la marcatura vera rifiuta un 'cancellata_host'")
        self.assertEqual("cancellata_host", pp.info(rif)["stato"])
        self.assertEqual(200, s, "prenotazione gia' chiusa: un 503 la fa ritentare per niente: "
                                 "%r" % (c,))
        self.assertEqual([], [e for e in errori if "marcatura_rimborso_fallita" in e])

    def _in_struttura(self, acceso):
        """PAGA_STRUTTURA_ATTIVO acceso o spento per una prova; ritorna come rimetterlo."""
        import os
        prec = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        if acceso:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"

        def rimetti():
            if prec is None:
                os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
            else:
                os.environ["PAGA_STRUTTURA_ATTIVO"] = prec
        return rimetti

    def test_g11v2_gia_segnata_da_rimborsare_nessun_allarme_ne_ritentativo(self):
        """Come sopra col segno gia' scritto ('rimborsato'): la marcatura risponde False ma lo
        stato e' quello giusto, quindi niente ERROR e niente 503. Online e anticipo."""
        pp = self.sys.pagamenti_pendenti
        vera = pp.marca_da_rimborsare

        def gia_segnata(rif):
            self.assertTrue(vera(rif), "PREMESSA: il segno si scrive")
            return False
        for n, struttura in enumerate((False, True)):
            with self.subTest(in_struttura=struttura):
                rimetti = self._in_struttura(struttura)
                try:
                    rif, _pl, s, c, errori = self._tardivo_su_stanza_presa(
                        "2026-09-0%d" % (2 + 3 * n), "2026-09-0%d" % (4 + 3 * n),
                        "pi_g11v2_e%d" % n, gia_segnata, in_struttura=struttura)
                finally:
                    rimetti()
                self.assertEqual("rimborsato", pp.info(rif)["stato"])
                self.assertEqual(200, s, "segno gia' scritto: un 503 la fa ritentare per niente: "
                                         "%r" % (c,))
                self.assertEqual([], [e for e in errori if "marcatura_rimborso_fallita" in e])

    def test_g11v2_chiusa_prima_del_ritentativo_nessuna_seconda_riga(self):
        """code-review 7/12 (Important): col 503 la prenotazione resta 'pagato' fino al
        ritentativo, e la riga del rimborso tardivo e' gia' nel giornale. Se nel frattempo una
        persona la chiude (admin, host), il ritentativo passava dal ramo «non confermabile» e
        scriveva una SECONDA riga di rimborso pieno per lo stesso pagamento. Online e anticipo."""
        import sqlite3

        def esplode(rif):
            raise sqlite3.OperationalError("database is locked")
        pp = self.sys.pagamenti_pendenti
        for n, struttura in enumerate((False, True)):
            with self.subTest(in_struttura=struttura):
                rimetti = self._in_struttura(struttura)
                try:
                    rif, pl, s, c, _e = self._tardivo_su_stanza_presa(
                        "2026-09-2%d" % (3 + 3 * n), "2026-09-2%d" % (5 + 3 * n),
                        "pi_g11v2_f%d" % n, esplode, in_struttura=struttura)
                    self.assertEqual(503, s, "PREMESSA: %r" % (c,))
                    self.assertTrue(pp.marca_da_rimborsare(rif),
                                    "PREMESSA: un'altra decisione la chiude prima del ritentativo")
                    s2, c2 = self._ritenta(pl)
                finally:
                    rimetti()
                self.assertEqual(200, s2, c2)
                righe = [m for m in self.sys.finanza.movimenti(rif) if m.get("tipo") == "rimborso"]
                self.assertEqual(1, len(righe), "DUE RIGHE DI RIMBORSO per un solo pagamento: %r"
                                 % (righe,))

    def test_g11v2_anticipo_tardivo_con_la_marcatura_esplosa_non_risponde_gestito(self):
        import os
        import sqlite3

        def esplode(rif):
            raise sqlite3.OperationalError("database is locked")
        prec = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        try:
            rif, pl, s, c, errori = self._tardivo_su_stanza_presa(
                "2026-09-19", "2026-09-21", "pi_g11v2_d", esplode, in_struttura=True)
            pp = self.sys.pagamenti_pendenti
            self.assertEqual("pagato", pp.info(rif)["stato"], "PREMESSA")
            self.assertEqual(503, s, "anticipo su stanza presa, marcatura fallita e risposta %r: "
                                     "%r" % (s, c))
            self.assertTrue([e for e in errori if "marcatura_rimborso_fallita" in e],
                            "nessun ERROR col suo codice: %r" % (errori,))
            s2, c2 = self._ritenta(pl)
            self.assertEqual(200, s2, c2)
            self.assertEqual("rimborsato", pp.info(rif)["stato"],
                             "il ritentativo rifa' la strada dell'anticipo tardivo")
        finally:
            if prec is None:
                os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
            else:
                os.environ["PAGA_STRUTTURA_ATTIVO"] = prec

    def test_IL_RIMBORSO_ADMIN_DI_UNA_PAGA_IN_STRUTTURA_RESTITUISCE_L_ANTICIPO(self):
        """⛔ DIFETTO VIVO trovato il 18/10 (verifica esterna di Google AI Studio, confermata
        leggendo `_admin_rimborso`): la sorella della STRADA 6, sul pulsante dell'admin. Nella
        «paga in struttura» la carta ha pagato SOLO l'anticipo; il pulsante chiedeva a Stripe il
        TOTALE del soggiorno. Stripe non restituisce piu' di quanto ha incassato: il rimborso
        falliva per intero (all'ospite non tornava nemmeno l'anticipo) e il giornale scriveva un
        debito pari al totale, cioe' denaro mai entrato online. Regola del fondatore (18/10):
        «incassiamo solo la commissione se paga in struttura» -> si restituisce l'anticipo, il
        saldo pagato di persona e' fra ospite e host."""
        import os
        prec = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        try:
            ci, co = "2026-09-20", "2026-09-22"
            s, q = self.g("POST", "/api/concierge/quote",
                          {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
            self.assertEqual(s, 200, q)
            s, b = self.g("POST", "/api/concierge/book",
                          {"quote_token": q["quote_token"], "email": "cli@ps.it",
                           "modo_pagamento": "in_struttura"})
            self.assertEqual(s, 201, b)
            self.assertEqual(b.get("modo_pagamento"), "in_struttura",
                             "setup: doveva essere una prenotazione in struttura: %r" % (b,))
            anticipo = int(b["anticipo_online_cents"])
            self.assertGreater(anticipo, 0, "setup: l'anticipo dev'essere > 0")
            self.assertLess(anticipo, int(q["totale_cents"]),
                            "setup: l'anticipo dev'essere MENO del totale, altrimenti la "
                            "prova non distingue le due cifre e non prova niente")
            rif = b["riferimento"]
            pl = json.dumps({"type": "checkout.session.completed",
                             "data": {"object": {"id": "cs_ps_adm", "payment_intent": "pi_ps_adm",
                                                 "metadata": {"riferimento": rif}}}})
            self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                            {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
            idem = self._riga_admin(rif)["idem_key"]
            del CHIAMATE_LISTA[:]
            s, res = self.g("POST", "/api/admin/rimborso",
                            {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                             "idem_key": idem}, {"X-Admin-Key": "ak"})
            self.assertEqual(s, 200, res)
            rimborsi = [c for c in CHIAMATE_LISTA if c["url"].endswith("/refunds")]
            self.assertEqual(len(rimborsi), 1, "a Stripe non e' arrivato nessun rimborso: %r"
                             % [c["url"] for c in CHIAMATE_LISTA])
            self.assertIn("amount=%d&" % anticipo, rimborsi[0]["body"] + "&",
                          "a Stripe si chiede di restituire una cifra diversa dall'anticipo "
                          "(%d): piu' di quanto ha incassato, il rimborso fallisce per intero. "
                          "Corpo: %r" % (anticipo, rimborsi[0]["body"]))
            debiti = [int(m.get("importo_cents") or 0) for m in self.sys.finanza.movimenti(rif)
                      if (m.get("tipo") or "") == "rimborso"]
            self.assertEqual(debiti, [anticipo],
                             "il giornale scrive un debito verso l'ospite diverso dall'anticipo "
                             "incassato online: %r" % (debiti,))
        finally:
            if prec is None:
                os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
            else:
                os.environ["PAGA_STRUTTURA_ATTIVO"] = prec

    # 🔴 DIFETTO VIVO (consegne 30, punto c), visto in produzione il 1/10 su a2c63fd8:
    # controversia decisa dal fondatore (12 centesimi al cliente, 11 all'host), e nell'elenco
    # delle prenotazioni il pannello admin offriva ancora «Rimborsa». Il server diceva
    # `rimborsabile` guardando solo il PAGAMENTO, e `_admin_rimborso` non guarda la garanzia:
    # premerlo libera le date, trattiene la quota gia' decisa per l'host, scrive nel giornale un
    # SECONDO «rimborso» dell'intero importo e lo restituisce intero su Stripe. Cioe' scavalca
    # l'arbitro: l'host perde la sua quota e il giornale conta piu' di quanto e' entrato. La
    # gemella c'e' gia' (la cancellazione dell'host risponde 409 `escrow_gia_liquidato` su una
    # garanzia 'risolto'). Due prove: il pannello non lo offre, la rotta non lo esegue.
    def _arbitro_ha_deciso(self, ci, co, pi_id):
        rif, vt = self._prenota_e_paga(ci, co, pi_id)
        s, c = self._segnala(vt)
        self.assertEqual(s, 200, "setup: la contestazione deve riuscire: %r" % (c,))
        s, out = self.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif, "percentuale_ospite": 50}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "setup: l'arbitrato deve riuscire: %r" % (out,))
        self.assertGreater(int(out.get("va_all_host_cents") or 0), 0,
                           "setup: all'host deve spettare una quota: %r" % (out,))
        return rif

    def _riga_admin(self, rif):
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, adm)
        righe = [p for p in adm["prenotazioni"] if str(p.get("idem_key", ""))[:24] == rif]
        self.assertEqual(len(righe), 1, "setup: la prenotazione non e' nell'elenco: %r" % (adm,))
        return righe[0]

    def test_DOPO_LA_DECISIONE_DELL_ARBITRO_IL_PANNELLO_NON_OFFRE_RIMBORSA(self):
        rif = self._arbitro_ha_deciso("2026-09-24", "2026-09-26", "pi_arbitro_offerta")
        riga = self._riga_admin(rif)
        self.assertEqual(riga.get("stato"), "pagata", "setup: %r" % (riga,))
        self.assertIs(riga.get("rimborsabile"), False,
                      "dopo la decisione dell'arbitro il pannello offre ancora «Rimborsa»: %r"
                      % (riga,))

    def test_DOPO_LA_DECISIONE_DELL_ARBITRO_IL_RIMBORSO_ADMIN_NON_TOCCA_NIENTE(self):
        ci, co = "2026-09-24", "2026-09-26"
        rif = self._arbitro_ha_deciso(ci, co, "pi_arbitro_rotta")

        def rimborsi_nel_giornale():
            return [(m["tipo"], m["importo_cents"]) for m in self.sys.finanza.movimenti(rif)
                    if m["tipo"] == "rimborso"]

        giornale_prima = rimborsi_nel_giornale()
        self.assertEqual(len(giornale_prima), 1, "setup: il giornale deve avere il rimborso "
                         "deciso dall'arbitro, uno solo: %r" % (giornale_prima,))
        payout_prima = dict(self.sys.payout.info(rif) or {})
        self.assertEqual(payout_prima.get("stato"), "maturato", "setup: %r" % (payout_prima,))
        idem = self._riga_admin(rif)["idem_key"]
        del CHIAMATE_LISTA[:]
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                         "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual((s, res.get("errore")), (409, "escrow_gia_liquidato"),
                         "il rimborso dal pannello scavalca la decisione dell'arbitro: %r" % (res,))
        self.assertEqual([c["url"] for c in CHIAMATE_LISTA
                          if "/refunds" in c["url"] and c["body"]], [],
                         "a Stripe e' partita una richiesta di rimborso")
        self.assertEqual(rimborsi_nel_giornale(), giornale_prima,
                         "il giornale ha un rimborso in piu' rispetto alla decisione")
        self.assertEqual(dict(self.sys.payout.info(rif) or {}), payout_prima,
                         "la quota dell'host decisa dall'arbitro e' stata toccata")
        self.assertEqual((self.sys.garanzia.stato(rif) or {}).get("stato"), "risolto")
        self.assertIs(self._riga_admin(rif).get("rimborsato"), False, "le date sono state liberate")

    def test_CON_LA_GARANZIA_ILLEGGIBILE_NIENTE_PULSANTE_E_NIENTE_RIMBORSO(self):
        """D19: il ramo di difesa costruito a mano. Se l'archivio della garanzia non si legge
        non si sa se l'arbitro ha deciso: l'elenco risponde lo stesso, senza «Rimborsa» e con
        la riga ERROR, e la rotta finisce in 500 senza liberare date ne' chiamare Stripe."""
        ci, co = "2026-09-20", "2026-09-22"
        rif, _vt = self._prenota_e_paga(ci, co, "pi_garanzia_rotta")

        class _GaranziaRotta:
            def stato(self, *a, **k):
                raise RuntimeError("archivio garanzia guasto")

        vera = self.sys.garanzia
        self.sys.garanzia = _GaranziaRotta()
        try:
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                riga = self._riga_admin(rif)
            self.assertEqual(riga.get("stato"), "pagata", "setup: %r" % (riga,))
            self.assertIs(riga.get("rimborsabile"), False,
                          "con la garanzia illeggibile il pannello offre «Rimborsa»: %r" % (riga,))
            righe = [r for r in reg.records if "garanzia illeggibile" in r.getMessage()]
            self.assertTrue(righe, "nessuna riga ERROR dice perche' manca il pulsante: %r"
                            % reg.output)
            # la riga porta LA traccia del guasto, del tipo giusto (non un «non e' nullo»)
            self.assertIsInstance(righe[0].exc_info, tuple, "la riga ERROR non porta la traccia")
            self.assertIsInstance(righe[0].exc_info[1], RuntimeError)
            self.assertEqual(str(righe[0].exc_info[1]), "archivio garanzia guasto")
            del CHIAMATE_LISTA[:]
            s, res = self.g("POST", "/api/admin/rimborso",
                            {"alloggio_id": "casa", "check_in": ci, "check_out": co,
                             "idem_key": riga["idem_key"]}, {"X-Admin-Key": "ak"})
            self.assertEqual(s, 500, res)
            self.assertEqual([c["url"] for c in CHIAMATE_LISTA
                              if "/refunds" in c["url"] and c["body"]], [],
                             "a Stripe e' partita una richiesta di rimborso")
        finally:
            self.sys.garanzia = vera
        self.assertIs(self._riga_admin(rif).get("rimborsato"), False, "le date sono state liberate")

    def test_LA_GARANZIA_SI_CERCA_COL_RIFERIMENTO_VERO_ANCHE_DOPO_UN_RIBLOCCO(self):
        """La chiave del calendario non e' sempre il riferimento: dopo un pagamento tardivo e'
        «reblock:<rif>» (lo prova la lista admin in test_fase83_server). Il freno deve chiedere
        alla garanzia il riferimento VERO, come fa `_admin_rimborso`: altrimenti su una
        prenotazione ribloccata e gia' decisa dall'arbitro «Rimborsa» tornerebbe."""
        chiesti = []

        class _Garanzia:
            def stato(self, rif):
                chiesti.append(rif)
                return {"stato": "risolto"}

        vera = self.sys.garanzia
        self.sys.garanzia = _Garanzia()
        try:
            rif = "r" * 24
            self.assertIs(self.r._garanzia_gia_divisa("reblock:" + rif), True)
            self.assertIs(self.r._garanzia_gia_divisa(rif + "f" * 40), True)
        finally:
            self.sys.garanzia = vera
        self.assertEqual(chiesti, [rif, rif])

    def test_STRADA_4_CONTROVERSIA_RISOLTA_FINISCE_NELLA_LISTA(self):
        """⛔ LA QUARTA STRADA, e l'unica diversa dalle altre tre: qui il soggiorno C'E' STATO.
        L'arbitro decide che all'ospite spetta indietro una parte della somma in garanzia, la
        risposta dice «esegui il rimborso Stripe di questo importo (manuale, controllato)» --
        e li' finisce. Nessuna riga nel giornale, quindi nessuna riga nella lista: quel
        cliente esiste solo nella memoria di chi ha arbitrato quel giorno.

        ⚠️ LIMITE DICHIARATO (D18 punto 3): la riga compare, il PULSANTE no, e non e' un
        difetto di questa riparazione. Il freno «date liberate» pretende una prenotazione
        chiusa, e qui le date sono legittimamente occupate perche' l'ospite ha davvero
        soggiornato. Rendere premibile questa riga significa allentare DUE freni sui soldi --
        le date, e «l'host e' gia' stato pagato», che nello split parziale scatta di proposito
        perche' la quota host parte subito. E' una decisione separata: qui si chiude la
        cecita', non si tocca un freno.

        VISTO ROSSO sul codice di produzione: la riga in lista non c'e'."""
        rif, vt = self._prenota_e_paga("2026-09-28", "2026-09-30", "pi_controversia")
        s, c = self._segnala(vt)
        self.assertEqual(s, 200, "setup: la contestazione deve riuscire: %r" % (c,))
        s, out = self.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif, "percentuale_ospite": 100},
                        {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "setup: l'arbitrato deve riuscire: %r" % (out,))
        dovuto = int(out.get("rimborso_cliente_cents") or 0)
        self.assertGreater(dovuto, 0,
                           "setup: al 100%% all'ospite deve spettare qualcosa: %r" % (out,))
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "l'arbitro ha deciso che gli spettano dei soldi, e quel cliente non compare "
                  "fra chi aspetta: la decisione vive solo nella risposta HTTP di quel momento")
        self.assertEqual(riga.get("dovuto_cents"), dovuto,
                         "l'importo in lista non e' quello deciso dall'arbitro: %r" % (riga,))

    def test_LA_VALUTA_NEL_GIORNALE_E_QUELLA_VERA_NON_SEMPRE_EURO(self):
        """⛔ QUESTO BUCO L'HA TROVATO LA MUTAZIONE, NON IO — ed e' il motivo per cui esiste.

        Le quattro strade riparate il 2026-08-17 scrivono `valuta=_dj.get("valuta") or "EUR"`,
        e TUTTE le guardie che avevo scritto erano in euro. Nove mutanti sono sopravvissuti
        perche' nessun collaudo costruiva una prenotazione in valuta straniera. Il piu' grave
        (`or` -> `and`) trasforma `"USD" and "EUR"` in **"EUR"**: una prenotazione in dollari
        finirebbe nel giornale contabile come una riga in euro, e i due importi non sono
        confrontabili. Un altro (`is not` -> `is`) svuota il record e ottiene lo stesso danno.

        ⚠️ E non e' un caso di laboratorio: il nostro regolamento prevede annunci non-euro
        PER PROGETTO (tariffa tecnica 7% + 0,25 in valuta diversa dall'euro), e il giornale
        dichiara di non sommare mai valute diverse.

        💡 Un buco di mutazione si chiude scrivendo il test che manca, non cambiando il codice:
        cambiare il codice per far tacere un mutante significa scrivere «non guardate piu' li'»
        su una riga che tocca i soldi."""
        s, _ = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa-usd", "titolo": "Casa USD", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 50000, "capacita": 4, "valuta": "USD",
                       "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 201, "setup: l'annuncio in USD non e' stato pubblicato")
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa-usd", "da": "2026-10-01", "a": "2026-10-31",
                "unita_totali": 1, "prezzo_netto_cents": 50000}, {"X-Host-Token": self.tok})

        def valute(rif):
            return [m.get("valuta") for m in self.sys.finanza.movimenti(str(rif))
                    if (m.get("tipo") or "") == "rimborso"]

        def paga(rif, pi_id):
            pl = json.dumps({"type": "checkout.session.completed",
                             "data": {"object": {"id": "cs_" + pi_id, "payment_intent": pi_id,
                                                 "metadata": {"riferimento": rif}}}})
            self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                            {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

        def prenota(ci, co):
            s, q = self.g("POST", "/api/concierge/quote",
                          {"alloggio_id": "casa-usd", "check_in": ci, "check_out": co,
                           "party": 2})
            self.assertEqual(s, 200, q)
            self.assertEqual(q.get("valuta"), "USD",
                             "setup: il preventivo non e' in dollari, la prova non prova "
                             "niente: %r" % (q,))
            s, b = self.g("POST", "/api/concierge/book",
                          {"quote_token": q["quote_token"], "email": "cli@usd.it"})
            self.assertEqual(s, 201, b)
            return b["riferimento"], b["voucher_token"]

        # ── STRADA 5: pagamento tardivo su stanza ripresa, in dollari ──
        ci, co = "2026-10-04", "2026-10-06"
        rif5, _ = prenota(ci, co)
        pp = self.sys.pagamenti_pendenti
        rec = pp.info(rif5)
        pp.scadi(rif5)
        pp.scadenza_finita(rif5)    # FB5: lo sweeper vero finisce i passi nello stesso giro
        self.sys.inventario.rilascia("casa-usd", ci, co,
                                     idem_key=(rec.get("idem_key") or ("hold_" + rif5)))
        ladro = self.sys.inventario.blocca("casa-usd", ci, co, idem_key="veloce_usd")
        self.assertTrue(getattr(ladro, "ok", False), "setup: la stanza doveva essere libera")
        paga(rif5, "pi_usd_5")
        self.assertEqual(valute(rif5), ["USD"],
                         "STRADA 5: il giornale ha segnato la valuta sbagliata su una "
                         "prenotazione in dollari: %r" % (valute(rif5),))

        # ── STRADA 7: pagamento su prenotazione non confermabile, in dollari ──
        rif7, vt7 = prenota("2026-10-10", "2026-10-12")
        s, _ = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt7})
        self.assertEqual(s, 200)
        self.assertEqual(valute(rif7), [],
                         "setup: senza aver pagato non deve esistere nessun rimborso")
        paga(rif7, "pi_usd_7")
        self.assertEqual(valute(rif7), ["USD"],
                         "STRADA 7: valuta sbagliata nel giornale: %r" % (valute(rif7),))

        # ── STRADA 4: controversia risolta, in dollari ──
        rif4, vt4 = prenota("2026-10-16", "2026-10-18")
        paga(rif4, "pi_usd_4")
        s, cst = self._segnala(vt4)
        self.assertEqual(s, 200, "setup: contestazione non aperta: %r" % (cst,))
        s, out = self.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif4, "percentuale_ospite": 100},
                        {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "setup: arbitrato fallito: %r" % (out,))
        self.assertEqual(valute(rif4), ["USD"],
                         "STRADA 4 (controversia): valuta sbagliata nel giornale: %r"
                         % (valute(rif4),))

        # ── STRADA 6: anticipo «paga in struttura», in dollari ──
        # ⛔ Questa mancava nel primo giro e un mutante e' sopravvissuto proprio qui: la
        # valuta della strada 6 non era sorvegliata da nessuno.
        import os as _os
        prec = _os.environ.get("PAGA_STRUTTURA_ATTIVO")
        _os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        try:
            ci6, co6 = "2026-10-22", "2026-10-24"
            s, q6 = self.g("POST", "/api/concierge/quote",
                           {"alloggio_id": "casa-usd", "check_in": ci6, "check_out": co6,
                            "party": 2})
            self.assertEqual(s, 200, q6)
            s, b6 = self.g("POST", "/api/concierge/book",
                           {"quote_token": q6["quote_token"], "email": "cli@usd.it",
                            "modo_pagamento": "in_struttura"})
            self.assertEqual(s, 201, b6)
            self.assertEqual(b6.get("modo_pagamento"), "in_struttura",
                             "setup: doveva essere in struttura: %r" % (b6,))
            rif6 = b6["riferimento"]
            rec6 = pp.info(rif6)
            pp.scadi(rif6)
            pp.scadenza_finita(rif6)    # FB5: lo sweeper vero finisce i passi nello stesso giro
            self.sys.inventario.rilascia("casa-usd", ci6, co6,
                                         idem_key=(rec6.get("idem_key") or ("hold_" + rif6)))
            l6 = self.sys.inventario.blocca("casa-usd", ci6, co6, idem_key="veloce_usd_6")
            self.assertTrue(getattr(l6, "ok", False), "setup: stanza doveva essere libera")
            paga(rif6, "pi_usd_6")
            self.assertEqual(valute(rif6), ["USD"],
                             "STRADA 6 (anticipo in struttura): valuta sbagliata nel "
                             "giornale: %r" % (valute(rif6),))
        finally:
            if prec is None:
                _os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
            else:
                _os.environ["PAGA_STRUTTURA_ATTIVO"] = prec

    def test_UN_RECORD_SENZA_totale_cents_NON_PERDE_L_IMPORTO(self):
        """⛔ ANCHE QUESTO L'HA TROVATO LA MUTAZIONE, e nasce da D19.

        Le righe nuove scrivono `int(_dj.get("totale_cents", 0) or
        _dj.get("prezzo_guest_cents", 0) or 0)`: un ripiego per i record che portano solo
        `prezzo_guest_cents`. Due mutanti sono sopravvissuti proprio su quel ripiego, perche'
        nessun collaudo costruiva un record fatto cosi' -- e un ramo difensivo che nessuno
        esegue e' indistinguibile da codice morto (D19). Il giorno che serve e' il giorno in
        cui il primo campo manca: il momento peggiore per scoprire che il secondo era rotto.

        Lo stato si costruisce A MANO, adesso, che costa tre righe: si toglie `totale_cents`
        dal record e si lascia `prezzo_guest_cents`. Se il ripiego non regge, il giornale
        registra ZERO e quel cliente non compare fra chi aspetta i suoi soldi."""
        import os as _os
        import sqlite3 as _sq
        ci, co = "2026-09-06", "2026-09-08"
        rif, _vt = self._prenota_e_paga_senza_pagare(ci, co)
        pp = self.sys.pagamenti_pendenti
        rec = pp.info(rif)
        dj = json.loads(rec.get("corpo_json") or "{}")
        atteso = int(dj.get("totale_cents") or 0)
        self.assertGreater(atteso, 0, "setup: il record deve avere un totale da spostare")
        dj["prezzo_guest_cents"] = atteso          # resta SOLO questo
        dj.pop("totale_cents", None)               # il primo campo NON c'e' piu'
        con = _sq.connect(_os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(dj), rif))
        con.close()
        self.assertIsNone(json.loads(pp.info(rif)["corpo_json"]).get("totale_cents"),
                          "setup: `totale_cents` doveva essere sparito dal record")
        # ── e adesso la strada 5: pagamento tardivo su stanza ripresa ──
        pp.scadi(rif)
        pp.scadenza_finita(rif)    # FB5: lo sweeper vero finisce i passi nello stesso giro
        self.sys.inventario.rilascia("casa", ci, co,
                                     idem_key=(rec.get("idem_key") or ("hold_" + rif)))
        ladro = self.sys.inventario.blocca("casa", ci, co, idem_key="veloce_legacy")
        self.assertTrue(getattr(ladro, "ok", False), "setup: stanza doveva essere libera")
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_legacy", "payment_intent": "pi_legacy",
                                             "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
        importi = [int(m.get("importo_cents") or 0)
                   for m in self.sys.finanza.movimenti(str(rif))
                   if (m.get("tipo") or "") == "rimborso"]
        self.assertEqual(importi, [atteso],
                         "STRADA 5: senza `totale_cents` il ripiego su `prezzo_guest_cents` "
                         "non regge: il giornale ha registrato %r invece di %d, e quel cliente "
                         "non compare fra chi aspetta i suoi soldi" % (importi, atteso))

        # ── LA STESSA COSA SULLA STRADA 7, e non e' pignoleria ──
        # ⛔ Il primo giro di questa guardia copriva solo la strada 5, e la mutazione ha
        # lasciato VIVO il mutante gemello sulla strada 7: la stessa riga, in un percorso che
        # avevo dimenticato. Due righe identiche non sono una guardia sola: ognuna va
        # attraversata dal suo percorso, o una delle due resta cieca.
        ci7, co7 = "2026-09-11", "2026-09-13"
        rif7, vt7 = self._prenota_e_paga_senza_pagare(ci7, co7)
        rec7 = pp.info(rif7)
        dj7 = json.loads(rec7.get("corpo_json") or "{}")
        atteso7 = int(dj7.get("totale_cents") or 0)
        self.assertGreater(atteso7, 0, "setup: serve un totale da spostare")
        dj7["prezzo_guest_cents"] = atteso7
        dj7.pop("totale_cents", None)
        con = _sq.connect(_os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(dj7), rif7))
        con.close()
        # cancella PRIMA di pagare -> la prenotazione non e' piu' confermabile...
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt7})
        self.assertEqual(s, 200, canc)
        # ...e il pagamento arriva comunque, perche' il link era ancora vivo
        pl7 = json.dumps({"type": "checkout.session.completed",
                          "data": {"object": {"id": "cs_legacy7",
                                              "payment_intent": "pi_legacy7",
                                              "metadata": {"riferimento": rif7}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl7,
                        {"Stripe-Signature": firma_di_test(pl7, WH, int(time.time()))})
        importi7 = [int(m.get("importo_cents") or 0)
                    for m in self.sys.finanza.movimenti(str(rif7))
                    if (m.get("tipo") or "") == "rimborso"]
        self.assertEqual(importi7, [atteso7],
                         "STRADA 7: senza `totale_cents` il ripiego non regge e i soldi "
                         "arrivati su una prenotazione che non esiste piu' non vengono "
                         "reclamati da nessuno: registrato %r invece di %d"
                         % (importi7, atteso7))

    def _prenota_e_paga_senza_pagare(self, ci, co):
        """Prenota e NON paga: serve a costruire stati che il pagamento chiuderebbe."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ld.it"})
        self.assertEqual(s, 201, b)
        return b["riferimento"], b["voucher_token"]

    # ── PUNTO 1: la lista si CALCOLA ────────────────────────────────────────
    def test_LA_CANCELLAZIONE_DELL_OSPITE_FINISCE_NELLA_LISTA(self):
        """⛔ LA GUARDIA DEL DIFETTO. Un cliente vero paga, cancella, e oggi i suoi soldi
        restano fermi senza che da nessuna parte esista l'elenco di chi aspetta.

        VISTO ROSSO sul codice di produzione: la rotta non esiste (404), cioe' la lista non
        c'e' -- ed e' peggio di una lista sbagliata, perche' non c'e' nemmeno il posto dove
        guardare per accorgersene."""
        rif, canc = self._cancella_da_ospite("2026-09-05", "2026-09-08", "pi_ospite_1")
        self.assertGreater(canc.get("rimborso_cents", 0), 0,
                           "setup: la politica flessibile deve rendere qualcosa: %r" % (canc,))
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "la prenotazione e' stata PAGATA, poi CANCELLATA dall'ospite, e i soldi non "
                  "sono partiti: deve comparire nella lista di chi aspetta. Non c'e'.")
        # L'importo e' quello CALCOLATO dalla politica, non il totale pagato: `fase111`
        # decide quanto spetta, e la lista non puo' ne' arrotondare ne' generalizzare.
        self.assertEqual(riga.get("dovuto_cents"), canc["rimborso_cents"],
                         "l'importo in lista non e' quello che la politica ha calcolato alla "
                         "cancellazione (%d): %r" % (canc["rimborso_cents"], riga))

    def test_LA_RIGA_NON_PUO_MANCARE_ANCHE_SE_IL_PENDENTE_E_STATO_PURGATO(self):
        """⛔ IL PUNTO 1 NELLA SUA FORMA PIU' DURA: la riga si regge sul GIORNALE IMMUTABILE
        (fase177), che non si purga mai, e non sulla tabella dei pendenti.

        ⚠️ Dal 2026-08-17 la pulizia di routine NON tocca piu' lo stato 'rimborsato' (con
        quel record se ne andava lo `stripe_pi`, cioe' il pulsante). Ma il pendente puo'
        sparire lo stesso -- rimozione diretta, perdita, ripristino parziale -- e in quel
        caso la riga deve restare visibile lo stesso, dicendo cosa manca. Qui il record
        viene tolto di proposito."""
        rif, _ = self._cancella_da_ospite("2026-09-10", "2026-09-12", "pi_ospite_2")
        self.assertIsNotNone(self._riga(self._lista(), rif), "setup: la riga dev'esserci prima")
        self.assertTrue(self.sys.pagamenti_pendenti.rimuovi(rif),
                        "setup: il pendente doveva esistere per poterlo togliere")
        self.assertIsNone(self.sys.pagamenti_pendenti.info(rif), "setup: pendente ancora vivo")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "la riga e' SPARITA con la purga dei pendenti: chi aspetta da piu' di 26 ore "
                  "esce dalla lista e non lo scopre nessuno. La lista non puo' reggersi su una "
                  "tabella che si cancella da sola.")
        self.assertFalse(riga.get("bottone"),
                         "senza il pendente non si conosce piu' il `pi_`: il bottone NON deve "
                         "esserci (punto 3), altrimenti si preme su un rimborso alla cieca")
        self.assertIn("payment_intent", riga.get("manca") or [],
                      "la riga non dichiara COSA manca: l'operatore non sa perche' non puo' "
                      "premere, e un dato mancante taciuto e' un finto verde")

    def test_LA_PURGA_NON_PUO_PORTARE_VIA_CHI_DEVE_RICEVERE_SOLDI(self):
        """⛔ IL PULSANTE NON PUO' SPARIRE PERCHE' SIAMO STATI NOI A BUTTARE VIA IL DATO.

        Il collaudo qui sopra prova la cosa giusta -- senza `pi_` il bottone non c'e',
        altrimenti sarebbe un rimborso alla cieca -- ma la sua PREMESSA era sbagliata, e la
        differenza sono i soldi di una persona vera. `pulisci_vecchi` non conta le ore dalla
        CANCELLAZIONE: le conta da `creato_ts`, che si scrive alla PRENOTAZIONE e non si
        aggiorna mai (fase162:119 e fase162:512). Quindi chi prenota il 1 settembre e cancella
        il 20 non aspetta 26 ore: perde il pulsante alla PRIMA pulizia utile.

        Qui la pulizia passa 27 ore dopo la PRENOTAZIONE -- cioe', nel mondo vero, un minuto
        dopo la cancellazione. Il record di chi deve ancora ricevere soldi deve essere ancora
        li'. Lo stato gemello `cancellata_host` non viene purgato affatto dalla stessa riga
        SQL: sono due stati di chiusura trattati in modo diverso, e quello che si rompe e'
        l'incoerente.

        ⛔ Non chiede di mostrare il bottone senza `pi_` (quel freno resta): chiede di non
        DISTRUGGERE il `pi_` di chi aspetta.

        VISTO ROSSO sul codice di produzione: il pendente viene cancellato, `pi_` si perde,
        `manca` contiene `payment_intent` e la riga resta in lista senza bottone -- per
        sempre, su ogni cancellazione avvenuta piu' di un giorno dopo la prenotazione."""
        ora_prenotazione = int(time.time())
        rif, canc = self._cancella_da_ospite("2026-09-14", "2026-09-16", "pi_ospite_purga")
        self.assertGreater(canc.get("rimborso_cents", 0), 0,
                           "setup: la politica flessibile deve rendere qualcosa: %r" % (canc,))
        prima = self._riga(self._lista(), rif)
        self.assertIsNotNone(prima, "setup: la riga deve esserci prima della pulizia")
        self.assertTrue(prima.get("bottone"),
                        "setup: prima della pulizia il bottone c'e': %r" % (prima,))
        # `fase83_server.py:9992` chiama `pulisci_vecchi()` senza argomenti: orologio vero e
        # soglia di 26 ore misurata su `creato_ts`. Qui si riproduce quel passaggio.
        self.sys.pagamenti_pendenti.pulisci_vecchi(ora_ts=ora_prenotazione + 27 * 3600)
        self.assertIsNotNone(
            self.sys.pagamenti_pendenti.info(rif),
            "la pulizia di routine ha portato via il record di una prenotazione che deve "
            "ancora restituire dei soldi: con lui se ne va il `pi_`, e quel rimborso non si "
            "puo' piu' eseguire dal pannello. Lo stato 'cancellata_host' non viene purgato: "
            "'rimborsato' non puo' essere trattato in modo diverso")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "la riga e' sparita dalla lista dopo la pulizia")
        self.assertNotIn("payment_intent", riga.get("manca") or [],
                         "il `pi_` e' stato perso da una pulizia di routine: %r" % (riga,))
        self.assertTrue(
            riga.get("bottone"),
            "il bottone non c'e' piu' dopo una pulizia di routine: il rimborso A MANO che il "
            "fondatore ha chiesto diventa impossibile dal pannello proprio nel caso NORMALE "
            "(si cancella giorni dopo aver prenotato). Riga: %r" % (riga,))

    # ── PUNTO 2: la verita' la dice Stripe ──────────────────────────────────
    def test_LA_VERITA_LA_DICE_STRIPE_NON_IL_NOSTRO_DATABASE(self):
        """Punto 2. Il nostro stato dice 'rimborsato' da sempre -- lo diceva anche il 16
        agosto, quando su Stripe non c'era un centesimo. Quindi la lista NON guarda il nostro
        stato: chiede a Stripe se su quel `pi_` esiste un `re_`."""
        rif, _ = self._cancella_da_ospite("2026-09-14", "2026-09-16", "pi_ospite_3")
        self.assertIsNotNone(self._riga(self._lista(), rif),
                             "setup: senza rimborso su Stripe la riga dev'esserci")
        letture = [c for c in CHIAMATE_LISTA if "/refunds" in c["url"] and not c["body"]]
        self.assertTrue(letture,
                        "la lista non ha MAI chiesto a Stripe se il rimborso esiste: si sta "
                        "fidando del nostro database, che il 16 agosto diceva 'rimborsato' su "
                        "un conto dove non era arrivato niente. Chiamate: %r"
                        % [c["url"] for c in CHIAMATE_LISTA])
        self.assertTrue(any("pi_ospite_3" in c["url"] for c in letture),
                        "ha interrogato Stripe, ma non sul pagamento di questa prenotazione")

    def test_SE_STRIPE_HA_GIA_RIMBORSATO_LA_RIGA_NON_C_E_PIU(self):
        """L'altra meta' del punto 2: un rimborso fatto a mano dal pannello Stripe non deve
        restare in lista, o l'operatore lo rifa' e l'ospite riceve il doppio."""
        rif, _ = self._cancella_da_ospite("2026-09-18", "2026-09-20", "pi_ospite_4")
        self.assertIsNotNone(self._riga(self._lista(), rif), "setup")
        STRIPE_FINTO["rimborsi_per_pi"]["pi_ospite_4"] = [
            {"id": "re_fatto_a_mano", "status": "succeeded", "amount": 999999}]
        self.assertIsNone(
            self._riga(self._lista(), rif),
            "Stripe dice che i soldi sono gia' tornati indietro e la riga resta in lista: "
            "l'operatore preme di nuovo e l'ospite viene rimborsato DUE volte")

    def test_ALLARME_SE_STRIPE_HA_RIMBORSATO_E_NOI_NON_NE_SAPPIAMO_NULLA(self):
        """⛔ «Vale NEI DUE SENSI»: se Stripe ha rimborsato una prenotazione che per noi non e'
        nemmeno cancellata, i conti sono divergenti e nessuno se ne accorgerebbe. Sparire in
        silenzio dalla lista NON basta: dev'essere un allarme."""
        rif, _ = self._prenota_e_paga("2026-09-22", "2026-09-24", "pi_ospite_5")
        STRIPE_FINTO["rimborsi_per_pi"]["pi_ospite_5"] = [
            {"id": "re_misterioso", "status": "succeeded", "amount": 30000}]
        corpo = self._lista()
        allarmi = corpo.get("allarmi") or []
        self.assertTrue(
            any(a.get("riferimento") == rif for a in allarmi),
            "Stripe ha restituito i soldi di una prenotazione che per noi e' viva e pagata, e "
            "la lista tace: e' una divergenza sui conti che non ha nessuno che la guardi. "
            "Allarmi visti: %r" % (allarmi,))

    def test_UN_RIMBORSO_DI_ARBITRATO_DECISO_DA_NOI_NON_E_UNA_DIVERGENZA(self):
        """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.
        Trovata il 2026-09-15 rileggendo il registro dopo `collaudi/e2e_rimborso_stripe.py`
        contro Stripe di prova: dopo il ramo R6 (controversia risolta dall'arbitro, pulsante
        premuto, Stripe restituisce ESATTAMENTE la cifra decisa) il server scriveva
        `DIVERGENZA CONTI ... verificare a mano`. Ma quella prenotazione resta 'pagato' per
        costruzione, perche' il soggiorno c'e' stato, e il rimborso l'abbiamo deciso NOI e
        scritto nel giornale: non e' una divergenza. In produzione, dalla prima controversia
        vera, ogni apertura di questa lista avrebbe mandato un falso allarme su Telegram
        (ferrea 10). Le due direzioni in una prova sola: Stripe restituisce quanto deciso ->
        nessun allarme; Stripe restituisce PIU' di quanto deciso -> allarme."""
        import logging
        rif, vt = self._prenota_e_paga("2026-09-25", "2026-09-27", "pi_arbitrato_15_9")
        s, c = self._segnala(vt)
        self.assertEqual(s, 200, "setup: la contestazione deve riuscire: %r" % (c,))
        s, out = self.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif, "percentuale_ospite": 50}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "setup: l'arbitrato deve riuscire: %r" % (out,))
        deciso = int(out.get("rimborso_cliente_cents") or 0)
        self.assertGreater(deciso, 0, "setup: al 50%% all'ospite spetta qualcosa: %r" % (out,))

        errori = []

        class _Raccogli(logging.Handler):
            def emit(self, record):
                errori.append(record.getMessage())

        raccogli = _Raccogli(level=logging.ERROR)
        registro = logging.getLogger("core_auto.server")
        registro.addHandler(raccogli)
        try:
            STRIPE_FINTO["rimborsi_per_pi"]["pi_arbitrato_15_9"] = [
                {"id": "re_arbitrato", "status": "succeeded", "amount": deciso}]
            allarmi = self._lista().get("allarmi") or []
            self.assertFalse(
                any(a.get("riferimento") == rif for a in allarmi),
                "Stripe ha restituito ESATTAMENTE la cifra decisa dall'arbitro e la lista grida "
                "«i conti divergono»: e' un falso allarme su un rimborso fatto da noi. "
                "Allarmi: %r" % (allarmi,))
            self.assertFalse(any("DIVERGENZA CONTI" in e for e in errori),
                             "il registro scrive DIVERGENZA CONTI su un rimborso deciso da noi: "
                             "arriverebbe su Telegram entro 10 minuti. Righe: %r" % (errori,))
            # l'altra direzione: Stripe ha restituito PIU' di quanto abbiamo deciso
            STRIPE_FINTO["rimborsi_per_pi"]["pi_arbitrato_15_9"] = [
                {"id": "re_arbitrato", "status": "succeeded", "amount": deciso},
                {"id": "re_in_piu", "status": "succeeded", "amount": 1000}]
            allarmi = self._lista().get("allarmi") or []
            self.assertTrue(
                any(a.get("riferimento") == rif for a in allarmi),
                "Stripe ha restituito PIU' di quanto deciso dall'arbitro e la lista tace: questa "
                "si' che e' una divergenza. Allarmi: %r" % (allarmi,))
        finally:
            registro.removeHandler(raccogli)

    # ── PUNTO 3: prima di cliccare si vede tutto ────────────────────────────
    def test_PRIMA_DI_CLICCARE_SI_VEDE_TUTTO(self):
        """Punto 3: pagato · dovuto secondo la politica · da quanto aspetta · date liberate? ·
        passi di sicurezza riusciti? Sono le cinque cose che rendono la decisione una
        decisione e non un clic."""
        rif, _ = self._cancella_da_ospite("2026-09-26", "2026-09-28", "pi_ospite_6")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup")
        for campo in ("pagato_cents", "dovuto_cents", "attesa_ore",
                      "date_liberate", "passi_sicurezza_ok"):
            self.assertIn(campo, riga,
                          "manca «%s»: si chiede all'operatore di premere un bottone sui soldi "
                          "di una persona senza dirgli tutto. Riga: %r" % (campo, riga))
        self.assertTrue(riga.get("bottone"),
                        "tutti i dati ci sono e il bottone non c'e': %r" % (riga,))

    def test_SE_MANCA_UN_DATO_IL_BOTTONE_NON_C_E(self):
        """⛔ «Se manca uno di questi il bottone NON c'e'» -- non «c'e' ma sconsigliato»: un
        bottone premibile quando non si deve, prima o poi si preme.

        Qui manca il `payment_intent` (prenotazione pagata fuori da Stripe o webhook senza
        `pi_`): non si puo' rimborsare niente, e il bottone non deve esistere."""
        rif, vt = self._prenota_e_paga("2026-09-02", "2026-09-04", "")
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, canc)
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(
            riga, "senza `pi_` la riga sparisce del tutto: quei soldi non li reclama piu' "
                  "nessuno. Deve restare visibile, con scritto cosa manca")
        self.assertFalse(riga.get("bottone"),
                         "il bottone c'e' su una riga senza pagamento identificabile: "
                         "premerlo non restituisce niente e fa credere il contrario: %r" % (riga,))
        self.assertTrue(riga.get("manca"),
                        "non dichiara cosa manca: l'operatore vede un bottone spento e non sa "
                        "cosa fare -- e quello che non si sa fare non si fa")

    def test_S4_CON_LA_CONTESTAZIONE_DELLA_BANCA_O_SENZA_RISPOSTA_IL_BOTTONE_NON_C_E(self):
        """S4 (16/10). Stripe non rimborsa un pagamento contestato («non puoi emettere un
        rimborso al di fuori della procedura di contestazione quando ce n'e' una»,
        docs.stripe.com/disputes/how-disputes-work): la riga resta, il bottone no, e il
        pulsante risponde 409 col motivo senza mandare niente a Stripe. E se Stripe non dice se
        c'e' una contestazione, vale lo stesso: «non lo so» tiene i soldi fermi come un «si'».
        La prova di confronto (un terzo pagamento, ne' contestato ne' muto) col bottone acceso
        dice che a spegnerlo e' la contestazione, non qualcos'altro."""
        casi = (("pi_ospite_c1", "2026-09-10", "2026-09-12", "contestati",
                 ["contestazione_banca"]),
                ("pi_ospite_c2", "2026-09-14", "2026-09-16", "muti_sulla_contestazione",
                 ["verifica_contestazione"]),
                ("pi_ospite_c3", "2026-09-18", "2026-09-20", None, []))
        rif_di = {}
        for pi, ci, co, insieme, _ in casi:
            rif_di[pi], _c = self._cancella_da_ospite(ci, co, pi)
            if insieme:
                STRIPE_FINTO[insieme].add(pi)
        corpo = self._lista()
        for pi, _ci, _co, _ins, manca in casi:
            with self.subTest(pagamento=pi):
                riga = self._riga(corpo, rif_di[pi])
                self.assertIsNotNone(riga, "la riga deve restare visibile: %r" % (corpo,))
                self.assertEqual((riga.get("manca"), riga.get("bottone")), (manca, not manca),
                                 "riga %r" % (riga,))
        for pi, _ci, _co, _ins, manca in casi[:2]:
            with self.subTest(pulsante=pi):
                s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                                {"riferimento": rif_di[pi]}, {"X-Admin-Key": "ak"})
                self.assertEqual((s, res.get("manca")), (409, manca),
                                 "il pulsante doveva rifiutare col motivo: %r" % (res,))
        self.assertEqual(self._rimborsi_inviati(), [],
                         "sono partiti soldi su un pagamento contestato o non verificato")

    def _totale_ospite(self, rif):
        rec = self.sys.pagamenti_pendenti.info(rif) or {}
        dj = json.loads(rec.get("corpo_json") or "{}")
        return int(dj.get("totale_cents", 0) or dj.get("prezzo_guest_cents", 0) or 0)

    @staticmethod
    def _rimborsi_inviati():
        return [c for c in CHIAMATE_LISTA if "/refunds" in c["url"] and c["body"]]

    # ── PUNTO 4: i quattro freni sul denaro ─────────────────────────────────
    # ⛔ I DUE QUI SOTTO NON LI HO SCRITTI PERCHE' MI SONO VENUTI IN MENTE: li ha trovati
    # LA MUTAZIONE. Spegnendo il freno 1 e il freno 3 i test restavano VERDI — 3 giri su 3
    # ognuno — cioe' due dei quattro freni sui soldi non erano sorvegliati da nessuno,
    # perche' nessun collaudo costruiva mai lo stato in cui quel freno serve.
    # Un buco di mutazione si chiude scrivendo il test che manca, non cambiando il codice.
    def test_FRENO_1_UNA_RIGA_CHE_CHIEDE_PIU_DEL_PAGATO_NON_HA_IL_BOTTONE(self):
        """L'ingresso che distingue il codice sano dal guasto, MISURATO e non dichiarato (B6):
        una prenotazione incassata X, il cui giornale dichiara dovuto 10 volte X.

        Come ci si arriva nel mondo vero: un errore nel calcolo della politica, o una tassa
        contata due volte. Il freno non serve quando i conti tornano — serve **quel** giorno,
        ed e' l'unico giorno in cui nessuno lo sta guardando."""
        rif, vt = self._prenota_e_paga("2026-09-04", "2026-09-06", "pi_ospite_14")
        pagato = self._totale_ospite(rif)
        self.assertGreater(pagato, 0, "setup: il totale incassato dev'essere noto")
        # `evento_id` vale 'rimborso:<rif>' ed e' IDEMPOTENTE: questa riga scritta PRIMA
        # vince sulla cancellazione che segue, che trovera' l'evento gia' presente.
        self.sys.finanza.movimento(tipo="rimborso", riferimento=rif,
                                   soggetto="ospite:" + rif, importo_cents=pagato * 10,
                                   valuta="EUR", causale="prova: dovuto maggiore del pagato")
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, canc)
        with self.assertLogs("core_auto", level="ERROR") as cattura:
            riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup: la riga dev'essere in lista")
        self.assertGreater(riga["dovuto_cents"], riga["pagato_cents"],
                           "setup: il giornale doveva dichiarare piu' dell'incassato: %r" % (riga,))
        # r2-bis (23/10/2026): la riga d'allarme dice le due cifre in euro, non in centesimi
        allarmi = [r.getMessage() for r in cattura.records
                   if "RIMBORSO DOVUTO INCOERENTE" in r.getMessage()]
        self.assertTrue(allarmi, cattura.output)
        d, p = riga["dovuto_cents"], riga["pagato_cents"]
        self.assertIn("dovuto %d.%02d EUR > pagato %d.%02d EUR:"
                      % (d // 100, d % 100, p // 100, p % 100), allarmi[0])
        self.assertIn("dovuto_maggiore_del_pagato", riga.get("manca") or [],
                      "la lista propone di restituire piu' di quanto l'ospite ha versato e "
                      "non lo dichiara: %r" % (riga,))
        self.assertFalse(riga.get("bottone"),
                         "il bottone e' premibile su una riga che farebbe uscire dalla cassa "
                         "piu' di quanto e' entrato: la differenza la mettiamo noi (D16)")
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                        {"riferimento": rif}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 409, "il pulsante doveva rifiutare: %r" % (res,))
        self.assertEqual(self._rimborsi_inviati(), [],
                         "sono partiti soldi per un importo maggiore dell'incassato")

    def test_FRENO_3_SE_IL_BONIFICO_ALL_HOST_E_GIA_PARTITO_NON_SI_RIMBORSA(self):
        """L'ingresso che distingue: il payout di quella prenotazione e' in stato `pagato`.

        ⛔ E' la PERDITA PIENA che D16 vieta: l'host ha gia' incassato, e se restituiamo
        anche all'ospite la stessa prenotazione e' stata pagata DUE volte — la seconda con
        soldi nostri. Il percorso e' quello vero (`trattenuto -> in_transito -> pagato`), non
        una scrittura a mano nel database: le transizioni sono quelle che il modulo consente."""
        rif, _ = self._cancella_da_ospite("2026-09-08", "2026-09-10", "pi_ospite_15")
        # ⛔ 26/10 (regressione della #279 trovata da PROTON): questa cancellazione ha una PENALE,
        # e la QUOTA dell'host pagata e' sua (`TestDopoUnaPenaleLaParteDellOspiteSiRimborsaAncora`
        # in test_fase83_server). Il doppio esborso vero e' l'host pagato PER INTERO: si costruisce.
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertTrue(self.sys.payout.imposta_importo(rif, pagato), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "pagato"), "setup")
        self.assertEqual(self.sys.payout.stato_di(rif), "pagato",
                         "setup: il bonifico all'host doveva risultare gia' partito")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup: la riga dev'essere in lista")
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "l'host e' gia' stato pagato e la lista non lo dichiara: %r" % (riga,))
        self.assertFalse(riga.get("passi_sicurezza_ok"),
                         "dice che i soldi sono in sicurezza mentre sono gia' usciti: %r" % (riga,))
        self.assertFalse(riga.get("bottone"),
                         "il bottone e' premibile: un clic e la stessa prenotazione e' pagata "
                         "due volte, la seconda a carico nostro")
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                        {"riferimento": rif}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 409, "il pulsante doveva rifiutare: %r" % (res,))
        self.assertEqual(self._rimborsi_inviati(), [],
                         "PERDITA PIENA: rimborsato l'ospite su una prenotazione il cui "
                         "bonifico all'host era gia' partito")

    def test_FRENO_MAI_PIU_DI_QUANTO_HA_PAGATO(self):
        """Freno 1 (aritmetico, non un'opinione). Il dovuto non puo' superare l'incassato: se
        succede e' un difetto del calcolo, e va fermato PRIMA di diventare un bonifico."""
        rif, _ = self._cancella_da_ospite("2026-09-06", "2026-09-09", "pi_ospite_7")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup")
        self.assertLessEqual(
            riga["dovuto_cents"], riga["pagato_cents"],
            "la lista propone di restituire piu' di quanto l'ospite ha versato: la differenza "
            "la mettiamo noi (D16, mai in perdita)")

    # ── PACCO 1 (25/10, «autorizzato»): voci 1 e 4 dell'elenco unico ─────────────────────
    def _pulisci_stripe_finto(self):
        STRIPE_FINTO["stato_rimborso"] = None
        STRIPE_FINTO["esplode_sul_rimborso"] = False

    def test_PACCO1_un_rimborso_PENDING_non_e_restituito_e_la_riga_resta_col_pulsante_spento(self):
        """Col saldo Stripe negativo un rimborso con carta resta 'pending' (e puo' finire 'failed').
        Prima il pulsante rispondeva 200 «soldi restituiti» e la riga spariva come gia' rimborsata."""
        self.addCleanup(self._pulisci_stripe_finto)
        STRIPE_FINTO["stato_rimborso"] = "pending"
        rif, _ = self._cancella_da_ospite("2026-09-11", "2026-09-13", "pi_pacco1_p")
        with self.assertLogs(level="ERROR") as reg:
            s, res = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif},
                            {"X-Admin-Key": "ak"})
        # il registro porta il re_ (mutante #279, :5688): chi lo rilegge sa quale rimborso seguire
        righe = [r for r in reg.output if "RIMBORSO DOVUTO IN_LAVORAZIONE" in r]
        rid_log = STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_p"][0]["id"]
        self.assertTrue(righe and ("stripe=" + rid_log) in righe[0], reg.output)
        self.assertEqual((202, "in_lavorazione"), (s, (res or {}).get("stato")),
                         "un rimborso NON ancora restituito detto restituito: %s %r" % (s, res))
        # il re_ di Stripe resta nella risposta: e' l'unico modo di ritrovarlo (mutante #279, :5690)
        rid = STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_p"][0]["id"]
        self.assertEqual(rid, res.get("stripe_refund_id"), res)
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "la riga e' sparita dalla lista con i soldi ancora in viaggio")
        self.assertIn("rimborso_in_corso", riga.get("manca") or [], riga)
        self.assertFalse(riga.get("bottone"), "il pulsante rifarebbe un rimborso gia' in corso")

    def test_PACCO1_un_timeout_sul_rimborso_e_ESITO_SCONOSCIUTO_non_nessun_rimborso(self):
        """La risposta di Stripe non arriva: il rimborso PUO' essere partito. Prima: 502
        «nessun rimborso e' partito», cioe' l'invito a rifarlo a mano e pagare due volte."""
        self.addCleanup(self._pulisci_stripe_finto)
        rif, _ = self._cancella_da_ospite("2026-09-14", "2026-09-16", "pi_pacco1_t")
        STRIPE_FINTO["esplode_sul_rimborso"] = True
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif},
                        {"X-Admin-Key": "ak"})
        self.assertEqual((202, "esito_sconosciuto"), (s, (res or {}).get("stato")),
                         "un timeout detto «non partito»: %s %r" % (s, res))
        self.assertNotIn("nessun rimborso", json.dumps(res))

    def test_PACCO1_il_rimborso_dell_ADMIN_pending_non_dice_eseguito(self):
        """`_admin_rimborso` (la decisione dell'admin, il totale): con 'pending' diceva «eseguito»."""
        self.addCleanup(self._pulisci_stripe_finto)
        STRIPE_FINTO["stato_rimborso"] = "pending"
        rif, _ = self._prenota_e_paga("2026-09-17", "2026-09-19", "pi_pacco1_a")
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        idem = [p for p in adm["prenotazioni"] if p.get("check_in") == "2026-09-17"][0]["idem_key"]
        s, res = self.g("POST", "/api/admin/rimborso",
                        {"alloggio_id": "casa", "check_in": "2026-09-17", "check_out": "2026-09-19",
                         "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        self.assertTrue(str(res.get("rimborso_stripe") or "").startswith("IN LAVORAZIONE"),
                        "il pannello dice eseguito un rimborso che Stripe non ha ancora fatto: %r"
                        % (res,))
        # e porta il re_ da seguire (mutante #279, :5306)
        rid = STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_a"][0]["id"]
        self.assertIn(rid, res.get("rimborso_stripe"), res)
        # Kimi K12 sulla #279: l'attesa si legge anche da un campo, non solo da una frase
        self.assertIs(res.get("rimborso_in_attesa"), True, res)
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "la lista dei rimborsi dovuti deve seguire quel rimborso")
        self.assertIn("rimborso_in_corso", riga.get("manca") or [], riga)

    def test_PACCO1_bonifico_all_host_IN_TRANSITO_ferma_il_rimborso_dovuto(self):
        """Kimi K12 sulla #279: un bonifico riuscito scrive 'in_transito' e nessuno in produzione
        scrive mai 'pagato' (voce 17): il freno 3 guardava solo 'pagato', quindi con l'host gia'
        pagato il pulsante rimborsava anche l'ospite. Lo stato si costruisce come lo scrive il
        bonifico vero (`trattenuto -> in_transito`), non con un 'pagato' che il prodotto non usa."""
        rif, _ = self._cancella_da_ospite("2026-09-23", "2026-09-25", "pi_pacco1_tr")
        # host pagato PER INTERO (non la sua quota della penale, che e' sua: vedi la prova sopra)
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertTrue(self.sys.payout.imposta_importo(rif, pagato), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup: la riga dev'essere in lista")
        self.assertIn("payout_gia_pagato", riga.get("manca") or [], riga)
        self.assertFalse(riga.get("bottone"), riga)
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif},
                        {"X-Admin-Key": "ak"})
        self.assertEqual(s, 409, res)
        self.assertEqual(self._rimborsi_inviati(), [],
                         "DOPPIO ESBORSO: host gia' pagato e ospite rimborsato")

    def test_PACCO1B_garanzia_NON_divisa_e_host_pagato_il_freno_resta_lo_stato_del_bonifico(self):
        """Giudice sul diff della voce 173 (26/10): con `or` al posto di `and` in «garanzia dict E
        'risolto'» la prova sopravviveva. D19: una garanzia NON divisa (rilasciata all'host) che
        dichiara una quota larga, e il bonifico partito: il freno e' lo stato del bonifico, non il
        conto della divisione (che qui non c'e')."""
        rif, _ = self._cancella_da_ospite("2026-09-12", "2026-09-14", "pi_pacco1b_nd")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup")
        vera = self.sys.garanzia.stato

        def _rilasciata(r):
            st = dict(vera(r) or {})
            st.update(stato="rilasciato", host_riceve_cents=pagato)
            return st
        with mock.patch.object(self.sys.garanzia, "stato", side_effect=_rilasciata):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [], riga)
        self.assertFalse(riga.get("bottone"), riga)

    def test_PACCO1B_con_la_penale_un_bonifico_NON_partito_non_ferma_la_parte_dell_ospite(self):
        """Giudice sul diff della voce 173 (26/10): con `or` al posto di `and` in «payout presente
        E gia' partito» la prova sopravviveva. D19: la garanzia divisa dalla penale e la riga del
        bonifico rimasta all'importo pieno ma NON partita: nessun soldo e' uscito verso l'host, il
        pulsante dell'ospite non si ferma per un bonifico che non c'e' stato."""
        rif, _ = self._cancella_da_ospite("2026-09-15", "2026-09-17", "pi_pacco1b_np")
        self.assertEqual("risolto", (self.sys.garanzia.stato(rif) or {}).get("stato"),
                         "PREMESSA: la penale ha diviso la garanzia")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertTrue(self.sys.payout.imposta_importo(rif, pagato), "setup")
        self.assertNotIn(self.sys.payout.stato_di(rif), ("in_transito", "pagato"),
                         "PREMESSA: il bonifico non e' partito")
        riga = self._riga(self._lista(), rif)
        self.assertNotIn("payout_gia_pagato", riga.get("manca") or [], riga)

    def test_PACCO1B_quota_dell_host_piu_parte_dell_ospite_UGUALE_al_pagato_e_ammessa(self):
        """PROTON sul diff finale della 137 (26/10): con `<` al posto di `<=` in «dovuto + quota
        <= pagato» nessuna prova diventava rossa. D19: la garanzia divisa con ESATTAMENTE la quota
        che manca all'ospite per arrivare al pagato. Il confine e' ammesso: esce quanto e' entrato,
        nessun soldo nostro (D16)."""
        rif, _ = self._cancella_da_ospite("2026-09-15", "2026-09-17", "pi_pacco1b_cf")
        self.assertEqual("risolto", (self.sys.garanzia.stato(rif) or {}).get("stato"),
                         "PREMESSA: la penale ha diviso la garanzia")
        prima = self._riga(self._lista(), rif)
        pagato, dovuto = int(prima["pagato_cents"]), int(prima["dovuto_cents"])
        self.assertLess(0, dovuto, "PREMESSA")
        self.assertLess(dovuto, pagato, "PREMESSA: all'host resta una quota")
        self.assertNotIn(self.sys.payout.stato_di(rif), ("in_transito", "pagato"),
                         "PREMESSA: il bonifico non e' partito")
        vera = self.sys.garanzia.stato

        def _divisa_al_confine(r):
            st = dict(vera(r) or {})
            st.update(stato="risolto", host_riceve_cents=pagato - dovuto)
            return st
        with mock.patch.object(self.sys.garanzia, "stato", side_effect=_divisa_al_confine):
            riga = self._riga(self._lista(), rif)
        self.assertNotIn("arbitrato_supera_il_pagato", riga.get("manca") or [], riga)
        self.assertIs(True, riga.get("passi_sicurezza_ok"),
                      "quota + dovuto == pagato fermato come se superasse il pagato: %r" % (riga,))

    def test_PACCO1B_garanzia_divisa_con_un_ALTRA_cifra_non_salta_il_freno_delle_date(self):
        """PROTON sul diff finale della 137 (26/10): con `arbitrato = risolta` sempre (al posto di
        «solo se la garanzia da' all'ospite ESATTAMENTE il dovuto») nessuna prova diventava rossa.
        D19: una garanzia 'risolto' con una cifra all'ospite DIVERSA dal dovuto, e le date NON
        liberate (pendente ancora 'pagato'): non e' l'arbitrato di questa riga, il freno delle date
        resta."""
        rif, _ = self._cancella_da_ospite("2026-09-18", "2026-09-20", "pi_pacco1b_ac")
        dovuto = int(self._riga(self._lista(), rif)["dovuto_cents"])
        pp, gz = self.sys.pagamenti_pendenti, self.sys.garanzia
        vero_info, vera_stato = pp.info, gz.stato

        def _ancora_pagata(r):
            rec = vero_info(r)
            return dict(rec, stato="pagato") if (r == rif and rec) else rec

        def _divisa_altrove(r):
            st = dict(vera_stato(r) or {})
            st.update(stato="risolto", ospite_rimborso_cents=dovuto + 1)
            return st
        with mock.patch.object(pp, "info", side_effect=_ancora_pagata), \
                mock.patch.object(gz, "stato", side_effect=_divisa_altrove):
            riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "PREMESSA: la riga e' in lista")
        self.assertIs(False, riga.get("date_liberate"), "PREMESSA: date non liberate")
        self.assertIs(False, riga.get("arbitrato"), riga)
        self.assertIn("date_liberate", riga.get("manca") or [],
                      "una divisione con un'altra cifra salta il freno delle date: %r" % (riga,))

    # ── VOCE 175 (Kimi K18 punto 5, 26/10): il freno 3 guarda lo stato del payout, non il giornale ──
    # `_payout_trattieni` trasforma un bonifico gia' partito ('in_transito') in 'trattenuto', e nella 174
    # il payout sparisce mentre il giornale ha `payout_host`: col pulsante acceso l'host e' pagato e
    # l'ospite rimborsato. Il bonifico partito si scrive come lo scrive quello vero: 'in_transito' e la
    # riga `payout_host` del giornale.
    def _bonifico_partito_per(self, rif, importo):
        self.assertTrue(self.sys.payout.imposta_importo(rif, importo), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup")
        self.r._giornale(tipo="payout_host", riferimento=rif, soggetto="host:" + self.hid,
                         importo_cents=importo, valuta="EUR", causale="prova 175: bonifico partito")

    def _con_la_garanzia_rilasciata(self, rif, quota):
        """La garanzia data all'host (il «tutto ok» della 174): il ramo NON 'risolto' del freno 3."""
        vera = self.sys.garanzia.stato

        def _rilasciata(r):
            st = dict(vera(r) or {})
            if r == rif:
                st.update(stato="rilasciato", host_riceve_cents=quota)
            return st
        return mock.patch.object(self.sys.garanzia, "stato", side_effect=_rilasciata)

    def test_175_bonifico_partito_e_payout_TRATTENUTO_il_pulsante_resta_spento(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_tr")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.r._payout_trattieni(rif), "setup")
        self.assertEqual("trattenuto", self.sys.payout.stato_di(rif),
                         "PREMESSA: `_payout_trattieni` ferma un bonifico gia' partito in 'trattenuto'")
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "HOST GIA' PAGATO (giornale) E PULSANTE DELL'OSPITE ACCESO: il registro dice "
                      "'trattenuto' e il freno non legge il giornale: %r" % (riga,))
        self.assertFalse(riga.get("bottone"), riga)

    def test_175_bonifico_partito_e_payout_SPARITO_il_pulsante_resta_spento(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_sp")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.sys.payout.rimuovi(rif), "setup")
        self.assertIsNone(self.sys.payout.info(rif), "PREMESSA: la riga del registro e' sparita")
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "HOST GIA' PAGATO (giornale) E PULSANTE DELL'OSPITE ACCESO: la riga del registro "
                      "non c'e' piu' e il freno non legge il giornale: %r" % (riga,))
        self.assertFalse(riga.get("bottone"), riga)

    def test_175_con_la_penale_un_bonifico_partito_OLTRE_la_quota_e_poi_trattenuto_ferma(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_rq")
        self.assertEqual("risolto", (self.sys.garanzia.stato(rif) or {}).get("stato"),
                         "PREMESSA: la penale ha diviso la garanzia")
        quota = int(self.sys.garanzia.stato(rif)["host_riceve_cents"])
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertLess(quota, pagato, "PREMESSA")
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.r._payout_trattieni(rif), "setup")
        self.assertEqual("trattenuto", self.sys.payout.stato_di(rif), "PREMESSA")
        riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "ALL'HOST SONO USCITI %d (giornale) OLTRE LA QUOTA %d E IL PULSANTE DELL'OSPITE E' "
                      "ACCESO: %r" % (pagato, quota, riga))
        self.assertFalse(riga.get("bottone"), riga)

    def test_175_con_la_penale_la_QUOTA_partita_NON_ferma_la_parte_dell_ospite(self):
        # il silenzio (ferrea 10): la quota della penale e' dell'host, partita e anche 'trattenuto'
        # dopo, non e' un doppio esborso
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_qq")
        quota = int(self.sys.garanzia.stato(rif)["host_riceve_cents"])
        self._bonifico_partito_per(rif, quota)
        self.assertTrue(self.r._payout_trattieni(rif), "setup")
        riga = self._riga(self._lista(), rif)
        self.assertNotIn("payout_gia_pagato", riga.get("manca") or [],
                         "la quota della penale, che e' dell'host, ferma il rimborso dell'ospite: %r"
                         % (riga,))
        self.assertIs(True, riga.get("passi_sicurezza_ok"), riga)

    def test_175_registro_dei_bonifici_ASSENTE_il_pulsante_resta_spento(self):
        # D19: il componente che il freno interroga non c'e' (avvio monco): «non lo so» non e' «via
        # libera». Ramo 'risolto' (la penale di questo banco).
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_na")
        self.sys.payout = None
        riga = self._riga(self._lista(), rif)
        self.assertIn("stato_payout_sconosciuto", riga.get("manca") or [],
                      "senza il registro dei bonifici il freno 3 da' via libera: %r" % (riga,))
        self.assertIs(False, riga.get("passi_sicurezza_ok"), riga)
        self.assertFalse(riga.get("bottone"), riga)

    def test_175_registro_dei_bonifici_ASSENTE_anche_nel_ramo_normale(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_175_nn")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.sys.payout = None
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("stato_payout_sconosciuto", riga.get("manca") or [],
                      "senza il registro dei bonifici il freno 3 da' via libera: %r" % (riga,))
        self.assertIs(False, riga.get("passi_sicurezza_ok"), riga)
        self.assertFalse(riga.get("bottone"), riga)

    def test_registro_dei_bonifici_ILLEGGIBILE_il_pulsante_resta_spento(self):
        """Variante della voce 345 (26/12): il registro c'e' ma non si legge. Il commento del freno
        crede che la lettura sollevi; invece dava "", cioe' «l'host non e' stato pagato»."""
        from test_stanza_fantasma import _LetturaRotta
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_345_il")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        vera, scatti = self.sys.payout._apri, []
        with self._con_la_garanzia_rilasciata(rif, pagato), \
                mock.patch.object(self.sys.payout, "_apri", side_effect=lambda: _LetturaRotta(
                    vera(), "SELECT stato FROM payout", scatti)):
            riga = self._riga(self._lista(), rif)
        self.assertTrue(scatti, "il guasto finto non e' scattato: prova vuota")
        self.assertIn("stato_payout_sconosciuto", riga.get("manca") or [],
                      "registro illeggibile e il freno 3 da' via libera: %r" % (riga,))
        self.assertIs(False, riga.get("passi_sicurezza_ok"), riga)
        self.assertFalse(riga.get("bottone"), riga)

    # ── (f3) 13/12: dopo uno storno il freno 3 conta i soldi RIMASTI all'host ──
    # Il libro scrive il ritorno del bonifico (`bonifico_tornato`, da `_bonifico_tornato`): un
    # bonifico tornato indietro TUTTO non e' piu' dall'host e non toglie il rimborso all'ospite;
    # uno tornato in parte, o uno 'in_transito' (una persona lo sta ripagando), ferma ancora.
    def _tornato_per(self, rif, importo):
        self.r._giornale(tipo="bonifico_tornato", riferimento=rif, soggetto="host:" + self.hid,
                         importo_cents=importo, valuta="EUR",
                         evento_id="bonifico_tornato:tr_f3:%d" % importo,
                         causale="prova f3: bonifico tornato indietro da Stripe")
        self.assertIn(importo, [int(m["importo_cents"]) for m in self.sys.finanza.movimenti(rif)
                                if m.get("tipo") == "bonifico_tornato"],
                      "PREMESSA: il libro ha il ritorno del bonifico")

    def _arrivato_e_tornato(self, pi_, tornato_su_cento=100):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", pi_)
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "pagato"), "setup: arrivato in banca")
        self._tornato_per(rif, pagato * tornato_su_cento // 100)
        return rif, pagato

    def test_f3_bonifico_ARRIVATO_e_poi_tornato_TUTTO_non_ferma_il_rimborso(self):
        rif, pagato = self._arrivato_e_tornato("pi_f3_tt")
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertNotIn("payout_gia_pagato", riga.get("manca") or [],
                         "IL BONIFICO E' TORNATO TUTTO DA STRIPE E L'OSPITE NON PUO' ESSERE "
                         "RIMBORSATO: il freno conta la partenza e non il ritorno: %r" % (riga,))
        self.assertIs(True, riga.get("passi_sicurezza_ok"), riga)

    def test_f3_bonifico_ARRIVATO_e_tornato_IN_PARTE_ferma_ancora(self):
        rif, pagato = self._arrivato_e_tornato("pi_f3_ip", tornato_su_cento=60)
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "all'host restano soldi del bonifico e il pulsante dell'ospite e' acceso: %r"
                      % (riga,))
        self.assertFalse(riga.get("bottone"), riga)

    def test_f3_un_PAGATO_senza_niente_nel_libro_ferma_ancora(self):
        """Mutazione della #395 (riga `tornato_host > 0` del freno 3): l'eccezione di (f3) vale
        solo se il libro ha il RITORNO. Un 'pagato' che il libro non conosce (bonifico pagato
        prima della voce 175, o partenza non scritta) non ha niente di tornato: l'host ha i soldi,
        e rimborsare l'ospite e' il doppio esborso. Con `>= 0` passava."""
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_f3_pl")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertTrue(self.sys.payout.imposta_importo(rif, pagato), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "in_transito"), "setup")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "pagato"), "setup")
        self.assertEqual([], [m for m in self.sys.finanza.movimenti(rif)
                              if m.get("tipo") in ("payout_host", "bonifico_tornato")],
                         "PREMESSA: il libro non ha ne' la partenza ne' il ritorno")
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [],
                      "HOST PAGATO (registro) E PULSANTE DELL'OSPITE ACCESO: %r" % (riga,))
        self.assertFalse(riga.get("bottone"), riga)

    def test_f3_un_IN_TRANSITO_tornato_tutto_ferma_ancora(self):
        # dopo lo storno 'in_transito' vuol dire che una persona lo sta ripagando a mano (f2), o
        # che l'avviso non e' riuscito a fermarlo: nel dubbio l'ospite aspetta, decide una persona
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_f3_it")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self._tornato_per(rif, pagato)
        self.assertEqual("in_transito", self.sys.payout.stato_di(rif), "PREMESSA")
        with self._con_la_garanzia_rilasciata(rif, pagato):
            riga = self._riga(self._lista(), rif)
        self.assertIn("payout_gia_pagato", riga.get("manca") or [], riga)
        self.assertFalse(riga.get("bottone"), riga)

    def test_f3_con_la_penale_un_bonifico_OLTRE_la_quota_tornato_TUTTO_non_ferma(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_f3_rq")
        self.assertEqual("risolto", (self.sys.garanzia.stato(rif) or {}).get("stato"), "PREMESSA")
        quota = int(self.sys.garanzia.stato(rif)["host_riceve_cents"])
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self.assertLess(quota, pagato, "PREMESSA")
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "pagato"), "setup")
        self._tornato_per(rif, pagato)
        riga = self._riga(self._lista(), rif)
        self.assertNotIn("payout_gia_pagato", riga.get("manca") or [],
                         "il bonifico oltre la quota e' TORNATO tutto e ferma ancora l'ospite: %r"
                         % (riga,))
        self.assertIs(True, riga.get("passi_sicurezza_ok"), riga)

    def test_f3_bonifico_tornato_TUTTO_su_prenotazione_rimborsata_si_toglie(self):
        # come D1 (12/10): una riga 'trattenuto' senza soldi rimasti all'host, lasciata, resta per
        # sempre fra i soldi «Fermi» del pannello host, e col pulsante «Lo pago io a mano» (f2)
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_f3_tg")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self.assertTrue(self.r._payout_trattieni(rif), "setup")
        self.assertEqual("trattenuto", self.sys.payout.stato_di(rif), "PREMESSA")
        self._tornato_per(rif, pagato)
        self.assertTrue(self.r._payout_trattieni(rif))
        self.assertIsNone(self.sys.payout.info(rif),
                          "bonifico tornato tutto, prenotazione rimborsata: la riga resta 'trattenuto'")

    def test_f3_bonifico_tornato_IN_PARTE_su_prenotazione_rimborsata_resta(self):
        rif, _ = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_f3_tr")
        pagato = int(self._riga(self._lista(), rif)["pagato_cents"])
        self._bonifico_partito_per(rif, pagato)
        self._tornato_per(rif, pagato // 2)
        self.assertTrue(self.r._payout_trattieni(rif))
        self.assertEqual("trattenuto", self.sys.payout.stato_di(rif),
                         "all'host restano soldi: la riga la guarda una persona")

    def test_PACCO1_un_rimborso_PARZIALE_non_e_un_rimborso_fatto(self):
        """Kimi K12 sulla #279: «gia' rimborsato» voleva dire «almeno un centesimo»: 40 restituiti
        su 100 dovuti toglievano la riga e i 60 sparivano. E con 40 riusciti + 60 in corso il
        pending non teneva la riga. Ora: restituito solo se copre il dovuto."""
        rif, _ = self._cancella_da_ospite("2026-09-26", "2026-09-28", "pi_pacco1_pz")
        dovuto = int(self._riga(self._lista(), rif)["dovuto_cents"])
        self.addCleanup(self._pulisci_stripe_finto)
        STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_pz"] = [
            {"id": "re_parte", "status": "succeeded", "amount": dovuto * 2 // 5}]
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "un rimborso parziale ha tolto la riga: il resto sparisce")
        self.assertIn("rimborso_parziale", riga.get("manca") or [], riga)
        self.assertFalse(riga.get("bottone"), "la chiave e' la stessa: ripremere non da' il resto")
        STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_pz"].append(
            {"id": "re_resto", "status": "pending", "amount": dovuto - dovuto * 2 // 5})
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "riuscito + in corso: la riga deve restare finche' Stripe decide")
        self.assertIn("rimborso_in_corso", riga.get("manca") or [], riga)

    def test_PACCO1_con_un_dovuto_NON_POSITIVO_e_nessun_rimborso_la_riga_non_e_restituita(self):
        """Mutante della #279 sopravvissuto nel job `caselle` (fase83 `_rimborso_dovuto_scheda`,
        `fatti > 0` -> `fatti >= 0`): un dovuto <= 0 non nasce mai, perche' `_giornale` rifiuta
        gli importi non positivi. D19: lo stato impossibile si costruisce a mano. La regola scritta
        accanto alla riga dice che con un dovuto non positivo serve almeno un rimborso riuscito:
        con ZERO rimborsi su Stripe la riga non puo' dirsi «gia' rimborsata»."""
        rif, _ = self._cancella_da_ospite("2026-09-02", "2026-09-04", "pi_pacco1_zero")
        self.assertIsNotNone(self._riga(self._lista(), rif), "setup: la riga dev'essere in lista")
        fc = self.sys.finanza
        veri = fc.movimenti

        def _dovuto_a_zero(r):
            return [dict(m, importo_cents=0) if m.get("tipo") == "rimborso" else m
                    for m in veri(r)]
        with mock.patch.object(fc, "movimenti", side_effect=_dovuto_a_zero):
            riga, stripe_ok = self.r._rimborso_dovuto_scheda(rif)
        self.assertTrue(stripe_ok and riga is not None and riga.get("dovuto_cents") == 0,
                        "PREMESSA: la scheda col dovuto a zero e Stripe letto: %r" % (riga,))
        self.assertIs(riga["gia_rimborsato"], False,
                      "dovuto a zero e nessun rimborso su Stripe detto «gia' rimborsato»: %r"
                      % (riga,))

    def test_PACCO1_un_rimborso_PENDING_su_una_prenotazione_VIVA_e_una_divergenza(self):
        """Stripe sta restituendo soldi su una prenotazione che per noi e' ancora pagata e viva:
        anche se non e' ancora 'succeeded' i conti divergono (mutante #279, :5581)."""
        self.addCleanup(self._pulisci_stripe_finto)
        rif, _ = self._prenota_e_paga("2026-09-20", "2026-09-22", "pi_pacco1_v")
        STRIPE_FINTO["rimborsi_per_pi"]["pi_pacco1_v"] = [
            {"id": "re_fuori_da_noi", "status": "pending", "amount": 5000}]
        allarmi = self._lista().get("allarmi") or []
        self.assertIn(rif, [a.get("riferimento") for a in allarmi],
                      "un rimborso in corso su una prenotazione viva non e' segnalato: %r" % allarmi)

    def test_FRENO_IL_PULSANTE_PREMUTO_DUE_VOLTE_NON_RIMBORSA_DUE_VOLTE(self):
        """Freno 2: chiave d'idempotenza stabile. Rete che cade o doppio clic non raddoppiano.
        E dopo il primo clic la riga esce dalla lista perche' STRIPE la conferma, non perche'
        l'abbiamo tolta noi (il finto provider ricorda i rimborsi creati)."""
        rif, _ = self._cancella_da_ospite("2026-09-11", "2026-09-13", "pi_ospite_8")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup")
        for _ in range(2):
            s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                            {"riferimento": rif}, {"X-Admin-Key": "ak"})
            self.assertEqual(s, 200, "il pulsante della lista non risponde: %r" % (res,))
        creazioni = [c for c in CHIAMATE_LISTA if "/refunds" in c["url"] and c["body"]]
        self.assertEqual(len(creazioni), 1,
                         "due richieste di rimborso per la stessa prenotazione: l'ospite "
                         "riceve il doppio e la differenza la mettiamo noi. Viste: %r"
                         % [c["body"] for c in creazioni])
        chiave = {k.lower(): v for k, v in creazioni[0]["headers"].items()}.get("idempotency-key", "")
        self.assertIn(rif, chiave,
                      "la chiave d'idempotenza non e' legata alla prenotazione (%r): non "
                      "protegge da un ritentativo di rete" % (chiave,))
        self.assertIsNone(self._riga(self._lista(), rif),
                          "rimborsato e ancora in lista: l'operatore lo rifara'")

    def test_FRENO_NON_SI_RIMBORSA_SE_I_PASSI_DI_SICUREZZA_NON_SONO_RIUSCITI(self):
        """Freno 3 (D16). Se il payout all'host e' gia' partito, rimborsare significa pagare
        DUE volte la stessa prenotazione, e la seconda la paghiamo noi. Nel dubbio i soldi non
        partono da soli: si grida e decide una persona."""
        class _Rotto:
            def __getattr__(self, nome):
                def _boom(*a, **k):
                    raise RuntimeError("componente guasto: %s" % nome)
                return _boom

        rif, _ = self._cancella_da_ospite("2026-09-16", "2026-09-18", "pi_ospite_9")
        self.sys.payout = _Rotto()
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup")
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                        {"riferimento": rif}, {"X-Admin-Key": "ak"})
        creazioni = [c for c in CHIAMATE_LISTA if "/refunds" in c["url"] and c["body"]]
        self.assertEqual(creazioni, [],
                         "i soldi sono partiti mentre il payout non era in sicurezza: "
                         "rischio di pagare due volte la stessa prenotazione")

    def test_FRENO_L_IMPORTO_NON_SI_SCRIVE_A_MANO(self):
        """Freno 4: la cifra la calcola `fase111` e l'operatore la conferma. Un importo
        arrivato dalla richiesta e' una cifra scritta a mano su soldi veri."""
        rif, canc = self._cancella_da_ospite("2026-09-21", "2026-09-23", "pi_ospite_10")
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                        {"riferimento": rif, "importo_cents": 999999}, {"X-Admin-Key": "ak"})
        creazioni = [c for c in CHIAMATE_LISTA if "/refunds" in c["url"] and c["body"]]
        self.assertEqual(len(creazioni), 1, "nessun rimborso inviato: %r" % (res,))
        self.assertNotIn("amount=999999", creazioni[0]["body"],
                         "ha rimborsato la cifra arrivata dalla RICHIESTA: chiunque possa "
                         "chiamare la rotta sceglie quanto far uscire dalla cassa")

    # ── PUNTO 5: il tempo diventa visibile ──────────────────────────────────
    def test_IL_TEMPO_E_VISIBILE_E_IL_CONTO_STA_IN_CIMA(self):
        """Punto 5. In UE i rimborsi hanno un termine di legge: una coda senza scadenza non e'
        una coda, e' un cassetto."""
        rif, _ = self._cancella_da_ospite("2026-09-24", "2026-09-26", "pi_ospite_11")
        corpo = self._lista()
        self.assertEqual(corpo.get("in_attesa"), len(corpo.get("rimborsi") or []),
                         "il numero in cima non coincide con le righe: %r" % (corpo,))
        self.assertGreaterEqual(corpo["in_attesa"], 1)
        riga = self._riga(corpo, rif)
        self.assertIsInstance(riga.get("attesa_ore"), int,
                              "non si sa da quanto quella persona aspetta: %r" % (riga,))

    # ── PUNTO 6: lo strumento controlla se stesso (D18 condizione 1) ────────
    def test_SE_NON_PUO_INTERROGARE_STRIPE_NON_DICE_LISTA_VUOTA(self):
        """⛔ LISTA VUOTA = «niente da fare». LISTA NON CARICATA = «non lo so». Confonderle e'
        il modo esatto in cui un cassiere si convince che la cassa e' a posto.

        Qui Stripe non risponde: la lista NON deve presentarsi come vuota e in ordine."""
        rif, _ = self._cancella_da_ospite("2026-09-27", "2026-09-29", "pi_ospite_12")
        STRIPE_FINTO["esplode"] = True
        corpo = self._lista()
        self.assertIs(corpo.get("controllabile"), False,
                      "Stripe e' irraggiungibile e la lista si dichiara attendibile lo stesso: "
                      "%r" % (corpo,))
        self.assertTrue(corpo.get("motivo_non_controllabile"),
                        "dice «non controllabile» senza dire perche': un osservabile debole e' "
                        "un difetto (regola ferrea 9)")
        for riga in (corpo.get("rimborsi") or []):
            self.assertFalse(riga.get("bottone"),
                             "offre il bottone senza aver potuto verificare su Stripe se il "
                             "rimborso e' gia' stato fatto: si rischia il doppio rimborso")

    def test_SENZA_IL_GIORNALE_NON_INVENTA_UNA_LISTA_VUOTA(self):
        """Stessa regola, guasto diverso: se il giornale immutabile e' spento la domanda non
        si puo' nemmeno porre. Deve dirlo, non rispondere «zero»."""
        self.sys.finanza = None
        corpo = self._lista()
        self.assertIs(corpo.get("controllabile"), False,
                      "il giornale e' spento e la lista risponde «nessun rimborso dovuto»: "
                      "e' un silenzio che sembra una buona notizia. %r" % (corpo,))

    # ── prova di rimozione: e se NON c'e' niente da rimborsare? ─────────────
    def test_A_MACCHINA_SANA_LA_LISTA_TACE(self):
        """Regola ferrea 10: un falso allarme e' un difetto quanto un allarme mancato. Una
        prenotazione pagata e MAI cancellata non deve comparire; una cancellata e MAI pagata
        nemmeno (non c'e' niente da restituire)."""
        self._prenota_e_paga("2026-09-03", "2026-09-05", "pi_sano_1")
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": "2026-09-07",
                       "check_out": "2026-09-09", "party": 2})
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ld.it"})
        self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        corpo = self._lista()
        self.assertIs(corpo.get("controllabile"), True, corpo)
        self.assertEqual(corpo.get("rimborsi"), [],
                         "grida su prenotazioni che non hanno nulla da restituire: un allarme "
                         "che grida sempre viene spento. %r" % (corpo,))

    def test_UN_RIFERIMENTO_OSTILE_NON_PUO_SCRIVERE_NEL_REGISTRO(self):
        """⛔ TROVATO DA CODEQL SULLA RICHIESTA DI UNIONE #59 (14 allarmi, 7 gravi), non da
        noi: `riferimento` arriva dal corpo della richiesta e finisce nel registro.

        Perche' qui e' peggio che altrove: **il Guardiano (fase186) legge gli ERROR del
        registro ogni giorno** — e' cosi' che un guasto sui soldi diventa visibile entro 24
        ore. Chi puo' infilare un a-capo dentro un riferimento puo' scrivere righe di allarme
        FALSE nel posto dove guardiamo per sapere se e' tutto a posto: puo' inventare un
        rimborso che non c'e' stato, o annegare quello vero.

        ⚠️ ONESTA' SUL RISCHIO: non ho dimostrato che oggi sia sfruttabile davvero (con un
        riferimento inventato il giornale non trova niente e la rotta esce 404 senza
        scrivere). Ma «oggi non si raggiunge» e' una conclusione **con una premessa**, non una
        proprieta' — e la premessa e' il comportamento di un'altra funzione (D19). Il giorno
        che cade, la cecita' resta. Qui si chiude come proprieta': un riferimento che non ha
        la forma di un riferimento non entra, e quindi non puo' finire da nessuna parte.

        Un riferimento vero e' `hmac-sha256:e9a39409f6d8` — 24 caratteri, misurato su 300
        generati: alfabeto `[0-9a-f:-]`. Niente spazi, niente a-capo, niente byte di controllo.
        """
        import logging as _lg

        class _Cattura(_lg.Handler):
            def __init__(self):
                _lg.Handler.__init__(self)
                self.righe = []

            def emit(self, record):
                try:
                    self.righe.append(record.getMessage())
                except Exception:
                    self.righe.append(str(record.msg))

        class _GiornaleRotto:
            def __getattr__(self, nome):
                def _boom(*a, **k):
                    raise RuntimeError("giornale guasto")
                return _boom

        ostile = ("hmac-sha256:aaaaaaaaaaaa\n"
                  "2026-08-16 03:00:00 ERROR core_auto.server RIMBORSO ESEGUITO "
                  "rif=vittima importo=9999999 stripe=re_falso")
        # Forzo il ramo che SCRIVE davvero nel registro: senza, la prova non attraversa
        # il punto guasto e sarebbe verde per il motivo sbagliato.
        self.sys.finanza = _GiornaleRotto()
        cattura = _Cattura()
        radice = _lg.getLogger("core_auto")
        radice.addHandler(cattura)
        try:
            s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                            {"riferimento": ostile}, {"X-Admin-Key": "ak"})
        finally:
            radice.removeHandler(cattura)
        self.assertEqual(s, 422,
                         "un riferimento con un a-capo dentro non e' un riferimento: va "
                         "rifiutato al confine, non trascinato dentro. Risposta: %r" % (res,))
        scritte = "\n".join(cattura.righe)
        self.assertNotIn("RIMBORSO ESEGUITO", scritte,
                         "il registro contiene una riga di allarme FABBRICATA da chi ha "
                         "chiamato la rotta: il Guardiano legge di qui. Scritte: %r"
                         % (cattura.righe,))
        for riga in cattura.righe:
            self.assertNotIn("\n", riga,
                             "una riga del registro contiene un a-capo scelto da FUORI: da "
                             "li' in poi chi legge il registro vede due righe dove ce n'era "
                             "una, e la seconda l'ha scritta un estraneo. Riga: %r" % (riga,))

    def test_LA_SCHEDA_NON_SCRIVE_NEL_REGISTRO_QUELLO_CHE_LE_DANNO(self):
        """⛔ LA DIFESA NON DEVE DIPENDERE DA CHI CHIAMA (D19).

        Il controllo al confine (`_admin_rimborsa_dovuto` rifiuta 422) e' giusto e resta, ma
        rende sicura **quella rotta**, non la funzione: `_rimborso_dovuto_scheda` e' chiamata
        anche dalla lista, e domani da qualcun altro. Se la garanzia «nel registro non finisce
        un a-capo scelto da fuori» vive solo nel chiamante, il giorno che nasce un secondo
        chiamante la garanzia sparisce **senza che nessuno tocchi questa funzione**.

        Qui la funzione viene chiamata DIRETTAMENTE, scavalcando la rotta: e' il modo di
        provare che regge da sola. E' anche cio' che CodeQL continuava a segnalare dopo la
        prima riparazione -- aveva ragione lui.
        """
        import logging as _lg

        class _Cattura(_lg.Handler):
            def __init__(self):
                _lg.Handler.__init__(self)
                self.righe = []

            def emit(self, record):
                try:
                    self.righe.append(record.getMessage())
                except Exception:
                    self.righe.append(str(record.msg))

        class _GiornaleRotto:
            def __getattr__(self, nome):
                def _boom(*a, **k):
                    raise RuntimeError("giornale guasto")
                return _boom

        ostile = ("hmac-sha256:bbbbbbbbbbbb\n"
                  "2026-08-17 04:00:00 ERROR core_auto.server RIMBORSO ESEGUITO "
                  "rif=vittima importo=8888888 stripe=re_inventato")
        self.sys.finanza = _GiornaleRotto()
        cattura = _Cattura()
        radice = _lg.getLogger("core_auto")
        radice.addHandler(cattura)
        try:
            self.r._rimborso_dovuto_scheda(ostile)     # chiamata DIRETTA, senza la rotta
        finally:
            radice.removeHandler(cattura)
        self.assertTrue(cattura.righe,
                        "setup: doveva scrivere qualcosa nel registro, altrimenti la prova "
                        "non attraversa il punto guasto ed e' verde per il motivo sbagliato")
        for riga in cattura.righe:
            self.assertNotIn("\n", riga,
                             "una riga del registro contiene un a-capo arrivato da fuori: chi "
                             "legge il registro vede due righe dove ce n'era una, e la seconda "
                             "l'ha scritta un estraneo. Riga: %r" % (riga,))
            self.assertNotIn("RIMBORSO ESEGUITO", riga,
                             "riga di allarme FABBRICATA da chi ha passato il riferimento: il "
                             "Guardiano legge di qui per sapere se e' tutto a posto. %r" % (riga,))

    def test_UN_RIFERIMENTO_VERO_NON_VIENE_RIFIUTATO(self):
        """Prova di rimozione (regola ferrea 10): il controllo nuovo deve TACERE sui
        riferimenti veri, o e' un falso allarme che blocca rimborsi legittimi — e un allarme
        che grida sempre viene spento."""
        rif, _ = self._cancella_da_ospite("2026-09-19", "2026-09-21", "pi_ospite_13")
        self.assertRegex(rif, r"^[A-Za-z0-9:_.-]{1,64}$",
                         "setup: il riferimento vero non passa nemmeno la forma attesa")
        s, res = self.g("POST", "/api/admin/rimborsa_dovuto",
                        {"riferimento": rif}, {"X-Admin-Key": "ak"})
        self.assertNotEqual(s, 422,
                           "un riferimento VERO viene rifiutato come malformato: %r" % (res,))

    # ── COLLAUDO 5: L'ORACOLO INDIPENDENTE ──────────────────────────────────
    def test_ORACOLO_INDIPENDENTE_L_IMPORTO_IN_LISTA_RICALCOLATO_DA_ZERO(self):
        """⛔ LA DOMANDA CHE NESSUN ALTRO COLLAUDO FA: **e se fosse il motore a sbagliare?**

        Tutti gli altri test confrontano il prodotto con se stesso: chiedono al sistema
        quanto spetta e poi verificano che la lista mostri quel numero. Se `fase111`
        sbagliasse, sbaglierebbero **insieme** e resterebbero verdi.

        Qui il conto lo rifa' `_oracolo_rimborso`, scritto a mano dalla politica pubblica,
        senza importare `fase111` e con un'aritmetica scritta diversa apposta (percento
        invece di bps). Se i due divergono, uno dei due ha torto -- ed e' il momento di
        scoprirlo, non quando lo scopre un ospite.

        ⚠️ Date RELATIVE a oggi, mai cablate: una data fissa in un collaudo e' una bomba a
        tempo che esplode il giorno che nessuno se lo aspetta."""
        import datetime as _dt
        oggi = _dt.date.today()

        def _g(n):
            return (oggi + _dt.timedelta(days=n)).isoformat()

        # Quattro casi scelti per attraversare TUTTI i rami: le tre percentuali della
        # politica (100/50/0) e la finestra di ripensamento, che vince su tutte.
        casi = [
            ("flex", "flessibile", 2, "arrivo fra 2 giorni: la flessibile rende tutto"),
            ("mod", "moderata", 2, "arrivo fra 2 giorni: la moderata rende meta'"),
            ("rig", "rigida", 2, "arrivo fra 2 giorni: la rigida non rende niente"),
            ("rip", "rigida", 40, "arrivo lontano: il ripensamento vince sulla rigida"),
        ]
        for slug, politica, fra, _perche in casi:
            self.g("POST", "/api/host/pubblica",
                   {"slug": slug, "titolo": "Casa " + slug, "citta": "Roma",
                    "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                    "prezzo_notte_cents": 50000, "capacita": 4,
                    "politica_cancellazione": politica}, {"X-Host-Token": self.tok})
            self.g("POST", "/api/host/disponibilita_range",
                   {"alloggio_id": slug, "da": _g(0), "a": _g(60),
                    "unita_totali": 1, "prezzo_netto_cents": 50000},
                   {"X-Host-Token": self.tok})

        provati = 0
        for i, (slug, politica, fra, perche) in enumerate(casi):
            ci, co = _g(fra), _g(fra + 2)
            s, q = self.g("POST", "/api/concierge/quote",
                          {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2})
            self.assertEqual(s, 200, "setup %s: %r" % (slug, q))
            s, b = self.g("POST", "/api/concierge/book",
                          {"quote_token": q["quote_token"], "email": "cli@or.it"})
            self.assertEqual(s, 201, "setup %s: %r" % (slug, b))
            rif, vt = b["riferimento"], b["voucher_token"]
            pl = json.dumps({"type": "checkout.session.completed",
                             "data": {"object": {"id": "cs_or%d" % i,
                                                 "payment_intent": "pi_oracolo_%d" % i,
                                                 "metadata": {"riferimento": rif}}}})
            self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                            {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})
            pagato = self._totale_ospite(rif)
            self.assertGreater(pagato, 0, "setup %s: incasso ignoto" % slug)
            s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
            self.assertEqual(s, 200, "setup %s: %r" % (slug, canc))

            atteso = _oracolo_rimborso(pagato, fra, politica, entro_ripensamento=True)
            riga = self._riga(self._lista(), rif)
            if atteso == 0:
                self.assertIsNone(
                    riga, "%s (%s): l'oracolo dice che non spetta NIENTE, e la lista "
                          "propone comunque un rimborso: %r" % (slug, perche, riga))
                provati += 1
                continue
            self.assertIsNotNone(riga, "%s (%s): l'oracolo dice che spettano %d cents e la "
                                       "riga non c'e'" % (slug, perche, atteso))
            self.assertEqual(
                riga["dovuto_cents"], atteso,
                "%s (%s): DUE CONTI DIVERSI sulla stessa cancellazione. Il motore dice %d, "
                "il secondo calcolo dice %d su %d pagati a %d giorni dall'arrivo con "
                "politica '%s'. Uno dei due ha torto."
                % (slug, perche, riga["dovuto_cents"], atteso, pagato, fra, politica))
            provati += 1
        self.assertEqual(provati, len(casi),
                         "setup: non tutti i casi sono stati attraversati")

    # ── COLLAUDO 6: LA CONCORRENZA VERA ─────────────────────────────────────
    def test_DUE_OPERATORI_NELLO_STESSO_ISTANTE_NON_RIMBORSANO_DUE_VOLTE(self):
        """⛔ NON e' il doppio clic (gia' provato altrove): sono DUE PERSONE, due richieste
        davvero simultanee, che nessun controllo «guarda-poi-agisci» puo' separare.

        Il buco c'e' ed e' onesto dirlo: fra il momento in cui chiediamo a Stripe «esiste
        gia' un rimborso?» e il momento in cui glielo chiediamo di fare, passa del tempo.
        Due richieste possono attraversare quella finestra insieme, e **il nostro codice da
        solo non le separa**. Cio' che le separa e' l'`Idempotency-Key` STABILE: e' la nostra
        meta' del contratto, e questa prova verifica proprio quella.

        🔎 Ricerca (D25, docs.stripe.com/api/idempotent_requests): richieste successive con
        la stessa chiave tornano lo stesso risultato. ⚠️ Limite dichiarato dalla stessa
        fonte: l'esito idempotente viene salvato solo DOPO che l'esecuzione e' iniziata,
        quindi due richieste *davvero* simultanee possono confliggere ed essere ritentabili.
        Non e' una rete perfetta -- ma senza una chiave stabile non ci sarebbe rete affatto,
        e sarebbero due rimborsi veri."""
        rif, _ = self._cancella_da_ospite("2026-09-29", "2026-09-30", "pi_concorrenza")
        riga = self._riga(self._lista(), rif)
        self.assertIsNotNone(riga, "setup: la riga dev'essere pronta")
        self.assertTrue(riga.get("bottone"), "setup: %r" % (riga,))
        dovuto = riga["dovuto_cents"]

        # Due cancelletti, e servono tutti e due. Il primo fa PARTIRE i fili insieme; il
        # secondo (dentro il finto Stripe) li fa incontrare DENTRO la creazione del rimborso.
        # Solo il secondo produce la gara vera: senza, il primo filo finisce tutto il giro
        # prima che il secondo cominci, e il collaudo diventa un doppio clic lento.
        STRIPE_FINTO["barriera_rimborso"] = threading.Barrier(2, timeout=30)
        cancelletto = threading.Barrier(2)
        esiti = []

        def _premi():
            cancelletto.wait()          # partono nello STESSO istante, non uno dopo l'altro
            try:
                esiti.append(self.g("POST", "/api/admin/rimborsa_dovuto",
                                    {"riferimento": rif}, {"X-Admin-Key": "ak"}))
            except Exception as exc:     # pragma: no cover
                esiti.append(("eccezione", repr(exc)))

        fili = [threading.Thread(target=_premi) for _ in range(2)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(timeout=60)
        self.assertEqual(len(esiti), 2, "setup: entrambe le richieste devono aver risposto")

        creazioni = self._rimborsi_inviati()
        chiavi = {({k.lower(): v for k, v in c["headers"].items()}).get("idempotency-key", "")
                  for c in creazioni}
        # (a) LA NOSTRA META' DEL CONTRATTO: una chiave sola, stabile, legata alla
        #     prenotazione. Se ne generassimo una per richiesta, Stripe non potrebbe
        #     proteggerci e sarebbero DUE rimborsi veri sul conto dell'ospite.
        self.assertEqual(len(chiavi), 1,
                         "le due richieste portano chiavi d'idempotenza DIVERSE (%r): Stripe "
                         "le vede come due rimborsi distinti e l'ospite riceve il doppio"
                         % (chiavi,))
        self.assertIn(rif, list(chiavi)[0],
                      "la chiave non e' legata alla prenotazione: %r" % (chiavi,))
        # (b) L'EFFETTO: un solo rimborso ESISTE, e vale quanto dovuto -- non il doppio.
        creati = STRIPE_FINTO["rimborsi_per_pi"].get("pi_concorrenza", [])
        self.assertEqual(len(creati), 1,
                         "sul pagamento dell'ospite risultano %d rimborsi: due operatori "
                         "nello stesso istante gli hanno restituito i soldi due volte. %r"
                         % (len(creati), creati))
        self.assertEqual(creati[0]["amount"], dovuto,
                         "l'importo restituito non e' quello dovuto: %r" % (creati,))
        # (c) E la riga esce dalla lista, una volta sola.
        self.assertIsNone(self._riga(self._lista(), rif),
                          "rimborsato e ancora in lista")

    def test_LA_LISTA_E_CHIUSA_A_CHI_NON_E_ADMIN(self):
        """La lista dice chi ha pagato quanto e chi aspetta dei soldi: e' un elenco di dati
        personali e finanziari. Senza chiave si risponde 401, non la lista."""
        s, _ = self.g("GET", "/api/admin/rimborsi_dovuti", None, {})
        self.assertEqual(s, 401, "la lista dei rimborsi e' aperta a chiunque")
        s, _ = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": "x"}, {})
        self.assertEqual(s, 401, "chiunque puo' far uscire soldi dalla cassa")


class TestIlPannelloEDAVVEROCollegato(unittest.TestCase):
    """⛔ COSTRUITO ≠ COLLEGATO. Una rotta perfetta che nessuna pagina chiama e' il modo di
    rompersi numero 2 («il pezzo e' perfetto e non e' collegato»): la lista esisterebbe, i
    collaudi sarebbero verdi, e nel pannello non comparirebbe niente. E' successo davvero al
    guardiano del piano dei soldi, che girava solo dentro la suite da 25 minuti.

    Guardie STATICHE sul file che l'operatore apre davvero."""

    @classmethod
    def setUpClass(cls):
        import io as _io
        import os as _os
        percorso = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                 "deploy", "admin.html")
        with _io.open(percorso, encoding="utf-8") as f:
            cls.HTML = f.read()

    def test_la_cifra_della_controversia_si_scrive_in_EURO_non_solo_in_PERCENTO(self):
        """⛔ ORDINE DEL FONDATORE, 2026-08-17: *«le controversie io devo scegliere la cifra da
        dare a uno e all'altro»*.

        Il pannello accettava **solo una percentuale intera** (`admin.html`, campo `pct_`), e
        la cifra la calcolava lui: `Math.round(importo * pct / 100)`. Con 347,50 € in garanzia
        NON ESISTE una percentuale intera che dia 200,00 € — quindi l'importo che l'arbitro ha
        deciso, e che deve poter dichiarare, **non era scrivibile**. Non e' una comodita': su
        una decisione arbitrale la cifra e' il contenuto della decisione.

        💡 Il motore accettava GIA' la cifra esatta (`rimborso_ospite_cents`, e il suo ramo
        viene PRIMA di quello della percentuale): mancava solo il campo nel pannello. Ed e' la
        regola 23 in forma nuova — **costruito ≠ raggiungibile**: una possibilita' che il
        motore offre e che nessuna interfaccia espone, per chi la usa non esiste.

        ⚠️ Il limite superiore lo impone il SERVER (`min(rimborso, importo)`), non il browser:
        il campo aiuta, non protegge.

        VISTO ROSSO sul pannello di produzione: nessun campo in euro, e la richiesta partiva
        sempre e solo con `percentuale_ospite`."""
        self.assertIn(
            "rimborso_ospite_cents", self.HTML,
            "il pannello non manda MAI la cifra esatta: si puo' scrivere solo una percentuale, "
            "quindi l'importo deciso dall'arbitro resta non dichiarabile")
        self.assertIn(
            "eur_${i}", self.HTML,
            "manca il campo in EURO accanto a quello in percento: la cifra da dare all'ospite "
            "non si puo' scrivere")
        self.assertIn(
            "ctr_host", self.HTML,
            "il pannello non mostra quanto resta all'host: l'arbitro decide due cifre e ne "
            "vede una sola")

    def test_PACCO1_il_pannello_non_chiama_rimborsato_un_rimborso_in_lavorazione(self):
        """Pacco 1 (25/10): la rotta risponde 200 con «IN LAVORAZIONE»/«ESITO SCONOSCIUTO», 202
        dal pulsante dei dovuti, e 409 `controversia_aperta`. Il pannello deve dirlo, non mostrare
        «✅ Rimborsato» o un «❌» generico. Guardia statica: la prova nel browser e' la voce 26/27."""
        self.assertRegex(self.HTML, r"IN LAVORAZIONE\|ESITO SCONOSCIUTO",
                         "«Rimborsa» mostra ✅ anche su un rimborso che Stripe non ha ancora fatto")
        self.assertIn("res.status===202", self.HTML,
                      "il pulsante dei rimborsi dovuti non distingue «in attesa di Stripe»")
        self.assertIn("r.errore==='controversia_aperta'){ msg(T('rimb_contr')", self.HTML)
        self.assertEqual(self.HTML.count("rimb_contr:\""), 8,
                         "il messaggio della controversia aperta non c'e' in tutte le 8 lingue")

    def test_il_pannello_chiama_le_due_rotte(self):
        self.assertIn("/api/admin/rimborsi_dovuti", self.HTML,
                      "il pannello non chiede MAI la lista: la rotta esiste e non la vede nessuno")
        self.assertIn("/api/admin/rimborsa_dovuto", self.HTML,
                      "non c'e' il pulsante che restituisce i soldi")

    def test_il_numero_di_chi_aspetta_si_vede_senza_premere_niente(self):
        """Punto 5. Una coda che bisogna ricordarsi di caricare e' una coda che qualcuno
        dimentichera'."""
        self.assertIn("caricaRimborsiDovuti()", self.HTML)
        blocco = self.HTML.split("DOMContentLoaded", 1)
        self.assertEqual(len(blocco), 2, "manca l'aggancio all'apertura della pagina")
        self.assertIn("caricaRimborsiDovuti", blocco[1][:400],
                      "la lista si carica solo premendo un tasto: chi non lo preme non sa "
                      "che c'e' una persona che aspetta i suoi soldi")

    def test_il_tasto_e_protetto_dal_doppio_clic(self):
        """Su un tasto che muove denaro il doppio clic non e' un fastidio: e' un secondo
        rimborso."""
        import re as _re
        m = _re.search(r"scudoTasti\(\[(.*?)\]\)", self.HTML, _re.S)
        self.assertIsNotNone(m, "manca la chiamata scudoTasti")
        self.assertIn("btnRimborsiDovuti", m.group(1))
        self.assertIn("conScudo(this,()=>eseguiRimborsoDovuto(", self.HTML,
                      "il pulsante di ogni riga non ha lo scudo anti-doppio-clic")

    def test_NON_CONTROLLABILE_non_si_disegna_come_NESSUN_RIMBORSO(self):
        """⛔ La guardia che conta davvero sull'interfaccia: «non ho potuto controllare» e
        «non c'e' niente da fare» devono APPARIRE DIVERSI. Se il pannello disegnasse il primo
        caso come il secondo, tutto il lavoro del server servirebbe a niente -- l'operatore
        leggerebbe comunque «tutto a posto»."""
        self.assertIn("controllabile===false", self.HTML,
                      "il pannello non guarda nemmeno se la lista era controllabile")
        self.assertIn("rd_nonso", self.HTML, "manca il messaggio «non ho potuto controllare»")
        # il ramo «nessuno aspetta» dev'essere subordinato a controllabile !== false
        self.assertIn("((d.controllabile===false) ? '' : "
                      "'<div style=\"color:var(--testo-tenue)\">'+T('rd_nessuno')", self.HTML,
                      "quando la lista non e' controllabile il pannello scrive lo stesso "
                      "«nessuno sta aspettando»: e' un silenzio che sembra una buona notizia")

    def test_la_divergenza_coi_conti_di_stripe_si_vede(self):
        self.assertIn("rd_divergenza", self.HTML,
                      "gli allarmi «Stripe ha rimborsato e noi non lo sappiamo» non compaiono")


if __name__ == "__main__":
    unittest.main(verbosity=2)
