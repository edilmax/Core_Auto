"""
Test Fase 85 - Provider Pagamento Stripe.

Copre: creazione link (con fetch STUB, niente chiamata reale), request ben formata
(unit_amount in cents, auth Bearer, mode payment, metadata), no-url -> None, fetch che
solleva -> None (isolato), cents invalidi -> None, factory gated (no chiave -> None).
E le guardie di `TestIBuchiDelGiudice` (2026-09-04): rimborsa, rimborsi_di, commissione_effettiva
e i ripieghi di crea_link/crea_link_anticipo, nate dai 49 mutanti sopravvissuti al giro col solo
test dedicato.
"""
import json
import logging
import unittest

import fase85_pagamenti_stripe as _f85
from fase85_pagamenti_stripe import (
    ADDEBITI_URL, MOVIMENTI_URL, PAGAMENTI_URL, RIMBORSI_URL, STRIPE_URL, ProviderStripe,
    crea_provider_stripe,
)


class FetchSpy:
    """Cattura la richiesta e ritorna una risposta finta (no Stripe reale)."""
    def __init__(self, risposta=None, solleva=False):
        self.url = None
        self.body = None
        self.headers = None
        self._risp = risposta if risposta is not None else {"url": "https://checkout.stripe.com/c/sess_123"}
        self._solleva = solleva

    def __call__(self, url, body, headers):
        if self._solleva:
            raise RuntimeError("stripe giu'")
        self.url, self.body, self.headers = url, body.decode(), headers
        return self._risp


DATI = {"prezzo_guest_cents": 9500, "riferimento": "ABC123", "email": "g@x.it"}


class TestProvider(unittest.TestCase):
    def test_crea_link(self):
        spy = FetchSpy()
        p = ProviderStripe("sk_test_x", "https://ok", "https://ko", fetch=spy)
        url = p.crea_link(DATI)
        self.assertEqual(url, "https://checkout.stripe.com/c/sess_123")

    def test_request_ben_formata(self):
        spy = FetchSpy()
        ProviderStripe("sk_test_xyz", "https://ok", "https://ko", fetch=spy).crea_link(DATI)
        self.assertIn("api.stripe.com", spy.url)
        self.assertEqual(spy.headers["Authorization"], "Bearer sk_test_xyz")
        self.assertIn("unit_amount%5D=9500", spy.body)       # cents interi (chiave Stripe)
        self.assertIn("mode=payment", spy.body)
        self.assertIn("ABC123", spy.body)                    # riferimento nei metadata
        self.assertIn("customer_email", spy.body)

    def test_no_url_in_risposta(self):
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(risposta={"error": "x"}))
        self.assertIsNone(p.crea_link(DATI))

    def test_fetch_solleva_isolato(self):
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(solleva=True))
        self.assertIsNone(p.crea_link(DATI))                 # None, non crash

    def test_cents_invalidi(self):
        spy = FetchSpy()
        p = ProviderStripe("sk", "o", "k", fetch=spy)
        for bad in ({"prezzo_guest_cents": 0}, {"prezzo_guest_cents": -5},
                    {"prezzo_guest_cents": 95.0}, {}, None):
            self.assertIsNone(p.crea_link(bad))

    def test_valuta(self):
        spy = FetchSpy()
        ProviderStripe("sk", "o", "k", valuta="USD", fetch=spy).crea_link(DATI)
        self.assertIn("currency%5D=usd", spy.body)


ANT = {"anticipo_cents": 3312, "saldo_cents": 26838, "totale_cents": 30000,
       "riferimento": "PS777", "email": "g@x.it", "valuta": "EUR"}


class TestAnticipoPagaStruttura(unittest.TestCase):
    """PAGA IN STRUTTURA: la Checkout Session addebita SOLO l'anticipo e salva la carta."""

    def test_ritorna_url(self):
        spy = FetchSpy()
        p = ProviderStripe("sk_test_x", "https://ok", "https://ko", fetch=spy)
        self.assertEqual(p.crea_link_anticipo(ANT), "https://checkout.stripe.com/c/sess_123")

    def test_addebita_ANTICIPO_non_il_totale(self):
        # il difetto da temere: addebitare il totale (300) invece dell'anticipo (33,12).
        spy = FetchSpy()
        ProviderStripe("sk", "o", "k", fetch=spy).crea_link_anticipo(ANT)
        self.assertIn("unit_amount%5D=3312", spy.body)          # anticipo, in cents
        self.assertNotIn("unit_amount%5D=30000", spy.body)      # MAI il totale
        self.assertNotIn("26838", spy.body.split("metadata")[0]) # il saldo non e' un line item

    def test_salva_la_carta_e_marca_in_struttura(self):
        spy = FetchSpy()
        ProviderStripe("sk", "o", "k", fetch=spy).crea_link_anticipo(ANT)
        self.assertIn("setup_future_usage%5D=off_session", spy.body)  # carta salvata
        self.assertIn("customer_creation=always", spy.body)
        self.assertIn("mode=payment", spy.body)
        self.assertIn("in_struttura", spy.body)                 # metadata[modo]
        self.assertIn("saldo_cents%5D=26838", spy.body)         # saldo nei metadata (per il webhook)
        self.assertIn("PS777", spy.body)                        # riferimento

    def test_anticipo_invalido_none(self):
        spy = FetchSpy()
        p = ProviderStripe("sk", "o", "k", fetch=spy)
        for bad in ({"anticipo_cents": 0}, {"anticipo_cents": -5},
                    {"anticipo_cents": 33.1}, {"anticipo_cents": True}, {}, None):
            self.assertIsNone(p.crea_link_anticipo(bad))

    def test_fetch_solleva_isolato(self):
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(solleva=True))
        self.assertIsNone(p.crea_link_anticipo(ANT))            # None, non crash

    def test_saldo_zero_ok(self):
        # prezzo minuscolo: anticipo == totale, saldo 0 -> paga tutto online, valido
        spy = FetchSpy()
        u = ProviderStripe("sk", "o", "k", fetch=spy).crea_link_anticipo(
            {"anticipo_cents": 500, "saldo_cents": 0, "riferimento": "R", "valuta": "EUR"})
        self.assertEqual(u, "https://checkout.stripe.com/c/sess_123")
        self.assertIn("saldo_cents%5D=0", spy.body)


class TestFactoryGated(unittest.TestCase):
    def test_senza_chiave_none(self):
        self.assertIsNone(crea_provider_stripe(None))
        self.assertIsNone(crea_provider_stripe(""))
        self.assertIsNone(crea_provider_stripe("   "))

    def test_con_chiave(self):
        spy = FetchSpy()
        p = crea_provider_stripe("sk_live_x", "https://ok", "https://ko", fetch=spy)
        self.assertIsNotNone(p)
        self.assertEqual(p.crea_link(DATI), "https://checkout.stripe.com/c/sess_123")


class FetchFinto:
    """Uno Stripe finto per le funzioni che LEGGONO o RIMBORSANO: risponde per prefisso di URL e
    registra ogni chiamata (url, body, headers). Diverso da FetchSpy: qui `body` puo' essere None
    (le letture sono GET) e in uno stesso flusso arrivano piu' risposte (le tre tappe della
    commissione). Senza risposta per quell'URL ritorna {}: «Stripe ha risposto qualcosa che non
    so leggere», mai un'eccezione nascosta."""

    def __init__(self, risposte=None, solleva=None):
        self.risposte = risposte or {}
        self.solleva = solleva
        self.chiamate = []

    def __call__(self, url, body, headers):
        self.chiamate.append((url, body, headers))
        if self.solleva is not None:
            raise self.solleva
        for prefisso, risposta in self.risposte.items():
            if url.startswith(prefisso):
                return risposta
        return {}


def _p(fetch):
    return ProviderStripe("sk_test_k", "https://ok/grazie", "https://ko/annulla", fetch=fetch)


class TestIBuchiDelGiudice(unittest.TestCase):
    """Guardie nate dai 49 mutanti SOPRAVVISSUTI al giro del Giudice del 2026-09-04 col solo test
    dedicato (60 punti: 11 uccisi). Il test dedicato non toccava `rimborsa`, `rimborsi_di` e
    `commissione_effettiva` -- le funzioni che fanno uscire o contano denaro vero -- ne' i ripieghi
    di `crea_link`/`crea_link_anticipo`. Ogni guardia porta nel nome le righe dei mutanti, e' stata
    vista ROSSA contro di loro prima che verde (D20) e difende un contratto scritto nel modulo.
    Il solo mutante non ucciso (riga 293, `>=` -> `>` sul saldo) e' equivalente per costruzione:
    l'unico ingresso su cui i due operatori differiscono e' saldo == 0, e li' i due rami valgono
    entrambi 0. Va nello schedario con la prova, non qui."""

    def test_riga92_93_98_103_il_link_porta_le_URL_date_il_nome_col_riferimento_e_l_email_solo_se_vera(self):
        spy = FetchSpy()
        _p(spy).crea_link(dict(DATI, email="senza-chiocciola"))
        self.assertIn("success_url=https%3A%2F%2Fok%2Fgrazie", spy.body)       # 92: la URL data, non il ripiego
        self.assertIn("cancel_url=https%3A%2F%2Fko%2Fannulla", spy.body)        # 93
        self.assertIn("name%5D=BookinVIP+ABC123", spy.body)                     # 98: il riferimento nel nome
        self.assertNotIn("customer_email", spy.body)                            # 103: senza @ niente email
        spy2 = FetchSpy()
        ProviderStripe("sk", "", "", fetch=spy2).crea_link(dict(DATI, riferimento="", email=None))
        self.assertIn("success_url=https%3A%2F%2Fbookinvip.com%2Fgrazie.html", spy2.body)   # 92: il ripiego
        self.assertIn("cancel_url=https%3A%2F%2Fbookinvip.com%2Fannullato.html", spy2.body)  # 93
        self.assertIn("name%5D=BookinVIP+prenotazione", spy2.body)              # 98: il ripiego del nome
        self.assertNotIn("customer_email", spy2.body)                           # 103: None non esplode

    def test_riga111_335_una_risposta_con_url_vuota_o_non_stringa_vale_None_non_un_link_finto(self):
        for risposta in ({"url": ""}, {"url": 123}, {"url": None}, {"url": ["x"]}):
            with self.subTest(risposta=risposta):
                self.assertIsNone(_p(FetchSpy(risposta=risposta)).crea_link(DATI))
                self.assertIsNone(_p(FetchSpy(risposta=risposta)).crea_link_anticipo(ANT))

    def test_riga114_169_218_273_338_quando_Stripe_esplode_il_log_porta_L_ECCEZIONE_non_solo_la_frase(self):
        # `exc_info=False` non e' None: la guardia pretende la tupla (tipo, eccezione, traceback)
        # con dentro l'eccezione vera. Senza, un rimborso fallito lascia nel log una frase e basta.
        p = _p(FetchFinto(solleva=RuntimeError("stripe giu'")))
        casi = [
            ("crea_link", (DATI,), None, "WARNING"),
            ("crea_link_anticipo", (ANT,), None, "WARNING"),
            ("rimborsa", ("pi_1", 100, "k-1"),
             {"ok": False, "id": "", "motivo": "RuntimeError: stripe giu'",
              "sconosciuto": True}, "ERROR"),      # un'eccezione senza codice: non so (pacco 1)
            ("rimborsi_di", ("pi_1",),
             {"ok": False, "rimborsi": [], "rimborsato_cents": 0, "motivo": "RuntimeError: stripe giu'"},
             "ERROR"),
            ("commissione_effettiva", ("pi_1",),
             {"ok": False, "fee_cents": 0, "netto_cents": 0, "valuta": "",
              "motivo": "RuntimeError: stripe giu'"}, "ERROR"),
        ]
        for nome, args, atteso, livello in casi:
            with self.subTest(metodo=nome):
                with self.assertLogs("core_auto.pagamenti_stripe", level=livello) as reg:
                    self.assertEqual(getattr(p, nome)(*args), atteso)
                rec = reg.records[-1]
                self.assertEqual(rec.levelname, livello)
                self.assertIsInstance(rec.exc_info, tuple,
                                      "%s: exc_info=%r (False non e' un traceback)" % (nome, rec.exc_info))
                self.assertIsInstance(rec.exc_info[1], RuntimeError)

    def test_riga141_146_rimborsa_rifiuta_senza_chiamare_Stripe_pagamento_importo_o_chiave_non_validi(self):
        f = FetchFinto({RIMBORSI_URL: {"id": "re_mai", "status": "succeeded"}})
        p = _p(f)
        casi = [
            (("ch_123", 100, "k-1"), "payment_intent_assente"),     # 141: non e' un pi_
            ((None, 100, "k-1"), "payment_intent_assente"),         # 141: None non esplode
            (("pi_1", 0, "k-1"), "importo_non_valido"),             # 144
            (("pi_1", True, "k-1"), "importo_non_valido"),
            (("pi_1", 100, "   "), "chiave_idempotenza_assente"),   # 145: spazi non sono una chiave
            (("pi_1", 100, None), "chiave_idempotenza_assente"),    # 145: None non esplode
        ]
        for args, motivo in casi:
            with self.subTest(args=args):
                self.assertEqual(p.rimborsa(*args), {"ok": False, "id": "", "motivo": motivo})
        self.assertEqual(f.chiamate, [], "un rimborso rifiutato non deve toccare Stripe")

    def test_riga160_165_rimborsa_dice_ok_solo_su_un_re_vero_e_riporta_lo_stato_di_Stripe(self):
        # RISCRITTA il 25/10 (pacco 1, voce 1, «autorizzato»): prima pretendeva ok=True anche su
        # 'pending' e senza status, cioe' il difetto. Ora «riuscito» e' SOLO 'succeeded'.
        f = FetchFinto({RIMBORSI_URL: {"id": "re_1", "status": "succeeded"}})
        self.assertEqual(_p(f).rimborsa("pi_1", 2500, " chiave-77 "),
                         {"ok": True, "id": "re_1", "motivo": "succeeded"})
        url, body, headers = f.chiamate[0]
        self.assertEqual(url, RIMBORSI_URL)
        self.assertEqual(headers["Idempotency-Key"], "chiave-77")
        self.assertIn("payment_intent=pi_1", body.decode())
        self.assertIn("amount=2500", body.decode())
        for risposta in ({"id": "xx_1"}, {"id": None}, {"error": "no"}, "stringa", None):
            with self.subTest(risposta=risposta):
                esito = _p(FetchFinto({RIMBORSI_URL: risposta})).rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False)                                   # 165
                self.assertEqual(esito["id"], "")
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)   # 160
                # Kimi K12 sulla #279: una risposta che non so leggere NON prova che il rimborso
                # non sia partito: e' un esito sconosciuto, mai «rifallo a mano»
                self.assertIs(esito.get("sconosciuto"), True, esito)
        # l'unico rifiuto certo in una risposta letta: l'oggetto `error` di Stripe
        esito = _p(FetchFinto({RIMBORSI_URL: {"error": {"code": "charge_disputed"}}})).rimborsa(
            "pi_1", 2500, "k")
        self.assertEqual((esito["ok"], esito.get("sconosciuto")), (False, False), esito)

    def test_rimborsa_dice_non_partito_solo_se_la_domanda_non_e_uscita(self):
        """15/12: con `_non_partita` niente e' uscito e il pannello fa riprovare; con un errore
        di rete qualunque la domanda puo' essere partita, quindi `non_partito` resta False."""
        import urllib.error
        for errore, atteso in ((_f85._non_partita("nessuna connessione libera"), True),
                               (urllib.error.URLError("rete giu'"), False)):
            with self.subTest(atteso=atteso):
                p = _p(FetchFinto({}))

                def esplode(*_a, _e=errore):
                    raise _e
                p._fetch = esplode
                esito = p.rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False, esito)
                self.assertIs(esito.get("non_partito", False), atteso, esito)

    def test_riga199_215_rimborsi_di_conta_solo_i_rimborsi_VIVI_e_distingue_non_lo_so_da_zero(self):
        f = FetchFinto({RIMBORSI_URL: {"data": [
            {"id": "re_a", "status": "succeeded", "amount": 700},
            {"id": "re_b", "status": "pending", "amount": 300},
            {"id": "re_c", "status": "failed", "amount": 9999},      # non e' uscito niente
            {"id": "re_d", "status": "canceled", "amount": 9999},
            "spazzatura",                                          # 213: non e' un dict, si salta
            {"id": "re_e", "status": "requires_action"},           # 215: senza amount vale 0
        ]}})
        esito = _p(f).rimborsi_di("pi_1")
        self.assertIs(esito["ok"], True)                                             # 214
        self.assertEqual([r["id"] for r in esito["rimborsi"]], ["re_a", "re_b", "re_e"])   # 213
        # pacco 1 (25/10): restituito e' solo 'succeeded'; pending e requires_action sono IN CORSO
        self.assertEqual((esito["rimborsato_cents"], esito["in_corso_cents"]), (700, 300))   # 215
        self.assertEqual(esito["motivo"], "")
        url, body, _headers = f.chiamate[0]
        self.assertIsNone(body, "leggere i rimborsi e' una GET: senza corpo")
        self.assertIn("payment_intent=pi_1", url)
        self.assertIn("limit=100", url)
        # «non lo so» non e' «zero»: 199/200 pagamento non valido, 207/210 risposta che non e' un elenco
        f2 = FetchFinto({RIMBORSI_URL: {"data": [{"status": "succeeded", "amount": 5}]}})
        for pi in ("ch_1", "", None, 42):
            with self.subTest(pi=pi):
                self.assertEqual(_p(f2).rimborsi_di(pi),
                                 {"ok": False, "rimborsi": [], "rimborsato_cents": 0,
                                  "motivo": "payment_intent_assente"})
        self.assertEqual(f2.chiamate, [])
        for risposta in ({"data": "x"}, {"data": None}, {"error": "x"}, [], "str", None):
            with self.subTest(risposta=risposta):
                esito = _p(FetchFinto({RIMBORSI_URL: risposta})).rimborsi_di("pi_1")
                self.assertIs(esito["ok"], False)
                self.assertEqual((esito["rimborsi"], esito["rimborsato_cents"]), ([], 0))
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)

    def test_riga248_273_commissione_effettiva_segue_le_tre_tappe_e_dice_non_lo_so_quando_manca_un_anello(self):
        f = FetchFinto({PAGAMENTI_URL + "/pi_1": {"status": "succeeded", "latest_charge": "ch_1"},
                        ADDEBITI_URL + "/ch_1": {"balance_transaction": "txn_1"},
                        MOVIMENTI_URL + "/txn_1": {"fee": 27, "net": 73, "currency": "eur"}})
        self.assertEqual(_p(f).commissione_effettiva("pi_1"),
                         {"ok": True, "fee_cents": 27, "netto_cents": 73, "valuta": "EUR", "motivo": ""})
        self.assertEqual([u for u, _b, _h in f.chiamate],
                         [PAGAMENTI_URL + "/pi_1", ADDEBITI_URL + "/ch_1", MOVIMENTI_URL + "/txn_1"])
        self.assertTrue(all(b is None for _u, b, _h in f.chiamate), "sono tre LETTURE: nessun corpo")
        vuoto = {"ok": False, "fee_cents": 0, "netto_cents": 0, "valuta": ""}
        for pi in ("ch_1", "", None, 42):                                                       # 248, 249
            with self.subTest(pi=pi):
                self.assertEqual(_p(f).commissione_effettiva(pi), dict(vuoto, motivo="payment_intent_assente"))
        # 254, 259: un pagamento senza addebito dice lo STATO del pagamento, non «commissione zero»
        f2 = FetchFinto({PAGAMENTI_URL + "/pi_2": {"status": "requires_payment_method"}})
        esito = _p(f2).commissione_effettiva("pi_2")
        self.assertEqual(dict(esito, motivo=""), dict(vuoto, motivo=""))
        self.assertIn("requires_payment_method", esito["motivo"])
        # 266: un movimento senza `fee` non e' «commissione zero»: e' una risposta che non so leggere
        for bt in ({"net": 73, "currency": "eur"}, None, "str", []):
            with self.subTest(bt=bt):
                f3 = FetchFinto({PAGAMENTI_URL + "/pi_1": {"latest_charge": "ch_1"},
                                 ADDEBITI_URL + "/ch_1": {"balance_transaction": "txn_1"},
                                 MOVIMENTI_URL + "/txn_1": bt})
                esito = _p(f3).commissione_effettiva("pi_1")
                self.assertEqual(dict(esito, motivo=""), dict(vuoto, motivo=""))
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)
        # 261: un addebito senza balance_transaction
        f4 = FetchFinto({PAGAMENTI_URL + "/pi_1": {"latest_charge": "ch_1"}, ADDEBITI_URL + "/ch_1": {}})
        esito = _p(f4).commissione_effettiva("pi_1")
        self.assertIs(esito["ok"], False)
        self.assertIn("balance_transaction", esito["motivo"])

    def test_riga292_296_313_319_327_l_anticipo_ripulisce_saldo_valuta_URL_nome_ed_email(self):
        # 292: un saldo che non e' un intero non negativo vale 0, e non fa esplodere il link
        for saldo in (None, "26838", 2.5, -1, True):
            with self.subTest(saldo=saldo):
                spy = FetchSpy()
                url = _p(spy).crea_link_anticipo(dict(ANT, saldo_cents=saldo))
                self.assertEqual(url, "https://checkout.stripe.com/c/sess_123")
                self.assertIn("saldo_cents%5D=0", spy.body)
        # 296: valuta vuota o assente -> quella del provider, e None non esplode
        for valuta in ("", "   ", None):
            with self.subTest(valuta=valuta):
                spy = FetchSpy()
                d = dict(ANT)
                d["valuta"] = valuta
                self.assertIsNotNone(ProviderStripe("sk", "o", "k", valuta="GBP", fetch=spy).crea_link_anticipo(d))
                self.assertIn("currency%5D=gbp", spy.body)
        # 313, 314, 319, 327: le URL date, il nome col riferimento, l'email solo se vera
        spy = FetchSpy()
        _p(spy).crea_link_anticipo(dict(ANT, email="g@x.it"))
        self.assertIn("success_url=https%3A%2F%2Fok%2Fgrazie", spy.body)
        self.assertIn("cancel_url=https%3A%2F%2Fko%2Fannulla", spy.body)
        self.assertIn("name%5D=BookinVIP+anticipo+PS777", spy.body)
        self.assertIn("customer_email=g%40x.it", spy.body)
        spy2 = FetchSpy()
        ProviderStripe("sk", "", "", fetch=spy2).crea_link_anticipo(
            dict(ANT, riferimento="", email="senza-chiocciola"))
        self.assertIn("success_url=https%3A%2F%2Fbookinvip.com%2Fgrazie.html", spy2.body)
        self.assertIn("cancel_url=https%3A%2F%2Fbookinvip.com%2Fannullato.html", spy2.body)
        self.assertIn("name%5D=BookinVIP+anticipo+prenotazione", spy2.body)
        self.assertNotIn("customer_email", spy2.body)

    def test_riga185_l_impronta_carta_sull_input_non_stringa_ritorna_vuoto_e_non_esplode(self):
        """Guardia nata dal SOPRAVVISSUTO del giro del 2026-09-25 (riga 185, `and` -> `or`
        sulla guardia d'ingresso di `impronta_carta`): senza il controllo CONGIUNTO fra
        «e' una stringa» e «comincia per pi_», un input non stringa esplode con
        AttributeError PRIMA del try -- e il fail-open dichiarato dal metodo («non
        ottenibile -> vuoto», che il Lock di fase83 sopporta senza fermare il pagamento)
        diventa un crash. Lo stato «impossibile» si costruisce a mano adesso (D19 punto
        3): si chiama il metodo con quello che nessun chiamante passa oggi, e si pretende
        il vuoto. Vista ROSSA col mutante iniettato, VERDE sul codice sano (ferrea 2)."""
        p = _p(FetchFinto())
        for input_cattivo in (None, 123, b"pi_binario", ["pi_1"], {"pi": 1}):
            with self.subTest(input=input_cattivo):
                self.assertEqual(p.impronta_carta(input_cattivo), "")
        # e su input VALIDO la lettura parte davvero: GET del PaymentIntent, impronta letta
        f = FetchFinto({PAGAMENTI_URL: {"latest_charge": {"payment_method_details":
                                                          {"card": {"fingerprint": "FP-9"}}}}})
        self.assertEqual(_p(f).impronta_carta("pi_ok"), "FP-9")
        self.assertIn(PAGAMENTI_URL + "/pi_ok", f.chiamate[0][0])
        # risposte monche: niente charge, niente carta, niente impronta -> vuoto, non errore
        self.assertEqual(_p(FetchFinto({PAGAMENTI_URL: {}})).impronta_carta("pi_ok"), "")
        self.assertEqual(_p(FetchFinto({PAGAMENTI_URL: {"latest_charge": {}}}))
                         .impronta_carta("pi_ok"), "")


class TestLaRiletturaDelloStato(unittest.TestCase):
    """CASELLA 10 del blocco SOLDI: `stato_sessione` chiede a Stripe il `payment_status`
    della Checkout Session. Il gestore del webhook conferma solo su «paid» (o «nessun
    pagamento richiesto»), aspetta su «unpaid», e su "" non conferma e fa ritentare: quindi
    "" deve voler dire SEMPRE «non so», mai un valore inventato."""

    def _sessione(self, **campi):
        return FetchFinto({STRIPE_URL + "/": dict({"id": "cs_ok"}, **campi)})

    def test_legge_con_un_GET_della_sessione_e_la_chiave_nell_intestazione(self):
        f = self._sessione(payment_status="paid")
        self.assertEqual(_p(f).stato_sessione("cs_ok"), "paid")
        self.assertEqual(len(f.chiamate), 1)
        url, corpo, intestazioni = f.chiamate[0]
        self.assertEqual(url, STRIPE_URL + "/cs_ok")
        self.assertIsNone(corpo, "una lettura e' un GET: nessun corpo")
        self.assertEqual(intestazioni, {"Authorization": "Bearer sk_test_k"})

    def test_i_tre_stati_dichiarati_da_Stripe_passano_tali_e_quali(self):
        self.assertEqual(ProviderStripe.STATI_SESSIONE, ("paid", "unpaid", "no_payment_required"))
        for stato in ("paid", "unpaid", "no_payment_required"):
            with self.subTest(stato=stato):
                self.assertEqual(_p(self._sessione(payment_status=stato))
                                 .stato_sessione("cs_ok"), stato)

    def test_un_valore_mai_dichiarato_e_non_so(self):
        for stato in ("processing", "PAID", "", None, 1, True, ["paid"]):
            with self.subTest(stato=stato):
                self.assertEqual(_p(self._sessione(payment_status=stato))
                                 .stato_sessione("cs_ok"), "")
        self.assertEqual(_p(FetchFinto({STRIPE_URL + "/": {"id": "cs_ok"}}))
                         .stato_sessione("cs_ok"), "", "senza payment_status: non so")

    def test_la_risposta_di_UN_ALTRO_oggetto_non_si_crede(self):
        """Un errore di Stripe, un proxy, una sessione diversa: se l'`id` non e' quello
        chiesto, il `paid` che contiene non parla di questa sessione."""
        for risposta in ({"id": "cs_altra", "payment_status": "paid"},
                         {"payment_status": "paid"},
                         {"error": {"code": "resource_missing"}}):
            with self.subTest(risposta=risposta):
                self.assertEqual(_p(FetchFinto({STRIPE_URL + "/": risposta}))
                                 .stato_sessione("cs_ok"), "")
        for risposta in (None, ["paid"], "paid", 7):
            with self.subTest(risposta=risposta):
                p = _p(lambda u, b, h, r=risposta: r)
                self.assertEqual(p.stato_sessione("cs_ok"), "")

    def test_un_identificativo_che_non_e_una_sessione_non_parte_nemmeno(self):
        f = self._sessione(payment_status="paid")
        for cattivo in (None, "", "pi_1", "cs", 123, b"cs_ok", ["cs_ok"]):
            with self.subTest(input=cattivo):
                self.assertEqual(_p(f).stato_sessione(cattivo), "")
        self.assertEqual(f.chiamate, [], "nessuna chiamata a Stripe per un input non valido")
        self.assertEqual(_p(f).stato_sessione("cs_"), "", "id vuoto dopo il prefisso: la "
                         "risposta parla di cs_ok, non di cs_")

    def test_la_rete_che_cade_e_non_so_col_motivo_nel_registro(self):
        with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING") as registro:
            esito = _p(FetchFinto(solleva=OSError("timeout"))).stato_sessione("cs_ok")
        self.assertEqual(esito, "")
        riga = registro.output[0]
        self.assertIn("cs_ok", riga)
        self.assertIn("OSError", riga)
        self.assertIn("timeout", riga)


class TestIlBloccoSullaCarta(unittest.TestCase):
    """IL BLOCCO SULLA CARTA (consegne 19): il link chiede a Stripe di AUTORIZZARE la carta senza
    incassare, quando le 48 ore di ripensamento possono servire; poi quattro gesti sul
    PaymentIntent -- rileggerlo, incassarlo, annullarlo -- ognuno con la sua risposta onesta.
    Misurato su Stripe di prova il 28/9: blocco `requires_capture` senza movimenti di saldo,
    annullo `canceled` a costo zero, incasso `succeeded`, il rimborso di un pagamento NON
    incassato Stripe lo RIFIUTA («You must cancel the PaymentIntent»)."""

    def test_la_soglia_dei_sei_giorni_e_le_date_che_non_si_leggono(self):
        import datetime
        oggi = datetime.date(2027, 1, 1)
        casi = [("2027-01-07", True), ("2027-03-01", True), ("2027-01-06", False),
                ("2027-01-01", False), ("2026-12-01", False), ("", False), (None, False),
                ("2027-02-30", False), (20270107, False), ("07/01/2027", False)]
        for check_in, atteso in casi:
            with self.subTest(check_in=check_in):
                self.assertIs(_f85.blocco_sulla_carta(check_in, oggi=oggi), atteso)
        self.assertEqual(_f85.GIORNI_MINIMI_BLOCCO, 6)
        # senza `oggi` conta il giorno UTC di adesso
        adesso = datetime.datetime.now(datetime.timezone.utc).date()
        self.assertIs(_f85.blocco_sulla_carta((adesso + datetime.timedelta(days=6)).isoformat()),
                      True)
        self.assertIs(_f85.blocco_sulla_carta((adesso + datetime.timedelta(days=5)).isoformat()),
                      False)

    def test_il_link_chiede_il_blocco_SOLO_sulle_carte_e_solo_quando_serve(self):
        manuale = "payment_method_options%5Bcard%5D%5Bcapture_method%5D=manual"
        spy = FetchSpy()
        _p(spy).crea_link(dict(DATI, check_in="2099-01-10"))
        self.assertIn(manuale, spy.body)
        self.assertNotIn("payment_intent_data%5Bcapture_method%5D", spy.body,
                         "il blocco su TUTTI i metodi fermerebbe quelli che non lo reggono")
        for check_in in (None, "", "2020-01-01"):
            with self.subTest(check_in=check_in):
                spy2 = FetchSpy()
                d = dict(DATI)
                if check_in is not None:
                    d["check_in"] = check_in
                self.assertEqual(_p(spy2).crea_link(d), "https://checkout.stripe.com/c/sess_123")
                self.assertNotIn("capture_method", spy2.body)

    def test_pagamento_della_sessione_rilegge_la_sessione_e_poi_il_pagamento(self):
        f = FetchFinto({STRIPE_URL + "/cs_ok": {"id": "cs_ok", "payment_intent": "pi_1"},
                        PAGAMENTI_URL + "/pi_1": {"id": "pi_1", "status": "requires_capture",
                                                  "amount_capturable": 2500}})
        self.assertEqual(_p(f).pagamento_della_sessione("cs_ok"),
                         {"ok": True, "pi": "pi_1", "stato": "requires_capture",
                          "incassabile_cents": 2500, "motivo": ""})
        self.assertEqual([u for u, _b, _h in f.chiamate],
                         [STRIPE_URL + "/cs_ok", PAGAMENTI_URL + "/pi_1"])
        self.assertTrue(all(b is None for _u, b, _h in f.chiamate), "due LETTURE: nessun corpo")
        self.assertEqual(f.chiamate[0][2], {"Authorization": "Bearer sk_test_k"})
        # una sessione senza pagamento: niente e' bloccato, e lo si dice senza un'altra chiamata
        f2 = FetchFinto({STRIPE_URL + "/cs_ok": {"id": "cs_ok", "payment_intent": None}})
        self.assertEqual(_p(f2).pagamento_della_sessione("cs_ok"),
                         {"ok": True, "pi": "", "stato": "", "incassabile_cents": 0,
                          "motivo": ""})
        self.assertEqual(len(f2.chiamate), 1)
        # un importo che non e' un intero non diventa un numero
        f3 = FetchFinto({STRIPE_URL + "/cs_ok": {"id": "cs_ok", "payment_intent": "pi_1"},
                         PAGAMENTI_URL + "/pi_1": {"id": "pi_1", "status": "requires_capture",
                                                   "amount_capturable": "2500"}})
        self.assertEqual(_p(f3).pagamento_della_sessione("cs_ok")["incassabile_cents"], 0)

    def test_pagamento_della_sessione_non_crede_a_risposte_di_un_altro_oggetto(self):
        casi = [
            {STRIPE_URL + "/cs_ok": {"id": "cs_altra", "payment_intent": "pi_1"}},
            {STRIPE_URL + "/cs_ok": "stringa"},
            {STRIPE_URL + "/cs_ok": {"id": "cs_ok", "payment_intent": "pi_1"},
             PAGAMENTI_URL + "/pi_1": {"id": "pi_altro", "status": "requires_capture"}},
            {STRIPE_URL + "/cs_ok": {"id": "cs_ok", "payment_intent": "pi_1"},
             PAGAMENTI_URL + "/pi_1": None},
        ]
        for risposte in casi:
            with self.subTest(risposte=risposte):
                esito = _p(FetchFinto(risposte)).pagamento_della_sessione("cs_ok")
                self.assertIs(esito["ok"], False)
                self.assertEqual((esito["pi"], esito["stato"], esito["incassabile_cents"]),
                                 ("", "", 0))
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)
        f = FetchFinto()
        for cattivo in (None, "", "pi_1", "cs_", 7, b"cs_ok"):
            with self.subTest(input=cattivo):
                self.assertEqual(_p(f).pagamento_della_sessione(cattivo),
                                 {"ok": False, "pi": "", "stato": "", "incassabile_cents": 0,
                                  "motivo": "sessione_assente"})
        self.assertEqual(f.chiamate, [])
        with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING") as reg:
            esito = _p(FetchFinto(solleva=OSError("timeout"))).pagamento_della_sessione("cs_ok")
        self.assertIs(esito["ok"], False)
        self.assertEqual(esito["motivo"], "OSError: timeout")
        self.assertIn("cs_ok", reg.output[0])

    def test_stato_pagamento_legge_il_PaymentIntent_e_dice_non_lo_so(self):
        f = FetchFinto({PAGAMENTI_URL + "/pi_1": {"id": "pi_1", "status": "succeeded"}})
        self.assertEqual(_p(f).stato_pagamento("pi_1"),
                         {"ok": True, "stato": "succeeded", "motivo": ""})
        self.assertEqual([(u, b) for u, b, _h in f.chiamate], [(PAGAMENTI_URL + "/pi_1", None)])
        for risposta in ({"id": "pi_2", "status": "succeeded"}, {"status": "succeeded"},
                         {"id": "pi_1", "status": 5}, None, "x"):
            with self.subTest(risposta=risposta):
                esito = _p(FetchFinto({PAGAMENTI_URL + "/pi_1": risposta})).stato_pagamento("pi_1")
                self.assertEqual((esito["ok"], esito["stato"]), (False, ""))
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)
        f2 = FetchFinto()
        for cattivo in (None, "", "cs_1", 3):
            with self.subTest(input=cattivo):
                self.assertEqual(_p(f2).stato_pagamento(cattivo),
                                 {"ok": False, "stato": "", "motivo": "payment_intent_assente"})
        self.assertEqual(f2.chiamate, [])
        with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING"):
            esito = _p(FetchFinto(solleva=OSError("giu"))).stato_pagamento("pi_1")
        self.assertEqual(esito, {"ok": False, "stato": "", "motivo": "OSError: giu"})

    def _gesto(self, nome, suffisso, stato_buono, corpo_atteso):
        url = PAGAMENTI_URL + "/pi_1/" + suffisso
        f = FetchFinto({url: {"id": "pi_1", "status": stato_buono}})
        self.assertEqual(getattr(_p(f), nome)("pi_1", " chiave-9 "),
                         {"ok": True, "id": "pi_1", "motivo": stato_buono})
        self.assertEqual(len(f.chiamate), 1)
        u, corpo, intest = f.chiamate[0]
        self.assertEqual(u, url)
        self.assertTrue(corpo, "un POST vuoto il nostro fetch lo manderebbe come GET")
        self.assertEqual(corpo.decode(), corpo_atteso)
        self.assertEqual(intest["Idempotency-Key"], "chiave-9")
        self.assertEqual(intest["Authorization"], "Bearer sk_test_k")
        for risposta in ({"id": "pi_1", "status": "requires_capture"}, {"id": "pi_2",
                         "status": stato_buono}, {"status": stato_buono}, None, "x"):
            with self.subTest(gesto=nome, risposta=risposta):
                esito = getattr(_p(FetchFinto({url: risposta})), nome)("pi_1", "k")
                self.assertEqual((esito["ok"], esito["id"]), (False, ""))
                self.assertTrue(esito["motivo"].startswith("risposta_inattesa"), esito)
        f2 = FetchFinto()
        for args, motivo in ((("cs_1", "k"), "payment_intent_assente"),
                             ((None, "k"), "payment_intent_assente"),
                             (("pi_1", "  "), "chiave_idempotenza_assente"),
                             (("pi_1", None), "chiave_idempotenza_assente")):
            with self.subTest(gesto=nome, args=args):
                self.assertEqual(getattr(_p(f2), nome)(*args),
                                 {"ok": False, "id": "", "motivo": motivo})
        self.assertEqual(f2.chiamate, [], "un gesto rifiutato non tocca Stripe")
        with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR") as reg:
            esito = getattr(_p(FetchFinto(solleva=RuntimeError("giu"))), nome)("pi_1", "k")
        self.assertEqual(esito, {"ok": False, "id": "", "motivo": "RuntimeError: giu"})
        self.assertIsInstance(reg.records[-1].exc_info, tuple)
        self.assertIn("pi_1", reg.records[-1].getMessage())

    def test_incassa_POST_capture_ok_solo_su_succeeded(self):
        self._gesto("incassa", "capture", "succeeded", "metadata%5Borigine%5D=bookinvip")

    def test_annulla_POST_cancel_ok_solo_su_canceled(self):
        self._gesto("annulla", "cancel", "canceled", "cancellation_reason=requested_by_customer")

    def test_il_motivo_di_un_rifiuto_di_Stripe_porta_codice_e_messaggio(self):
        """Ferrea 9: «HTTP Error 400» e basta non distingue «gia' incassato» da «scaduto». Il
        corpo della risposta d'errore di Stripe si legge, dentro un try (fase101 insegna)."""
        import io
        import urllib.error
        corpo = json.dumps({"error": {"code": "payment_intent_unexpected_state",
                                      "message": "already captured"}}).encode()
        err = urllib.error.HTTPError(PAGAMENTI_URL + "/pi_1/capture", 400, "Bad Request", {},
                                     io.BytesIO(corpo))
        with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
            esito = _p(FetchFinto(solleva=err)).incassa("pi_1", "k")
        self.assertIs(esito["ok"], False)
        self.assertIn("400", esito["motivo"])
        self.assertIn("payment_intent_unexpected_state", esito["motivo"])
        self.assertIn("already captured", esito["motivo"])

        def motivo_con(corpo_errore):
            e = urllib.error.HTTPError(PAGAMENTI_URL + "/pi_1/cancel", 400, "Bad Request", {},
                                       io.BytesIO(json.dumps(corpo_errore).encode()))
            with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
                return _p(FetchFinto(solleva=e)).annulla("pi_1", "k")["motivo"]
        # riga 78, `and` -> `or`: un errore SENZA codice ne' messaggio non si inventa un suffisso
        self.assertEqual(motivo_con({"error": {}}), "HTTPError: HTTP Error 400: Bad Request")
        # riga 78, `or` -> `and`: basta il codice da solo (Stripe non manda sempre il messaggio)
        self.assertEqual(motivo_con({"error": {"code": "resource_missing"}}),
                         "HTTPError: HTTP Error 400: Bad Request | codice: resource_missing"
                         " | messaggio: -")
        # un corpo d'errore che non e' JSON (un proxy, una pagina HTML): non si tace, si DICE
        e = urllib.error.HTTPError(PAGAMENTI_URL + "/pi_1/cancel", 502, "Bad Gateway", {},
                                   io.BytesIO(b"<html>bad gateway</html>"))
        with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
            motivo = _p(FetchFinto(solleva=e)).annulla("pi_1", "k")["motivo"]
        self.assertEqual(motivo, "HTTPError: HTTP Error 502: Bad Gateway | corpo dell'errore "
                                 "illeggibile")


class TestLAddebitoDelPagamentoPerIlBonificoLegato(unittest.TestCase):
    """COMPITO 41: il bonifico all'host si lega all'ADDEBITO dell'ospite (`source_transaction`),
    e l'id di quell'addebito si legge dal pagamento: «Get the PaymentIntent's latest_charge
    attribute» (docs.stripe.com/connect/separate-charges-and-transfers, letto l'11/10/2026).
    `addebito_di` e' una LETTURA: "" vuol dire «non lo so», mai un id inventato -- e allora il
    bonifico parte come prima, dal saldo disponibile."""

    def test_legge_latest_charge_sia_come_id_sia_come_oggetto_espanso(self):
        f = FetchFinto({PAGAMENTI_URL: {"id": "pi_ok", "latest_charge": "ch_3Abc"}})
        self.assertEqual(_p(f).addebito_di("pi_ok"), "ch_3Abc")
        self.assertEqual(f.chiamate, [(PAGAMENTI_URL + "/pi_ok", None,
                                       {"Authorization": "Bearer sk_test_k"})],
                         "una LETTURA sola: GET del pagamento, con la chiave")
        f2 = FetchFinto({PAGAMENTI_URL: {"latest_charge": {"id": "py_9", "object": "charge"}}})
        self.assertEqual(_p(f2).addebito_di("pi_ok"), "py_9")

    def test_quello_che_non_e_un_addebito_e_vuoto(self):
        for risposta in ({}, {"latest_charge": None}, {"latest_charge": ""},
                         {"latest_charge": "pi_ok"}, {"latest_charge": "re_1"},
                         {"latest_charge": {"id": "re_1"}}, {"latest_charge": {}},
                         {"latest_charge": 7}, {"latest_charge": ["ch_1"]}, "ch_1", None, []):
            with self.subTest(risposta=risposta):
                self.assertEqual(_p(FetchFinto({PAGAMENTI_URL: risposta})).addebito_di("pi_ok"), "")
        for cattivo in (None, "", "ch_1", "cs_1", 123, b"pi_1", ["pi_1"]):
            with self.subTest(ingresso=cattivo):
                f = FetchFinto({PAGAMENTI_URL: {"latest_charge": "ch_x"}})
                self.assertEqual(_p(f).addebito_di(cattivo), "")
                self.assertEqual(f.chiamate, [], "cio' che non e' un pagamento non si chiede")

    def test_stripe_che_non_risponde_e_un_avviso_col_pagamento_non_un_errore(self):
        # un AVVISO: il bonifico aspetta il giro dopo e lo dice fase83 (voce 414); un ERROR qui
        # diventerebbe posta del Guardiano a ogni interruzione di Stripe (ferrea 10)
        with self.assertLogs("core_auto.pagamenti_stripe", level="DEBUG") as reg:
            self.assertEqual(_p(FetchFinto(solleva=RuntimeError("stripe giu"))).addebito_di(
                "pi_ok"), "")
        self.assertEqual([r.levelname for r in reg.records], ["WARNING"], reg.output)
        self.assertIn("pi_ok", reg.output[0])
        self.assertIn("RuntimeError", reg.output[0])


class TestLaContestazioneDellaBanca(unittest.TestCase):
    """S4 (16/10): `contestazione_di` chiede a Stripe se la banca ha contestato il pagamento,
    perche' «non puoi emettere un rimborso al di fuori della procedura di contestazione quando
    ce n'e' una» (docs.stripe.com/disputes/how-disputes-work). Il campo e' `disputed`
    dell'oggetto Charge (docs.stripe.com/api/charges/object). `ok=False` = «non lo so», MAI
    «non contestato»: e' cio' che tiene spento il bottone dei rimborsi quando Stripe tace."""

    URL = PAGAMENTI_URL + "/pi_ok?expand%5B%5D=latest_charge"

    def test_legge_disputed_dall_addebito_espanso_con_una_sola_lettura(self):
        for disputed in (True, False):
            with self.subTest(disputed=disputed):
                f = FetchFinto({PAGAMENTI_URL: {"id": "pi_ok", "latest_charge": {
                    "id": "ch_1", "object": "charge", "disputed": disputed}}})
                self.assertEqual(_p(f).contestazione_di("pi_ok"),
                                 {"ok": True, "contestato": disputed, "motivo": "",
                                  "addebito": True})
                self.assertEqual(f.chiamate, [(self.URL, None,
                                               {"Authorization": "Bearer sk_test_k"})],
                                 "una LETTURA sola: GET del pagamento con l'addebito espanso")

    def test_un_addebito_illeggibile_non_porta_i_dati_dell_ospite_nel_motivo(self):
        """security-reviewer (11/11), variante di F12: `addebito_senza_disputed: %r` copiava
        nel motivo l'addebito intero, che porta i dati di fatturazione dell'ospite."""
        f = FetchFinto({PAGAMENTI_URL: {"id": "pi_ok", "latest_charge": {
            "id": "ch_1", "object": "charge", "billing_details": {
                "email": "ospite@privato.it", "name": "Mario Rossi"}}}})
        esito = _p(f).contestazione_di("pi_ok")
        self.assertEqual((esito["ok"], esito["contestato"]), (False, False), esito)
        self.assertTrue(esito["motivo"].startswith("addebito_senza_disputed: "), esito)
        self.assertIn("ch_1", esito["motivo"], "resta COSA e' arrivato")
        for privato in ("ospite@privato.it", "Mario Rossi"):
            self.assertNotIn(privato, esito["motivo"])

    def test_senza_addebito_non_c_e_niente_da_contestare(self):
        """(f2) 13/12, /code-review: «nessun addebito» si dice (`addebito` False). Per un rimborso
        vuol dire «niente da contestare»; per ripagare un host vuol dire che si e' chiesto del
        pagamento sbagliato (un blocco sulla carta annullato), e non si sa niente."""
        f = FetchFinto({PAGAMENTI_URL: {"id": "pi_ok", "latest_charge": None}})
        self.assertEqual(_p(f).contestazione_di("pi_ok"),
                         {"ok": True, "contestato": False, "motivo": "", "addebito": False})

    def test_quello_che_non_si_sa_leggere_e_NON_LO_SO_mai_non_contestato(self):
        # `{"id": "pi_ok"}` e la forma con `charges`: le versioni API precedenti al 2022-11-15
        # non hanno `latest_charge`; un campo ASSENTE non e' «nessun addebito» (ricontrollo del
        # 16/10: il conto di prova risponde con 2026-05-27.dahlia, ma il codice non fissa versione)
        for risposta in ({}, None, [], "pi_ok", {"latest_charge": {"disputed": False}},
                         {"id": "pi_ok"}, {"id": "pi_ok", "charges": {"data": []}},
                         {"id": "pi_altro", "latest_charge": {"disputed": False}},
                         {"id": "pi_ok", "latest_charge": "ch_1"},
                         {"id": "pi_ok", "latest_charge": {}},
                         {"id": "pi_ok", "latest_charge": {"id": "ch_1"}},
                         {"id": "pi_ok", "latest_charge": {"disputed": "false"}},
                         {"id": "pi_ok", "latest_charge": {"disputed": 0}},
                         {"id": "pi_ok", "latest_charge": {"disputed": None}}):
            with self.subTest(risposta=risposta):
                esito = _p(FetchFinto({PAGAMENTI_URL: risposta})).contestazione_di("pi_ok")
                self.assertIs(esito["ok"], False, esito)
                self.assertIs(esito["contestato"], False, esito)
                self.assertTrue(esito["motivo"], "il perche' c'e' sempre: %r" % (esito,))
        for cattivo in (None, "", "ch_1", "cs_1", 123, b"pi_1", ["pi_1"]):
            with self.subTest(ingresso=cattivo):
                f = FetchFinto({PAGAMENTI_URL: {"id": cattivo, "latest_charge": None}})
                self.assertEqual(_p(f).contestazione_di(cattivo),
                                 {"ok": False, "contestato": False,
                                  "motivo": "payment_intent_assente"})
                self.assertEqual(f.chiamate, [], "cio' che non e' un pagamento non si chiede")

    def test_stripe_che_non_risponde_e_un_errore_con_l_eccezione_e_NON_LO_SO(self):
        with self.assertLogs("core_auto.pagamenti_stripe", level="DEBUG") as reg:
            esito = _p(FetchFinto(solleva=RuntimeError("stripe giu"))).contestazione_di("pi_ok")
        self.assertEqual(esito, {"ok": False, "contestato": False,
                                 "motivo": "RuntimeError: stripe giu"})
        self.assertEqual([r.levelname for r in reg.records], ["ERROR"], reg.output)
        self.assertIn("pi_ok", reg.output[0])
        self.assertIsInstance(reg.records[0].exc_info[1], RuntimeError)


class _ErroreHttp(Exception):
    """Come `urllib.error.HTTPError`: il codice sta in `code`."""
    def __init__(self, code):
        super().__init__("HTTP %s" % code)
        self.code = code


class TestRimborsaDiceRiuscitoSoloSeLoE(unittest.TestCase):
    """PACCO 1, voce 1 (25/10, «autorizzato»; Kimi K1/K7/K9, Claude, GML). Prima `rimborsa` dava
    ok=True per QUALUNQUE `re_`: anche 'failed' e 'canceled', cioe' un rimborso che Stripe dice NON
    fatto diventava «eseguito» nel pannello (viste ROSSE il 25/10 su 7d62217: 13 casi su 13).
    Fonte: docs.stripe.com/refunds («pending» puo' finire 'failed' o 'canceled')."""

    def test_succeeded_e_l_unico_riuscito(self):
        esito = _p(FetchFinto({RIMBORSI_URL: {"id": "re_1", "status": "succeeded"}})).rimborsa("pi_1", 2500, "k")
        self.assertIs(esito["ok"], True, esito)
        self.assertEqual(esito["id"], "re_1")

    def test_pending_e_in_corso_non_riuscito(self):
        for stato in ("pending", "requires_action", None):
            with self.subTest(stato=stato):
                risp = {"id": "re_2"} if stato is None else {"id": "re_2", "status": stato}
                esito = _p(FetchFinto({RIMBORSI_URL: risp})).rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False, "%s preso per restituito: %r" % (stato, esito))
                self.assertIs(esito.get("in_corso"), True, esito)
                self.assertEqual(esito["id"], "re_2", "il re_ va conservato: e' l'unico modo di ritrovarlo")

    def test_failed_e_canceled_non_sono_in_corso(self):
        for stato in ("failed", "canceled"):
            with self.subTest(stato=stato):
                esito = _p(FetchFinto({RIMBORSI_URL: {"id": "re_3", "status": stato}})).rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False, esito)
                self.assertIs(esito.get("in_corso"), False, esito)
                self.assertEqual((esito["id"], esito["motivo"]), ("re_3", stato))


class TestRimborsaDistingueRifiutoDaEsitoSconosciuto(unittest.TestCase):
    """PACCO 1, voce 4 (25/10, «autorizzato»): un timeout o un 5xx NON dicono che il rimborso non
    e' partito (docs.stripe.com/error-low-level); e' la stessa famiglia del bonifico A19 (#268), con
    la stessa regola `_esito_sconosciuto`, ora in un posto solo (fase85, fase101 la importa)."""

    def test_timeout_5xx_e_409_sono_sconosciuti(self):
        for exc in (TimeoutError("timed out"), ConnectionError("reset"), _ErroreHttp(500),
                    _ErroreHttp(503), _ErroreHttp(409)):
            with self.subTest(exc=exc):
                with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
                    esito = _p(FetchFinto(solleva=exc)).rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False)
                self.assertIs(esito.get("sconosciuto"), True,
                              "%r: un timeout NON dice che il rimborso non e' partito: %r" % (exc, esito))

    def test_un_errore_il_cui_codice_non_si_legge_e_sconosciuto(self):
        # fase85 `_esito_sconosciuto`, ramo `except`: nel dubbio e' sconosciuto (mutante del
        # gate sulla #279: `return True` -> `return False` sopravviveva)
        class _CodiceIlleggibile(Exception):
            @property
            def code(self):
                raise RuntimeError("codice illeggibile")
        with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
            esito = _p(FetchFinto(solleva=_CodiceIlleggibile("x"))).rimborsa("pi_1", 2500, "k")
        self.assertIs(esito.get("sconosciuto"), True, esito)

    def test_un_4xx_e_un_rifiuto_certo(self):
        for code in (400, 402, 404):
            with self.subTest(code=code):
                with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR"):
                    esito = _p(FetchFinto(solleva=_ErroreHttp(code))).rimborsa("pi_1", 2500, "k")
                self.assertIs(esito["ok"], False)
                self.assertIs(esito.get("sconosciuto"), False, esito)


class TestLaPaginaStripeNasceColSuoNumero(unittest.TestCase):
    """PIANO DEI 2 MINUTI, pezzo 1 (11/11): per chiudere la pagina di pagamento quando scade il
    blocco della stanza serve il suo numero (`cs_...`) GIA' alla creazione. Prima `crea_link`
    tornava solo l'indirizzo e il numero arrivava col webhook, a pagamento gia' fatto."""

    def test_crea_sessione_porta_indirizzo_e_numero(self):
        spy = FetchSpy(risposta={"url": "https://checkout.stripe.com/c/pay/cs_test_9",
                                 "id": "cs_test_9"})
        p = ProviderStripe("sk", "o", "k", fetch=spy)
        self.assertEqual(p.crea_sessione(DATI), {"url": "https://checkout.stripe.com/c/pay/cs_test_9",
                                                 "id": "cs_test_9"})
        self.assertEqual(spy.url, STRIPE_URL)

    def test_un_numero_che_non_e_di_una_sessione_resta_vuoto(self):
        for numero in (None, "", "pi_1", 7, "cs_"):
            with self.subTest(numero=numero):
                p = ProviderStripe("sk", "o", "k",
                                   fetch=FetchSpy(risposta={"url": "https://u", "id": numero}))
                self.assertEqual(p.crea_sessione(DATI), {"url": "https://u", "id": ""})

    def test_anticipo_il_numero_si_pulisce_come_per_il_totale(self):
        """Prova mancante 2 (pr-test-analyzer, 11/11): la pagina dell'ANTICIPO porta il suo
        numero (difetto A) con la stessa pulizia di `crea_sessione`; senza indirizzo, niente."""
        ant = {"anticipo_cents": 4500, "saldo_cents": 19500, "riferimento": "ABC123"}
        for numero in (None, "", "pi_1", 7, "cs_"):
            with self.subTest(numero=numero):
                p = ProviderStripe("sk", "o", "k",
                                   fetch=FetchSpy(risposta={"url": "https://u", "id": numero}))
                self.assertEqual(p.crea_sessione_anticipo(ant), {"url": "https://u", "id": ""})
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(risposta={"url": "https://u",
                                                                     "id": "cs_a"}))
        self.assertEqual((p.crea_sessione_anticipo(ant), p.crea_link_anticipo(ant)),
                         ({"url": "https://u", "id": "cs_a"}, "https://u"))
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(risposta={"id": "cs_a"}))
        self.assertEqual((p.crea_sessione_anticipo(ant), p.crea_link_anticipo(ant)),
                         (None, None))

    def test_senza_indirizzo_niente_sessione_e_crea_link_resta_com_era(self):
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(risposta={"id": "cs_1"}))
        self.assertIsNone(p.crea_sessione(DATI))
        self.assertIsNone(ProviderStripe("sk", "o", "k",
                                         fetch=FetchSpy(solleva=True)).crea_sessione(DATI))
        p = ProviderStripe("sk", "o", "k", fetch=FetchSpy(risposta={"url": "https://u",
                                                                     "id": "cs_1"}))
        self.assertEqual(p.crea_link(DATI), "https://u")


class TestChiudereLaPaginaStripe(unittest.TestCase):
    """PIANO DEI 2 MINUTI, pezzo 3 (11/11): la stanza si libera solo a pagina di pagamento CHIUSA.
    Misurato su Stripe di prova (11/11): expire su una sessione aperta -> 200 status=expired; su
    una non aperta -> 400. Dopo un rifiuto certo si rilegge la sessione: 'complete' vuol dire che
    l'ospite ha GIA' pagato. Rete o 5xx: NON LO SO, e chi chiama tiene la stanza."""

    def test_pagina_aperta_si_chiude_con_una_scrittura(self):
        f = FetchFinto({STRIPE_URL + "/cs_a/expire": {"id": "cs_a", "status": "expired"}})
        self.assertEqual(_p(f).chiudi_sessione("cs_a"), {"ok": True, "stato": "expired", "motivo": ""})
        self.assertEqual(len(f.chiamate), 1)
        url, corpo, _h = f.chiamate[0]
        self.assertEqual(url, STRIPE_URL + "/cs_a/expire")
        self.assertTrue(corpo, "un corpo vuoto farebbe una LETTURA (GET), non la chiusura")

    def test_rifiuto_certo_si_rilegge_e_complete_vuol_dire_gia_pagata(self):
        chiamate = []

        def fetch(url, body, headers):
            chiamate.append((url, body))
            if url.endswith("/expire"):
                raise _ErroreHttp(400)
            return {"id": "cs_a", "status": "complete"}
        self.assertEqual(_p(fetch).chiudi_sessione("cs_a"),
                         {"ok": True, "stato": "complete", "motivo": ""})
        self.assertEqual([(u, b) for u, b in chiamate],
                         [(STRIPE_URL + "/cs_a/expire", chiamate[0][1]), (STRIPE_URL + "/cs_a", None)])

    def test_F8_rifiuto_e_pagina_ancora_aperta_tiene_il_motivo_del_rifiuto(self):
        """F8 (11/11, silent-failure-hunter): Stripe rifiuta di chiudere (403 chiave senza
        permesso, 429 troppe richieste) e la rilettura dice 'open'. Prima il motivo si perdeva:
        un giorno di «pagina_non_chiusa ... open» senza sapere che la chiave non puo' chiudere."""
        def fetch(url, body, headers):
            if url.endswith("/expire"):
                raise _ErroreHttp(403)
            return {"id": "cs_a", "status": "open"}
        esito = _p(fetch).chiudi_sessione("cs_a")
        self.assertEqual((esito["ok"], esito["stato"]), (True, "open"), esito)
        self.assertIn("403", esito["motivo"], "il motivo del rifiuto deve restare")

    def test_le_intestazioni_della_chiusura_e_della_rilettura(self):
        """Prova mancante 2 (pr-test-analyzer, 11/11): senza la chiave Stripe risponde 401 (NON
        LO SO, la stanza resta tenuta per un giorno); senza il tipo del corpo la chiusura non
        si legge come modulo."""
        chiamate = []

        def fetch(url, body, headers):
            chiamate.append((url, body, headers))
            if url.endswith("/expire"):
                raise _ErroreHttp(400)
            return {"id": "cs_a", "status": "expired"}
        self.assertEqual(_p(fetch).chiudi_sessione("cs_a")["stato"], "expired")
        self.assertEqual([(u, b, h) for u, b, h in chiamate], [
            (STRIPE_URL + "/cs_a/expire", b"expand[]=payment_intent",
             {"Authorization": "Bearer sk_test_k",
              "Content-Type": "application/x-www-form-urlencoded"}),
            (STRIPE_URL + "/cs_a", None, {"Authorization": "Bearer sk_test_k"})])

    def test_rete_o_5xx_e_NON_LO_SO_e_non_si_rilegge(self):
        for errore in (_ErroreHttp(500), _ErroreHttp(409), TimeoutError("lento")):
            with self.subTest(errore=errore):
                f = FetchFinto(solleva=errore)
                esito = _p(f).chiudi_sessione("cs_a")
                self.assertIs(esito["ok"], False, esito)
                self.assertTrue(esito["motivo"], esito)
                self.assertEqual(len(f.chiamate), 1)

    def test_risposte_assurde_e_numeri_che_non_sono_sessioni(self):
        for risposta in ({}, {"id": "cs_altra", "status": "expired"}, {"id": "cs_a"},
                         {"id": "cs_a", "status": ""}, None):
            with self.subTest(risposta=risposta):
                f = FetchFinto({STRIPE_URL: risposta})
                self.assertIs(_p(f).chiudi_sessione("cs_a")["ok"], False)
        for numero in (None, "", "cs_", "pi_1", 5):
            with self.subTest(numero=numero):
                f = FetchFinto({STRIPE_URL: {"id": numero, "status": "expired"}})
                self.assertEqual(_p(f).chiudi_sessione(numero)["ok"], False)
                self.assertEqual(f.chiamate, [])

    def test_F9_chiave_senza_permesso_grida_subito_il_resto_tace(self):
        """F9 (11/11, silent-failure-hunter): una chiave che non puo' chiudere le pagine (401,
        403) non guarisce da sola, e ogni blocco scaduto resterebbe tenuto un giorno intero con
        soli avvisi: ERROR subito, col codice. Un 429 (troppe richieste) o un 400 (pagina gia'
        chiusa da sola) sono normali e non gridano (regola ferrea 10)."""
        for codice, grida in ((403, True), (401, True), (429, False), (400, False)):
            with self.subTest(codice=codice):
                def fetch(url, body, headers, codice=codice):
                    if url.endswith("/expire"):
                        raise _ErroreHttp(codice)
                    return {"id": "cs_a", "status": "open"}
                with self.assertLogs("core_auto.pagamenti_stripe", level="DEBUG") as log:
                    logging.getLogger("core_auto.pagamenti_stripe").debug("ascolto")
                    _p(fetch).chiudi_sessione("cs_a")
                errori = [r.getMessage() for r in log.records if r.levelname == "ERROR"]
                self.assertEqual(bool(errori), grida, errori)
                if grida:
                    self.assertIn(str(codice), errori[0])

    def test_PR320_la_chiave_senza_permesso_non_scrive_righe_finte_nel_registro(self):
        """Pezzo 6 (PR #320, «autorizzato fase85» del fondatore 15/11; trovata col
        variant-analysis sulle righe di registro nuove del pezzo): la riga ERROR di F9 scriveva
        il motivo del rifiuto -- il testo d'errore di Stripe -- cosi' com'era. Un a-capo dentro
        fabbricava una riga finta che il Guardiano conta (stessa famiglia della PR317)."""
        for fine in ("\n", "\r\n", "\r"):
            with self.subTest(a_capo=repr(fine)):
                class _Negato(_ErroreHttp):
                    def read(self, fine=fine):
                        return json.dumps({"error": {"code": "permessi", "message":
                                           "chiave limitata%sCRITICAL FINTO" % fine}}).encode()

                def fetch(url, body, headers):
                    if url.endswith("/expire"):
                        raise _Negato(403)
                    return {"id": "cs_a", "status": "open"}
                with self.assertLogs("core_auto.pagamenti_stripe", level="ERROR") as log:
                    _p(fetch).chiudi_sessione("cs_a")
                errori = [r.getMessage() for r in log.records if r.levelname == "ERROR"]
                self.assertEqual(len(errori), 1, log.output)
                self.assertIn("chiusura_pagina_negata", errori[0])
                self.assertNotIn("\n", errori[0], "un a-capo di Stripe e' arrivato nel registro")
                self.assertNotIn("\r", errori[0], "un ritorno a capo di Stripe nel registro")
                self.assertIn("CRITICAL FINTO", errori[0], "il messaggio di Stripe si deve leggere")
                self.assertIn("403", errori[0])

    def test_F12_una_risposta_inattesa_non_porta_i_dati_dell_ospite_nel_registro(self):
        """F12 (11/11, security-reviewer): `risposta_inattesa: %r` metteva nel motivo -- che
        finisce nel registro -- l'oggetto intero di Stripe, coi dati dell'ospite (email, nome,
        indirizzo). Restano solo id, tipo e stato: bastano a capire cosa e' arrivato."""
        strana = {"id": "cs_altra", "object": "checkout.session", "status": "open",
                  "customer_details": {"email": "ospite@privato.it", "name": "Mario Rossi"}}
        esiti = [
            _p(FetchFinto({STRIPE_URL: strana})).chiudi_sessione("cs_a"),
            _p(FetchFinto({STRIPE_URL: strana})).pagamento_della_sessione("cs_a"),
        ]
        for esito in esiti:
            with self.subTest(esito=esito):
                self.assertIn("risposta_inattesa", esito["motivo"])
                self.assertIn("cs_altra", esito["motivo"])
                self.assertNotIn("ospite@privato.it", esito["motivo"])
                self.assertNotIn("Mario Rossi", esito["motivo"])
        # variant-analysis (11/11): lo stesso %r stava in altri sette punti di fase85 (rimborsi,
        # bonifici, saldo): nessuno deve restare
        with open(_f85.__file__, encoding="utf-8") as fh:
            self.assertNotIn("risposta_inattesa: %r", fh.read())

    def test_PR317_la_pagina_non_chiusa_non_scrive_righe_finte_nel_registro(self):
        """Pezzo 5 (PR #317, «autorizzato» del fondatore 15/11): il numero della pagina e il
        motivo dell'errore arrivano da fuori (il numero dal pendente, il motivo dal testo di
        Stripe) e finivano nel registro cosi' com'erano: un a-capo fabbricava una riga finta
        che il Guardiano e il watchdog leggono come vera (stessa famiglia di fase86:237).
        Unione col pezzo 6 (15/11): `_e_una_pagina` rifiuta un numero con un a-capo PRIMA di
        Stripe e del registro, quindi la prova guarda le due strade che restano: (a) un numero
        vero con il motivo di Stripe che porta l'a-capo; (b) il numero con l'a-capo, che non
        arriva ne' a Stripe ne' al registro."""
        for i, (fine, spezzo) in enumerate((("\n", "\n"), ("\r\n", "\r\n"), ("\r", "\r"))):
            with self.subTest(strada="motivo", a_capo=repr(fine)):
                f = FetchFinto(solleva=TimeoutError("lento%sERROR FINTO" % spezzo))
                with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING") as reg:
                    esito = _p(f).chiudi_sessione("cs_%d" % i)
                self.assertIs(esito["ok"], False, "PREMESSA: la chiusura doveva fallire")
                righe = [x.getMessage() for x in reg.records
                         if "pagina di pagamento non chiusa" in x.getMessage()]
                self.assertEqual(len(righe), 1, reg.output)
                self.assertNotIn("\n", righe[0], "un a-capo da fuori e' arrivato nel registro")
                self.assertNotIn("\r", righe[0], "un ritorno a capo da fuori nel registro")
                self.assertIn("ERROR FINTO", righe[0], "il motivo di Stripe si deve leggere")
                self.assertIn("cs_%d" % i, righe[0], "il numero della pagina si deve leggere")
            with self.subTest(strada="numero", a_capo=repr(fine)):
                f = FetchFinto(solleva=TimeoutError("non doveva chiamare"))
                with self.assertLogs("core_auto.pagamenti_stripe", level="DEBUG") as reg:
                    _f85.logger.debug("ascolto")
                    esito = _p(f).chiudi_sessione("cs_%d%sRIGA FINTA" % (i, fine))
                self.assertEqual((esito["ok"], esito["motivo"]), (False, "sessione_assente"))
                self.assertEqual(f.chiamate, [], "un numero con l'a-capo e' arrivato a Stripe")
                self.assertFalse([r for r in reg.records if "RIGA FINTA" in r.getMessage()],
                                 "un numero con l'a-capo e' arrivato nel registro")


class TestIlNumeroDellaPaginaSiControllaInUnPostoSolo(unittest.TestCase):
    """GRUPPO H (11/11), sopravvissuti S1 S2 S15 di Cosmic Ray e Mutatest: `len(x) > 3` -> `!= 3`
    non si distingueva con una stringa vera, ma il controllo accetta ogni `str` (anche una
    sottoclasse) e un ingresso che li distingue esiste: NON equivalenti (B6). Il controllo stava
    in quattro copie; ora e' uno, scritto `len >= 4`: identico per ogni ingresso (len e' sempre
    un intero) e senza mutanti equivalenti -- "cs_", "cs_a" e un numero lungo li distinguono."""

    def test_cosa_e_una_pagina(self):
        from fase85_pagamenti_stripe import _e_una_pagina
        for numero, atteso in (("cs_a", True), ("cs_test_a1B2c3", True), ("cs_", False),
                               ("cs", False), ("", False), ("pi_1", False), ("xcs_a", False),
                               (None, False), (5, False), (b"cs_a", False), (["cs_a"], False),
                               # security-reviewer (11/11): il numero va nell'indirizzo di
                               # Stripe, con la nostra chiave: niente che cambi l'indirizzo
                               ("cs_../../customers", False), ("cs_a/b", False),
                               ("cs_a?x=1", False), ("cs_a#f", False), ("cs_a b", False),
                               ("cs_a\n", False), ("cs_a%2F", False), ("cs_live_X9z", True)):
            with self.subTest(numero=numero):
                self.assertIs(_e_una_pagina(numero), atteso)

    def test_il_numero_della_pagina_si_controlla_solo_qui(self):
        """variant-analysis (11/11): sei punti controllavano il numero col solo
        `startswith("cs_")` (fase83, fase85, fase162, fase181): ora passano tutti da qui."""
        import ast
        import glob
        import os
        radice = os.path.dirname(os.path.abspath(_f85.__file__))
        sparsi = []
        for percorso in sorted(glob.glob(os.path.join(radice, "fase*.py"))):
            with open(percorso, encoding="utf-8") as fh:
                albero = ast.parse(fh.read())
            # le CHIAMATE `.startswith("cs_")` nel codice (un commento che lo nomina non conta)
            for c in ast.walk(albero):
                if (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                        and c.func.attr == "startswith" and c.args
                        and isinstance(c.args[0], ast.Constant) and c.args[0].value == "cs_"):
                    sparsi.append("%s:%d" % (os.path.basename(percorso), c.lineno))
        self.assertTrue(len(glob.glob(os.path.join(radice, "fase*.py"))) > 50,
                        "PREMESSA: la guardia deve vedere i moduli di produzione")
        self.assertEqual(sparsi, [], "il numero della pagina si controlla con `_e_una_pagina`")


class TestUnaRispostaCheParlaDiUnAltroOggettoNonVale(unittest.TestCase):
    """GRUPPO H (11/11), sopravvissuto S3 (`s.get("id") == sessione` -> `<=`) e le sue varianti
    (variant-analysis: gli altri tre confronti dell'id in fase85): una risposta che porta l'id
    di UN'ALTRA pagina o di un altro pagamento non vale, ne' minore ne' maggiore di quello
    chiesto. La prova di prima aveva solo «cs_altra», maggiore di «cs_a»: `<=` passava. Il
    motivo comincia sempre con «risposta_inattesa: » (un `+` mutato lo cambia in un TypeError)."""

    def _guarda(self, esito, chiavi, attese):
        self.assertEqual(tuple(esito[k] for k in chiavi), attese, esito)
        self.assertTrue(esito["motivo"].startswith("risposta_inattesa: "), esito)

    def test_id_minore_o_maggiore_di_quello_chiesto(self):
        pi_buono = {"id": "pi_b", "status": "requires_capture", "amount_capturable": 100}
        for altro in ("cs_a", "cs_c"):           # chiesta "cs_b": una minore e una maggiore
            with self.subTest(funzione="chiudi_sessione", altro=altro):
                f = FetchFinto({STRIPE_URL: {"id": altro, "status": "expired"}})
                self._guarda(_p(f).chiudi_sessione("cs_b"), ("ok", "stato"), (False, ""))
            with self.subTest(funzione="pagamento_della_sessione, pagina", altro=altro):
                f = FetchFinto({STRIPE_URL: {"id": altro, "payment_intent": "pi_b"},
                                PAGAMENTI_URL: pi_buono})
                self._guarda(_p(f).pagamento_della_sessione("cs_b"), ("ok", "pi"), (False, ""))
        for altro in ("pi_a", "pi_c"):           # chiesto "pi_b"
            with self.subTest(funzione="pagamento_della_sessione, pagamento", altro=altro):
                f = FetchFinto({STRIPE_URL: {"id": "cs_b", "payment_intent": "pi_b"},
                                PAGAMENTI_URL: dict(pi_buono, id=altro)})
                self._guarda(_p(f).pagamento_della_sessione("cs_b"),
                             ("ok", "pi", "incassabile_cents"), (False, "", 0))
            with self.subTest(funzione="stato_pagamento", altro=altro):
                f = FetchFinto({PAGAMENTI_URL: {"id": altro, "status": "succeeded"}})
                self._guarda(_p(f).stato_pagamento("pi_b"), ("ok", "stato"), (False, ""))


class TestPR317LaPaginaDellAnticipoNasceColSuoNumero(unittest.TestCase):
    """Pezzo 5 (PR #317), sopravvissuto del giudice a fase85:736 (`>` -> `>=`): la pagina
    dell'ANTICIPO (paga in struttura) tiene il numero solo se e' davvero di una sessione. La
    prova del solo prefisso `cs_` c'era per `crea_sessione`, non per questa: con `>=` il numero
    `cs_` passerebbe, e lo spazzino proverebbe a chiudere una pagina che non esiste."""

    def test_un_numero_che_non_e_di_una_sessione_resta_vuoto_anche_sull_anticipo(self):
        for numero in ("cs_", None, "", "pi_1", 7):
            with self.subTest(numero=numero):
                p = ProviderStripe("sk", "o", "k",
                                   fetch=FetchSpy(risposta={"url": "https://u", "id": numero}))
                self.assertEqual(p.crea_sessione_anticipo(ANT), {"url": "https://u", "id": ""})

    def test_il_numero_piu_corto_che_e_di_una_sessione_si_tiene(self):
        p = ProviderStripe("sk", "o", "k",
                           fetch=FetchSpy(risposta={"url": "https://u", "id": "cs_9"}))
        self.assertEqual(p.crea_sessione_anticipo(ANT), {"url": "https://u", "id": "cs_9"})


class _SpiaDegliIndirizzi:
    """Segna ogni indirizzo chiesto a Stripe e risponde col primo copione che combacia."""

    def __init__(self, copioni=()):
        self.indirizzi = []
        self._copioni = list(copioni)

    def __call__(self, *argomenti):
        url = next(a for a in argomenti if isinstance(a, str) and a.startswith("https://"))
        self.indirizzi.append(url)
        for inizio, risposta in self._copioni:
            if url.startswith(inizio):
                return risposta
        return {}


class TestUnNumeroStortoNonEntraNellIndirizzoDiStripe(unittest.TestCase):
    """I4: un numero che comincia con `pi_` ma ha dentro `/`, `?`, a-capo o niente dopo il
    prefisso entrava lo stesso nell'indirizzo che parte con la NOSTRA chiave (bastava
    `startswith("pi_")`); e i numeri letti dalle risposte di Stripe ci entravano senza
    nessun controllo. Come `_e_una_pagina` per i `cs_` (gruppo H)."""

    # «pi_x/cancel»: la barra DA SOLA, senza punti ne' «?» (PROTON compito 15, 12/11: con la
    # barra ammessa nella forma le prove restavano verdi, e «/cancel» e' una sotto-risorsa vera)
    STORTI = ("pi_x/../../customers", "pi_x?expand[]=customer", "pi_", "pi_x\n", "pi_x y",
              "pi_x/cancel")
    VERO = "pi_3MtwBwLkdIwHu7ix28a3tqPa"

    def _gesti(self, p, numero):
        return {"stato_pagamento": lambda: p.stato_pagamento(numero),
                "incassa": lambda: p.incassa(numero, "k1"),
                "annulla": lambda: p.annulla(numero, "k1"),
                "rimborsa": lambda: p.rimborsa(numero, 100, "k1"),
                "impronta_carta": lambda: p.impronta_carta(numero),
                "addebito_di": lambda: p.addebito_di(numero),
                "rimborsi_di": lambda: p.rimborsi_di(numero),
                "contestazione_di": lambda: p.contestazione_di(numero),
                "commissione_effettiva": lambda: p.commissione_effettiva(numero)}

    def test_le_porte_col_numero_del_pagamento_rifiutano_il_numero_storto(self):
        for storto in self.STORTI:
            for nome in self._gesti(None, storto):
                spia = _SpiaDegliIndirizzi()
                p = ProviderStripe("sk_test_x", "o", "k", fetch=spia)
                with self.subTest(gesto=nome, numero=storto):
                    self._gesti(p, storto)[nome]()
                    self.assertEqual(spia.indirizzi, [], "numero storto mandato a Stripe")

    def test_il_numero_vero_passa_ancora(self):
        for nome in self._gesti(None, self.VERO):
            spia = _SpiaDegliIndirizzi()
            p = ProviderStripe("sk_test_x", "o", "k", fetch=spia)
            with self.subTest(gesto=nome):
                self._gesti(p, self.VERO)[nome]()
                self.assertTrue(spia.indirizzi, "il numero vero non arriva piu' a Stripe")

    def test_il_numero_storto_dentro_una_risposta_non_diventa_un_indirizzo(self):
        for storto in ("ch_x/../../customers", "pi_x/../../customers", "", None, {"id": "ch_1"},
                       "ch_x/refunds"):
            with self.subTest(addebito=storto):
                spia = _SpiaDegliIndirizzi([(PAGAMENTI_URL, {"latest_charge": storto})])
                ProviderStripe("sk_test_x", "o", "k", fetch=spia).commissione_effettiva(
                    self.VERO)
                self.assertEqual([u for u in spia.indirizzi if u.startswith(ADDEBITI_URL)],
                                 [])
            with self.subTest(movimento=storto):
                spia = _SpiaDegliIndirizzi([(PAGAMENTI_URL, {"latest_charge": "ch_1"}),
                                            (ADDEBITI_URL, {"balance_transaction": storto})])
                ProviderStripe("sk_test_x", "o", "k", fetch=spia).commissione_effettiva(
                    self.VERO)
                self.assertEqual([u for u in spia.indirizzi if u.startswith(MOVIMENTI_URL)],
                                 [])
            with self.subTest(pagamento_della_sessione=storto):
                spia = _SpiaDegliIndirizzi([(STRIPE_URL, {"id": "cs_test_1",
                                                          "payment_intent": storto})])
                esito = ProviderStripe("sk_test_x", "o", "k",
                                       fetch=spia).pagamento_della_sessione("cs_test_1")
                self.assertEqual([u for u in spia.indirizzi if u.startswith(PAGAMENTI_URL)],
                                 [])
                self.assertEqual(esito["ok"], not storto,
                                 "senza pagamento = niente bloccato; numero storto = NON LO SO")

    def test_la_carta_dell_host_non_segue_un_numero_storto(self):
        from fase183_carta_offsession import ProviderCarta
        base = "https://api.stripe.com/v1/checkout/sessions/"
        # buco I4-e2 di PROTON (12/11): ogni metodo riceve anche il numero di FORMA giusta col
        # prefisso dell'altro («pi_abc» per l'impostazione, «seti_abc» per il pagamento), se no
        # il controllo del prefisso si poteva togliere senza che niente diventasse rosso.
        for storto in ("seti_x/../../customers", "pi_x/../../customers", "pi_",
                       "pi_abc", "seti_abc"):
            for metodo, campo in (("dettagli_da_sessione", "setup_intent"),
                                  ("dettagli_pagamento_da_sessione", "payment_intent")):
                if storto == ("seti_abc" if campo == "setup_intent" else "pi_abc"):
                    continue                       # quello e' il numero GIUSTO per quel metodo
                spia = _SpiaDegliIndirizzi([(base, {"customer": "cus_1", campo: storto})])
                with self.subTest(metodo=metodo, numero=storto):
                    esito = getattr(ProviderCarta("sk_test_x", fetch=spia), metodo)("cs_test_1")
                    self.assertIsNone(esito)
                    self.assertEqual(spia.indirizzi, [base + "cs_test_1"],
                                     "numero storto della risposta mandato a Stripe")

    def test_la_forma_del_numero_parte_dall_inizio_anche_per_CodeQL(self):
        """Allarme CodeQL #243 (py/polynomial-redos, aperto su master con l'unione #351 il
        25/11): il `payment_intent` del pulsante dei rimborsi dovuti arriva dal corpo della
        richiesta fino a questa forma. Python la usa con `fullmatch`, che parte comunque
        dall'inizio (misurato il 26/11: tempo lineare, nessun rallentamento); ma la libreria di
        CodeQL per Python non sa che `fullmatch` ancora l'inizio (`matchesAnyPrefix` e' sempre
        vero, «not yet implemented for Python») e crede che la forma possa ripartire da ogni
        lettera. Un `\\A` scritto dentro la forma lo dice anche a lui, senza cambiare cosa passa:
        provato col CodeQL del PC su un programmino con cinque varianti (segnalate quella vecchia
        e quella col lookbehind; non segnalate `^` e `\\A`). Un tetto alla lunghezza invece NON
        basta: per Python l'unica barriera di questa regola e' il confronto con una costante."""
        from fase85_pagamenti_stripe import _NUMERO_DI_STRIPE
        self.assertTrue(_NUMERO_DI_STRIPE.pattern.startswith("\\A"),
                        "forma senza \\A in testa: CodeQL la segnala di nuovo come "
                        "polynomial-redos: " + _NUMERO_DI_STRIPE.pattern)


class _StripeCheRisponde:
    """Ogni chiamata prende la prossima voce del copione: un'eccezione si solleva, un dict si
    ritorna. Segna indirizzo, corpo e intestazioni di ogni chiamata."""

    def __init__(self, *copione):
        self.chiamate = []
        self._copione = list(copione)

    def __call__(self, url, body, headers):
        self.chiamate.append((url, body, dict(headers)))
        voce = self._copione.pop(0)
        if isinstance(voce, BaseException):
            raise voce
        return voce


class TestG10v6LaPaginaNasceConLaChiaveEUnRitentativo(unittest.TestCase):
    """g10-v6 (1/12, «autorizzato»): la creazione della pagina di pagamento (POST
    /v1/checkout/sessions) partiva SENZA `Idempotency-Key` e con un tentativo solo. Dopo un
    timeout la pagina poteva essere gia' nata su Stripe senza che l'ospite ne avesse
    l'indirizzo (resta aperta 30 minuti) e l'ospite riceveva un errore. Riparazione come la
    libreria ufficiale di Stripe (stripe-python `_should_retry`: rete, 409 e 5xx; prima pausa
    0,5 s) e la pagina delle richieste idempotenti («Retries with the same key return the saved
    response»; «V4 UUIDs»; mai dati personali nella chiave): una chiave nuova per ogni pagina e
    UN ritentativo con la stessa chiave e lo stesso corpo, solo se l'esito e' sconosciuto."""

    PAGINA = {"url": "https://checkout.stripe.com/c/pay/cs_test_g10v6", "id": "cs_test_g10v6"}

    def setUp(self):
        from unittest import mock
        self.pause = []
        # solo l'orologio di fase85 (code-review: un `time.sleep` di tutto il processo prendeva
        # anche le pause degli altri fili)
        orologio = mock.Mock(sleep=mock.Mock(side_effect=self.pause.append))
        attesa = mock.patch.object(_f85, "time", orologio, create=True)
        attesa.start()
        self.addCleanup(attesa.stop)

    def _crea(self, quale, fetch):
        p = ProviderStripe("sk_test_x", "o", "k", fetch=fetch)
        return p.crea_sessione(DATI) if quale == "totale" else p.crea_sessione_anticipo(ANT)

    def test_ogni_pagina_nasce_con_la_sua_chiave_senza_dati_dell_ospite(self):
        for quale in ("totale", "anticipo"):
            with self.subTest(pagina=quale):
                f = _StripeCheRisponde(dict(self.PAGINA), dict(self.PAGINA))
                self._crea(quale, f)
                self._crea(quale, f)
                chiavi = [h.get("Idempotency-Key") for _u, _b, h in f.chiamate]
                self.assertTrue(all(isinstance(k, str) and len(k) >= 32 for k in chiavi),
                                "pagina creata senza chiave anti-doppione: %r" % chiavi)
                self.assertLessEqual(max(len(k) for k in chiavi), 255)
                self.assertNotEqual(chiavi[0], chiavi[1],
                                    "due pagine diverse con la STESSA chiave: Stripe ridarebbe "
                                    "la prima anche al secondo ospite")
                for k in chiavi:
                    for personale in ("g@x.it", "ABC123", "PS777"):
                        self.assertNotIn(personale, k)

    def test_dopo_un_esito_sconosciuto_si_ritenta_una_volta_con_la_stessa_chiave(self):
        for quale in ("totale", "anticipo"):
            for guasto in (TimeoutError("timed out"), ConnectionError("reset"),
                           _ErroreHttp(500), _ErroreHttp(503), _ErroreHttp(409),
                           json.JSONDecodeError("risposta troncata", "", 0)):
                with self.subTest(pagina=quale, guasto=guasto):
                    self.pause.clear()
                    f = _StripeCheRisponde(guasto, dict(self.PAGINA))
                    with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING") as reg:
                        esito = self._crea(quale, f)
                    self.assertEqual(esito, self.PAGINA,
                                     "%r: la pagina gia' nata non arriva all'ospite" % guasto)
                    self.assertEqual(len(f.chiamate), 2)
                    (u1, b1, h1), (u2, b2, h2) = f.chiamate
                    self.assertEqual((u1, b1, h1), (u2, b2, h2),
                                     "il ritentativo deve essere IDENTICO: stessa chiave, stesso "
                                     "corpo (scadenza compresa), o Stripe lo rifiuta o ne fa due")
                    self.assertEqual(self.pause, [0.5])
                    self.assertIn("pagina_ritentata", reg.output[0])
                    # code-review: se anche il ritentativo si perde, la pagina forse nata si
                    # ritrova su Stripe solo dalla chiave (registro delle richieste)
                    self.assertIn(h1["Idempotency-Key"], reg.output[0])

    def test_quando_stripe_dice_di_non_ritentare_non_si_ritenta(self):
        """code-review (1/12): Stripe salva anche un 500 se l'esecuzione e' cominciata, e la stessa
        chiave ridarebbe lo stesso 500; in quel caso lo dice con `Stripe-Should-Retry: false`, e la
        libreria ufficiale (`_should_retry`) segue l'intestazione prima del codice. Con `true` si
        ritenta anche un codice che da solo non si ritenterebbe."""
        class _ConIntestazione(_ErroreHttp):
            def __init__(self, code, valore):
                super().__init__(code)
                import email.message
                self.headers = email.message.Message()
                self.headers["stripe-should-retry"] = valore     # minuscole: come arriva
        for quale in ("totale", "anticipo"):
            with self.subTest(pagina=quale, intestazione="false"):
                self.pause.clear()
                f = _StripeCheRisponde(_ConIntestazione(500, "false"), dict(self.PAGINA))
                with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING"):
                    self.assertIsNone(self._crea(quale, f))
                self.assertEqual((len(f.chiamate), self.pause), (1, []))
            with self.subTest(pagina=quale, intestazione="true"):
                self.pause.clear()
                f = _StripeCheRisponde(_ConIntestazione(400, "true"), dict(self.PAGINA))
                with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING"):
                    self.assertEqual(self._crea(quale, f), self.PAGINA)
                self.assertEqual((len(f.chiamate), self.pause), (2, [0.5]))

    def test_un_rifiuto_certo_non_si_ritenta(self):
        for quale in ("totale", "anticipo"):
            for codice in (400, 401, 402, 403, 404, 429):
                with self.subTest(pagina=quale, codice=codice):
                    self.pause.clear()
                    f = _StripeCheRisponde(_ErroreHttp(codice), dict(self.PAGINA))
                    with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING"):
                        self.assertIsNone(self._crea(quale, f))
                    self.assertEqual((len(f.chiamate), self.pause), (1, []))

    def test_una_risposta_senza_pagina_non_si_ritenta(self):
        for quale in ("totale", "anticipo"):
            with self.subTest(pagina=quale):
                f = _StripeCheRisponde({"error": {"code": "x"}}, dict(self.PAGINA))
                self.assertIsNone(self._crea(quale, f))
                self.assertEqual((len(f.chiamate), self.pause), (1, []))

    def test_si_ritenta_una_volta_sola(self):
        for quale in ("totale", "anticipo"):
            with self.subTest(pagina=quale):
                self.pause.clear()
                f = _StripeCheRisponde(TimeoutError("1"), TimeoutError("2"), dict(self.PAGINA))
                with self.assertLogs("core_auto.pagamenti_stripe", level="WARNING") as reg:
                    self.assertIsNone(self._crea(quale, f))
                self.assertEqual((len(f.chiamate), self.pause), (2, [0.5]))
                self.assertEqual([r.levelname for r in reg.records], ["WARNING", "WARNING"],
                                 reg.output)
                self.assertIsInstance(reg.records[-1].exc_info[1], TimeoutError)
                self.assertEqual(str(reg.records[-1].exc_info[1]), "2",
                                 "nel registro deve finire il guasto del RITENTATIVO")

    def test_i_due_tentativi_stanno_dentro_l_attesa_di_nginx(self):
        """silent-failure-hunter (1/12): con l'attesa di sempre (15 s) due tentativi fanno fino a
        30,5 s, oltre i 30 di `proxy_read_timeout`: nginx dava l'errore all'ospite mentre il server
        poteva ancora creare la pagina e tenere la stanza. Il conto vero della richiesta: la
        rilettura del calendario prima della conferma (fase203, un feed) + due tentativi + la
        pausa. Il valore di ogni tentativo e' una DECISIONE (10 s, Stripe crea una pagina in
        pochi decimi): cambiarlo deve passare di qui."""
        import os
        import re
        from fase203_ical_orologio import TIMEOUT_CONFERMA_SEC
        attese = []
        for nome in ("nginx.casavip.conf", "nginx.casavip.ssl.conf"):
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", nome),
                      encoding="utf-8") as f:
                attese += [int(s) for s in re.findall(r"proxy_read_timeout\s+(\d+)s;", f.read())]
        self.assertTrue(attese, "nessun proxy_read_timeout letto: la misura non vale")
        self.assertEqual(_f85.ATTESA_PAGINA_SECONDI, 10)
        conto = (TIMEOUT_CONFERMA_SEC + 2 * _f85.ATTESA_PAGINA_SECONDI
                 + _f85._PAUSA_PRIMA_DEL_RITENTATIVO)
        self.assertLess(conto, min(attese))

    def test_la_pagina_vera_aspetta_il_suo_tempo_le_altre_chiamate_il_solito(self):
        """La chiamata VERA a Stripe: solo la creazione della pagina (POST all'indirizzo esatto
        delle pagine) aspetta ATTESA_PAGINA_SECONDI; chiudere, rileggere e ogni altra chiamata
        restano a 15 s."""
        from unittest import mock
        # CARICO-3 (15/12): si guardava sostituendo `urllib.request.urlopen`; ora la domanda
        # passa da una connessione riusata, e si guarda la connessione (stesso controllo:
        # indirizzo, metodo e attesa di OGNI domanda).
        # Una copia FRESCA del modulo, letta dal file: 15 file di prove lasciano un finto al
        # posto di `ProviderStripe._fetch_reale` (2/12, giro delle prove vicine: qui arrivava il
        # finto e la lista restava vuota), e questa prova deve guardare quello vero.
        copia = _f85_fresco()
        vero = copia.ProviderStripe._fetch_reale
        url = _f85.STRIPE_URL
        classe, aperte = _banco_connessioni()
        with mock.patch("http.client.HTTPSConnection", classe):
            vero(url, b"a=1", {})
            vero(url + "/cs_1/expire", b"a=1", {})
            vero(url + "/cs_1", None, {})
            vero(url, None, {})
            vero("https://api.stripe.com/v1/refunds", b"a=1", {})
        attese = [("https://" + c.host + percorso, metodo, attesa)
                  for c in aperte for metodo, percorso, attesa in c.richieste]
        self.assertEqual(attese, [
            (url, "POST", _f85.ATTESA_PAGINA_SECONDI),
            (url + "/cs_1/expire", "POST", 15),
            (url + "/cs_1", "GET", 15),
            (url, "GET", 15),
            ("https://api.stripe.com/v1/refunds", "POST", 15)])

    def test_un_finto_stripe_a_tre_argomenti_continua_a_funzionare(self):
        """2/12, giro delle prove vicine: la prima versione della riparazione passava `attesa=`
        a `_fetch_reale`, e le prove di altri file che lo sostituiscono con un finto a TRE
        argomenti (url, corpo, intestazioni) diventavano rosse a centinaia («unexpected keyword
        argument 'attesa'»): la pagina non nasceva e la prenotazione era rifiutata. La firma di
        `_fetch_reale` resta quella di sempre."""
        from unittest import mock
        for quale in ("totale", "anticipo"):
            with self.subTest(pagina=quale):
                finto = _StripeCheRisponde(dict(self.PAGINA))
                with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(finto)):
                    p = ProviderStripe("sk_test_x", "o", "k")
                    esito = (p.crea_sessione(DATI) if quale == "totale"
                             else p.crea_sessione_anticipo(ANT))
                self.assertEqual(esito, self.PAGINA)
                self.assertEqual(len(finto.chiamate), 1)


def _f85_fresco():
    """Una copia FRESCA di fase85, letta dal file: la sua riserva di connessioni e' vuota, e
    nessun finto lasciato da altri file al posto di `_fetch_reale` (vedi la prova sopra)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_f85_copia_riserva", _f85.__file__)
    copia = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copia)
    return copia


class _RispostaFinta:
    """Quel che serve di `http.client.HTTPResponse`, sia a `http.client` sia a `urlopen`."""

    def __init__(self, stato=200, corpo=b"{}", chiude=False):
        import http.client
        self.status = self.code = stato
        self.reason = self.msg = "finta"
        self.headers = http.client.HTTPMessage()
        self.will_close = chiude
        self._corpo = corpo

    def read(self, *_a):
        corpo, self._corpo = self._corpo, b""
        return corpo

    def info(self):
        return self.headers

    def getcode(self):
        return self.status

    def getheader(self, _nome, predefinito=None):
        return predefinito

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _banco_connessioni(guasti=None, risposte=None):
    """Una `HTTPSConnection` finta. `guasti[(n_connessione, n_richiesta)]` = l'errore che
    QUELLA richiesta su QUELLA connessione solleva mentre si MANDA; `("risposta", errore)` lo
    solleva invece mentre si legge la risposta (`getresponse`, dove Stripe che ha chiuso una
    connessione ferma si vede davvero); `risposte` = coda di `_RispostaFinta`.
    Ogni connessione aperta finisce in `aperte`; due fili sulla stessa connessione = errore."""
    guasti = dict(guasti or {})
    risposte = list(risposte or [])
    aperte = []

    class ConnessioneFinta:
        def __init__(self, host, port=None, timeout=None, context=None, **_kw):
            self.host, self.timeout, self.context = host, timeout, context
            self.n = len(aperte)
            self.richieste = []
            self.chiusa = False
            self.sock = None
            self.in_uso = False
            aperte.append(self)

        def set_debuglevel(self, _livello):
            pass

        def set_tunnel(self, *_a, **_kw):
            pass

        def request(self, metodo, percorso, body=None, headers=None, **_kw):
            if self.in_uso:
                raise AssertionError("due fili sulla stessa connessione")
            if self.chiusa:
                raise AssertionError("richiesta su una connessione gia' chiusa")
            self.in_uso = True
            self.richieste.append((metodo, percorso, self.timeout))
            errore = guasti.pop((self.n, len(self.richieste) - 1), None)
            if isinstance(errore, tuple):
                self.errore_in_risposta = errore[1]
            elif errore is not None:
                self.in_uso = False
                raise errore

        def getresponse(self):
            self.in_uso = False
            errore, self.errore_in_risposta = getattr(self, "errore_in_risposta", None), None
            if errore is not None:
                raise errore
            return risposte.pop(0) if risposte else _RispostaFinta()

        def close(self):
            self.chiusa = True

    return ConnessioneFinta, aperte


class TestCarico3LeConnessioniAStripeSiRiusano(unittest.TestCase):
    """CARICO-3 (15/12, esame del carico da GitHub, giro 49495598111: 96 notifiche su 1071 oltre
    i 10 s di Stripe; sul PC 404 su 426). Le pile del server prese ogni 5 s: 2664 fotografie su
    circa 2800 fili fermi in `socket.create_connection`, cioe' ad APRIRE una connessione nuova
    verso Stripe, perche' `urlopen` ne apre una a ogni domanda (una notifica ne fa 4-5). Come
    la libreria ufficiale di Stripe (`RequestsClient`: una sessione che riusa le connessioni),
    ma con la sola libreria standard, perche' l'immagine di produzione non installa niente."""

    URL = "https://api.stripe.com/v1/payment_intents/pi_1"

    def _giro(self, chiamate, **banco):
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni(**banco)
        esiti = []
        with mock.patch("http.client.HTTPSConnection", classe):
            for url, corpo in chiamate:
                try:
                    esiti.append(copia.ProviderStripe._fetch_reale(url, corpo, {}))
                except Exception as e:  # noqa: BLE001 - l'errore e' l'esito da guardare
                    esiti.append(e)
        return esiti, aperte

    def test_tre_domande_di_fila_aprono_UNA_connessione(self):
        esiti, aperte = self._giro([(self.URL, None)] * 3)
        self.assertEqual(esiti, [{}, {}, {}])
        self.assertEqual(len(aperte), 1, "una connessione nuova per ogni domanda a Stripe: "
                         "sotto carico i fili restano fermi ad aprirle (CARICO-3)")
        self.assertEqual(aperte[0].host, "api.stripe.com")
        self.assertEqual(aperte[0].richieste, [("GET", "/v1/payment_intents/pi_1", 15)] * 3)

    def test_la_connessione_verifica_il_certificato_di_stripe(self):
        import ssl
        _esiti, aperte = self._giro([(self.URL, None)])
        contesto = aperte[0].context
        self.assertIsInstance(contesto, ssl.SSLContext)
        self.assertEqual(contesto.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(contesto.check_hostname)

    def test_un_errore_di_stripe_resta_lo_stesso_errore_col_suo_codice(self):
        """`_esito_sconosciuto` e la diagnostica leggono `code` e il corpo: 402 resta un
        HTTPError 402 col corpo di Stripe, come con `urlopen`."""
        import urllib.error
        corpo = b'{"error": {"code": "card_declined"}}'
        esiti, _aperte = self._giro([(self.URL, b"a=1")],
                                    risposte=[_RispostaFinta(402, corpo)])
        self.assertIsInstance(esiti[0], urllib.error.HTTPError)
        self.assertEqual(esiti[0].code, 402)
        self.assertEqual(esiti[0].read(), corpo)

    def test_dopo_un_errore_di_stripe_la_connessione_si_riusa(self):
        _esiti, aperte = self._giro([(self.URL, None)] * 2,
                                    risposte=[_RispostaFinta(404, b"{}"), _RispostaFinta()])
        self.assertEqual(len(aperte), 1)

    def test_una_LETTURA_su_una_connessione_che_Stripe_ha_chiuso_si_rifa_UNA_volta(self):
        """Stripe chiude da se' una connessione rimasta ferma: chi la riusa lo scopre leggendo
        la risposta (`RemoteDisconnected`) o mandando (tubo rotto). Una LETTURA si rifa' una
        volta su una connessione nuova: non muove soldi."""
        import http.client
        for guasto in (("risposta", http.client.RemoteDisconnected("chiusa mentre era ferma")),
                       BrokenPipeError("tubo rotto")):
            with self.subTest(guasto=guasto):
                esiti, aperte = self._giro([(self.URL, None)] * 2, guasti={(0, 1): guasto})
                self.assertEqual(esiti, [{}, {}])
                self.assertEqual(len(aperte), 2)
                self.assertTrue(aperte[0].chiusa,
                                "la connessione guasta si chiude e non torna in riserva")
                self.assertEqual(len(aperte[1].richieste), 1)

    # carico-4 (15/12, /code-review della PR #399): le due prove qui sotto sono CAMBIATE. Prima
    # una scrittura poteva andare su una connessione riusata, e una connessione ferma che Stripe
    # aveva gia' chiuso rendeva «sconosciuto» un rimborso mai arrivato (con `urlopen`, una
    # connessione nuova a ogni domanda, non poteva succedere); e un posto mai trovato, cioe'
    # niente partito, era «sconosciuto» anche lui: un allarme sui soldi falso sotto carico.
    def test_una_SCRITTURA_su_una_connessione_che_cade_NON_si_ripete_da_sola(self):
        """Un pagamento o un rimborso ripetuto in automatico puo' partire due volte: l'esito
        resta sconosciuto e decide chi chiama (`_esito_sconosciuto`), come con `urlopen`."""
        import http.client
        import urllib.error
        for guasto, atteso in (
                (("risposta", http.client.RemoteDisconnected("caduta")),
                 http.client.RemoteDisconnected),
                (BrokenPipeError("tubo rotto"), urllib.error.URLError)):
            with self.subTest(guasto=guasto):
                esiti, aperte = self._giro([(self.URL, None), (self.URL, b"a=1")],
                                           guasti={(1, 0): guasto})
                self.assertIsInstance(esiti[1], atteso)
                self.assertEqual(len(aperte), 2, "nessuna seconda scrittura su un'altra "
                                 "connessione")
                self.assertEqual([len(c.richieste) for c in aperte], [1, 1])
                self.assertTrue(aperte[1].chiusa)
                self.assertTrue(_f85._esito_sconosciuto(esiti[1]))

    def test_una_SCRITTURA_va_sempre_su_una_connessione_NUOVA(self):
        """Una connessione ferma puo' essere gia' stata chiusa da Stripe: per una lettura si
        rifa' (sopra), per una scrittura no. Quindi una scrittura non la usa mai: ne apre una
        nuova come faceva `urlopen`, e le letture riusano quella rimasta in riserva."""
        esiti, aperte = self._giro([(self.URL, None), (self.URL, b"a=1"), (self.URL, b"a=2"),
                                    (self.URL, None)])
        self.assertEqual(esiti, [{}, {}, {}, {}])
        self.assertEqual([[r[0] for r in c.richieste] for c in aperte],
                         [["GET", "GET"], ["POST"], ["POST"]])

    def test_una_LETTURA_che_va_oltre_il_tempo_non_si_ripete(self):
        """Il ritentativo e' solo per la connessione trovata chiusa: un'attesa scaduta non si
        raddoppia (la notifica di Stripe aspetterebbe il doppio). Come con `urlopen`: scaduta
        mentre si manda -> `URLError`, mentre si aspetta la risposta -> l'errore com'e'."""
        import socket
        import urllib.error
        for guasto, atteso in ((socket.timeout("timed out"), urllib.error.URLError),
                               (("risposta", socket.timeout("timed out")), socket.timeout)):
            with self.subTest(guasto=guasto):
                esiti, aperte = self._giro([(self.URL, None)] * 2, guasti={(0, 1): guasto})
                self.assertIsInstance(esiti[1], atteso)
                self.assertEqual(len(aperte), 1)
                self.assertTrue(aperte[0].chiusa)

    def test_una_connessione_appena_aperta_che_cade_non_si_ritenta(self):
        """Una connessione NUOVA che cade non e' «una connessione vecchia chiusa da Stripe»: e'
        la rete giu', e si dice subito, come con `urlopen` (`URLError` col motivo dentro)."""
        import http.client
        import urllib.error
        esiti, aperte = self._giro(
            [(self.URL, None)],
            guasti={(0, 0): http.client.RemoteDisconnected("caduta subito")})
        self.assertIsInstance(esiti[0], urllib.error.URLError)
        self.assertIsInstance(esiti[0].reason, http.client.RemoteDisconnected)
        self.assertEqual(len(aperte), 1)
        self.assertTrue(aperte[0].chiusa)

    def test_una_risposta_che_chiude_non_rimette_la_connessione_in_riserva(self):
        _esiti, aperte = self._giro([(self.URL, None)] * 2,
                                    risposte=[_RispostaFinta(chiude=True), _RispostaFinta()])
        self.assertEqual(len(aperte), 2)
        self.assertTrue(aperte[0].chiusa)

    def test_una_connessione_ferma_troppo_a_lungo_non_si_riusa(self):
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        adesso = [1000.0]
        with mock.patch("http.client.HTTPSConnection", classe), \
                mock.patch("time.monotonic", lambda: adesso[0]):
            copia.ProviderStripe._fetch_reale(self.URL, None, {})
            adesso[0] += copia._RISERVA_FERMA_S - 1
            copia.ProviderStripe._fetch_reale(self.URL, None, {})
            self.assertEqual(len(aperte), 1, "entro il limite si riusa")
            adesso[0] += copia._RISERVA_FERMA_S + 1
            copia.ProviderStripe._fetch_reale(self.URL, None, {})
        self.assertEqual(len(aperte), 2)
        self.assertTrue(aperte[0].chiusa)
        self.assertLessEqual(copia._RISERVA_FERMA_S, 30,
                             "Stripe chiude da se' le connessioni ferme: si buttano prima")

    def test_venti_fili_insieme_mai_due_sulla_stessa_connessione(self):
        import threading
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        errori = []
        via = threading.Barrier(20)

        def filo():
            try:
                via.wait()
                for _ in range(5):
                    copia.ProviderStripe._fetch_reale(self.URL, None, {})
            except Exception as e:  # noqa: BLE001 - raccolto e guardato sotto
                errori.append(e)
        with mock.patch("http.client.HTTPSConnection", classe):
            fili = [threading.Thread(target=filo) for _ in range(20)]
            for f in fili:
                f.start()
            for f in fili:
                f.join(30)
        self.assertEqual(errori, [])
        self.assertEqual(sum(len(c.richieste) for c in aperte), 100)
        self.assertLessEqual(len(copia._RISERVA_STRIPE), copia._RISERVA_MAX)

    def test_mai_piu_di_RISERVA_MAX_connessioni_insieme_gli_altri_aspettano(self):
        """Esame del carico sul PC dopo la riserva (15/12): fino a 100 domande a Stripe aperte
        insieme, tutte ferme ad APRIRE connessioni. Con il tetto chi arriva dopo aspetta una
        connessione libera (come la riserva «a blocco» di urllib3) invece di aprirne un'altra."""
        import threading
        import time as _t
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        lento = classe.getresponse

        def getresponse_lenta(conn):
            _t.sleep(0.02)
            return lento(conn)
        classe.getresponse = getresponse_lenta
        errori = []
        via = threading.Barrier(copia._RISERVA_MAX + 14)

        def filo():
            try:
                via.wait()
                copia.ProviderStripe._fetch_reale(self.URL, None, {})
            except Exception as e:  # noqa: BLE001 - raccolto e guardato sotto
                errori.append(e)
        with mock.patch("http.client.HTTPSConnection", classe):
            fili = [threading.Thread(target=filo) for _ in range(copia._RISERVA_MAX + 14)]
            for f in fili:
                f.start()
            for f in fili:
                f.join(30)
        self.assertEqual(errori, [])
        self.assertLessEqual(len(aperte), copia._RISERVA_MAX,
                             "piu' connessioni aperte del tetto: sotto carico si torna a "
                             "restare fermi ad aprirle")

    def test_un_rifiuto_4xx_senza_corpo_resta_un_rifiuto_certo(self):
        """`non_partita` si legge fra gli attributi dell'errore e basta: un `HTTPError` senza
        corpo gira le domande sconosciute al file che non ha (Python 3.9: KeyError 'file'), e
        il `try` di `_esito_sconosciuto` lo trasformava in «sconosciuto»."""
        import urllib.error
        from fase101_stripe_connect import ProviderConnect
        rifiuto = urllib.error.HTTPError("https://api.stripe.com/v1/x", 404, "x", {}, None)
        self.assertFalse(_f85._esito_sconosciuto(rifiuto))
        self.assertFalse(_f85._esito_sconosciuto(_f85._non_partita("prova")))
        self.assertTrue(_f85._esito_sconosciuto(urllib.error.URLError("rete giu'")))

        def risponde_404(_url, _headers):
            raise urllib.error.HTTPError("https://api.stripe.com/v1/transfers", 404, "x", {},
                                         None)
        p = ProviderConnect("sk", fetch=lambda *_a: {})
        p._fetch_get = risponde_404
        r = p.bonifico_di("acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertNotIn("non_risponde", r, "un 404 e' Stripe che risponde: %r" % (r,))

    def test_l_attesa_di_un_posto_si_conta_DENTRO_l_attesa_della_domanda(self):
        """Il posto aspettato si toglie dal tempo della domanda: due tentativi di una pagina di
        pagamento stanno nei 30 s di nginx anche col tetto pieno. Se dopo il posto resta meno di
        un secondo, non si parte affatto (e si sa: niente e' partito)."""
        from unittest import mock
        copia = _f85_fresco()
        for aspettato, timeout_atteso in ((9.0, 6.0), (14.5, None)):
            with self.subTest(aspettato=aspettato):
                classe, aperte = _banco_connessioni()
                adesso = [1000.0]

                def prendi(blocking=True, timeout=None, aspettato=aspettato, adesso=adesso):
                    if not blocking:
                        return False                    # tutti i posti presi: si aspetta
                    adesso[0] += aspettato
                    return True
                with mock.patch("http.client.HTTPSConnection", classe), \
                        mock.patch("time.monotonic", lambda adesso=adesso: adesso[0]), \
                        mock.patch.object(copia._RISERVA_POSTI, "acquire", prendi), \
                        mock.patch.object(copia._RISERVA_POSTI, "release") as resa:
                    try:
                        esito = copia.ProviderStripe._fetch_reale(self.URL, None, {})
                    except Exception as e:  # noqa: BLE001 - l'errore e' l'esito da guardare
                        esito = e
                resa.assert_called_once()
                if timeout_atteso is None:
                    self.assertFalse(_f85._esito_sconosciuto(esito), esito)
                    self.assertEqual(aperte, [])
                else:
                    self.assertEqual(esito, {})
                    self.assertEqual(aperte[0].richieste[0][2], timeout_atteso)

    def test_chi_aspetta_un_posto_oltre_l_attesa_ha_un_errore_di_rete(self):
        """Il tetto non deve diventare un'attesa senza fine: oltre l'attesa della domanda si
        smette, con un errore di rete che dice che NIENTE e' partito verso Stripe: per
        `_esito_sconosciuto` e' un esito certo, non un allarme sui soldi."""
        import urllib.error
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        with mock.patch("http.client.HTTPSConnection", classe), \
                mock.patch.object(copia._RISERVA_POSTI, "acquire",
                                  return_value=False) as presa, \
                mock.patch.object(copia._RISERVA_POSTI, "release") as resa:
            with self.assertRaises(urllib.error.URLError) as preso:
                copia.ProviderStripe._fetch_reale(self.URL, None, {})
        self.assertEqual(presa.call_args.kwargs.get("timeout"), 15,
                         "si aspetta un posto quanto la domanda, non per sempre")
        resa.assert_not_called()
        self.assertEqual(aperte, [], "senza posto non si apre niente verso Stripe")
        self.assertFalse(_f85._esito_sconosciuto(preso.exception))
        self.assertFalse(copia._esito_sconosciuto(preso.exception))
        # e il tetto e' davvero `_RISERVA_MAX` posti
        posti = 0
        while copia._RISERVA_POSTI.acquire(blocking=False):
            posti += 1
        self.assertEqual(posti, copia._RISERVA_MAX)

    # carico-4 (15/12, job caselle della CI 49529504633): tre confini che la mutazione trovava
    # senza sorveglianza (fase85 righe 94, 958, 982 a 6c2c7b7). Ognuna vista ROSSA col mutante.
    def test_una_connessione_ferma_ESATTAMENTE_il_limite_non_si_riusa_piu(self):
        """Il limite e' «ferma da `_RISERVA_FERMA_S` secondi o piu'»: al secondo esatto Stripe
        puo' averla gia' chiusa, e si butta (mutante `>=` -> `>`)."""
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        adesso = [1000.0]
        with mock.patch("http.client.HTTPSConnection", classe), \
                mock.patch("time.monotonic", lambda: adesso[0]):
            copia.ProviderStripe._fetch_reale(self.URL, None, {})
            adesso[0] += copia._RISERVA_FERMA_S
            copia.ProviderStripe._fetch_reale(self.URL, None, {})
        self.assertEqual(len(aperte), 2, "ferma da esattamente il limite e riusata")
        self.assertTrue(aperte[0].chiusa)

    def test_con_UN_secondo_esatto_rimasto_dopo_il_posto_si_parte(self):
        """Il confine di «troppo tardi» e' MENO di un secondo: con un secondo esatto la domanda
        parte, con quel secondo come attesa (mutante `< 1` -> `<= 1`)."""
        from unittest import mock
        copia = _f85_fresco()
        classe, aperte = _banco_connessioni()
        adesso = [1000.0]

        def prendi(blocking=True, timeout=None):
            if not blocking:
                return False                            # tutti i posti presi: si aspetta
            adesso[0] += timeout - 1                    # resta un secondo esatto
            return True
        with mock.patch("http.client.HTTPSConnection", classe), \
                mock.patch("time.monotonic", lambda: adesso[0]), \
                mock.patch.object(copia._RISERVA_POSTI, "acquire", prendi), \
                mock.patch.object(copia._RISERVA_POSTI, "release"):
            esito = copia.ProviderStripe._fetch_reale(self.URL, None, {})
        self.assertEqual(esito, {})
        self.assertEqual(aperte[0].richieste, [("GET", "/v1/payment_intents/pi_1", 1.0)])

    def test_una_LETTURA_rifatta_che_cade_di_nuovo_NON_si_rifa_una_terza_volta(self):
        """Il secondo tentativo va su una connessione NUOVA: se cade anche quella e' la rete
        giu', non una connessione vecchia chiusa da Stripe, e l'errore torna a chi chiama.
        Mutante (riga 982): la connessione nuova presa per «riusata» -> terzo tentativo, e
        con la rete giu' tentativi senza fine."""
        import http.client
        esiti, aperte = self._giro(
            [(self.URL, None)] * 2,
            guasti={(0, 1): ("risposta", http.client.RemoteDisconnected("ferma, chiusa")),
                    (1, 0): ("risposta", http.client.RemoteDisconnected("di nuovo"))})
        self.assertEqual(esiti[0], {})
        self.assertIsInstance(esiti[1], http.client.RemoteDisconnected)
        self.assertEqual(len(aperte), 2, "un terzo tentativo su un'altra connessione")
        self.assertTrue(aperte[1].chiusa)


if __name__ == "__main__":
    unittest.main()
