"""Test HOLD prima del pagamento (fase162) + webhook conferma + ledger tassa (fase147) + sweep.
Chiude il buco: una prenotazione non pagata NON blocca piu' la stanza per sempre."""
import datetime
import hashlib
import hmac
import json
import shutil
import sqlite3
import tempfile
import time
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase162_pagamenti_pendenti import crea_pagamenti_pendenti
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (bombe a tempo del lotto D, 2026-10-10): il passato
# non si vende piu', e le date fisse di questo file si quotano con l'orologio del preventivo fermo
# al 1 gennaio 2026, prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()


SEG = b"h" * 32
HK = {"X-Host-Key": "hk"}
WHSEC = "whsec_test"


class TestModulo(unittest.TestCase):
    def setUp(self):
        self.clock = {"t": 1000}
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: self.clock["t"])
        self.p.inizializza_schema()

    def test_registra_conferma_scaduti(self):
        self.assertTrue(self.p.registra("R1", alloggio_id="casa", check_in="2027-01-10",
                                        check_out="2027-01-12", idem_key="k1", tassa_cents=800,
                                        comune="Roma", scadenza_ts=2000))
        self.assertEqual(self.p.info("R1")["stato"], "in_attesa")
        self.clock["t"] = 3000
        self.assertEqual(len(self.p.scaduti()), 1)              # scaduto e non pagato
        rec = self.p.conferma("R1")                             # paga
        self.assertEqual(rec["tassa_cents"], 800)
        self.assertEqual(rec["comune"], "Roma")
        self.assertEqual(self.p.info("R1")["stato"], "pagato")
        self.assertEqual(self.p.scaduti(), [])                  # pagato -> non piu' scaduto
        self.assertTrue(self.p.rimuovi("R1"))

    def test_stati_di_legge_tutti_i_record_degli_alloggi_chiesti_e_salta_i_nomi_rotti(self):
        """Voci 344 e 348: da qui il guadagno dell'host sa quali prenotazioni sono pagate. Un nome
        che non e' una stringa piena si salta: passato al database, ferma tutto il conto."""
        for rif, casa in (("R1", "casa"), ("R2", "casa"), ("R3", "mare"), ("R4", "altra")):
            self.assertTrue(self.p.registra(rif, alloggio_id=casa, check_in="2027-01-10",
                                            check_out="2027-01-12", idem_key="k" + rif,
                                            scadenza_ts=2000))
        self.assertIsNotNone(self.p.conferma("R2"))
        atteso = {"R1": {"stato": "in_attesa", "idem_key": "kR1"},
                  "R2": {"stato": "pagato", "idem_key": "kR2"},
                  "R3": {"stato": "in_attesa", "idem_key": "kR3"}}
        self.assertEqual(atteso, self.p.stati_di(["casa", "mare"]))
        self.assertEqual(atteso, self.p.stati_di([["altra"], "casa", {"a": 1}, "", None, "mare"]))
        for niente in (None, [], [""]):
            self.assertEqual({}, self.p.stati_di(niente))


class TestLeNottiConcluse(unittest.TestCase):
    """Voce 317: chi invita un host e' premiato dopo i giorni di soggiorno EFFETTIVI: si contano
    le notti pagate e gia' finite, di tutte le case dell'host. Un archivio che non si legge non
    e' «zero notti»: si grida, e il giro riprova."""

    OGGI = datetime.date(2027, 1, 20)

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()

    def _soggiorno(self, rif, entra, esce, *, casa="casa", host="h1", paga=True):
        self.assertTrue(self.p.registra(rif, alloggio_id=casa, check_in=entra, check_out=esce,
                                        idem_key="k" + rif, scadenza_ts=2000, host_id=host,
                                        corpo_json='{"stripe_cs": "cs_%s"}' % rif))
        if paga:
            self.assertIsNotNone(self.p.conferma(rif))

    def _notti(self, host="h1", vale=lambda *_a: True):
        return self.p.notti_concluse(host, self.OGGI, vale)

    def test_somma_le_notti_finite_di_tutte_le_case_dell_host(self):
        self.assertEqual(self._notti(), 0)
        self._soggiorno("R1", "2027-01-10", "2027-01-13")                     # 3
        self._soggiorno("R2", "2027-01-10", "2027-01-12", casa="mare")        # 2, stesse notti
        self._soggiorno("R3", "2027-01-19", "2027-01-20")                     # finisce oggi: 1
        self.assertEqual(self._notti(), 6)

    def test_chi_chiama_dice_quali_soggiorni_pagati_e_finiti_valgono(self):
        """La garanzia e la banca stanno in altri archivi: qui si chiede, un soggiorno alla volta,
        col suo riferimento e il suo corpo, e un «no» toglie solo le sue notti."""
        for rif, entra, esce in (("R1", "2027-01-10", "2027-01-13"),
                                 ("R2", "2027-01-14", "2027-01-16"),
                                 ("R3", "2027-01-18", "2027-01-21")):         # finisce domani
            self._soggiorno(rif, entra, esce)
        self._soggiorno("R4", "2027-01-01", "2027-01-05", paga=False)
        chiesti = []

        def solo_il_secondo(rif, corpo):
            chiesti.append((rif, corpo["stripe_cs"]))
            return rif == "R2"
        self.assertEqual(self._notti(vale=solo_il_secondo), 2)
        self.assertEqual(sorted(chiesti), [("R1", "cs_R1"), ("R2", "cs_R2")])
        self.assertEqual(self._notti(vale=lambda *_a: False), 0)

    def test_un_corpo_che_non_si_legge_ferma_il_conto_e_si_dice(self):
        """Senza il corpo non si sa se quei soldi sono contesi: ne' contati ne' saltati zitti."""
        self._soggiorno("R1", "2027-01-10", "2027-01-13")
        con = self.p._apri()
        with con:
            con.execute("UPDATE pendenti SET corpo_json='{tagliato' WHERE riferimento='R1'")
        with self.assertLogs("core_auto.pagamenti_pendenti", level="WARNING") as reg:
            with self.assertRaises(ValueError):
                self._notti()
        self.assertIn("punto: notti_concluse | riferimento: R1", reg.output[0])

    def test_non_conta_futuri_non_pagati_annullati_e_di_altri(self):
        self._soggiorno("R1", "2027-01-15", "2027-01-21")                     # finisce domani
        self._soggiorno("R2", "2027-01-01", "2027-01-05", paga=False)
        self._soggiorno("R3", "2027-01-01", "2027-01-05", host="h2")
        self._soggiorno("R4", "2027-01-05", "2027-01-09")
        self.assertTrue(self.p.marca_da_rimborsare("R4"))
        self._soggiorno("R5", "2027-01-05", "2027-01-08", casa="mare")
        self.assertTrue(self.p.marca_cancellata_host("R5"))
        # una riga vecchia senza il nome dell'host non fa giorni per nessuno
        self._soggiorno("R6", "2027-01-05", "2027-01-09", casa="senza", host="")
        self.assertEqual(self._notti(), 0)
        self.assertEqual(self._notti("h2"), 4)
        for nessuno in ("", None):
            self.assertEqual(self._notti(nessuno), 0)

    def test_una_carta_solo_bloccata_non_e_un_soggiorno_pagato(self):
        """Col blocco sulla carta la riga e' gia' «pagato» e i soldi non sono entrati: conta solo
        dopo l'incasso, mai se il blocco e' stato annullato."""
        self._soggiorno("R1", "2027-01-10", "2027-01-13")
        self.assertTrue(self.p.segna_blocco("R1", blocco_pi="pi_1", blocco_incassa_dal_ts=1500))
        self.assertEqual(self._notti(), 0)
        self.assertTrue(self.p.segna_blocco("R1", blocco_incassato_ts=1600))
        self.assertEqual(self._notti(), 3)
        self._soggiorno("R2", "2027-01-14", "2027-01-16")
        self.assertTrue(self.p.segna_blocco("R2", blocco_pi="pi_2", blocco_incassa_dal_ts=1500))
        self.assertTrue(self.p.segna_blocco("R2", blocco_annullato_ts=1600))
        self.assertEqual(self._notti(), 3)

    def test_una_data_rotta_non_conta_e_non_ferma_le_altre(self):
        self._soggiorno("R1", "2027-01-10", "2027-01-13")
        for rif, entra, esce in (("R2", "boh", "2027-01-05"), ("R3", "2027-01-09", "2027-01-05")):
            self._soggiorno(rif, "2027-01-01", "2027-01-05", casa=rif)
            con = self.p._apri()
            with con:
                con.execute("UPDATE pendenti SET check_in=?, check_out=? WHERE riferimento=?",
                            (entra, esce, rif))
        self.assertEqual(self._notti(), 3)

    def test_archivio_illeggibile_grida_mai_zero(self):
        con = self.p._apri()
        with con:
            con.execute("DROP TABLE pendenti")
        with self.assertRaises(sqlite3.Error):
            self._notti()


class TestUnaConfermaContesaNonSembraRiuscita(unittest.TestCase):
    """19/11 sera, sharp-edges (Trail of Bits) M1: se la scrittura «pagato» perdeva la gara 8
    volte di fila, `conferma` restituiva la riga con lo stato di prima ('in_attesa') -- la
    stessa risposta di una conferma RIUSCITA -- senza aver scritto niente. Il server andava
    avanti come se fosse pagata, e il giro delle scadenze poi liberava le date di un ospite che
    aveva pagato. D19: lo stato «impossibile» si costruisce a mano."""

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()
        self.p.registra("R9", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k9", scadenza_ts=2000)

    def test_dopo_otto_gare_perse_lo_dice(self):
        vero = self.p._apri

        class Contesa:                 # ogni «pagato» trova la riga cambiata nel frattempo
            def __init__(self, con):
                self.con = con

            def execute(self, sql, *a):
                if sql.lstrip().startswith("UPDATE pendenti SET stato='pagato'"):
                    return mock.Mock(rowcount=0)
                return self.con.execute(sql, *a)

            def __enter__(self):
                return self.con.__enter__()

            def __exit__(self, *e):
                return self.con.__exit__(*e)

            def close(self):
                return self.con.close()

        with mock.patch.object(self.p, "_apri", lambda: Contesa(vero())):
            rec = self.p.conferma("R9")
        self.assertTrue(rec.get("contesa"), rec)
        self.assertEqual("in_attesa", self.p.info("R9")["stato"])


class TestUnTitoloNonNascondeUnBloccoDaIncassare(unittest.TestCase):
    """19/11 sera, sharp-edges M6: `blocchi_aperti` cercava le parole «blocco_incassato_ts» /
    «blocco_annullato_ts» OVUNQUE nel testo del corpo, che contiene anche il titolo scelto
    dall'host. Un titolo con quella parola toglieva la prenotazione dal giro che incassa:
    l'autorizzazione scadeva, l'ospite non pagava e l'host non veniva pagato. Si cercano le
    CHIAVI del JSON (virgolette e due punti), che un testo dentro un valore non puo' imitare."""

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()

    def test_il_titolo_con_la_parola_non_toglie_il_blocco(self):
        for rif, titolo in (("R-t1", 'Casa blocco_incassato_ts'),
                            ("R-t2", 'Attico "blocco_annullato_ts": 1')):
            self.p.registra(rif, alloggio_id="casa", check_in="2027-01-10",
                            check_out="2027-01-12", idem_key="k-" + rif, scadenza_ts=2000,
                            corpo_json=json.dumps({"titolo": titolo}))
            self.assertTrue(self.p.segna_blocco(rif, blocco_pi="pi_" + rif))
        aperti = sorted(r["riferimento"] for r in self.p.blocchi_aperti())
        self.assertEqual(["R-t1", "R-t2"], aperti)

    def test_un_blocco_incassato_resta_fuori(self):
        self.p.registra("R-t3", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k3", scadenza_ts=2000,
                        corpo_json=json.dumps({"titolo": "Casa"}))
        self.p.segna_blocco("R-t3", blocco_pi="pi_3")
        self.p.segna_blocco("R-t3", blocco_incassato_ts=1500)
        self.assertEqual([], self.p.blocchi_aperti())

    def test_351_da_finire_solo_le_pagate_con_la_decisione_scritta(self):
        """Voce 351 (26/12): il giro orario finisce le cancellazioni rimaste a meta'. Le trova dalla
        decisione scritta; un titolo con quella parola non e' una decisione. Le piu' vecchie prima."""
        ora = [1000]
        p = crea_pagamenti_pendenti(":memory:", orologio=lambda: ora[0])
        p.inizializza_schema()
        for rif, titolo in (("R-b", "Casa"), ("R-a", "Casa"), ("R-chiusa", "Casa"),
                            ("R-attesa", "Casa"), ("R-titolo", '"cancellazione_decisa": 1')):
            ora[0] += 10
            p.registra(rif, alloggio_id="casa", check_in="2027-01-10", check_out="2027-01-12",
                       idem_key="k-" + rif, scadenza_ts=9000,
                       corpo_json=json.dumps({"titolo": titolo}))
            if rif != "R-attesa":
                self.assertTrue(p.conferma(rif), "PREMESSA: pagata")
            if rif != "R-titolo":
                self.assertTrue(p.segna_blocco(
                    rif, cancellazione_decisa={"giorni": 0, "ripensamento": False}), "PREMESSA")
        self.assertTrue(p.marca_da_rimborsare("R-chiusa"), "PREMESSA: gia' finita")
        self.assertEqual(["R-b", "R-a"], [r["riferimento"] for r in p.cancellazioni_da_finire()])
        self.assertEqual(["R-b"], [r["riferimento"] for r in p.cancellazioni_da_finire(limit=1)])


class TestUnBloccoNuovoNonEreditaIlVecchio(unittest.TestCase):
    """g9 (30/11): `segna_blocco` fonde i campi. Con un `blocco_pi` NUOVO restavano i segni del
    blocco vecchio ANNULLATO (con la sua finestra e il rimborso dovuto): il nuovo nasceva finito e
    il giro orario non lo incassava mai. Dopo un blocco annullato e mai incassato, un blocco nuovo
    comincia da capo; sopra un blocco incassato, lo stesso blocco ripetuto (ritentativo di Stripe)
    e un segno scritto senza `blocco_pi` non si cancella niente."""

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()
        self.p.registra("R-g9", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k-g9", scadenza_ts=2000,
                        corpo_json=json.dumps({"titolo": "Casa"}))
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_pi="pi_vecchio",
                                            blocco_incassa_dal_ts=1100))
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_annullato_ts=1200,
                                            blocco_rimborso_dovuto_cents=500))

    def _corpo(self):
        return json.loads(self.p.info("R-g9")["corpo_json"])

    def test_un_blocco_nuovo_comincia_da_capo(self):
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_pi="pi_nuovo",
                                            blocco_incassa_dal_ts=3000))
        dj = self._corpo()
        self.assertEqual(("pi_nuovo", 3000, None, None, "Casa"),
                         (dj.get("blocco_pi"), dj.get("blocco_incassa_dal_ts"),
                          dj.get("blocco_annullato_ts"), dj.get("blocco_rimborso_dovuto_cents"),
                          dj.get("titolo")), "%r" % (dj,))
        self.assertEqual(["R-g9"], [r["riferimento"] for r in self.p.blocchi_aperti()])

    def test_sopra_un_blocco_gia_incassato_l_incasso_non_si_cancella(self):
        # silent-failure-hunter 30/11: cancellando l'incasso del vecchio il giro incasserebbe
        # anche il nuovo e l'ospite pagherebbe due volte; resta com'era (g5-v1)
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_incassato_ts=1300))
        # g12 (1/12, chiude g9-v2): sopra un blocco incassato il nuovo non si scrive e lo dice
        self.assertFalse(self.p.segna_blocco("R-g9", blocco_pi="pi_nuovo"))
        dj = self._corpo()
        self.assertEqual(("pi_vecchio", 1300, 1200),
                         (dj.get("blocco_pi"), dj.get("blocco_incassato_ts"),
                          dj.get("blocco_annullato_ts")), "%r" % (dj,))
        self.assertEqual([], self.p.blocchi_aperti())

    def test_lo_stesso_blocco_ripetuto_non_cancella_niente(self):
        # gemello (ferrea 10): Stripe ritenta con lo STESSO pagamento
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_pi="pi_vecchio",
                                            blocco_incassa_dal_ts=1100))
        dj = self._corpo()
        self.assertEqual((1200, 500, 1100), (dj.get("blocco_annullato_ts"),
                                             dj.get("blocco_rimborso_dovuto_cents"),
                                             dj.get("blocco_incassa_dal_ts")), "%r" % (dj,))
        self.assertEqual([], self.p.blocchi_aperti())

    def test_un_segno_senza_blocco_pi_non_cancella_niente(self):
        self.assertTrue(self.p.segna_blocco("R-g9", blocco_incassato_ts=1300))
        dj = self._corpo()
        self.assertEqual(("pi_vecchio", 1200, 1300), (dj.get("blocco_pi"),
                                                      dj.get("blocco_annullato_ts"),
                                                      dj.get("blocco_incassato_ts")), "%r" % (dj,))


class TestIlPagamentoSiScriveSoloSeENOraQuelloLetto(unittest.TestCase):
    """g3 (29/11): `salva_stripe_session(..., pi_letto=)` confronta il pagamento letto da chi
    decide DENTRO la sua transazione. Senza, due webhook di pagamenti diversi nello stesso istante
    leggevano «nessuno» e il secondo cancellava il primo (misurato: 19 su 20 spariti; la gara vera
    sta in `test_fase83_server.TestUnPreventivoDaUnaSolaPaginaDiPagamento`). Qui il confronto da
    solo, perche' il giudice della CI accende questo file per fase162 (PR #362: il `return False`
    della riga nuova girato in `True` passava)."""

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()
        self.p.registra("R-g3", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k-g3", scadenza_ts=2000,
                        corpo_json=json.dumps({"titolo": "Casa"}))

    def _salvati(self):
        dj = json.loads(self.p.info("R-g3")["corpo_json"])
        return dj.get("stripe_cs"), dj.get("stripe_pi")

    def test_chi_ha_letto_prima_dell_altro_non_scrive(self):
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_a", "pi_A", pi_letto=""))
        self.assertFalse(self.p.salva_stripe_session("R-g3", "cs_b", "pi_B", pi_letto=""),
                         "UN ALTRO PAGAMENTO E' STATO SALVATO DOPO LA LETTURA E QUESTO DICE "
                         "«SALVATO»: chi chiama confermerebbe il secondo come se fosse il primo")
        self.assertEqual(("cs_a", "pi_A"), self._salvati(), "il primo pagamento e' stato toccato")

    def test_chi_ha_riletto_il_dato_fresco_scrive(self):
        self.p.salva_stripe_session("R-g3", "cs_a", "pi_A", pi_letto="")
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_b", "pi_B", pi_letto="pi_A"))
        self.assertEqual(("cs_b", "pi_B"), self._salvati())

    def test_lo_stesso_salvataggio_ritentato_resta_salvato(self):
        self.p.salva_stripe_session("R-g3", "cs_a", "pi_A", pi_letto="")
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_a", "pi_A", pi_letto=""),
                        "il ritentativo di Stripe dello STESSO pagamento non e' una gara")
        self.assertEqual(("cs_a", "pi_A"), self._salvati())

    def test_senza_pi_letto_resta_come_prima(self):
        self.p.salva_stripe_session("R-g3", "cs_a", "pi_A")
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_b", "pi_B"))
        self.assertEqual(("cs_b", "pi_B"), self._salvati())

    # g12 (1/12): il pagamento tenuto e' anche il blocco sulla carta segnato senza sessione salvata

    def test_g12_un_blocco_segnato_dopo_la_lettura_ferma_il_salvataggio(self):
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_pi="pi_BLK", blocco_incassa_dal_ts=5))
        self.assertFalse(self.p.salva_stripe_session("R-g3", "cs_b", "pi_B", pi_letto=""),
                         "UN BLOCCO E' STATO SEGNATO DOPO LA LETTURA E QUESTO DICE «SALVATO»: "
                         "il giro orario incasserebbe anche il blocco")
        self.assertEqual((None, None), self._salvati())

    def test_g12_chi_ha_letto_il_blocco_scrive(self):
        self.p.segna_blocco("R-g3", blocco_pi="pi_BLK", blocco_incassa_dal_ts=5)
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_a", "pi_BLK", pi_letto="pi_BLK"),
                        "il ritentativo di Stripe del blocco stesso non e' una gara")
        self.assertEqual(("cs_a", "pi_BLK"), self._salvati())

    def test_g12_il_blocco_non_si_segna_sopra_un_altro_pagamento(self):
        self.p.salva_stripe_session("R-g3", "cs_a", "pi_A", pi_letto="")
        self.assertFalse(self.p.segna_blocco("R-g3", blocco_pi="pi_BLK", blocco_incassa_dal_ts=5),
                         "BLOCCO SEGNATO SOPRA UN ALTRO PAGAMENTO: il giro orario lo incasserebbe")
        self.assertNotIn("blocco_pi", json.loads(self.p.info("R-g3")["corpo_json"]))

    def test_g12_il_blocco_si_segna_sul_suo_pagamento_e_sul_blocco_che_sostituisce(self):
        self.p.salva_stripe_session("R-g3", "cs_a", "pi_BLK", pi_letto="")
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_pi="pi_BLK", blocco_incassa_dal_ts=5))
        # g9: un blocco nuovo dopo quello vecchio, che `stripe_pi` nomina ancora
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_annullato_ts=7))
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_pi="pi_NUOVO", blocco_incassa_dal_ts=9))
        # il blocco aperto e' il pagamento tenuto anche se `stripe_pi` nomina ancora il vecchio
        self.assertTrue(self.p.salva_stripe_session("R-g3", "cs_b", "pi_NUOVO", pi_letto="pi_NUOVO"))
        # gli altri segni (senza `blocco_pi`) non guardano `stripe_pi`
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_incassato_ts=11))

    def test_g12_un_blocco_aperto_non_si_sostituisce(self):
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_pi="pi_BLK", blocco_incassa_dal_ts=5))
        self.assertFalse(self.p.segna_blocco("R-g3", blocco_pi="pi_ALTRO", blocco_incassa_dal_ts=5),
                         "UN BLOCCO APERTO E' STATO SOSTITUITO: nessuno lo incassera' ne' annullera'")
        self.assertTrue(self.p.segna_blocco("R-g3", blocco_incassato_ts=7))
        self.assertFalse(self.p.segna_blocco("R-g3", blocco_pi="pi_ALTRO", blocco_incassa_dal_ts=9),
                         "UN BLOCCO NUOVO SOPRA UNO INCASSATO: il giro lo incasserebbe due volte")
        self.assertEqual("pi_BLK", json.loads(self.p.info("R-g3")["corpo_json"])["blocco_pi"])

    def test_g12_il_pagamento_tenuto(self):
        from fase162_pagamenti_pendenti import pagamento_tenuto
        for corpo, atteso in (({}, ""), ({"stripe_pi": "pi_A"}, "pi_A"),
                              ({"blocco_pi": "pi_BLK"}, "pi_BLK"),
                              ({"stripe_pi": "pi_A", "blocco_pi": "pi_BLK"}, "pi_BLK"),
                              ({"stripe_pi": "pi_A", "blocco_pi": "pi_BLK",
                                "blocco_annullato_ts": 5}, "pi_A"),
                              ({"stripe_pi": "pi_A", "blocco_pi": "pi_BLK",
                                "blocco_incassato_ts": 5}, "pi_A"),
                              ({"blocco_pi": "pi_BLK", "blocco_annullato_ts": 5}, "pi_BLK"),
                              ({"stripe_pi": "", "blocco_pi": "pi_BLK"}, "pi_BLK"),
                              ({"blocco_pi": "non_un_pagamento"}, ""), ({"blocco_pi": 7}, ""),
                              ('{"blocco_pi": "pi_BLK"}', "pi_BLK"), ("{rotto", ""), (None, ""),
                              ("[1]", "")):
            self.assertEqual(atteso, pagamento_tenuto(corpo), "%r" % (corpo,))


class TestG3v4aIlPagamentoVeroDopoUnBloccoAnnullato(unittest.TestCase):
    """g3-v4a (3/12): un pagamento VERO che prende il posto di un blocco annullato (eccezione
    `dopo_blocco` del webhook) porta i soldi: il lettore del blocco lo dice «nessuno» (flusso di
    sempre) solo col segno `blocco_sostituito_ts`, scritto da `salva_stripe_session` nella stessa
    transazione. Un `stripe_pi` diverso SENZA il segno puo' essere un altro blocco non ancora
    segnato: soldi mai entrati. La strada intera sta in test_fase83_server `test_g3v4a_*`; qui
    i pezzi, perche' il giudice della CI accende questo file per fase162."""

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()
        self.p.registra("R-v4a", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k-v4a", scadenza_ts=2000,
                        corpo_json=json.dumps({"titolo": "Casa"}))

    def _corpo(self):
        return json.loads(self.p.info("R-v4a")["corpo_json"])

    def test_il_lettore(self):
        from fase162_pagamenti_pendenti import blocco_della_carta
        base = {"blocco_pi": "pi_BLK", "blocco_annullato_ts": 5}
        for extra, atteso in (({"stripe_pi": "pi_VERO", "blocco_sostituito_ts": 9}, "nessuno"),
                              ({"stripe_pi": "pi_VERO"}, "annullato"),
                              ({"stripe_pi": "pi_BLK", "blocco_sostituito_ts": 9}, "annullato"),
                              ({"stripe_pi": "", "blocco_sostituito_ts": 9}, "annullato"),
                              ({"stripe_pi": "cs_x", "blocco_sostituito_ts": 9}, "annullato"),
                              ({"stripe_pi": 7, "blocco_sostituito_ts": 9}, "annullato"),
                              ({"stripe_pi": "pi_VERO", "blocco_sostituito_ts": 0}, "annullato")):
            b = blocco_della_carta(dict(base, **extra))
            self.assertEqual(atteso, b["stato"], "%r" % (extra,))
            self.assertEqual("" if atteso == "nessuno" else "pi_BLK", b["pi"], "%r" % (extra,))
        self.assertEqual({"pi": "", "stato": "nessuno", "incassa_dal_ts": 0},
                         blocco_della_carta(dict(base, blocco_incassa_dal_ts=50,
                                                 stripe_pi="pi_VERO", blocco_sostituito_ts=9)))

    def test_il_pagamento_vero_su_un_blocco_annullato_lascia_il_segno(self):
        self.assertTrue(self.p.segna_blocco("R-v4a", blocco_pi="pi_BLK", blocco_annullato_ts=5))
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO",
                                                    pagamento_vero=True))
        self.assertEqual((1000, "pi_VERO"), (self._corpo().get("blocco_sostituito_ts"),
                                             self._corpo().get("stripe_pi")))

    def test_g3v4an7_pagamento_vero_gia_salvato_senza_segno_lo_riceve_al_ritentativo(self):
        # g3-v4a-n7 (6/12): pagina e pagamento vero salvati dal codice di PRIMA (senza segno), poi
        # Stripe riconsegna lo stesso evento: «gia' salvato» usciva prima del segno e il pagamento
        # restava «mai entrato» per il lettore. Stato costruito a mano (D19).
        from fase162_pagamenti_pendenti import blocco_della_carta
        self.assertTrue(self.p.segna_blocco("R-v4a", blocco_pi="pi_BLK", blocco_annullato_ts=5))
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO"))   # codice di prima
        self.assertEqual("annullato", blocco_della_carta(self._corpo())["stato"], "PREMESSA")
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO",
                                                    pagamento_vero=True))
        self.assertEqual(("nessuno", 1000), (blocco_della_carta(self._corpo())["stato"],
                                             self._corpo().get("blocco_sostituito_ts")),
                         "PAGAMENTO VERO GIA' SALVATO E ANCORA «MAI ENTRATO»: %r" % (self._corpo(),))

    def test_con_l_orologio_a_zero_il_segno_resta(self):
        # silent-failure-hunter 3/12: un segno 0 e' «assente» per il lettore
        from fase162_pagamenti_pendenti import blocco_della_carta
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 0)
        self.p.inizializza_schema()
        self.p.registra("R-v4a", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", idem_key="k-v4a", scadenza_ts=2000,
                        corpo_json=json.dumps({"titolo": "Casa"}))
        self.assertTrue(self.p.segna_blocco("R-v4a", blocco_pi="pi_BLK", blocco_annullato_ts=5))
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO", pagamento_vero=True))
        self.assertEqual("nessuno", blocco_della_carta(self._corpo())["stato"])

    def test_niente_segno_fuori_dal_caso(self):
        casi = (({"blocco_pi": "pi_BLK", "blocco_annullato_ts": 5}, "pi_VERO", False),
                ({"blocco_pi": "pi_BLK", "blocco_incassa_dal_ts": 5}, "pi_VERO", True),
                ({"blocco_pi": "pi_BLK", "blocco_annullato_ts": 5}, "pi_BLK", True),
                ({}, "pi_VERO", True))
        for blocco, pi, vero in casi:
            self.setUp()
            if blocco:
                self.assertTrue(self.p.segna_blocco("R-v4a", **blocco))
            self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", pi, pagamento_vero=vero))
            self.assertNotIn("blocco_sostituito_ts", self._corpo(), "%r" % ((blocco, pi, vero),))
            self.assertNotIn("blocco_sostituito_stato", self._corpo(), "%r" % ((blocco, pi, vero),))

    def test_g376_senza_dire_pagamento_vero_niente_segno(self):
        # giudice della CI sulla PR #376 (`pagamento_vero: bool = False`): i chiamanti che non lo
        # dicono non scrivono il segno su un blocco annullato -- il pagamento puo' essere un altro
        # blocco, soldi mai entrati
        from fase162_pagamenti_pendenti import blocco_della_carta
        self.assertTrue(self.p.segna_blocco("R-v4a", blocco_pi="pi_BLK", blocco_annullato_ts=5))
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_ALTRO"))
        self.assertEqual((None, "annullato"), (self._corpo().get("blocco_sostituito_ts"),
                                               blocco_della_carta(self._corpo())["stato"]))

    def test_g3v4ar1_il_segno_porta_lo_stato_di_quell_istante(self):
        # g3-v4a-r1: la conferma decide da qui se una chiusura e' arrivata DOPO il segno (e allora
        # ha gia' reso i soldi) o prima (e allora li rende lei)
        for stato in ("pagato", "rimborsato", "in_attesa"):
            self.setUp()
            self.assertTrue(self.p.segna_blocco("R-v4a", blocco_pi="pi_BLK", blocco_annullato_ts=5))
            if stato == "pagato":
                self.assertIsNotNone(self.p.conferma("R-v4a"))
            elif stato == "rimborsato":
                self.assertTrue(self.p.marca_da_rimborsare("R-v4a"))
            self.assertEqual(stato, self.p.info("R-v4a")["stato"], "PREMESSA")
            self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO",
                                                        pagamento_vero=True))
            self.assertEqual((1000, stato), (self._corpo().get("blocco_sostituito_ts"),
                                             self._corpo().get("blocco_sostituito_stato")))

    def test_g3v4ar2_il_segno_dello_sconto_si_scrive_una_volta_sola(self):
        # g3-v4a-r2: chi arriva secondo lo sa (False) e il primo segno resta
        self.assertIs(True, self.p.segna_blocco("R-v4a", sconto_host_ts=7, solo_se_assente=True))
        self.assertIs(False, self.p.segna_blocco("R-v4a", sconto_host_ts=9, solo_se_assente=True))
        self.assertEqual(7, self._corpo().get("sconto_host_ts"))
        # senza l'opzione il comportamento di sempre (scrive, idempotente)
        self.assertIs(True, self.p.segna_blocco("R-v4a", sconto_host_ts=9))
        self.assertEqual(9, self._corpo().get("sconto_host_ts"))

    def test_g377_lo_stesso_pagamento_vero_consegnato_due_volte_resta_gia_salvato(self):
        # giudice della CI sulla PR #377 (fase162:344, `and` -> `or`, due punti): Stripe consegna
        # lo stesso evento due volte e tutte e due le consegne hanno letto il pagamento tenuto prima
        # che la prima scrivesse. La seconda trova la stessa pagina e lo stesso pagamento: e' «gia'
        # salvato» (True), non «un altro ha scritto in mezzo» (False), anche se dice pagamento vero.
        from fase162_pagamenti_pendenti import pagamento_tenuto
        for blocco in ({}, {"blocco_pi": "pi_BLK", "blocco_annullato_ts": 5}):
            self.setUp()
            if blocco:
                self.assertTrue(self.p.segna_blocco("R-v4a", **blocco), "PREMESSA")
            letto = pagamento_tenuto(self._corpo())      # cio' che le due consegne hanno letto
            for consegna in (1, 2):
                self.assertIs(True, self.p.salva_stripe_session(
                    "R-v4a", "cs_v", "pi_VERO", pi_letto=letto, pagamento_vero=True),
                    "consegna %d con %r: %r" % (consegna, blocco, self._corpo()))

    def test_g377_il_pagamento_arrivato_dopo_la_pagina_si_salva(self):
        # giudice della CI sulla PR #377 (fase162:347, `is` -> `is not`): la pagina salvata prima
        # senza pagamento (`pi` assente), poi lo stesso evento col `pi_`: senza salvarlo il
        # rimborso automatico non sa quale pagamento restituire
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v"))
        self.assertNotIn("stripe_pi", self._corpo(), "PREMESSA")
        self.assertTrue(self.p.salva_stripe_session("R-v4a", "cs_v", "pi_VERO"))
        self.assertEqual(("cs_v", "pi_VERO"), (self._corpo().get("stripe_cs"),
                                               self._corpo().get("stripe_pi")))


class TestLHoldDuraAlmenoQuantoLaPaginaDiPagamento(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    La pagina di pagamento di Stripe vive ALMENO trenta minuti: e' il minimo che Stripe
    accetta per `expires_at` (fase85_pagamenti_stripe.py, `max(1800, ...)`). L'hold della
    stanza invece scadeva molto prima (`HOLD_SECONDI_DEFAULT`, «urgenza tipo Agoda»). Nella
    finestra fra le due scadenze la macchina LIBERAVA le date, toglieva il payout e mandava
    all'ospite «nessun addebito e' stato effettuato, riprova» — mentre lui poteva ancora
    pagare sulla pagina aperta. Il codice ha la rete (riblocco, o ordine di RIMBORSO a mano)
    ma e' un cliente che puo' pagare due volte e un rimborso manuale. Il fondatore ha scelto
    «la cosa giusta» il 2026-09-14: la stanza resta bloccata almeno quanto la pagina.
    Censimento «porta per un uomo solo», fronte Stripe, caso (c)."""

    MINIMO_STRIPE_SEC = 1800     # fase85: `scade_sec = max(1800, ...)`, il minimo di Stripe

    def setUp(self):
        self.clock = {"t": 1000}
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: self.clock["t"])
        self.p.inizializza_schema()
        self.assertTrue(self.p.registra("R-hold", alloggio_id="casa", check_in="2027-01-10",
                                        check_out="2027-01-12", idem_key="k-hold"),
                        "misura non valida: l'hold non e' stato registrato")

    def test_un_istante_prima_della_scadenza_della_pagina_la_stanza_e_ANCORA_bloccata(self):
        self.clock["t"] = 1000 + self.MINIMO_STRIPE_SEC - 1
        self.assertEqual(
            [r["riferimento"] for r in self.p.scaduti()], [],
            "l'hold e' gia' scaduto mentre la pagina di pagamento Stripe e' ancora aperta: "
            "le date vengono liberate e l'ospite riceve «nessun addebito» mentre puo' "
            "ancora pagare")

    def test_dopo_la_scadenza_della_pagina_la_stanza_si_libera(self):
        """L'altra direzione (D18 punto 2): l'hold non deve diventare eterno."""
        self.clock["t"] = 1000 + 2 * self.MINIMO_STRIPE_SEC
        self.assertEqual([r["riferimento"] for r in self.p.scaduti()], ["R-hold"],
                         "l'hold non scade mai: la stanza resta bloccata per sempre")


class TestIlWebhookNonDiceMaiGestitoSeNoiAbbiamoFallito(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    Stripe legge il 2xx come «gestito, non riprovare MAI piu'». `_conferma_pagamento`
    finiva in un `except Exception: logger.warning(... ignorata)` e il webhook non guardava
    il suo ritorno: se qualcosa esplodeva da noi (archivio bloccato, disco pieno) la
    risposta era 200 lo stesso — il cliente aveva pagato, i nostri conti dicevano niente,
    e Stripe non lo avrebbe mai piu' rimandato. In piu' era un WARNING, e il Guardiano
    legge solo gli ERROR: nemmeno lui lo vedeva. E un evento gia' elaborato, riconsegnato
    a 48 ore, veniva rifatto da capo. Censimento «porta per un uomo solo», fronte Stripe.
    """

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db",
            db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db", db_pendenti=f"{d}/p.db",
            db_tassa_comunale=f"{d}/tc.db", db_eventi_stripe=f"{d}/evt.db",
            file_referral=f"{d}/ref.json", commissione_bps=1500, stripe_webhook_secret=WHSEC))
        self.sis.concierge._link = lambda dati: "https://pay/" + str(dati.get("riferimento", ""))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa", "titolo": "C",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "tassa_pp_notte_cents": 200}, HK)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa", "da": "2027-02-01",
               "a": "2027-02-28", "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa",
                      "check_in": "2027-02-10", "check_out": "2027-02-12", "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "o@x.it"})
        self.rif = b["riferimento"]
        self.assertEqual(self.sis.pagamenti_pendenti.info(self.rif)["stato"], "in_attesa",
                         "misura non valida: l'hold non e' in attesa")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    def _webhook(self, evt_id):
        payload = json.dumps({"id": evt_id, "type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": self.rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
        return self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})

    def test_se_la_conferma_ESPLODE_da_noi_il_webhook_risponde_503_e_l_evento_resta_da_elaborare(self):
        pp = self.sis.pagamenti_pendenti

        def esplode(*a, **k):
            raise RuntimeError("archivio bloccato (guasto iniettato)")
        pp.conferma = esplode
        s, c = self._webhook("evt_guasto_1")
        self.assertEqual(s, 503,
                         "la conferma e' esplosa da noi e il webhook ha risposto %s %r: Stripe "
                         "legge «gestito» e non rimanda MAI piu' l'evento — il cliente ha pagato "
                         "e i conti restano vuoti" % (s, c))
        self.assertFalse(self.sis.eventi_stripe.elaborato("evt_guasto_1"),
                         "l'evento e' segnato ELABORATO mentre la conferma non e' avvenuta")

    def test_lo_stesso_evento_consegnato_DUE_volte_conferma_UNA_volta_sola(self):
        pp = self.sis.pagamenti_pendenti
        vera = pp.conferma
        conteggio = {"n": 0}

        def contata(*a, **k):
            conteggio["n"] += 1
            return vera(*a, **k)
        pp.conferma = contata
        s1, _ = self._webhook("evt_doppio_1")
        self.assertEqual(s1, 200, "misura non valida: la prima consegna non e' andata")
        self.assertEqual(conteggio["n"], 1, "misura non valida: la prima consegna non ha confermato")
        s2, c2 = self._webhook("evt_doppio_1")
        self.assertEqual(s2, 200, "la riconsegna di un evento gia' gestito deve dire 200: %r" % (c2,))
        self.assertEqual(conteggio["n"], 1,
                         "lo stesso evento consegnato due volte ha rifatto la conferma da capo: "
                         "l'archivio di fase204 sa che era gia' elaborato e nessuno glielo chiede")


class TestFlussoHold(unittest.TestCase):
    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db",
            db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db", db_pendenti=f"{d}/p.db",
            db_tassa_comunale=f"{d}/tc.db", file_referral=f"{d}/ref.json",
            commissione_bps=1500, stripe_webhook_secret=WHSEC))
        # forza un payment_url (simula Stripe configurato) -> attiva l'HOLD
        self.sis.concierge._link = lambda dati: "https://pay/" + str(dati.get("riferimento", ""))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa", "titolo": "C",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "tassa_pp_notte_cents": 200}, HK)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa", "da": "2027-02-01",
               "a": "2027-02-28", "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    def _book(self):
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa",
                      "check_in": "2027-02-10", "check_out": "2027-02-12", "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "o@x.it"})
        return b

    def test_book_va_in_attesa_pagamento(self):
        b = self._book()
        self.assertEqual(b["stato"], "in_attesa_pagamento")     # NON confermata finche' non paga
        self.assertTrue(b.get("payment_url"))
        rec = self.sis.pagamenti_pendenti.info(b["riferimento"])
        self.assertEqual(rec["stato"], "in_attesa")
        self.assertEqual(rec["tassa_cents"], 800)               # 200*2*2

    def test_webhook_conferma_e_registra_tassa(self):
        b = self._book()
        rif = b["riferimento"]
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
        # il body deve essere il payload GREZZO (la firma e' sul body grezzo)
        s, _ = self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})
        self.assertEqual(s, 200)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "pagato")
        self.assertEqual(self.sis.tassa_comunale.totale_riscosso("Roma"), 800)  # ledger

    def test_sweep_libera_lhold_non_pagato(self):
        b = self._book()
        rif = b["riferimento"]
        # simulo lo sweeper: forzo la scadenza nel passato e libero come fa il thread
        pp = self.sis.pagamenti_pendenti
        # riapro con scadenza passata: registro un record gia' scaduto e lo libero
        for rec in [pp.info(rif)]:
            self.sis.inventario.rilascia(rec["alloggio_id"], rec["check_in"], rec["check_out"],
                                         idem_key=rec["idem_key"])
            pp.rimuovi(rif)
        # le date sono di nuovo prenotabili
        _, q2 = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa",
                       "check_in": "2027-02-10", "check_out": "2027-02-12", "party": 1})
        self.assertEqual(q2.get("quote_token") is not None, True)


class TestBuchiDiMutazione(unittest.TestCase):
    """LE GUARDIE NATE DALLA MUTAZIONE DEL 2026-08-05 SU `fase162_pagamenti_pendenti`.

    Il modulo tiene i PAGAMENTI IN ATTESA: soldi di un ospite gia' impegnati e non ancora
    incassati, le date bloccate, la penale dell'host, il prospetto della tariffa tecnica.

    LA MISURA, in due passi come impone il metodo (i numeri sono letti dai comandi):
      PASSO 1   3 killer veloci   82 provati ·  7 uccisi · 75 sopravvissuti  <- CANDIDATI
      PASSO 2  11 sorveglianti    82 provati · 55 uccisi · 27 SOPRAVVISSUTI  <- buchi veri
    **Quarantotto candidati erano falsi**: sarebbero diventati quarantotto guardie inutili
    scritte per difendere punti gia' difesi. E' tutta li' la ragione del passo 2.

    ⛔ INSIEME KILLER DICHIARATO, con il motivo di ogni esclusione (D18 punto 3):
      · fuori `test_mutation_money` — rompe LUI STESSO questo file con la propria traccia:
        due processi che mutano lo stesso file di produzione insieme;
      · fuori `test_pipeline_ci` — lo nomina in due commenti e non ne esercita una riga:
        un sorvegliante di carta, che consuma tempo e non vede niente.

    ⛔ IL DENOMINATORE VERO E' 113, NON 82. Lo strumento rinuncia su 31 punti e da oggi lo
    DICHIARA: 8 operatori a cavallo di due righe, 14 dentro confronti a catena, 9 che non sa
    rompere (`is`, `is not`, `in`, `not in`). Fra questi ultimi c'e' il cancello di
    `conferma`, `r["stato"] not in _AMMESSI["pagato"]`: **il cancello che decide se un
    pagamento puo' essere scritto**. Nessun mutante lo tocchera' mai, quindi la sua guardia
    e' scritta a mano, col guasto iniettato (in fondo a questa classe).
    ⛔ Il numero di riga non si scrive piu' qui: era «la riga 263», ed e' invecchiato il
    2026-08-26 quando la whitelist e' passata a derivare da fase199. Si nomina il cancello,
    non le sue coordinate — un riferimento che porta una cifra prima o poi mente (S17).

    Ogni guardia dichiara nel nome la riga che sorveglia.
    """

    def setUp(self):
        self.clock = {"t": 1000}
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: self.clock["t"])
        self.p.inizializza_schema()

    def _grezzo(self, **campi):
        """Inserisce una riga SALTANDO le validazioni del modulo.

        Serve a costruire lo STATO IMPOSSIBILE che il codice sano si rifiuta di creare —
        un record con riferimento vuoto, o senza alloggio. Senza questo, i controlli
        d'ingresso non si possono nemmeno raggiungere e restano codice difensivo mai
        eseguito: la D19 dice che lo stato impossibile si costruisce a mano ADESSO, quando
        costa tre righe, invece di scoprire il giorno del disastro che quel ramo era rotto.
        """
        d = {"riferimento": "X", "alloggio_id": "casa", "check_in": "2027-01-10",
             "check_out": "2027-01-12", "idem_key": "", "tassa_cents": 0, "comune": "",
             "host_id": "", "email": "", "quote_token": "", "corpo_json": "",
             "scadenza_ts": 10 ** 9, "stato": "in_attesa", "promemoria_ts": 0,
             "creato_ts": 1000}
        d.update(campi)
        con = self.p._apri()
        try:
            with con:
                con.execute(
                    "INSERT INTO pendenti (riferimento, alloggio_id, check_in, check_out, "
                    "idem_key, tassa_cents, comune, host_id, email, quote_token, corpo_json, "
                    "scadenza_ts, stato, promemoria_ts, creato_ts) VALUES (:riferimento,"
                    ":alloggio_id,:check_in,:check_out,:idem_key,:tassa_cents,:comune,"
                    ":host_id,:email,:quote_token,:corpo_json,:scadenza_ts,:stato,"
                    ":promemoria_ts,:creato_ts)", d)
        finally:
            con.close()

    def _rompi_tabella(self):
        """Toglie la tabella da sotto i piedi: e' il modo di far fallire una lettura DAVVERO,
        invece di fingere un errore. Serve alle guardie sui rami `except`, che devono
        registrare la CAUSA e non solo il fatto."""
        con = self.p._apri()
        try:
            with con:
                con.execute("DROP TABLE pendenti")
        finally:
            con.close()

    # ── registra (l'ingresso: da qui nasce ogni pagamento in attesa) ──────────────────────

    def test_riga105_un_booleano_non_e_una_tassa_di_soggiorno(self):
        # `tassa_cents=True` e' un errore di chiamata, non un importo. In Python True vale 1:
        # senza il controllo sui booleani il comune incasserebbe 1 centesimo inventato.
        self.p.registra("R1", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", tassa_cents=True)
        self.assertEqual(0, self.p.info("R1")["tassa_cents"],
                         "un booleano e' stato scritto come tassa di soggiorno: vale 1 "
                         "centesimo, e nessuno lo ha mai deciso")

    def test_riga119_il_gettone_del_preventivo_e_il_corpo_arrivano_INTERI(self):
        # `str(quote_token or "")` con `and` al posto di `or` scriverebbe SEMPRE stringa
        # vuota: il preventivo firmato e il corpo della prenotazione sparirebbero, e con
        # loro la prova di cosa era stato promesso al cliente.
        self.p.registra("R2", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", quote_token="qt_firmato_123",
                        corpo_json='{"prezzo_cents": 12000}')
        rec = self.p.info("R2")
        self.assertEqual("qt_firmato_123", rec["quote_token"],
                         "il gettone del preventivo e' stato azzerato: sparisce la prova "
                         "del prezzo promesso")
        self.assertIn("12000", rec["corpo_json"],
                      "il corpo della prenotazione e' stato azzerato")

    # ── da_approvare (il pannello dell'host) ─────────────────────────────────────────────

    def test_riga126_un_host_senza_nome_non_vede_le_richieste_di_tutti(self):
        self._grezzo(riferimento="A1", stato="in_attesa_host", host_id="")
        self.assertEqual([], self.p.da_approvare(""),
                         "con host_id vuoto il pannello mostra le richieste dei record "
                         "SENZA host: un host vedrebbe prenotazioni che non sono sue")

    # ── salva_stripe_session (l'aggancio al pagamento vero) ──────────────────────────────

    def test_riga142_un_riferimento_vuoto_non_aggancia_nessuna_sessione(self):
        self._grezzo(riferimento="", alloggio_id="casa")
        self.assertFalse(self.p.salva_stripe_session("", "cs_test_1"),
                         "una sessione Stripe e' stata agganciata a un record col "
                         "riferimento VUOTO: da li' in poi il pagamento e' attribuito a "
                         "una prenotazione che non si sa quale sia")

    def test_riga143_solo_un_id_di_sessione_VERO_viene_salvato(self):
        self.p.registra("R3", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12")
        self.assertFalse(self.p.salva_stripe_session("R3", "pi_non_e_una_sessione"),
                         "un id che non e' una sessione Stripe (`cs_...`) e' stato accettato: "
                         "lo shadow-check contabile andrebbe a interrogare Stripe con un "
                         "identificativo sbagliato")
        self.assertNotIn("pi_non_e_una_sessione", self.p.info("R3")["corpo_json"])

    def test_riga154_agganciare_la_sessione_NON_cancella_il_resto_del_corpo(self):
        # Il docstring del metodo promette «merge, MAI sovrascrive il resto». Senza questa
        # guardia quella promessa non era verificata da nessuno: con `and` al posto di `or`
        # il corpo veniva riscritto da zero e il prezzo promesso al cliente spariva.
        self.p.registra("R4", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", corpo_json='{"prezzo_cents": 9900}')
        self.assertTrue(self.p.salva_stripe_session("R4", "cs_test_4"))
        corpo = self.p.info("R4")["corpo_json"]
        self.assertIn("9900", corpo,
                      "agganciando la sessione Stripe il resto del corpo e' stato "
                      "CANCELLATO: sparisce il prezzo concordato, e resta solo l'id Stripe")
        self.assertIn("cs_test_4", corpo)

    def test_riga163_gli_accenti_restano_leggibili_nel_corpo(self):
        self.p.registra("R5", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", corpo_json='{"citta": "Città di Roma"}')
        self.assertTrue(self.p.salva_stripe_session("R5", "cs_test_5"))
        self.assertIn("Città", self.p.info("R5")["corpo_json"],
                      "il corpo e' stato riscritto con gli accenti in codice (\\uXXXX): il "
                      "contenuto e' lo stesso ma chi legge il record a mano non lo capisce")

    def test_PR312_FB5_il_pagamento_aspetta_lo_sweeper_che_sta_finendo_la_scadenza(self):
        # Con la scadenza ancora «da finire» la conferma NON scrive: dice al chiamante di
        # aspettare (503, Stripe ritenta). Scrivere adesso farebbe cancellare allo sweeper la
        # garanzia e il bonifico di un pagamento appena arrivato.
        self._grezzo(riferimento="R_FB5", stato="scaduto")
        con = self.p._apri()
        try:
            with con:
                con.execute("UPDATE pendenti SET scadenza_da_finire=1 WHERE riferimento='R_FB5'")
        finally:
            con.close()
        esito = self.p.conferma("R_FB5")
        self.assertIs(True, esito.get("attendi_sweeper"))
        self.assertEqual("scaduto", self.p.info("R_FB5")["stato"])

    # ── pezzo 3 della PR #312 (13/11): i quattro sopravvissuti del giudice sul diff ──────

    def test_PR312_l_ora_di_nascita_del_record_si_rilegge_VERA(self):
        # `int(g("creato_ts", 0) or 0)` con `and` al posto di `or` rilegge SEMPRE 0: ogni
        # record sembrerebbe nato nel 1970, e chi ordina o pulisce per eta' sbaglia tutto.
        self.clock["t"] = 1_700_000_123
        self.p.registra("R_ETA", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12")
        self.assertEqual(1_700_000_123, self.p.info("R_ETA")["creato_ts"])

    def test_PR312_un_pagamento_tardivo_tiene_gli_accenti_leggibili_nel_corpo(self):
        # conferma su 'scaduto' riscrive il corpo col segno «pagamento_tardivo»: con
        # ensure_ascii=True gli accenti diventerebbero \\uXXXX nel corpo salvato.
        self._grezzo(riferimento="R_TARD", stato="scaduto",
                     corpo_json='{"citta": "Città di Roma"}')
        prima = self.p.conferma("R_TARD")
        self.assertEqual("scaduto", prima["stato"])              # premessa: ramo del tardivo
        corpo = self.p.info("R_TARD")["corpo_json"]
        self.assertIn("da_finire", corpo)
        self.assertIn("Città di Roma", corpo)

    def test_PR312_scadenza_finita_rifiuta_un_riferimento_che_non_e_testo(self):
        # Con `or` al posto di `and` il numero 123 passerebbe il controllo e SQLite lo
        # confronterebbe come testo con il record «123»: il segno «da finire» sparirebbe
        # per una chiamata sbagliata, e lo sweeper non finirebbe piu' quella scadenza.
        self._grezzo(riferimento="123", stato="scaduto")
        con = self.p._apri()
        try:
            with con:
                con.execute("UPDATE pendenti SET scadenza_da_finire=1 WHERE riferimento='123'")
        finally:
            con.close()
        self.assertIs(False, self.p.scadenza_finita(123))
        self.assertIs(False, self.p.scadenza_finita(None))       # False, non un «vero» qualsiasi
        self.assertEqual(["123"], [r["riferimento"] for r in self.p.scaduti_da_finire()])

    def test_riga166_se_l_aggancio_fallisce_si_registra_la_CAUSA(self):
        self._rompi_tabella()
        with self.assertLogs("core_auto", level="WARNING") as reg:
            self.assertFalse(self.p.salva_stripe_session("R6", "cs_test_6"))
        self.assertTrue(any(r.exc_info for r in reg.records),
                        "il fallimento e' stato registrato SENZA la causa: nel registro "
                        "resta «e' fallita» e non si sa perche', che e' l'osservabile debole "
                        "che la regola ferrea 9 vieta")

    # ── cerca_prenotazioni (la ricerca operativa dell'admin) ─────────────────────────────

    def test_riga176_due_caratteri_bastano_a_cercare(self):
        self.p.registra("AB1", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12")
        self.assertEqual(1, self.p.cerca_prenotazioni("AB")["totale"],
                         "con due caratteri la ricerca non trova piu' niente: chi cerca una "
                         "prenotazione col codice corto crede che non esista")

    def test_riga178_un_limite_assurdo_non_svuota_il_tetto_della_ricerca(self):
        # UNDICI record col prefisso `ZZ` (due caratteri: la ricerca ne pretende almeno due,
        # e con uno solo questa prova non esercitava affatto il limite). Il tetto sano e' 10:
        # se il limite assurdo passasse, uscirebbero tutti e undici.
        for i in range(11):
            self.p.registra("ZZ%02d" % i, alloggio_id="casa", check_in="2027-01-10",
                            check_out="2027-01-12")
        self.assertEqual(10, len(self.p.cerca_prenotazioni("ZZ", limit=999)["prenotazioni"]),
                         "un limite di 999 e' stato preso per buono: la pagina admin prova a "
                         "disegnare tutto il database in un colpo solo")

    def test_riga179_uno_scostamento_assurdo_non_nasconde_i_risultati(self):
        self.p.registra("Y1", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12")
        self.assertEqual(1, len(self.p.cerca_prenotazioni("Y1", offset=10 ** 7)["prenotazioni"]),
                         "uno scostamento fuori scala e' stato preso per buono: la ricerca "
                         "risponde «nessun risultato» su una prenotazione che esiste")

    def test_riga191_se_la_ricerca_fallisce_si_registra_la_CAUSA(self):
        self._rompi_tabella()
        with self.assertLogs("core_auto", level="WARNING") as reg:
            self.assertEqual({"prenotazioni": [], "totale": 0},
                             self.p.cerca_prenotazioni("abc"))
        self.assertTrue(any(r.exc_info for r in reg.records),
                        "la ricerca fallita non dice PERCHE': l'admin vede «nessun "
                        "risultato» e nessuno sa che il database non ha risposto")

    def test_riga199_la_ricerca_restituisce_l_host_VERO(self):
        self.p.registra("H1", alloggio_id="casa", check_in="2027-01-10",
                        check_out="2027-01-12", host_id="host_42")
        trovate = self.p.cerca_prenotazioni("H1")["prenotazioni"]
        self.assertEqual("host_42", trovate[0]["host_id"],
                         "l'host della prenotazione esce sempre VUOTO dalla ricerca: chi "
                         "cerca non sa piu' di chi sia la casa")

    # ── notti_per_alloggio (il conto DAC7 verso il fisco) ────────────────────────────────

    def test_riga224_se_il_conto_DAC7_fallisce_si_registra_la_CAUSA(self):
        self._rompi_tabella()
        with self.assertLogs("core_auto", level="WARNING") as reg:
            self.assertEqual({}, self.p.notti_per_alloggio("host_1", 2027))
        self.assertTrue(any(r.exc_info for r in reg.records),
                        "il conto delle notti verso il fisco e' fallito in silenzio sulla "
                        "causa: si dichiarerebbe zero senza sapere che non si e' letto nulla")

    def test_riga236_un_soggiorno_di_ZERO_notti_non_entra_nel_conto_fiscale(self):
        # check_in == check_out: zero notti. Col guasto la prenotazione viene contata come
        # locazione (pren += 1, notti += 0): il numero di locazioni dichiarato al fisco sale
        # senza che nessuno abbia dormito una notte.
        self._grezzo(riferimento="D1", stato="pagato", host_id="host_9",
                     check_in="2027-03-01", check_out="2027-03-01")
        self.assertEqual({}, self.p.notti_per_alloggio("host_9", 2027),
                         "un soggiorno di zero notti e' finito nel conto DAC7: il numero di "
                         "locazioni dichiarato al fisco non corrisponde alla realta'")

    # ── conferma (il momento in cui il pagamento diventa vero) ───────────────────────────

    def test_riga253_un_riferimento_vuoto_non_conferma_nessun_pagamento(self):
        self._grezzo(riferimento="", alloggio_id="casa", stato="in_attesa")
        self.assertIsNone(self.p.conferma(""),
                          "una conferma di pagamento e' stata attribuita al record col "
                          "riferimento VUOTO: il pagamento di qualcuno marca 'pagato' una "
                          "riga che non e' la sua")

    # ── marca_cancellata_host (la penale dell'host) ──────────────────────────────────────

    def test_riga397_cancellare_una_prenotazione_INESISTENTE_non_esplode(self):
        # Col guasto (`r or r["corpo_json"]`) su un record inesistente si legge dentro None:
        # eccezione al posto di un False, dentro il percorso che applica la PENALE all'host.
        try:
            esito = self.p.marca_cancellata_host("mai_esistita", penale_cents=5000)
        except Exception as e:
            self.fail("cancellare una prenotazione inesistente ESPLODE (%r): il chiamante "
                      "non riceve un «no», riceve un errore, e il percorso della penale si "
                      "interrompe a meta'" % (e,))
        self.assertFalse(esito, "ha detto di aver cancellato una prenotazione inesistente")

    def test_F1_con_da_stato_cancella_SOLO_se_lo_stato_e_ancora_quello_letto(self):
        # Pacco 4, parte B, F1 (29/10): l'host decide penale e rimborso su uno stato letto; se nel
        # mezzo l'ospite paga, il CAS non deve passare sul 'pagato' con le decisioni di 'in_attesa'
        self._grezzo(riferimento="F1", alloggio_id="casa", stato="pagato")
        self.assertIs(self.p.marca_cancellata_host("F1", 0, da_stato="in_attesa"), False,
                      "cancellata come 'in_attesa' una prenotazione gia' PAGATA")
        self.assertEqual("pagato", self.p.info("F1")["stato"])
        # D19: uno stato CHIUSO passato come «letto» non riapre il CAS (senza il controllo su
        # `_AMMESSI` la WHERE diventerebbe `stato IN ('rimborsato')` e scriverebbe)
        self._grezzo(riferimento="F1c", alloggio_id="casa", stato="rimborsato")
        self.assertIs(self.p.marca_cancellata_host("F1c", 0, da_stato="rimborsato"), False,
                      "una prenotazione gia' RIMBORSATA e' diventata 'cancellata_host'")
        self.assertEqual("rimborsato", self.p.info("F1c")["stato"])
        self.assertIs(self.p.marca_cancellata_host("F1", 1500, da_stato="pagato"), True)
        self.assertEqual("cancellata_host", self.p.info("F1")["stato"])

    # ── attivi_per_alloggio / attivi_multi (il calendario dell'host) ─────────────────────

    def test_riga431_un_alloggio_senza_nome_non_apre_il_calendario_di_nessuno(self):
        self._grezzo(riferimento="C1", alloggio_id="", scadenza_ts=10 ** 9)
        self.assertEqual([], self.p.attivi_per_alloggio(""),
                         "con l'alloggio vuoto il calendario mostra i blocchi dei record "
                         "SENZA alloggio: date segnate occupate su una casa sbagliata")

    def test_riga450_uno_slug_vuoto_non_entra_nella_ricerca_multipla(self):
        self._grezzo(riferimento="C2", alloggio_id="", scadenza_ts=10 ** 9)
        self.assertEqual({}, self.p.attivi_multi([""]),
                         "uno slug vuoto e' stato interrogato lo stesso: il calendario "
                         "multi-alloggio si porta dentro record che non appartengono a "
                         "nessuna delle case chieste")

    # ── pulisci_vecchi (la pulizia dei record chiusi) ────────────────────────────────────

    def test_riga474_un_orario_booleano_non_ferma_la_pulizia(self):
        self._grezzo(riferimento="P1", stato="scaduto", creato_ts=1000)
        self.clock["t"] = 10 ** 9
        self.assertEqual(1, self.p.pulisci_vecchi(ora_ts=True),
                         "un orario booleano e' stato usato come data: la pulizia non "
                         "cancella piu' nulla e i record chiusi si accumulano per sempre")

    # ── da_promemoriare / da_invitare_recensione (le email al cliente) ───────────────────

    def test_riga489_una_data_vuota_non_manda_promemoria_a_caso(self):
        self._grezzo(riferimento="M1", stato="pagato", check_in="", email="a@b.it")
        self.assertEqual([], self.p.da_promemoriare(oggi=""),
                         "con la data vuota il giro dei promemoria pesca i record con "
                         "check-in vuoto: email al cliente sbagliato, nel momento sbagliato")

    def test_riga491_un_limite_booleano_non_taglia_i_promemoria_a_uno(self):
        for i in (1, 2):
            self._grezzo(riferimento="M%d" % i, stato="pagato", check_in="2027-01-01",
                         email="a%d@b.it" % i)
        self.assertEqual(2, len(self.p.da_promemoriare(oggi="2027-06-01", limit=True)),
                         "`limit=True` preso per il numero 1: di due clienti da avvisare ne "
                         "viene avvisato uno, e l'altro non lo sa nessuno")

    def test_riga509_un_limite_booleano_non_taglia_gli_inviti_a_uno(self):
        for i in (1, 2):
            self._grezzo(riferimento="I%d" % i, stato="pagato", check_out="2027-06-02",
                         email="c%d@b.it" % i)
        self.assertEqual(2, len(self.p.da_invitare_recensione(oggi="2027-06-05", limit=True)),
                         "`limit=True` preso per il numero 1: gli inviti a recensire partono "
                         "a uno solo, e il motore delle recensioni resta a secco")

    # ── aggrega_costi_tecnici (il prospetto della tariffa tecnica per il commercialista) ──

    def test_riga582_se_il_prospetto_fiscale_fallisce_si_registra_la_CAUSA(self):
        self._rompi_tabella()
        with self.assertLogs("core_auto", level="WARNING") as reg:
            esito = self.p.aggrega_costi_tecnici()
        self.assertEqual(0, esito["letti"])
        self.assertTrue(any(r.exc_info for r in reg.records),
                        "il prospetto della tariffa tecnica e' fallito senza dire perche': "
                        "al commercialista arriverebbero zeri indistinguibili da «nessun "
                        "costo»")

    # ── il modo :memory: (riga 626) ──────────────────────────────────────────────────────

    def test_riga626_memory_usabile_da_un_altro_filo(self):
        # Mutante: `check_same_thread=False` -> `True`. La connessione condivisa smette di
        # funzionare fuori dal filo che l'ha creata: il server lavora a fili, e il percorso
        # dei pagamenti esploderebbe con ProgrammingError.
        import threading
        p = crea_pagamenti_pendenti(":memory:")
        p.inizializza_schema()
        esito = {}

        def lavora():
            try:
                esito["ok"] = p.registra("T1", alloggio_id="casa", check_in="2027-01-10",
                                         check_out="2027-01-12")
            except Exception as e:                      # noqa: BLE001
                esito["errore"] = repr(e)

        t = threading.Thread(target=lavora)
        t.start()
        t.join(10)
        self.assertNotIn("errore", esito,
                         "la connessione condivisa non funziona da un altro filo: il server "
                         "lavora a fili e il percorso dei pagamenti esplode. %r" % (esito,))
        self.assertTrue(esito.get("ok"))

    # ── LA RIGA 263: IL CANCELLO CHE LO STRUMENTO NON SA ROMPERE ─────────────────────────

    def test_riga263_il_cancello_degli_stati_confermabili_e_CHIUSO(self):
        """⛔ GUARDIA SCRITTA A MANO, col guasto iniettato a mano.

        `if r["stato"] not in _AMMESSI["pagato"]` decide se una conferma di pagamento
        puo' SCRIVERE — e dal 2026-08-26 quell'elenco non e' piu' scritto a mano: viene
        dalla macchina a stati di fase199, dove vale ('in_attesa', 'scaduto').
        Il generatore di mutanti non sa rompere `not in` — lo dichiara fra le
        rinunce (9 punti su questo modulo), ma non lo prova mai. Un punto che lo strumento
        non esamina non e' un punto sicuro: e' un punto che nessuno ha mai guardato.

        Qui si pretende il comportamento in TUTTE le direzioni: dai due stati confermabili
        si scrive 'pagato' e si riceve lo stato PRECEDENTE; da ogni altro stato non si
        scrive NIENTE. Se qualcuno allargasse quella lista — e' successo davvero il
        2026-08-03, allargata a «pagato, cancellato, rimborsato» da un giro di mutazione
        ucciso — questa guardia diventerebbe rossa lo stesso giorno.
        """
        for stato in ("in_attesa", "scaduto"):
            self._grezzo(riferimento="OK_" + stato, stato=stato)
            rec = self.p.conferma("OK_" + stato)
            self.assertEqual(stato, rec["stato"],
                             "la conferma non restituisce lo stato PRECEDENTE: il chiamante "
                             "sceglie il ramo sbagliato (re-block o no)")
            self.assertEqual("pagato", self.p.info("OK_" + stato)["stato"],
                             "da %r la conferma non ha scritto 'pagato'" % stato)

        for stato in ("pagato", "cancellata_host", "rimborsato", "in_attesa_host"):
            self._grezzo(riferimento="NO_" + stato, stato=stato)
            rec = self.p.conferma("NO_" + stato)
            self.assertEqual(stato, rec["stato"],
                             "la conferma ha risposto con uno stato diverso da quello letto")
            self.assertEqual(stato, self.p.info("NO_" + stato)["stato"],
                             "il cancello si e' aperto su uno stato NON confermabile (%r): "
                             "un pagamento marca 'pagato' una prenotazione gia' chiusa, "
                             "rimborsata o cancellata dall'host -- soldi incassati su una "
                             "stanza che non c'e' piu'" % stato)


class TestSeLHoldNonSiSCRIVE_DEVEGRIDARE(unittest.TestCase):
    """⛔ SE LA REGISTRAZIONE DELL'HOLD FALLISCE, NON PUO' FALLIRE IN SILENZIO.

    Nata dalla PROVA GENERALE del 2026-08-08 -- non da un mutante. Su un banco isolato
    con Stripe di prova sono state fatte prenotazioni vere: pagate, registrate in
    contabilita', con le date bloccate. Poi una cancellazione, e li' il buco:

        date liberate       SI
        rimborso REGISTRATO NO -- nessuna riga, nessuna marcatura
        dovuto all'host     invariato, per una prenotazione CANCELLATA

    Il perche' sta in `fase83`: la cancellazione marca il pendente «da rimborsare», ma
    solo `if _pp is not None and _rec is not None`. Sul banco il pendente NON C'ERA --
    e la sua registrazione (`fase83:5243`) e' avvolta in:

        except Exception:
            logger.warning("registrazione hold pagamento fallita (ignorata)")

    Cioe': se quella scrittura fallisce, la prenotazione prosegue come se niente fosse,
    l'ospite paga, e da nessuna parte resta il record che serve a rimborsarlo. Il
    silenzio e' al livello WARNING, che `fase186:263` dichiara di NON leggere.

    ⚠️ Onesta' sullo stato: che sul banco sia scattato PROPRIO questo `except` non e'
    stato dimostrato -- il contenitore e' stato smontato prima di leggerne i registri.
    Ma la riparazione vale comunque, per due motivi: (a) un fallimento silenzioso su un
    record che serve ai rimborsi e' un difetto per le regole di questo progetto (D19,
    regola ferrea 9, e i due gemelli chiusi il 2026-08-07); (b) facendolo GRIDARE, il
    prossimo giro di dieci prenotazioni dira' da solo se e' lui la causa. La
    riparazione diventa lo strumento che chiude l'indagine.
    """

    # ⛔ NON si eredita da TestFlussoHold: erediterebbe anche i suoi test, che
    #    verrebbero RIESEGUITI qui. Duplicare prove gonfia il conteggio senza
    #    coprire niente di nuovo -- ed e' il modo di ingannare le guardie che i
    #    documenti di questo progetto nominano per primo. Si riusa solo il
    #    montaggio, chiamandolo esplicitamente.
    def setUp(self):
        TestFlussoHold.setUp(self)

    def tearDown(self):
        TestFlussoHold.tearDown(self)

    def g(self, *a, **k):
        return TestFlussoHold.g(self, *a, **k)

    def _book(self):
        return TestFlussoHold._book(self)

    def _rompi_la_registrazione(self):
        def esplode(*a, **k):
            raise RuntimeError("disco pieno")
        self.sis.pagamenti_pendenti.registra = esplode

    def test_il_fallimento_e_un_ERROR_che_NOMINA_la_prenotazione(self):
        self._rompi_la_registrazione()
        with self.assertLogs("core_auto", level="INFO") as reg:
            b = self._book()
        rif = b.get("riferimento", "")
        errori = [r for r in reg.records if r.levelname == "ERROR"]
        self.assertTrue(errori,
                        "la registrazione dell'hold e' fallita e nei registri non c'e' un "
                        "solo ERROR: il Guardiano legge solo quelli, quindi questo "
                        "fallimento e' invisibile. Livelli visti: %r"
                        % [r.levelname for r in reg.records])
        testo = "\n".join(r.getMessage() for r in errori)
        self.assertIn(rif, testo,
                      "l'allarme non nomina la prenotazione (%s): senza il riferimento "
                      "non si puo' andare a ripararla a mano.\nRegistrato: %s" % (rif, testo))

    def test_ma_la_prenotazione_NON_deve_cadere(self):
        """L'altra direzione: gridare non e' esplodere.

        Se il registro degli hold ha un problema, l'ospite che sta prenotando non deve
        vedere un errore: la prenotazione prosegue, e il grido resta per noi.
        """
        self._rompi_la_registrazione()
        with self.assertLogs("core_auto", level="INFO"):
            b = self._book()
        self.assertTrue(b.get("riferimento"),
                        "la prenotazione e' caduta: il rimedio ha creato un danno "
                        "peggiore del difetto")


class TestIlProspettoDelCommercialistaNONSpacciaLaNostraTariffaPerStripe(unittest.TestCase):
    """💸 30 CENTESIMI DOVE STRIPE NE HA PRESI 27 — e su 200 EUR diventa TRE VOLTE TANTO.

    **Il fatto, trovato dal fondatore confrontando col mondo vero, non da un collaudo.** Il
    prospetto per il commercialista (`aggrega_costi_tecnici`) somma `costo_pagamento_cents` e
    lo mette sotto l'etichetta *«COSTO TECNICO IRRECUPERABILE — perdita deducibile
    (commissione Stripe non restituita su rimborsi/storni)»*. Ma `costo_pagamento_cents` **non
    e' la commissione di Stripe**: e' la NOSTRA tariffa tecnica (5% + 0,25 EUR, 7% in valuta
    estera), calcolata a `fase59_concierge.py:350` e trattenuta all'host.

    **Perche' il nome era vero e non lo e' piu'.** Finche' la tariffa era il *«3%, margine
    piattaforma zero»*, i due numeri quasi coincidevano e chiamare l'uno con l'altro non
    faceva danno. Dal 2026-08-09 la tariffa e' **5% + 0,25** (misurata sotto costo,
    `collaudi/conti_stripe.py`) e i due si sono separati. **Non e' un errore di calcolo: e' un
    nome diventato falso** — ed e' per questo che nessun test lo vedeva. Il calcolo e'
    giusto, e deve restare: la tariffa DEVE coprire la carta peggiore, o ci rimettiamo noi
    (`test_fase59_costo_pagamento.py`).

    **Sono due voci contabili diverse, e l'errore scala:**
      · quel che Stripe **trattiene davvero** e non restituisce = **costo sostenuto**, deducibile
      · quel che noi **non incassiamo** = **ricavo mancato**, che non e' un costo deducibile
    Su 1,00 EUR: noi 30, Stripe ~27. Su 200 EUR: noi **10,25 EUR**, Stripe ~**3,25 EUR** —
    il prospetto dichiarerebbe **tre volte** il costo vero. Un prospetto fiscale che gonfia
    una deduzione non e' un dettaglio di etichetta.

    ⛔ E LA RIPARAZIONE NON PUO' STIMARE. Il costo vero lo sa solo Stripe
    (`balance_transaction.fee` del pagamento). Se Stripe non risponde, il prospetto deve dire
    **«non lo so»**: ripiegare sulla nostra percentuale rimetterebbe dentro esattamente il
    numero sbagliato, con l'aria di essere stato verificato.

    ⚠️ **MISURATO, NON LETTO** (2026-08-17): il blocco delle consegne diceva che l'impianto
    c'era gia' — *«`fase85` chiede a Stripe la commissione effettiva (`balance_transaction.fee`)»*.
    **Non e' vero**: in `fase85_pagamenti_stripe.py` la parola `balance_transaction` non
    compare. L'unico posto che tocca quell'API e' `fase182_riconciliazione.py:85`, che somma
    le transazioni per categoria e **non legge mai il campo `fee`**, ne' lo lega a una
    prenotazione. Il pezzo che manca va scritto: non e' li' che aspetta.
    """

    # I numeri dell'esempio: una prenotazione da 200 EUR (20000 cents).
    NOSTRA_TARIFFA = 1025          # 5% di 20000 + 25 fissi  -> quello che tratteniamo all'host
    STRIPE_DAVVERO = 325           # 1,5% + 0,25 (carta europea) -> quello che Stripe trattiene

    def setUp(self):
        self.clock = {"t": 1000}
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: self.clock["t"])
        self.p.inizializza_schema()

    def _rimborsata(self, riferimento, **corpo):
        """Una prenotazione pagata e poi rimborsata: il caso in cui la tariffa e' persa."""
        d = {"riferimento": riferimento, "alloggio_id": "casa", "check_in": "2027-01-10",
             "check_out": "2027-01-12", "idem_key": "", "tassa_cents": 0, "comune": "",
             "host_id": "h", "email": "", "quote_token": "",
             "corpo_json": json.dumps(dict({"valuta": "EUR"}, **corpo)),
             "scadenza_ts": 10 ** 9, "stato": "rimborsato", "promemoria_ts": 0,
             "creato_ts": 1000}
        con = self.p._apri()
        try:
            with con:
                con.execute(
                    "INSERT INTO pendenti (riferimento, alloggio_id, check_in, check_out, "
                    "idem_key, tassa_cents, comune, host_id, email, quote_token, corpo_json, "
                    "scadenza_ts, stato, promemoria_ts, creato_ts) VALUES (:riferimento,"
                    ":alloggio_id,:check_in,:check_out,:idem_key,:tassa_cents,:comune,"
                    ":host_id,:email,:quote_token,:corpo_json,:scadenza_ts,:stato,"
                    ":promemoria_ts,:creato_ts)", d)
        finally:
            con.close()

    def test_il_costo_deducibile_e_quello_che_STRIPE_ha_preso_non_la_NOSTRA_tariffa(self):
        """La cifra. Con la commissione vera nota, il prospetto deve dichiarare QUELLA."""
        self._rimborsata("P200", costo_pagamento_cents=self.NOSTRA_TARIFFA,
                         costo_stripe_reale_cents=self.STRIPE_DAVVERO)
        esito = self.p.aggrega_costi_tecnici()
        deducibile = (esito.get("costo_stripe_irrecuperabile") or {}).get("cents")
        self.assertEqual(
            deducibile, self.STRIPE_DAVVERO,
            "il prospetto per il commercialista dichiara %r di costo Stripe irrecuperabile, "
            "ma Stripe ne ha trattenuti %d: la cifra che sta usando e' la NOSTRA tariffa "
            "(%d), che e' un RICAVO MANCATO, non un costo sostenuto. Su 200 EUR sono %.2f EUR "
            "dichiarati invece di %.2f: una deduzione gonfiata di tre volte."
            % (deducibile, self.STRIPE_DAVVERO, self.NOSTRA_TARIFFA,
               self.NOSTRA_TARIFFA / 100.0, self.STRIPE_DAVVERO / 100.0))

    def test_se_la_commissione_VERA_non_si_sa_il_prospetto_dice_NON_LO_SO(self):
        """Il ripiego silenzioso. Senza il dato di Stripe non si stima: si dichiara il buco.

        ⛔ Ripiegare sulla nostra percentuale sarebbe il difetto di oggi rimesso dentro con
        l'aria di essere stato verificato — e nessuno saprebbe piu' distinguere una cifra
        letta da Stripe da una inventata da noi (S7: senza la premessa non e' verde, e' NON
        ESEGUITO)."""
        self._rimborsata("P404", costo_pagamento_cents=self.NOSTRA_TARIFFA)   # nessun dato Stripe
        esito = self.p.aggrega_costi_tecnici()
        sconosciuti = (esito.get("costo_stripe_sconosciuto") or {}).get("conteggio")
        self.assertEqual(
            sconosciuti, 1,
            "una prenotazione rimborsata senza la commissione vera di Stripe non compare fra "
            "gli sconosciuti (trovato %r): il prospetto sta tacendo su un buco, oppure ci ha "
            "messo dentro la nostra tariffa spacciandola per un dato letto da Stripe."
            % (sconosciuti,))
        deducibile = (esito.get("costo_stripe_irrecuperabile") or {}).get("cents", 0)
        self.assertEqual(
            deducibile, 0,
            "senza il dato di Stripe il costo deducibile dichiarato e' %d invece di 0: e' la "
            "nostra tariffa entrata dalla finestra. Una stima messa dove il commercialista "
            "legge un costo sostenuto e' peggio di una casella vuota." % deducibile)

    def test_la_voce_fiscale_della_NOSTRA_tariffa_non_dice_STRIPE(self):
        """L'etichetta. E' da qui che l'errore e' nato: un nome corretto nel 2026-07 e
        diventato falso il 2026-08-09, senza che nessuna riga cambiasse."""
        self._rimborsata("P1", costo_pagamento_cents=self.NOSTRA_TARIFFA)
        esito = self.p.aggrega_costi_tecnici()
        etichetta = str((esito.get("perdite") or {}).get("voce_fiscale") or "")
        self.assertNotIn(
            "stripe", etichetta.lower(),
            "la voce che somma la NOSTRA tariffa (%d cents) si chiama %r: attribuisce a "
            "Stripe un numero che Stripe non ha mai visto. Va chiamata per quello che e' — "
            "ricavo tecnico mancato — e il costo di Stripe va in una voce sua."
            % (self.NOSTRA_TARIFFA, etichetta))


class _CursoreConAggancio:
    """Un cursore vero che, DOPO aver consegnato la riga letta, lascia lavorare un altro."""

    def __init__(self, cur, dopo):
        self._cur, self._dopo = cur, dopo

    def fetchone(self):
        r = self._cur.fetchone()
        self._dopo()
        return r

    def __getattr__(self, n):
        return getattr(self._cur, n)


class _ConnConAggancio:
    """Connessione VERA su file; alla prima lettura di `corpo_json` fa scattare l'aggancio."""

    def __init__(self, con, aggancio):
        object.__setattr__(self, "_con", con)
        object.__setattr__(self, "_aggancio", aggancio)

    def execute(self, sql, *a):
        cur = self._con.execute(sql, *a)
        # g3-v4a-r1: `salva_stripe_session` legge anche lo stato (`SELECT corpo_json, stato`)
        if sql.lstrip().startswith("SELECT corpo_json") \
                and self._aggancio.get("armato"):
            self._aggancio["armato"] = False
            return _CursoreConAggancio(cur, self._aggancio["fn"])
        return cur

    def __enter__(self):
        return self._con.__enter__()

    def __exit__(self, *a):
        return self._con.__exit__(*a)

    def close(self):
        self._con.close()

    def __getattr__(self, n):
        return getattr(self._con, n)


class TestDueScrittureSulloStessoRecordNonSiCancellanoAVicenda(unittest.TestCase):
    """C53-B1-7 (busta 8): quattro scritture leggono `corpo_json` e lo riscrivono INTERO.
    La lettura stava FUORI dalla transazione (il modulo sqlite3 apre la transazione solo
    alla prima scrittura), quindi due scritture sullo stesso riferimento leggevano la stessa
    copia e l'ultima cancellava i campi dell'altra. Il caso che costa: l'host annulla mentre
    arriva il webhook del pagamento -- lo `stripe_pi` sparisce e il rimborso all'ospite non
    parte piu' da solo («manca payment_intent»).

    L'ordine dei due e' FORZATO, non lasciato alla fortuna dei thread: la prima scrittura
    legge, POI (aggancio dopo la lettura) la seconda prova a scrivere da un'altra
    connessione, POI la prima scrive. Fonti (D25): SQLite, «Transaction» (BEGIN IMMEDIATE
    prende il lucchetto di scrittura subito, DEFERRED solo alla prima scrittura); Python,
    documentazione di `sqlite3` («isolation_level»: la transazione implicita si apre prima
    di INSERT/UPDATE/DELETE, non prima di una SELECT).
    """

    RIF = "RIF-GARA"

    def setUp(self):
        import os
        self.dir = tempfile.mkdtemp()
        self.percorso = os.path.join(self.dir, "p.db")
        self.altro = crea_pagamenti_pendenti(self.percorso)
        self.altro.inizializza_schema()
        self.assertTrue(self.altro.registra(self.RIF, alloggio_id="casa", check_in="2027-01-10",
                                            check_out="2027-01-12",
                                            corpo_json=json.dumps({"valuta": "EUR"})))
        self.aggancio = {"armato": False}

        def cf():
            import sqlite3
            c = sqlite3.connect(self.percorso, timeout=20)
            c.row_factory = sqlite3.Row
            return _ConnConAggancio(c, self.aggancio)
        from fase162_pagamenti_pendenti import PagamentiPendenti
        self.primo = PagamentiPendenti(cf)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _gara(self, scrivi_primo, scrivi_altro):
        import threading
        finito = threading.Event()
        esito = {}

        def altro():
            esito["altro"] = scrivi_altro()
            finito.set()
        filo = threading.Thread(target=altro)

        def dopo_la_lettura():
            filo.start()
            finito.wait(1.0)          # se la prima tiene il lucchetto, l'altra aspetta lei
        self.aggancio.update(armato=True, fn=dopo_la_lettura)
        esito["primo"] = scrivi_primo()
        filo.join(30)
        self.assertFalse(filo.is_alive(), "la seconda scrittura e' rimasta bloccata")
        self.assertFalse(self.aggancio["armato"], "PREMESSA NON VALIDA: l'aggancio non e' "
                                                  "scattato, la gara non c'e' stata")
        self.assertIs(True, esito["primo"])
        self.assertIs(True, esito["altro"])
        return json.loads(self.altro.info(self.RIF)["corpo_json"])

    def test_l_host_annulla_mentre_arriva_il_pagamento_e_lo_stripe_pi_RESTA(self):
        cj = self._gara(lambda: self.primo.marca_cancellata_host(self.RIF, 150),
                        lambda: self.altro.salva_stripe_session(self.RIF, "cs_1", "pi_1"))
        self.assertEqual("pi_1", cj.get("stripe_pi"),
                         "AGGIORNAMENTO PERSO: la cancellazione dell'host ha cancellato lo "
                         "stripe_pi scritto dal webhook nello stesso istante: %r" % (cj,))
        self.assertEqual(150, cj.get("penale_host_cents"))
        self.assertEqual("EUR", cj.get("valuta"))

    def test_il_costo_del_gestore_non_cancella_lo_stripe_pi(self):
        cj = self._gara(lambda: self.primo.salva_costo_gateway(self.RIF, 27),
                        lambda: self.altro.salva_stripe_session(self.RIF, "cs_1", "pi_1"))
        self.assertEqual("pi_1", cj.get("stripe_pi"), "%r" % (cj,))
        self.assertEqual(27, cj.get("costo_stripe_reale_cents"))

    def test_il_blocco_sulla_carta_non_cancella_lo_stripe_pi(self):
        cj = self._gara(lambda: self.primo.segna_blocco(self.RIF, blocco_pi="pi_B"),
                        lambda: self.altro.salva_stripe_session(self.RIF, "cs_1", "pi_1"))
        self.assertEqual("pi_1", cj.get("stripe_pi"), "%r" % (cj,))
        self.assertEqual("pi_B", cj.get("blocco_pi"))

    def test_lo_stripe_pi_non_cancella_il_costo_del_gestore(self):
        cj = self._gara(lambda: self.primo.salva_stripe_session(self.RIF, "cs_1", "pi_1"),
                        lambda: self.altro.salva_costo_gateway(self.RIF, 27))
        self.assertEqual(27, cj.get("costo_stripe_reale_cents"), "%r" % (cj,))
        self.assertEqual("pi_1", cj.get("stripe_pi"))

    def test_una_connessione_GIA_in_transazione_scrive_senza_aprirne_una_seconda(self):
        # D19: la connessione condivisa di `:memory:` (piu' fili sulla stessa connessione)
        # puo' essere gia' dentro la transazione di un altro; un secondo BEGIN solleverebbe
        # «cannot start a transaction within a transaction» e la scrittura andrebbe persa.
        # Lo stato si costruisce a mano: transazione aperta, poi ognuna delle quattro.
        pp = crea_pagamenti_pendenti(":memory:")
        pp.inizializza_schema()
        self.assertTrue(pp.registra(self.RIF, alloggio_id="casa", check_in="2027-01-10",
                                    check_out="2027-01-12",
                                    corpo_json=json.dumps({"valuta": "EUR"})))
        con = pp._cf()
        scritture = (("salva_stripe_session", lambda: pp.salva_stripe_session(self.RIF, "cs_1",
                                                                             "pi_1")),
                     ("salva_costo_gateway", lambda: pp.salva_costo_gateway(self.RIF, 27)),
                     # g12 (1/12): il blocco del pagamento salvato (sopra un ALTRO non si segna)
                     ("segna_blocco", lambda: pp.segna_blocco(self.RIF, blocco_pi="pi_1")),
                     ("marca_cancellata_host", lambda: pp.marca_cancellata_host(self.RIF, 150)))
        for nome, scrivi in scritture:
            con.execute("BEGIN")
            self.assertTrue(con.in_transaction, "PREMESSA NON VALIDA: nessuna transazione")
            self.assertIs(True, scrivi(), "%s non scrive dentro una transazione gia' aperta"
                          % nome)
        cj = json.loads(pp.info(self.RIF)["corpo_json"])
        self.assertEqual(("pi_1", 27, "pi_1", 150),
                         (cj.get("stripe_pi"), cj.get("costo_stripe_reale_cents"),
                          cj.get("blocco_pi"), cj.get("penale_host_cents")), "%r" % (cj,))


class TestLaPrenotazioneSiTrovaDalPagamento(unittest.TestCase):
    """C53-B1-4: una contestazione di carta arriva col solo `payment_intent`, e da li' si
    risale alla prenotazione (`per_payment_intent`). Il filtro `instr` cerca un pezzo di
    testo: a decidere dev'essere il confronto ESATTO sui due campi del pagamento."""

    def setUp(self):
        self.pp = crea_pagamenti_pendenti(":memory:")
        self.pp.inizializza_schema()

    def _reg(self, rif, corpo):
        self.assertTrue(self.pp.registra(rif, alloggio_id="casa", check_in="2027-01-10",
                                         check_out="2027-01-12", corpo_json=corpo))

    def test_la_trova_dal_pagamento_e_dal_blocco_sulla_carta(self):
        self._reg("R-PAG", json.dumps({"stripe_pi": "pi_ABC", "valuta": "EUR"}))
        self._reg("R-BLK", json.dumps({"blocco_pi": "pi_BLK"}))
        self.assertEqual("R-PAG", (self.pp.per_payment_intent("pi_ABC") or {}).get("riferimento"))
        self.assertEqual("R-BLK", (self.pp.per_payment_intent("pi_BLK") or {}).get("riferimento"))
        self.assertIsNone(self.pp.per_payment_intent("pi_MAI"))

    def test_un_pezzo_del_pagamento_NON_basta(self):
        self._reg("R-LUNGO", json.dumps({"stripe_pi": "pi_ABCD", "nota": "pi_AB scritto qui"}))
        self.assertIsNone(self.pp.per_payment_intent("pi_AB"),
                          "un pagamento diverso che lo CONTIENE e' stato preso per lui")
        self._reg("R-GIUSTO", json.dumps({"stripe_pi": "pi_AB"}))
        self.assertEqual("R-GIUSTO",
                         (self.pp.per_payment_intent("pi_AB") or {}).get("riferimento"))

    def test_una_riga_col_JSON_rotto_si_salta_e_non_ferma_la_ricerca(self):
        # D19: la riga corrotta viene PRIMA di quella buona, e contiene lo stesso testo
        self._reg("R-ROTTO", '{"stripe_pi": "pi_DOPPIO"')
        self._reg("R-LISTA", '["pi_DOPPIO"]')
        self._reg("R-BUONO", json.dumps({"stripe_pi": "pi_DOPPIO"}))
        self.assertEqual("R-BUONO",
                         (self.pp.per_payment_intent("pi_DOPPIO") or {}).get("riferimento"))
        self._reg("R-SOLO-LISTA", '["pi_SOLO"]')
        self.assertIsNone(self.pp.per_payment_intent("pi_SOLO"))

    def test_I9_solo_una_riga_rotta_DI_QUEL_pagamento_ferma_la_ricerca(self):
        """I9 (decisione A) senza rompere la regola qui sopra (PROTON e python-reviewer, 12/11):
        `instr` cerca un pezzo di testo, e una riga rotta di pi_ABC fermava la contestazione di
        pi_AB. Si ferma (errore + ERROR) solo se la riga rotta contiene QUEL pagamento a parola
        intera e nessuna riga buona combacia."""
        import logging
        self._reg("R-ALTRO", '{"stripe_pi": "pi_ABC"')
        self.assertIsNone(self.pp.per_payment_intent("pi_AB"),
                          "una riga rotta di un ALTRO pagamento ha fermato la ricerca")
        self._reg("R-SUO", '{"stripe_pi": "pi_SUO"')
        with self.assertLogs("core_auto.pagamenti_pendenti", level="ERROR") as log:
            with self.assertRaises(ValueError):
                self.pp.per_payment_intent("pi_SUO")
        self.assertTrue(any("R-SUO" in r.getMessage() and "corpo_illeggibile" in r.getMessage()
                            for r in log.records if r.levelname == "ERROR"), log.output)
        logging.getLogger("core_auto.pagamenti_pendenti").debug("fine")

    def test_quello_che_non_e_un_pagamento_non_trova_niente_e_non_esplode(self):
        self._reg("R-X", json.dumps({"stripe_pi": "pi_X", "carica": "ch_1"}))
        for cattivo in (None, 7, b"pi_X", "ch_1", ""):
            self.assertIsNone(self.pp.per_payment_intent(cattivo), repr(cattivo))


class TestF17IlCorpoIlleggibileNellArchivioSiDice(unittest.TestCase):
    """F17 nell'archivio (11/11, variant-analysis dopo F17 in fase83). Sei punti di fase162
    leggono il corpo salvato e, se non si legge, vanno avanti IN SILENZIO. Misurato sul codice di
    88fec64: i quattro che SCRIVONO (pagina Stripe, costo del gestore, blocco sulla carta,
    cancellazione dell'host) riscrivono il record col SOLO dato nuovo -- senza nessun importo --
    e da li' il record sembra sano a tutti; `per_payment_intent` (il webhook che cerca la
    prenotazione di un pagamento) lo salta, e il pagamento non trova la sua prenotazione. Ora
    lo dicono nel registro; il ripiego resta quello di prima (qui sotto, misurato)."""

    ROTTO = "{rotto pi_9"

    def setUp(self):
        self.p = crea_pagamenti_pendenti(":memory:", orologio=lambda: 1000)
        self.p.inizializza_schema()
        for rif in ("R1", "R2", "R3", "R4", "R5"):
            self.assertTrue(self.p.registra(rif, alloggio_id="casa", check_in="2027-01-10",
                                            check_out="2027-01-12", corpo_json=self.ROTTO,
                                            scadenza_ts=2000))
        # `aggrega_costi_tecnici` legge solo 'pagato', 'rimborsato', 'cancellata_host'; `registra`
        # nasce sempre 'in_attesa' (misurato), quindi si paga con la strada vera
        self.assertTrue(self.p.registra("R6", alloggio_id="casa", check_in="2027-04-10",
                                        check_out="2027-04-12", corpo_json=self.ROTTO,
                                        scadenza_ts=2000))
        self.p.conferma("R6")
        self.assertEqual(self.p.info("R6")["stato"], "pagato", "PREMESSA: un record rotto pagato")

    def _ascolta(self, fai):
        import logging
        nome = "core_auto.pagamenti_pendenti"
        with self.assertLogs(nome, level="DEBUG") as log:
            logging.getLogger(nome).debug("ascolto")
            esito = fai()
        return esito, [(r.levelname, r.getMessage()) for r in log.records
                       if r.levelname in ("WARNING", "ERROR")]

    @staticmethod
    def _con(avvisi, livello, *parole):
        return [m for lv, m in avvisi if lv == livello and all(p in m for p in parole)]

    def test_I7_il_blocco_della_carta_illeggibile_dice_di_quale_prenotazione(self):
        """I7 (R2 dei revisori, 11/11): `blocco_della_carta` riceveva il corpo senza la
        prenotazione, e il suo avviso diceva «riferimento: -»: un corpo rotto sui soldi senza
        sapere di chi. I tre lettori che hanno la prenotazione in mano ora la passano."""
        import fase83_server
        from fase181_audit_console import _semaforo_coerenza
        self.assertTrue(self.p.registra("R7", alloggio_id="casa", check_in="2027-05-10",
                                        check_out="2027-05-12", corpo_json='{"blocco_pi": "pi_7"',
                                        scadenza_ts=2000))
        # (dal 12/11 `blocchi_aperti` legge il corpo da se', col suo punto: I9 parte F4)
        casi = (("blocchi_aperti", "R7", lambda: self.p.blocchi_aperti(), "blocchi_aperti"),
                ("fase83._blocco", "R6", lambda: fase83_server._blocco(self.p.info("R6")),
                 "blocco_della_carta"),
                ("fase181 coerenza", "R6",
                 lambda: _semaforo_coerenza(self.p.info("R6"), None, []), "blocco_della_carta"))
        for nome, rif, fai, punto in casi:
            with self.subTest(nome):
                _, avvisi = self._ascolta(fai)
                self.assertTrue(self._con(avvisi, "WARNING", "corpo_illeggibile",
                                          "punto: " + punto, "riferimento: " + rif),
                                avvisi)

    def test_I9_il_giro_dei_blocchi_grida_il_blocco_che_non_sa_leggere(self):
        """I9 parte 3 (decisione A, 12/11): un blocco sulla carta col corpo rotto usciva dal
        giro orario con un semplice avviso: nessuno lo incassava ne' lo annullava, e alla
        scadenza dell'autorizzazione i soldi sparivano. Si salta lo stesso, ma con un ERROR
        (lo legge il Guardiano). E a corpo sano il blocco resta nel giro, e si tace."""
        self.assertTrue(self.p.registra("R9", alloggio_id="casa", check_in="2027-06-10",
                                        check_out="2027-06-12", corpo_json='{"blocco_pi": "pi_9"',
                                        scadenza_ts=2000))
        self.assertTrue(self.p.registra("R10", alloggio_id="casa", check_in="2027-06-20",
                                        check_out="2027-06-22",
                                        corpo_json='{"blocco_pi": "pi_10"}', scadenza_ts=2000))
        # pr-test-analyzer T6 (12/11): un corpo SANO che ha la parola nel testo (un campo scritto
        # dall'ospite) non e' un blocco e non deve gridare ogni ora (regola ferrea 10)
        self.assertTrue(self.p.registra("R11", alloggio_id="casa", check_in="2027-06-24",
                                        check_out="2027-06-26",
                                        corpo_json='{"nota": "blocco_pi"}', scadenza_ts=2000))
        esito, avvisi = self._ascolta(lambda: self.p.blocchi_aperti())
        nel_giro = [r["riferimento"] for r in esito]
        self.assertEqual(nel_giro, ["R10"], "premessa: solo il blocco sano e' nel giro")
        # revisore Stripe R8: il numero del pagamento, per trovarlo su Stripe a mano
        self.assertTrue(self._con(avvisi, "ERROR", "blocco_illeggibile", "riferimento: R9",
                                  "pi_9"), avvisi)
        self.assertEqual(self._con(avvisi, "ERROR", "R10"), [], avvisi)
        self.assertEqual(self._con(avvisi, "ERROR", "R11"), [], avvisi)

    def test_ogni_punto_dice_il_corpo_rotto_e_tiene_il_suo_ripiego(self):
        casi = (("salva_stripe_session", "R1", lambda: self.p.salva_stripe_session("R1", "cs_a"),
                 {"stripe_cs": "cs_a"}),
                ("salva_costo_gateway", "R2", lambda: self.p.salva_costo_gateway("R2", 30),
                 {"costo_stripe_reale_cents": 30}),
                ("segna_blocco", "R3", lambda: self.p.segna_blocco("R3", blocco_pi="pi_1"),
                 {"blocco_pi": "pi_1"}),
                ("marca_cancellata_host", "R4", lambda: self.p.marca_cancellata_host("R4", 500),
                 {"penale_host_cents": 500}))
        for punto, rif, fai, _corpo_di_prima in casi:
            with self.subTest(punto=punto):
                esito, avvisi = self._ascolta(fai)
                # I9 (decisione A del fondatore, 12/11): prima si riscriveva il record col SOLO
                # dato nuovo -- senza nessun importo -- e da li' sembrava sano a tutti. Ora non
                # si scrive niente: il corpo rotto resta com'e' (lo si vede ancora) e si grida.
                self.assertIs(esito, False, "su un corpo rotto non si scrive")
                self.assertEqual(self.p.info(rif)["corpo_json"], self.ROTTO,
                                 "il corpo rotto e' stato riscritto")
                self.assertTrue(self._con(avvisi, "ERROR", "corpo_illeggibile",
                                          "punto: " + punto, "riferimento: " + rif,
                                          "NON si riscrive"), avvisi)
        with self.subTest(punto="per_payment_intent"):
            # I9 (decisione A): «nessuna prenotazione» faceva passare la contestazione della
            # banca senza fermare i soldi; ora l'errore sale e il webhook fa ritentare Stripe
            import logging
            with self.assertLogs("core_auto.pagamenti_pendenti", level="WARNING") as log:
                with self.assertRaises(ValueError):
                    self.p.per_payment_intent("pi_9")
            avvisi = [(r.levelname, r.getMessage()) for r in log.records]
            self.assertTrue(self._con(avvisi, "WARNING", "corpo_illeggibile",
                                      "punto: per_payment_intent", "riferimento: R1"), avvisi)
            logging.getLogger("core_auto.pagamenti_pendenti").debug("fine")
        with self.subTest(punto="aggrega_costi_tecnici"):
            esito, avvisi = self._ascolta(self.p.aggrega_costi_tecnici)
            self.assertEqual(esito["coperto_cents"], 0, "il ripiego di prima: si salta")
            self.assertTrue(self._con(avvisi, "WARNING", "corpo_illeggibile",
                                      "punto: aggrega_costi_tecnici"), avvisi)
        with self.subTest(punto="conferma_tardivo"):
            # silent-failure-hunter (11/11): il pagamento TARDIVO riscriveva il corpo col solo
            # segno, muto, e la guardia di prima non lo vedeva (la variabile si chiama `corpo`)
            self.assertTrue(self.p.registra("R7", alloggio_id="casa", check_in="2027-05-10",
                                            check_out="2027-05-12", corpo_json=self.ROTTO,
                                            scadenza_ts=2000))
            self.assertTrue(self.p.scadi("R7"), "PREMESSA: blocco scaduto")
            self.p.scadenza_finita("R7")      # lo spazzino ha finito i suoi passi (misurato:
            #                                   prima `conferma` risponde «attendi_sweeper»)
            esito, avvisi = self._ascolta(lambda: self.p.conferma("R7"))
            # I9 (decisione A): prima diventava 'pagato' col solo segno, senza importi
            self.assertIs((esito or {}).get("corpo_illeggibile"), True, esito)
            self.assertEqual((self.p.info("R7")["stato"], self.p.info("R7")["corpo_json"]),
                             ("scaduto", self.ROTTO), "il CAS ha scritto su un corpo rotto")
            self.assertTrue(self._con(avvisi, "ERROR", "corpo_illeggibile",
                                      "punto: conferma_tardivo", "riferimento: R7"), avvisi)
        with self.subTest(punto="blocco_della_carta"):
            from fase162_pagamenti_pendenti import blocco_della_carta
            esito, avvisi = self._ascolta(lambda: blocco_della_carta(self.ROTTO))
            self.assertEqual(esito["stato"], "nessuno", "il ripiego di prima")
            self.assertTrue(self._con(avvisi, "WARNING", "corpo_illeggibile",
                                      "punto: blocco_della_carta"), avvisi)

    def test_un_json_che_non_e_un_oggetto_e_un_riferimento_sporco(self):
        """pr-test-analyzer e python-reviewer (11/11): il ramo `non_oggetto` non aveva prova, e
        il riferimento nel registro si puliva solo dagli a-capo: ora come `_rif_per_registro`."""
        from fase162_pagamenti_pendenti import _corpo_salvato
        with self.assertRaises(ValueError, msg="I8: un non-oggetto vale come illeggibile"):
            self._ascolta(lambda: _corpo_salvato("[1]", "p", "R\x1b|x: falso\n"))
        import logging
        with self.assertLogs("core_auto.pagamenti_pendenti", level="WARNING") as log:
            with self.assertRaises(ValueError):
                _corpo_salvato("[1]", "p", "R\x1b|x: falso\n")
        avvisi = [(r.levelname, r.getMessage()) for r in log.records]
        self.assertTrue(self._con(avvisi, "WARNING", "non_oggetto", "riferimento: Rx:falso"),
                        avvisi)
        # I8 anche per chi scrive: un record con un JSON non oggetto non si riscrive
        self.assertTrue(self.p.registra("R8", alloggio_id="casa", check_in="2027-06-10",
                                        check_out="2027-06-12", corpo_json="[1]",
                                        scadenza_ts=2000))
        with self.assertLogs("core_auto.pagamenti_pendenti", level="ERROR"):
            self.assertIs(self.p.salva_stripe_session("R8", "cs_a"), False)
        self.assertEqual(self.p.info("R8")["corpo_json"], "[1]")
        logging.getLogger("core_auto.pagamenti_pendenti").debug("fine")

    def test_un_corpo_buono_o_vuoto_tace(self):
        self.assertTrue(self.p.registra("B1", alloggio_id="casa", check_in="2027-02-10",
                                        check_out="2027-02-12",
                                        corpo_json=json.dumps({"totale_cents": 100}),
                                        scadenza_ts=2000))
        self.assertTrue(self.p.registra("B2", alloggio_id="casa", check_in="2027-03-10",
                                        check_out="2027-03-12", corpo_json="",
                                        scadenza_ts=2000))
        for rif in ("B1", "B2"):
            with self.subTest(rif=rif):
                esito, avvisi = self._ascolta(lambda r=rif: self.p.salva_stripe_session(r, "cs_b"))
                self.assertIs(esito, True)
                self.assertEqual(avvisi, [])
        self.assertEqual(json.loads(self.p.info("B1")["corpo_json"]),
                         {"totale_cents": 100, "stripe_cs": "cs_b"}, "il buono non si tocca")

    def test_guardia_nell_archivio_il_corpo_si_legge_solo_dall_aiutante(self):
        import ast
        import fase162_pagamenti_pendenti as _f162
        with open(_f162.__file__, encoding="utf-8") as fh:
            sorgente = fh.read()
        letture = []      # ogni `*.loads(...)` del modulo: (riga, funzione, argomenti)

        def giro(nodo, funzione):
            for figlio in ast.iter_child_nodes(nodo):
                dentro = (figlio.name if isinstance(figlio, (ast.FunctionDef,
                                                             ast.AsyncFunctionDef))
                          else funzione)
                if (isinstance(figlio, ast.Call) and isinstance(figlio.func, ast.Attribute)
                        and figlio.func.attr == "loads"):
                    letture.append((figlio.lineno, funzione, " ".join(
                        ast.get_source_segment(sorgente, a) or "" for a in figlio.args)))
                giro(figlio, dentro)
        giro(ast.parse(sorgente), "<modulo>")
        # D18: la guardia deve vedere la lettura dell'aiutante, o non sta misurando niente
        self.assertIn("_corpo_salvato", {f for _n, f, _a in letture},
                      "l'aiutante che legge il corpo non c'e': la guardia non misura niente")
        # OGNI lettura JSON del modulo, non solo quelle col testo «corpo_json»: in `conferma`
        # la variabile si chiamava `corpo` e la guardia di prima non la vedeva (11/11)
        fuori = [(n, f) for n, f, _a in letture if f != "_corpo_salvato"]
        self.assertEqual(fuori, [], "nell'archivio il corpo salvato si legge solo da "
                                    "`_corpo_salvato`, che dice quando non si legge")
        punti = [c.args[1].value if len(c.args) > 1 and isinstance(c.args[1], ast.Constant)
                 else None for c in ast.walk(ast.parse(sorgente))
                 if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                 and c.func.id == "_corpo_salvato"]
        self.assertTrue(punti, "PREMESSA: l'aiutante si usa")
        self.assertNotIn(None, punti, "ogni chiamata dice il suo punto con un testo scritto")
        self.assertEqual(len(punti), len(set(punti)), "un punto per chiamata: %r" % (punti,))


if __name__ == "__main__":
    unittest.main()
