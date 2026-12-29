"""Le guardie dell'esame delle schermate dei soldi (`collaudi/esame_schermate.py`): l'esame non puo'
dire verde se una zona non e' stata confrontata, se l'autoprova non fa cadere i due giudici, o se
il passo in CI e' spento (D18)."""
import os
import sys
import unittest
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(QUI, "collaudi"))

import esame_schermate as E  # noqa: E402


def _rapporto(esiti):
    """Un rapporto JSON di Playwright minimo: {titolo: (stato, messaggio d'errore)}."""
    specs = [{"title": t, "tests": [{"results": [{"status": s, "errors": [{"message": m}] if m else []}]}]}
             for t, (s, m) in esiti.items()]
    return {"suites": [{"title": "schermate_soldi.spec.js", "specs": specs}]}


TUTTE_VERDI = {t: ("passed", "") for t in E.TITOLI}


class TestLEsameDelleSchermateNonPuoBarare(unittest.TestCase):

    def test_tre_zone_verdi_e_verde(self):
        self.assertEqual(E.giudica_vero(E.leggi_esito(_rapporto(TUTTE_VERDI))), (True, []))

    def test_una_zona_mancante_e_rossa(self):
        esiti = dict(TUTTE_VERDI)
        esiti.pop("host: i suoi incassi")
        verde, motivi = E.giudica_vero(E.leggi_esito(_rapporto(esiti)))
        self.assertFalse(verde)
        self.assertTrue(any(m.startswith("host-incassi") for m in motivi), motivi)

    def test_una_zona_rossa_e_rossa(self):
        esiti = dict(TUTTE_VERDI, **{"admin: la scheda contabile della prenotazione": ("failed", "FOTO di x")})
        self.assertFalse(E.giudica_vero(E.leggi_esito(_rapporto(esiti)))[0])

    def test_un_rapporto_vuoto_non_e_verde(self):
        self.assertFalse(E.giudica_vero(E.leggi_esito({}))[0])
        self.assertFalse(E.giudica_vero(E.leggi_esito(None))[0])

    def test_l_autoprova_vuole_TUTTI_E_DUE_i_giudici_caduti(self):
        ok_due = {"ospite: il preventivo del checkout":
                  ("failed", "TESTO di ospite-preventivo ... FOTO di ospite-preventivo")}
        self.assertTrue(E.giudica_falsificato(E.leggi_esito(_rapporto(ok_due)), {"ospite-preventivo"})[0])
        solo_foto = {"ospite: il preventivo del checkout": ("failed", "FOTO di ospite-preventivo")}
        ok, motivo = E.giudica_falsificato(E.leggi_esito(_rapporto(solo_foto)), {"ospite-preventivo"})
        self.assertFalse(ok)
        self.assertIn("TESTO", motivo)

    def test_l_autoprova_con_una_zona_rimasta_verde_e_rossa(self):
        esiti = {"ospite: il preventivo del checkout": ("failed", "TESTO di ospite-preventivo FOTO di ospite-preventivo"),
                 "host: i suoi incassi": ("passed", "")}
        ok, motivo = E.giudica_falsificato(E.leggi_esito(_rapporto(esiti)), {"ospite-preventivo", "host-incassi"})
        self.assertFalse(ok)
        self.assertIn("host-incassi", motivo)

    def test_le_falsificazioni_coprono_cifra_valuta_e_pulsante_su_tutte_le_zone(self):
        self.assertEqual(set(E.FALSIFICAZIONI), {"cifra", "valuta", "pulsante"})
        self.assertEqual(E.FALSIFICAZIONI["cifra"], set(E.ZONE))
        self.assertEqual(E.FALSIFICAZIONI["valuta"], set(E.ZONE))
        self.assertTrue(E.FALSIFICAZIONI["pulsante"])

    def test_la_cartella_di_windows_diventa_quella_di_wsl(self):
        with mock.patch.object(E.os, "name", "nt"):
            self.assertEqual(E.cartella_per_docker(r"C:\Users\X\Desktop\Core"), "/mnt/c/Users/X/Desktop/Core")

    def test_l_immagine_e_quella_della_versione_di_package_json(self):
        v, vt = E._versioni_package()
        self.assertEqual(v, vt)
        self.assertEqual(E.immagine(), "mcr.microsoft.com/playwright:v%s-noble" % v)

    def test_una_precondizione_rotta_ferma_l_esame_prima_dell_autoprova(self):
        with mock.patch.object(E, "docker_cmd", return_value=None), \
                mock.patch.object(E, "autoprova") as autoprova:
            ok, pre = E.precondizioni()
        self.assertFalse(ok)
        autoprova.assert_not_called()
        with mock.patch.object(E, "precondizioni", return_value=(False, [])), \
                mock.patch.object(E, "giro") as giro:
            self.assertEqual(E.main(["--scrivi"]), 2)
        giro.assert_not_called()

    def test_IL_PASSO_IN_CI_BLOCCA_E_OGNI_MODO_DI_SPEGNERLO_SI_VEDE(self):
        with open(E.CI_YML, encoding="utf-8") as f:
            ci = f.read()
        ok, dettaglio = E.passo_ci_bloccante(ci)
        self.assertTrue(ok, dettaglio)
        passo = "run: python collaudi/esame_schermate.py\n"
        nome = "      - name: Le pagine dei soldi contro la schermata di riferimento (BLOCCA)\n"
        self.assertIn(passo, ci)
        self.assertIn(nome, ci)
        spenti = {
            "|| true": ci.replace(passo, "run: python collaudi/esame_schermate.py || true\n"),
            "continue-on-error": ci.replace(nome, nome + "        continue-on-error: true\n"),
            "if sul passo": ci.replace(nome, nome + "        if: false\n"),
            "if sul job": ci.replace("  browser:\n", "  browser:\n    if: false\n", 1),
            "fuori dal gate": ci.replace("      - immagine\n      - browser\n", "      - immagine\n"),
            "passo tolto": ci.replace(passo, "run: echo niente\n"),
        }
        for come, testo in spenti.items():
            self.assertNotEqual(testo, ci, "l'iniezione %r non ha cambiato niente" % come)
            self.assertFalse(E.passo_ci_bloccante(testo)[0], "col passo spento (%s) e' ancora bloccante" % come)

    # --- i rilievi del silent-failure-hunter del 17/12, viste ROSSE prima della riparazione ---

    def _giro_finto(self, rc, scrive=None, esplode=False):
        """subprocess.run finto: scrive (o no) il rapporto dove lo scriverebbe Playwright."""
        chiamate = []

        def run(cmd, **kw):
            chiamate.append(cmd)
            if esplode and "run" in cmd:
                raise E.subprocess.TimeoutExpired(cmd, 1)
            if scrive is not None and "run" in cmd:
                esito = [a for a in cmd if str(a).startswith("ESITO_JSON=")][0].split("/w/", 1)[1]
                with open(os.path.join(E.RADICE, esito), "w", encoding="utf-8") as f:
                    f.write(scrive)
            return mock.Mock(returncode=rc, stdout="", stderr="")
        return run, chiamate

    def test_un_rapporto_VECCHIO_non_si_legge_come_nuovo(self):
        vecchio = os.path.join(E.RADICE, "schermate_soldi_esito_cifra.json")
        with open(vecchio, "w", encoding="utf-8") as f:
            f.write('{"suites": []}')
        run, _ = self._giro_finto(3)
        try:
            with mock.patch.object(E.subprocess, "run", run):
                rc, dati, _ = E.giro(falsifica="cifra")
        finally:
            if os.path.exists(vecchio):
                os.remove(vecchio)
        self.assertEqual(rc, 3)
        self.assertIsNone(dati, "il giro e' caduto prima dei test: il rapporto letto era quello vecchio")

    def test_un_rapporto_TRONCATO_e_nessun_esito_non_un_crollo(self):
        run, _ = self._giro_finto(1, scrive='{"suites": [')
        with mock.patch.object(E.subprocess, "run", run):
            rc, dati, coda = E.giro(falsifica="cifra")
        self.assertIsNone(dati)
        self.assertTrue(any("illeggibile" in r for r in coda), coda)

    def test_allo_scadere_del_tetto_il_contenitore_si_ferma(self):
        run, chiamate = self._giro_finto(0, esplode=True)
        with mock.patch.object(E.subprocess, "run", run):
            rc, dati, _ = E.giro(falsifica="cifra")
        self.assertIsNone(dati)
        nome = [c[c.index("--name") + 1] for c in chiamate if "--name" in c]
        self.assertEqual(len(nome), 1, chiamate)
        self.assertTrue(any(c[-3:] == ["rm", "-f", nome[0]] for c in chiamate), chiamate)

    def test_il_banco_non_chiama_lo_Stripe_vero(self):
        """26/12: la scheda dell'admin chiede a Stripe, e l'esame usciva verde o rosso secondo la
        rete del PC. Nel contenitore quel nome porta a casa: rifiuto immediato, uguale a ogni giro."""
        run, chiamate = self._giro_finto(3)
        with mock.patch.object(E.subprocess, "run", run):
            E.giro(falsifica="cifra")
        lanci = [c for c in chiamate if "--name" in c]
        self.assertEqual(len(lanci), 1, chiamate)
        opzioni = lanci[0][:lanci[0].index(E.immagine())]   # dopo l'immagine docker non le legge
        self.assertIn(("--add-host", "api.stripe.com:127.0.0.1"), list(zip(opzioni, opzioni[1:])))

    def test_l_autoprova_vuole_l_uscita_DEI_TEST_FALLITI(self):
        """Un giro caduto prima dei test (npm, banco muto, docker) non prova niente."""
        rapporto = _rapporto({t: ("failed", "TESTO di %s FOTO di %s" % (z, z)) for t, z in E.TITOLI.items()})
        with mock.patch.object(E, "giro", return_value=(3, rapporto, [])):
            self.assertFalse(any(ok for _, ok, _ in E.autoprova()))
        with mock.patch.object(E, "giro", side_effect=self._giri(rapporto, 0, _rapporto(TUTTE_VERDI))):
            self.assertTrue(all(ok for _, ok, _ in E.autoprova()))

    @staticmethod
    def _giri(rosso, rc_innocuo, innocuo):
        """`giro` finto: le falsificazioni danno `rosso`, i cambi innocui il loro esito."""
        return lambda falsifica="", aggiorna=False: (
            (rc_innocuo, innocuo, []) if falsifica in E.INNOCUE else (1, rosso, []))

    def test_una_foto_che_dipende_da_cio_che_sta_FUORI_ferma_l_esame(self):
        """28/12: due rossi in CI a zona identica (524 e 592 punti). Cambia l'altezza di cio' che sta
        intorno: se una zona cade, se il giro non arriva ai test o se manca l'esito, l'esame si ferma."""
        self.assertIn("fuori", E.INNOCUE)
        rosso = _rapporto({t: ("failed", "TESTO di %s FOTO di %s" % (z, z)) for t, z in E.TITOLI.items()})
        una = _rapporto(dict(TUTTE_VERDI, **{"host: i suoi incassi": ("failed", "FOTO di host-incassi")}))
        for come, rc, dati in (("una zona cade", 1, una), ("uscita 4", 4, _rapporto(TUTTE_VERDI)),
                               ("nessun esito", 3, None)):
            with self.subTest(come), mock.patch.object(E, "giro", side_effect=self._giri(rosso, rc, dati)):
                caduti = [nome for nome, ok, _ in E.autoprova() if not ok]
                self.assertEqual(caduti, ["AUTOPROVA fuori: la prova resta verde"])

    def test_con_la_BASE_rossa_l_autoprova_non_parte(self):
        """Un riferimento sempre rosso farebbe «passare» ogni falsificazione: la base va prima."""
        rosso = _rapporto(dict(TUTTE_VERDI, **{"host: i suoi incassi": ("failed", "FOTO di host-incassi")}))
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "giro", return_value=(1, rosso, [])), \
                mock.patch.object(E, "autoprova") as autoprova:
            self.assertEqual(E.main([]), 1, "una base rossa e' un ROSSO")
        autoprova.assert_not_called()
        # base verde ma autoprova caduta: FERMO, mai verde
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "giro", return_value=(0, _rapporto(TUTTE_VERDI), [])), \
                mock.patch.object(E, "autoprova", return_value=[("AUTOPROVA cifra", False, "x")]):
            self.assertEqual(E.main([]), 2)
        with mock.patch.object(E, "precondizioni", return_value=(True, [])), \
                mock.patch.object(E, "giro", return_value=(0, _rapporto(TUTTE_VERDI), [])), \
                mock.patch.object(E, "autoprova", return_value=[("AUTOPROVA cifra", True, "x")]):
            self.assertEqual(E.main([]), 0)

    def test_aggiorna_non_salva_riferimenti_di_una_pagina_che_non_e_passata(self):
        manca = dict(TUTTE_VERDI)
        manca.pop("admin: la scheda contabile della prenotazione")
        with mock.patch.object(E, "giro", return_value=(0, _rapporto(manca), [])):
            self.assertEqual(E.main(["--aggiorna"]), 1)
        with mock.patch.object(E, "giro", return_value=(0, _rapporto(TUTTE_VERDI), [])):
            self.assertEqual(E.main(["--aggiorna"]), 0)

    def test_la_casella_e_una_sola(self):
        self.assertIsNotNone(E.indice_casella())


if __name__ == "__main__":
    unittest.main()
