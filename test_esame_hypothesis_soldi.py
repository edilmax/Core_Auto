"""La guardia dell'esame della macchina a stati di Hypothesis (D18 punto 4): se qualcuno spegne il
passo della CI, toglie l'autoprova o la rende cieca, qualcosa diventa rosso lo stesso giorno.

Prove veloci: la macchina vera (minuti, orologio finto) non gira qui, gira nel job
`hypothesis-soldi` della CI.
"""
import json
import os
import sys
import types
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
                "pip install -r requirements.txt hypothesis==6.177.1 pyyaml\n",
                "pip install hypothesis==6.177.1 pyyaml\n"),
            "senza hypothesis": ci.replace(
                "pip install -r requirements.txt hypothesis==6.177.1 pyyaml\n",
                "pip install -r requirements.txt pyyaml\n"),
            # 17/12: una versione libera cambia le sequenze e la prima CI di #415 e' caduta
            "hypothesis senza versione fissa": ci.replace(
                "pip install -r requirements.txt hypothesis==6.177.1 pyyaml\n",
                "pip install -r requirements.txt hypothesis pyyaml\n"),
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

    def test_un_NO_dell_autoprova_dice_quali_conti_ha_visto_e_tutto_il_racconto(self):
        # 17/12, secondo giro rosso della #415: il NO stampava solo gli ultimi 300 caratteri
        # («argeback(tempo='subito')») e non si sapeva QUALE conto aveva visto la macchina
        racconto = ("INIZIO-DEL-RACCONTO state = MacchinaDeiSoldi()\n" + "x" * 2000
                    + "\nContiRotti: conti rotti: HOST/assegnato_diverso_da_pagato FINE-DEL-RACCONTO")
        a = dict(_caduta(visto=False), conto="PIATTAFORMA", testo=racconto,
                 contatori={"conti_rotti": ["HOST", "OSPITE"]})
        ok, righe = E.giudica_autoprova({"problemi": [], "autoprova": [a], "produzione_intatta": True})
        self.assertFalse(ok)
        tutto = "\n".join(righe)
        self.assertIn("conti visti: HOST, OSPITE", tutto)
        self.assertIn("INIZIO-DEL-RACCONTO", tutto)
        self.assertIn("FINE-DEL-RACCONTO", tutto)
        # caduta per altro (nessun conto): lo deve dire, non tacere
        b = dict(_caduta(visto=False), testo="AssertionError: il gesto chargeback risponde 500")
        tutto = "\n".join(E.giudica_autoprova({"problemi": [], "autoprova": [b],
                                                "produzione_intatta": True})[1])
        self.assertIn("conti visti: nessuno", tutto)
        self.assertIn("risponde 500", tutto)

    def test_il_figlio_ammette_solo_i_conti_misurati_e_consegna_tutto_il_racconto(self):
        # 17/12, silent-failure-hunter: nessuna prova eseguiva il calcolo di `conto_visto` dentro
        # `figlio()`. Qui con una macchina finta, nei due versi: HOST basta per il guasto della
        # garanzia (misurato, ALTRI_CONTI), NON per un altro guasto che dichiara PIATTAFORMA; e il
        # racconto arriva intero, dall'autoprova e dal giro
        class Router:
            _garanzia_gia_divisa = _altro = staticmethod(lambda *a: None)
        guasti = [("garanzia", "_garanzia_gia_divisa", None, "c", (), "PIATTAFORMA"),
                  ("altro", "_altro", None, "c", (), "PIATTAFORMA")]
        finta = types.SimpleNamespace(
            _accendi=lambda: None, precondizioni=lambda radice: [], _guasti=lambda: guasti,
            _P={"server": types.SimpleNamespace(RouterHTTP=Router)},
            _impronta_produzione=lambda: "stessa", CONFIGURAZIONI=("c",))
        racconto = "INIZIO-DEL-RACCONTO\n" + "x" * 5000 + "\nFINE-DEL-RACCONTO"
        caduta_su_host = (False, racconto, {"conti_rotti": ["HOST"]}, 1)
        with mock.patch.dict(sys.modules, {"test_macchina_dei_soldi": finta}), \
                mock.patch.object(E, "gira", return_value=caduta_su_host):
            ap = {a["guasto"]: a for a in E.figlio(["--autoprova"])["autoprova"]}
            giro = E.figlio([])["giro"]
        self.assertTrue(ap["garanzia"]["conto_visto"], ap["garanzia"]["conto"])
        self.assertFalse(ap["altro"]["conto_visto"], "HOST ammesso anche dove non e' misurato")
        self.assertEqual((ap["garanzia"]["conto"], ap["altro"]["conto"]),
                         ("PIATTAFORMA o HOST", "PIATTAFORMA"))
        self.assertEqual(ap["garanzia"]["testo"], racconto)
        self.assertEqual(giro["testo"], racconto)

    def test_gli_altri_conti_ammessi_sono_solo_quelli_misurati(self):
        # un conto in piu' ammesso rende l'autoprova piu' facile: si allarga solo con la misura
        # scritta in ALTRI_CONTI (sequenza rifatta col prodotto sano e col guasto), e cambiando qui
        self.assertEqual(E.ALTRI_CONTI, {"_garanzia_gia_divisa": ("HOST",)})
        # la chiave dev'essere il METODO di un guasto vero (il secondo campo di `_guasti()`), non
        # una parola che c'e' nel testo: con una chiave sbagliata l'allargamento non scatta
        sys.path.insert(0, QUI)
        import test_macchina_dei_soldi as M
        self.assertLessEqual(set(E.ALTRI_CONTI), {g[1] for g in M._guasti()})

    def test_un_autoprova_fallita_non_misura_e_non_scrive(self):
        cieca = ({"problemi": [], "autoprova": [_caduta(caduta=False)], "produzione_intatta": True}, "")
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "lancia_figlio", return_value=cieca) as figlio, \
                mock.patch("scheda.registra") as registra:
            codice = E.main(["--scrivi"])
        self.assertEqual(codice, 2)
        self.assertEqual(figlio.call_count, 1)
        registra.assert_not_called()

    def test_la_riconsegna_rimanda_proprio_l_evento_che_il_server_ha_ricevuto(self):
        """17/12, ricontrollo della chat dopo: il corpo da riconsegnare si ricostruiva DOPO che il
        server aveva gestito il webhook, col contatore della rete finta; se intanto il server
        chiedeva un bonifico o un rimborso (che fanno crescere lo stesso contatore) l'id era un
        altro e la «riconsegna identica» era un evento nuovo."""
        ricevuti = []

        class Rete:
            conta = 0

        class Router:
            def __init__(self, rete):
                self.rete = rete

            def gestisci(self, metodo, percorso, query, corpo, intestazioni):
                ricevuti.append(corpo)
                self.rete.conta += 1          # il server, gestendolo, fa un bonifico (tr_N)
                return 200, {}

        class Corsa:
            def __init__(self, config, radice):
                self.rete = Rete()
                self.r = Router(self.rete)

            def _webhook(self, tipo, oggetto):  # come `Corsa._webhook` di test_macchina_dei_soldi
                self.rete.conta += 1
                corpo = json.dumps({"id": "evt_%d" % self.rete.conta, "type": tipo,
                                    "data": {"object": oggetto}})
                return self.r.gestisci("POST", "/api/payments/webhook", {}, corpo,
                                       {"Stripe-Signature": "t=1,v1=x"})

            def prenota_e_paga(self):
                self._webhook("checkout.session.completed", {"id": "cs_X"})

        M = types.SimpleNamespace(Corsa=Corsa, TEMPI=("subito",), GESTI=("tutto_ok",),
                                  SEGRETO_WEBHOOK="whsec_x", _ora=lambda: 1,
                                  _P={"firma_di_test": lambda corpo, segreto, ora: "t=1,v1=y"})
        macchina = E.costruisci(M, "radice", (("una",),), {})()
        macchina.prenota_e_paga(config=("una",))
        self.assertEqual(len(ricevuti), 1)
        self.assertEqual(macchina.c.inviati[0][2], ricevuti[0],
                         "l'evento registrato per la riconsegna non e' quello mandato al server")
        macchina.c.riconsegna(macchina.c.inviati[0][2])
        self.assertEqual(ricevuti[1], ricevuti[0])

    def test_ogni_gesto_e_una_regola_a_se_perche_lo_sciame_li_accenda_e_spenga(self):
        """17/12, ricontrollo della chat dopo: con gli 11 gesti dentro UNA regola, Hypothesis non
        puo' spegnerne nessuno (lo «swarm testing» di `FeatureStrategy` lavora sulle regole) e due
        gesti rari in fila escono per caso: in CI (Hypothesis 6.177) il guasto «garanzia gia'
        divisa» non e' uscito in 60 vite, sul PC (6.141) si'."""
        import test_macchina_dei_soldi as M
        macchina = E.costruisci(M, "radice", M.CONFIGURAZIONI[:1], {})()
        nomi = sorted(r.function.__name__ for r in macchina.rules)
        self.assertEqual(sorted(set(nomi)), nomi, "due regole con lo stesso nome: lo sciame le "
                                                  "accende e spegne insieme")
        for gesto in M.GESTI:
            self.assertIn("gesto_" + gesto, nomi)
        self.assertEqual(len(nomi), len(M.GESTI) + 2, nomi)   # + rimanda e webhook strano

    def test_un_giro_vuoto_non_e_verde(self):
        buona = ({"problemi": [], "autoprova": [_caduta()], "produzione_intatta": True}, "")
        vuoto = ({"problemi": [], "giro": {"ok": True, "testo": "", "contatori": {}, "secondi": 0}}, "")
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "lancia_figlio", side_effect=[buona, vuoto]):
            self.assertEqual(E.main([]), 1)


if __name__ == "__main__":
    unittest.main()
