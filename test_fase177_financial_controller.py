"""Test dedicato di fase177: il primo occhio del Giudice sulle righe dello storno della penale."""
import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from fase131_payout_dashboard import crea_payout_dashboard
from fase177_financial_controller import crea_financial_controller


class _Registro:
    """Registro dei bonifici finto: righe in memoria, e restituzione che riesce o no a comando."""

    def __init__(self, righe=(), restituisce=True):
        self.righe = {pid: minori for pid, minori in righe}
        self.restituisce = restituisce

    def elenca(self, host_id, stato=None, valuta=None):
        return [{"prenotazione_id": p, "minori": m} for p, m in self.righe.items()]

    def info(self, pid, solleva=False):
        return {"prenotazione_id": pid, "minori": self.righe[pid]} if pid in self.righe else None

    def imposta_importo(self, pid, minori, solo_se_stato=None, se_minori=None):
        self.righe[pid] = minori
        return True

    def rimuovi(self, pid, solo_se_stato=None, se_minori=None):
        self.righe.pop(pid, None)
        return True

    def registra_maturato(self, pid, host_id, minori, valuta):
        return self.restituisce


class TestStornoDellaPenale(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.fc = crea_financial_controller(os.path.join(self.dir, "fin.db"))
        self.fc.inizializza_schema()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _penale(self, payout):
        return self.fc.processa_penale(riferimento="R1", host_id="h1", penale_cents=3000,
                                       valuta="EUR", payout=payout)

    def test_penale_gia_in_storno_lo_dice(self):
        vuoto = _Registro()
        nota = self._penale(vuoto)["nota_id"]
        self.fc.storna_penale(nota_id=nota, payout=vuoto)
        esito = self._penale(vuoto)
        self.assertIs(esito["stornata"], True)
        self.assertEqual(esito["offset_cents"], 0)

    def test_a_meta_solo_se_la_restituzione_non_e_riuscita(self):
        nota = self._penale(_Registro([("P1", 5000)]))["nota_id"]
        self.assertIs(self.fc.storna_penale(nota_id=nota, payout=_Registro(restituisce=False))["a_meta"],
                      True)
        self.assertIs(self.fc.storna_penale(nota_id=nota, payout=_Registro(restituisce=True))["a_meta"],
                      False)

    # ── pezzo 4 della PR #312 (13/11): FB4, la penale presa dalla CARTA conta ────────────

    def _penale_presa_dalla_carta(self):
        nota = self._penale(_Registro())["nota_id"]          # niente bonifici: tutta a debito

        class _CartaCheRiesce:
            def addebita(self, **kw):
                return {"stato": "riuscito", "pi": "pi_test_1"}

        self.fc.riscuoti_da_carta(host_id="h1", provider_carta=_CartaCheRiesce(),
                                  customer="cus_1", payment_method="pm_1")
        incassi = [m["importo_cents"] for m in self.fc.movimenti("R1")
                   if m["tipo"] == "penale_incassata"]
        self.assertEqual(incassi, [3000])                      # premessa: presa dalla carta
        return nota

    def test_PR312_ripetere_la_penale_dopo_la_carta_non_la_prende_due_volte(self):
        # La riga «penale_incassata» della carta e' gia' riscosso: ripetendo la penale non
        # si compensa di nuovo sul bonifico dell'host (doppio prelievo dei suoi soldi).
        self._penale_presa_dalla_carta()
        bonifici = _Registro([("P9", 5000)])
        esito = self._penale(bonifici)
        self.assertEqual(esito["residuo_cents"], 0)
        self.assertEqual(bonifici.righe, {"P9": 5000})
        self.assertNotIn("penale_offset", self._tipi("R1"))

    def test_PR312_la_carta_di_un_altra_nota_non_sconta_questa_penale(self):
        # Gemello trovato da PROTON (variant-analysis, 13/11): in processa_penale una riga
        # «penale_incassata» di un'ALTRA nota sullo stesso riferimento non e' riscosso di questa.
        self._penale(_Registro())                                # tutta a debito
        self.assertIsNotNone(self.fc.registra(
            evento_id="carta:ND-ALTRA:700", tipo="penale_incassata", riferimento="R1",
            soggetto="host:h1", conto_dare="cassa_piattaforma", conto_avere="crediti_vs_host",
            importo_cents=700, valuta="EUR", causale="altra nota", emittente="sistema"))
        bonifici = _Registro([("P9", 5000)])
        self._penale(bonifici)
        self.assertEqual(bonifici.righe, {"P9": 2000})

    def test_PR312_lo_storno_restituisce_la_penale_presa_dalla_carta(self):
        nota = self._penale_presa_dalla_carta()
        # una riga di un'ALTRA nota sullo stesso riferimento: non e' di questa penale
        self.assertIsNotNone(self.fc.registra(
            evento_id="carta:ND-ALTRA:700", tipo="penale_incassata", riferimento="R1",
            soggetto="host:h1", conto_dare="cassa_piattaforma", conto_avere="crediti_vs_host",
            importo_cents=700, valuta="EUR", causale="altra nota", emittente="sistema"))
        out = self.fc.storna_penale(nota_id=nota, payout=_Registro(restituisce=True))
        self.assertEqual((out["riscosso_cents"], out["restituito_in_da_pagare"]), (3000, 3000))

    def _prenotazione_incassata(self, rif):
        for tipo, importo in (("incasso", 10000), ("commissione", 1000)):
            self.assertIsNotNone(self.fc.movimento(tipo=tipo, riferimento=rif, soggetto="host:h1",
                                                   importo_cents=importo, valuta="EUR", causale="x"))

    def _tipi(self, rif):
        return [m["tipo"] for m in self.fc.movimenti(rif)]

    def test_PY1_crash_fra_le_due_righe_si_completa_ritentando(self):
        self._prenotazione_incassata("RC")
        vero = self.fc.movimento

        def muore_alla_seconda(**kw):
            if kw["tipo"] == "storno_commissione":
                raise RuntimeError("processo morto")
            return vero(**kw)

        self.fc.movimento = muore_alla_seconda
        with self.assertRaises(RuntimeError):
            self.fc.storna_prenotazione(riferimento="RC")
        del self.fc.movimento
        self.assertNotIn("storno_commissione", self._tipi("RC"))        # premessa
        self.fc.storna_prenotazione(riferimento="RC")
        tipi = self._tipi("RC")
        self.assertEqual((tipi.count("debito_all_ospite"), tipi.count("storno_commissione")), (1, 1))

    def test_VA7_storno_della_compensazione_non_scritto_si_vede(self):
        """Il registro non si aggiorna e nemmeno lo storno riesce: la quota risulta presa nel
        giornale senza esserlo nei bonifici. Due guasti insieme, ma non deve restare muto."""
        self._penale(_Registro())
        registro = _Registro([("P1", 1000)])
        registro.imposta_importo = registro.rimuovi = lambda *a, **k: False
        vero = self.fc.registra
        self.fc.registra = lambda **kw: (None if kw["evento_id"].startswith("storno-offset:")
                                         else vero(**kw))
        with self.assertLogs("core_auto.financial_controller", level="ERROR") as reg:
            self.fc.riscuoti_debiti(host_id="h1", payout=registro)
        self.assertTrue(any("storno_offset_non_scritto" in r for r in reg.output), reg.output)

    # 1 gennaio 2026, 00:30 in Italia: per l'ora di Greenwich e' ancora il 31 dicembre 2025
    _CAPODANNO = 1767223800

    def test_PY6_la_ritenuta_di_capodanno_sta_nell_anno_italiano(self):
        self.fc._now = lambda: self._CAPODANNO
        self.fc.movimento(tipo="ritenuta", riferimento="RT", soggetto="host:h1", importo_cents=100,
                          valuta="EUR", causale="ritenuta base=500")
        self.assertEqual(self.fc.ritenute_anno(2026)["mesi"], {"2026-01": {"EUR": 100}})
        self.assertEqual(self.fc.ritenute_anno(2025)["mesi"], {})

    def test_PY6_l_incasso_di_capodanno_sta_nell_anno_italiano_per_dac7(self):
        self.fc._now = lambda: self._CAPODANNO
        self.fc.movimento(tipo="incasso", riferimento="RI", soggetto="host:h1", importo_cents=100,
                          valuta="EUR", causale="x")
        self.assertIn("h1", self.fc.aggrega_dac7(2026))
        self.assertNotIn("h1", self.fc.aggrega_dac7(2025))

    def test_PY1_ripetere_a_lavoro_completo_non_raddoppia(self):
        self._prenotazione_incassata("RD")
        self.assertIs(self.fc.storna_prenotazione(riferimento="RD")["gia_fatto"], False)
        self.assertIs(self.fc.storna_prenotazione(riferimento="RD")["gia_fatto"], True)
        tipi = self._tipi("RD")
        self.assertEqual((tipi.count("debito_all_ospite"), tipi.count("storno_commissione")), (1, 1))

    # DA3 (campagna soldi 8/11): il credito referral abbassa la commissione trattenuta, ma il
    # giornale restava alla commissione piena: ricavo gonfiato e netto DAC7 dell'host basso.
    def _con_sconto(self, rif, importo=400):
        self._prenotazione_incassata(rif)
        self.assertIsNotNone(
            self.fc.movimento(tipo="sconto_commissione", riferimento=rif, soggetto="host:h1",
                              importo_cents=importo, valuta="EUR", causale="credito"),
            "il giornale non conosce il movimento dello sconto")

    def test_DA3_lo_sconto_toglie_dal_ricavo_e_torna_debito_verso_l_host(self):
        self._con_sconto("RS")
        saldi = self.fc.saldi()
        self.assertEqual(saldi["ricavi_commissioni"], -600)
        self.assertEqual(saldi["debiti_vs_host"], -9400)

    def test_DA3_il_dac7_conta_la_commissione_scontata(self):
        self.fc._now = lambda: self._CAPODANNO
        self._con_sconto("RS")
        riga = self.fc.aggrega_dac7(2026)["h1"]
        self.assertEqual((riga["commissioni"], riga["netto"]), (600, 9400))

    def test_f3_nel_dac7_vecchio_il_bonifico_tornato_non_e_reddito(self):
        """(f3) /code-review del 13/12: le prenotazioni senza la riga 'commissione' (storico di
        prima del 19/07) contano il netto dell'host dai bonifici. Un bonifico che Stripe ha ripreso
        tutto non e' reddito dell'host, e ripagato a mano (f2) contava due volte."""
        self.fc._now = lambda: self._CAPODANNO
        for tipo, evento, importo in (("incasso", "incasso:RV", 10000),
                                      ("payout_host", "payout_host:RV", 9000),
                                      ("bonifico_tornato", "bonifico_tornato:tr_1:9000", 9000),
                                      ("payout_host", "payout_host:RV:dopo_lo_storno:tr_1", 9000)):
            self.assertIsNotNone(self.fc.movimento(
                tipo=tipo, riferimento="RV", soggetto="host:h1", importo_cents=importo,
                valuta="EUR", causale="prova f3", evento_id=evento), "setup: " + tipo)
        riga = self.fc.aggrega_dac7(2026)["h1"]
        self.assertEqual((riga["netto"], riga["commissioni"]), (9000, 1000),
                         "il bonifico tornato e ripagato e' contato due volte nel reddito dell'host")

    def test_DA3_lo_storno_rende_solo_la_commissione_davvero_trattenuta(self):
        self._con_sconto("RS")
        esito = self.fc.storna_prenotazione(riferimento="RS")
        self.assertEqual((esito["storno_commissione"], esito["debito_all_ospite"]), (600, 9400))
        self.assertEqual(self.fc.saldi().get("ricavi_commissioni", 0), 0,
                         "dopo il rimborso totale non deve restare ne' ricavo ne' ammanco")

    def test_storno_entrato_a_meta_giro_lascia_il_debito_com_era(self):
        self._penale(_Registro())
        risposte = iter([False, True])
        self.fc._storno_partito = lambda nota_id: next(risposte)
        self.fc.riscuoti_debiti(host_id="h1", payout=_Registro([("P1", 1000), ("P2", 1000)]))
        debito = self.fc.debiti_host("h1")[0]
        self.assertEqual((debito["stato"], debito["residuo_cents"]), ("aperto", 3000))

    def test_PR312_la_riscossione_interrotta_porta_la_traccia_dell_errore(self):
        # Pezzo 1 della PR #312 (13/11): il giudice ha lasciato vivo exc_info=True -> False sul
        # log RISCOSSIONE INTERROTTA. Si prende LA riga giusta e si pretende una TUPLA: False
        # non e' None (un assertIsNotNone qui sarebbe verde anche col guasto dentro).
        self._penale(_Registro())

        def illeggibile(nota_id):
            raise RuntimeError("database is locked")

        self.fc._storno_partito = illeggibile
        with self.assertLogs("core_auto.financial_controller", level="ERROR") as reg:
            self.fc.riscuoti_debiti(host_id="h1", payout=_Registro([("P1", 1000)]))
        righe = [r for r in reg.records if "segnale_storno_illeggibile" in r.getMessage()]
        self.assertEqual(len(righe), 1, reg.output)
        self.assertIsInstance(righe[0].exc_info, tuple)


class TestLaQuotaRimastaAMeta(unittest.TestCase):
    """Voce 466 (31/12): la macchina si spegne fra il giornale e il bonifico. Registro dei bonifici
    vero; i racconti lunghi stanno in test_debt_status.py, qui una prova per ogni bivio."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.fc = crea_financial_controller(os.path.join(self.dir, "fin.db"))
        self.fc.inizializza_schema()
        self.pd = crea_payout_dashboard(os.path.join(self.dir, "payout.db"))
        self.pd.inizializza_schema()
        self.ora = 1767223800
        self.fc._now = self.pd._now = lambda: self.ora
        self.prese = []

    def addebita(self, **k):
        self.prese.append(k["importo_cents"])
        return {"stato": "riuscito", "pi": "pi_test_1"}

    def _debito(self, rif="R1", cents=3000):
        return self.fc.processa_penale(riferimento=rif, host_id="h1", penale_cents=cents,
                                       valuta="EUR", payout=_Registro())["nota_id"]

    def _bonifico(self, pid):
        self.assertTrue(self.pd.registra_maturato(pid, "h1", 9000, "EUR"))

    def _riscuoti(self):
        return self.fc.riscuoti_debiti(host_id="h1", payout=self.pd)["riscossi_cents"]

    def _carta(self, payout):
        self.fc.riscuoti_da_carta(host_id="h1", provider_carta=self, customer="cus_1",
                                  payment_method="pm_1", payout=payout)

    def _stato(self):
        """(debiti aperti, quanto vale ogni bonifico, addebiti sulla carta)"""
        return ([d["residuo_cents"] for d in self.fc.debiti_host("h1", stato="aperto")],
                {r["prenotazione_id"]: r["minori"] for r in self.pd.elenca("h1")}, self.prese)

    def _a_meta(self):
        nota = self._debito()
        self._bonifico("P1")
        with mock.patch.object(self.pd, "imposta_importo", side_effect=SystemExit("spenta")):
            with self.assertRaises(SystemExit):
                self._riscuoti()
        self.assertEqual((self.fc.compensato_su_payout("P1"), self._stato()),
                         (3000, ([3000], {"P1": 9000}, [])), "PREMESSA")
        return nota

    def _registro(self, fa):
        with self.assertLogs("core_auto.financial_controller", level="WARNING") as reg:
            logging.getLogger("core_auto.financial_controller").warning("segnale della prova")
            fa()
        return reg.records[1:]

    def test_466_dopo_due_minuti_si_storna_e_si_prende_dal_bonifico_dopo(self):
        self._a_meta()
        self.ora += 120
        avvisi = self._registro(self._riscuoti)               # nessun altro bonifico: resta aperto
        self.assertEqual(self._stato(), ([3000], {"P1": 9000}, []))
        self.assertEqual(self.fc.compensato_su_payout("P1"), 0)
        self.assertEqual([r.levelname for r in avvisi], ["WARNING"])
        self.assertEqual(self._registro(self._riscuoti), [], "gia' stornata: non si ripete")
        self._bonifico("P2")
        self.assertEqual(self._riscuoti(), 3000)
        self.assertEqual(self._stato(), ([], {"P1": 9000, "P2": 6000}, []))

    def test_466_stornata_la_quota_il_giro_va_avanti_subito(self):
        self._a_meta()
        self._bonifico("P2")
        self.ora += 120
        self.assertEqual(self._riscuoti(), 3000)
        self.assertEqual(self._stato(), ([], {"P1": 9000, "P2": 6000}, []))

    def test_466_prima_dei_due_minuti_non_si_muove_niente(self):
        nota = self._a_meta()
        self._bonifico("P2")
        self.ora += 119
        for fa in (self._riscuoti, lambda: self._carta(self.pd),
                   lambda: self.assertIsNone(self.fc.processa_penale(
                       riferimento="R2", host_id="h1", penale_cents=500, valuta="EUR",
                       payout=self.pd)),
                   lambda: self.assertIsNone(self.fc.storna_penale(nota_id=nota, payout=self.pd))):
            avvisi = self._registro(fa)
            self.assertEqual(self._stato(), ([3000], {"P1": 9000, "P2": 9000}, []))
            self.assertEqual(len(avvisi), 1, avvisi)
            self.assertIn("compensazione_da_verificare | NOTA: %s | PAYOUT: P1 |" % nota,
                          avvisi[0].getMessage())
            self.assertIsInstance(avvisi[0].exc_info, tuple)

    def test_466_la_quota_a_meta_si_vede_anche_sotto_quelle_di_un_altro_processo(self):
        """Il giro dei 15 minuti e' un secondo processo: ha passato il controllo un attimo prima che
        questa macchina si fermasse, e le sue quote finiscono SOPRA quella a meta'."""
        for rif in ("R8", "R9"):
            self.fc.processa_penale(riferimento=rif, host_id="h2", penale_cents=1000, valuta="EUR",
                                    payout=_Registro())
        self._a_meta()
        self.assertTrue(self.pd.registra_maturato("P9", "h2", 9000, "EUR"))
        self.ora += 600
        with mock.patch.object(self.fc, "ultima_quota_a_posto", return_value=True):
            self.assertEqual(2000, self.fc.riscuoti_debiti(host_id="h2", payout=self.pd)["riscossi_cents"])
        self._bonifico("P2")
        self.assertEqual(self._riscuoti(), 3000, "la quota mai uscita conta come presa: la perdiamo noi")
        self.assertEqual(self._stato(), ([], {"P1": 9000, "P2": 6000}, []))
        self.assertEqual((7000, 2000, 0), (self.pd.info("P9")["minori"], self.fc.compensato_su_payout("P9"),
                                           self.fc.compensato_su_payout("P1")))

    def test_466_se_il_bonifico_non_si_legge_la_quota_non_conta_come_presa(self):
        nota = self._a_meta()
        self.ora += 3600
        vera = self.pd._apri

        class _Occupato:
            def execute(self, sql, *a):
                raise sqlite3.OperationalError("database is locked")

            def close(self):
                pass
        letture = iter([_Occupato()])
        with mock.patch.object(self.pd, "_apri", lambda: next(letture, None) or vera()):
            avvisi = self._registro(self._riscuoti)
        self.assertEqual(self._stato(), ([3000], {"P1": 9000}, []))
        self.assertEqual(len(avvisi), 1, avvisi)
        self.assertIn("compensazione_da_verificare | NOTA: %s | PAYOUT: P1 |" % nota,
                      avvisi[0].getMessage())

    def test_466_una_quota_presa_davvero_resta_contata(self):
        self._debito()
        self._bonifico("P1")
        self.assertEqual(self._riscuoti(), 3000)
        self.ora += 3600
        self._debito("R2", 1000)
        self._bonifico("P2")
        self.assertEqual(self._registro(self._riscuoti)[1:], [])
        self.assertEqual(self.fc.compensato_su_payout("P1"), 4000)
        self.assertEqual(self._stato(), ([], {"P1": 5000, "P2": 9000}, []))

    def test_466_la_carta_prende_solo_quello_che_manca_anche_senza_registro_dei_bonifici(self):
        self._debito()
        self._bonifico("P1")
        with mock.patch.object(self.fc, "_debito_scrivi", side_effect=SystemExit("spenta")):
            with self.assertRaises(SystemExit):
                self._riscuoti()
        self.assertEqual(self._stato(), ([3000], {"P1": 6000}, []), "PREMESSA")
        self._debito("R2", 700)
        self._carta(None)
        self.assertEqual(self._stato(), ([], {"P1": 6000}, [700]))

    def test_466_se_la_nota_non_si_legge_non_si_prende_niente(self):
        nota = self._debito()
        self._bonifico("P1")
        for fa in (self._riscuoti, lambda: self._carta(self.pd)):
            with mock.patch.object(self.fc, "nota", side_effect=RuntimeError("database is locked")):
                avvisi = self._registro(fa)
            self.assertEqual(self._stato(), ([3000], {"P1": 9000}, []))
            self.assertEqual(len(avvisi), 1, avvisi)
            self.assertIn("NOTA: %s | codice: debito_da_rileggere" % nota, avvisi[0].getMessage())
            self.assertIsInstance(avvisi[0].exc_info, tuple)
        self.assertEqual(self._riscuoti(), 3000)

    def test_466_chi_paga_sa_se_il_debito_non_si_e_potuto_guardare(self):
        """Chi manda il bonifico deve distinguere «niente da prendere» da «non lo so»: col secondo
        aspetta, o l'host che ci deve dei soldi parte pagato intero."""
        rotto = RuntimeError("database is locked")

        def ferme():
            return self.fc.riscuoti_debiti(host_id="h1", payout=self.pd).get("ferme", False)
        self._bonifico("P1")
        self.assertIs(ferme(), False, "nessun debito: non c'e' niente da aspettare")
        self._debito(cents=9500)
        for archivio, nome, guasto in (
                (self.fc, "debiti_host", dict(side_effect=rotto)),
                (self.fc, "ultima_quota_a_posto", dict(return_value=False)),
                (self.fc, "nota", dict(side_effect=rotto)),
                (self.pd, "elenca", dict(side_effect=rotto)),
                (self.fc, "_storno_partito", dict(side_effect=rotto)),
                (self.fc, "registra", dict(return_value=None))):
            with self.subTest(guasto=nome):
                with mock.patch.object(archivio, nome, **guasto):
                    self.assertIs(ferme(), True)
                self.assertEqual(self._stato(), ([9500], {"P1": 9000}, []))
        self.assertIs(ferme(), False)
        self.assertEqual(self._stato(), ([500], {}, []))
        self.assertIs(ferme(), False, "il debito resta aperto, ma si sa: non si aspetta")

    def _due_sullo_stesso_bonifico(self, prima, seconda, vale, muore, penale=False):
        """Due processi leggono lo stesso bonifico e ci scrivono due quote. Il primo (nota 1: un
        debito, o una penale appena nata) muore dopo il giornale, oppure e' solo piu' lento e
        arriva al bonifico per secondo."""
        n1 = None if penale else self._debito("R1", prima)
        self.assertTrue(self.pd.registra_maturato("P1", "h1", vale, "EUR"))
        veri = {n: getattr(self.pd, n) for n in ("imposta_importo", "rimuovi")}
        n2 = []

        def intanto(quale, *a, **k):
            with contextlib.ExitStack() as pila:
                for n, vera in veri.items():
                    pila.enter_context(mock.patch.object(self.pd, n, vera))
                pila.enter_context(mock.patch.object(self.fc, "ultima_quota_a_posto",
                                                     return_value=True))
                n2.append(self.fc.processa_penale(
                    riferimento="R2", host_id="h1", penale_cents=seconda, valuta="EUR",
                    payout=self.pd)["nota_id"])
            if muore:
                raise SystemExit("spenta")
            return veri[quale](*a, **k)
        with mock.patch.object(self.pd, "imposta_importo", lambda *a, **k: intanto("imposta_importo", *a, **k)), \
                mock.patch.object(self.pd, "rimuovi", lambda *a, **k: intanto("rimuovi", *a, **k)):
            try:
                if penale:
                    n1 = self.fc.processa_penale(
                        riferimento="R1", host_id="h1", penale_cents=prima, valuta="EUR",
                        payout=self.pd)["nota_id"]
                else:
                    self._riscuoti()
            except SystemExit:
                self.assertTrue(muore)
        return n1, n2[0]

    def _resta_la_seconda(self, n1, n2, prima, seconda, vale):
        """La prima quota non e' uscita: stornata, il suo debito e' aperto e lo paga il bonifico
        dopo. La seconda resta presa, e i conti dell'host tornano."""
        self.assertEqual((self.pd.info("P1") or {"minori": 0})["minori"], vale - seconda)
        self.assertEqual(self.fc.compensato_su_payout("P1"), seconda)
        self.assertEqual({d["debito_id"]: d["residuo_cents"] for d in
                          self.fc.debiti_host("h1", stato="aperto")}, {n1: prima})
        self.assertEqual((self.fc.nota(n1)["stato"], self.fc.nota(n2)["stato"]),
                         ("emessa", "saldata"))
        self.assertEqual(self._registro(lambda: self.fc.ultima_quota_a_posto(self.pd)), [])
        self._bonifico("P2")
        self.assertEqual(self._riscuoti(), prima)
        self.assertEqual((self.pd.info("P2")["minori"], self.fc.nota(n1)["stato"]),
                         (9000 - prima, "saldata"))

    CASI = ((3000, 2000, 9000), (3000, 3000, 9000), (2000, 2000, 2000), (2000, 1500, 2000))

    def test_466_due_processi_e_chi_arriva_secondo_non_cancella_la_quota_dell_altro(self):
        """Il bonifico si riscrive intero: il piu' lento, che aveva letto la cifra vecchia, non
        scrive e annulla subito la sua quota. Prima la scriveva sopra e ne perdevamo una."""
        for penale in (False, True):
            for prima, seconda, vale in self.CASI:
                with self.subTest(penale=penale, prima=prima, seconda=seconda, vale=vale):
                    self.setUp()
                    n1, n2 = self._due_sullo_stesso_bonifico(prima, seconda, vale, False, penale)
                    self._resta_la_seconda(n1, n2, prima, seconda, vale)

    def test_466_due_quote_dalla_stessa_cifra_e_chi_scriveva_la_prima_si_e_spento(self):
        for i, (prima, seconda, vale) in enumerate(self.CASI):
            with self.subTest(prima=prima, seconda=seconda, vale=vale):
                if i:
                    self.setUp()
                n1, n2 = self._due_sullo_stesso_bonifico(prima, seconda, vale, True)
                self.assertEqual(self.fc.compensato_su_payout("P1"), prima + seconda, "PREMESSA")
                self.ora += 119
                self.assertIs(self.fc.ultima_quota_a_posto(self.pd), False)
                self.assertEqual(self.fc.compensato_su_payout("P1"), prima + seconda)
                self.ora += 1
                avvisi = self._registro(lambda: self.fc.ultima_quota_a_posto(self.pd))
                self.assertEqual([r.levelname for r in avvisi], ["WARNING"])
                self.assertIn("NOTA: %s | PAYOUT: P1" % n1, avvisi[0].getMessage())
                self._resta_la_seconda(n1, n2, prima, seconda, vale)

    def _quota(self, debito, coda):
        """Solo la riga del giornale: chi la scriveva si e' fermato li'."""
        self.assertIsNotNone(self.fc.registra(
            evento_id="offset:%s:P1" % debito["debito_id"], tipo="penale_offset",
            riferimento=debito["riferimento"], soggetto="host:h1",
            conto_dare="debiti_vs_host_payout", conto_avere="crediti_vs_host",
            importo_cents=debito["residuo_cents"], valuta="EUR", emittente="sistema",
            causale="riscossione debito su payout P1" + coda))

    def test_466_si_spengono_tutti_e_due_e_resta_la_quota_che_spiega_il_bonifico(self):
        """Va via la corrente: nessuno dei due ha scritto il debito. E' uscita la quota che, tolta
        dalla cifra di partenza, da' quanto vale il bonifico adesso."""
        for i, uscita in enumerate((2000, 3000)):
            with self.subTest(uscita=uscita):
                if i:
                    self.setUp()
                self._debito("R1", 3000)
                n2 = self._debito("R2", 2000)
                self._bonifico("P1")
                prima = self.pd.elenca("h1")[0]
                for d in self.fc.debiti_host("h1"):
                    self._quota(d, self.fc._com_era(prima))
                self.assertTrue(self.pd.imposta_importo("P1", 9000 - uscita))
                self.ora += 120
                self.assertIs(self.fc.ultima_quota_a_posto(self.pd), True)
                self.assertEqual(self.fc.compensato_su_payout("P1"), uscita)
                self._bonifico("P2")
                self.assertEqual(self._riscuoti(), 5000 - uscita)
                self.assertEqual(self._stato(), ([], {"P1": 9000 - uscita, "P2": 4000 + uscita}, []))
                self.assertEqual(self.fc.nota(n2)["stato"], "saldata")

    def test_466_una_quota_gia_nel_debito_e_uscita_anche_se_il_bonifico_risale(self):
        """Il bonifico torna per caso alla cifra di prima (un accredito uguale alla quota): il
        debito si scrive per ultimo e la conta gia', quindi non si annulla."""
        self._debito()
        self._bonifico("P1")
        self.assertEqual(self._riscuoti(), 3000)
        self.assertTrue(self.pd.imposta_importo("P1", 9000))
        for passa in (5, 3600):
            self.ora += passa
            self.assertEqual(self._registro(lambda: self.fc.ultima_quota_a_posto(self.pd)), [])
            self.assertEqual(self.fc.compensato_su_payout("P1"), 3000)

    def test_466_una_riga_di_prima_della_466_non_si_giudica(self):
        """In produzione ci sono quote che non dicono quanto valeva il bonifico."""
        self._debito()
        self._bonifico("P1")
        self._quota(self.fc.debiti_host("h1")[0], "")
        self.ora += 3600
        self.assertEqual(self._registro(lambda: self.fc.ultima_quota_a_posto(self.pd)), [])
        self.assertEqual(self.fc.compensato_su_payout("P1"), 3000)


if __name__ == "__main__":
    unittest.main()
