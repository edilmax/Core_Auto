# -*- coding: utf-8 -*-
"""LA GUARDIA DELL'ESAME DEGLI ACCESSI (D18 punto 4): se qualcuno toglie all'attrezzo il
controllo che gli impedisce di barare, qui diventa rosso lo stesso giorno.

Niente rete: i giudizi sono puri (letture -> passi) e si provano con letture costruite; il
router locale si costruisce UNA volta (pochi secondi) per l'enumerazione e per la prova
«senza credenziali» sulle rotte vere.

VISTA ROSSA (2026-09-06, con l'editor, ripristino byte-identico): in `giudica_scrive`, la riga
che mette una rotta 2xx non dichiarata fra le `aperte` e' stata spostata fra le `dichiarate_2xx`
-> `test_una_porta_aperta_non_dichiarata_e_ROSSA` rosso; in `rotte_dal_codice` la riga che
aggiunge le rotte servite fuori dal router e' stata tolta -> `test_le_rotte_vengono_dal_codice`
rosso (manca `/api/bunker/marca.tsr`).
"""
import contextlib
import io
import os
import re
import shutil
import sys
import unittest
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(QUI, "collaudi"))

import esame_accessi as ea  # noqa: E402


class TestLEsameDegliAccessiNonPuoBARARE(unittest.TestCase):

    # ── D18 punto 2: le due direzioni, su letture costruite ─────────────────────────
    def test_l_autoprova_passa(self):
        riuscita, righe = ea.autoprova()
        self.assertTrue(riuscita, "\n".join(righe))

    def test_letture_sane_sono_VERDI_in_tutte_e_tre_le_caselle(self):
        for casella, giudica in ea.GIUDIZI.items():
            verde, _p, motivi, den = giudica(ea.letture_finte())
            self.assertTrue(verde, "%s: %s" % (casella, motivi))
            self.assertGreater(den, 0, casella)

    def test_una_porta_aperta_non_dichiarata_e_ROSSA(self):
        verde, _p, motivi, _d = ea.giudica_scrive(ea.letture_finte(aperta="/api/host/porta"))
        self.assertFalse(verde)
        self.assertTrue(any("/api/host/porta" in m for m in motivi), motivi)

    def test_un_200_a_vuoto_DICHIARATO_resta_verde_e_uno_non_dichiarato_no(self):
        verde, _p, _m, _d = ea.giudica_scrive(ea.letture_finte(aperta_dichiarata=True))
        self.assertTrue(verde)
        storte = ea.letture_finte()
        storte["rotte"].append({"metodo": "POST", "path": "/api/host/nuova_rotta", "gestore": "g",
                                "senza": 200, "altro_host": None})
        verde, _p, motivi, _d = ea.giudica_scrive(storte)
        self.assertFalse(verde, motivi)

    def test_l_altro_host_che_VEDE_i_dati_di_A_e_ROSSO_e_la_lista_propria_no(self):
        verde, _p, motivi, _d = ea.giudica_matrice(ea.letture_finte(altro_200="/api/host/x"))
        self.assertFalse(verde, motivi)
        verde, _p, motivi, _d = ea.giudica_matrice(ea.letture_finte(altro_200_proprio="/api/host/miei"))
        self.assertTrue(verde, motivi)

    def test_una_sonda_che_riceve_404_e_ROSSA_e_un_controllo_che_non_da_404_pure(self):
        verde, _p, motivi, _d = ea.giudica_sonde(ea.letture_finte(vivo_404="/api/admin/x"))
        self.assertFalse(verde, motivi)
        verde, _p, motivi, _d = ea.giudica_sonde(ea.letture_finte(controllo=200))
        self.assertFalse(verde, motivi)

    def test_senza_letture_dal_vivo_le_caselle_2_e_3_NON_sono_verdi(self):
        for casella in ("matrice", "sonde"):
            verde, _p, motivi, _d = ea.GIUDIZI[casella](ea.letture_finte(senza_vivo=True))
            self.assertFalse(verde, "%s deve restare rossa senza il sito vero: %s" % (casella, motivi))

    def test_il_guasto_iniettato_fa_gridare_tutte_e_tre(self):
        storte = ea.inietta_il_guasto(ea.letture_finte())
        for casella, giudica in ea.GIUDIZI.items():
            verde, _p, motivi, _d = giudica(storte)
            self.assertFalse(verde, casella)

    # ── D18 punto 1: l'enumerazione viene dal codice, non da una lista ─────────────
    def test_le_rotte_vengono_dal_codice(self):
        esatte, prefissi = ea.rotte_dal_codice()
        percorsi = set(p for _m, p, _g in esatte)
        self.assertGreater(len(esatte), 100)
        self.assertIn("/api/split/crea", percorsi)
        self.assertIn("/api/split/paga", percorsi)
        self.assertIn("/api/bunker/marca.tsr", percorsi, "le rotte servite fuori da _instrada vanno enumerate")
        self.assertTrue(any(p.startswith("/api/catalogo/") for p in prefissi), prefissi)

    def test_le_liste_dichiarate_nominano_solo_rotte_che_esistono(self):
        """Una dichiarazione su una rotta che non c'e' piu' e' una bugia che invecchia."""
        percorsi = set(p for _m, p, _g in ea.rotte_dal_codice()[0])
        for path in list(ea.PUBBLICHE_PER_PROGETTO) + list(ea.RISPONDONO_200_A_VUOTO):
            self.assertIn(path, percorsi, "dichiarata ma il router non la ha: %s" % path)
        for path in ea.RISPONDONO_200_A_VUOTO:
            self.assertIn(path, ea.PUBBLICHE_PER_PROGETTO,
                          "un 200 a vuoto si dichiara solo su una rotta pubblica per progetto: %s" % path)

    def test_le_tre_caselle_esistono_nel_piano_una_sola_ciascuna(self):
        for casella in ea.MARCHE:
            testo = ea.condizione(casella)
            self.assertIn(ea.MARCHE[casella], testo)

    def test_la_lista_a_mano_di_verifica_produzione_sta_dentro_le_rotte_del_codice(self):
        p3 = ea.lista_p3_di_verifica_produzione()
        percorsi = set(p for _m, p, _g in ea.rotte_dal_codice()[0])
        self.assertGreater(len(p3), 10)
        fuori = [p for p in p3 if p not in percorsi]
        self.assertEqual(fuori, [], "verifica_produzione.p3 nomina rotte che il router non ha")

    def test_verifica_produzione_grida_per_OGNI_pagina_riservata_aperta(self):
        """20/12/2026: `p1_pagine` ha il suo elenco a mano, e due pagine appena riservate non le
        guardava nessuno dopo la messa online. Le riservate si leggono dal prodotto; la rete e' finta."""
        import verifica_produzione as vp
        with io.open(os.path.join(QUI, "fase83_server.py"), encoding="utf-8") as f:
            riservate = re.findall(r"_PAGINE_GATED = \{([^}]*)\}", f.read())
        self.assertEqual(len(riservate), 1, "PREMESSA MANCANTE: serve UN `_PAGINE_GATED`")
        riservate = sorted(re.findall(r'"([^"]+\.html)"', riservate[0]))
        for stato, attese in ((200, riservate), (302, [])):
            with mock.patch.object(vp, "VIOL", []) as viol, mock.patch.object(vp, "CONTA", {"n": 0}), \
                    mock.patch.object(vp, "chiedi", lambda p, stato=stato: (
                        stato if p[1:] in riservate else 200, {}, b"x" * 2000)):
                vp.p1_pagine()
            self.assertEqual(sorted(re.findall(r"pagina-riservata-protetta-/(\S+)", " ".join(viol))),
                             attese, "stato %d" % stato)
            self.assertEqual(len(viol), len(attese), viol)

    # ── il router VERO, senza credenziali (pochi secondi, nessuna rete) ─────────────
    def test_sul_router_vero_nessuna_rotta_riservata_si_apre_senza_credenziali(self):
        letture = ea.letture_locali()
        verde, passi, motivi, den = ea.giudica_scrive(letture)
        self.assertTrue(verde, motivi)
        self.assertGreaterEqual(den, 50)
        ris = [r for r in letture["rotte"] if ea.riservata(r["path"]) and r["gestore"] != "do_GET"]
        aperte = [r for r in ris if r["senza"] not in ea.CHIUSA]
        self.assertEqual(aperte, [], "rotte riservate aperte senza credenziali: %s"
                         % [(r["metodo"], r["path"], r["senza"]) for r in aperte])
        vede_a = [r for r in ris if r.get("altro_host_vede_A")]
        self.assertEqual(vede_a, [], "un altro host vede i dati di A: %s"
                         % [(r["metodo"], r["path"]) for r in vede_a])

    # ── --con-guasto non scrive MAI ──────────────────────────────────────────────────
    def test_con_guasto_e_scrivi_insieme_si_fermano_con_uscita_2(self):
        # In-processo, come le altre guardie sugli attrezzi (test_pipeline_ci): un
        # sottoprocesso non comprerebbe niente e conterebbe come segnalazione nuova
        # per gli strumenti statici (S603/B603).
        uscita = io.StringIO()
        with contextlib.redirect_stdout(uscita):
            codice = ea.main(["--con-guasto", "--scrivi"])
        self.assertEqual(codice, 2, uscita.getvalue()[-400:])
        self.assertIn("FERMO", uscita.getvalue())

    # ── la casella «scrive» misura il CODICE: il sito vivo non le serve ───────────────
    def test_la_casella_scrive_misura_anche_col_sito_vivo_irraggiungibile_e_non_lo_tocca(self):
        """PR #315 (14/11), job `caselle` di c2f73f6: «scrive» rifatta in CI usciva 2 (FERMO
        sulla precondizione del sito vivo che risponde 404) mentre sul PC era verde. Il suo
        giudizio (`giudica_scrive`) legge solo il router locale: interrogare la produzione dalla
        CI misurava un'ALTRA cosa (D23) e fermava il gate per un motivo che non era della PR.
        Qui il sito vivo non risponde mai, e nessuno deve nemmeno chiederglielo."""
        chiamate = []

        def irraggiungibile(metodo, path, testate=None, timeout=25):
            chiamate.append((metodo, path))
            return None
        vero = ea._chiedi_vivo
        ea._chiedi_vivo = irraggiungibile
        self.addCleanup(setattr, ea, "_chiedi_vivo", vero)
        uscita = io.StringIO()
        with contextlib.redirect_stdout(uscita):
            codice = ea.main(["--casella", "scrive"])
        self.assertEqual(codice, 0, uscita.getvalue()[-900:])
        self.assertEqual(chiamate, [], "la casella «scrive» ha interrogato il sito vivo")
        self.assertIn("VERDETTO: ✅ VERDE", uscita.getvalue())

    # ── il sistema locale NON lascia l'ambiente sporco ────────────────────────────────
    def test_il_sistema_locale_rimette_MARCA_TEMPORALE_com_era(self):
        """Nella suite intera tutto gira in UN processo: un attrezzo che spegne la marca
        temporale nell'ambiente e non la riaccende spegne anche i test che vengono dopo
        (23 rossi in CI su 2c60533, tutti `503 marca_temporale_non_attiva`)."""
        prima = os.environ.get("MARCA_TEMPORALE")
        os.environ["MARCA_TEMPORALE"] = "1"
        try:
            _r, d, _dati = ea.sistema_locale()
            shutil.rmtree(d, ignore_errors=True)
            self.assertEqual(os.environ.get("MARCA_TEMPORALE"), "1",
                             "sistema_locale() ha lasciato MARCA_TEMPORALE cambiata")
        finally:
            if prima is None:
                os.environ.pop("MARCA_TEMPORALE", None)
            else:
                os.environ["MARCA_TEMPORALE"] = prima

    # ── la sonda Bunker con sessione FINTA si dichiara al Guardiano ───────────────────
    def test_la_sonda_bunker_finta_DICHIARA_la_sua_finestra_e_solo_lei(self):
        """15/11 («autorizzato Guardiano»): il 14/11 quattro giri di questo esame dal PC hanno
        lasciato nel registro del server 4 righe CRITICAL «BUNKER: accesso NEGATO
        azione=stato_sistema» (la sessione inventata) e il Guardiano le ha contate come
        intrusioni, «6 stati anomali» e un Telegram ogni 10 minuti. `verifica_produzione` le sue
        le dichiara (`_dichiara_le_sonde`); questo esame no. Si pretende: l'ora del server si
        legge PRIMA della sonda Bunker, la finestra si dichiara DOPO, una volta sola, con lo
        stesso scrittore del giudice -- e le sonde admin e host, che non scrivono righe Bunker,
        restano fuori dalla finestra (larga quanto la sonda, non di piu')."""
        import verifica_produzione as vp
        eventi = []

        def finto_vivo(metodo, path, testate=None, timeout=25):
            eventi.append(("sonda", path, sorted(testate or {})))
            return 403

        def finta_ora():
            eventi.append(("ora",))
            return 1794700000

        def finta_dichiara(inizio):
            eventi.append(("dichiara", inizio))

        for modulo, nome, finto in ((ea, "_chiedi_vivo", finto_vivo), (vp, "_ora_del_server", finta_ora),
                                    (vp, "_dichiara_le_sonde", finta_dichiara),
                                    (ea, "PAUSA_VIVO_SEC", 0)):
            self.addCleanup(setattr, modulo, nome, getattr(modulo, nome))
            setattr(modulo, nome, finto)
        esatte = [("GET", "/api/admin/lettura", "g"), ("GET", "/api/bunker/stato", "g"),
                  ("GET", "/api/host/lettura", "g")]
        ea.letture_vive(esatte)
        finta = ("sonda", "/api/bunker/stato", ["X-Bunker-Session"])
        self.assertIn(finta, eventi, eventi)
        i = eventi.index(finta)
        self.assertEqual(eventi[i - 1], ("ora",), "l'ora del server va letta SUBITO prima: %s" % eventi)
        self.assertEqual(eventi[i + 1], ("dichiara", 1794700000), "dichiarata SUBITO dopo: %s" % eventi)
        self.assertEqual(sum(1 for e in eventi if e[0] == "dichiara"), 1, eventi)
        self.assertEqual(sum(1 for e in eventi if e[0] == "ora"), 1, eventi)


if __name__ == "__main__":
    unittest.main()
