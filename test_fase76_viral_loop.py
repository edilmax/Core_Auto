"""
Test Fase 76 - Viral Loop Engine.

Copre: codice idempotente, registrazione referee (crediti a entrambi), anti-frode
(auto-referral, dedup referee, firma falsificata, codice inesistente), credito
disponibile, uso credito (riduzione del dovuto, non-cashabile, mai sotto zero/oltre
dovuto, FIFO scadenza, crediti scaduti esclusi), robustezza, stress concorrente.
"""
import os
import shutil
import tempfile
import threading
import unittest

from fase76_viral_loop import ViralLoopEngine, crea_viral_loop

SEG = b"0123456789abcdef0123456789abcdef"
GIORNO = 86400


def _eng(clock=None):
    return crea_viral_loop(":memory:", SEG, credito_referente_cents=5000,
                           credito_referee_cents=2000, orologio=clock)


class TestCodice(unittest.TestCase):
    def test_idempotente(self):
        e = _eng()
        c1 = e.genera_codice("host1")
        c2 = e.genera_codice("host1")
        self.assertEqual(c1, c2)

    def test_tipi_distinti(self):
        e = _eng()
        self.assertNotEqual(e.genera_codice("u1", tipo="host"),
                            e.genera_codice("u1", tipo="guest"))

    def test_input_invalido(self):
        e = _eng()
        self.assertIsNone(e.genera_codice(""))
        self.assertIsNone(e.genera_codice("u1", tipo="alieno"))


class TestReferral(unittest.TestCase):
    def test_crediti_a_entrambi(self):
        e = _eng()
        cod = e.genera_codice("host1")
        r = e.registra_referee(cod, "host2")
        self.assertTrue(r.ok)
        self.assertEqual(r.credito_referente_cents, 5000)
        self.assertEqual(r.credito_referee_cents, 2000)
        self.assertEqual(e.credito_disponibile("host1"), 5000)
        self.assertEqual(e.credito_disponibile("host2"), 2000)

    def test_auto_referral_rifiutato(self):
        e = _eng()
        cod = e.genera_codice("host1")
        r = e.registra_referee(cod, "host1")
        self.assertFalse(r.ok)
        self.assertEqual(r.motivo, "auto_referral")

    def test_dedup_referee(self):
        e = _eng()
        cod = e.genera_codice("host1")
        e.registra_referee(cod, "host2")
        r = e.registra_referee(cod, "host2")        # stesso referee, di nuovo
        self.assertFalse(r.ok)
        self.assertEqual(r.motivo, "gia_referito")
        self.assertEqual(e.credito_disponibile("host2"), 2000)   # non raddoppia

    def test_firma_falsificata(self):
        e = _eng()
        r = e.registra_referee("codice.inventato", "host2")
        self.assertFalse(r.ok)
        self.assertEqual(r.motivo, "firma_invalida")

    def test_codice_firmato_ma_non_registrato(self):
        e = _eng()
        # codice con firma valida ma mai salvato nel registro
        altro = ViralLoopEngine.__new__(ViralLoopEngine)  # non serve; usiamo la firma
        cod_valido_non_salvato = e._firma.codifica({"ref": "fantasma", "tipo": "host",
                                                    "n": "abc"})
        r = e.registra_referee(cod_valido_non_salvato, "host2")
        self.assertFalse(r.ok)
        self.assertEqual(r.motivo, "codice_inesistente")

    def test_referente_accumula_da_piu_referee(self):
        e = _eng()
        cod = e.genera_codice("host1")
        e.registra_referee(cod, "a")
        e.registra_referee(cod, "b")
        self.assertEqual(e.credito_disponibile("host1"), 10000)   # 5000 x2


class TestUsoCredito(unittest.TestCase):
    def test_riduce_dovuto(self):
        e = _eng()
        cod = e.genera_codice("host1")
        e.registra_referee(cod, "host2")            # host1 ha 5000
        r = e.usa_credito("host1", 8000)
        self.assertEqual(r["scontato_cents"], 5000)
        self.assertEqual(r["da_pagare_cents"], 3000)
        self.assertEqual(e.credito_disponibile("host1"), 0)

    def test_non_oltre_il_dovuto(self):
        e = _eng()
        cod = e.genera_codice("host1")
        e.registra_referee(cod, "host2")            # 5000
        r = e.usa_credito("host1", 2000)            # dovuto < credito
        self.assertEqual(r["scontato_cents"], 2000)
        self.assertEqual(r["da_pagare_cents"], 0)
        self.assertEqual(e.credito_disponibile("host1"), 3000)   # residuo resta

    def test_non_cashabile_nessun_payout(self):
        # non esiste alcun metodo per ritirare: solo usa_credito riduce un dovuto
        e = _eng()
        self.assertFalse(hasattr(e, "ritira_credito"))
        self.assertFalse(hasattr(e, "payout"))

    def test_credito_scaduto_escluso(self):
        t = {"v": 1000}
        e = _eng(clock=lambda: t["v"])
        cod = e.genera_codice("host1")
        e.registra_referee(cod, "host2")            # scadenza = 1000 + 365g
        t["v"] = 1000 + 366 * GIORNO
        self.assertEqual(e.credito_disponibile("host1"), 0)
        self.assertEqual(e.usa_credito("host1", 5000)["scontato_cents"], 0)

    def test_dovuto_invalido(self):
        e = _eng()
        self.assertEqual(e.usa_credito("host1", 0)["scontato_cents"], 0)
        self.assertEqual(e.usa_credito("host1", -5)["scontato_cents"], 0)


class TestRendiCredito(unittest.TestCase):
    """Revisione 9/11 (DA3 a): il credito consumato su una prenotazione rimborsata tutta
    torna all'host. Il 10/11 i due giudici esterni della mutazione (Cosmic Ray, Mutatest)
    lo trovavano scoperto: nessuna prova lo chiamava direttamente."""

    def test_rende_il_credito_e_si_puo_riusare(self):
        e = _eng()
        self.assertIs(e.rendi_credito("host1", 1500, "rimborso:R1"), True)
        self.assertEqual(e.credito_disponibile("host1"), 1500)
        self.assertEqual(e.usa_credito("host1", 4000)["scontato_cents"], 1500)

    def test_una_volta_sola_per_motivo(self):
        e = _eng()
        self.assertIs(e.rendi_credito("host1", 1500, "rimborso:R1"), True)
        self.assertIs(e.rendi_credito("host1", 1500, "rimborso:R1"), False,
                      "un ritentativo ha reso il credito due volte")
        self.assertEqual(e.credito_disponibile("host1"), 1500)
        self.assertIs(e.rendi_credito("host1", 700, "rimborso:R2"), True)
        self.assertEqual(e.credito_disponibile("host1"), 2200)

    def test_importo_non_positivo_rifiutato_e_niente_scritto(self):
        e = _eng()
        for cattivo in (0, -1, True, 1.5, "100", None):
            self.assertIs(e.rendi_credito("host1", cattivo, "rimborso:X"), False, cattivo)
        self.assertEqual(e.credito_disponibile("host1"), 0)
        # il confine: un centesimo vale, e il motivo non era stato consumato dai rifiuti
        self.assertIs(e.rendi_credito("host1", 1, "rimborso:X"), True)
        self.assertEqual(e.credito_disponibile("host1"), 1)

    def test_il_credito_reso_scade_come_gli_altri(self):
        t = {"v": 1000}
        e = _eng(clock=lambda: t["v"])
        e.rendi_credito("host1", 1500, "rimborso:R1")
        t["v"] = 1000 + 364 * GIORNO
        self.assertEqual(e.credito_disponibile("host1"), 1500)
        t["v"] = 1000 + 366 * GIORNO
        self.assertEqual(e.credito_disponibile("host1"), 0)

    def test_un_guasto_a_meta_non_lascia_mezza_scrittura(self):
        e = _eng()

        def guasto(*a, **k):
            raise RuntimeError("disco pieno")
        vero = e._accredita
        e._accredita = guasto
        with self.assertRaises(RuntimeError):
            e.rendi_credito("host1", 1500, "rimborso:R1")
        e._accredita = vero
        self.assertEqual(e.credito_disponibile("host1"), 0)
        self.assertIs(e.rendi_credito("host1", 1500, "rimborso:R1"), True,
                      "il guasto ha bruciato il motivo: il credito non torna piu'")


class TestIlBenvenutoSiSpendeQuandoDiceChiLoDa(unittest.TestCase):
    """Voce 317: il credito di benvenuto dell'invitato e' suo dall'iscrizione, ma si spende solo
    da quando dice `benvenuto_dal` (per noi: finiti i primi mesi di lancio), e vale un anno da
    quel giorno. Gli altri crediti restano com'erano."""

    def setUp(self):
        self.t, self.dal = {"v": 1000}, {"host2": None}
        self.e = crea_viral_loop(":memory:", SEG, credito_referente_cents=0,
                                 credito_referee_cents=2000, orologio=lambda: self.t["v"],
                                 benvenuto_dal=self.dal.get)
        self.assertTrue(self.e.registra_referee(self.e.genera_codice("host1"), "host2").ok)

    def test_senza_una_data_non_si_spende_e_non_si_perde(self):
        self.assertEqual(self.e.credito_disponibile("host2"), 0)
        self.assertEqual(self.e.usa_credito("host2", 5000),
                         {"scontato_cents": 0, "da_pagare_cents": 5000})
        self.assertEqual(self.e.benvenuto_in_attesa("host2"), (2000, None))
        self.assertEqual(self.e.benvenuto_in_attesa("host1"), (0, None), "chi invita non ha benvenuto")

    def test_si_apre_nell_istante_detto_e_vale_un_anno_da_li(self):
        dal = self.dal["host2"] = 1000 + 400 * GIORNO      # oltre un anno dopo l'iscrizione
        self.t["v"] = dal - 1
        self.assertEqual((self.e.credito_disponibile("host2"), self.e.benvenuto_in_attesa("host2")),
                         (0, (2000, dal)))
        self.assertEqual(self.e.usa_credito("host2", 500)["scontato_cents"], 0)
        self.t["v"] = dal
        self.assertEqual((self.e.credito_disponibile("host2"), self.e.benvenuto_in_attesa("host2")),
                         (2000, (0, dal)))
        self.assertEqual(self.e.usa_credito("host2", 500)["scontato_cents"], 500)
        self.t["v"] = dal + 365 * GIORNO - 1
        self.assertEqual(self.e.credito_disponibile("host2"), 1500)
        self.t["v"] = dal + 365 * GIORNO
        self.assertEqual((self.e.credito_disponibile("host2"), self.e.benvenuto_in_attesa("host2")),
                         (0, (0, dal)))
        self.assertEqual(self.e.usa_credito("host2", 500)["scontato_cents"], 0)

    def test_gli_altri_crediti_non_aspettano_il_benvenuto(self):
        self.e.rendi_credito("host2", 700, "reso:R1")
        self.assertEqual(self.e.credito_disponibile("host2"), 700)
        self.assertEqual(self.e.usa_credito("host2", 5000)["scontato_cents"], 700)
        self.assertEqual(self.e.benvenuto_in_attesa("host2"), (2000, None), "benvenuto toccato")

    def test_se_la_data_non_si_legge_grida_e_non_consuma(self):
        def rotto(_utente):
            raise RuntimeError("archivio degli host rotto")
        self.e._benvenuto_dal = rotto
        for chiama in (lambda: self.e.credito_disponibile("host2"),
                       lambda: self.e.usa_credito("host2", 500),
                       lambda: self.e.benvenuto_in_attesa("host2")):
            with self.assertRaises(RuntimeError):
                chiama()
        self.e._benvenuto_dal = self.dal.get
        self.assertEqual(self.e.benvenuto_in_attesa("host2"), (2000, None))


class TestGliInvitatiSenzaPremio(unittest.TestCase):
    """Voce 317: il giro a orario chiede chi e' arrivato da un invito e non ha ancora fatto
    premiare chi l'ha portato. Chi e' gia' premiato esce dall'elenco."""

    def test_elenco_e_uscita_dopo_il_premio(self):
        e = _eng()
        self.assertEqual(e.invitati_senza_premio(), [])
        cod, ospite = e.genera_codice("host1"), e.genera_codice("u1", tipo="guest")
        for nuovo in ("host2", "host3"):
            self.assertTrue(e.registra_referee(cod, nuovo).ok)
        self.assertTrue(e.registra_referee(ospite, "u2").ok)
        self.assertEqual(e.invitati_senza_premio(), ["host2", "host3"], "solo gli host")
        self.assertTrue(e.qualifica_referee("host2", premio_cents=4000)["ok"])
        self.assertEqual(e.invitati_senza_premio(), ["host3"])


class TestRobustezza(unittest.TestCase):
    def test_mai_solleva(self):
        e = _eng()
        for bad in (None, 123, ""):
            try:
                e.genera_codice(bad)
                e.registra_referee(bad, bad)
                e.credito_disponibile(bad)
                e.usa_credito(bad, bad)
            except Exception as ex:  # pragma: no cover
                self.fail(f"sollevato su {bad!r}: {ex}")


class TestRendiCreditoPR315(unittest.TestCase):
    """PR #315 (pezzo 3), job `caselle` del 14/11 su bb014a7: `rendi_credito` (il credito
    referral che torna all'host su un rimborso totale) aveva le prove solo in file che il
    giudice non accende. Il valore di ritorno dice al chiamante se ha accreditato ADESSO.
    ⛔ Si chiamava `TestRendiCredito` come la classe del pezzo 4 qui sopra: unendo i due
    pezzi la seconda NASCONDEVA la prima e le sue 5 prove non giravano piu', con la suite
    verde (lo ha visto solo ruff F811 nel job `qualita`, 14/11)."""

    def test_PR315_rende_una_volta_sola_e_lo_dice(self):
        e = _eng()
        self.assertIs(e.rendi_credito("host1", 700, "reso:R1"), True)
        self.assertEqual(e.credito_disponibile("host1"), 700)
        self.assertIs(e.rendi_credito("host1", 700, "reso:R1"), False, "un retry non raddoppia")
        self.assertEqual(e.credito_disponibile("host1"), 700)
        self.assertIs(e.rendi_credito("host1", 300, "reso:R2"), True, "un altro motivo si rende")
        self.assertEqual(e.credito_disponibile("host1"), 1000)

    def test_PR315_un_importo_non_valido_non_rende_niente(self):
        e = _eng()
        for cattivo in (0, -5, True, 2.5, "700", None):
            with self.subTest(importo=cattivo):
                self.assertIs(e.rendi_credito("host1", cattivo, "reso:%r" % (cattivo,)), False)
        self.assertEqual(e.credito_disponibile("host1"), 0)


class TestStress(unittest.TestCase):
    def test_referee_concorrenti_10x(self):
        for rip in range(10):
            d = tempfile.mkdtemp()
            try:
                e = crea_viral_loop(os.path.join(d, f"v{rip}.db"), SEG,
                                    credito_referente_cents=5000)
                cod = e.genera_codice("host1")
                ok = []
                lock = threading.Lock()

                def reg(i):
                    r = e.registra_referee(cod, "ref%d" % i)
                    with lock:
                        ok.append(r.ok)

                th = [threading.Thread(target=reg, args=(i,)) for i in range(15)]
                for t in th:
                    t.start()
                for t in th:
                    t.join()
                self.assertEqual(sum(1 for x in ok if x), 15)
                self.assertEqual(e.credito_disponibile("host1"), 15 * 5000)
            finally:
                shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
