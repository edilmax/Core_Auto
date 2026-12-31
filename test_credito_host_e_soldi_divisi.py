"""Voci 461 e 463 di RIPRENDI: il credito dell'host e la penale già presa, quando i soldi si dividono.

IL CONTO A MANO, uguale per tutte. L'ospite paga 400,00 (quattro notti da 100,00).
  Noi teniamo 72,00: 60,00 di commissione e 12,00 di tariffa tecnica (le percentuali del banco).
  All'host 328,00. Il credito dell'host paga una parte dei NOSTRI 60,00 e alza il suo bonifico:
    credito 20,00  -> usati 20,00, a noi 52,00, all'host 348,00
    credito 50,00  -> usati 50,00, a noi 22,00, all'host 378,00
    credito 100,00 -> usati 60,00, a noi 12,00, all'host 388,00   (copre tutta la commissione)

LA REGOLA: il credito segue la commissione che ci teniamo davvero.
  · tenuta tutta (arbitro, cancellazione rigida): il credito l'ha pagata, vale tutto in soldi;
  · tenuta in parte (cancellazione con penale): quella parte in soldi, il resto torna credito;
  · se all'host non va niente (rimborso pieno, arbitro che dà tutto all'ospite): torna tutto credito.
Quello che torna credito si scrive nel giornale (`storno_sconto`) PRIMA che parta il bonifico.
Vale sempre: soldi all'ospite + soldi all'host + quello che resta a noi = 400,00, e a noi mai sotto zero.

DOVE GUARDA, in fase83: `_cancella_prenotazione_sotto_chiave` (con `_divisa_dalla_cancellazione`,
`chiudi_proporzionale` e `compensato_su_payout`), `_admin_controversia_risolvi_sotto_chiave` (con
`_compensato_dalle_penali` e `riallinea_maturato`), `_admin_rimborso_sotto_chiave`,
`_completa_cancellazione_host`, `_sconto_che_resta`, `_credito_nella_riga`, `_penale_da_riaprire`,
`_rendi_credito_referral`, `_trasferisci_sotto_chiave`; in fase177 `sconto_in_vigore`; in fase186
`quota_dell_host`.
"""
import contextlib
import datetime as dt
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import fase177_financial_controller as giornale
import fase186_guardiano
import fase83_server
from collaudi import esame_percorso_ruoli as ruoli
from collaudi.esame_catene_admin import _PostaCheTiene, _StripeCheAccetta

INCASSO = 40000
USATO = {0: 0, 2000: 2000, 5000: 5000, 10000: 6000}     # credito dato -> credito che serve davvero


class _Spenta(BaseException):
    """La macchina che si spegne: non è un errore che il codice può prendere e raccontare."""


class _Tassi:
    """Un euro vale 170 yen, cambio di un'ora fa."""

    def stato(self):
        return {"eta_ore": 1.0}

    def tasso(self, _da, _a):
        return 170


class _Host:
    def __init__(self, tk, host_id, n):
        self.tk, self.id, self.n, self.conto = tk, host_id, n, "acct_CREDITO%d" % n


class _ConIlBanco(unittest.TestCase):
    """Server vero, archivi su file, uno Stripe finto che i bonifici li fa partire e se li ricorda.
    L'arrivo è fra due giorni: niente ripensamento di 48 ore, decide la politica dell'host."""

    def setUp(self):
        import fase85_pagamenti_stripe as pagamenti
        from fase101_stripe_connect import ProviderConnect
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        vera = pagamenti.ProviderStripe.__dict__["_fetch_reale"]
        self.addCleanup(setattr, pagamenti.ProviderStripe, "_fetch_reale", vera)
        ambiente = mock.patch.dict(os.environ)
        ambiente.start()
        self.addCleanup(ambiente.stop)
        self.b = ruoli.Banco(self.d)
        self.sis, self.router = self.b.sis, self.b.router
        self.sis.concierge._now = lambda: int(time.time())
        self.stripe = _StripeCheAccetta()
        self.sis.connect = ProviderConnect("sk_test_credito", fetch=self.stripe.post,
                                           fetch_get=self.stripe.get)
        self.sis.email_provider = _PostaCheTiene()
        s, self.fondatore = self.b.bunker_headers()
        self.assertEqual(200, s, "PREMESSA: il pannello del fondatore non si apre")
        self.quanti = 0

    # ── i gesti ─────────────────────────────────────────────────────────────
    def host(self, credito=0):
        self.quanti += 1
        h = _Host(*self.b.registra_host("host%d@esame.it" % self.quanti), self.quanti)
        self.sis.registro_host.imposta_stripe_account(h.id, h.conto)
        if credito:
            self.assertTrue(self.sis.viral.rendi_credito(h.id, credito, "prova:%s" % h.id))
        return h

    def casa(self, h, prezzo=10000, nome="casa", **altro):
        slug, oggi = "%s-%d" % (nome, h.n), dt.date.today()
        self.da, self.a = ((oggi + dt.timedelta(days=g)).isoformat() for g in (2, 6))
        s, c = self.b.g("POST", "/api/host/pubblica", dict(
            {"slug": slug, "titolo": "Casa", "citta": "Roma", "paese": "IT",
             "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": prezzo, "capacita": 4}, **altro), h.tk)
        self.assertIn(s, (200, 201), c)
        s, c = self.b.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": self.da, "a": self.a, "unita_totali": 9,
            "prezzo_netto_cents": prezzo}, h.tk)
        self.assertEqual(200, s, c)
        return slug

    def paga(self, slug):
        """Una prenotazione pagata: (riferimento, voucher)."""
        from fase87_stripe_webhook import firma_di_test
        s, q = self.b.g("POST", "/api/concierge/quote", {
            "alloggio_id": slug, "check_in": self.da, "check_out": self.a, "party": 2})
        self.assertEqual(200, s, q)
        s, r = self.b.g("POST", "/api/concierge/book",
                        {"quote_token": q["quote_token"], "email": "ospite@esame.it"})
        self.assertEqual(201, s, r)
        rif = r["riferimento"]
        pl = json.dumps({"type": "checkout.session.completed", "data": {"object": {
            "id": "cs_pi_" + rif[:16], "payment_intent": "pi_" + rif[:16],
            "metadata": {"riferimento": rif}}}})
        self.router.gestisci("POST", "/api/payments/webhook", {}, pl, {
            "Stripe-Signature": firma_di_test(pl, "whsec_x", int(time.time()))})
        return rif, r["voucher_token"]

    def arbitro(self, rif, percento):
        """La contestazione, poi la rotta vera del pannello: (codice, risposta)."""
        self.sis.garanzia.contesta(rif, "non corrisponde")
        self.sis.payout.aggiorna_stato(rif, "trattenuto")
        return self.b.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif, "percentuale_ospite": percento}, self.fondatore)

    def cancella(self, voucher):
        s, c = self.b.g("POST", "/api/concierge/cancella", {"voucher_token": voucher})
        self.assertEqual(200, s, c)

    def fai(self, strada, rif, voucher):
        """«conferma» · «arbitro 30» (percento all'ospite) · «cancella ...» (la politica è della casa)."""
        cosa, _, quanto = strada.partition(" ")
        if cosa == "conferma":
            self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))
        elif cosa == "arbitro":
            s, c = self.arbitro(rif, int(quanto))
            self.assertEqual(200, s, c)
        else:
            self.cancella(voucher)

    def giro(self):
        """I passi del giro orario che muovono i bonifici."""
        self.router._finisci_cancellazioni_a_meta()
        self.router._ritenta_bonifici_fermi()
        self.router._segui_bonifici_in_viaggio()

    # ── le letture ──────────────────────────────────────────────────────────
    def riga(self, rif):
        return (self.sis.payout.info(rif) or {}).get("minori")

    def partiti(self, rif):
        return [t["amount"] for t in self.stripe.di(rif)]

    def credito(self, h):
        return self.sis.viral.credito_disponibile(h.id)

    def somme(self, rif):
        s = {}
        for m in self.sis.finanza.movimenti(rif):
            s[m["tipo"]] = s.get(m["tipo"], 0) + int(m["importo_cents"] or 0)
        return s

    def dal_pagamento(self, strada, credito=0, **altro):
        """Host nuovo col suo credito, casa, ospite che paga: (host, riferimento, voucher)."""
        if strada.startswith("cancella "):
            altro["politica_cancellazione"] = strada.split()[1]
        h = self.host(credito)
        rif, voucher = self.paga(self.casa(h, **altro))
        return h, rif, voucher

    def con_penale(self, credito, politica, prezzo_dell_altra=10000):
        """Due prenotazioni pagate; l'host cancella la seconda e la penale (il 15% di quella) si prende
        subito dal bonifico della prima: (host, riferimento e voucher della prima)."""
        h = self.host(credito)
        rif, voucher = self.paga(self.casa(h, politica_cancellazione=politica))
        altra, _ = self.paga(self.casa(h, prezzo_dell_altra, "altra"))
        piena, penale = self.riga(rif), prezzo_dell_altra * 4 * 15 // 100
        s, c = self.b.g("POST", "/api/host/cancella", {"riferimento": altra}, h.tk)
        self.assertEqual(200, s, c)
        self.assertEqual(penale, piena - self.riga(rif), "PREMESSA: penale presa dalla riga")
        return h, rif, voucher

    @contextlib.contextmanager
    def ascolta(self, *marche):
        """Le righe ERROR del registro che portano una delle marche."""
        dette = []
        with self.assertLogs("core_auto", level="ERROR") as reg:
            fase83_server.logger.error("segno")          # assertLogs vuole almeno una riga
            yield dette
        dette.extend(x for x in reg.output if any(m in x for m in marche))


class TestOgniStradaDeiSoldi(_ConIlBanco):
    def _conta(self, strada, ospite, host, torna, noi):
        """`host`, `torna`, `noi`: {credito dato: centesimi}, scritti a mano nella prova."""
        for credito in host:
            with self.subTest(strada=strada, credito=credito):
                self.assertEqual(ospite + host[credito] + noi[credito], INCASSO, "conto a mano sbagliato")
                self.assertGreaterEqual(noi[credito], 0, "conto a mano: ci rimettiamo noi")
                h, rif, voucher = self.dal_pagamento(strada, credito)
                resto = self.credito(h)
                self.assertEqual(USATO[credito], credito - resto, "PREMESSA: credito usato al pagamento")
                with self.ascolta("CREDITO REFERRAL") as dette:
                    self.fai(strada, rif, voucher)
                    self.giro()
                    self.giro()                          # il giro dopo non aggiunge e non toglie niente
                self.assertEqual([], dette, "va tutto bene e si grida lo stesso")
                libro, partiti = self.somme(rif), self.partiti(rif)
                self.assertEqual(ospite, libro.get("rimborso", 0), "PREMESSA: la parte dell'ospite")
                self.assertEqual(
                    ([host[credito]] if host[credito] else [], torna[credito]),
                    (partiti, self.credito(h) - resto), "(bonifici partiti, credito tornato)")
                #  il giornale dice lo sconto che resta: è la regola del freno ai bonifici (voce 457)
                garanzia = (self.sis.garanzia.stato(rif) or {}).get("host_riceve_cents") or 0
                if partiti:
                    self.assertEqual(sum(partiti), garanzia + libro.get("sconto_commissione", 0)
                                     - libro.get("storno_sconto", 0))
                self.assertTrue(self.sis.finanza.verifica_catena()["ok"])

    def test_l_ospite_conferma(self):
        self._conta("conferma", 0, host={0: 32800, 2000: 34800, 5000: 37800, 10000: 38800},
                    torna={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    noi={0: 7200, 2000: 5200, 5000: 2200, 10000: 1200})

    def test_rimborso_pieno(self):
        self._conta("cancella flessibile", 40000, host={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    torna={0: 0, 2000: 2000, 5000: 5000, 10000: 6000},
                    noi={0: 0, 2000: 0, 5000: 0, 10000: 0})

    def test_l_arbitro_da_ragione_all_host(self):
        """All'ospite niente: come se avesse confermato."""
        self._conta("arbitro 0", 0, host={0: 32800, 2000: 34800, 5000: 37800, 10000: 38800},
                    torna={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    noi={0: 7200, 2000: 5200, 5000: 2200, 10000: 1200})

    def test_l_arbitro_da_il_30_all_ospite(self):
        """I 328,00 si dividono: 98,40 e 229,60. La commissione ce la teniamo tutta."""
        self._conta("arbitro 30", 9840, host={0: 22960, 2000: 24960, 5000: 27960, 10000: 28960},
                    torna={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    noi={0: 7200, 2000: 5200, 5000: 2200, 10000: 1200})

    def test_l_arbitro_divide_a_meta(self):
        self._conta("arbitro 50", 16400, host={0: 16400, 2000: 18400, 5000: 21400, 10000: 22400},
                    torna={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    noi={0: 7200, 2000: 5200, 5000: 2200, 10000: 1200})

    def test_l_arbitro_da_tutto_all_ospite(self):
        """328,00 all'ospite, all'host niente soldi: il credito che aveva speso gli torna come credito."""
        self._conta("arbitro 100", 32800, host={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    torna={0: 0, 2000: 2000, 5000: 5000, 10000: 6000},
                    noi={0: 7200, 2000: 7200, 5000: 7200, 10000: 7200})

    def test_cancellazione_rigida(self):
        """All'ospite niente, la commissione ce la teniamo tutta."""
        self._conta("cancella rigida", 0, host={0: 32800, 2000: 34800, 5000: 37800, 10000: 38800},
                    torna={0: 0, 2000: 0, 5000: 0, 10000: 0},
                    noi={0: 7200, 2000: 5200, 5000: 2200, 10000: 1200})

    def test_cancellazione_a_meta(self):
        """200,00 all'ospite; dell'altra metà 164,00 all'host e 36,00 a noi. Metà commissione, metà
        credito in soldi. ⛔ Il credito INTERO in soldi è una perdita: 200 + 164 + 50 = 414 su 400."""
        self._conta("cancella moderata", 20000, host={0: 16400, 2000: 17400, 5000: 18900, 10000: 19400},
                    torna={0: 0, 2000: 1000, 5000: 2500, 10000: 3000},
                    noi={0: 3600, 2000: 2600, 5000: 1100, 10000: 600})

    def test_annuncio_in_yen(self):
        """L'ospite paga 60.000 yen, all'host 49.200. 50 euro di credito a 170 fanno 8.500 yen: 57.700.
        A metà 24.600 + 4.250 = 28.850 yen, e tornano 25,00 euro."""
        self.sis.tassi = _Tassi()
        for strada, giusto, torna in (("arbitro 0", 57700, 0), ("cancella rigida", 57700, 0),
                                      ("cancella moderata", 28850, 2500), ("arbitro 100", 0, 5000)):
            with self.subTest(strada=strada):
                h, rif, voucher = self.dal_pagamento(strada, 5000, prezzo=15000, valuta="JPY")
                self.assertEqual(57700, self.riga(rif), "PREMESSA")
                self.fai(strada, rif, voucher)
                self.giro()
                self.assertEqual(([giusto] if giusto else [], torna), (self.partiti(rif), self.credito(h)))

    def test_con_la_tassa_di_soggiorno(self):
        """2,00 a persona a notte, 16,00 in tutto: l'ospite paga 416,00 e la garanzia è 343,52 (la
        tariffa tecnica si prende su tutto l'incasso). Cancellando, la tassa torna tutta all'ospite e
        la base dell'host è 327,52. Rigida: 327,52 + 50. A metà: 163,76 + 25, e 25 di credito.
        Chi divide per la garanzia intera invece che per il soggiorno sbaglia di 1,17."""
        for politica, giusto, torna, reso in (("rigida", 37752, 0, 1600), ("moderata", 18876, 2500, 21600)):
            with self.subTest(politica=politica):
                h, rif, voucher = self.dal_pagamento("cancella " + politica, 5000, tassa_pp_notte_cents=200)
                self.assertEqual(34352, self.sis.garanzia.stato(rif)["importo_host_cents"], "PREMESSA")
                self.cancella(voucher)
                self.giro()
                self.assertEqual(reso, self.somme(rif).get("rimborso"), "PREMESSA: all'ospite")
                self.assertEqual(([giusto], torna), (self.partiti(rif), self.credito(h)))


class TestLaRigaContrariaVienePrima(_ConIlBanco):
    """Il freno ai bonifici (voce 457) legge il giornale nel momento in cui il bonifico parte."""

    def test_quando_il_bonifico_parte_il_giornale_dice_gia_lo_sconto_rimasto(self):
        for strada, sconto_rimasto in (("cancella moderata", 2500), ("cancella rigida", 5000),
                                       ("arbitro 50", 5000)):
            with self.subTest(strada=strada):
                _h, rif, voucher = self.dal_pagamento(strada, 5000)
                visti, vero = [], self.stripe.post

                def guarda(url, body, headers, _rif=rif, _visti=visti, _vero=vero):
                    if body is not None:
                        libro = self.somme(_rif)
                        _visti.append(libro.get("sconto_commissione", 0) - libro.get("storno_sconto", 0))
                    return _vero(url, body, headers)
                with mock.patch.object(self.sis.connect, "_fetch", guarda):
                    self.fai(strada, rif, voucher)
                    self.giro()
                self.assertEqual([sconto_rimasto], visti)
                garanzia = self.sis.garanzia.stato(rif)["host_riceve_cents"]
                self.assertEqual([garanzia + sconto_rimasto], self.partiti(rif))


class TestLaMacchinaSiSpegne(_ConIlBanco):
    def test_l_arbitro_spento_a_meta_e_ripremuto(self):
        """Spenta dopo aver riscritto il bonifico, prima di chiudere la contestazione. Alla ripresa la
        riga è GIÀ quella giusta: 164 + 50, non una volta di meno né una di più."""
        _h, rif, _ = self.dal_pagamento("arbitro", 5000)
        with mock.patch.object(self.sis.garanzia, "risolvi", side_effect=_Spenta()):
            with self.assertRaises(_Spenta):
                self.arbitro(rif, 50)
        self.assertEqual(21400, self.riga(rif))
        s, c = self.arbitro(rif, 50)
        self.assertEqual(200, s, c)
        self.giro()
        self.assertEqual([21400], self.partiti(rif))

    def test_la_cancellazione_spenta_in_ogni_punto_del_credito(self):
        """L'ospite ripreme «cancella» (o ci pensa il giro orario): un bonifico solo, credito reso una
        volta sola, ovunque la macchina si sia spenta."""
        punti = (("prima della riga contraria", "finanza", "movimento"),
                 ("fra la riga e il credito", "viral", "rendi_credito"),
                 ("col credito reso e il bonifico pieno", "payout", "imposta_importo"))
        for politica, giusto, torna in (("moderata", 18900, 2500), ("rigida", 37800, 0)):
            for dove, chi, cosa in punti:
                if politica == "rigida" and chi != "payout":
                    continue                              # la rigida non rende credito: lì non passa
                for riprende in ("ospite", "giro"):
                    with self.subTest(politica=politica, dove=dove, riprende=riprende):
                        h, rif, voucher = self.dal_pagamento("cancella " + politica, 5000)
                        servizio = getattr(self.sis, chi)
                        vero = getattr(servizio, cosa)

                        def spegni(*a, _vero=vero, _cosa=cosa, **k):
                            if _cosa == "movimento" and k.get("tipo") != "storno_sconto":
                                return _vero(*a, **k)
                            raise _Spenta()
                        with mock.patch.object(servizio, cosa, spegni):
                            with self.assertRaises(_Spenta):
                                self.cancella(voucher)
                        self.assertEqual("risolto", self.sis.garanzia.stato(rif)["stato"],
                                         "PREMESSA: i soldi sono già divisi")
                        if riprende == "ospite":
                            self.cancella(voucher)
                        else:
                            futuro = time.time() + 3 * 3600
                            with mock.patch("time.time", return_value=futuro):
                                self.giro()
                        self.giro()
                        self.assertEqual(([giusto], torna), (self.partiti(rif), self.credito(h)))

    def test_465_b_una_cancellazione_a_meta_non_la_paga_nessuna_strada(self):
        """Spenta fra la garanzia divisa e la riga riscritta: la riga dice ancora 378,00, all'host ne
        spettano 189,00. La ripresa non legge il giornale e si ferma. Un attimo dopo il giornale si
        legge di nuovo (o no): nessuno deve pagare quella riga finché la cancellazione non è finita."""
        fiscali = {"codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1, Roma",
                   "paese": "IT", "iban": "IT60X0542811101000000123456"}
        def a_mano(h, rif):                               # si preme per chi non ha Stripe
            self.sis.registro_host.imposta_stripe_account(h.id, "")
            self.b.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif}, self.fondatore)
            self.sis.registro_host.imposta_stripe_account(h.id, h.conto)
        strade = {
            "a mano": a_mano,
            "giro orario": lambda h, rif: self.router._ritenta_bonifici_fermi(),
            "verifica dell'host": lambda h, rif: self.b.g("POST", "/api/admin/verifica_stato", {
                "host_id": h.id, "stato": "verificato"}, self.fondatore),
            "dati fiscali": lambda h, rif: self.b.g("POST", "/api/host/dati_fiscali", fiscali, h.tk)}
        for strada, paga in strade.items():
            for leggibile in (True, False):
                with self.subTest(strada=strada, leggibile=leggibile):
                    h, rif, voucher = self.dal_pagamento("cancella moderata", 5000)
                    with mock.patch.object(self.sis.payout, "imposta_importo", side_effect=_Spenta()):
                        with self.assertRaises(_Spenta):
                            self.cancella(voucher)
                    with mock.patch.object(self.sis.finanza, "movimenti",
                                           side_effect=sqlite3.OperationalError("chiuso")):
                        self.router._finisci_cancellazioni_a_meta()
                        if not leggibile:
                            paga(h, rif)
                    if leggibile:
                        paga(h, rif)
                    self.assertEqual(([], "maturato", 37800), (
                        self.partiti(rif), self.sis.payout.stato_di(rif), self.riga(rif)))
                    self.giro()
                    self.giro()
                    self.assertEqual(([18900], 2500), (self.partiti(rif), self.credito(h)))

    def test_465_b_se_ha_deciso_l_arbitro_la_cancellazione_a_meta_non_ferma_l_host(self):
        """Date liberate, soldi ancora interi, e i soldi li divide l'arbitro: la riga è la sua, si paga."""
        _h, rif, voucher = self.dal_pagamento("cancella moderata", 5000)
        with mock.patch.object(self.sis.garanzia, "chiudi_proporzionale", side_effect=_Spenta()):
            with self.assertRaises(_Spenta):
                self.cancella(voucher)
        s, c = self.arbitro(rif, 50)
        self.assertEqual(200, s, c)
        self.giro()
        self.assertTrue(self.router._cancellazione_ospite_a_meta(rif), "PREMESSA: date libere, a metà")
        self.assertEqual([21400], self.partiti(rif))

    def test_l_arbitro_tutto_all_ospite_spento_prima_di_rendere_il_credito(self):
        h, rif, _ = self.dal_pagamento("arbitro", 5000)
        with mock.patch.object(self.sis.viral, "rendi_credito", side_effect=_Spenta()):
            with self.assertRaises(_Spenta):
                self.arbitro(rif, 100)
        s, c = self.arbitro(rif, 100)
        self.assertEqual(200, s, c)
        self.giro()
        self.assertEqual(([], 5000), (self.partiti(rif), self.credito(h)))


class TestChiUsavaLaGaranziaComeTetto(_ConIlBanco):
    """Con la riga giusta (garanzia più credito) chi confrontava con la sola garanzia farebbe danni."""

    def _rigida_senza_stripe(self):
        h, rif, voucher = self.dal_pagamento("cancella rigida", 5000)
        self.sis.registro_host.imposta_stripe_account(h.id, "")
        self.cancella(voucher)
        self.giro()
        self.assertEqual([], self.partiti(rif), "PREMESSA: senza Stripe non parte niente")
        self.assertEqual(37800, self.riga(rif))
        return h, rif

    def test_l_host_collega_stripe_dopo_la_cancellazione(self):
        h, rif = self._rigida_senza_stripe()
        self.sis.registro_host.imposta_stripe_account(h.id, h.conto)
        self.giro()
        self.assertEqual([37800], self.partiti(rif))

    def test_il_freno_non_paga_in_soldi_il_credito_gia_tornato(self):
        """Voce 457 con la 461. L'arbitro dà tutto all'ospite: all'host zero, e i 50,00 gli tornano credito.
        Una riga da 50,00 rimasta lì li pagherebbe una seconda volta, in soldi: nemmeno un centesimo."""
        h, rif, _ = self.dal_pagamento("arbitro", 5000)
        s, c = self.arbitro(rif, 100)
        self.assertEqual((200, 5000), (s, self.credito(h)), c)
        pd = self.sis.payout
        self.assertTrue(pd.registra_maturato(rif, h.id, 1, "EUR"), "PREMESSA: la riga c'è")
        self.assertEqual("conti_non_tornano", self.router._trasferisci_all_host(rif, 1))
        self.giro()
        self.assertEqual([], self.partiti(rif))
        self.assertEqual([("oltre_dovuto", "bonifico 1, spetta 0")],
                         [(f["codice"], f["perche"]) for f in pd.fermi_aperti() if f["chi"] == rif])

    def test_il_guardiano_tace_sulla_riga_giusta_e_grida_su_un_centesimo_in_piu(self):
        def trovate():
            return [r["prenotazione_id"] for r in fase186_guardiano
                    ._soldi_su_rimborsata(self.sis, int(time.time()))["payout_su_rimborsata"]]
        _h, rif = self._rigida_senza_stripe()
        self.assertEqual([], trovate())
        self.sis.payout.imposta_importo(rif, 37801)
        self.assertEqual(1, len(trovate()), "un centesimo oltre la quota e il guardiano tace")
        self.sis.payout.imposta_importo(rif, 37800)
        with mock.patch.object(self.sis.finanza, "movimenti", side_effect=sqlite3.OperationalError("chiuso")):
            with self.assertLogs("core_auto.guardiano", level="WARNING") as reg:
                self.assertEqual(1, len(trovate()), "giornale che non si legge: meglio un grido in più")
        self.assertIn("OperationalError: chiuso", "\n".join(reg.output), "non si dice perché non si legge")

    def test_chi_salda_i_debiti_e_chi_segue_il_bonifico_fino_in_banca(self):
        h, rif = self._rigida_senza_stripe()
        self.assertFalse(fase83_server._non_sono_dell_host(self.sis, self.sis.payout.info(rif)),
                         "sono dell'host: il suo debito si può saldare da qui")
        self.sis.registro_host.imposta_stripe_account(h.id, h.conto)
        self.giro()
        self.assertEqual("in_transito", self.sis.payout.stato_di(rif), "PREMESSA: partito")
        with mock.patch.object(type(self.sis.connect), "stato_versamento", create=True,
                               new=lambda *a, **k: {"stato": "arrivato", "payout": "po_1", "bonifico": ""}):
            with self.ascolta("PRENOTAZIONE CHIUSA") as dette:
                self.router._segui_bonifici_in_viaggio()
        self.assertEqual("pagato", self.sis.payout.stato_di(rif), "PREMESSA: arrivato in banca")
        self.assertEqual([], dette, "sono soldi dell'host, non da recuperare")

    def test_partito_il_bonifico_col_credito_resta_il_pulsante_per_rimborsare_l_ospite(self):
        """Il freno del pulsante chiede «all'host è uscito più della sua quota?»: la quota è col credito."""
        for strada, uscito, dovuto in (("arbitro 50", 21400, 16400), ("cancella moderata", 18900, 20000),
                                       ("arbitro 0", 37800, 0)):
            with self.subTest(strada=strada):
                _h, rif, voucher = self.dal_pagamento(strada, 5000)
                self.fai(strada, rif, voucher)
                self.giro()
                self.assertEqual([uscito], self.partiti(rif))
                righe = [r for r in self.b.rimborsi_admin() if r["riferimento"] == rif]
                self.assertEqual([(dovuto, [], True)] if dovuto else [],
                                 [(r["dovuto_cents"], r["manca"], r["bottone"]) for r in righe])

    def test_465_c_il_pulsante_resta_anche_se_manca_la_riga_contraria(self):
        """Cancellazione a metà: 200,00 all'ospite. La riga `storno_sconto` può non esserci: non si è
        scritta, o i soldi si sono divisi prima di questa versione (allora all'host 164,00, senza
        credito). Contando il credito intero 200 + 164 + 50 = 414 su 400, e il pulsante spariva.
        Un centesimo oltre i 189,00 all'host e il pulsante deve sparire davvero."""
        vero = self.sis.finanza.movimento

        def senza_riga(*a, **k):
            return None if k.get("tipo") == "storno_sconto" else vero(*a, **k)
        for prima, uscito in (("non si è scritta", 18900), ("versione vecchia", 16400)):
            with self.subTest(prima=prima):
                _h, rif, voucher = self.dal_pagamento("cancella moderata", 5000)
                guasto = (mock.patch.object(self.sis.finanza, "movimento", senza_riga)
                          if uscito == 18900 else
                          mock.patch.object(self.router, "_sconto_che_resta", return_value=0))
                with guasto:
                    self.cancella(voucher)
                self.giro()
                self.assertEqual([uscito], self.partiti(rif), "PREMESSA")
                self.assertNotIn("storno_sconto", self.somme(rif), "PREMESSA")

                def scheda(_rif=rif):
                    return [(r["dovuto_cents"], r["manca"], r["bottone"])
                            for r in self.b.rimborsi_admin() if r["riferimento"] == _rif]
                self.assertEqual([(20000, [], True)], scheda())
                self.sis.finanza.movimento(
                    tipo="payout_host", riferimento=rif, soggetto="host:x", importo_cents=18901 - uscito,
                    valuta="EUR", causale="uno di troppo", evento_id="uno:" + rif)
                self.assertEqual([(20000, ["payout_gia_pagato"], False)], scheda())

    def test_465_c_la_rigida_con_la_tassa_conta_il_credito_intero(self):
        """Rigida: all'ospite torna la sola tassa (16,00), all'host 327,52 + 50,00. La riga contraria
        non c'è perché non deve esserci."""
        _h, rif, voucher = self.dal_pagamento("cancella rigida", 5000, tassa_pp_notte_cents=200)
        self.cancella(voucher)
        self.giro()
        self.assertEqual([37752], self.partiti(rif))
        self.assertEqual([(1600, [], True)], [(r["dovuto_cents"], r["manca"], r["bottone"])
                                              for r in self.b.rimborsi_admin() if r["riferimento"] == rif])

    def test_e_se_all_host_e_uscito_un_centesimo_di_troppo_il_pulsante_sparisce(self):
        _h, rif, _ = self.dal_pagamento("arbitro", 5000)
        self.arbitro(rif, 50)
        self.giro()
        self.sis.finanza.movimento(tipo="payout_host", riferimento=rif, soggetto="host:x", importo_cents=1,
                                   valuta="EUR", causale="uno di troppo", evento_id="uno:" + rif)
        riga = [r for r in self.b.rimborsi_admin() if r["riferimento"] == rif][0]
        self.assertEqual((["payout_gia_pagato"], False), (riga["manca"], riga["bottone"]))


class TestLaPenaleGiaPresa(_ConIlBanco):
    """Voce 463: la penale di B è già uscita dal bonifico di A, poi i soldi di A si dividono."""

    def test_a_la_penale_gia_presa_non_si_rende(self):
        """328 (o 164 a metà) + credito - 60 di penale."""
        for credito, strada, giusto in ((0, "arbitro 0", 26800), (0, "cancella rigida", 26800),
                                        (0, "cancella moderata", 10400), (5000, "arbitro 0", 31800),
                                        (5000, "cancella rigida", 31800), (5000, "cancella moderata", 12900)):
            with self.subTest(strada=strada, credito=credito):
                _h, rif, voucher = self.con_penale(credito, strada.split()[1] if "cancella" in strada else "rigida")
                self.fai(strada, rif, voucher)
                self.giro()
                self.assertEqual([giusto], self.partiti(rif))

    def test_b_tutto_all_ospite_la_penale_scoperta_si_dice_giusta(self):
        """A chi deve riaprirla a mano va detto 60,00, qualunque credito ci fosse nella riga."""
        for credito in (0, 5000, 10000):
            with self.subTest(credito=credito):
                h, rif, _ = self.con_penale(credito, "rigida")
                resto = self.credito(h)
                with self.ascolta("PENALE COMPENSATA OLTRE") as dette:
                    self.arbitro(rif, 100)
                self.assertEqual(1, len(dette), "nessuno dice che alla penale mancano 60,00")
                self.assertRegex(dette[0], r"mancano \D{0,4}60[.,]00")
                self.assertIn("togliere questa cifra dalla riga «stornoND-", dette[0])
                self.assertEqual(USATO[credito], self.credito(h) - resto)

    def test_b_la_penale_ha_consumato_tutta_la_riga_e_l_arbitro_divide(self):
        """La penale (420,00) si è presa tutti i 378,00 della riga: la quota dell'arbitro col credito è
        214,00, quindi alla penale ne mancano 164,00 e all'host non parte niente."""
        h = self.host(5000)
        rif, _ = self.paga(self.casa(h))
        altra, _ = self.paga(self.casa(h, 70000, "altra"))
        s, c = self.b.g("POST", "/api/host/cancella", {"riferimento": altra}, h.tk)
        self.assertEqual(200, s, c)
        self.assertIsNone(self.riga(rif), "PREMESSA: la riga è stata consumata tutta")
        with self.ascolta("PENALE COMPENSATA OLTRE") as dette:
            s, c = self.arbitro(rif, 50)
        self.assertEqual(200, s, c)
        self.giro()
        self.assertEqual([], self.partiti(rif))
        self.assertEqual(1, len(dette), dette)
        self.assertRegex(dette[0], r"mancano \D{0,4}164[.,]00")
        self.assertIn("togliere questa cifra dalla riga «stornoND-", dette[0])

    def _rendi_tutto(self, come, h, rif, voucher):
        if come == "l'ospite cancella gratis":
            return self.cancella(voucher)
        if come == "l'host cancella":
            s, c = self.b.g("POST", "/api/host/cancella", {"riferimento": rif}, h.tk)
        else:
            rec = self.sis.pagamenti_pendenti.info(rif)
            s, c = self.b.g("POST", "/api/admin/rimborso", {k: rec[k] for k in (
                "alloggio_id", "check_in", "check_out", "idem_key")}, self.fondatore)
        self.assertEqual(200, s, c)

    def test_d_i_soldi_tornano_tutti_all_ospite_e_la_penale_scoperta_si_dice(self):
        """La penale di 60,00 si era pagata coi soldi di A, e quei soldi adesso tornano all'ospite di A:
        risulta pagata e non lo è. Lo diceva solo l'arbitro. Senza penale non si grida."""
        for come in ("l'ospite cancella gratis", "l'host cancella", "il pannello rimborsa"):
            for penale in (True, False):
                with self.subTest(come=come, penale=penale):
                    h, rif, voucher = (self.con_penale(5000, "flessibile") if penale else
                                       self.dal_pagamento("cancella flessibile", 5000))
                    with self.ascolta("PENALE COMPENSATA") as dette:
                        self._rendi_tutto(come, h, rif, voucher)
                        self.giro()
                    self.assertEqual(([], None), (self.partiti(rif), self.riga(rif)))
                    self.assertEqual(1 if penale else 0, len(dette), dette)
                    if penale:
                        self.assertRegex(dette[0], r"mancano \D{0,4}60[.,]00")

    def test_d_la_penale_presa_da_un_altra_riga_non_si_grida(self):
        """L'host ha una penale, ma si è presa la sua parte dal bonifico di un'altra prenotazione: qui
        non manca niente, e un allarme a vuoto insegna a non leggerli."""
        for come in ("l'ospite cancella gratis", "l'host cancella", "il pannello rimborsa"):
            with self.subTest(come=come):
                h, presa, _ = self.con_penale(0, "flessibile")
                rif, voucher = self.paga(self.casa(h, nome="terza", politica_cancellazione="flessibile"))
                self.assertEqual((26800, 32800), (self.riga(presa), self.riga(rif)), "PREMESSA")
                with self.ascolta("PENALE COMPENSATA") as dette:
                    self._rendi_tutto(come, h, rif, voucher)
                    self.giro()
                self.assertEqual((None, []), (self.riga(rif), dette))


class TestLaPenaleRimastaAMeta(_ConIlBanco):
    """Voce 466: l'host cancella, il giornale scrive la quota della penale e la macchina si spegne prima
    di toglierla dal bonifico. Qui le rotte vere: chi divide i soldi e chi li manda."""

    def setUp(self):
        super().setUp()
        self.avanti, base = 0, int(time.time())
        self.sis.finanza._now = self.sis.payout._now = lambda: base + self.avanti

    def a_meta(self, h, prezzo=10000):
        altra, _ = self.paga(self.casa(h, prezzo, "altra"))
        with mock.patch.object(self.sis.payout, "imposta_importo", side_effect=_Spenta()), \
                mock.patch.object(self.sis.payout, "rimuovi", side_effect=_Spenta()):
            with self.assertRaises(_Spenta):
                self.b.g("POST", "/api/host/cancella", {"riferimento": altra}, h.tk)

    def aperti(self, h):
        return [d["residuo_cents"] for d in self.sis.finanza.debiti_host(h.id, stato="aperto")]

    def test_l_arbitro_non_divide_finche_non_si_sa_della_penale(self):
        """Divideva la riga ancora intera: la penale contava come presa, l'host aveva anche quei soldi
        e nessuno lo diceva. Ora si aspetta, poi la penale torna debito: all'host quello che gli dà
        l'arbitro, e il debito per intero ancora da prendere."""
        for percento, prezzo, all_host in ((50, 10000, [16400]), (100, 10000, []),
                                           (50, 70000, [16400]), (100, 70000, [])):
            with self.subTest(percento=percento, prezzo=prezzo):
                self.avanti = 0
                h = self.host()
                s, c = self.b.g("POST", "/api/host/dati_fiscali", {
                    "codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1, Roma",
                    "paese": "IT", "iban": "IT60X0542811101000000123456"}, h.tk)
                self.assertEqual(200, s, c)      # sopra i 2.000 euro senza questi il bonifico aspetta
                rif, _ = self.paga(self.casa(h))
                self.a_meta(h, prezzo)
                self.avanti = 119
                s, c = self.arbitro(rif, percento)
                self.assertEqual((503, "service_unavailable"), (s, c.get("errore")))
                self.assertEqual((32800, "contestato", 0), (
                    self.riga(rif), self.sis.garanzia.stato(rif)["stato"],
                    self.somme(rif).get("rimborso", 0)), "si è mosso qualcosa")
                self.avanti = 120
                s, c = self.arbitro(rif, percento)
                self.assertEqual(200, s, c)
                fase83_server.sweep_hold_una_passata(self.sis, self.router)     # riapre la penale
                self.giro()
                self.assertEqual((all_host, [prezzo * 4 * 15 // 100]),
                                 (self.partiti(rif), self.aperti(h)))

    def test_il_bonifico_di_chi_ci_deve_dei_soldi_aspetta(self):
        """La quota a metà è di un altro host. Chi ha un debito aperto aspetta il giro dopo, o parte
        pagato intero; chi non deve niente non aspetta nessuno."""
        a, deve, libero = self.host(), self.host(), self.host()
        altra, _ = self.paga(self.casa(deve, nome="altra"))
        s, c = self.b.g("POST", "/api/host/cancella", {"riferimento": altra}, deve.tk)
        self.assertEqual((200, [6000]), (s, self.aperti(deve)), c)
        rif_deve, rif_libero = (self.paga(self.casa(h))[0] for h in (deve, libero))
        self.paga(self.casa(a))
        self.a_meta(a)
        with self.ascolta("codice: penali_ferme") as dette:
            for rif in (rif_deve, rif_libero):
                self.fai("conferma", rif, None)
                self.router._trasferisci_all_host(rif, 32800)
        self.assertEqual(([], [32800]), (self.partiti(rif_deve), self.partiti(rif_libero)))
        self.assertEqual(1, len(dette), dette)
        self.assertIn("BONIFICO FERMATO | RIF: %s |" % rif_deve, dette[0])
        self.avanti = 120
        self.giro()
        self.assertEqual(([26800], []), (self.partiti(rif_deve), self.aperti(deve)))


class TestQuandoQualcosaNonSiLegge(_ConIlBanco):
    def test_chi_paga_a_mano_legge_la_cifra_giusta(self):
        """Il registro dei bonifici non si aggiorna: il bonifico resta fermo e una persona paga a mano.
        La cifra scritta è quella col credito, non la sola garanzia."""
        for strada, metodo, marca, cifra in (
                ("arbitro 50", "riallinea_maturato", "BONIFICO DELL'HOST NON RIALLINEATO", 21400),
                ("cancella moderata", "imposta_importo", "importo_non_riallineato", 18900)):
            with self.subTest(strada=strada):
                _h, rif, voucher = self.dal_pagamento(strada, 5000)
                with mock.patch.object(self.sis.payout, metodo, return_value=False):
                    with self.ascolta(marca) as dette:
                        self.fai(strada, rif, voucher)
                self.assertEqual([], self.partiti(rif), "la riga non è scesa: non deve partire niente")
                self.assertEqual(1, len(dette), dette)
                self.assertRegex(dette[0].replace(".", "").replace(",", ""), r"\b%d\b" % cifra)

    def test_la_riga_contraria_non_atterra_il_credito_torna_lo_stesso_e_si_grida(self):
        h, rif, voucher = self.dal_pagamento("cancella moderata", 5000)
        vero = self.sis.finanza.movimento

        def rotto(*a, **k):
            return None if k.get("tipo") == "storno_sconto" else vero(*a, **k)
        with mock.patch.object(self.sis.finanza, "movimento", rotto):
            with self.ascolta("storno_sconto") as dette:
                self.cancella(voucher)
        self.assertEqual(1, len(dette), dette)
        self.assertEqual(([18900], 2500), (self.partiti(rif), self.credito(h)))

    def test_la_riga_del_bonifico_non_si_toglie_e_il_credito_non_torna(self):
        """L'arbitro dà tutto all'ospite ma il registro non toglie la riga dell'host, col credito
        dentro: finché una persona non la guarda, renderlo vorrebbe dire darlo due volte."""
        h, rif, _ = self.dal_pagamento("arbitro", 5000)
        with mock.patch.object(self.sis.payout, "rimuovi", return_value=False):
            with self.ascolta("RIGA DEL BONIFICO DELL'HOST NON TOLTA") as dette:
                s, c = self.arbitro(rif, 100)
        self.assertEqual(200, s, c)
        self.assertEqual((37800, 0, 1), (self.riga(rif), self.credito(h), len(dette)))
        self.assertNotIn("storno_sconto", self.somme(rif))

    def test_contestazione_persa_in_banca_il_credito_resta_speso(self):
        """Deciso il 30/12: i soldi li ha ripresi la banca, e il credito resta com'è (dopo il lancio)."""
        h, rif, _ = self.dal_pagamento("arbitro", 5000)
        self.sis.garanzia.contesta(rif, "non corrisponde")
        s, c = self.b.g("POST", "/api/admin/controversia/risolvi", {
            "riferimento": rif, "percentuale_ospite": 0, "esito_banca": "persa"}, self.fondatore)
        self.assertEqual((200, "persa"), (s, c.get("esito_banca")), c)
        self.giro()
        self.assertEqual((None, [], 0), (self.riga(rif), self.partiti(rif), self.credito(h)))
        self.assertNotIn("storno_sconto", self.somme(rif))

    @contextlib.contextmanager
    def _lettura_rotta(self, quale, resta=False):
        """La lettura numero `quale` del giornale fallisce, le altre no (con `resta`, neanche quelle dopo).
        Dentro: quante se ne sono fatte."""
        vera, fatte = self.sis.finanza.movimenti, []

        def movimenti(*a, **k):
            fatte.append(1)
            if len(fatte) == quale or (resta and len(fatte) > quale):
                raise sqlite3.OperationalError("database is locked")
            return vera(*a, **k)
        with mock.patch.object(self.sis.finanza, "movimenti", movimenti):
            yield fatte

    def test_465_a_una_lettura_fallita_non_toglie_il_credito_all_host(self):
        """L'arbitro divide a metà: 164,00 + 50,00. Una qualunque delle letture del giornale fallisce, una
        volta sola, anche alla ripresa di una decisione spenta: o si risponde 503 e si ripreme, o
        all'host arrivano comunque 214,00. Mai 50,00 (la riga giusta letta come una penale) né 164,00."""
        for spenta in (False, True):
            for quale in range(1, 30):
                with self.subTest(spenta=spenta, quale=quale):
                    _h, rif, _ = self.dal_pagamento("arbitro", 5000)
                    if spenta:
                        with mock.patch.object(self.sis.garanzia, "risolvi", side_effect=_Spenta()):
                            with self.assertRaises(_Spenta):
                                self.arbitro(rif, 50)
                    with self._lettura_rotta(quale) as fatte:
                        s, c = self.arbitro(rif, 50)
                    if s == 503:
                        self.assertEqual([], self.partiti(rif), "ha detto di riprovare, e ha pagato")
                        s, c = self.arbitro(rif, 50)
                    self.assertEqual(200, s, c)
                    self.giro()
                    self.assertEqual([21400], self.partiti(rif))
                if len(fatte) < quale:
                    break                                 # tutte le letture sono state rotte una volta
            self.assertGreater(quale, 2, "PREMESSA: nessuna lettura rotta")
            self.assertLess(quale, 29, "PREMESSA: non si è arrivati all'ultima lettura")

    def test_457_una_cancellazione_ripresa_a_giornale_chiuso_non_paga(self):
        """La macchina si è spenta a garanzia già divisa, e la cancellazione si riprende. Il giornale si
        chiude a una qualunque delle letture e resta chiuso: finché il freno non lo legge non parte
        niente, né adesso né al giro dei bonifici fermi. Riaperto, partono 189,00 una volta sola."""
        for riprende in ("ospite", "giro"):
            fermati = 0
            for quale in range(1, 30):
                with self.subTest(riprende=riprende, quale=quale):
                    h, rif, voucher = self.dal_pagamento("cancella moderata", 5000)
                    with mock.patch.object(self.sis.payout, "imposta_importo", side_effect=_Spenta()):
                        with self.assertRaises(_Spenta):
                            self.cancella(voucher)
                    self.assertEqual("risolto", self.sis.garanzia.stato(rif)["stato"],
                                     "PREMESSA: i soldi sono già divisi")
                    letti, freno = [], self.router._conti_fermi
                    with self._lettura_rotta(quale, resta=True) as fatte:
                        def conti(*a, _freno=freno, _fatte=fatte, _quale=quale, _letti=letti, **k):
                            esito = _freno(*a, **k)
                            _letti.append((esito, len(_fatte) < _quale))
                            return esito
                        with mock.patch.object(self.router, "_conti_fermi", conti):
                            if riprende == "ospite":
                                self.b.g("POST", "/api/concierge/cancella", {"voucher_token": voucher})
                            else:
                                self.router._finisci_cancellazioni_a_meta()
                            self.router._ritenta_bonifici_fermi()
                    fermati += ("conti_illeggibili", False) in letti
                    tutte_lette = len(fatte) < quale
                    self.assertEqual([18900] if ("", True) in letti else [], self.partiti(rif), letti)
                    self.giro()
                    self.giro()
                    self.assertEqual(([18900], 2500), (self.partiti(rif), self.credito(h)))
                if tutte_lette:
                    break
            self.assertTrue(tutte_lette, "PREMESSA: non si è arrivati all'ultima lettura")
            self.assertGreater(fermati, 0, "PREMESSA: il freno non ha mai trovato il giornale chiuso")

    def test_465_a_il_bonifico_fermo_col_giornale_chiuso_riparte_da_solo_e_intero(self):
        """L'host collega Stripe dopo la cancellazione rigida, e in quel giro il giornale non si legge: il
        credito conta zero, 378,00 sembrano troppi e il bonifico non parte. Il giro dopo li manda
        tutti: chi legge l'avviso NON deve dare i 50,00 a mano."""
        h, rif, voucher = self.dal_pagamento("cancella rigida", 5000)
        self.sis.registro_host.imposta_stripe_account(h.id, "")
        self.cancella(voucher)
        self.sis.registro_host.imposta_stripe_account(h.id, h.conto)
        with mock.patch.object(self.sis.finanza, "movimenti", side_effect=sqlite3.OperationalError("chiuso")):
            with self.ascolta("credito_non_letto") as dette:
                self.router._ritenta_bonifici_fermi()
        self.assertEqual(([], 1), (self.partiti(rif), len(dette)), dette)
        self.assertIn("non dare niente a mano", dette[0])
        self.giro()
        self.assertEqual([37800], self.partiti(rif))


class TestIlGiornale(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.fc = giornale.crea_financial_controller(self.d + "/fin.db")
        self.fc.inizializza_schema()
        for tipo, cents in (("incasso", 40000), ("commissione", 7200), ("sconto_commissione", 5000)):
            self._riga(tipo, cents)

    def _riga(self, tipo, cents):
        self.assertTrue(self.fc.movimento(tipo=tipo, riferimento="R1", soggetto="host:h1", importo_cents=cents,
                                          valuta="EUR", causale="prova", evento_id=tipo + ":R1"), tipo)

    def _in_vigore(self):
        return giornale.sconto_in_vigore(self.fc.movimenti("R1"))

    def test_lo_sconto_in_vigore(self):
        self.assertEqual(0, giornale.sconto_in_vigore([]))
        self.assertEqual(5000, self._in_vigore())
        self._riga("storno_sconto", 2000)
        self.assertEqual(3000, self._in_vigore())

    def test_lo_sconto_in_vigore_non_scende_sotto_zero(self):
        self._riga("storno_sconto", 5001)
        self.assertEqual(0, self._in_vigore())

    def test_col_rimborso_pieno_non_c_e_piu_sconto(self):
        """`storna_prenotazione` gira tutto all'ospite: lo sconto si è annullato con la commissione."""
        for tipo in ("storno_commissione", "debito_all_ospite"):
            with self.subTest(tipo=tipo):
                righe = self.fc.movimenti("R1") + [{"tipo": tipo, "importo_cents": 1}]
                self.assertEqual(0, giornale.sconto_in_vigore(righe))

    def test_la_riga_contraria_annulla_quella_dello_sconto(self):
        """Partita doppia: sconto e storno dello stesso importo lasciano i conti com'erano."""
        prima = dict(self.fc.saldi())
        self._riga("storno_sconto", 5000)
        dopo = self.fc.saldi()
        self.assertEqual(prima["ricavi_commissioni"] - 5000, dopo["ricavi_commissioni"])
        self.assertEqual(prima["debiti_vs_host"] + 5000, dopo["debiti_vs_host"])
        self.assertEqual(0, sum(dopo.values()))
        self.assertTrue(self.fc.verifica_catena()["ok"])

    def test_la_commissione_per_il_fisco_e_quella_tenuta_davvero(self):
        """DAC7: 72,00 meno lo sconto che resta (30,00) fanno 42,00, non 22,00."""
        self._riga("storno_sconto", 2000)
        self.assertEqual(4200, self.fc.aggrega_dac7(dt.date.today().year)["h1"]["commissioni"])

    def test_lo_storno_della_prenotazione_conta_la_riga_contraria(self):
        """Rimborso pieno dopo un rimborso a metà: si storna la commissione che c'è, 42,00."""
        self._riga("storno_sconto", 2000)
        self.assertEqual(4200, self.fc.storna_prenotazione(riferimento="R1")["storno_commissione"])


if __name__ == "__main__":
    unittest.main()
