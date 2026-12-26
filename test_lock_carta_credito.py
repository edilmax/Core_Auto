"""Guardie a specchio del LOCK 1-CARTA=1-SCONTO (ordine del fondatore, via esplicito).

La carta che ha gia' pagato una prenotazione col Credito Fondatore non ne ottiene un
ALTRO, anche con email diverse. Le guardie girano sulle ROTTE VERE (publish, quote,
book, webhook firmato) con Stripe finto SOLO al bordo del provider: e2e di prova,
zero rete. Due direzioni (ferrea 10): il primo credito di una carta si conferma, la
STESSA carta con un credito diverso vede il RIMBORSO PIENO e la prenotazione rifiutata.
La serratura email+citta' (PR #213) resta il primo muro: qui si chiude il buco della
carta riusata (le guardie di test_fase158_serratura continuano a girare nella suite).
"""
import datetime
import hashlib
import hmac
import json
import shutil
import tempfile
import time
import unittest
from html import unescape

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase167_credito_single_use import crea_registro_crediti_usati
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (bombe a tempo del lotto D, 2026-10-10): il passato
# non si vende piu', e le date fisse di questo file si quotano con l'orologio del preventivo fermo
# al 1 gennaio 2026, prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()


SEG = b"h" * 32
HK = {"X-Host-Key": "hk"}
WHSEC = "whsec_test"


class ProviderFinto:
    """Stripe finto al bordo: l'impronta e' una mappa, il rimborso si registra."""

    def __init__(self, impronte=None, alza=False):
        self.impronte = impronte or {}
        self.alza = alza
        self.rimborsi = []
        self.chiuse = []
        self.letture = 0

    def impronta_carta(self, pi):
        self.letture += 1
        if self.alza:
            raise OSError("Stripe API giu' (finta)")
        return self.impronte.get(pi, "")

    def rimborsa(self, pi, importo, chiave):
        self.rimborsi.append((pi, importo, chiave))
        return {"ok": True, "id": "re_test", "motivo": "succeeded"}

    def chiudi_sessione(self, cs):
        self.chiuse.append(cs)
        return {"ok": True, "stato": "expired", "motivo": ""}

    def stato_sessione(self, cs):
        """La rilettura dello stato (casella 10): qui ogni sessione e' pagata con la carta."""
        return "paid"


class TestLockSulWebhook(unittest.TestCase):
    """e2e di prova: rotte vere, webhook firmato, Stripe finto al bordo."""

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db",
            db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db", db_pendenti=f"{d}/p.db",
            db_tassa_comunale=f"{d}/tc.db", db_eventi_stripe=f"{d}/evt.db",
            file_referral=f"{d}/ref.json", commissione_bps=1500, stripe_webhook_secret=WHSEC))
        # Come nel fixture di test_fase162: il LINK di pagamento si finge a livello
        # concierge, cosi' il book registra il pendente (l'hold) come in produzione.
        self.sis.concierge._link = lambda dati: "https://pay/" + str(dati.get("riferimento", ""))
        self.sis.stripe = ProviderFinto()
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa", "titolo": "C",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "tassa_pp_notte_cents": 200}, HK)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa", "da": "2027-02-01",
               "a": "2027-03-31", "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _credito(self, nome):
        return self.sis.firma.codifica({
            "tipo": "credito_fondatore", "email": "", "citta": "",
            "credito_cents": 500, "valuta": "EUR",
            "exp": int(time.time()) + 365 * 86400, "nonce": nome.encode().hex()})

    def _prenota(self, ci, co, token=None, email="o@x.it"):
        corpo = {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2}
        if token:
            corpo["credito_token"] = token
        _, q = self.g("POST", "/api/concierge/quote", corpo)
        _, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                      "email": email})
        return b["riferimento"]

    def _webhook(self, evt_id, rif, pi):
        payload = json.dumps({"id": evt_id, "type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": rif},
                                                  "id": "cs_" + pi[3:],
                                                  "payment_intent": pi}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
        return self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})

    def _impronte(self, **mappa):
        self.sis.stripe.impronte = mappa

    def test_il_primo_credito_di_una_carta_si_conferma(self):
        rif = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        rec = self.sis.pagamenti_pendenti.info(rif)
        self.assertTrue(json.loads(rec["corpo_json"]).get("credito_id"),
                        "misura non valida: la prenotazione non porta il credito")
        self._impronte(pi_A="FP-1")
        s, c = self._webhook("evt_1", rif, "pi_A")
        self.assertEqual(s, 200)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "pagato")
        self.assertEqual(self.sis.stripe.rimborsi, [])

    def test_la_stessa_carta_con_un_altro_credito_vede_rimborso_pieno_e_rifiuto(self):
        rif_a = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        rif_b = self._prenota("2027-02-15", "2027-02-17", self._credito("due"),
                              email="altra@x.it")
        self._impronte(pi_A="FP-1", pi_B="FP-1")
        s, _ = self._webhook("evt_a", rif_a, "pi_A")
        self.assertEqual(s, 200)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif_a)["stato"], "pagato")
        with self.assertLogs("core_auto.server", level="CRITICAL"):
            s, c = self._webhook("evt_b", rif_b, "pi_B")
        self.assertEqual(s, 200)
        self.assertEqual(c.get("lock_carta"), "credito_negato")
        rec_b = self.sis.pagamenti_pendenti.info(rif_b)
        self.assertEqual(rec_b["stato"], "rimborsato")
        self.assertEqual(len(self.sis.stripe.rimborsi), 1)
        pi, importo, chiave = self.sis.stripe.rimborsi[0]
        self.assertEqual(pi, "pi_B")
        self.assertTrue(importo > 0)
        self.assertEqual(chiave, "lock-carta:" + rif_b)

    def test_chi_cancella_gratis_riprenota_con_la_stessa_carta_e_lo_stesso_buono(self):
        """Revisione del 25/12/2026: il buono tornava all'ospite ma la sua carta restava legata alla
        prenotazione cancellata. Alla seconda la pagina mostrava lo sconto, l'ospite pagava, e il
        pagamento veniva reso con la prenotazione rifiutata."""
        oggi = datetime.date.today()
        giorno = lambda n: (oggi + datetime.timedelta(days=n)).isoformat()   # noqa: E731
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "casa", "da": giorno(1), "a": giorno(60), "unita_totali": 1,
            "prezzo_netto_cents": 10000}, HK)
        buono = self._credito("uno")
        prima = self._prenota(giorno(20), giorno(22), buono)
        self._impronte(pi_A="FP-1", pi_B="FP-1", pi_C="FP-1")
        self._webhook("evt_a", prima, "pi_A")
        rec = self.sis.pagamenti_pendenti.info(prima)
        self.assertEqual(rec["stato"], "pagato")
        s, c = self.g("POST", "/api/concierge/cancella", {
            "voucher_token": json.loads(rec["corpo_json"])["voucher_token"]})
        self.assertEqual((s, c.get("stato")), (200, "cancellata"), c)
        self.r._libera_credito(rec)         # il gesto del rimborso intero (V-d), che qui e' a mano

        seconda = self._prenota(giorno(30), giorno(32), buono)
        s, c = self._webhook("evt_b", seconda, "pi_B")
        self.assertNotIn("lock_carta", c)
        rec = self.sis.pagamenti_pendenti.info(seconda)
        self.assertEqual(rec["stato"], "pagato")
        self.assertEqual(json.loads(rec["corpo_json"])["sconto_credito_cents"], 500)
        # la carta resta una: con un ALTRO buono si rifiuta ancora
        terza = self._prenota(giorno(40), giorno(42), self._credito("due"))
        with self.assertLogs("core_auto.server", level="CRITICAL"):
            _s, c = self._webhook("evt_c", terza, "pi_C")
        self.assertEqual(c.get("lock_carta"), "credito_negato")

    def test_chi_cancella_prima_di_pagare_riprende_il_buono(self):
        """Seconda lettura del 25/12/2026: il buono si brucia alla prenotazione, e tornava solo se
        quella SCADEVA. Cancellata prima di pagare (dall'ospite, dall'host o dall'admin) non scade
        piu': il buono restava usato per sempre, senza che un euro fosse entrato."""
        for chi, cancella in self._chi_cancella().items():
            with self.subTest(chi=chi):
                buono = self._credito(chi)
                rif = self._prenota("2027-02-10", "2027-02-12", buono)
                rec = self.sis.pagamenti_pendenti.info(rif)
                codice = json.loads(rec["corpo_json"])["credito_id"]
                self.assertEqual((rec["stato"], self.sis.credito_usati.usato(codice)),
                                 ("in_attesa", True))                       # la premessa
                s, c = cancella(rif, json.loads(rec["corpo_json"])["voucher_token"])
                self.assertEqual(s, 200, c)
                self.assertNotIn(self.sis.pagamenti_pendenti.info(rif)["stato"],
                                 ("in_attesa", "pagato"))
                self.assertFalse(self.sis.credito_usati.usato(codice))

    def test_chi_cancella_prima_di_pagare_non_trova_piu_la_pagina_aperta(self):
        """Terza lettura del 25/12/2026: col buono di nuovo libero, chi riprenotava e poi pagava
        ANCHE la prima pagina, rimasta aperta, pagava due volte. Gia' pagata: la pagina e' chiusa
        da se', e richiuderla griderebbe «pagata senza prenotazione»."""
        self.sis.concierge._link = lambda dati: {"url": "https://pay/x",
                                                 "id": "cs_" + dati["riferimento"]}
        for pagata in (False, True):
            for chi, cancella in self._chi_cancella().items():
                with self.subTest(chi=chi, pagata=pagata):
                    self.sis.stripe.chiuse.clear()
                    rif = self._prenota("2027-02-10", "2027-02-12")
                    if pagata:
                        self._webhook("evt_" + chi, rif, "pi_" + chi)
                    rec = self.sis.pagamenti_pendenti.info(rif)
                    self.assertEqual(rec["stato"], "pagato" if pagata else "in_attesa")
                    s, c = cancella(rif, json.loads(rec["corpo_json"])["voucher_token"])
                    self.assertEqual(s, 200, c)
                    self.assertEqual(self.sis.stripe.chiuse, [] if pagata else ["cs_" + rif])

    def test_il_rimborso_dell_admin_dopo_l_host_non_grida_su_una_pagina_gia_pagata(self):
        """L'host ha gia' cancellato una prenotazione PAGATA: lo stato non dice piu' «pagato», ma la
        sua pagina lo e'. Richiuderla scriveva «pagata senza prenotazione»: un allarme falso."""
        self.sis.concierge._link = lambda dati: {"url": "https://pay/x",
                                                 "id": "cs_" + dati["riferimento"]}
        rif = self._prenota("2027-02-10", "2027-02-12")
        self._webhook("evt_1", rif, "pi_1")
        gesti = self._chi_cancella()
        self.assertEqual(gesti["host"](rif, "")[0], 200)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "cancellata_host")
        self.sis.inventario.blocca("casa", "2027-02-10", "2027-02-12",
                                   idem_key=self.sis.pagamenti_pendenti.info(rif)["idem_key"])
        s, c = gesti["admin"](rif, "")
        self.assertEqual((s, self.sis.stripe.chiuse), (200, []), c)

    def _chi_cancella(self):
        """Le tre strade che chiudono una prenotazione: funzioni (riferimento, voucher)."""
        admin = crea_router(self.sis, host_key="hk", admin_key="ak",
                            base_url="https://bookinvip.com")
        return {
            "ospite": lambda rif, vt: self.g("POST", "/api/concierge/cancella",
                                             {"voucher_token": vt}),
            "host": lambda rif, vt: self.g("POST", "/api/host/cancella", {"riferimento": rif}, HK),
            "admin": lambda rif, vt: admin.gestisci(
                "POST", "/api/admin/rimborso", {},
                json.dumps({"riferimento": rif, "alloggio_id": "casa", "check_in": "2027-02-10",
                            "check_out": "2027-02-12", "idem_key":
                                self.sis.pagamenti_pendenti.info(rif)["idem_key"]}),
                {"X-Admin-Key": "ak"})}

    def test_chi_ha_pagato_e_viene_rifiutato_lo_sa_per_email(self):
        """La pagina dopo il pagamento dice «confermata» e nessuno gli scriveva il contrario:
        partiva per una stanza gia' tornata libera. Una volta sola, anche se il server muore prima di
        segnare l'avviso di Stripe come lavorato; e fuori dal lucchetto dei bonifici, perche' la
        coda della posta puo' far aspettare."""
        from fase83_server import _BONIFICI_LOCK, ETICHETTE_UI
        self._webhook_di("evt_a", "uno", "2027-02-10", "2027-02-12", "pi_A")
        chiuso = []
        with mock.patch.object(self.r, "_email_bg", side_effect=lambda *a, **k:
                               chiuso.append(_BONIFICI_LOCK._is_owned())) as posta:
            rif, c = self._webhook_di("evt_b", "due", "2027-02-15", "2027-02-17", "pi_B")
            self.assertEqual(self.r._lock_carta_credito(rif, "pi_B"), "diverso")   # ripetuto
        self.assertEqual((c.get("lock_carta"), chiuso), ("credito_negato", [False]))
        (dest, _ogg, html), _k = posta.call_args
        corpo = json.loads(self.sis.pagamenti_pendenti.info(rif)["corpo_json"])
        lang = self.r._lang_da_voucher(corpo["voucher_token"])
        self.assertEqual((posta.call_count, dest), (1, "due@x.it"))
        self.assertIn(ETICHETTE_UI["buono_carta_negata"][lang], unescape(html))
        self.assertIn("%.2f" % (self.sis.stripe.rimborsi[0][1] / 100), html)

    def test_pagamento_solo_bloccato_l_email_non_promette_un_accredito(self):
        """Il blocco sulla carta si scioglie e nessun soldo e' uscito: chi leggeva «rimborso, 5-10
        giorni» cercava in banca un accredito che non arriva mai."""
        from fase86_email import _soldi, corpo_cancellazione_html, T
        self._webhook_di("evt_a", "uno", "2027-02-10", "2027-02-12", "pi_A")
        with mock.patch.object(self.r, "_chiudi_blocco", return_value=True), \
                mock.patch.object(self.r, "_email_bg") as posta:
            rif, _c = self._webhook_di("evt_b", "due", "2027-02-15", "2027-02-17", "pi_B")
        corpo = json.loads(self.sis.pagamenti_pendenti.info(rif)["corpo_json"])
        lang = self.r._lang_da_voucher(corpo["voucher_token"])
        (_dest, _ogg, html), _k = posta.call_args
        self.assertEqual(self.sis.stripe.rimborsi, [])
        self.assertIn(T("c_sbloccato", lang), html)
        self.assertNotIn(T("c_no_rimborso", lang), html)
        self.assertNotIn(T("c_rimborso", lang) % _soldi(corpo["totale_cents"], "EUR"), html)
        frasi = {T("c_sbloccato", lg) for lg in ("it", "en", "es", "fr", "de", "pt", "ja", "zh")}
        self.assertEqual(len(frasi), 8, "una lingua ricade su un'altra")
        self.assertNotIn(T("c_sbloccato", "it"), corpo_cancellazione_html("Casa", 0, "EUR",
                                                                          lingua="it"))

    def test_se_il_rimborso_del_rifiutato_non_parte_lo_si_grida(self):
        self._webhook_di("evt_a", "uno", "2027-02-10", "2027-02-12", "pi_A")
        with mock.patch.object(self.sis.stripe, "rimborsa", return_value={
                "ok": False, "id": "", "motivo": "insufficient_funds"}), \
                self.assertLogs("core_auto.server", level="ERROR") as righe:
            self._webhook_di("evt_b", "due", "2027-02-15", "2027-02-17", "pi_B")
        self.assertTrue([r for r in righe.output if "rimborso_non_riuscito" in r
                         and "insufficient_funds" in r], righe.output)

    def _webhook_di(self, evt, nome, ci, co, pi):
        """Prenota col buono `nome` e paga, sempre con la stessa carta. -> (riferimento, risposta)"""
        rif = self._prenota(ci, co, self._credito(nome), email=nome + "@x.it")
        self._impronte(**{pi: "FP-1"})
        s, c = self._webhook(evt, rif, pi)
        self.assertEqual(s, 200, c)
        return rif, c

    def test_liberare_un_credito_scioglie_solo_la_sua_carta(self):
        registro = self.sis.credito_usati
        for carta, credito, rif in (("FP-1", "c1", "R1"), ("FP-2", "c2", "R2")):
            self.assertEqual(registro.consuma(credito, rif), "nuovo")
            self.assertEqual(registro.lega_carta(carta, credito, rif), "nuovo")
        self.assertFalse(registro.libera("c1", "R-di-un-altro"))
        self.assertEqual(registro.lega_carta("FP-1", "c3", "R3"), "diverso")
        self.assertTrue(registro.libera("c1", "R1"))
        self.assertEqual(registro.lega_carta("FP-1", "c1", "R4"), "nuovo")
        self.assertEqual(registro.lega_carta("FP-2", "c1", "R5"), "diverso")

    def test_il_replay_dello_stesso_webhook_non_rimborsa_due_volte(self):
        rif_a = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        rif_b = self._prenota("2027-02-15", "2027-02-17", self._credito("due"))
        self._impronte(pi_A="FP-1", pi_B="FP-1")
        self._webhook("evt_a", rif_a, "pi_A")
        self._webhook("evt_b", rif_b, "pi_B")
        s, c = self._webhook("evt_b", rif_b, "pi_B")   # STESSO evento, ritentato
        self.assertEqual(c.get("duplicato"), True)
        self.assertEqual(len(self.sis.stripe.rimborsi), 1)
        # ⛔ Dalla casella 8 seconda meta' (2026-09-25) il FATTO ha la sua dedup: anche un
        #    evento NUOVO che porta lo stesso fatto (stesso tipo, stessa sessione) conta
        #    come UNO e risponde `duplicato` senza ripassare dal lock. Prima il secondo
        #    evento veniva rielaborato e il lock ridiceva `credito_negato` — l'effetto sui
        #    soldi era gia' protetto dalla chiave di idempotenza stabile, ma il lavoro si
        #    rifaceva. L'asserzione sui soldi resta: UNA sola chiave di rimborso.
        s, c = self._webhook("evt_b2", rif_b, "pi_B")  # NUOVO evento, stesso fatto
        self.assertEqual(c.get("duplicato"), True,
                         "lo stesso fatto riemesso con evt nuovo conta come uno: %r" % (c,))
        self.assertEqual(len({k for _, _, k in self.sis.stripe.rimborsi}), 1)

    def test_una_prenotazione_senza_credito_non_tocca_il_lock(self):
        rif = self._prenota("2027-02-10", "2027-02-12")
        self._impronte(pi_C="FP-1")
        s, c = self._webhook("evt_c", rif, "pi_C")
        self.assertEqual(s, 200)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "pagato")
        self.assertEqual(self.sis.stripe.letture, 0)
        self.assertEqual(self.sis.stripe.rimborsi, [])

    def test_impronta_non_ottenibile_fail_open_dichiarato(self):
        rif = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        self.sis.stripe.alza = True
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            s, c = self._webhook("evt_d", rif, "pi_D")
        self.assertEqual(s, 200)
        self.assertNotIn("lock_carta", c)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "pagato")
        self.assertTrue(any("LOCK CARTA" in r for r in log.output),
                        "il fail-open va DICHIARATO nel registro, non tace")

    # ── il ramo del RIMBORSO PIENO ai margini (Giudice sul diff del blocco sulla carta,
    #    2026-09-29: fase83 ha reindentato questo ramo sotto `if self._chiudi_blocco(...)`, e
    #    quattro suoi punti sopravvivevano con questi test accesi) ──────────────────────────
    def _carta_riusata(self, pi_b="pi_B", **corpo_b):
        """A paga col suo credito; B (credito diverso) paga con la STESSA carta: scatta il lock.
        `corpo_b` riscrive campi del corpo di B prima del pagamento."""
        import sqlite3
        rif_a = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        rif_b = self._prenota("2027-02-15", "2027-02-17", self._credito("due"),
                              email="altra@x.it")
        if corpo_b:
            rec = self.sis.pagamenti_pendenti.info(rif_b)
            corpo = dict(json.loads(rec["corpo_json"]), **corpo_b)
            con = sqlite3.connect(self.dir + "/p.db")
            with con:
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (json.dumps(corpo), rif_b))
            con.close()
        self.sis.stripe.impronte = {"pi_A": "FP-1", pi_b: "FP-1"}
        self._webhook("evt_a", rif_a, "pi_A")
        chieste, vero = [], self.r._giornale
        self.r._giornale = lambda *a, **k: (chieste.append(k), vero(*a, **k))[1]
        with self.assertLogs("core_auto.server", level="CRITICAL"):
            s, c = self._webhook("evt_b", rif_b, pi_b)
        self.assertEqual((s, c.get("lock_carta")), (200, "credito_negato"), "PREMESSA: il lock")
        return rif_b, [k for k in chieste if k.get("tipo") == "rimborso"]

    def test_il_lock_con_importo_zero_non_chiede_un_rimborso_a_stripe(self):
        self._carta_riusata(totale_cents=0, prezzo_guest_cents=0)
        self.assertEqual(self.sis.stripe.rimborsi, [],
                         "rimborso di ZERO chiesto a Stripe: lo rifiuta, e resta un errore nel log")

    def test_il_lock_senza_identificativo_del_pagamento_non_chiede_un_rimborso(self):
        self._carta_riusata(pi_b="")
        self.assertEqual(self.sis.stripe.rimborsi, [],
                         "rimborso chiesto a Stripe senza sapere QUALE pagamento restituire")

    def test_il_lock_scrive_la_riga_nella_valuta_della_prenotazione(self):
        _rif, righe = self._carta_riusata(valuta="USD")
        self.assertEqual([k.get("valuta") for k in righe], ["USD"],
                         "la riga di rimborso esce in una valuta diversa da quella pagata")

    def test_g3v2bn1_col_pagamento_in_struttura_si_rende_l_anticipo(self):
        # g3-v2b-n1 (6/12): con «paga in struttura» la carta ha pagato solo l'ANTICIPO; il lock
        # chiedeva a Stripe il totale del soggiorno (Stripe lo rifiuta oltre l'addebito) e il libro
        # segnava un debito piu' grande di quello vero. D19: il corpo si riscrive a mano.
        _rif, righe = self._carta_riusata(modo_pagamento="in_struttura", anticipo_online_cents=3000)
        self.assertEqual(([3000], [3000]),
                         ([imp for _p, imp, _k in self.sis.stripe.rimborsi],
                          [k.get("importo_cents") for k in righe]),
                         "LOCK CARTA: RESO IL TOTALE A CHI HA PAGATO SOLO L'ANTICIPO")

    def test_il_lock_che_non_riesce_a_scrivere_la_riga_lascia_la_traccia(self):
        import sqlite3
        rif_a = self._prenota("2027-02-10", "2027-02-12", self._credito("uno"))
        rif_b = self._prenota("2027-02-15", "2027-02-17", self._credito("due"),
                              email="altra@x.it")
        self.sis.stripe.impronte = {"pi_A": "FP-1", "pi_B": "FP-1"}
        self._webhook("evt_a", rif_a, "pi_A")

        def esplode(*a, **k):
            raise sqlite3.OperationalError("disco pieno")
        self.r._giornale = esplode
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self._webhook("evt_b", rif_b, "pi_B")
        rec = [r for r in reg.records if "riga di giornale NON scritta" in r.getMessage()]
        self.assertEqual(len(rec), 1, "il rimborso dovuto sparisce in silenzio")
        self.assertIsInstance(rec[0].exc_info, tuple)
        self.assertIs(rec[0].exc_info[0], sqlite3.OperationalError)


class TestLegaCartaSpeculare(unittest.TestCase):
    """Il registro: stessa semantica di `consuma`, nelle due direzioni."""

    def setUp(self):
        self.reg = crea_registro_crediti_usati(":memory:")
        self.reg.inizializza_schema()

    def test_impronta_vuota_non_scrive_niente(self):
        self.assertEqual(self.reg.lega_carta("", "cred1", "R1"), "nuovo")
        self.assertEqual(self.reg.lega_carta(None, "cred1", "R1"), "nuovo")

    def test_credito_vuoto_non_scrive_niente(self):
        self.assertEqual(self.reg.lega_carta("FP-1", "", "R1"), "nuovo")
        self.assertEqual(self.reg.lega_carta("FP-1", None, "R1"), "nuovo")

    def test_primo_stesso_diverso(self):
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", "R1"), "nuovo")
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", "R1"), "stesso")
        # stessa carta, credito DIVERSO: abuso
        self.assertEqual(self.reg.lega_carta("FP-1", "cred2", "R2"), "diverso")
        # stessa carta, STESSO credito ma prenotazione DIVERSA: non e' un replay
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", "R2"), "diverso")

    def test_riferimento_vuoto_mai_stesso(self):
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", ""), "nuovo")
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", ""), "diverso")

    def test_carte_diverse_non_si_intralciano(self):
        self.assertEqual(self.reg.lega_carta("FP-1", "cred1", "R1"), "nuovo")
        self.assertEqual(self.reg.lega_carta("FP-2", "cred1", "R2"), "nuovo")


if __name__ == "__main__":
    unittest.main()
