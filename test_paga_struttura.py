"""GUARDIA — Paga in Struttura (fase188): i conti dell'anticipo/saldo/fee, blindati.

Nasce dall'obiezione (sacrosanta) del fondatore: su 1 sola notte, o con carta extra-UE, il
costo FISSO di Stripe puo' far PERDERE soldi. La regola decisa (voce 316): l'ospite spende uguale
online e in struttura; l'host paga il servizio (`SERVIZIO_BPS` del soggiorno) e assorbe la
copertura carta -> cosi' NON perdiamo mai, anzi guadagniamo le briciole anche a commissione 0%.

Questa guardia prova, su ogni scenario:
  1. TOTALE OSPITE: ospite_paga_totale == prezzo (il servizio non lo paga lui).
  2. CONSERVAZIONE: anticipo_online + saldo_in_loco == ospite_paga_totale.
  3. NIENTE GIRO STORTO: host_incassa == saldo_in_loco (l'host prende il suo netto TUTTO dal
     saldo diretto in loco; noi non gli restituiamo NULLA) == prezzo - commissione - servizio -
     gateway.
  4. BOOKINVIP NON CI PERDE MAI, nemmeno 1 notte extra-UE: il gateway copre il costo Stripe
     peggiore (0.25 fisso + 3.25%), e col servizio ci guadagniamo pure.
  5. Non negativi; input assurdi ok; commissione clampata al prezzo.
"""

import unittest

import fase188_paga_struttura as PS


def _stripe_peggiore(importo_cents):
    """Costo Stripe caso PEGGIORE (carta extra-UE/commerciale): 0.25 fisso + 3.25%.
    CONFERMATO sull'API vera il 2026-08-09 (modalita' prova): 67 cents su 1300 e 675 su
    20000 sono esattamente 3,25% + 25."""
    return 25 + importo_cents * 325 // 10000


def _stripe_peggiore_valuta_estera(importo_cents):
    """Come sopra, MA quando l'annuncio non e' nella valuta in cui incassiamo: Stripe deve
    CONVERTIRE e aggiunge il 2%. Il conto e' italiano e tiene solo euro (misurato:
    `country: IT`, `default_currency: eur`, nessun altro saldo), quindi su un annuncio in
    altra valuta la conversione non e' evitabile.
    MISURATO sull'API vera: la commissione torna in DUE voci separate -- carta e
    conversione (es. `stripe_fee=346` + `stripe_fee=587` su un addebito da 200 USD)."""
    return 25 + importo_cents * 525 // 10000


class TestConti(unittest.TestCase):

    def _controlla(self, prezzo, notti, comm, **kw):
        r = PS.calcola(prezzo, notti, comm, **kw)
        # 1. totale ospite = prezzo
        self.assertEqual(r["ospite_paga_totale_cents"], prezzo)
        # 2. conservazione
        self.assertEqual(r["anticipo_online_cents"] + r["saldo_in_loco_cents"],
                         r["ospite_paga_totale_cents"], "anticipo+saldo != totale: %s" % r)
        # 3. NIENTE GIRO STORTO: l'host prende tutto dal saldo diretto, noi non restituiamo nulla
        self.assertEqual(r["host_incassa_cents"], r["saldo_in_loco_cents"],
                         "host_incassa != saldo -> ci sarebbe un giro di soldi all'host: %s" % r)
        self.assertEqual(r["host_incassa_cents"],
                         prezzo - r["commissione_cents"] - r["fee_cents"] - r["gateway_cents"])
        self.assertEqual(r["noi_incassiamo_cents"], r["commissione_cents"] + r["fee_cents"])
        # niente negativi
        for k, v in r.items():
            self.assertGreaterEqual(v, 0, "%s negativo: %s" % (k, r))
        # 4. BOOKINVIP NON CI PERDE: gateway trattenuto >= costo Stripe peggiore sull'anticipo
        if r["anticipo_online_cents"] > 0:
            self.assertGreaterEqual(
                r["gateway_cents"], _stripe_peggiore(r["anticipo_online_cents"]),
                "il gateway NON copre Stripe peggiore -> BookinVIP ci perde: %s" % r)
        return r

    def test_UNA_NOTTE_non_si_perde_MAI(self):
        # il caso che preoccupa il fondatore: 1 notte, host nuovo 0%, carta extra-UE (peggiore)
        r = self._controlla(2000, 1, 0)
        # noi incassiamo il servizio, e il gateway copre Stripe col margine -> GUADAGNO, mai perdita
        guadagno_reale = r["noi_incassiamo_cents"] + (r["gateway_cents"]
                                                      - _stripe_peggiore(r["anticipo_online_cents"]))
        self.assertGreater(guadagno_reale, 0,
                           "su 1 notte 0%% NON dobbiamo perdere: guadagno=%d" % guadagno_reale)
        self.assertEqual(r["fee_cents"], 60, "il servizio e' il 3% di 20,00")

    def test_valuta_estera_il_gateway_deve_coprire_ANCHE_la_conversione(self):
        """Se l'annuncio non e' nella valuta in cui incassiamo, Stripe CONVERTE e aggiunge
        il 2%: la copertura carta deve tenerne conto, altrimenti «paga in struttura» va
        sotto costo esattamente come ci andava il vecchio 3% secco.

        MISURATO il 2026-08-10 prima della riparazione (`fase188.calcola` senza saperlo):
            prezzo  50 EUR -> gateway  83, costo estera  71  -> coperto (il margine regge)
            prezzo 200 EUR -> gateway 134, costo estera 152  -> SCOPERTO di 18
            prezzo 500 EUR -> gateway 234, costo estera 315  -> SCOPERTO di 81
        Sotto i ~150 EUR i 30 centesimi di sicurezza voluti dal fondatore bastano da soli;
        sopra, il buco CRESCE con l'importo -- la stessa forma del difetto principale.

        ⛔ E' un difetto VIVO, non teorico: `PAGA_STRUTTURA_ATTIVO=1` e' acceso in
        produzione (misurato sul contenitore vero il 2026-08-09)."""
        for prezzo in (5000, 10000, 20000, 50000, 100000):
            with self.subTest(prezzo=prezzo):
                r = PS.calcola(prezzo, 2, prezzo * 10 // 100, valuta_estera=True)
                anticipo = r["anticipo_online_cents"]
                atteso = _stripe_peggiore_valuta_estera(anticipo)
                self.assertGreaterEqual(
                    r["gateway_cents"], atteso,
                    "annuncio in valuta estera su %d cents: la copertura carta rende %d "
                    "ma Stripe (carta + conversione) costa %d sull'anticipo di %d -> "
                    "ci rimettiamo %d cents"
                    % (prezzo, r["gateway_cents"], atteso, anticipo,
                       atteso - r["gateway_cents"]))

    def test_il_conto_scritto_a_mano_su_trecento_euro(self):
        # 300,00 con commissione 30,00: servizio 9,00; carta = il 5% dell'anticipo di 41,05, cioe'
        # 2,05 (piu' del 3,25% + 0,55, che fa 1,88); all'host di persona 258,95
        r = self._controlla(30000, 1, 3000)
        self.assertEqual((r["fee_cents"], r["gateway_cents"], r["anticipo_online_cents"],
                          r["host_incassa_cents"]), (900, 205, 4105, 25895))

    def test_scaglioni_e_notti(self):
        for comm in (0, 960, 2400, 3000):
            for prezzo, notti in ((2000, 1), (12000, 3), (30000, 1), (200000, 14)):
                if comm <= prezzo:
                    r = self._controlla(prezzo, notti, comm)
                    self.assertEqual(r["fee_cents"], prezzo * 3 // 100)   # le notti non contano

    def test_prezzo_minuscolo_non_solleva_e_host_non_negativo(self):
        r = self._controlla(300, 1, 0)
        self.assertGreaterEqual(r["host_incassa_cents"], 0)

    def test_input_assurdi_non_sollevano(self):
        for prezzo, notti, comm in ((None, None, None), (-5, 0, -9), ("x", "y", "z"),
                                    (0, 1, 0), (10 ** 9, 1, 10 ** 9), (True, False, True)):
            try:
                r = PS.calcola(prezzo, notti, comm)
            except Exception as e:
                self.fail("solleva su (%r,%r,%r): %s" % (prezzo, notti, comm, e))
            for v in r.values():
                self.assertGreaterEqual(v, 0)

    def test_commissione_maggiore_del_prezzo_clampata(self):
        r = PS.calcola(1000, 1, 999999)
        self.assertLessEqual(r["commissione_cents"], 1000)
        self.assertGreaterEqual(r["host_incassa_cents"], 0)


class TestIlServizioLoPagaLHost(unittest.TestCase):
    """Voce 316 (deciso dal fondatore il 23/12/2026): in struttura l'ospite spende quanto online;
    il servizio e' una percentuale del soggiorno e lo paga l'HOST."""

    def test_l_ospite_spende_quanto_online(self):
        for prezzo in (100, 5000, 10000, 30000, 123457, 10 ** 7):
            for notti in (1, 3, 30):
                for bps in (0, 800, 1000):
                    with self.subTest(prezzo=prezzo, notti=notti, bps=bps):
                        r = PS.calcola(prezzo, notti, prezzo * bps // 10000)
                        self.assertEqual(r["ospite_paga_totale_cents"], prezzo)

    def test_le_cifre_dette_al_fondatore(self):
        # 300,00 EUR, tre notti: (commissione) -> (anticipo online, saldo dell'host)
        for comm, anticipo, saldo in ((0, 987, 29013), (2400, 3473, 26527), (3000, 4105, 25895)):
            with self.subTest(comm=comm):
                r = PS.calcola(30000, 3, comm)
                self.assertEqual((r["fee_cents"], r["anticipo_online_cents"],
                                  r["saldo_in_loco_cents"], r["host_incassa_cents"]),
                                 (900, anticipo, saldo, saldo))

    def test_il_servizio_non_dipende_dalle_notti(self):
        self.assertEqual(PS.calcola(30000, 1, 0), dict(PS.calcola(30000, 30, 0), notti=1))

    def test_il_servizio_si_conta_sul_soggiorno_non_sulla_tassa_di_soggiorno(self):
        # totale 306,00 = 300,00 di soggiorno + 6,00 di tassa, che e' del Comune
        r = PS.calcola(30600, 3, 0, base_servizio_cents=30000)
        self.assertEqual((r["fee_cents"], r["ospite_paga_totale_cents"]), (900, 30600))


class TestLaPenaleInStruttura(unittest.TestCase):
    """Voce 316 (deciso il 25/12/2026): chi cancella tardi una prenotazione in struttura paga la
    penale della politica scelta dall'host, come online, ma mai piu' di UNA notte."""

    #   politica            giorni   tre notti da 100,00    una notte da 100,00
    TABELLA = (("flessibile",        0, 10000,  5000),
               ("flessibile",        1,     0,     0),
               ("moderata",          0, 10000, 10000),
               ("moderata",          1, 10000,  5000),
               ("moderata",          4, 10000,  5000),
               ("moderata",          5,     0,     0),
               ("rigida",            6, 10000, 10000),
               ("rigida",            7, 10000,  5000),
               ("rigida",           29, 10000,  5000),
               ("rigida",           30,     0,     0),
               ("non_rimborsabile",  0, 10000, 10000),
               ("non_rimborsabile", 90, 10000, 10000))

    def test_la_minore_fra_la_politica_dell_host_e_una_notte(self):
        for politica, giorni, tre, una in self.TABELLA:
            with self.subTest(politica=politica, giorni=giorni):
                self.assertEqual(PS.penale_cents(30000, 3, giorni, politica), tre)
                self.assertEqual(PS.penale_cents(10000, 1, giorni, politica), una)

    def test_nelle_48_ore_di_ripensamento_nessuna_penale(self):
        for politica, giorni, _tre, _una in self.TABELLA:
            with self.subTest(politica=politica, giorni=giorni):
                self.assertEqual(
                    PS.penale_cents(30000, 3, giorni, politica, entro_ripensamento=True), 0)

    def test_quella_letta_prima_di_pagare_e_la_piu_alta_possibile(self):
        # il preventivo mostra la penale di chi cancella il giorno stesso: nessun altro giorno
        # puo' costare di piu'
        for politica in ("flessibile", "moderata", "rigida", "non_rimborsabile"):
            for notti in (1, 2, 3, 30):
                letta = PS.penale_cents(12345 * notti, notti, 0, politica)
                for giorni in range(0, 61):
                    self.assertLessEqual(PS.penale_cents(12345 * notti, notti, giorni, politica),
                                         letta, (politica, notti, giorni))

    def test_un_prezzo_o_notti_assurdi_non_fanno_addebitare_niente_di_strano(self):
        for prezzo in (None, "300", -5, True, 0):
            with self.subTest(prezzo=prezzo):
                self.assertEqual(PS.penale_cents(prezzo, 3, 0, "rigida"), 0)
        for notti in (0, -1, None):
            with self.subTest(notti=notti):
                self.assertEqual(PS.penale_cents(10000, notti, 0, "rigida"), 10000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
