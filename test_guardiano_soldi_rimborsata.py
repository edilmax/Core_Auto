"""
GUARDIA (vista ROSSA sul codice vecchio): il Guardiano fase186 deve accorgersi dei SOLDI
ancora incamminati verso l'host per una prenotazione RIMBORSATA all'ospite o CANCELLATA
dall'host — la "PERDITA PIENA" documentata in fase83:3638 (payout 'maturato' o escrow che
si auto-rilascia quando uno dei passi di sicurezza del rimborso e' fallito in isolamento).

Usa i DB VERI in memoria (fase131 payout, fase160 escrow, fase162 pendenti): niente stub,
cosi' la guardia prova la correlazione reale sulla chiave condivisa 'riferimento'.

Test di REMOZIONE inclusi: uno stato CORRETTO (payout trattenuto, escrow annullato) e una
prenotazione NORMALE (pagata, con payout maturato = legittimo) NON devono far scattare nulla
-> la guardia non e' compiacente.
"""
import types
import unittest

import fase186_guardiano as G
from fase131_payout_dashboard import crea_payout_dashboard
from fase160_escrow_garanzia import crea_escrow_garanzia
from fase162_pagamenti_pendenti import crea_pagamenti_pendenti

ORA = 1_700_000_000
CLOCK = (lambda: ORA)   # scansiona(ora=...) vuole un OROLOGIO (callable), non un int


def _sistema():
    orol = (lambda: ORA)
    pay = crea_payout_dashboard(":memory:", orologio=orol); pay.inizializza_schema()
    gar = crea_escrow_garanzia(":memory:", orologio=orol); gar.inizializza_schema()
    pp = crea_pagamenti_pendenti(":memory:", orologio=orol); pp.inizializza_schema()
    return types.SimpleNamespace(
        payout=pay, garanzia=gar, pagamenti_pendenti=pp,
        config=types.SimpleNamespace(stripe_secret_key=""),   # niente Stripe -> niente riconciliazione
        finanza=None, tassi=None, registro_host=None)


def _pendente(pp, rif, stato):
    pp.registra(rif, alloggio_id="allog-1", check_in="2026-08-01", check_out="2026-08-03")
    if stato == "rimborsato":
        assert pp.marca_da_rimborsare(rif)
    elif stato == "cancellata_host":
        assert pp.marca_cancellata_host(rif)
    elif stato == "pagato":
        pp.conferma(rif)
    elif stato == "in_attesa":
        pass
    else:
        raise ValueError(stato)
    got = pp.info(rif)["stato"]
    assert got == stato, (rif, got, stato)


def _payout(pay, rif, stato, host="host-1"):
    assert pay.registra_maturato(rif, host, 5000, "EUR")
    if stato in ("in_transito", "trattenuto"):
        assert pay.aggiorna_stato(rif, stato), (rif, stato)
    if stato == "pagato":                       # B1: si arriva a 'pagato' solo da 'in_transito'
        if not (pay.aggiorna_stato(rif, "in_transito") and pay.aggiorna_stato(rif, stato)):
            raise AssertionError((rif, stato))
    assert pay.stato_di(rif) == stato, (rif, pay.stato_di(rif), stato)


def _escrow_scaduto(gar, rif, annullato=False):
    # sblocco nel PASSATO rispetto a ORA -> aperte_scadute(grazia_ore=0) lo trova
    assert gar.apri(rif, 5000, alloggio_id="allog-1", ora_checkin_ts=ORA - 100000, finestra_ore=1)
    if annullato:
        assert gar.annulla(rif)["ok"]


def _escrow_futuro(gar, rif):
    # sblocco nel FUTURO (rilascio fra ~30gg) -> aperte_scadute NON lo vede; aperte() SI:
    # e' la SEGNALAZIONE IN ANTICIPO di un escrow rimasto aperto su una prenotazione rimborsata.
    assert gar.apri(rif, 5000, alloggio_id="allog-1", ora_checkin_ts=ORA, finestra_ore=720)


class TestSoldiSuRimborsata(unittest.TestCase):

    # --- POSITIVI: la guardia DEVE gridare (rossi sul codice vecchio) ---
    def test_payout_maturato_su_rimborsata(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "R1", "rimborsato")
        _payout(s.payout, "R1", "maturato")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertFalse(rep["pulito"])
        self.assertIn("payout_su_rimborsata", rep["anomalie"])
        rif_trovati = [r["prenotazione_id"] for r in rep["anomalie"]["payout_su_rimborsata"]]
        self.assertIn("R1", rif_trovati)
        self.assertEqual(rep["anomalie"]["payout_su_rimborsata"][0]["stato_pendente"], "rimborsato")

    def test_payout_in_transito_su_cancellata_host(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "R2", "cancellata_host")
        _payout(s.payout, "R2", "in_transito")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertIn("payout_su_rimborsata", rep["anomalie"])
        self.assertIn("R2", [r["prenotazione_id"] for r in rep["anomalie"]["payout_su_rimborsata"]])

    def test_payout_PAGATO_su_rimborsata_grida(self):
        """B1 (9/12): il giro orario porta in 'pagato' i bonifici ARRIVATI in banca. Prima nessuno
        scriveva 'pagato' e questo controllo, che guardava solo maturato/in_transito, seguiva ogni
        bonifico per sempre: senza 'pagato' un rimborso all'ospite DOPO l'arrivo restava muto."""
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "R4", "rimborsato")
        _payout(s.payout, "R4", "pagato")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertIn("payout_su_rimborsata", rep["anomalie"])
        self.assertIn("R4", [r["prenotazione_id"] for r in rep["anomalie"]["payout_su_rimborsata"]])

    def test_escrow_scaduto_su_rimborsata(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "R3", "rimborsato")
        _escrow_scaduto(s.garanzia, "R3")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertIn("escrow_su_rimborsata", rep["anomalie"])
        r3 = [r for r in rep["anomalie"]["escrow_su_rimborsata"] if r["prenotazione_id"] == "R3"]
        self.assertTrue(r3)
        self.assertTrue(r3[0]["imminente"], "rilascio gia' passato -> imminente=True (urgente)")

    def test_escrow_FUTURO_su_rimborsata_segnalato_in_anticipo(self):
        # SEGNALAZIONE IN ANTICIPO: escrow ancora aperto su una rimborsata, ma rilascio fra ~30gg.
        # Il codice VECCHIO (aperte_scadute, solo passato) NON lo vedeva; ora aperte() lo vede,
        # marcato imminente=False (preavviso, non urgenza). Vista ROSSA sul vecchio comportamento.
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "R9", "rimborsato")
        _escrow_futuro(s.garanzia, "R9")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertIn("escrow_su_rimborsata", rep["anomalie"],
                      "escrow futuro su rimborsata NON segnalato in anticipo")
        r9 = [r for r in rep["anomalie"]["escrow_su_rimborsata"] if r["prenotazione_id"] == "R9"]
        self.assertTrue(r9, "R9 (rilascio futuro) non trovato: manca il preavviso")
        self.assertFalse(r9[0]["imminente"], "rilascio futuro -> preavviso, non imminente")

    # --- REMOZIONE / NON-compiacenza: la guardia NON deve gridare ---
    def test_payout_maturato_su_prenotazione_PAGATA_e_ok(self):
        # una prenotazione normale, pagata, con payout maturato in attesa di bonifico: LEGITTIMO.
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "N1", "pagato")
        _payout(s.payout, "N1", "maturato")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertNotIn("payout_su_rimborsata", rep["anomalie"])

    def test_payout_trattenuto_su_rimborsata_e_ok(self):
        # stato CORRETTO dopo un rimborso: il payout e' 'trattenuto' -> nessun soldo all'host.
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "OK1", "rimborsato")
        _payout(s.payout, "OK1", "trattenuto")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertNotIn("payout_su_rimborsata", rep["anomalie"])

    def test_escrow_annullato_su_rimborsata_e_ok(self):
        # stato CORRETTO: l'escrow e' stato annullato dal rimborso -> non si auto-rilascia.
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "OK2", "rimborsato")
        _escrow_scaduto(s.garanzia, "OK2", annullato=True)
        rep = G.scansiona(s, ora=CLOCK)
        self.assertNotIn("escrow_su_rimborsata", rep["anomalie"])

    # --- LA PENALE (voce 316, 25/12): su una prenotazione rimborsata la quota che la garanzia
    # divisa assegna all'host e' sua, e chi paga (`_trasferisci_sotto_chiave`) la paga ---
    def _con_garanzia_divisa(self, quota, stato="maturato", pendente="rimborsato"):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "PEN", pendente)
        _payout(s.payout, "PEN", stato)                    # 5000
        self.assertTrue(s.garanzia.apri("PEN", 5000, alloggio_id="allog-1", ora_checkin_ts=ORA))
        self.assertTrue(
            s.garanzia.chiudi_proporzionale("PEN", quota, motivo="cancellazione:PEN")["ok"])
        return G.scansiona(s, ora=CLOCK)["anomalie"]

    def test_la_penale_dell_host_non_e_una_perdita(self):
        for stato in ("maturato", "in_transito", "pagato"):
            with self.subTest(stato):
                self.assertNotIn("payout_su_rimborsata", self._con_garanzia_divisa(5000, stato))

    def test_un_bonifico_oltre_la_quota_della_penale_grida(self):
        for quota in (4999, 0):
            with self.subTest(quota):
                self.assertIn("payout_su_rimborsata", self._con_garanzia_divisa(quota))

    def test_se_ha_cancellato_l_host_grida_anche_con_la_garanzia_divisa(self):
        self.assertIn("payout_su_rimborsata",
                      self._con_garanzia_divisa(5000, pendente="cancellata_host"))

    def test_una_garanzia_non_divisa_non_copre_il_bonifico(self):
        """'rilasciato' assegna all'host tutto l'importo: sopra un rimborso e' proprio la perdita."""
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "RIL", "rimborsato")
        _payout(s.payout, "RIL", "maturato")
        self.assertTrue(s.garanzia.apri("RIL", 5000, alloggio_id="allog-1", ora_checkin_ts=ORA))
        self.assertTrue(s.garanzia.conferma_ospite("RIL")["ok"])
        self.assertEqual(s.garanzia.stato("RIL")["host_riceve_cents"], 5000)
        self.assertIn("payout_su_rimborsata", G.scansiona(s, ora=CLOCK)["anomalie"])

    def test_senza_l_archivio_delle_garanzie_grida(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "SG", "rimborsato")
        _payout(s.payout, "SG", "maturato")
        s.garanzia = None
        self.assertIn("payout_su_rimborsata", G.scansiona(s, ora=CLOCK)["anomalie"])

    def test_tutto_sano_e_pulito(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "S1", "pagato")
        _payout(s.payout, "S1", "maturato")
        rep = G.scansiona(s, ora=CLOCK)
        self.assertTrue(rep["pulito"], rep["anomalie"])

    # --- ROBUSTEZZA ---
    def test_moduli_assenti_non_esplode(self):
        vuoto = types.SimpleNamespace(config=types.SimpleNamespace(stripe_secret_key=""),
                                      finanza=None, tassi=None)
        rep = G.scansiona(vuoto, ora=CLOCK)
        self.assertTrue(rep["pulito"])

    def test_read_only_doppio_giro_non_scrive(self):
        s = _sistema()
        _pendente(s.pagamenti_pendenti, "RO", "rimborsato")
        _payout(s.payout, "RO", "maturato")
        _escrow_scaduto(s.garanzia, "RO")
        G.scansiona(s, ora=CLOCK)
        G.scansiona(s, ora=CLOCK)   # due giri: se scrivesse, cambierebbe qualcosa
        self.assertEqual(s.payout.stato_di("RO"), "maturato")
        self.assertEqual(s.pagamenti_pendenti.info("RO")["stato"], "rimborsato")
        self.assertEqual(s.garanzia.stato("RO")["stato"], "in_garanzia")


if __name__ == "__main__":
    unittest.main()
