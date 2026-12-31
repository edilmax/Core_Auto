"""IL FRENO AI BONIFICI (voce 457): se i conti dei soldi non tornano, o non si riescono a leggere,
nessun bonifico parte da solo.

Prima il giro orario rifaceva i conti sugli archivi veri (`_invarianti_orari`), scriveva l'allarme
e pagava gli host lo stesso. Adesso:
  - un conto storto di UNA prenotazione ferma il bonifico di quella, gli altri partono;
  - un registro dei soldi che non si legge, o un importo sotto zero, li ferma tutti;
  - il fermo sta su disco, l'avviso parte una volta, e a toglierlo e' solo una persona dal pannello.

Il giro orario e' quello VERO: i passi di `_tick_garanzia` si prendono dal sorgente vivo
(`_passi_del_giro_vero`), fino ai bonifici fermi compresi.
"""
import ast
import json
import os
import shutil
import sqlite3
import subprocess  # nosec B404 -- esegue solo node sulla pagina nostra
import tempfile
import threading
import time
import unittest
from unittest import mock

import fase59_concierge
import fase83_server
import fase131_payout_dashboard
import fase202_invarianti_archivi as archivi
from fase81_bootstrap_casavip import crea_sistema
from fase83_server import crea_router
from test_movimenti_giornale import AK, _BancoDeiBonifici, _StripeDeiBonifici

QUI = os.path.dirname(os.path.abspath(__file__))

# Come in `test_movimenti_giornale`: le date fisse del banco si quotano con l'orologio del
# preventivo fermo a prima di tutte (le funzioni di modulo non si ereditano dall'import).
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()


def _passi_del_giro_vero():
    """I passi di `_tick_garanzia` dal primo ai bonifici fermi compresi, dal sorgente vivo."""
    with open(fase83_server.__file__, encoding="utf-8") as f:
        albero = ast.parse(f.read())
    tick = [n for n in ast.walk(albero)
            if isinstance(n, ast.FunctionDef) and n.name == "_tick_garanzia"]
    ciclo = [n for n in tick[0].body if isinstance(n, ast.While)][0]
    ultimo = [i for i, passo in enumerate(ciclo.body)
              if any(isinstance(c, ast.Attribute) and c.attr == "_ritenta_bonifici_fermi"
                     for c in ast.walk(passo))]
    # fra < >: la copertura cerca su disco ogni altro nome e si ferma se non lo trova
    return compile(ast.Module(body=ciclo.body[:ultimo[0] + 1], type_ignores=[]), "<giro>", "exec")


class _BancoDelFreno(_BancoDeiBonifici):
    """Il banco dei bonifici, con l'host collegato, la posta che ricorda e la rilettura senza
    attesa. Non ha prove sue."""

    def setUp(self):
        super().setUp()
        self.stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        self.email = []
        for oggetto, nome, finto in (
                (fase83_server, "_PAUSA_RILETTURA_S", 0),
                (fase83_server, "_spedisci_email", lambda *a, **k: self.email.append(a))):
            p = mock.patch.object(oggetto, nome, finto, create=True)
            p.start()
            self.addCleanup(p.stop)

    def _pronta(self):
        """Una prenotazione pagata dall'ospite e col soggiorno confermato: il bonifico tocca."""
        rif, _ = self._bonifico_con(self.stripe)
        self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))
        return rif

    def _sql(self, nome, comando, parametri=()):
        con = sqlite3.connect("%s/%s" % (self.dir, nome))
        try:
            with con:
                return con.execute(comando, parametri).fetchall()
        finally:
            con.close()

    def _sposta_il_totale(self, rif, di):
        """Il guasto: il totale dovuto non e' piu' quello incassato (col meno si rimette a posto)."""
        corpo = json.loads(self._sql("p.db", "SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                     (rif,))[0][0])
        corpo["totale_cents"] += di
        self._sql("p.db", "UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                  (json.dumps(corpo), rif))

    def _giro(self, router=None):
        router = router or self.r
        exec(_passi_del_giro_vero(),  # noqa: S102 -- il sorgente nostro, letto qui sopra
             {"router": router, "sistema": router._sys,
              "logger": fase83_server.logger})  # nosec B102

    def _pagati(self):
        return [b["transfer_group"] for b in self.stripe.bonifici]

    def _fermi(self):
        codice, corpo = self.g("GET", "/api/admin/bonifici_fermi", h=AK)
        self.assertEqual(200, codice, corpo)
        return corpo["fermi"]

    def _ho_guardato(self, numero, h=None):
        return self.g("POST", "/api/admin/bonifici_fermi/guardato", {"id": numero}, h or AK)

    def _subito(self, rif, router=None):
        """Il bonifico che parte senza aspettare il giro, come sul «tutto bene» dell'ospite."""
        netto = int((self.sis.payout.info(rif) or {}).get("minori") or 0) or 1
        return (router or self.r)._trasferisci_all_host(rif, netto)

    def _segno_meno(self):
        """Il guasto di tutti: un importo sotto zero in un registro."""
        self._sql("tc.db", "CREATE TABLE prova_segno (importo_cents INTEGER)")
        self._sql("tc.db", "INSERT INTO prova_segno VALUES (-1)")

    def _riacceso(self):
        """Il server ripartito sugli stessi archivi, prima del suo primo giro."""
        sistema = crea_sistema(self.sis.config)
        sistema.connect = self.sis.connect
        return crea_router(sistema, host_key="hk", admin_key="ak")

    def _riga_del_bonifico(self, rif, minori):
        self._sql("po.db", "UPDATE payout SET minori=? WHERE prenotazione_id=?", (minori, rif))


class TestIContiCheNonTornanoFermanoIlBonifico(_BancoDelFreno):

    def test_a_conti_sani_nessun_freno_e_gli_host_sono_pagati(self):
        uno, due = self._pronta(), self._pronta()
        pause = []
        with mock.patch.object(fase83_server, "_PAUSA_RILETTURA_S", 5, create=True), \
                mock.patch("time.sleep", pause.append):
            self._giro()
        self.assertEqual(sorted([uno, due]), sorted(self._pagati()))
        self.assertEqual(([], [], []), (self._fermi(), self.email, pause))

    def test_un_conto_storto_ferma_quella_prenotazione_e_non_l_altra(self):
        storta, sana = self._pronta(), self._pronta()
        self._sposta_il_totale(storta, 100)
        self._giro()
        self.assertEqual([sana], self._pagati(),
                         "l'host e' stato pagato su una prenotazione coi conti che non tornano, "
                         "o la prenotazione sana e' rimasta ferma")
        self.assertEqual("maturato", self.sis.payout.stato_di(storta))
        self.assertEqual([(storta, "I2")], [(f["chi"], f["codice"]) for f in self._fermi()])

    def test_un_registro_dei_soldi_che_non_si_legge_ferma_tutti(self):
        self._pronta(), self._pronta()
        self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
        self._giro()
        self.assertEqual([], self._pagati(), "pagato un host senza poter leggere i conti")
        self.assertEqual({("*", "non_letto"), ("*", "non_verificato")},
                         {(f["chi"], f["codice"]) for f in self._fermi()})
        self._sql("fin.db", "ALTER TABLE sparito RENAME TO libro_giornale")
        self._giro()
        self.assertEqual([], self._pagati(), "ripartito da solo appena il registro si legge")

    def test_un_importo_sotto_zero_ferma_tutti(self):
        self._pronta()
        self._sql("tc.db", "CREATE TABLE prova_segno (importo_cents INTEGER)")
        self._sql("tc.db", "INSERT INTO prova_segno VALUES (-1)")
        self._giro()
        self.assertEqual([], self._pagati())
        self.assertEqual([("*", "I4", "tc.db.prova_segno.importo_cents#1 = -1")],
                         [(f["chi"], f["codice"], f["perche"]) for f in self._fermi()])

    def test_i_conti_tornati_da_soli_e_un_riavvio_NON_tolgono_il_fermo(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self._giro()
        self._sposta_il_totale(rif, -100)
        self._giro()
        self.assertEqual([], self._pagati(), "ripartito da solo quando i conti sono tornati")
        self._giro(self._riacceso())
        self.assertEqual([], self._pagati(), "il riavvio ha dimenticato il fermo")
        self.assertEqual(1, len(self._fermi()))

    def test_un_conto_che_si_rompe_DOPO_il_giro_ferma_lo_stesso(self):
        """Fra un giro e l'altro passa un'ora, e «tutto ok» dell'ospite paga subito: la porta dei
        bonifici rifa' il conto di quella prenotazione. Il giro dopo non ripete l'avviso."""
        rif = self._pronta()
        netto = int(self.sis.payout.info(rif)["minori"])
        self.r._freno_ai_bonifici()
        self._sposta_il_totale(rif, 100)
        self.assertEqual("conti_non_tornano", self.r._trasferisci_all_host(rif, netto))
        self.assertEqual([], self._pagati())
        self._giro()
        self.assertEqual([(rif, "I2")], [(f["chi"], f["codice"]) for f in self._fermi()])
        self.assertEqual(1, len(self.email))

    def test_anche_a_mano_si_ferma_e_dice_perche(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        codice, corpo = self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif}, AK)
        self.assertEqual((409, "conti_non_tornano"), (codice, corpo.get("errore")), corpo)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif))

    def test_su_una_riga_ferma_non_si_salda_nessun_debito(self):
        """Con l'incasso che manca quei soldi forse non ci sono: il debito dell'host sparirebbe
        in cambio di niente."""
        ferma, sana = self._pronta(), self._pronta()
        self._sposta_il_totale(ferma, 100)
        self.r._freno_ai_bonifici()
        self.assertEqual([True, False], [fase83_server._non_sono_dell_host(
            self.sis, self.sis.payout.info(rif)) for rif in (ferma, sana)])


class TestIlPagamentoPresoAMetaNonEUnFalsoAllarme(_BancoDelFreno):

    def test_se_alla_rilettura_i_conti_tornano_nessuno_si_ferma(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        attese = []

        def pausa(secondi):
            attese.append(secondi)
            self._sposta_il_totale(rif, -100)
        with mock.patch.object(fase83_server, "_PAUSA_RILETTURA_S", 20):
            self.r._freno_ai_bonifici(pausa=pausa)
        self.assertEqual(([20], [], []), (attese, self._fermi(), self.email))

    def test_uno_che_si_vede_solo_alla_rilettura_aspetta_il_giro_dopo(self):
        """La seconda lettura puo' prendere a meta' un ALTRO pagamento: ferma solo chi era storto
        in tutte e due."""
        storta, a_meta = self._pronta(), self._pronta()
        self._sposta_il_totale(storta, 100)
        self.r._freno_ai_bonifici(pausa=lambda _s: self._sposta_il_totale(a_meta, 100))
        self.assertEqual([storta], [f["chi"] for f in self._fermi()])

    def test_se_la_prima_lettura_non_vedeva_niente_vale_tutta_la_seconda(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
        self.r._freno_ai_bonifici(pausa=lambda _s: self._sql(
            "fin.db", "ALTER TABLE sparito RENAME TO libro_giornale"))
        self.assertEqual([(rif, "I2")], [(f["chi"], f["codice"]) for f in self._fermi()])


class TestLaPausaVera(unittest.TestCase):

    def test_lascia_finire_un_pagamento_e_non_ferma_il_giro(self):
        self.assertTrue(10 <= fase83_server._PAUSA_RILETTURA_S <= 60)


class TestSeIlFrenoNonSaNonPaga(_BancoDelFreno):

    def test_se_i_fermi_non_si_leggono_il_bonifico_aspetta(self):
        rif = self._pronta()
        guasto = sqlite3.OperationalError("database is locked")
        with mock.patch.object(self.sis.payout, "fermo_di", side_effect=guasto), \
                self.assertLogs("core_auto.server", "ERROR") as log:
            self._giro()
        self.assertEqual([], self._pagati(), "pagato senza sapere se era fermo")
        self.assertEqual([sqlite3.OperationalError],
                         [r.exc_info[0] for r in log.records if r.exc_info and rif in r.getMessage()
                          and "codice: conti_illeggibili" in r.getMessage()], log.output)
        self._giro()
        self.assertEqual([rif], self._pagati(), "premessa: ad archivio sano parte")

    def test_se_la_riga_del_bonifico_non_si_legge_il_bonifico_aspetta(self):
        """fase131 `info` su un errore torna None: letto come zero, «zero non supera niente» e il
        bonifico partiva senza che nessuno avesse confrontato il suo importo."""
        rif = self._pronta()
        netto, vera, letture = self.sis.payout.info(rif)["minori"], self.sis.payout.info, []

        def info(chi):
            letture.append(chi)
            return None if len(letture) == 1 else vera(chi)
        with mock.patch.object(self.sis.payout, "info", side_effect=info), \
                self.assertLogs("core_auto.server", "ERROR") as log:
            self.assertEqual("conti_non_tornano", self.r._trasferisci_all_host(rif, netto))
        self.assertEqual([], self._pagati(), "pagato senza sapere quanto")
        self.assertEqual(1, len([r for r in log.output if rif in r
                                 and "codice: conti_illeggibili" in r]), log.output)
        self._giro()
        self.assertEqual([rif], self._pagati(), "premessa: ad archivio sano parte")

    def test_se_il_controllo_esplode_si_fermano_tutti_finche_uno_guarda(self):
        self._pronta()
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=RuntimeError("rotto")), \
                self.assertLogs("core_auto.server", "ERROR") as log:
            self._giro()
        self.assertTrue(any(r.exc_info and r.exc_info[0] is RuntimeError
                            and "codice: controllo_fallito" in r.getMessage()
                            for r in log.records), log.output)
        self._giro()
        self.assertEqual([], self._pagati())
        self.assertEqual([("*", "controllo_fallito")],
                         [(f["chi"], f["codice"]) for f in self._fermi()])

    def test_se_il_fermo_non_si_scrive_nessuno_e_pagato_finche_un_giro_non_riesce(self):
        """Il conto storto e' trovato ma il disco non lo scrive: chi chiede dopo leggerebbe
        «nessun fermo»."""
        rif = self._pronta()
        netto = int(self.sis.payout.info(rif)["minori"])
        with mock.patch.object(self.sis.payout, "segna_fermi",
                               side_effect=sqlite3.OperationalError("disk full")), \
                self.assertLogs("core_auto.server", "ERROR") as log:
            self.r._freno_ai_bonifici()
        self.assertTrue(any(r.exc_info and "codice: fermo_non_scritto" in r.getMessage()
                            for r in log.records), log.output)
        self.assertEqual("conti_non_tornano", self.r._trasferisci_all_host(rif, netto))
        self.assertEqual([], self._pagati())
        self._giro()
        self.assertEqual([rif], self._pagati(), "un giro riuscito deve ripartire")

    def test_archivi_in_memoria_nessun_freno(self):
        """Sviluppo: senza cartella dati non c'e' niente da leggere, e niente da fermare."""
        with mock.patch.object(fase83_server, "_invarianti_orari", return_value=None), \
                mock.patch.object(self.sis, "finanza", None):
            self.r._freno_ai_bonifici()
        self.assertEqual([], self._fermi())

    def test_senza_registro_dei_bonifici_non_c_e_niente_da_fermare(self):
        with mock.patch.object(self.sis, "payout", None):
            self.r._freno_ai_bonifici()
            self.assertEqual(503, self.g("GET", "/api/admin/bonifici_fermi", h=AK)[0])
            self.assertEqual(503, self._ho_guardato(1)[0])


class TestUnContoCheNonSiLeggeNonPaga(_BancoDelFreno):
    """Quattro conti si facevano solo se c'erano: col giornale non aperto, la garanzia mai nata,
    il registro degli host o i debiti illeggibili il conto si saltava, e il bonifico partiva."""

    def _aspetta(self, rif, codice, router=None):
        """Il giro non paga questa prenotazione, e scrive il perche' una volta sola."""
        prima = len(self.stripe.bonifici)
        with self.assertLogs("core_auto.server", "ERROR") as log:
            self._giro(router)
        self.assertEqual(prima, len(self.stripe.bonifici), "pagato senza aver fatto il conto")
        self.assertEqual(1, len([r for r in log.output if "BONIFICO FERMATO" in r
                                 and "codice: %s " % codice in r]), log.output)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif))

    def test_col_giornale_non_aperto_all_avvio_nessun_bonifico(self):
        """All'avvio il giornale che non si apre e' solo un avviso: il server riparte senza, e
        senza giornale il freno non sa quanto e' entrato."""
        rif = self._pronta()
        giusto = int(self.sis.payout.info(rif)["minori"])
        with mock.patch("fase177_financial_controller.crea_financial_controller",
                        side_effect=sqlite3.OperationalError("unable to open database file")):
            monco = self._riacceso()
        self.assertIsNone(monco._sys.finanza, "premessa: il server e' ripartito senza giornale")
        for minori in (giusto * 10, giusto):
            with self.subTest(minori=minori):
                self._riga_del_bonifico(rif, minori)
                self._aspetta(rif, "conti_illeggibili", monco)
                self.assertEqual("conti_non_tornano", self._subito(rif, monco))
                self.assertEqual([], self._pagati())
        fermo, = self._fermi()                        # l'elenco vuoto direbbe «tutto a posto»
        self.assertEqual(("*", "controllo_fallito"), (fermo["chi"], fermo["codice"]))
        self.assertIn("riaccendere il server", fermo["perche"], "guardare e basta non lo ripara")
        self.assertEqual(1, len(self.email), "un avviso, e non uno a ogni giro")
        with mock.patch.object(self, "r", monco):
            self.assertEqual((409, {"errore": "conti_ancora_illeggibili"}),
                             self._ho_guardato(fermo["id"]))
        self._giro(monco)
        self._giro()
        self.assertEqual((1, []), (len(self._fermi()), self._pagati()), "riparte da solo")
        self.assertEqual(200, self._ho_guardato(fermo["id"])[0])
        self._giro()
        self.assertEqual([rif], self._pagati(), "col giornale tornato, e guardato, parte")

    def _verificato(self):
        return self.g("POST", "/api/admin/verifica_stato",
                      {"host_id": self.hid, "stato": "verificato"}, AK)

    def _dati_fiscali(self):
        _, chi = self.g("POST", "/api/host/login",
                        {"email": "host@collaudo.invalid", "password": "password12"})
        return self.g("POST", "/api/host/dati_fiscali", {
            "codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1",
            "paese": "IT", "iban": "IT60X0542811101000000123456",
            "tipo_soggetto": "individuo"}, {"X-Host-Token": chi["token"]})

    def test_senza_garanzia_i_due_sblocchi_non_pagano_un_soggiorno_non_fatto(self):
        """Host verificato, dati fiscali completati: i due giri che ripartono subito pagavano
        tutto cio' che non aveva una garanzia APERTA, anche chi non ne aveva nessuna. Si paga chi
        ce l'ha chiusa a favore dell'host, come nel giro orario."""
        for sblocca in (self._verificato, self._dati_fiscali):
            with self.subTest(strada=sblocca.__name__):
                mai_nata = mock.patch.object(self.sis.garanzia, "apri",
                                             side_effect=sqlite3.OperationalError("disk full"))
                with mai_nata, self.assertLogs("core_auto.server", "WARNING"):
                    senza, _ = self._bonifico_con(self.stripe)
                self.assertIsNone(self.sis.garanzia.stato(senza), "premessa: garanzia mai nata")
                fatta = self._pronta()
                self.assertEqual(["maturato"] * 2, [self.sis.payout.stato_di(rif)
                                                    for rif in (senza, fatta)], "premessa")
                self.assertEqual(200, sblocca()[0])
                self.assertIn(fatta, self._pagati(), "premessa: lo sblocco paga chi puo'")
                self.assertNotIn(senza, self._pagati(), "pagato un soggiorno non ancora fatto")

    def test_se_non_si_legge_la_verifica_dell_host_il_bonifico_aspetta(self):
        """Il registro degli host si legge piu' volte lungo la strada: qualunque lettura fallisca,
        a un host con la verifica revocata non parte niente, e uno in regola aspetta un giro."""
        rif = self._pronta()
        self.assertTrue(self.sis.registro_host.imposta_verifica(
            self.hid, "revocato", note="documento falso", da="collaudo"))
        vera = self.sis.registro_host.info_host
        for rotta in range(1, 5):
            letture = []

            def info(chi, _rotta=rotta, _letture=letture):
                _letture.append(chi)
                if len(_letture) == _rotta:
                    raise sqlite3.OperationalError("database is locked")
                return vera(chi)
            with self.subTest(lettura=rotta), \
                    mock.patch.object(self.sis.registro_host, "info_host", side_effect=info):
                self._giro()
                self.assertEqual([], self._pagati(), "pagato un host con la verifica revocata")
        self.assertTrue(self.sis.registro_host.imposta_verifica(self.hid, "", da="collaudo"))
        with mock.patch.object(self.r, "_verifica_payout_bloccato",
                               wraps=self.r._verifica_payout_bloccato) as chiesta, \
                mock.patch.object(self.sis.registro_host, "info_host", side_effect=(
                    lambda chi: self._rotto_dentro(chiesta, vera, chi))):
            self._aspetta(rif, "verifica_illeggibile")
        self._giro()
        self.assertEqual([rif], self._pagati(), "premessa: a registro sano parte")

    @staticmethod
    def _rotto_dentro(chiesta, vera, chi):
        """Il registro degli host si rompe solo mentre si chiede la verifica."""
        if chiesta.called:
            raise sqlite3.OperationalError("database is locked")
        return vera(chi)

    def test_se_i_debiti_dell_host_non_si_leggono_il_bonifico_aspetta(self):
        """Pagare intero chi ci deve dei soldi vuol dire non riprenderli piu'."""
        penale = self.sis.finanza.processa_penale(     # nessun bonifico da cui prenderla: resta debito
            riferimento="un-altra", host_id=self.hid, penale_cents=5000, valuta="EUR",
            payout=self.sis.payout)
        self.assertEqual(5000, penale["residuo_cents"], "premessa: il debito e' aperto")
        rif = self._pronta()
        netto = int(self.sis.payout.info(rif)["minori"])
        with mock.patch.object(self.sis.finanza, "debiti_host",
                               side_effect=sqlite3.OperationalError("database is locked")):
            self._aspetta(rif, "debiti_illeggibili")
        self._sql("fin.db", "ALTER TABLE debiti RENAME TO spariti")
        self._aspetta(rif, "debiti_illeggibili")
        self._sql("fin.db", "ALTER TABLE spariti RENAME TO debiti")
        self._giro()
        self.assertEqual([(rif, netto - 5000)],
                         [(b["transfer_group"], int(b["amount"])) for b in self.stripe.bonifici],
                         "premessa: a debiti leggibili parte, meno quello che ci deve")


class TestRiparteSoloQuandoUnaPersonaHaGuardato(_BancoDelFreno):

    def test_dopo_HO_GUARDATO_riparte_una_volta_sola_anche_con_venti_dita(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self._giro()
        numero = self._fermi()[0]["id"]
        via, risposte = threading.Barrier(20), []

        def dito():
            via.wait()
            risposte.append(self._ho_guardato(numero)[0])
        fili = [threading.Thread(target=dito) for _ in range(20)]
        for f in fili:
            f.start()
        for f in fili:
            f.join()
        self.assertEqual([200] + [409] * 19, sorted(risposte))
        self.assertEqual([], self._fermi())
        for _ in range(3):                    # i conti sono ancora storti: ha deciso la persona
            self._giro()
        self.assertEqual([rif], self._pagati())
        self.assertEqual(1, len(self.email), "lo stesso fermo avvisato due volte")

    def test_un_conto_guarito_e_poi_rotto_di_nuovo_riferma(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self.r._freno_ai_bonifici()
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self._sposta_il_totale(rif, -100)
        self.r._freno_ai_bonifici()
        self._sposta_il_totale(rif, 100)
        self._giro()
        self.assertEqual([], self._pagati(), "il «ho guardato» di ieri vale per il guasto di oggi")
        self.assertEqual(2, len(self.email))

    def test_i_conti_di_un_altro_bonifico_non_dimenticano_chi_ha_guardato(self):
        storta, sana = self._pronta(), self._pronta()
        self._sposta_il_totale(storta, 100)
        self.r._freno_ai_bonifici()
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self.assertEqual("", self.r._conti_fermi(sana, self.sis.pagamenti_pendenti.info(sana)))
        self._giro()
        self.assertEqual(sorted([storta, sana]), sorted(self._pagati()),
                         "la prenotazione gia' guardata e' tornata ferma senza un guasto nuovo")

    def test_un_giro_che_non_legge_tutto_non_dimentica_chi_ha_guardato(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self.r._freno_ai_bonifici()
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
        self.r._freno_ai_bonifici()
        self._sql("fin.db", "ALTER TABLE sparito RENAME TO libro_giornale")
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=RuntimeError("rotto")):
            self.r._freno_ai_bonifici()               # nemmeno un controllo che si rompe
        self.r._freno_ai_bonifici()
        self.assertEqual({"*"}, {f["chi"] for f in self._fermi()},
                         "la prenotazione gia' guardata e' tornata ferma senza un guasto nuovo")

    def test_chi_puo_premere(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self.r._freno_ai_bonifici()
        numero = self._fermi()[0]["id"]
        self.assertEqual(401, self.g("GET", "/api/admin/bonifici_fermi")[0])
        self.assertEqual(401, self._ho_guardato(numero, {"X-Host-Key": "hk"})[0])
        for guardia, errore in (("_bunker_ok_o_field", "bunker_richiesto"),
                                ("_puo_azione", "permesso_negato_ruolo")):
            with mock.patch.object(self.r, guardia, return_value=False):
                self.assertEqual((403, {"errore": errore}), self._ho_guardato(numero))
        for storto in (None, "1", True, 1.0, 0, -1):
            self.assertEqual(422, self._ho_guardato(storto)[0], storto)
        self.assertEqual(400, self.r.gestisci("POST", "/api/admin/bonifici_fermi/guardato", {},
                                              "{rotto", AK)[0])
        self.assertEqual(409, self._ho_guardato(numero + 1)[0])
        self.assertEqual([numero], [f["id"] for f in self._fermi()], "un rifiuto ha tolto il fermo")
        with self.assertLogs("core_auto.server", "WARNING") as log:
            self.assertEqual(200, self._ho_guardato(numero, dict(AK, **{"X-Forwarded-For": "9.9.9.9"})
                                                    )[0])
        self.assertTrue(any("ADMIN_ACTION" in riga and "bonifico_fermo_guardato" in riga
                            for riga in log.output), log.output)

    def test_se_il_registro_non_si_legge_il_pannello_lo_dice(self):
        guasto = sqlite3.OperationalError("database is locked")
        self.sis.payout.segna_fermi([("R1", "I2", "storto")], True)
        for funzione, chiama in (
                ("fermi_aperti", lambda: self._ho_guardato(1)),
                ("fermi_aperti", lambda: self.g("GET", "/api/admin/bonifici_fermi", h=AK)),
                ("fermo_guardato", lambda: self._ho_guardato(1))):
            with self.subTest(funzione), \
                    mock.patch.object(self.sis.payout, funzione, side_effect=guasto), \
                    self.assertLogs("core_auto.server", "ERROR") as log:
                self.assertEqual((503, {"errore": "registro_illeggibile"}), chiama())
                self.assertTrue(any(r.exc_info for r in log.records), log.output)


class TestIlBonificoCheParteFraDueGiri(_BancoDelFreno):
    """Fra un giro e l'altro passa un'ora, e il «tutto bene» dell'ospite paga subito: chi paga
    rilegge i conti di tutti, non si fida dell'ultimo giro."""

    def test_un_guasto_di_tutti_nato_dopo_il_giro_non_lascia_partire_niente(self):
        rif = self._pronta()
        self.r._freno_ai_bonifici()
        self._segno_meno()
        with self.assertLogs("core_auto.server", "ERROR") as log:
            self.assertEqual("conti_non_tornano", self._subito(rif))
        self.assertEqual([], self._pagati(), "pagato con un registro sotto zero")
        self.assertTrue(any("codice: conti_da_rileggere" in riga and rif in riga
                            for riga in log.output), log.output)
        self.assertEqual(([], []), (self._fermi(), self.email),
                         "un pagamento preso a meta' non e' un guasto: il fermo lo scrive il giro, "
                         "che rilegge due volte")
        self._giro()
        self.assertEqual(([], 1), (self._pagati(), len(self.email)))
        self.assertEqual([("*", "I4")], [(f["chi"], f["codice"]) for f in self._fermi()])

    def test_il_server_appena_acceso_non_paga_prima_di_aver_letto(self):
        rif = self._pronta()
        self._segno_meno()
        router = self._riacceso()
        self.assertEqual("conti_non_tornano", self._subito(rif, router))
        visti = []
        router._freno_ai_bonifici(pausa=lambda _s: visti.append(self._subito(rif, router)))
        self.assertEqual((["conti_non_tornano"], []), (visti, self._pagati()),
                         "pagato mentre il primo giro aspettava di rileggere")

    def test_un_registro_dei_soldi_sparito_dopo_il_giro_ferma_e_poi_riparte(self):
        for archivio, tabella in (("fin.db", "libro_giornale"), ("po.db", "payout"),
                                  ("g.db", "garanzia"), ("p.db", "pendenti")):
            with self.subTest(tabella):
                rif = self._pronta()
                self.r._freno_ai_bonifici()
                self._sql(archivio, "ALTER TABLE %s RENAME TO sparito" % tabella)
                try:
                    self.r._trasferisci_all_host(rif, 1)
                except sqlite3.OperationalError:
                    pass                             # non pagato lo stesso: lo dice la riga sotto
                self._sql(archivio, "ALTER TABLE sparito RENAME TO %s" % tabella)
                self.assertNotIn(rif, self._pagati(), "pagato senza poter leggere i conti")
                self._giro()
                self.assertEqual(1, self._pagati().count(rif), "tornato leggibile, deve partire")

    def test_un_controllo_che_esplode_fra_due_giri_ferma_e_poi_riparte(self):
        rif = self._pronta()
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=RuntimeError("rotto")), \
                self.assertLogs("core_auto.server", "ERROR") as log:
            self.assertEqual("conti_non_tornano", self._subito(rif))
        self.assertTrue(any(r.exc_info and r.exc_info[0] is RuntimeError for r in log.records),
                        log.output)
        self.assertEqual(([], []), (self._pagati(), self._fermi()))
        self._giro()
        self.assertEqual([rif], self._pagati())

    def test_anche_a_mano_si_rileggono_i_conti_di_tutti(self):
        rif = self._pronta()
        self.r._freno_ai_bonifici()
        self._segno_meno()
        codice, corpo = self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif}, AK)
        self.assertEqual((409, "conti_non_tornano"), (codice, corpo.get("errore")), corpo)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif))

    def test_il_pagamento_a_meta_di_un_ALTRO_ospite_non_ferma_questo(self):
        a_meta, sana = self._pronta(), self._pronta()
        self._sposta_il_totale(a_meta, 100)
        self._subito(sana)
        self.assertEqual(([sana], []), (self._pagati(), self._fermi()))

    def test_un_guasto_di_tutti_gia_guardato_lascia_passare(self):
        rif = self._pronta()
        self._segno_meno()
        self.r._freno_ai_bonifici()
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self._subito(rif)
        self.assertEqual([rif], self._pagati(), "una persona ha gia' deciso su questo conto")

    def test_il_giro_legge_gli_archivi_una_volta_sola_per_tutti_i_suoi_bonifici(self):
        """I passi del giro pagano coi conti che il giro ha appena letto."""
        pronte = [self._pronta() for _ in range(3)]
        vero, letture = archivi.scansiona_archivi, []

        def conta(*a, **k):
            letture.append(1)
            return vero(*a, **k)
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=conta):
            self._giro()
            self.assertEqual((sorted(pronte), 1), (sorted(self._pagati()), len(letture)))
            rif = self._prenota_paga()                       # l'ospite non dice niente: 24 ore
            self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + 900 * 86400)
            self.assertEqual((True, 1), (rif in self._pagati(), len(letture)))
            self._subito(self._pronta())                     # la conferma di un ospite: si rilegge
            self.assertEqual(2, len(letture))

    def test_archivi_in_memoria_niente_da_rileggere(self):
        rif = self._pronta()
        with mock.patch.object(fase83_server, "_invarianti_orari", return_value=None):
            self._subito(rif)
        self.assertEqual([rif], self._pagati())


class TestHoGuardatoSuUnRegistroCheNonSiLegge(_BancoDelFreno):
    """Il pulsante non puo' dire «va bene» al posto dei conti: finche' non si leggono resta fermo."""

    def _codici(self):
        return sorted(f["codice"] for f in self._fermi())

    def test_finche_non_si_legge_il_pulsante_non_toglie_il_fermo(self):
        rif = self._pronta()
        self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
        self._giro()
        fermi = self._fermi()
        self.assertEqual(["non_letto", "non_verificato"], self._codici())
        for f in fermi:
            self.assertEqual((409, {"errore": "conti_ancora_illeggibili"}),
                             self._ho_guardato(f["id"]), f)
        self._giro()
        self.assertEqual((2, [], 1), (len(self._fermi()), self._pagati(), len(self.email)))
        self._sql("fin.db", "ALTER TABLE sparito RENAME TO libro_giornale")
        for f in fermi:
            self.assertEqual(200, self._ho_guardato(f["id"])[0], f)
        self._giro()
        self.assertEqual([rif], self._pagati())

    def test_lo_stesso_guasto_che_torna_dopo_riferma_e_riavvisa(self):
        self._pronta()
        for volta in (1, 2):
            self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
            self.r._freno_ai_bonifici()
            self.assertEqual(["non_letto", "non_verificato"], self._codici(), volta)
            self.assertEqual(volta, len(self.email))
            self._sql("fin.db", "ALTER TABLE sparito RENAME TO libro_giornale")
            for f in self._fermi():
                self.assertEqual(200, self._ho_guardato(f["id"])[0])
        self.assertEqual([], self._fermi())

    def test_un_controllo_rotto_per_un_ALTRO_motivo_riferma(self):
        rif = self._pronta()
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=ValueError("uno")):
            self._giro()
            numero = self._fermi()[0]["id"]
            self.assertEqual((409, {"errore": "conti_ancora_illeggibili"}),
                             self._ho_guardato(numero))
        self.assertEqual(200, self._ho_guardato(numero)[0])
        with mock.patch.object(archivi, "scansiona_archivi", side_effect=OSError("DUE")):
            self._giro()
        self.assertEqual(([], ["controllo_fallito"], 2),
                         (self._pagati(), self._codici(), len(self.email)),
                         "il «ho guardato» del guasto di prima vale per uno mai visto")
        self.assertNotIn(rif, self._pagati())

    def test_un_conto_storto_si_guarda_anche_mentre_un_registro_non_si_legge(self):
        """Il rifiuto vale per «non si legge», non per un conto letto e giudicato da una persona."""
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        self.r._freno_ai_bonifici()
        numero = self._fermi()[0]["id"]
        self._sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparito")
        self.assertEqual(200, self._ho_guardato(numero)[0])

    def test_archivi_in_memoria_si_puo_togliere(self):
        self.sis.payout.segna_fermi([("*", "non_letto", "payout")], False)
        with mock.patch.object(fase83_server, "_invarianti_orari", return_value=None):
            self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])


class TestIlBonificoNonSuperaQuelloCheSpetta(_BancoDelFreno):

    def _fermato(self, rif):
        self.assertEqual("conti_non_tornano", self._subito(rif))
        self.assertNotIn(rif, self._pagati(), "bonifico piu' grande di quello che spetta")
        return [(f["codice"], f["perche"]) for f in self._fermi() if f["chi"] == rif]

    def test_giusto_parte_e_un_centesimo_in_piu_si_ferma(self):
        giusta, storta = self._pronta(), self._pronta()
        netto = int(self.sis.payout.info(storta)["minori"])
        self._riga_del_bonifico(storta, netto + 1)
        self._subito(giusta)
        self.assertEqual([giusta], self._pagati())
        self.assertEqual([("oltre_dovuto", "bonifico %d, spetta %d" % (netto + 1, netto))],
                         self._fermato(storta))
        self.assertEqual(1, len(self.email))

    def test_dopo_HO_GUARDATO_quella_cifra_parte_una_volta_e_un_altra_no(self):
        rif = self._pronta()
        netto = int(self.sis.payout.info(rif)["minori"])
        self._riga_del_bonifico(rif, netto + 1)
        self._fermato(rif)
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self._riga_del_bonifico(rif, netto + 2)              # non e' la cifra guardata
        self._fermato(rif)
        self._riga_del_bonifico(rif, netto + 1)
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        for _ in range(3):
            self._giro()
        self.assertEqual([rif], self._pagati())

    def test_senza_un_incasso_scritto_non_parte_niente(self):
        """Corpo vuoto e giornale vuoto: zero dovuto e zero incassato «tornano»."""
        rif = self._pronta()
        self._sql("p.db", "UPDATE pendenti SET corpo_json='{}' WHERE riferimento=?", (rif,))
        for (nome,) in self._sql("fin.db", "SELECT name FROM sqlite_master WHERE type='trigger'"):
            self._sql("fin.db", 'DROP TRIGGER "%s"' % nome)
        self._sql("fin.db", "DELETE FROM libro_giornale WHERE riferimento=? AND tipo='incasso'",
                  (rif,))
        self.assertEqual(["oltre_dovuto"], [c for c, _ in self._fermato(rif)])

    def test_la_parte_dell_ospite_decisa_dall_arbitro_non_va_all_host(self):
        rif, netto = self._bonifico_con(self.stripe)
        self.assertTrue(self.sis.garanzia.contesta(rif, "rotto").get("ok"))
        diviso = self.sis.garanzia.risolvi(rif, rimborso_ospite_cents=5000)
        self.assertTrue(diviso.get("ok"), diviso)
        self.assertLess(int(self.sis.garanzia.stato(rif)["host_riceve_cents"]), netto)
        self.assertEqual(["oltre_dovuto"], [c for c, _ in self._fermato(rif)])

    def _credito(self, cents):
        viral, ora = self.sis.viral, int(time.time())
        con = viral._apri()
        try:
            viral._accredita(con, self.hid, cents, ora + 86400, ora, "prova")
            con.commit()
        finally:
            con.close()

    def test_il_credito_dell_host_e_suo(self):
        senza = int(self.sis.payout.info(self._pronta())["minori"])
        self._credito(500)
        rif = self._pronta()
        self.assertEqual(senza + 500, int(self.sis.payout.info(rif)["minori"]),
                         "premessa: il credito ha alzato il bonifico")
        self._subito(rif)
        self.assertEqual([rif], self._pagati())
        self._riga_del_bonifico(rif, senza + 501)
        self.assertEqual(["oltre_dovuto"], [f[1] for f in archivi.fermi_della_prenotazione(
            self.sis.pagamenti_pendenti.info(rif), self.sis.finanza.movimenti(rif),
            senza + 501, senza)])

    def test_il_credito_usato_ma_non_scritto_si_ferma_e_riparte_quando_uno_guarda(self):
        """Spento fra il credito e la sua riga nel giornale: il bonifico e' giusto, ma i conti non
        lo sanno."""
        self._credito(500)
        vero = type(self.r)._giornale

        def senza_riga(srv, **kw):
            return None if kw.get("tipo") == "sconto_commissione" else vero(srv, **kw)
        with mock.patch.object(type(self.r), "_giornale", autospec=True, side_effect=senza_riga):
            rif = self._pronta()
        self.assertEqual(["oltre_dovuto"], [c for c, _ in self._fermato(rif)])
        self.assertEqual(200, self._ho_guardato(self._fermi()[0]["id"])[0])
        self._giro()
        self.assertEqual([rif], self._pagati())


class TestLAvviso(_BancoDelFreno):

    def test_un_avviso_solo_con_dentro_quale_e_perche(self):
        rif = self._pronta()
        self._sposta_il_totale(rif, 100)
        with self.assertLogs("core_auto.server", "ERROR") as log:
            self._giro()
        gridi = [r for r in log.output if "BONIFICO FERMATO DAL FRENO" in r]
        self.assertEqual(1, len(gridi), log.output)
        self.assertIn(rif, gridi[0])
        self.assertIn("codice: I2", gridi[0])
        self._giro()
        self.assertEqual(1, len(self.email))
        _prov, dest, oggetto, html, modello, _rif = self.email[0]
        self.assertEqual("info@bookinvip.com", dest)
        self.assertIn("fermat", oggetto)
        self.assertIn(rif, html)
        self.assertEqual("allarme_bonifici_fermi", modello)

    def test_va_all_indirizzo_degli_allarmi_e_dice_quanti_ne_restano_fuori(self):
        import types
        finto = types.SimpleNamespace(
            config=types.SimpleNamespace(email_alert="allarmi@collaudo.invalid"),
            email_provider="posta", payout=mock.Mock())
        finto.payout.segna_fermi.side_effect = lambda fermi, _tutto: list(fermi)
        with mock.patch.object(self.r, "_sys", finto):
            self.r._ferma_e_avvisa([("*", "I4", "<b>%d" % n) for n in range(25)], True)
            self.r._ferma_e_avvisa([("*", "I4", "%d" % n) for n in range(20)], True)
        self.assertNotIn("altri", self.email[1][3], "ci stanno tutti: non ne resta fuori nessuno")
        prov, dest, _ogg, html, _mod, _rif = self.email[0]
        self.assertEqual(("posta", "allarmi@collaudo.invalid"), (prov, dest))
        self.assertEqual(20, html.count("<li>"))
        self.assertIn("&lt;b&gt;19", html)
        self.assertNotIn("<b>", html)
        self.assertIn("altri 5", html)


class TestIlRiquadroDelPannello(unittest.TestCase):
    """La pagina vera (`admin.html`) eseguita con node, con le risposte che da' il server."""

    LINGUE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")

    def setUp(self):
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")

    def _pagina(self, gesto, risposta, lingua="it", bunker=True):
        """[quello che si legge nelle caselle, le domande fatte, le richieste partite]."""
        with open(os.path.join(QUI, "deploy", "admin.html"), encoding="utf-8") as f:
            html = f.read()
        inizio = html.index("async function caricaBonificiFermi(")
        prova = """
%s
const LANG = '%s', T = k => TR[LANG][k], API = '', caselle = {}, domande = [], partite = [];
const document = {getElementById: id => caselle[id] = caselle[id] || {style: {}}};
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const bunkerAttivo = () => %s, bunkerHdr = h => ({...h, bunker: 'si'}), key = () => 'k';
const fraseErrore = c => c && 'FRASE ' + c, codRete = String;
const confirm = t => { domande.push(t); return true; };
const fetchTempo = async (u, o) => { partite.push([o.method || 'GET', u, o.headers, o.body]);
  return {status: %d, json: async () => (%s)}; };
%s
(async () => { await %s; console.log(JSON.stringify([
  Object.fromEntries(Object.entries(caselle).map(([k, v]) => [k, v.innerHTML || v.textContent])),
  domande, partite])); })();
""" % (html[html.index("const TR={"):html.index("const SUPP=")], lingua, json.dumps(bunker),
            risposta[0], json.dumps(risposta[1]),
            html[inizio:html.index("document.getElementById('btnBonificiFermi')", inizio)], gesto)
        with tempfile.TemporaryDirectory() as cartella:
            copione = os.path.join(cartella, "prova.js")
            with open(copione, "w", encoding="utf-8") as f:
                f.write(prova)
            esito = subprocess.run([self.node, copione], capture_output=True, text=True,  # nosec B603  # noqa: S603
                                   encoding="utf-8", timeout=60)
        self.assertEqual("", esito.stderr[-600:])
        return json.loads(esito.stdout)

    def test_ogni_motivo_ha_la_sua_frase_nelle_otto_lingue(self):
        """I motivi si prendono da dove nascono (fase202 e il giro), non da un elenco ricopiato."""
        r = {"violazioni": {"I2": [("R", "x")], "I3": ["R"], "I4": [("t", -1)], "I5": [("R", "x")]},
             "verificati": [], "ciechi": [], "tabelle_lette": []}
        rec = {"riferimento": "R", "stato": "pagato", "idem_key": "k", "corpo_json": "{}"}
        motivi = ({f[1] for f in archivi.fermi_dei_bonifici(r)[0]} | {"controllo_fallito"}
                  | {f[1] for f in archivi.fermi_della_prenotazione(rec, [], 1, None)})
        self.assertEqual(motivi, set(fase83_server._PERCHE_FERMO))
        fermi = [{"id": n, "chi": "*", "codice": m, "perche": "p%d" % n, "dal_ts": 1}
                 for n, m in enumerate(sorted(motivi), 1)]
        visti = set()
        for lingua in self.LINGUE:
            with self.subTest(lingua):
                testo = self._pagina("caricaBonificiFermi()", [200, {"fermi": fermi}],
                                     lingua)[0]["bf_lista"]
                self.assertNotIn("undefined", testo)
                self.assertEqual(len(motivi), testo.count("hoGuardato("))
                visti.add(testo)
        self.assertEqual(8, len(visti), "due lingue dicono la stessa cosa")

    def test_l_elenco_dice_chi_e_perche_e_non_esegue_quello_che_legge(self):
        fermi = [{"id": 7, "chi": "R1", "codice": "I2", "perche": "<img src=x>", "dal_ts": 1},
                 {"id": 9, "chi": "*", "codice": "non_letto", "perche": "payout", "dal_ts": 1}]
        testo = self._pagina("caricaBonificiFermi()", [200, {"fermi": fermi}])[0]["bf_lista"]
        for atteso in ("Prenotazione <code>R1</code>", "Tutti i bonifici", "&lt;img",
                       "hoGuardato(7)", "hoGuardato(9)", "non si legge"):
            self.assertIn(atteso, testo)
        self.assertNotIn("<img", testo)

    def test_non_lo_so_non_e_nessun_bonifico_fermo(self):
        def legge(*risposta):
            return self._pagina("caricaBonificiFermi()", list(risposta))[0]["bf_lista"]
        self.assertIn("Nessun bonifico", legge(200, {"fermi": []}))
        for risposta, frase in (((503, {"errore": "registro_illeggibile"}), "registro_illeggibile"),
                                ((500, None), "errore_server_500"), ((401, {}), ""),
                                ((200, {}), "risposta_non_valida")):
            testo = legge(*risposta)
            self.assertIn(frase, testo)
            self.assertNotIn("Nessun bonifico", testo)

    def test_ho_guardato_chiede_conferma_e_manda_quel_fermo(self):
        caselle, domande, partite = self._pagina("hoGuardato(7)", [200, {}])
        self.assertIn("Segnato", caselle["bfr_7"])
        self.assertEqual(1, len(domande))
        (metodo, dove, intestazioni, corpo), = partite
        self.assertEqual(("POST", "/api/admin/bonifici_fermi/guardato", {"id": 7}),
                         (metodo, dove, json.loads(corpo)))
        self.assertEqual("si", intestazioni["bunker"])
        for risposta, frase in (([409, {"errore": "gia_guardato"}], "già guardato"),
                                ([409, {"errore": "conti_ancora_illeggibili"}], "resta fermo"),
                                ([503, {"errore": "registro_illeggibile"}], "registro_illeggibile")):
            self.assertIn(frase, self._pagina("hoGuardato(7)", risposta)[0]["bfr_7"])
        self.assertEqual([], self._pagina("hoGuardato(7)", [200, {}], bunker=False)[2])

    def test_lo_pago_io_a_mano_dice_perche_e_fermo(self):
        with open(os.path.join(QUI, "deploy", "admin.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("conti_non_tornano:'au_amano_conti'", html)
        self.assertEqual(8, html.count('au_amano_conti:"'))


class TestIlRegistroDeiFermi(unittest.TestCase):
    """Il pezzo su disco, da solo (fase131)."""

    def setUp(self):
        con = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(con.close)
        self.ora = 1000
        self.pd = fase131_payout_dashboard.PayoutDashboard(
            lambda: fase131_payout_dashboard._ConnCondivisa(con), orologio=lambda: self.ora)
        self.pd.inizializza_schema()

    def test_dice_solo_i_nuovi_e_ferma_solo_il_suo(self):
        uno = ("R1", "I2", "storto")
        self.assertEqual([uno], self.pd.segna_fermi([uno], True))
        self.assertEqual([], self.pd.segna_fermi([uno], True))
        self.assertEqual(["I2", ""], [self.pd.fermo_di(r) for r in ("R1", "R2")])
        self.assertEqual([{"id": 1, "chi": "R1", "codice": "I2", "perche": "storto",
                           "dal_ts": 1000}], self.pd.fermi_aperti())

    def test_l_asterisco_ferma_tutti_e_un_guardato_non_ferma_piu(self):
        self.pd.segna_fermi([("*", "non_letto", "giornale"), ("R1", "I3", "x")], False)
        self.assertEqual(["non_letto", "non_letto"], [self.pd.fermo_di(r) for r in ("R1", "R9")])
        self.assertIs(True, self.pd.fermo_guardato(1))
        self.assertIs(False, self.pd.fermo_guardato(1))
        self.assertIs(False, self.pd.fermo_guardato(77))
        self.assertEqual(["I3", ""], [self.pd.fermo_di(r) for r in ("R1", "R9")])

    def test_dimenticato_vuol_dire_che_lo_stesso_guasto_riferma(self):
        """Un «non si legge» guardato non resta scritto: la volta dopo e' un guasto nuovo."""
        cieco, storto = ("*", "non_letto", "giornale"), ("R1", "I2", "storto")
        self.pd.segna_fermi([cieco, storto], False)
        self.assertEqual(set(), self.pd.fermi_guardati())
        self.assertIs(True, self.pd.fermo_guardato(1, dimentica=True))
        self.assertIs(False, self.pd.fermo_guardato(1, dimentica=True))
        self.assertIs(True, self.pd.fermo_guardato(2))
        self.assertIs(False, self.pd.fermo_guardato(2, dimentica=True), "gia' guardato: resta")
        self.assertEqual({storto}, self.pd.fermi_guardati())
        self.assertEqual([cieco], self.pd.segna_fermi([cieco, storto], False))

    def test_il_giro_non_dimentica_un_bonifico_troppo_grande_gia_guardato(self):
        """Quel conto lo rifa' solo chi paga: il giro non lo vede, e non vuol dire che e' guarito."""
        grande, storto = ("R1", "oltre_dovuto", "bonifico 2, spetta 1"), ("R2", "I2", "storto")
        self.pd.segna_fermi([grande, storto], False)
        for numero in (1, 2):
            self.assertIs(True, self.pd.fermo_guardato(numero))
        self.assertEqual([], self.pd.segna_fermi([], True))
        self.assertEqual({grande}, self.pd.fermi_guardati())

    def test_un_registro_rotto_solleva_sempre(self):
        rotto = fase131_payout_dashboard.PayoutDashboard(lambda: sqlite3.connect(":memory:"))
        for chiama in (lambda: rotto.segna_fermi([("*", "I4", "x")], True),
                       lambda: rotto.fermo_di("R1"), rotto.fermi_aperti, rotto.fermi_guardati,
                       lambda: rotto.fermo_guardato(1)):
            with self.assertRaises(sqlite3.OperationalError):
                chiama()


class TestDalRapportoAiFermi(unittest.TestCase):
    """La traduzione (fase202): di chi e' ogni conto che non torna."""

    TABELLE = ["p.db.pendenti", "g.db.garanzia", "y.db.payout", "f.db.libro_giornale"]

    def _rapporto(self, **altro):
        r = {"violazioni": {}, "verificati": list(archivi.CODICI), "ciechi": [],
             "tabelle_lette": list(self.TABELLE)}
        r.update(altro)
        return archivi.fermi_dei_bonifici(r)

    def test_archivi_sani_nessun_fermo_e_letto_tutto(self):
        self.assertEqual(([], True), self._rapporto())

    def test_ogni_violazione_al_suo_posto_e_le_stanze_non_fermano_i_soldi(self):
        fermi, tutto = self._rapporto(violazioni={
            "I1": ["sovraprenotata"], "I2": [("R2", "OVERPAY")], "I3": ["R3", None],
            "I4": [("f.db.t.x_cents#1", -5)], "I5": [("R5", "senza esito")]})
        self.assertEqual([("R2", "I2", "OVERPAY"), ("R3", "I3"), ("*", "I3"),
                          ("*", "I4", "f.db.t.x_cents#1 = -5"), ("R5", "I5", "senza esito")],
                         [f if f[1] != "I3" else f[:2] for f in fermi])
        self.assertIs(True, tutto)

    def test_manca_uno_dei_quattro_registri_dei_soldi(self):
        for n, tabella in enumerate(("pendenti", "garanzia", "payout", "libro_giornale")):
            resto = self.TABELLE[:n] + self.TABELLE[n + 1:]
            with self.subTest(tabella):
                self.assertEqual(([("*", "non_letto", tabella)], False),
                                 self._rapporto(tabelle_lette=resto))
                # letto a meta': la tabella c'e', ma l'archivio si e' rotto mentre si leggeva
                self.assertEqual(([("*", "non_letto", tabella)], False),
                                 self._rapporto(ciechi=[self.TABELLE[n].rsplit(".", 1)[0]]))

    def test_un_archivio_che_non_c_entra_coi_bonifici_non_li_ferma(self):
        self.assertEqual(([], True), self._rapporto(ciechi=["messaggi.db"]))

    def test_un_controllo_non_fatto_ferma_tutti_tranne_quello_delle_stanze(self):
        self.assertEqual(([("*", "non_verificato", "I5")], False),
                         self._rapporto(verificati=["I2", "I3", "I4"]))

    def test_la_prenotazione_da_sola_dice_le_stesse_parole_del_giro(self):
        """Lo stesso guasto visto dalla porta e dal giro deve essere UN fermo, non due."""
        rec = {"riferimento": "R1", "stato": "pagato", "idem_key": "", "quote_token": "",
               "corpo_json": json.dumps({"totale_cents": 100})}
        incasso = [{"tipo": "incasso", "riferimento": "R1", "importo_cents": 90}]
        da_sola = archivi.fermi_della_prenotazione(rec, incasso)
        self.assertEqual([("R1", "I2"), ("R1", "I3")], [f[:2] for f in da_sola])
        p = dict(rec, rif="R1")
        self.assertEqual(da_sola, self._rapporto(violazioni={
            "I2": archivi._giudica_i2([p], incasso)[0], "I3": archivi._giudica_i3([p])})[0])
        rec.update(idem_key="firma")
        incasso[0]["importo_cents"] = 100
        self.assertEqual([], archivi.fermi_della_prenotazione(rec, incasso))

    def test_paga_in_struttura_non_ha_un_incasso_e_non_e_ferma(self):
        rec = {"riferimento": "R1", "stato": "pagato", "idem_key": "k",
               "corpo_json": json.dumps({"totale_cents": 100, "modo_pagamento": "in_struttura"})}
        self.assertEqual([], archivi.fermi_della_prenotazione(rec, []))

    def test_quanto_puo_partire_al_massimo(self):
        """Mai piu' di quello che l'ospite ha pagato, ne' di quello che la garanzia da' all'host
        col suo credito; se la garanzia non ha deciso niente, resta il primo limite."""
        def riga(tipo, cents):
            return {"tipo": tipo, "riferimento": "R1", "importo_cents": cents}
        online = [riga("incasso", 100)]
        for nome, movimenti, quota, spetta in (
                ("la garanzia", online, 90, 90),
                ("la garanzia col credito", online + [riga("sconto_commissione", 6)], 90, 96),
                ("il credito non supera l'incasso", online + [riga("sconto_commissione", 30)],
                 90, 100),
                ("il credito gia' tornato all'host non si paga anche in soldi",
                 online + [riga("sconto_commissione", 6), riga("storno_sconto", 6)], 90, 90),
                ("il credito tornato a meta'",
                 online + [riga("sconto_commissione", 6), riga("storno_sconto", 2)], 90, 94),
                ("il credito di una prenotazione stornata",
                 online + [riga("sconto_commissione", 6), riga("storno_commissione", 4)], 90, 90),
                ("tutto all'ospite", online, 0, 0),
                ("senza una garanzia decisa", online, None, 100),
                ("un rimborso si conta altrove", online + [riga("rimborso", 40)], 90, 90),
                ("la penale di chi pagava in struttura", [riga("penale_struttura", 50)], None, 50),
                ("nessun incasso", [], 90, 0)):
            rec = {"riferimento": "R1", "stato": "pagato", "idem_key": "k", "corpo_json": json.dumps(
                {"totale_cents": 100} if movimenti and movimenti[0]["tipo"] == "incasso"
                else {"modo_pagamento": "in_struttura"})}
            with self.subTest(nome):
                self.assertEqual([], archivi.fermi_della_prenotazione(rec, movimenti, spetta, quota))
                self.assertEqual(
                    [("R1", "oltre_dovuto", "bonifico %d, spetta %d" % (spetta + 1, spetta))],
                    archivi.fermi_della_prenotazione(rec, movimenti, spetta + 1, quota))


if __name__ == "__main__":
    unittest.main()
