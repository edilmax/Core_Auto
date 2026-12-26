"""GUARDIA — la STANZA FANTASMA si chiude: una notte occupata nell'inventario SENZA una
prenotazione (idem_key non presente fra i pendenti), da un crash fra il blocco e la
registrazione, dev'essere liberata. Lo sweeper degli hold scaduti NON la vede (non c'e' un
pendente da far scadere): resterebbe occupata per sempre = notte invendibile.

Trovata dalla caccia profonda (collaudi/stati_impossibili.py, sonda C). Fix: fase58.orfani (read)
+ fase58.libera_orfani (chiude, idempotente); il tick fase83 la chiude passando gli idem_key dei
pendenti; il guardiano fase186 la conta ('hold_fantasma').

Protezioni: (1) il set dei pendenti idem_validi -> un hold LEGITTIMO non viene mai liberato;
(2) la GRAZIA -> un blocco appena creato (checkout in corso) non viene toccato.
Vista ROSSA: senza il filtro idem_validi, anche un blocco legittimo verrebbe liberato.
"""
import datetime
import shutil
import sqlite3
import tempfile
import time
import types
import unittest
from unittest import mock

import fase186_guardiano
from fase162_pagamenti_pendenti import crea_pagamenti_pendenti
from fase58_channel_manager import crea_channel_manager
from fase83_server import sweep_hold_una_passata


class TestStanzaFantasma(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.db = self.d + "/i.db"
        self.cm = crea_channel_manager(self.db)
        for g in ("2026-07-01", "2026-07-02", "2026-07-03", "2026-07-04",
                  "2026-07-05", "2026-07-06"):
            self.cm.imposta_disponibilita("a", g, unita_totali=1,
                                          prezzo_netto_cents=10000, min_notti=1)
        # 3 blocchi su notti distinte (1 unita' ciascuna)
        self.cm.blocca("a", "2026-07-01", "2026-07-02", idem_key="legit")     # ha un pendente
        self.cm.blocca("a", "2026-07-03", "2026-07-04", idem_key="ph_old")    # fantasma vecchio
        self.cm.blocca("a", "2026-07-05", "2026-07-06", idem_key="ph_recent")  # fantasma appena nato
        # invecchio SOLO ph_old (blocco di anni fa)
        con = sqlite3.connect(self.db)
        con.execute("UPDATE movimenti SET ts='2020-01-01T00:00:00' WHERE idem_key='ph_old'")
        con.commit()
        con.close()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _occ(self, giorno):
        con = sqlite3.connect(self.db)
        r = con.execute("SELECT unita_occupate FROM inventario WHERE alloggio_id='a' AND giorno=?",
                        (giorno,)).fetchone()
        con.close()
        return r[0] if r else None

    def test_orfani_solo_il_vecchio_senza_pendente(self):
        orf = {o["idem_key"] for o in self.cm.orfani({"legit"}, grazia_sec=3600)}
        self.assertEqual(orf, {"ph_old"},
                         "orfano = solo il blocco vecchio senza pendente; legit protetto, recente in grazia")

    def test_libera_orfani_chiude_solo_il_fantasma(self):
        self.assertEqual(self._occ("2026-07-03"), 1)          # ph_old occupa
        liberati = {o["idem_key"] for o in self.cm.libera_orfani({"legit"}, grazia_sec=3600)}
        self.assertEqual(liberati, {"ph_old"})
        self.assertEqual(self._occ("2026-07-03"), 0, "la stanza fantasma e' liberata (rivendibile)")
        self.assertEqual(self._occ("2026-07-01"), 1, "il blocco LEGITTIMO resta (ha un pendente)")
        self.assertEqual(self._occ("2026-07-05"), 1, "il blocco RECENTE resta (grazia: checkout in corso)")

    def test_idempotente(self):
        self.cm.libera_orfani({"legit"}, grazia_sec=3600)
        self.assertEqual(self.cm.libera_orfani({"legit"}, grazia_sec=3600), [],
                         "gia' chiusa -> niente da liberare (idempotente)")

    def test_vista_rossa_senza_il_set_pendenti_il_legittimo_e_orfano(self):
        # rendo 'vecchio' anche il legittimo: e' il set idem_validi (i pendenti) l'unica cosa
        # che lo protegge. Se orfani() NON filtrasse idem_validi, lo libererebbe -> danno.
        con = sqlite3.connect(self.db)
        con.execute("UPDATE movimenti SET ts='2020-01-01T00:00:00' WHERE idem_key='legit'")
        con.commit()
        con.close()
        orf_vuoto = {o["idem_key"] for o in self.cm.orfani(set(), grazia_sec=3600)}
        self.assertIn("legit", orf_vuoto,
                      "senza i pendenti anche il legittimo risulterebbe orfano: il filtro e' la protezione")
        # CON il set corretto il legittimo NON e' orfano
        orf_ok = {o["idem_key"] for o in self.cm.orfani({"legit"}, grazia_sec=3600)}
        self.assertNotIn("legit", orf_ok)

    def test_un_elenco_dei_validi_che_non_si_scorre_ferma_tutto_non_li_rende_tutti_fantasmi(self):
        """La seconda porta della voce 345: un elenco che non si leggeva diventava «nessuno e' valido»."""
        for illeggibile in (None, 5):
            with self.subTest(illeggibile=illeggibile):
                with self.assertRaises(TypeError):
                    self.cm.libera_orfani(illeggibile, grazia_sec=3600)
                self.assertEqual(self._occ("2026-07-03"), 1, "liberata senza sapere chi e' valido")


class _LetturaRotta:
    """Una connessione vera che rifiuta UNA lettura sola, come un archivio occupato per troppo tempo."""

    def __init__(self, con, frammento, scatti):
        self._con, self._frammento, self._scatti = con, frammento, scatti

    def execute(self, sql, *a):
        if self._frammento in sql:
            self._scatti.append(sql)
            raise sqlite3.OperationalError("database is locked")
        return self._con.execute(sql, *a)

    def __getattr__(self, nome):
        return getattr(self._con, nome)

    def __enter__(self):
        return self._con.__enter__()

    def __exit__(self, *a):
        return self._con.__exit__(*a)


class TestLaPuliziaNonLiberaMaiUnaStanzaPagata(unittest.TestCase):
    """Voce 345 (26/12): se la lettura delle chiavi dei pagamenti falliva, tornava un insieme VUOTO, cioe'
    «nessuna prenotazione esiste», e lo spazzino liberava ogni stanza bloccata da piu' di un'ora, pagate
    comprese. Un archivio che non risponde non e' un archivio vuoto. Si passa dallo spazzino VERO
    (`sweep_hold_una_passata`) su archivi veri, non dal pezzetto da solo."""

    CHIAVE_PAGATA = "R-pagata-000000000000000-e-il-resto-della-firma"
    LETTURA = "SELECT idem_key FROM pendenti"

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.db = self.d + "/i.db"
        self.cm = crea_channel_manager(self.db)
        self.pp = crea_pagamenti_pendenti(self.d + "/p.db")
        self.pp.inizializza_schema()
        for g in ("2030-07-01", "2030-07-02", "2030-07-03", "2030-07-04"):
            self.cm.imposta_disponibilita("a", g, unita_totali=1, prezzo_netto_cents=10000, min_notti=1)
        self._blocca_e_paga(self.CHIAVE_PAGATA[:24], "2030-07-01", "2030-07-02", self.CHIAVE_PAGATA)
        self.assertTrue(self.cm.blocca("a", "2030-07-03", "2030-07-04", idem_key="fantasma-vero").ok)
        self._invecchia()
        self.sis = types.SimpleNamespace(pagamenti_pendenti=self.pp, inventario=self.cm, garanzia=None,
                                         payout=None)

    def _blocca_e_paga(self, rif, ci, co, chiave_blocco, chiave_record=None):
        self.assertTrue(self.cm.blocca("a", ci, co, idem_key=chiave_blocco).ok)
        self.assertTrue(self.pp.registra(rif, alloggio_id="a", check_in=ci, check_out=co,
                                         idem_key=chiave_record or chiave_blocco))
        self.pp.conferma(rif)
        self.assertEqual(self.pp.info(rif)["stato"], "pagato")

    def _invecchia(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE movimenti SET ts='2020-01-01T00:00:00'")
        con.commit()
        con.close()

    def _rompi_la_lettura(self):
        vera, self.scatti = self.pp._apri, []
        self.pp._apri = lambda: _LetturaRotta(vera(), self.LETTURA, self.scatti)

    def _giro_con_la_lettura_rotta(self):
        """Il guasto deve SCATTARE: se domani la lettura cambia testo, qui si vede, invece di un verde vuoto."""
        self._rompi_la_lettura()
        sweep_hold_una_passata(self.sis, None)
        self.assertTrue(self.scatti, "il guasto finto non e' mai scattato: questa prova non ha provato niente")

    def _ribloccata(self, stato):
        """Una stanza ri-bloccata con `reblock:<rif>` il cui record ha ancora la chiave VECCHIA e quello stato."""
        for g in ("2030-07-05", "2030-07-06"):
            self.cm.imposta_disponibilita("a", g, unita_totali=1, prezzo_netto_cents=10000, min_notti=1)
        self._blocca_e_paga("R-tardiva", "2030-07-05", "2030-07-06", "reblock:R-tardiva", "R-tardiva-chiave-vecchia")
        con = sqlite3.connect(self.d + "/p.db")
        con.execute("UPDATE pendenti SET stato=? WHERE riferimento='R-tardiva'", (stato,))
        con.commit()
        con.close()
        self.assertEqual(self.pp.info("R-tardiva")["stato"], stato)
        self._invecchia()

    def _occupate(self, giorno):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT unita_occupate FROM inventario WHERE alloggio_id='a' AND giorno=?",
                               (giorno,)).fetchone()[0]
        finally:
            con.close()

    def test_a_macchina_sana_si_libera_il_fantasma_e_la_pagata_resta(self):
        """L'altra direzione: una cura che non pulisce piu' niente non e' una cura."""
        sweep_hold_una_passata(self.sis, None)
        self.assertEqual((self._occupate("2030-07-01"), self._occupate("2030-07-03")), (1, 0))

    def test_con_la_lettura_fallita_la_stanza_pagata_resta_occupata(self):
        self._giro_con_la_lettura_rotta()
        self.assertEqual(self._occupate("2030-07-01"), 1,
                         "stanza PAGATA rimessa in vendita: un altro ospite puo' prenotare le stesse notti")

    def test_con_la_lettura_fallita_il_registro_grida(self):
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self._giro_con_la_lettura_rotta()
        self.assertTrue([r for r in reg.output if "STANZE FANTASMA" in r and "database is locked" in r], reg.output)

    def test_con_la_lettura_fallita_il_guardiano_e_cieco_non_pieno_di_fantasmi(self):
        self._rompi_la_lettura()
        with self.assertRaises(sqlite3.OperationalError):
            fase186_guardiano._hold_fantasma(self.sis, 1893456000, 3)

    def test_una_pagata_ribloccata_con_la_chiave_mai_aggiornata_resta_occupata(self):
        """La gemella: pagamento tardivo, stanza ri-bloccata con `reblock:<rif>`, ma `aggiorna_idem` fallito.
        Il record dice «pagato» con la chiave vecchia: la stanza e' sua lo stesso."""
        self._ribloccata("pagato")
        sweep_hold_una_passata(self.sis, None)
        self.assertEqual((self._occupate("2030-07-05"), self._occupate("2030-07-03")), (1, 0))
        self.assertEqual(self.pp.info("R-tardiva")["idem_key"], "reblock:R-tardiva",
                         "la chiave nuova va finita di scrivere: con la vecchia la cancellazione non libera la stanza")
        self.assertEqual(fase186_guardiano._hold_fantasma(self.sis, 1893456000, 3), [], "e il guardiano tace")

    def test_una_pagata_che_compie_un_ora_fra_le_due_letture_non_si_libera(self):
        """Lo spazzino legge gli orfani due volte: chi scade in mezzo sfuggiva al ricontrollo e veniva liberato."""
        self._ribloccata("pagato")
        adesso = [int(time.time())]
        nata = datetime.datetime.fromtimestamp(adesso[0] - 3600).isoformat(timespec="seconds")
        con = sqlite3.connect(self.db)
        con.execute("UPDATE movimenti SET ts=? WHERE idem_key='reblock:R-tardiva'", (nata,))
        con.commit()
        con.close()
        vera = self.cm.orfani

        def lettura_che_dura_due_secondi(*a, **k):
            esito = vera(*a, **k)
            adesso[0] += 2
            return esito
        self.cm.orfani = lettura_che_dura_due_secondi
        with mock.patch("time.time", lambda: adesso[0]):
            sweep_hold_una_passata(self.sis, None)
        self.assertEqual((self._occupate("2030-07-05"), self._occupate("2030-07-03")), (1, 0),
                         "la pagata resta, il fantasma vero si libera")

    def test_una_ribloccata_gia_cancellata_o_rimborsata_si_libera_lo_stesso(self):
        """Contro la cura sbagliata «c'e' un record, quindi tieni»: la cancellazione ha rilasciato la chiave
        VECCHIA, e il solo che libera `reblock:<rif>` e' lo spazzino. Tenerla = stanza chiusa per sempre."""
        for stato in ("cancellata_host", "rimborsato"):
            with self.subTest(stato=stato):
                self.setUp()
                self._ribloccata(stato)
                sweep_hold_una_passata(self.sis, None)
                self.assertEqual(self._occupate("2030-07-05"), 0)

    def test_se_il_ricontrollo_del_singolo_record_fallisce_la_stanza_resta_occupata_e_si_grida(self):
        self._ribloccata("pagato")
        self.pp.info = lambda rif: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            sweep_hold_una_passata(self.sis, None)
        self.assertEqual(self._occupate("2030-07-05"), 1)
        self.assertTrue([r for r in reg.output if "database is locked" in r], reg.output)

    def test_un_archivio_leggibile_ma_senza_nessun_record_pulisce_come_sempre(self):
        """Contro la cura sbagliata «insieme vuoto = salto la pulizia»: vuoto e illeggibile sono due cose diverse."""
        con = sqlite3.connect(self.d + "/p.db")
        con.execute("DELETE FROM pendenti")
        con.commit()
        con.close()
        self.assertEqual(self.pp.idem_keys(), set())
        sweep_hold_una_passata(self.sis, None)
        self.assertEqual(self._occupate("2030-07-03"), 0)

    def test_una_ribloccata_senza_nessun_record_resta_un_fantasma_e_si_libera(self):
        for g in ("2030-07-05", "2030-07-06"):
            self.cm.imposta_disponibilita("a", g, unita_totali=1, prezzo_netto_cents=10000, min_notti=1)
        self.assertTrue(self.cm.blocca("a", "2030-07-05", "2030-07-06", idem_key="reblock:R-mai-vista").ok)
        self._invecchia()
        sweep_hold_una_passata(self.sis, None)
        self.assertEqual(self._occupate("2030-07-05"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
