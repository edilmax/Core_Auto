"""GUARDIA — COLD-START flywheel: un host pubblica il PRIMO annuncio in una citta -> gli ospiti in
lista d'attesa (fase158) per quella citta ricevono un'email col link + Credito Fondatore. Solo al
primo annuncio (niente re-spam). Vista ROSSA: senza il trigger, la domanda raccolta non viene mai
avvisata (nessuna email)."""
import json
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router


class _EmailStub:
    def __init__(self):
        self.inviate = []          # [(email, oggetto, html)]

    def invia(self, dest, oggetto, html):
        self.inviate.append((dest, oggetto, html))
        return True


class _FiloSubito:
    """L'avviso alla lista parte in un filo suo: qui si fa subito, per guardarne l'esito."""
    def __init__(self, target, args=(), **_k):
        self.start = lambda: target(*args)


class TestColdStartFlywheel(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=b"h" * 32,
                                              db_payout=self.d + "/p.db",
                                              db_domanda=self.d + "/dom.db"))
        self.mail = _EmailStub()
        self.sis.email_provider = self.mail        # inietta un provider email che registra
        # le email passano dalla coda coi suoi fili (25/12/2026): qui si consegnano subito
        porta = mock.patch("fase83_server._spedisci_email",
                           side_effect=lambda prov, *a, **_k: prov.invia(*a[:3]))
        porta.start()
        self.addCleanup(porta.stop)
        filo = mock.patch("fase83_server._FILO_AVVISI", _FiloSubito)
        filo.start()
        self.addCleanup(filo.stop)
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _pubblica(self, slug, citta="Milano", stato="pubblicato"):
        return self.g("POST", "/api/host/pubblica", {
            "host_id": "h", "slug": slug, "stato": stato, "titolo": "Casa " + slug, "citta": citta,
            "paese": "IT", "cin": "IT058091C2X5V0ABCD", "descrizione": "Bella",
            "prezzo_notte_cents": 12000, "capacita": 2, "lat_micro": 45464203,
            "lon_micro": 9189982, "servizi": [], "immagini": []}, {"X-Host-Key": "hk"})

    def test_lista_attesa_avvisata_al_primo_annuncio(self):
        # un ospite si mette in lista d'attesa per Milano
        s, _ = self.g("POST", "/api/domanda", {"email": "ospite@x.it", "citta": "Milano"})
        self.assertIn(s, (200, 201))
        # EMAIL 1 (2026-09-23, fondatore: "deve mandare email"): conferma d'iscrizione
        # SUBITO, SENZA il link al credito (quello viaggia solo all'apertura: anti-farming)
        self.assertEqual(len(self.mail.inviate), 1)
        d1, o1, h1 = self.mail.inviate[0]
        self.assertEqual(d1, "ospite@x.it")
        self.assertIn("lista", o1.lower())
        self.assertNotIn("credito=", h1.lower(), "il link del credito NON va nell'email "
                                                        "di conferma: farming con email multiple")
        # l'host pubblica il PRIMO annuncio a Milano
        s, o = self._pubblica("casa-mi-1", "Milano")
        self.assertEqual(s, 201, o)
        # EMAIL 2: l'ospite in lista riceve l'avviso di apertura col link + credito
        self.assertEqual(len(self.mail.inviate), 2, "conferma + apertura: una email per tipo")
        dest, ogg, html = self.mail.inviate[1]
        self.assertEqual(dest, "ospite@x.it")
        self.assertIn("apri=casa-mi-1#credito=", html)     # l'annuncio, col Credito Fondatore
        self.assertIn("Milano", ogg)

    def test_niente_respam_al_secondo_annuncio(self):
        self.g("POST", "/api/domanda", {"email": "ospite@x.it", "citta": "Milano"})
        self._pubblica("casa-mi-1", "Milano")              # 1o -> avvisa (1 email)
        self.mail.inviate.clear()
        self._pubblica("casa-mi-2", "Milano")              # 2o -> NON deve ri-avvisare
        self.assertEqual(self.mail.inviate, [], "il secondo annuncio NON deve ri-spammare la lista")

    def test_chi_e_gia_stato_avvisato_non_lo_e_a_ogni_salvataggio(self):
        """Misurato il 25/12/2026: ogni volta che l'unico host della citta' risalvava l'annuncio
        (basta un prezzo) tutta la lista riceveva di nuovo «ha aperto»."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        self._pubblica("casa-mi-1", "Milano")
        self.mail.inviate.clear()
        for _ in range(3):
            self.assertEqual(self._pubblica("casa-mi-1", "Milano")[0], 201)
        self.assertEqual(self.mail.inviate, [])

    def test_chi_si_iscrive_a_citta_gia_aperta_non_riceve_il_buono_dalla_finestra(self):
        """Revisione del 25/12/2026: alla citta' con una casa l'iscrizione rifiutava il buono, e il
        primo salvataggio dell'host glielo mandava, con «c'e' il primo alloggio»."""
        self._pubblica("casa-mi-1", "Milano")
        s, c = self.g("POST", "/api/domanda", {"email": " B@x.it", "citta": " MILANO"})
        self.assertEqual((s, c["credito_cents"]), (201, 0))
        self.mail.inviate.clear()
        self._pubblica("casa-mi-1", "Milano")
        self.assertEqual(self.mail.inviate, [])
        # se invece il catalogo non risponde non si sa: resta da avvisare
        with mock.patch.object(self.sis.catalogo, "cerca", side_effect=RuntimeError("giu'")):
            self.g("POST", "/api/domanda", {"email": "c@x.it", "citta": "Milano"})
        self.assertEqual(self.sis.domanda.da_avvisare("Milano"), [("c@x.it", "it")])

    def test_se_la_coda_non_si_scrive_la_persona_resta_da_avvisare(self):
        """La citta' apre una volta sola: segnata «avvisata» senza l'email, perdeva anche il buono."""
        self.sis.domanda.registra("a@x.it", "Milano")
        self.mail.coda_email = mock.Mock()
        self.mail.coda_email.accoda.side_effect = RuntimeError("disco pieno")
        with self.assertLogs("core_auto.server", level="ERROR") as visto:
            self._pubblica("casa-mi-1", "Milano")
        self.assertIn("apertura_non_inviata", "".join(visto.output))
        self.assertTrue(all(r.exc_info for r in visto.records), "senza la traccia non si sa perche'")
        self.assertNotIn("a@x.it", "".join(r.getMessage() for r in visto.records))
        self.mail.coda_email = mock.Mock()
        self._pubblica("casa-mi-1", "Milano")
        self.assertEqual([c[0][0] for c in self.mail.coda_email.accoda.call_args_list], ["a@x.it"])
        self.assertEqual(self.sis.domanda.da_avvisare("Milano"), [])

    def test_l_host_non_aspetta_che_tutta_la_lista_sia_avvisata(self):
        """Misurato il 25/12/2026: 1.000 persone in lista = 32 secondi per pubblicare, e il
        pannello dell'host dopo 15 dice «riprova»."""
        self.sis.domanda.registra("a@x.it", "Milano")
        risposto, visto = threading.Event(), []
        with mock.patch("fase83_server._FILO_AVVISI", threading.Thread), \
                mock.patch("fase83_server._spedisci_email",
                           side_effect=lambda *_a, **_k: visto.append(risposto.wait(5))):
            self.assertEqual(self._pubblica("casa-mi-1", "Milano")[0], 201)
            risposto.set()
            for _ in range(100):
                if visto:
                    break
                time.sleep(0.05)
        self.assertEqual(visto, [True], "la risposta all'host ha aspettato le email")

    def test_l_apertura_va_su_disco_e_passa_dopo_le_email_delle_prenotazioni(self):
        """La coda ne manda venti a giro: mille avvisi davanti alla conferma di chi ha pagato la
        farebbero aspettare mezz'ora."""
        from fase86_email import CodaEmail
        partite = []
        self.mail.coda_email = CodaEmail(self.d + "/coda.db",
                                         lambda a, _o, _h: partite.append(a) or True)
        for n in range(3):
            self.sis.domanda.registra("p%d@x.it" % n, "Milano")
        self._pubblica("casa-mi-1", "Milano")
        self.assertEqual(self.mail.inviate, [])                 # nessuna dalla memoria
        self.mail.coda_email.accoda("pagante@x.it", "Confermata", "x", "voucher", "BVIP-1")
        self.assertEqual(self.mail.coda_email.un_giro(2), 2)
        self.assertEqual(partite, ["pagante@x.it", "p0@x.it"])
        self.assertEqual(self.mail.coda_email.un_giro(), 2)
        self.assertEqual(partite[2:], ["p1@x.it", "p2@x.it"])

    def test_il_tasto_Pubblica_avvisa_la_lista_come_il_salvataggio(self):
        """`silent-failure-hunter`, 25/12/2026: chi pubblicava una bozza col tasto di «I miei
        alloggi» (o l'admin col suo) apriva la citta' e nessuno della lista lo sapeva: il buono
        promesso viaggia solo in quell'email."""
        gesti = {"host": ("/api/host/stato", {"X-Host-Key": "hk"}),
                 "admin": ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})}
        for chi, (rotta, chiave) in gesti.items():
            with self.subTest(chi=chi):
                citta, slug = "Citta " + chi, "bozza-" + chi
                self.g("POST", "/api/domanda", {"email": chi + "@x.it", "citta": citta})
                self.mail.inviate.clear()
                s, o = self._pubblica(slug, citta, stato="bozza")
                self.assertEqual((s, self.mail.inviate), (201, []), o)      # la bozza non apre
                for stato, attese in (("pubblicato", [chi + "@x.it"]), ("sospeso", []),
                                      ("pubblicato", [])):
                    self.mail.inviate.clear()
                    s, o = self.g("POST", rotta, {"slug": slug, "stato": stato}, chiave)
                    self.assertEqual(s, 200, o)
                    self.assertEqual([m[0] for m in self.mail.inviate], attese, stato)
                # chi sospende una casa non avvisa nessuno, nemmeno chi e' rimasto indietro
                with mock.patch.object(self.r, "_avvisa_domanda_ospiti") as avviso:
                    s, o = self.g("POST", rotta, {"slug": slug, "stato": "sospeso"}, chiave)
                self.assertEqual((s, avviso.call_count), (200, 0), o)

    def test_l_email_dell_apertura_non_porta_una_frase_scritta_da_un_estraneo(self):
        """Seconda lettura del 25/12/2026: la conferma era ripulita, l'apertura no. Iscrivo la
        vittima con una «citta'» finta, da host pubblico una casa con la stessa «citta'», e il
        nostro indirizzo le spedisce la mia frase col mio link."""
        finta = "Vinci un premio su evil.example"
        self.g("POST", "/api/domanda", {"email": "vittima@x.it", "citta": finta})
        self.mail.inviate.clear()
        s, o = self._pubblica("casa-finta", finta)
        self.assertEqual(s, 201, o)
        self.assertEqual(self.mail.inviate, [])

    def test_chi_e_rimasto_indietro_si_avvisa_anche_con_due_case_in_citta(self):
        """Un'email non partita, o il server riavviato mentre avvisava: quella persona torna da
        avvisare, e il salvataggio dopo la salta se intanto in citta' e' nata un'altra casa."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        self._pubblica("casa-mi-1", "Milano")
        self.assertTrue(self.sis.domanda.segna_avvisato("a@x.it", "Milano", False))
        self.mail.inviate.clear()
        self._pubblica("casa-mi-2", "Milano")
        self.assertEqual([m[0] for m in self.mail.inviate], ["a@x.it"])

    def test_l_avviso_alla_lista_non_tiene_acceso_il_server_e_il_guasto_si_legge(self):
        """Mille email in un filo che non e' «daemon» bloccherebbero lo spegnimento; e un guasto
        senza la sua traccia dice solo che c'e' stato."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        with mock.patch("fase83_server._FILO_AVVISI") as filo:
            self._pubblica("casa-mi-1", "Milano")
        self.assertIs(filo.call_args[1]["daemon"], True)
        with mock.patch("fase83_server._FILO_AVVISI", side_effect=RuntimeError("niente fili")), \
                self.assertLogs("core_auto.server", level="WARNING") as righe:
            self.assertEqual(self._pubblica("casa-mi-1", "Milano")[0], 201)
        riga = [r for r in righe.records if "avviso domanda ospiti" in r.getMessage()]
        self.assertTrue(riga and riga[0].exc_info)

    def test_il_gettone_conta_solo_con_un_limitatore_e_una_chiave(self):
        limite = mock.Mock()
        limite.consenti.return_value = (True, 0)
        self.assertEqual(self.r._gettone(limite, "ip"), 0)
        limite.fallito.assert_called_once_with("ip")            # chi passa consuma
        limite.consenti.return_value = (False, 7)
        self.assertEqual(self.r._gettone(limite, "ip"), 7)
        self.assertEqual(limite.fallito.call_count, 1)
        limite.consenti.reset_mock()
        self.assertEqual((self.r._gettone(None, "ip"), self.r._gettone(limite, "")), (0, 0))
        limite.consenti.assert_not_called()

    def test_citta_senza_lista_nessuna_email(self):
        s, o = self._pubblica("casa-rm-1", "Roma")         # nessuno in lista per Roma
        self.assertEqual(s, 201, o)
        self.assertEqual(self.mail.inviate, [])

    def test_publish_non_si_rompe_senza_email_provider(self):
        self.sis.email_provider = None                     # email spenta -> publish deve funzionare
        self.g("POST", "/api/domanda", {"email": "o@x.it", "citta": "Torino"})
        with mock.patch("fase83_server._FILO_AVVISI") as filo:
            s, o = self._pubblica("casa-to-1", "Torino")
        self.assertEqual(s, 201, o)                         # nessun crash, pubblica lo stesso
        self.assertFalse(filo.called, "senza posta non parte nessun avviso, e nessun errore")


if __name__ == "__main__":
    unittest.main(verbosity=2)
