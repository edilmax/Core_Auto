# -*- coding: utf-8 -*-
"""VOCE 408 (28/12/2026): quattro cose trovate dal controllo alla cieca sul programma vero.

V3  un annullo lo sanno tutti: l'ospite se annulla l'host, l'host se annulla l'ospite, e il
    gestore quando c'e' un rimborso da fare (i rimborsi partono a mano dal pannello);
V6  non si vende un letto che non c'e': piu' persone dei posti della casa = niente preventivo;
V10 chi ha pagato legge l'indirizzo esatto, nell'email e nel voucher; prima di pagare no;
V11 la penale dell'host solo su soldi incassati, e mai sulla tassa di soggiorno (le sue prove usano
    questo banco e stanno in `test_fase83_server`, che il Giudice accende per ogni guasto).
"""
import datetime
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from unittest import mock

from fase59_concierge import codice_prenotazione
from fase61_localizzazione import NOTIFICHE, Localizzatore
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router, pagina_voucher_html, sweep_hold_una_passata
from fase152_notifiche_prenotazione import componi_avviso_host, crea_notificatore_prenotazione
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
from test_blocco_carta import StripeColBlocco
from test_email_ciclo import Finta

WHSEC = "whsec_v408"
LINGUE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
VIA = "Via dei Cestari 7, scala B"
GESTORE = "gestore@x.it"
QUI = os.path.dirname(os.path.abspath(__file__))


class _Casa(unittest.TestCase):
    """Un host vero registrato, una casa da quattro con la tassa di soggiorno e l'indirizzo."""

    INDIRIZZO = VIA
    VALUTA = "EUR"

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db", db_messaggi=f"{d}/m.db",
            db_garanzia=f"{d}/g.db", db_recensioni=f"{d}/rec.db", db_payout=f"{d}/pay.db",
            db_tassa_comunale=f"{d}/tc.db", db_eventi_stripe=f"{d}/evt.db",
            db_finanza=f"{d}/fin.db", commissione_bps=1500, psp_bps=500,
            email_alert=GESTORE, stripe_webhook_secret=WHSEC))
        self.sis.concierge._link = lambda dati: "https://pay/" + str(dati.get("riferimento", ""))
        self.stripe = self.sis.stripe = StripeColBlocco()
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "host@x.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.tk = {"X-Host-Token": c["token"]}
        oggi = datetime.date.today()
        s, c = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa", "titolo": "Casa <Blu>", "citta": "Roma", "paese": "IT",
                       "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 10000,
                       "capacita": 4, "tassa_pp_notte_cents": 200, "valuta": self.VALUTA,
                       "politica_cancellazione": "flessibile",
                       "indirizzo": self.INDIRIZZO}, self.tk)
        self.assertIn(s, (200, 201), c)
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=60)).isoformat(),
                "unita_totali": 1, "prezzo_netto_cents": 10000}, self.tk)
        self.ci = (oggi + datetime.timedelta(days=30)).isoformat()
        self.co = (oggi + datetime.timedelta(days=32)).isoformat()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def quota(self, party=2):
        return self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": self.ci, "check_out": self.co,
                       "party": party})

    def prenota(self, lang="it"):
        s, q = self.quota()
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "ospite@x.it", "lang": lang})
        self.assertEqual(s, 201, b)
        # la posta si aggancia DOPO la prenotazione: qui si contano solo le lettere dell'annullo
        self.posta = self.sis.email_provider = Finta()
        self.sis.notificatore_prenotazione = crea_notificatore_prenotazione(
            email_provider=self.posta)
        self.prezzo, self.tot = int(q["prezzo_guest_cents"]), int(q["totale_cents"])
        self.assertGreater(self.tot, self.prezzo, "PREMESSA: la casa ha la tassa di soggiorno")
        return b["riferimento"], b["voucher_token"]

    def paga(self, rif, bloccato=False):
        pi = self.arriva_il_pagamento(rif, bloccato)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: la prenotazione e' pagata")
        return pi

    def arriva_il_pagamento(self, rif, bloccato=False, avviso=1):
        """L'avviso firmato di Stripe, che la prenotazione sia ancora valida o no."""
        cs, pi = "cs_" + rif, "pi_" + re.sub(r"\W", "", rif)
        self.stripe.sessioni[cs] = ("unpaid" if bloccato else "paid", pi)
        self.stripe.pagamenti[pi] = "requires_capture" if bloccato else "succeeded"
        self.stripe.importi[pi] = self.tot
        corpo = json.dumps({"id": "evt_%s_%d" % (rif, avviso), "type": "checkout.session.completed",
                            "data": {"object": {"id": cs, "payment_intent": pi,
                                                "payment_status": "paid",
                                                "metadata": {"riferimento": rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{corpo}".encode(), hashlib.sha256).hexdigest()
        s, c = self.r.gestisci("POST", "/api/payments/webhook", {}, corpo,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})
        self.assertEqual(s, 200, c)
        return pi

    def stato(self, rif):
        return self.sis.pagamenti_pendenti.info(rif)["stato"]

    def annulla_host(self, rif):
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif}, self.tk)
        self.assertEqual((s, c.get("stato")), (200, "cancellata_host"), c)
        return c

    def annulla_ospite(self, vt):
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual((s, c.get("stato")), (200, "cancellata"), c)
        return c

    def lettere(self, dest, contiene="", n=1):
        """Le email arrivate a `dest` con `contiene` nel testo; aspetta che ne arrivino `n`."""
        def trova():
            with self.posta._cv:
                return [(o, h) for d, o, h in self.posta.inviate if d == dest and contiene in h]
        fine = time.time() + (8 if n else 0)
        while len(trova()) < n and time.time() < fine:
            with self.posta._cv:
                self.posta._cv.wait(0.2)
        return trova()

    def posta_ferma(self):
        """Aspetta che la fila delle email sia vuota: una lettera SENTINELLA messa in coda per
        ultima e arrivata a ogni filo dice che prima di lei non ne restano."""
        import fase83_server as f
        for n in range(f._FILI_EMAIL * 2):
            f._spedisci_email(self.posta, "fine@x.it", "fine", "fine %d" % n)
        self.assertEqual(len(self.lettere("fine@x.it", n=f._FILI_EMAIL * 2)), f._FILI_EMAIL * 2)

    def movimenti(self, rif, tipo):
        return [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == tipo]


class TestUnAnnulloLoSannoTutti(_Casa):
    """V3."""

    def rimborsi_da_fare(self, rif, n=1):
        return [h for o, h in self.lettere(GESTORE, codice_prenotazione(rif), n) if "imborso" in o]

    def test_HOST_ANNULLA_UNA_PAGATA(self):
        rif, _vt = self.prenota()
        self.paga(rif)
        self.annulla_host(rif)
        osp = self.lettere("ospite@x.it", "host ha annullato")
        self.assertEqual(len(osp), 1, "L'OSPITE NON SA CHE L'HOST HA ANNULLATO: %r"
                         % ([o for _d, o, _h in self.posta.inviate],))
        self.assertIn("%d.%02d EUR" % divmod(self.tot, 100), osp[0][1], "quanto torna, scritto")
        self.assertIn("Casa &lt;Blu&gt;", osp[0][1])
        gest = self.rimborsi_da_fare(rif)
        self.assertEqual(len(gest), 1, "IL GESTORE NON SA CHE C'E' UN RIMBORSO DA FARE")
        self.assertIn("%d.%02d EUR" % divmod(self.tot, 100), gest[0])
        # il giro orario ripassa su questa prenotazione: niente seconda lettera
        sweep_hold_una_passata(self.sis, self.r)
        self.posta_ferma()
        self.assertEqual(len(self.lettere("ospite@x.it", "host ha annullato")), 1)
        self.assertEqual(len(self.rimborsi_da_fare(rif)), 1)

    def test_HOST_ANNULLA_UN_BLOCCO(self):
        rif, _vt = self.prenota()
        self.paga(rif, bloccato=True)
        self.annulla_host(rif)
        osp = self.lettere("ospite@x.it", "host ha annullato")
        self.assertEqual(len(osp), 1)
        self.assertIn("solo bloccato sulla tua carta", osp[0][1])
        self.assertNotIn("Rimborso:", osp[0][1], "promette un rimborso per soldi mai presi")
        self.posta_ferma()
        self.assertEqual(self.rimborsi_da_fare(rif, n=0), [], "niente da rimborsare")

    def test_HOST_ANNULLA_UNA_NON_PAGATA(self):
        rif, _vt = self.prenota()
        self.annulla_host(rif)
        osp = self.lettere("ospite@x.it", "host ha annullato")
        self.assertEqual(len(osp), 1)
        self.assertIn("Non hai pagato nulla", osp[0][1])
        self.assertNotIn("politica di cancellazione", osp[0][1],
                         "da' la colpa alla regola scelta dall'ospite")
        self.posta_ferma()
        self.assertEqual(self.rimborsi_da_fare(rif, n=0), [])

    def test_OSPITE_ANNULLA_UNA_PAGATA(self):
        rif, vt = self.prenota()
        self.paga(rif)
        pin = self.sis.firma.pin_checkin(rif)
        c = self.annulla_ospite(vt)
        host = self.lettere("host@x.it", codice_prenotazione(rif))
        self.assertEqual(len(host), 1, "L'HOST NON SA CHE L'OSPITE HA ANNULLATO")
        self.assertIn("annullata", host[0][0])
        for pezzo in (self.ci, self.co, "di nuovo libere"):
            self.assertIn(pezzo, host[0][1])
        self.assertNotRegex(host[0][1], r"PIN|\b%s\b" % pin, "il PIN di una prenotazione annullata")
        self.assertNotIn("CONFERMATA", host[0][1])
        gest = self.rimborsi_da_fare(rif)
        self.assertEqual(len(gest), 1)
        self.assertIn("%d.%02d EUR" % divmod(c["rimborso_cents"], 100), gest[0])

    def test_OSPITE_ANNULLA_UNA_NON_PAGATA(self):
        rif, vt = self.prenota()
        self.annulla_ospite(vt)
        self.assertEqual(len(self.lettere("host@x.it", codice_prenotazione(rif))), 1,
                         "l'host aveva ricevuto «nuova prenotazione»: aspetta un ospite che non viene")
        self.posta_ferma()
        self.assertEqual(self.rimborsi_da_fare(rif, n=0), [])
        self.assertEqual(self.lettere("ospite@x.it", n=0), [],
                         "chi annulla da se' senza aver pagato legge gia' la risposta sulla pagina")

    def test_OSPITE_ANNULLA_UN_BLOCCO_NON_LEGGE_RIMBORSO(self):
        rif, vt = self.prenota()
        self.paga(rif, bloccato=True)
        self.annulla_ospite(vt)
        osp = self.lettere("ospite@x.it", "stata cancellata")
        self.assertEqual(len(osp), 1)
        self.assertIn("solo bloccato sulla tua carta", osp[0][1])
        self.assertNotIn("Rimborso:", osp[0][1], "aspetterebbe un accredito che non arriva mai")

    def test_BLOCCO_CHE_RISULTA_INCASSATO_DOPO_AVVISA_IL_GESTORE(self):
        rif, vt = self.prenota()
        pi = self.paga(rif, bloccato=True)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        self.annulla_ospite(vt)
        self.posta_ferma()
        self.assertEqual(self.rimborsi_da_fare(rif, n=0), [], "PREMESSA: non si sa ancora")
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"
        self.r._incassa_blocchi(ora_ts=int(time.time()) + 3600)
        self.assertEqual(len(self.movimenti(rif, "rimborso")), 1, "PREMESSA: la riga e' nata")
        self.assertEqual(len(self.rimborsi_da_fare(rif)), 1)

    def test_SENZA_POSTA_IL_RIMBORSO_DA_FARE_LASCIA_TRACCIA(self):
        rif, _vt = self.prenota()
        self.paga(rif)
        self.sis.email_provider = None
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            self.annulla_host(rif)
        self.assertTrue([m for m in reg.output
                         if "EMAIL NON INVIATA" in m and "rimborso_da_fare" in m], reg.output)

    def test_L_AVVISO_CHE_ESPLODE_NON_FERMA_L_ANNULLO(self):
        """D19: la posta non decide sui soldi."""
        rif, _vt = self.prenota()
        self.paga(rif)
        with mock.patch("fase83_server._spedisci_email", side_effect=RuntimeError("posta rotta")):
            self.annulla_host(rif)
        self.assertEqual(len(self.movimenti(rif, "rimborso")), 1)
        self.assertIsNone(self.sis.payout.info(rif))

    def test_OGNI_LINGUA(self):
        from fase86_email import T
        for chiave in ("c_host", "c_mai_pagato", "pc_indirizzo"):
            testi = [T(chiave, lg) for lg in LINGUE]
            self.assertEqual(len(set(testi)), len(LINGUE), "%s ripetuta: %r" % (chiave, testi))
        testi = [NOTIFICHE["cancellazione"].get(lg, "") for lg in LINGUE]
        self.assertEqual(len(set(testi) - {""}), len(LINGUE), testi)
        for t in testi:
            for campo in ("{alloggio}", "{ci}", "{co}"):
                self.assertIn(campo, t)


class TestLeParoleDellAvviso(unittest.TestCase):
    """V3. Le date sugli altri calendari: si bloccano per una prenotazione nuova, si riaprono per
    un annullo, e non si nominano a chi non ha altri calendari."""

    def avviso(self, **k):
        for loc in (Localizzatore(), None):             # le frasi vere, e quelle di riserva
            oggetto, corpo = componi_avviso_host(loc, alloggio="Casa", ci="2027-01-10",
                                                 co="2027-01-12", pin="4321", **k)
            yield oggetto, corpo

    def test_CHI_HA_ALTRI_CALENDARI(self):
        for oggetto, corpo in self.avviso(calendari_esterni=1):
            self.assertIn("BLOCCA le date", oggetto)
            self.assertIn("BLOCCA ORA", corpo)
            self.assertIn("4321", corpo)
        for oggetto, corpo in self.avviso(calendari_esterni=1, annullata=True):
            self.assertEqual(oggetto, "BookinVIP - Prenotazione annullata dall'ospite")
            self.assertIn("puoi riaprirle", corpo)
            self.assertNotIn("BLOCCA", corpo)
            self.assertNotIn("4321", corpo, "il PIN di una prenotazione che non c'e' piu'")

    def test_CHI_NON_NE_HA(self):
        for oggetto, corpo in self.avviso(calendari_esterni=0):
            self.assertEqual(oggetto, "BookinVIP - Nuova prenotazione")
            self.assertNotIn("Airbnb", corpo)
        for oggetto, corpo in self.avviso(calendari_esterni=0, annullata=True):
            self.assertEqual(oggetto, "BookinVIP - Prenotazione annullata dall'ospite")
            self.assertNotIn("Airbnb", corpo)

    def test_LA_LETTERA_ALL_OSPITE_SENZA_ALTRE_NOTIZIE_NON_INVENTA(self):
        """Chi non dice «soldi solo bloccati» ne' «ha annullato l'host» non lo fa leggere."""
        from fase86_email import T, corpo_cancellazione_html
        corpo = corpo_cancellazione_html("Casa", 0, "EUR", lingua="it")
        self.assertIn(T("c_no_rimborso", "it"), corpo)
        for chiave in ("c_sbloccato", "c_mai_pagato", "c_host", "v_codice"):
            self.assertNotIn(T(chiave, "it"), corpo)

    def test_LA_LETTERA_DICE_QUALE_IN_OGNI_LINGUA(self):
        from fase86_email import T, corpo_cancellazione_html
        for lang in LINGUE:
            corpo = corpo_cancellazione_html("Casa", 0, "EUR", lingua=lang, codice="BVIP-<1>",
                                             check_in="2027-01-<10", check_out="2027-01-12")
            self.assertIn("%s: <strong>BVIP-&lt;1&gt;</strong>" % T("v_codice", lang), corpo)
            self.assertIn("2027-01-&lt;10 → 2027-01-12", corpo)

    def test_IL_PANNELLO_CHIEDE_IL_CODICE_CHE_MOSTRA(self):
        """L'host legge «BVIP-…» accanto a ogni prenotazione, e il riquadro voleva un riferimento
        che non gli mostriamo. E gli importi: nella moneta della prenotazione, non sempre in euro."""
        with open(os.path.join(QUI, "deploy", "host.html"), encoding="utf-8") as f:
            pagina = f.read()
        self.assertRegex(pagina, r'<input id="hc_ref" placeholder="BVIP-')
        gesto = pagina.split("getElementById('btnHostCanc').onclick")[1].split("\n};")[0]
        self.assertNotIn("€", gesto)
        self.assertEqual(gesto.count("r.data.valuta"), 2)


class TestNonSiVendeUnLettoCheNonCe(_Casa):
    """V6."""

    def test_PIU_PERSONE_DEI_POSTI(self):
        s, c = self.quota(party=5)
        self.assertEqual((s, c.get("errore")), (422, "troppi_ospiti"),
                         "SI PAGA PER CINQUE IN UNA CASA DA QUATTRO: %r" % (c,))
        self.assertEqual(c.get("capacita"), 4)
        self.assertNotIn("quote_token", c)

    def test_LA_CASA_PIENA_SI_VENDE(self):
        s, c = self.quota(party=4)
        self.assertEqual(s, 200, c)
        self.assertTrue(c.get("quote_token"))

    def test_POSTI_CHE_NON_SI_LEGGONO_NIENTE_PREZZO(self):
        with mock.patch.object(self.sis.catalogo, "dettaglio", side_effect=OSError("disco")):
            s, c = self.quota(party=5)
        self.assertEqual(s, 503, c)

    def test_LA_PAGINA_LO_DICE_IN_OGNI_LINGUA(self):
        with open(os.path.join(QUI, "deploy", "app.js"), encoding="utf-8") as f:
            app = f.read()
        with open(os.path.join(QUI, "deploy", "index.html"), encoding="utf-8") as f:
            pagina = f.read()
        frasi = re.findall(r"troppi_ospiti:'((?:[^'\\]|\\.)+)'", app)
        self.assertEqual(len(set(frasi)), len(LINGUE), frasi)
        self.assertIn("q.errore==='troppi_ospiti'", pagina,
                      "la pagina direbbe «date non disponibili»: cambiarle non serve")


class TestChiHaPagatoLeggeLIndirizzo(_Casa):
    """V10. Il pannello lo promette all'host: «l'indirizzo esatto solo dopo la prenotazione»."""

    def test_NEL_VOUCHER_SOLO_DOPO_IL_PAGAMENTO(self):
        rif, vt = self.prenota()
        self.assertNotIn("Via dei Cestari", pagina_voucher_html(self.sis, vt, "it"),
                         "l'indirizzo privato esce PRIMA del pagamento")
        self.paga(rif)
        pagina = pagina_voucher_html(self.sis, vt, "it")
        self.assertIn(VIA, pagina, "HA PAGATO E NON SA DOVE ANDARE")
        self.assertIn("Roma", pagina)
        self.annulla_ospite(vt)
        self.assertNotIn("Via dei Cestari", pagina_voucher_html(self.sis, vt, "it"))

    def test_NELL_EMAIL_DEL_PAGAMENTO(self):
        rif, _vt = self.prenota()
        self.paga(rif)
        righe = self.lettere("ospite@x.it", VIA)
        self.assertEqual(len(righe), 1, [o for _d, o, _h in self.posta.inviate])

    def test_LA_VETRINA_NON_LO_DICE(self):
        s, c = self.g("GET", "/api/catalogo/casa")
        self.assertEqual(s, 200, c)
        self.assertNotIn("Cestari", json.dumps(c))

    def test_SI_LEGGE_ANCHE_SE_L_HOST_HA_SOSPESO_LA_CASA(self):
        rif, vt = self.prenota()
        self.paga(rif)
        self.assertTrue(self.sis.catalogo.imposta_stato("casa", "sospeso"))
        self.assertIn(VIA, pagina_voucher_html(self.sis, vt, "it"))


class TestIndirizzoOstileOVuoto(_Casa):
    INDIRIZZO = "Via <script>x</script> 1"

    def test_NON_ENTRA_CODICE(self):
        rif, vt = self.prenota()
        self.paga(rif)
        for testo in (pagina_voucher_html(self.sis, vt, "it"),
                      self.lettere("ospite@x.it", "Via &lt;script&gt;")[0][1]):
            self.assertNotIn("<script>x", testo)
            self.assertIn("Via &lt;script&gt;x&lt;/script&gt; 1", testo)


class TestSenzaIndirizzo(_Casa):
    INDIRIZZO = ""

    def test_NIENTE_RIGA_VUOTA(self):
        rif, vt = self.prenota()
        self.paga(rif)
        self.assertNotIn("Indirizzo", pagina_voucher_html(self.sis, vt, "it"))
        self.assertNotIn("Indirizzo", self.lettere("ospite@x.it", "confermata")[0][1])

    def test_ARCHIVIO_CHE_NON_RISPONDE_IL_VOUCHER_SI_APRE(self):
        rif, vt = self.prenota()
        self.paga(rif)
        with mock.patch.object(self.sis.catalogo, "dettaglio_owner", side_effect=OSError("disco")):
            pagina = pagina_voucher_html(self.sis, vt, "it")
        self.assertIn(codice_prenotazione(rif), pagina)


if __name__ == "__main__":
    unittest.main()
