"""GUARDIA — COLD-START flywheel: un host pubblica il PRIMO annuncio in una citta -> gli ospiti in
lista d'attesa (fase158) per quella citta ricevono un'email col link + Credito Fondatore. Solo al
primo annuncio (niente re-spam). Vista ROSSA: senza il trigger, la domanda raccolta non viene mai
avvisata (nessuna email)."""
import datetime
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

    def _casa(self, slug, citta="Milano"):
        """Pubblicata E coi giorni aperti, come fa l'host: solo cosi' la citta' apre (voce 347)."""
        esito = self._pubblica(slug, citta)
        self._apri(slug)
        return esito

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
        # l'host pubblica il PRIMO annuncio a Milano e ne apre i giorni
        s, o = self._casa("casa-mi-1", "Milano")
        self.assertEqual(s, 201, o)
        # EMAIL 2: l'ospite in lista riceve l'avviso di apertura col link + credito
        self.assertEqual(len(self.mail.inviate), 2, "conferma + apertura: una email per tipo")
        dest, ogg, html = self.mail.inviate[1]
        self.assertEqual(dest, "ospite@x.it")
        self.assertIn("apri=casa-mi-1#credito=", html)     # l'annuncio, col Credito Fondatore
        self.assertIn("Milano", ogg)

    def test_niente_respam_al_secondo_annuncio(self):
        self.g("POST", "/api/domanda", {"email": "ospite@x.it", "citta": "Milano"})
        self._casa("casa-mi-1", "Milano")                  # 1o -> avvisa (1 email)
        self.assertEqual(len(self.mail.inviate), 2, "PREMESSA: conferma e apertura")
        self.mail.inviate.clear()
        self._casa("casa-mi-2", "Milano")                  # 2o -> NON deve ri-avvisare
        self.assertEqual(self.mail.inviate, [], "il secondo annuncio NON deve ri-spammare la lista")

    def test_chi_e_gia_stato_avvisato_non_lo_e_a_ogni_salvataggio(self):
        """Misurato il 25/12/2026: ogni volta che l'unico host della citta' risalvava l'annuncio
        (basta un prezzo) tutta la lista riceveva di nuovo «ha aperto»."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        self._casa("casa-mi-1", "Milano")
        self.assertEqual(len(self.mail.inviate), 2, "PREMESSA: conferma e apertura")
        self.mail.inviate.clear()
        for _ in range(3):
            self.assertEqual(self._pubblica("casa-mi-1", "Milano")[0], 201)
        self.assertEqual(self.mail.inviate, [])

    def test_chi_si_iscrive_a_citta_gia_aperta_non_riceve_il_buono_dalla_finestra(self):
        """Revisione del 25/12/2026: alla citta' con una casa l'iscrizione rifiutava il buono, e il
        primo salvataggio dell'host glielo mandava, con «c'e' il primo alloggio»."""
        self._casa("casa-mi-1", "Milano")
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
            self._casa("casa-mi-1", "Milano")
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
            self.assertEqual(self._casa("casa-mi-1", "Milano")[0], 201)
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
        self._casa("casa-mi-1", "Milano")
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
                self._apri(slug)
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
        s, o = self._casa("casa-finta", finta)
        self.assertEqual(s, 201, o)
        self.assertEqual(self.mail.inviate, [])

    def test_chi_e_rimasto_indietro_si_avvisa_anche_con_due_case_in_citta(self):
        """Un'email non partita, o il server riavviato mentre avvisava: quella persona torna da
        avvisare, e il salvataggio dopo la salta se intanto in citta' e' nata un'altra casa."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        self._casa("casa-mi-1", "Milano")
        self.assertTrue(self.sis.domanda.segna_avvisato("a@x.it", "Milano", False))
        self.mail.inviate.clear()
        self._casa("casa-mi-2", "Milano")
        self.assertEqual([m[0] for m in self.mail.inviate], ["a@x.it"])

    def test_l_avviso_alla_lista_non_tiene_acceso_il_server_e_il_guasto_si_legge(self):
        """Mille email in un filo che non e' «daemon» bloccherebbero lo spegnimento; e un guasto
        senza la sua traccia dice solo che c'e' stato."""
        self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        with mock.patch("fase83_server._FILO_AVVISI") as filo:
            self._casa("casa-mi-1", "Milano")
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
        s, o = self._casa("casa-rm-1", "Roma")             # nessuno in lista per Roma
        self.assertEqual(s, 201, o)
        self.assertEqual(self.mail.inviate, [])

    def test_publish_non_si_rompe_senza_email_provider(self):
        self.sis.email_provider = None                     # email spenta -> publish deve funzionare
        self.g("POST", "/api/domanda", {"email": "o@x.it", "citta": "Torino"})
        with mock.patch("fase83_server._FILO_AVVISI") as filo:
            s, o = self._casa("casa-to-1", "Torino")
        self.assertEqual(s, 201, o)                         # nessun crash, pubblica lo stesso
        self.assertFalse(filo.called, "senza posta non parte nessun avviso, e nessun errore")

    # ── voce 347 (26/12/2026): «la citta' ha aperto» solo quando si puo' prenotare ──
    def _giorno(self, n):
        return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()

    def _apri(self, slug, da=10, a=20, unita=1, prezzo=12000):
        s, o = self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": self._giorno(da), "a": self._giorno(a),
            "unita_totali": unita, "prezzo_netto_cents": prezzo}, {"X-Host-Key": "hk"})
        self.assertEqual((s, o.get("giorni_impostati")), (200, a - da), "PREMESSA: %r" % (o,))

    def _apri_giorno(self, slug, n, attesa=200, **campi):
        s, o = self.g("POST", "/api/host/disponibilita", dict({
            "alloggio_id": slug, "giorno": self._giorno(n), "unita_totali": 1,
            "prezzo_netto_cents": 12000}, **campi), {"X-Host-Key": "hk"})
        self.assertEqual(s, attesa, o)

    def _avvisati(self):
        """Chi ha ricevuto un'email da quando l'ho chiesto l'ultima volta."""
        chi = [m[0] for m in self.mail.inviate]
        self.mail.inviate.clear()
        return chi

    def _in_lista_e_casa(self, stato="pubblicato"):
        self.assertTrue(self.sis.domanda.registra("a@x.it", "Milano", lang="it"),
                        "PREMESSA: in lista")
        s, o = self._pubblica("casa-mi-1", "Milano", stato=stato)
        self.assertEqual(s, 201, o)

    def test_347_senza_giorni_nessuna_email_coi_giorni_una_e_riaprendo_niente(self):
        """L'email partiva alla pubblicazione, quando nessun giorno era aperto: chi cliccava «Prenota
        col buono» non poteva prenotare, e coi giorni aperti nessuno gli riscriveva."""
        self._in_lista_e_casa()
        self.assertEqual([], self._avvisati(), "la casa non si puo' ancora prenotare")
        self.assertEqual([("a@x.it", "it")], self.sis.domanda.da_avvisare("Milano"))
        self._apri("casa-mi-1")
        self.assertIn("apri=casa-mi-1#credito=", self.mail.inviate[0][2])
        self.assertEqual(["a@x.it"], self._avvisati(), "ora si prenota: si avvisa")
        self._apri("casa-mi-1", 20, 30)
        self._apri_giorno("casa-mi-1", 40)
        self.assertEqual([], self._avvisati(), "una volta sola")

    def test_347_un_giorno_solo_basta_anche_oggi_o_fra_due_anni(self):
        for n, slug in ((0, "casa-oggi"), (730, "casa-lontana")):
            with self.subTest(giorno=n):
                citta = "Citta " + slug
                self.assertTrue(self.sis.domanda.registra("a@x.it", citta))
                self._pubblica(slug, citta)
                self.assertEqual([], self._avvisati())
                self._apri_giorno(slug, n)
                self.assertEqual(["a@x.it"], self._avvisati())

    def test_347_giorni_che_non_si_possono_comprare_non_aprono_la_citta(self):
        self._in_lista_e_casa()
        self._avvisati()
        self.sis.domanda.segna_avvisato("a@x.it", "Milano", False)
        self._apri("casa-mi-1", -10, 0)                     # passati
        self._apri("casa-mi-1", unita=0)                    # senza stanze
        self._apri("casa-mi-1", prezzo=0)                   # senza prezzo
        self._apri_giorno("casa-mi-1", 30, chiuso=True)     # chiuso dall'host
        self._apri_giorno("casa-mi-1", 31, attesa=422, unita_totali=-1)      # rifiutato
        self.assertEqual([], self._avvisati())
        self.assertEqual([("a@x.it", "it")], self.sis.domanda.da_avvisare("Milano"))

    def test_347_chi_si_iscrive_prima_che_ci_siano_i_giorni_e_in_lista_col_buono(self):
        """La stessa domanda la fa l'iscrizione: con una casa senza giorni rispondeva «abbiamo gia'
        alloggi», negava il buono e segnava la persona come avvisata."""
        self._pubblica("casa-mi-1", "Milano")
        self._pubblica("casa-mi-2", "Milano")
        s, c = self.g("POST", "/api/domanda", {"email": "b@x.it", "citta": "Milano"})
        self.assertEqual((201, 500), (s, c.get("credito_cents")), "%r" % (c,))
        self._avvisati()                                    # la conferma d'iscrizione
        self._apri("casa-mi-1")                             # non l'ultima nata: si guardano tutte
        self.assertEqual(["b@x.it"], self._avvisati())
        s, c = self.g("POST", "/api/domanda", {"email": "c@x.it", "citta": "Milano"})
        self.assertEqual((201, 0), (s, c.get("credito_cents")), "ora la citta' e' aperta: %r" % (c,))
        self.assertEqual([], self.sis.domanda.da_avvisare("Milano"))

    def test_347_una_citta_tutta_occupata_e_aperta_lo_stesso_niente_buono(self):
        """Il buono e' il premio di chi aspetta una citta' SENZA case (ordine del 23/9). Le notti
        prese, anche da chi non ha ancora pagato, non la richiudono: chi si iscrive non ha il buono
        e quando si libera una notte non riceve «c'e' il primo alloggio»."""
        self._pubblica("casa-mi-1", "Milano")
        self._apri_giorno("casa-mi-1", 10)
        self.assertTrue(self.sis.inventario.blocca("casa-mi-1", self._giorno(10), self._giorno(11),
                                                   idem_key="k1").ok, "PREMESSA: notte presa")
        s, c = self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Milano"})
        self.assertEqual((201, 0), (s, c.get("credito_cents")), "%r" % (c,))
        self._avvisati()                                    # la conferma d'iscrizione
        self._apri_giorno("casa-mi-1", 11)
        self.assertEqual([], self._avvisati(), "la citta' era gia' aperta")

    def test_347_con_tutte_le_notti_prese_l_email_aspetta_la_prima_libera(self):
        """Chi e' rimasto in lista non riceve il link a una casa piena: per l'EMAIL serve una notte
        libera, non basta che la citta' sia aperta."""
        self._pubblica("casa-mi-1", "Milano")
        self._apri_giorno("casa-mi-1", 10)
        self.assertTrue(self.sis.inventario.blocca("casa-mi-1", self._giorno(10), self._giorno(11),
                                                   idem_key="k1").ok, "PREMESSA: notte presa")
        self.assertTrue(self.sis.domanda.registra("a@x.it", "Milano"))
        self._pubblica("casa-mi-1", "Milano")
        self.assertEqual([], self._avvisati(), "nessuna notte libera")
        self._apri_giorno("casa-mi-1", 11)
        self.assertEqual(["a@x.it"], self._avvisati())

    def test_347_giorni_chiusi_a_zero_o_passati_non_fanno_una_citta_aperta(self):
        """L'altra faccia: per l'iscrizione contano solo giorni che qualcuno poteva comprare."""
        self._pubblica("casa-mi-1", "Milano")
        inv, ieri = self.sis.inventario, self._giorno(-1)
        for n, (giorno, dati) in enumerate((
                (self._giorno(10), {"unita_totali": 1, "prezzo_netto_cents": 9000, "chiuso": True}),
                (self._giorno(11), {"unita_totali": 0, "prezzo_netto_cents": 9000}),
                (self._giorno(12), {"unita_totali": 1, "prezzo_netto_cents": 0}),
                (ieri, {"unita_totali": 1, "prezzo_netto_cents": 9000}))):
            with self.subTest(giorno=giorno, **dati):
                self.assertTrue(inv.imposta_disponibilita("casa-mi-1", giorno, **dati), "PREMESSA")
                s, c = self.g("POST", "/api/domanda",
                              {"email": "p%d@x.it" % n, "citta": "Milano"})
                self.assertEqual((201, 500), (s, c.get("credito_cents")), "%r" % (c,))

    def test_347_la_casa_nell_email_e_quella_che_si_puo_prenotare(self):
        """Con una casa gia' aperta in citta', pubblicarne una senza giorni non avvisa chi e'
        rimasto indietro: il pulsante lo porterebbe su quella vuota."""
        self._pubblica("casa-mi-1", "Milano")
        self._apri("casa-mi-1")
        self.assertTrue(self.sis.domanda.registra("a@x.it", "Milano"))
        self._pubblica("casa-mi-2", "Milano")
        self.assertEqual([], self._avvisati())
        self._apri("casa-mi-2")
        self.assertIn("apri=casa-mi-2#credito=", self.mail.inviate[0][2])
        self.assertEqual(["a@x.it"], self._avvisati())

    def test_347_CONTROLLO_una_bozza_coi_giorni_avvisa_quando_si_pubblica(self):
        self._in_lista_e_casa(stato="bozza")
        with mock.patch("fase83_server.logger.warning") as avviso:
            self._apri("casa-mi-1")
        self.assertEqual([], self._avvisati(), "una bozza non apre la citta'")
        self.assertFalse(avviso.called, "e' il caso normale, non un guasto: %r" % (avviso.call_args,))
        s, o = self.g("POST", "/api/host/stato", {"slug": "casa-mi-1", "stato": "pubblicato"},
                      {"X-Host-Key": "hk"})
        self.assertEqual(s, 200, o)
        self.assertEqual(["a@x.it"], self._avvisati())

    def test_347_CONTROLLO_senza_posta_o_col_calendario_illeggibile_l_host_salva(self):
        self._in_lista_e_casa()
        self.sis.email_provider = None
        self._apri("casa-mi-1")
        self.sis.email_provider = self.mail
        self.sis.domanda.segna_avvisato("a@x.it", "Milano", False)
        self._avvisati()
        with mock.patch.object(self.sis.inventario, "stato_range",      # la lettura di tutte e due
                               side_effect=RuntimeError("archivio giu'")), \
                self.assertLogs("core_auto.server", level="WARNING") as righe:
            self._apri("casa-mi-1")
            s, c = self.g("POST", "/api/domanda", {"email": "b@x.it", "citta": "Milano"})
        self.assertIn("avviso domanda ospiti", "".join(righe.output))
        self.assertEqual((201, 0), (s, c.get("credito_cents")), "non si sa: niente promesse")
        self.assertEqual(["b@x.it"], self._avvisati(), "solo la conferma d'iscrizione")
        self.assertEqual({"a@x.it", "b@x.it"},
                         {em for em, _ in self.sis.domanda.da_avvisare("Milano")})


if __name__ == "__main__":
    unittest.main(verbosity=2)
