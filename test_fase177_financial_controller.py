"""Test dedicato di fase177: il primo occhio del Giudice sulle righe dello storno della penale."""
import os
import shutil
import tempfile
import unittest

from fase177_financial_controller import crea_financial_controller


class _Registro:
    """Registro dei bonifici finto: righe in memoria, e restituzione che riesce o no a comando."""

    def __init__(self, righe=(), restituisce=True):
        self.righe = {pid: minori for pid, minori in righe}
        self.restituisce = restituisce

    def elenca(self, host_id, stato=None, valuta=None):
        return [{"prenotazione_id": p, "minori": m} for p, m in self.righe.items()]

    def imposta_importo(self, pid, minori, solo_se_stato=None):
        self.righe[pid] = minori
        return True

    def rimuovi(self, pid, solo_se_stato=None):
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


if __name__ == "__main__":
    unittest.main()
