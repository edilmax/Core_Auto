"""Le condizioni degli importi (`collaudi/contratti_crosshair.py`) con un SECONDO giudice, e le
guardie dell'esame CrossHair.

1. Hypothesis (generatore casuale che restringe i controesempi) chiama gli STESSI contratti sullo
   stesso dominio: CrossHair ragiona sui percorsi del codice, Hypothesis prova migliaia di valori
   veri; uno trova cio' che l'altro non vede (regola degli attrezzi, 19/11).
2. L'esame non puo' barare (D18): un contratto non esaminato, un controesempio o un'autoprova che
   non trova l'errore messo apposta lo rendono ROSSO o FERMO.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

from hypothesis import HealthCheck, given, settings, strategies as st

QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(QUI, "collaudi"))


def _carica(nome):
    spec = importlib.util.spec_from_file_location(nome, os.path.join(QUI, "collaudi", nome + ".py"))
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome] = modulo        # l'esame fa `import contratti_crosshair`: lo stesso modulo
    spec.loader.exec_module(modulo)
    return modulo


C = _carica("contratti_crosshair")
E = _carica("esame_crosshair")
IMPORTO = st.integers(0, C.TETTO_CENTS)
BPS = st.integers(0, 10000)
POL = st.integers(0, len(C.POLITICHE) - 1)
MOLTI = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])


class TestLeCondizioniDegliImportiConHypothesis(unittest.TestCase):
    """Ogni contratto ha qui il suo giro: un contratto nuovo senza giro fa rosso il primo test."""

    def test_ogni_contratto_ha_il_suo_giro_qui(self):
        giri = {n[len("test_"):] for n in dir(self) if n.startswith("test_contratto_")}
        self.assertEqual(set(E.contratti_dichiarati().values()), giri)

    @MOLTI
    @given(IMPORTO, BPS)
    def test_contratto_commissione(self, p, b):
        C.contratto_commissione(p, b)

    @MOLTI
    @given(IMPORTO, BPS)
    def test_contratto_commissione_arrotondata(self, p, b):
        C.contratto_commissione_arrotondata(p, b)

    @MOLTI
    @given(IMPORTO, BPS, BPS)
    def test_contratto_ripartizione(self, p, h, g):
        C.contratto_ripartizione(p, h, g)

    @MOLTI
    @given(IMPORTO, st.integers(1, 20))
    def test_contratto_divisione_fra_ospiti(self, t, n):
        C.contratto_divisione_fra_ospiti(t, n)

    @MOLTI
    @given(IMPORTO, st.integers(-30, 1000), IMPORTO, POL, st.booleans())
    def test_contratto_rimborso(self, p, g, pul, q, rip):
        C.contratto_rimborso(p, g, pul, q, rip)

    @MOLTI
    @given(IMPORTO, st.integers(-30, 1000), st.integers(0, 1000), POL)
    def test_contratto_rimborso_piu_presto_non_rende_meno(self, p, g, prima, q):
        C.contratto_rimborso_piu_presto_non_rende_meno(p, g, prima, q)

    @MOLTI
    @given(st.integers(1, 10 ** 8), BPS, st.integers(0, 1000), st.integers(0, 1000))
    def test_contratto_preventivo_online(self, n, c, psp, f):
        C.contratto_preventivo_online(n, c, psp, f)

    @MOLTI
    @given(st.integers(0, 10 ** 8), st.integers(1, 60), st.data(), st.integers(0, 1000), st.booleans())
    def test_contratto_paga_in_struttura(self, p, notti, dati, psp, estera):
        C.contratto_paga_in_struttura(p, notti, dati.draw(st.integers(0, p)), psp, estera)


class TestLEsameCrossHairNonPuoBarare(unittest.TestCase):
    DICH = {10: "contratto_a", 20: "contratto_b"}

    def test_tutti_esaminati_e_senza_errori_e_verde(self):
        rap = {10: ("info", "Confirmed over all paths."), 20: ("info", "Not confirmed.")}
        verde, motivi, conf, non_conf = E.giudica(self.DICH, rap, 0)
        self.assertTrue(verde, motivi)
        self.assertEqual((conf, non_conf), (["contratto_a"], ["contratto_b"]))

    def test_un_contratto_non_esaminato_e_rosso(self):
        verde, motivi, _, _ = E.giudica(self.DICH, {10: ("info", "Confirmed over all paths.")}, 0)
        self.assertFalse(verde)
        self.assertIn("contratto_b: CrossHair non lo ha esaminato", motivi)

    def test_un_controesempio_e_rosso(self):
        rap = {10: ("info", "Confirmed over all paths."),
               20: ("error", "AssertionError:  when calling contratto_b(0, 1)")}
        verde, motivi, _, _ = E.giudica(self.DICH, rap, 1)
        self.assertFalse(verde)
        self.assertTrue(any("contratto_b(0, 1)" in m for m in motivi), motivi)

    def test_il_controesempio_sulla_riga_della_condizione_va_al_suo_contratto(self):
        # visto il 16/12 col guasto vero in fase65: CrossHair scrive la riga dell'assert (71),
        # non quella del def (65)
        rap = {10: ("info", "Confirmed over all paths."),
               26: ("error", "AssertionError:  when calling contratto_b(0, 1)")}
        verde, motivi, conf, _ = E.giudica(self.DICH, rap, 1)
        self.assertFalse(verde)
        self.assertEqual(motivi, ["contratto_b: AssertionError:  when calling contratto_b(0, 1)"])
        self.assertEqual(conf, ["contratto_a"])

    def test_un_errore_prima_di_ogni_contratto_resta_rosso(self):
        verde, motivi, _, _ = E.giudica({10: "contratto_a"}, {3: ("error", "ImportError: x"),
                                                             10: ("info", "Not confirmed.")}, 1)
        self.assertFalse(verde)
        self.assertEqual(motivi, ["riga 3: ImportError: x"])

    def test_un_rapporto_vuoto_con_uscita_sbagliata_e_rosso(self):
        verde, _, _, _ = E.giudica({}, {}, 2)
        self.assertFalse(verde)

    def test_il_rapporto_si_legge_coi_percorsi_di_windows(self):
        p = r"C:\x\collaudi\contratti_crosshair.py"
        rap = E.leggi_rapporto([p + ":33: info: Confirmed over all paths.",
                                p + ":43: error: AssertionError:  when calling f(0)",
                                r"C:\x\altro.py:5: error: NameError"], p)
        self.assertEqual(rap, {33: ("info", "Confirmed over all paths."),
                               43: ("error", "AssertionError:  when calling f(0)")})

    def test_se_l_autoprova_non_trova_l_errore_l_esame_si_ferma(self):
        with mock.patch.object(E, "autoprova", return_value=(False, "nessun controesempio")), \
                mock.patch.object(E, "crosshair_cmd", return_value="crosshair"), \
                mock.patch.object(E, "ambiente_crosshair", return_value=(E.VERSIONE_PROVATA, (3, 11))):
            ok, pre = E.precondizioni()
        self.assertFalse(ok)
        self.assertIn("AUTOPROVA: CrossHair trova l'errore messo apposta", [n for n, _, _ in pre])

    def test_crosshair_su_python_3_9_ferma_l_esame_prima_dell_autoprova(self):
        # misurato il 16/12 nel job `caselle`: su 3.9 CrossHair 0.0.118 non parte nemmeno
        with mock.patch.object(E, "autoprova") as autoprova, \
                mock.patch.object(E, "crosshair_cmd", return_value="crosshair"), \
                mock.patch.object(E, "ambiente_crosshair", return_value=(E.VERSIONE_PROVATA, (3, 9))):
            ok, pre = E.precondizioni()
        self.assertFalse(ok)
        esiti = {n: o for n, o, _ in pre}
        self.assertFalse([o for n, o in esiti.items() if n.startswith("il Python di CrossHair")][0])
        autoprova.assert_not_called()

    def test_senza_il_python_di_crosshair_non_c_e_versione(self):
        self.assertEqual(E.ambiente_crosshair(os.path.join(E.QUI, "non_esiste", "crosshair")), (None, None))
        with mock.patch.object(E, "precondizioni", return_value=(False, [])), \
                mock.patch.object(E, "lancia") as lancia:
            self.assertEqual(E.main(["--scrivi"]), 2)
        lancia.assert_not_called()

    def test_l_autoprova_ha_una_condizione_falsa_per_ognuna_delle_tre_famiglie(self):
        righe = [r for r in E.AUTOPROVA.splitlines() if E.MARCA_AUTOPROVA in r]
        self.assertEqual(len(righe), 3, righe)
        for nome in ("commissione_cents(", "fase59_quota(", "calcola("):
            self.assertIn(nome, E.AUTOPROVA)
        # le tre condizioni sono davvero false su un ingresso del loro dominio
        self.assertEqual(C.commissione_cents(0, 10000), 0)                      # non e' < 0
        q = C.fase59_quota(10000, 0, 0, 25).corpo                               # host <= prezzo
        self.assertLessEqual(q["netto_host_cents"], q["prezzo_netto_cents"])
        self.assertGreaterEqual(C.calcola(10 ** 8, 1, 10 ** 7)["gateway_cents"], 20000)

    def test_su_una_riga_un_info_non_copre_un_errore(self):
        p = r"C:\x\contratti_crosshair.py"
        rap = E.leggi_rapporto([p + ":7: error: AssertionError: x", p + ":7: info: Not confirmed."], p)
        self.assertEqual(rap, {7: ("error", "AssertionError: x")})

    def test_un_guasto_fuori_formato_e_rosso(self):
        guasti = E.righe_di_guasto(["Traceback (most recent call last):", "  qualcosa", "",
                                    r"C:\x\c.py:3: info: Not confirmed."])
        self.assertEqual(guasti, ["Traceback (most recent call last):"])
        verde, motivi, _, _ = E.giudica({3: "contratto_a"}, {3: ("info", "Not confirmed.")}, 0, guasti)
        self.assertFalse(verde)

    def test_i_contratti_veri_non_sono_nascosti_e_un_contratto_nascosto_si_vede(self):
        self.assertEqual(E.contratti_nascosti(), [])
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "c.py")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("def contratto_a(x: int) -> int:\n    assert x > 0\n    return x\n\n"
                         "if True:\n    def contratto_b(x: int) -> int:\n        return x\n\n"
                         "async def contratto_c(x: int) -> int:\n    return x\n")
            self.assertEqual(E.contratti_nascosti(f), ["contratto_b", "contratto_c"])

    def test_i_contratti_entrano_nei_rami_che_guardano(self):
        esiti = E.rami_raggiunti()
        self.assertEqual(len(esiti), 3)
        for nome, ok, dettaglio in esiti:
            self.assertTrue(ok, "%s: %s" % (nome, dettaglio))

    def test_IL_PASSO_IN_CI_BLOCCA_E_OGNI_MODO_DI_SPEGNERLO_SI_VEDE(self):
        with open(E.CI_YML, encoding="utf-8") as f:
            ci = f.read()
        ok, dettaglio = E.passo_ci_bloccante(ci)
        self.assertTrue(ok, dettaglio)
        passo = "run: python collaudi/esame_crosshair.py\n"
        nome = "      - name: CrossHair sulle condizioni degli importi (BLOCCA)\n"
        pin = "crosshair-tool==" + E.VERSIONE_PROVATA
        self.assertIn(passo, ci)
        self.assertIn(nome, ci)
        spenti = {
            "|| true": ci.replace(passo, "run: python collaudi/esame_crosshair.py || true\n"),
            "continue-on-error": ci.replace(nome, nome + "        continue-on-error: true\n"),
            "if sul passo": ci.replace(nome, nome + "        if: false\n"),
            "if sul job": ci.replace("  qualita:\n", "  qualita:\n    if: false\n", 1),
            "fuori dal gate": ci.replace("      - caselle\n      - qualita\n", "      - caselle\n"),
            "passo tolto": ci.replace(passo, "run: echo niente\n"),
            "; true": ci.replace(passo, "run: python collaudi/esame_crosshair.py; true\n"),
            "versione diversa": ci.replace(pin, "crosshair-tool==0.0.1", 1),
            "non installato in caselle": ci.replace("requirements.txt " + pin + "\n", "requirements.txt\n", 1),
            "non installato in qualita": ci.replace("pyyaml==6.0.2 " + pin + "\n", "pyyaml==6.0.2\n", 1),
        }
        for come, testo in spenti.items():
            self.assertNotEqual(testo, ci, "l'iniezione %r non ha cambiato niente" % come)
            self.assertFalse(E.passo_ci_bloccante(testo)[0],
                             "col passo spento (%s) l'esame lo dichiara ancora bloccante" % come)

    def test_un_passo_spento_ferma_l_esame(self):
        with mock.patch.object(E, "passo_ci_bloccante", return_value=(False, "spento")), \
                mock.patch.object(E, "autoprova") as autoprova:
            ok, pre = E.precondizioni()
        self.assertFalse(ok)
        self.assertIn(("il passo della CI esiste e blocca", False, "spento"), pre)
        autoprova.assert_not_called()

    def test_un_preventivo_sempre_rifiutato_ferma_l_esame(self):
        rifiutato = mock.Mock(status=422, corpo={})
        with mock.patch.object(C, "fase59_quota", return_value=rifiutato):
            esiti = dict((n, ok) for n, ok, _ in E.rami_raggiunti())
        self.assertFalse(esiti["il preventivo online arriva al ramo «accettato»"])


if __name__ == "__main__":
    unittest.main()
