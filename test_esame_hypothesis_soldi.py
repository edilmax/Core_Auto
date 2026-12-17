"""La guardia dell'esame della macchina a stati di Hypothesis (D18 punto 4): se qualcuno spegne il
passo della CI, toglie l'autoprova o la rende cieca, qualcosa diventa rosso lo stesso giorno.

Prove veloci: la macchina vera (minuti, orologio finto) non gira qui, gira nel job
`hypothesis-soldi` della CI.
"""
import os
import sys
import unittest
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(QUI, "collaudi"))

import esame_hypothesis_soldi as E  # noqa: E402


def _caduta(nome="g", caduta=True, visto=True):
    return {"guasto": nome, "conto": "HOST", "caduta": caduta, "conto_visto": visto,
            "secondi": 1, "testo": "", "contatori": {}}


class TestLEsameHypothesisNonPuoBarare(unittest.TestCase):

    def test_IL_PASSO_IN_CI_BLOCCA_E_OGNI_MODO_DI_SPEGNERLO_SI_VEDE(self):
        with open(E.CI_YML, encoding="utf-8") as f:
            ci = f.read()
        ok, dettaglio = E.passo_ci_bloccante(ci)
        self.assertTrue(ok, dettaglio)
        passo = "run: python collaudi/esame_hypothesis_soldi.py\n"
        nome = "      - name: Macchina a stati di Hypothesis sui soldi (BLOCCA)\n"
        job = "  hypothesis-soldi:\n"
        self.assertIn(passo, ci)
        self.assertIn(nome, ci)
        spenti = {
            "|| true": ci.replace(passo, "run: python collaudi/esame_hypothesis_soldi.py || true\n"),
            "; true": ci.replace(passo, "run: python collaudi/esame_hypothesis_soldi.py; true\n"),
            "continue-on-error": ci.replace(nome, nome + "        continue-on-error: true\n"),
            "if sul passo": ci.replace(nome, nome + "        if: false\n"),
            "if sul job": ci.replace(job, job + "    if: false\n", 1),
            "fuori dal gate": ci.replace("      - browser\n      - hypothesis-soldi\n", "      - browser\n"),
            "passo tolto": ci.replace(passo, "run: echo niente\n"),
            "senza requirements": ci.replace(
                "pip install -r requirements.txt hypothesis pyyaml\n", "pip install hypothesis pyyaml\n"),
            "senza hypothesis": ci.replace(
                "pip install -r requirements.txt hypothesis pyyaml\n", "pip install -r requirements.txt pyyaml\n"),
        }
        for come, testo in spenti.items():
            self.assertNotEqual(testo, ci, "l'iniezione %r non ha cambiato niente" % come)
            self.assertFalse(E.passo_ci_bloccante(testo)[0],
                             "col passo spento (%s) l'esame lo dichiara ancora bloccante" % come)

    def test_la_casella_si_trova_una_volta_sola(self):
        i = E.indice_casella()
        self.assertIsNotNone(i)
        self.assertIn("Hypothesis", E.condizioni_blocco()[i])

    def test_un_passo_spento_ferma_l_esame_prima_di_lanciare_la_macchina(self):
        with mock.patch.object(E, "passo_ci_bloccante", return_value=(False, "spento")), \
                mock.patch.object(E, "lancia_figlio") as figlio:
            codice = E.main([])
        self.assertEqual(codice, 2)
        figlio.assert_not_called()

    def test_hypothesis_vecchio_ferma_l_esame(self):
        with mock.patch.object(E, "versione_hypothesis", return_value=((5, 0), "5.0.0")):
            ok, pre = E.precondizioni()
        self.assertFalse(ok)

    def test_l_autoprova_giudica_ogni_guasto(self):
        sei = [_caduta(str(i)) for i in range(6)]
        self.assertTrue(E.giudica_autoprova({"problemi": [], "autoprova": sei,
                                             "produzione_intatta": True})[0])
        casi = {
            "nessun esito": None,
            "macchina non pronta": {"problemi": ["orologio"], "autoprova": sei, "produzione_intatta": True},
            "autoprova vuota": {"problemi": [], "autoprova": [], "produzione_intatta": True},
            "un guasto non visto": {"problemi": [], "autoprova": sei[:5] + [_caduta(caduta=False)],
                                    "produzione_intatta": True},
            "caduta col conto sbagliato": {"problemi": [], "autoprova": sei[:5] + [_caduta(visto=False)],
                                           "produzione_intatta": True},
            "produzione cambiata": {"problemi": [], "autoprova": sei, "produzione_intatta": False},
        }
        for come, esito in casi.items():
            self.assertFalse(E.giudica_autoprova(esito)[0], come)

    def test_un_autoprova_fallita_non_misura_e_non_scrive(self):
        cieca = ({"problemi": [], "autoprova": [_caduta(caduta=False)], "produzione_intatta": True}, "")
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "lancia_figlio", return_value=cieca) as figlio, \
                mock.patch("scheda.registra") as registra:
            codice = E.main(["--scrivi"])
        self.assertEqual(codice, 2)
        self.assertEqual(figlio.call_count, 1)
        registra.assert_not_called()

    def test_un_giro_vuoto_non_e_verde(self):
        buona = ({"problemi": [], "autoprova": [_caduta()], "produzione_intatta": True}, "")
        vuoto = ({"problemi": [], "giro": {"ok": True, "testo": "", "contatori": {}, "secondi": 0}}, "")
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "lancia_figlio", side_effect=[buona, vuoto]):
            self.assertEqual(E.main([]), 1)


if __name__ == "__main__":
    unittest.main()
