"""Test Fase 101 - Stripe Connect split-all'origine. fetch STUB: nessuna rete.
E le guardie di `TestIBuchiDelGiudice` (2026-09-04): trasferisci, stato_account, link_onboarding,
crea_account, `_intero_pos` e i ripieghi dei params, nate dai 37 mutanti sopravvissuti al giro
col solo test dedicato."""
import calendar
import http.client
import io
import json
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from fase101_stripe_connect import (STRIPE_URL, ProviderConnect, ProviderStripeConnect,
                                    _esito_sconosciuto, _intero_pos, costruisci_params,
                                    crea_provider_stripe_connect)

CHIAVE_FINTA = "sk_test_x"   # nessuna rete: la chiave non arriva mai a Stripe
DATI = {"prezzo_guest_cents": 11200, "commissione_cents": 1500,
        "host_account": "acct_123", "riferimento": "REF1", "valuta": "usd"}


class TestParams(unittest.TestCase):
    def test_destination_e_fee(self):
        p = costruisci_params(11200, 1500, "acct_123", valuta="usd")
        self.assertEqual(p["payment_intent_data[transfer_data][destination]"], "acct_123")
        self.assertEqual(p["payment_intent_data[application_fee_amount]"], "1500")
        self.assertEqual(p["line_items[0][price_data][unit_amount]"], "11200")
        self.assertEqual(p["line_items[0][price_data][currency]"], "usd")

    def test_invalidi(self):
        self.assertIsNone(costruisci_params(0, 100, "acct_1"))
        self.assertIsNone(costruisci_params(1000, 100, ""))         # no host
        self.assertIsNone(costruisci_params(1000, 1000, "acct_1"))  # fee >= lordo
        self.assertIsNone(costruisci_params(1000, -1, "acct_1"))


class TestProvider(unittest.TestCase):
    def test_crea_link_ok(self):
        visti = {}
        p = ProviderStripeConnect("sk_test", fetch=lambda u, b, h:
                                  visti.update(body=b, head=h) or {"url": "https://pay/x"})
        self.assertEqual(p.crea_link(DATI), "https://pay/x")
        self.assertIn(b"acct_123", visti["body"])
        self.assertEqual(visti["head"]["Authorization"], "Bearer sk_test")

    def test_gated_senza_key(self):
        self.assertIsNone(crea_provider_stripe_connect(None))
        self.assertIsNone(ProviderStripeConnect("").crea_link(DATI))

    def test_isolato(self):
        def boom(*a):
            raise RuntimeError("stripe giu")
        self.assertIsNone(ProviderStripeConnect("sk", fetch=boom).crea_link(DATI))

    def test_factory(self):
        self.assertIsNotNone(crea_provider_stripe_connect("sk", fetch=lambda *a: {}))


class TestQuandoStripeRIFIUTA_SiDEVESapereIlPERCHE(unittest.TestCase):
    """⛔ UN FALLIMENTO SUI SOLDI NON PUO' ESSERE UN WARNING SENZA MOTIVO.

    Trovato sul campo il 2026-08-08. Il fondatore preme «Collega Stripe» nel pannello
    host e vede `stripe_non_disponibile`. Nei registri c'era solo:

        WARNING Connect POST https://api.stripe.com/v1/accounts fallita (ISOLATA)

    Stripe invece aveva risposto con una frase chiarissima, nel CORPO della risposta:
    «You must complete your platform profile to use Connect and create live connected
    accounts.» Cioe' ci stava dicendo esattamente cosa fare, e `_post` buttava via il
    corpo con un `except Exception` generico.

    Due difetti in uno, entrambi gia' scritti nelle regole del progetto:
      · REGOLA FERREA 9 -- l'osservabile debole: di un servizio esterno si scrivono
        CODICE e MESSAGGIO, mai il solo «fallita»;
      · e il livello WARNING, che `fase186:263` dichiara di NON leggere -> il Guardiano
        non se ne accorge. E' identico al difetto chiuso il 2026-08-07 su `fase88`:
        «un messaggio che nessuno legge e' un pass scritto piu' lungo».

    Costo misurato del non averlo: QUINDICI MINUTI per ritrovare una frase che era gia'
    li', scritta, dal primo tentativo. Per un host vero il costo e' che se ne va.
    """

    def _fetch_che_rifiuta(self, corpo):
        import io
        import urllib.error

        def f(url, body, headers):
            raise urllib.error.HTTPError(
                url, 400, "Bad Request", {}, io.BytesIO(corpo.encode()))
        return f

    def test_il_MESSAGGIO_di_stripe_finisce_nei_registri(self):
        from fase101_stripe_connect import ProviderConnect
        corpo = ('{"error": {"type": "invalid_request_error", "code": "platform_incomplete",'
                 ' "message": "You must complete your platform profile to use Connect."}}')
        p = ProviderConnect("sk_test_x", fetch=self._fetch_che_rifiuta(corpo))
        with self.assertLogs("core_auto.stripe_connect", level="INFO") as reg:
            self.assertIsNone(p.crea_account("h@x.it"))
        testo = "\n".join(reg.output)
        self.assertIn("complete your platform profile", testo,
                      "il messaggio di Stripe non finisce nei registri: resta «fallita», "
                      "che non dice a nessuno cosa fare. E' la regola ferrea 9 -- "
                      "l'osservabile debole e' un difetto.\nRegistrato: %s" % testo)
        self.assertIn("invalid_request_error", testo,
                      "manca il TIPO dell'errore di Stripe: codice e messaggio si "
                      "scrivono sempre, mai il solo esito")

    def test_e_l_allarme_e_un_ERROR_non_un_warning(self):
        """Il Guardiano legge SOLO gli ERROR (fase186:263, dichiarato).

        Un fallimento che impedisce a un host di essere pagato non puo' finire in un
        livello che nessuno sorveglia: sarebbe un difetto invisibile per costruzione.
        """
        from fase101_stripe_connect import ProviderConnect
        p = ProviderConnect("sk_test_x", fetch=self._fetch_che_rifiuta('{"error": {}}'))
        with self.assertLogs("core_auto.stripe_connect", level="INFO") as reg:
            self.assertIsNone(p.crea_account("h@x.it"))
        livelli = [r.levelname for r in reg.records]
        self.assertIn("ERROR", livelli,
                      "il fallimento e' registrato come %r: il Guardiano legge solo gli "
                      "ERROR, quindi cosi' non lo vede nessuno" % livelli)

    def test_un_ECCEZIONE_OSTILE_non_rompe_l_isolamento(self):
        """⛔ LA MEMORIA DI UN DIFETTO CHE HO INTRODOTTO IO, il 2026-08-08.

        La prima stesura di questa riparazione faceva `getattr(e, "read", None)` FUORI
        dal `try`. Sembra innocuo, ma `getattr` con un valore di ripiego sopprime solo
        `AttributeError`: se l'oggetto dell'eccezione ha un `__getattr__` che solleva
        altro -- e un `HTTPError` con `fp` chiuso solleva `KeyError: 'file'` -- allora
        **la diagnostica esplode mentre sta gestendo un'eccezione**, e l'errore esce da
        `_post`.

        Non e' teoria: l'ha preso `test_stripe_500_sul_transfer_non_solleva`, e a
        cascata la prova che il bonifico da fare a mano resti tracciato. Cioe' un
        guasto di Stripe avrebbe potuto far **perdere la traccia dei soldi dovuti a un
        host** -- proprio per aver aggiunto un messaggio piu' bello nei registri.

        UNA DIAGNOSTICA CHE PUO' SOLLEVARE E' PEGGIO DI NESSUNA DIAGNOSTICA.
        """
        from fase101_stripe_connect import ProviderConnect

        class _EccezioneOstile(Exception):
            def __getattr__(self, nome):
                # ⛔ I DUNDER DEVONO COMPORTARSI NORMALMENTE. La prima stesura sollevava
                #    KeyError per QUALUNQUE attributo, dunder compresi: piu' ostile della
                #    realta'. Su Python 3.11 il modulo `logging` accede a `e.__notes__`
                #    mentre formatta l'eccezione (PEP 678) -> `KeyError: '__notes__'`, e
                #    la prova falliva in CI restando VERDE in locale su 3.9.
                #    Modo di rompersi n.8: ambiente diverso. L'ha preso la CI, non io.
                #    Un `HTTPError` con `fp` chiuso -- il caso VERO che si sta imitando --
                #    esplode su `read`/`code`, non sui dunder.
                if nome.startswith("__"):
                    raise AttributeError(nome)
                raise KeyError(nome)

        def f(url, body, headers):
            raise _EccezioneOstile("stripe strano")

        p = ProviderConnect("sk_test_x", fetch=f)
        with self.assertLogs("core_auto.stripe_connect", level="INFO"):
            esito = p.crea_account("h@x.it")    # NON deve sollevare
        self.assertIsNone(esito,
                          "un'eccezione con __getattr__ ostile ha fatto uscire l'errore "
                          "da _post: l'isolamento e' rotto, e con esso la garanzia che "
                          "un guasto di Stripe non porti via i soldi di nessuno")

    def test_ma_resta_ISOLATO_il_sito_non_cade(self):
        """L'altra direzione, obbligatoria: gridare non deve diventare esplodere.

        Stripe che rifiuta e' un problema di Stripe: deve lasciare una traccia forte e
        restituire None, MAI far cadere la richiesta dell'utente.
        """
        from fase101_stripe_connect import ProviderConnect
        p = ProviderConnect("sk_test_x", fetch=self._fetch_che_rifiuta('{"error": {}}'))
        with self.assertLogs("core_auto.stripe_connect", level="INFO"):
            esito = p.crea_account("h@x.it")
        self.assertIsNone(esito, "deve restituire None, non sollevare")


class PostFinto:
    """Stripe finto per i POST del Connect: risponde per prefisso di URL e registra ogni chiamata
    (url, body, headers). Senza risposta per quell'URL ritorna {}."""

    def __init__(self, risposte=None):
        self.risposte = risposte or {}
        self.chiamate = []
        self.letture = []

    def __call__(self, url, body, headers):
        if body is None and url.startswith(ProviderConnect.TRANSFERS + "?"):
            # la rilettura anti-doppio di `trasferisci` (Pilastro zero): nessun bonifico gia' fatto
            self.letture.append(url)
            return {"object": "list", "data": [], "has_more": False}
        self.chiamate.append((url, body, headers))
        for prefisso, r in self.risposte.items():
            if url.startswith(prefisso):
                return r
        return {}


def _decodifica(body):
    # keep_blank_values: un `transfer_group=` vuoto e' un valore, non un'assenza
    return dict(urllib.parse.parse_qsl(body.decode(), keep_blank_values=True))


class TestIBuchiDelGiudice(unittest.TestCase):
    """Guardie nate dai 37 mutanti SOPRAVVISSUTI al giro del Giudice del 2026-09-04 col solo test
    dedicato (50 punti: 13 uccisi). Il dedicato copriva bene il registro degli errori e quasi
    niente di `trasferisci` (il bonifico all'host), `stato_account`, `link_onboarding`,
    `crea_account` e dei ripieghi dei params. Ogni guardia porta nel nome le righe dei mutanti,
    e' stata vista ROSSA contro di loro prima che verde (D20) e difende un contratto scritto nel
    modulo. Nessun mutante e' stato dichiarato equivalente (B6)."""

    def test_riga23_36_intero_positivo_stretto_e_commissione_zero_ammessa(self):
        # 23: `_intero_pos` vuole un int vero, non bool, > 0. Col mutante (and -> or) una stringa fa
        # esplodere il confronto e un float o un bool passano; col `>=` passa lo zero.
        for v, atteso in ((1, True), (11200, True), (0, False), (-1, False), (True, False),
                          (False, False), (2.5, False), ("100", False), (None, False)):
            with self.subTest(v=v):
                self.assertIs(_intero_pos(v), atteso)
        for prezzo in (0, True, 2.5, "100", None):
            with self.subTest(prezzo=prezzo):
                self.assertIsNone(costruisci_params(prezzo, 0, "acct_1"))
        # 36: commissione ZERO e' lecita (fee < 0 -> None, fee >= lordo -> None: lo zero sta in mezzo)
        p = costruisci_params(1000, 0, "acct_1")
        self.assertIsNotNone(p)
        self.assertEqual(p["payment_intent_data[application_fee_amount]"], "0")

    def test_riga40_48_i_params_portano_le_URL_date_il_nome_e_il_riferimento(self):
        p = costruisci_params(11200, 1500, "acct_123", riferimento="REF1",
                              success_url="https://ok/g", cancel_url="https://ko/a")
        self.assertEqual(p["success_url"], "https://ok/g")                                      # 40
        self.assertEqual(p["cancel_url"], "https://ko/a")                                       # 41
        self.assertEqual(p["line_items[0][price_data][product_data][name]"], "BookinVIP REF1")  # 43
        self.assertEqual(p["client_reference_id"], "REF1")                                     # 48
        q = costruisci_params(11200, 1500, "acct_123")
        self.assertEqual(q["success_url"], "https://bookinvip.com/grazie.html")
        self.assertEqual(q["cancel_url"], "https://bookinvip.com/annullato.html")
        self.assertEqual(q["line_items[0][price_data][product_data][name]"], "BookinVIP ")
        self.assertEqual(q["client_reference_id"], "")

    def test_riga62_68_84_il_provider_split_usa_la_sua_valuta_tace_senza_chiave_e_logga_l_eccezione(self):
        spy = PostFinto({STRIPE_URL: {"url": "https://pay/x"}})
        dati = dict(DATI)
        del dati["valuta"]
        self.assertEqual(ProviderStripeConnect("sk", valuta="usd", fetch=spy).crea_link(dati),
                         "https://pay/x")
        self.assertEqual(_decodifica(spy.chiamate[0][1])["line_items[0][price_data][currency]"], "usd")  # 62
        spy2 = PostFinto({STRIPE_URL: {"url": "https://pay/x"}})
        self.assertIsNone(ProviderStripeConnect("", fetch=spy2).crea_link(DATI))                # 68
        self.assertEqual(spy2.chiamate, [], "senza chiave non si parla con Stripe")

        def boom(*a):
            raise RuntimeError("stripe giu")

        with self.assertLogs("core_auto.stripe_connect", level="WARNING") as reg:               # 84
            self.assertIsNone(ProviderStripeConnect("sk", fetch=boom).crea_link(DATI))
        rec = reg.records[-1]
        self.assertIsInstance(rec.exc_info, tuple, "exc_info=%r (False non e' un traceback)" % (rec.exc_info,))
        self.assertIsInstance(rec.exc_info[1], RuntimeError)

    def test_riga177_178_il_registro_porta_anche_il_CODICE_di_Stripe_e_il_traceback(self):
        import io
        import urllib.error
        corpo = ('{"error": {"type": "invalid_request_error", "code": "platform_incomplete",'
                 ' "message": "You must complete your platform profile."}}')

        def f(url, body, headers):
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(corpo.encode()))

        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            self.assertIsNone(ProviderConnect("sk_test_x", fetch=f).crea_account("h@x.it"))
        self.assertIn("platform_incomplete", "\n".join(reg.output))                             # 177: il codice
        rec = reg.records[-1]
        self.assertIsInstance(rec.exc_info, tuple, "exc_info=%r (False non e' un traceback)" % (rec.exc_info,))  # 178
        self.assertIsInstance(rec.exc_info[1], urllib.error.HTTPError)

    def test_riga186_l_email_va_a_Stripe_solo_se_e_una_stringa_con_la_chiocciola(self):
        for email, attesa in (("h@x.it", "h@x.it"), ("senza", None), ("", None), (None, None), (123, None)):
            with self.subTest(email=email):
                spy = PostFinto({ProviderConnect.ACCOUNTS: {"id": "acct_9"}})
                self.assertEqual(ProviderConnect("sk", fetch=spy).crea_account(email), "acct_9")
                self.assertEqual(_decodifica(spy.chiamate[0][1]).get("email"), attesa)

    def test_riga195_202_link_onboarding_esige_chiave_e_account_e_accetta_solo_URL_http(self):
        risposta = {ProviderConnect.LINKS: {"url": "https://connect.stripe.com/setup/x"}}
        spy = PostFinto(risposta)
        self.assertEqual(ProviderConnect("sk", fetch=spy).link_onboarding("acct_1", "https://ok/r", "https://ok/f"),
                         "https://connect.stripe.com/setup/x")
        d = _decodifica(spy.chiamate[0][1])
        self.assertEqual((d["account"], d["type"]), ("acct_1", "account_onboarding"))
        self.assertEqual(d["return_url"], "https://ok/r")                                       # 199
        self.assertEqual(d["refresh_url"], "https://ok/f")                                      # 200
        spy2 = PostFinto(risposta)
        ProviderConnect("sk", fetch=spy2).link_onboarding("acct_1", "https://ok/r")
        self.assertEqual(_decodifica(spy2.chiamate[0][1])["refresh_url"], "https://ok/r")       # 200: ripiega sul return
        spy3 = PostFinto(risposta)
        ProviderConnect("sk", fetch=spy3).link_onboarding("acct_1", "")
        d3 = _decodifica(spy3.chiamate[0][1])
        self.assertEqual((d3["return_url"], d3["refresh_url"]), ("https://bookinvip.com/host.html",) * 2)
        for chiave, account in (("", "acct_1"), ("sk", ""), ("sk", None), ("sk", 123), ("sk", b"acct_1")):  # 195
            with self.subTest(chiave=chiave, account=account):
                spy4 = PostFinto(risposta)
                self.assertIsNone(ProviderConnect(chiave, fetch=spy4).link_onboarding(account, "https://ok/r"))
                self.assertEqual(spy4.chiamate, [])
        for url in ("javascript:alert(1)", "", None, 123):                                        # 202
            with self.subTest(url=url):
                p = ProviderConnect("sk", fetch=PostFinto({ProviderConnect.LINKS: {"url": url}}))
                self.assertIsNone(p.link_onboarding("acct_1", "https://ok/r"))

    def test_riga206_217_stato_account_dice_pronto_solo_con_payouts_enabled_e_mai_True_per_sbaglio(self):
        visti = []

        def get_ok(url, headers):
            visti.append((url, headers))
            return {"payouts_enabled": True, "details_submitted": True}

        p = ProviderConnect("sk", fetch_get=get_ok)                                               # 122
        self.assertEqual(p.stato_account("acct_1"), {"pronto": True, "dettagli_inviati": True})
        self.assertEqual(visti[0], (ProviderConnect.ACCOUNTS + "/acct_1", {"Authorization": "Bearer sk"}))
        p_no = ProviderConnect("sk", fetch_get=lambda u, h: {"payouts_enabled": False, "details_submitted": True})
        self.assertEqual(p_no.stato_account("acct_1"), {"pronto": False, "dettagli_inviati": True})
        for chiave, account in (("", "acct_1"), ("sk", ""), ("sk", None), ("sk", 123), ("sk", b"acct_1")):  # 206, 207
            with self.subTest(chiave=chiave, account=account):
                chiamate = []
                # `chiamate=chiamate`: la lambda LEGA la lista di questo giro (ruff B023: una chiusura
                # in un ciclo prenderebbe per riferimento la variabile dell'ultimo giro)
                p2 = ProviderConnect(chiave, fetch_get=lambda u, h, chiamate=chiamate:
                                     chiamate.append(u) or {"payouts_enabled": True})
                self.assertEqual(p2.stato_account(account), {"pronto": False})
                self.assertEqual(chiamate, [])
        for r in ("str", None, [], 42):                                                            # 212
            with self.subTest(r=r):
                self.assertEqual(ProviderConnect("sk", fetch_get=lambda u, h, r=r: r).stato_account("acct_1"),
                                 {"pronto": False})

        def boom(url, headers):
            raise RuntimeError("stripe giu")

        with self.assertLogs("core_auto.stripe_connect", level="WARNING") as reg:                 # 216, 217
            self.assertEqual(ProviderConnect("sk", fetch_get=boom).stato_account("acct_1"), {"pronto": False})
        rec = reg.records[-1]
        self.assertIsInstance(rec.exc_info, tuple, "exc_info=%r (False non e' un traceback)" % (rec.exc_info,))
        self.assertIsInstance(rec.exc_info[1], RuntimeError)

    def test_riga230_243_trasferisci_bonifica_solo_a_un_acct_con_importo_intero_positivo_e_chiave_idempotente(self):
        spy = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_1"}})
        self.assertEqual(ProviderConnect("sk", fetch=spy).trasferisci("acct_1", 8700, "USD", "R1"), "tr_1")
        url, body, headers = spy.chiamate[0]
        d = _decodifica(body)
        self.assertEqual(url, ProviderConnect.TRANSFERS)
        self.assertEqual((d["amount"], d["destination"]), ("8700", "acct_1"))
        self.assertEqual(d["currency"], "usd")                                                  # 237
        self.assertEqual(d["transfer_group"], "R1")                                              # 239
        self.assertEqual(d["metadata[riferimento]"], "R1")                                       # 240
        self.assertRegex(headers["Idempotency-Key"], r"^transfer_R1_\d{8}$")                     # 241
        spy2 = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_2"}})
        ProviderConnect("sk", fetch=spy2).trasferisci("acct_1", 100, "", "")
        d2 = _decodifica(spy2.chiamate[0][1])
        self.assertEqual((d2["currency"], d2["transfer_group"], d2["metadata[riferimento]"]), ("eur", "", ""))
        self.assertEqual(spy2.chiamate[0][2]["Idempotency-Key"], "transfer_acct_1")             # 241: senza riferimento, l'account
        for chiave, account, importo in (("", "acct_1", 100), ("sk", "cus_1", 100), ("sk", None, 100),   # 230
                                         ("sk", 123, 100), ("sk", "acct_1", 0), ("sk", "acct_1", -5),   # 232, 233
                                         ("sk", "acct_1", True), ("sk", "acct_1", 2.5),
                                         ("sk", "acct_1", "100"), ("sk", "acct_1", None)):
            with self.subTest(chiave=chiave, account=account, importo=importo):
                spy3 = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_mai"}})
                self.assertIsNone(ProviderConnect(chiave, fetch=spy3).trasferisci(account, importo, "eur", "R"))
                self.assertEqual(spy3.chiamate, [], "un bonifico rifiutato non deve toccare Stripe")
        for risposta in ({"id": "xx_1"}, {"id": None}, {}, None, "str"):                          # 243
            with self.subTest(risposta=risposta):
                spy4 = PostFinto({ProviderConnect.TRANSFERS: risposta})
                p = ProviderConnect("sk", fetch=spy4)
                # PILASTRO ZERO (19/10): una risposta che non e' un bonifico non dice se e' partito.
                # Non e' un rifiuto (None, «a mano»): e' ESITO SCONOSCIUTO, dopo aver riletto Stripe.
                self.assertEqual(p.trasferisci("acct_1", 100, "eur", "R"), "")
                self.assertEqual(len(spy4.letture), 2, "una lettura prima e una dopo il POST")


class TestIlRegistroDeiBonificiScriveEuroENonCentesimi(unittest.TestCase):
    """r2 (23/10/2026), stessa malattia di r1: due righe d'errore del Connect stampavano i
    CENTESIMI accanto alla parola della valuta («... 8700 eur») -- chi legge crede 8700 euro.
    Ora l'importo si scrive nella sua valuta, coi decimali veri (fase99: JPY 0, BHD 3)."""

    def test_l_esito_sconosciuto_scrive_l_importo_nella_valuta(self):
        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            p = ProviderConnect("sk", fetch=PostFinto({ProviderConnect.TRANSFERS: {}}))
            self.assertEqual(p.trasferisci("acct_1", 8700, "eur", "R"), "")
        riga = [r for r in reg.output if "ESITO SCONOSCIUTO" in r]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("(riferimento 'R', 87.00 EUR)", riga[0])

    def test_un_bonifico_su_stripe_che_non_torna_scrive_l_atteso_nella_valuta(self):
        class LetturaDiversa(PostFinto):
            def __call__(self, url, body, headers):
                if body is None and url.startswith(ProviderConnect.TRANSFERS + "?"):
                    self.letture.append(url)
                    return {"object": "list", "has_more": False, "data": [{
                        "id": "tr_vecchio", "amount": 50, "currency": "eur", "reversed": False,
                        "amount_reversed": 0, "metadata": {"riferimento": "R"}}]}
                return super().__call__(url, body, headers)
        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            p = ProviderConnect("sk", fetch=LetturaDiversa())
            self.assertEqual(p.trasferisci("acct_1", 8700, "eur", "R"), "")
        riga = [r for r in reg.output if "non torna" in r]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("atteso 87.00 EUR)", riga[0])

    def test_lo_yen_non_ha_decimali_nel_registro(self):
        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            p = ProviderConnect("sk", fetch=PostFinto({ProviderConnect.TRANSFERS: {}}))
            self.assertEqual(p.trasferisci("acct_1", 8700, "jpy", "R"), "")
        riga = [r for r in reg.output if "ESITO SCONOSCIUTO" in r]
        self.assertIn("(riferimento 'R', 8700 JPY)", riga[0])

    def test_r2bis_il_dinaro_ha_tre_decimali_nel_registro(self):
        # GML compito 19 (e): «esponente 0 niente divisione, altrimenti /100» passava tutte le
        # prove; per un host in dinari (KWD, BHD) la riga d'errore scriveva 87.00 invece di 8.700.
        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            p = ProviderConnect("sk", fetch=PostFinto({ProviderConnect.TRANSFERS: {}}))
            self.assertEqual(p.trasferisci("acct_1", 8700, "kwd", "R"), "")
        riga = [r for r in reg.output if "ESITO SCONOSCIUTO" in r]
        self.assertIn("(riferimento 'R', 8.700 KWD)", riga[0])

    def test_una_valuta_illeggibile_non_fa_saltare_la_riga_d_errore(self):
        # La riga d'errore sta sul percorso dei soldi: se sollevasse, il chiamante non
        # riceverebbe «esito sconosciuto» ("") e potrebbe pagare una seconda volta.
        with self.assertLogs("core_auto.stripe_connect", level="ERROR") as reg:
            p = ProviderConnect("sk", fetch=PostFinto({ProviderConnect.TRANSFERS: {}}))
            self.assertEqual(p.trasferisci("acct_1", 8700, "eu", "R"), "")
        riga = [r for r in reg.output if "ESITO SCONOSCIUTO" in r]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("8700 unita' minori di 'eu'", riga[0])


class TestCollegaStripe_IlContoDellHostNasceComeLoAccettaStripe(unittest.TestCase):
    """Busta 1, 2026-10-04. Il fondatore ha scelto «Dashboard Express» e la piattaforma responsabile
    delle perdite (conferma data il 4/10): con gli addebiti indiretti e' l'unica strada che Stripe
    raccomanda («If you use indirect charges, assign negative balance responsibility to your
    platform», docs.stripe.com/connect/risk-management). Misurato su Stripe di prova il 4/10 alle
    16:34: `type=custom` -> 400; i parametri `controller` qui sotto -> 200 e link 200. Senza
    `capabilities[transfers]` il conto nasce con `capabilities={}`: l'host compila il modulo e poi
    non puo' ricevere nessun bonifico. Un conto Standard (`type=standard`, dashboard completa) non
    e' ammesso con la piattaforma responsabile."""

    def test_crea_account_chiede_Express_con_la_piattaforma_responsabile_e_i_bonifici_senza_type(self):
        spy = PostFinto({ProviderConnect.ACCOUNTS: {"id": "acct_9"}})
        self.assertEqual(ProviderConnect("sk", fetch=spy).crea_account("h@x.it"), "acct_9")
        url, body, _ = spy.chiamate[0]
        self.assertEqual(url, ProviderConnect.ACCOUNTS)
        self.assertEqual(_decodifica(body), {
            "controller[stripe_dashboard][type]": "express",
            "controller[fees][payer]": "application",
            "controller[losses][payments]": "application",
            "capabilities[transfers][requested]": "true",
            "email": "h@x.it"})


class TestIlBonificoSiLegaAlPagamentoDellOspite(unittest.TestCase):
    """COMPITO 41 (busta 4 di GML, 4/10). Senza legame il bonifico all'host esce dal saldo
    DISPONIBILE della piattaforma: il 4/10 era -0,27 EUR, e i soldi appena incassati ci entrano
    solo dopo giorni, quindi il bonifico fallisce e Stripe non lo ritenta. Con l'ADDEBITO
    dell'ospite come `source_transaction` Stripe lo accetta lo stesso e lo esegue quando quei
    soldi diventano disponibili (docs.stripe.com/connect/separate-charges-and-transfers,
    «Transfer availability», letto l'11/10/2026). L'esempio ufficiale col legame NON manda
    `transfer_group` («Stripe automatically creates a transfer_group for you»): mandarli insieme
    non e' documentato, quindi col legame il gruppo lo fa Stripe e il riferimento resta nei
    metadata. Si manda solo un id d'addebito (`ch_...`, o `py_...` per i metodi non a carta)."""

    def test_con_l_addebito_il_bonifico_porta_source_transaction(self):
        for addebito in ("ch_3Abc", "py_9"):
            with self.subTest(addebito=addebito):
                spy = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_1"}})
                self.assertEqual(ProviderConnect("sk", fetch=spy).trasferisci(
                    "acct_1", 8700, "EUR", "R1", source_transaction=addebito), "tr_1")
                url, body, headers = spy.chiamate[0]
                self.assertEqual(url, ProviderConnect.TRANSFERS)
                self.assertEqual(_decodifica(body), {
                    "amount": "8700", "currency": "eur", "destination": "acct_1",
                    "source_transaction": addebito, "metadata[riferimento]": "R1"})
                self.assertRegex(headers["Idempotency-Key"], r"^transfer_R1_\d{8}$")

    def test_senza_un_addebito_vero_il_bonifico_e_quello_di_prima(self):
        for addebito in ("", None, "pi_1", "cs_1", "re_1", "tr_1", 123, b"ch_1", ["ch_1"]):
            with self.subTest(addebito=addebito):
                spy = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_1"}})
                self.assertEqual(ProviderConnect("sk", fetch=spy).trasferisci(
                    "acct_1", 100, "eur", "R", source_transaction=addebito), "tr_1")
                d = _decodifica(spy.chiamate[0][1])
                self.assertNotIn("source_transaction", d, "un legame con cio' che non e' un "
                                                          "addebito: %r" % (d,))
                self.assertEqual(d.get("transfer_group"), "R")
        spy = PostFinto({ProviderConnect.TRANSFERS: {"id": "tr_1"}})
        ProviderConnect("sk", fetch=spy).trasferisci("acct_1", 100, "eur", "R")
        self.assertEqual(_decodifica(spy.chiamate[0][1]), {
            "amount": "100", "currency": "eur", "destination": "acct_1", "transfer_group": "R",
            "metadata[riferimento]": "R"})


_LISTA = object()


def _bonifico(tid, acct="acct_1", importo=100, rif="R", valuta="eur", **altro):
    """Un bonifico come lo elenca Stripe (docs.stripe.com/api/transfers/list, 19/10/2026)."""
    t = {"id": tid, "object": "transfer", "amount": importo, "currency": valuta,
         "destination": acct, "metadata": {"riferimento": rif}, "reversed": False,
         "amount_reversed": 0}
    t.update(altro)
    return t


class _StripeLista:
    """Stripe finto coi bonifici GIA' fatti (`esistenti`, il piu' nuovo per primo) e la lista
    come la da' l'API vera: filtro `destination`, pagine da `limit`, `has_more`,
    `starting_after`. `post` e' la risposta del POST (o l'eccezione da sollevare); `esegue` = il
    POST crea davvero il bonifico anche quando poi solleva; `lettura` = cosa risponde (o solleva)
    OGNI lettura, al posto della lista."""

    def __init__(self, esistenti=(), post=None, esegue=False, lettura=_LISTA):
        self.esistenti = [dict(t) for t in esistenti]
        self.risposta_post = {"id": "tr_nuovo"} if post is None else post
        self.esegue = esegue
        self.lettura = lettura
        self.letture = []
        self.post = []

    def __call__(self, url, body, headers):
        if body is None:
            self.letture.append(url)
            if isinstance(self.lettura, BaseException):
                raise self.lettura
            if self.lettura is not _LISTA:
                return self.lettura
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            tutti = [t for t in self.esistenti if t.get("destination") == q.get("destination")]
            da = [t["id"] for t in tutti].index(q["starting_after"]) + 1 \
                if "starting_after" in q else 0
            pagina = tutti[da:da + int(q.get("limit", "10"))]
            return {"object": "list", "data": pagina, "has_more": da + len(pagina) < len(tutti)}
        campi = _decodifica(body)
        self.post.append(campi)
        if self.esegue:
            self.esistenti.insert(0, _bonifico("tr_eseguito", campi["destination"],
                                               int(campi["amount"]),
                                               campi["metadata[riferimento]"], campi["currency"]))
        if isinstance(self.risposta_post, BaseException):
            raise self.risposta_post
        return self.risposta_post


def _http(codice, corpo=b"{}"):
    return urllib.error.HTTPError(ProviderConnect.TRANSFERS, codice, "x", {}, io.BytesIO(corpo))


class _StripeCheRicorda:
    """Come Stripe: un rifiuto gia' dato su una chiave si ripete identico, anche se nel frattempo
    i soldi sono arrivati (docs.stripe.com/api/idempotent_requests, letta il 9/11/2026)."""

    def __init__(self):
        self.soldi = False
        self.chiavi = []
        self.salvate = set()

    def __call__(self, url, body, headers):
        if body is None:
            return {"object": "list", "data": [], "has_more": False}
        chiave = headers["Idempotency-Key"]
        self.chiavi.append(chiave)
        if chiave in self.salvate or not self.soldi:
            self.salvate.add(chiave)
            raise _http(400, b'{"error": {"code": "balance_insufficient", "message": "no"}}')
        return {"id": "tr_nuovo"}


class TestST4_UnRifiutoVecchioNonFermaIlBonificoPerSempre(unittest.TestCase):
    """ST4 (campagna soldi 8/11). La chiave fissa `transfer_<rif>` faceva ripetere a Stripe il
    vecchio rifiuto. Misurato il 9/11 sul bonifico da 0,11: 16 cent disponibili e rifiutato lo
    stesso, cinque giorni dopo l'arrivo dei soldi. Causa da confermare al primo giro vero."""

    GIORNO = calendar.timegm((2026, 11, 9, 12, 0, 0))
    UN_GIORNO = 86400

    def _trasferisci(self, stripe, ora):
        with mock.patch("time.time", return_value=ora):
            return ProviderConnect("sk_x", fetch=stripe).trasferisci("acct_1", 11, "eur", "R")

    def test_soldi_arrivati_il_giorno_dopo_il_bonifico_parte(self):
        stripe = _StripeCheRicorda()
        self.assertIsNone(self._trasferisci(stripe, self.GIORNO))
        stripe.soldi = True
        self.assertEqual(self._trasferisci(stripe, self.GIORNO + self.UN_GIORNO), "tr_nuovo")
        self.assertEqual(stripe.chiavi, ["transfer_R_20261109", "transfer_R_20261110"])

    def test_nello_stesso_giorno_la_chiave_non_cambia(self):
        stripe = _StripeCheRicorda()
        self._trasferisci(stripe, self.GIORNO)
        self._trasferisci(stripe, self.GIORNO + 3600)
        self.assertEqual(stripe.chiavi, ["transfer_R_20261109"] * 2)

    def test_senza_riferimento_la_chiave_resta_fissa(self):
        """Senza riferimento non si puo' rileggere Stripe: una chiave nuova rischierebbe il doppio."""
        stripe = _StripeCheRicorda()
        ProviderConnect("sk_x", fetch=stripe).trasferisci("acct_1", 11, "eur", "")
        self.assertEqual(stripe.chiavi, ["transfer_acct_1"])

    def test_il_giorno_dopo_un_bonifico_gia_partito_non_si_rifa(self):
        """La chiave cambia, ma prima si rilegge Stripe: un timeout non diventa un doppio."""
        stripe = _StripeLista(post=TimeoutError("t"), esegue=True)
        ore = (self.GIORNO, self.GIORNO + self.UN_GIORNO)
        with mock.patch("time.time", return_value=ore[0]):
            ProviderConnect("sk_x", fetch=stripe).trasferisci("acct_1", 100, "eur", "R")
        with mock.patch("time.time", return_value=ore[1]):
            esito = ProviderConnect("sk_x", fetch=stripe).trasferisci("acct_1", 100, "eur", "R")
        self.assertEqual(esito, "tr_eseguito")
        self.assertEqual(len(stripe.post), 1)


class TestPilastroZero_IlBonificoAllHostNonSiPagaDueVolte(unittest.TestCase):
    """PILASTRO ZERO (ricerca del fondatore 19/10, voce 19; «autorizzato» lo stesso giorno). Una
    risposta di Stripe che non arriva non dice se il bonifico e' partito, e la chiave anti-doppio
    Stripe la ricorda 24 ore (docs.stripe.com/error-low-level, letta il 19/10/2026). Le prove
    gemelle di `test_movimenti_giornale.TestAgganciMoneyPath.test_PILASTRO_ZERO_*` (dal timeout
    fino al giornale), qui ramo per ramo (D19)."""

    def test_solo_un_4xx_diverso_da_409_e_un_rifiuto_certo(self):
        class Ostile(Exception):
            def __getattr__(self, nome):
                raise KeyError(nome)

        class CodiceBool(Exception):
            code = True

        class CodiceTesto(Exception):
            code = "400"

        for exc, sconosciuto in ((_http(400), False), (_http(402), False), (_http(404), False),
                                 (_http(429), False), (_http(499), False), (_http(399), True),
                                 (_http(409), True), (_http(500), True), (_http(503), True),
                                 (TimeoutError("timed out"), True),
                                 (urllib.error.URLError("timed out"), True),
                                 (http.client.RemoteDisconnected("closed"), True),
                                 (json.JSONDecodeError("x", "", 0), True), (Ostile(), True),
                                 (CodiceBool(), True), (CodiceTesto(), True)):
            with self.subTest(exc=exc.__class__.__name__, codice=getattr(exc, "code", None)
                              if not isinstance(exc, Ostile) else "ostile"):
                self.assertIs(_esito_sconosciuto(exc), sconosciuto)

    def test_trasferisci_tre_risposte_e_mai_un_secondo_bonifico(self):
        rifiuto = _http(400, b'{"error": {"code": "balance_insufficient", "message": "no"}}')
        casi = (
            ("gia' fatto e giusto: si ritrova", _StripeLista([_bonifico("tr_v")]), "tr_v", 0),
            ("nessuno: si fa", _StripeLista(), "tr_nuovo", 1),
            ("di un altro riferimento", _StripeLista([_bonifico("tr_x", rif="R2")]), "tr_nuovo", 1),
            ("gia' fatto, altro importo", _StripeLista([_bonifico("tr_v", importo=99)]), "", 0),
            ("gia' fatto, importo non intero", _StripeLista([_bonifico("tr_v", importo=100.0)]),
             "", 0),
            ("gia' fatto, altra valuta", _StripeLista([_bonifico("tr_v", valuta="usd")]), "", 0),
            ("gia' fatto e stornato", _StripeLista([_bonifico("tr_v", reversed=True)]), "", 0),
            ("stornato in parte", _StripeLista([_bonifico("tr_v", amount_reversed=1)]), "", 0),
            ("storno non detto", _StripeLista([_bonifico("tr_v", reversed=None)]), "", 0),
            ("storno falso-zero", _StripeLista([_bonifico("tr_v", reversed=0)]), "", 0),
            ("storno booleano", _StripeLista([_bonifico("tr_v", amount_reversed=False)]), "", 0),
            ("lettura che non risponde", _StripeLista(lettura=TimeoutError("t")), "", 0),
            ("rifiuto 4xx: a mano", _StripeLista(post=rifiuto), None, 1),
            ("rifiuto nel corpo", _StripeLista(post={"error": {"message": "no"}}), None, 1),
            ("409, la chiave e' in corso", _StripeLista(post=_http(409)), "", 1),
            ("500 eseguito: si ritrova", _StripeLista(post=_http(500), esegue=True),
             "tr_eseguito", 1),
            ("500 non eseguito", _StripeLista(post=_http(500)), "", 1),
            ("timeout eseguito: si ritrova", _StripeLista(post=TimeoutError("t"), esegue=True),
             "tr_eseguito", 1),
        )
        for nome, stripe, atteso, post in casi:
            with self.subTest(nome):
                self.assertEqual(ProviderConnect("sk", fetch=stripe).trasferisci(
                    "acct_1", 100, "EUR", "R"), atteso)
                self.assertEqual(len(stripe.post), post, "POST a Stripe")

    def test_senza_riferimento_un_esito_sconosciuto_resta_sconosciuto(self):
        stripe = _StripeLista(post=_http(500), esegue=True)
        self.assertEqual(ProviderConnect("sk", fetch=stripe).trasferisci("acct_1", 100, "eur", ""),
                         "")

    def test_PR5_il_bonifico_si_cerca_dal_giorno_della_prenotazione(self):
        """Campagna 8/11: oltre 1000 bonifici a un host la ricerca dall'inizio dice «non so» per
        sempre, e i soldi restano fermi. Un bonifico non e' piu' vecchio della sua prenotazione."""
        s = _StripeLista()
        p = ProviderConnect("sk", fetch=s)
        p.da_quando = lambda rif: 1700000000 if rif == "R" else 0
        self.assertEqual(p.bonifico_di("acct_1", "R"), {"ok": True, "bonifico": None})
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(s.letture[0]).query))
        self.assertEqual(q.get("created[gte]"), "1700000000")
        for nome, da_quando in (("data assente", lambda rif: 0),
                                ("lettura esplosa", lambda rif: 1 // 0)):
            with self.subTest(nome):
                s = _StripeLista()
                p = ProviderConnect("sk", fetch=s)
                p.da_quando = da_quando
                self.assertTrue(p.bonifico_di("acct_1", "R")["ok"])
                self.assertNotIn("created", s.letture[0], "senza data si cerca dall'inizio")

    def test_PR5_il_sistema_cabla_la_data_della_prenotazione(self):
        import tempfile

        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        d = tempfile.mkdtemp()
        sis = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=b"S" * 32,
                                         db_pendenti=d + "/p.db", stripe_secret_key=CHIAVE_FINTA))
        self.assertTrue(sis.pagamenti_pendenti.registra(
            "R-PR5", alloggio_id="casa", check_in="2027-01-01", check_out="2027-01-03"))
        creato = sis.pagamenti_pendenti.info("R-PR5")["creato_ts"]
        self.assertEqual(sis.connect.da_quando("R-PR5"), creato - 86400)

    def test_bonifico_di_chiede_il_conto_giusto_e_dice_non_so_quando_non_e_sicuro(self):
        for chiave, acct, rif in (("", "acct_1", "R"), ("sk", "cus_1", "R"), ("sk", None, "R"),
                                  ("sk", "acct_1", ""), ("sk", "acct_1", None)):
            with self.subTest(chiave=chiave, acct=acct, rif=rif):
                s = _StripeLista()
                self.assertEqual(ProviderConnect(chiave, fetch=s).bonifico_di(acct, rif),
                                 {"ok": False, "motivo": "argomenti_non_validi"})
                self.assertEqual(s.letture, [])
        s = _StripeLista()
        self.assertEqual(ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R"),
                         {"ok": True, "bonifico": None})
        u = urllib.parse.urlsplit(s.letture[0])
        self.assertEqual("%s://%s%s" % (u.scheme, u.netloc, u.path), ProviderConnect.TRANSFERS)
        self.assertEqual(dict(urllib.parse.parse_qsl(u.query)),
                         {"destination": "acct_1", "limit": "100"})
        # trovato alla terza pagina, sfogliando con `starting_after`
        altri = [_bonifico("tr_%03d" % i, rif="X%d" % i) for i in range(230)]
        s = _StripeLista(altri[:215] + [_bonifico("tr_mio", importo=7)] + altri[215:])
        self.assertEqual(ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R"),
                         {"ok": True, "bonifico": {"id": "tr_mio", "importo_cents": 7,
                                                   "valuta": "eur", "stornato": False,
                                                   "stornato_tutto": False}})
        self.assertEqual(len(s.letture), 3)
        self.assertIn("starting_after=tr_099", s.letture[1])
        # oltre PAGINE_MASSIME si ferma, e non sa
        s = _StripeLista([_bonifico("tr_%04d" % i, rif="X")
                          for i in range(100 * ProviderConnect.PAGINE_MASSIME + 1)])
        r = ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R")
        self.assertEqual((r["ok"], len(s.letture)), (False, ProviderConnect.PAGINE_MASSIME))
        self.assertIn("pagine", r["motivo"])
        # due bonifici per lo stesso riferimento: il doppio c'e' gia', non si aggiunge il terzo
        r = ProviderConnect("sk", fetch=_StripeLista([_bonifico("tr_a"), _bonifico("tr_b")])
                            ).bonifico_di("acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertIn("tr_a, tr_b", r["motivo"])
        # metadati che non sono un dizionario: non sono lui
        s = _StripeLista([_bonifico("tr_x", metadata=None), _bonifico("tr_y", metadata="R")])
        self.assertEqual(ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R"),
                         {"ok": True, "bonifico": None})
        # `has_more` che non e' True: ci si ferma; True senza bonifici: non so
        self.assertEqual(ProviderConnect("sk", fetch=_StripeLista(
            lettura={"data": [], "has_more": "si"})).bonifico_di("acct_1", "R"),
            {"ok": True, "bonifico": None})
        self.assertFalse(ProviderConnect("sk", fetch=_StripeLista(
            lettura={"data": [], "has_more": True})).bonifico_di("acct_1", "R")["ok"])
        for risposta in (None, "str", [], {}, {"data": None}, {"data": "x"}, {"data": [None]},
                         {"data": [{"id": "xx_1"}]}, {"data": [{"id": None}]}):
            with self.subTest(risposta=risposta):
                r = ProviderConnect("sk", fetch=_StripeLista(lettura=risposta)).bonifico_di(
                    "acct_1", "R")
                self.assertFalse(r["ok"])
                self.assertIn("risposta_inattesa", r["motivo"])
        r = ProviderConnect("sk", fetch=_StripeLista(lettura=_http(
            500, b'{"error": {"code": "api_error", "message": "boom"}}'))).bonifico_di(
            "acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertIn("codice: api_error", r["motivo"])

    def test_CR2b_dice_se_Stripe_NON_RISPONDE_o_se_risponde_e_non_sa(self):
        """CR2b (13/12, /code-review del 12/12): per il pulsante «Bonifico fatto dalla banca»
        ogni `ok: False` era «Stripe non risponde, riprova piu' tardi». Ma oltre PAGINE_MASSIME, o
        con due bonifici per lo stesso riferimento, Stripe risponde benissimo e riprovare non
        cambia niente: la scritta mandava a riprovare per sempre. Solo la rete (o un errore di
        Stripe) e' «non risponde»; il resto e' «risponde ma non so»."""
        # carico-4 (15/12): anche una domanda rimasta senza posto verso Stripe (il tetto di
        # fase85, `_non_partita`) e' «non risponde, riprova»: non e' partita, non e' un rifiuto
        from fase85_pagamenti_stripe import _non_partita
        for s in (_StripeLista(lettura=_http(500, b'{"error": {"code": "api_error"}}')),
                  _StripeLista(lettura=TimeoutError("The read operation timed out")),
                  _StripeLista(lettura=_non_partita("nessuna connessione libera"))):
            with self.subTest(guasto=repr(s.lettura)[:40]):
                r = ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R")
                self.assertFalse(r["ok"])
                self.assertIs(r.get("non_risponde"), True, r)
        incerti = (
            _StripeLista([_bonifico("tr_%04d" % i, rif="X")
                          for i in range(100 * ProviderConnect.PAGINE_MASSIME + 1)]),
            _StripeLista([_bonifico("tr_a"), _bonifico("tr_b")]),
            _StripeLista(lettura={"data": "x"}),
            _StripeLista(lettura={"data": [], "has_more": True}))
        for i, s in enumerate(incerti):
            with self.subTest(incerto=("pagine", "doppio", "inattesa", "has_more")[i]):
                r = ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R")
                self.assertFalse(r["ok"])
                self.assertNotIn("non_risponde", r, "Stripe ha risposto: non e' «non risponde»")

    def test_CR2b_un_rifiuto_4xx_di_Stripe_e_una_risposta_il_429_no(self):
        """/code-review del 13/12 (rilievo 3): `urlopen` solleva anche per un 4xx, e ogni
        eccezione era «non risponde, riprova piu' tardi». Un 401 (chiave), 403 (permesso), 400 o
        404 (conto scollegato) e' Stripe che RISPONDE, sempre uguale: riprovare non cambia niente.
        Il 429 (troppe richieste) e il 409 si' (lo stesso confine di `_esito_sconosciuto`)."""
        for codice, muto in ((400, False), (401, False), (403, False), (404, False),
                             (409, True), (429, True), (500, True), (503, True)):
            with self.subTest(codice=codice):
                r = ProviderConnect("sk", fetch=_StripeLista(lettura=_http(
                    codice, b'{"error": {"code": "resource_missing"}}'))).bonifico_di("acct_1", "R")
                self.assertFalse(r["ok"])
                self.assertIn("HTTP Error %d" % codice, r["motivo"])
                self.assertIs(r.get("non_risponde") is True, muto, r)

    def test_CR2b_dice_se_il_bonifico_e_tornato_indietro_TUTTO(self):
        """/code-review del 13/12 (rilievo 1): stornare su Stripe il bonifico di troppo e' il
        rimedio a un doppio pagamento, ma `stornato` e' vero anche per uno storno in parte. Stripe:
        `reversed` «Whether the transfer has been fully reversed. If the transfer is only
        partially reversed, this attribute will still be false» (docs.stripe.com/api/transfers/
        object, letta il 13/12/2026). Tutto = `reversed` vero E stornato quanto l'importo."""
        for altro, stornato, tutto in (
                ({}, False, False),
                ({"amount_reversed": 40}, True, False),
                ({"reversed": True, "amount_reversed": 100}, True, True),
                ({"reversed": True, "amount_reversed": 40}, True, False),
                ({"reversed": "true", "amount_reversed": 100}, True, False),
                ({"reversed": True, "amount_reversed": True}, True, False),
                ({"reversed": True, "amount_reversed": None}, True, False)):
            with self.subTest(altro=altro):
                r = ProviderConnect("sk", fetch=_StripeLista([_bonifico("tr_s", **altro)])
                                    ).bonifico_di("acct_1", "R")
                b = r["bonifico"]
                self.assertEqual((b["stornato"], b["stornato_tutto"]), (stornato, tutto), b)

    def test_CR2b_con_piu_bonifici_dice_QUALI_sono(self):
        """/code-review del 13/12 (rilievo 5): con due bonifici per lo stesso riferimento i numeri
        stavano solo nel testo del motivo, e `stato_versamento` li buttava (bonifico vuoto): il
        giro orario non poteva gridare che l'host e' stato pagato piu' volte."""
        s = _StripeLista([_bonifico("tr_a"), _bonifico("tr_b"), _bonifico("tr_x", rif="ALTRO")])
        r = ProviderConnect("sk", fetch=s).bonifico_di("acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertEqual(r.get("bonifici"), ["tr_a", "tr_b"], r)
        s = _StripeLista([_bonifico("tr_a"), _bonifico("tr_b")])
        r = ProviderConnect("sk", fetch=s).stato_versamento("acct_1", "R")
        self.assertEqual((r["stato"], r["bonifico"]), ("", "tr_a, tr_b"), r)
        self.assertIn("2 bonifici", r["motivo"])
        # il rimedio a un doppio di Stripe e' stornare TUTTO quello in piu': da li' conta solo
        # l'altro, o l'allarme gridava per sempre e il bonifico non arrivava mai a 'pagato'
        indietro = {"reversed": True, "amount_reversed": 100}
        for elenco, atteso in (
                ([_bonifico("tr_a"), _bonifico("tr_b", **indietro)], ("tr_a", False)),
                ([_bonifico("tr_a", **indietro), _bonifico("tr_b")], ("tr_b", False)),
                ([_bonifico("tr_a", **indietro), _bonifico("tr_b", **indietro)], ("tr_a", True))):
            with self.subTest(rimedio=[t["id"] for t in elenco if t["reversed"]]):
                r = ProviderConnect("sk", fetch=_StripeLista(elenco)).bonifico_di("acct_1", "R")
                self.assertTrue(r["ok"], r)
                self.assertEqual((r["bonifico"]["id"], r["bonifico"]["stornato_tutto"]), atteso)
        r = ProviderConnect("sk", fetch=_StripeLista(
            [_bonifico("tr_a"), _bonifico("tr_b", amount_reversed=40)])).bonifico_di("acct_1", "R")
        self.assertEqual((r["ok"], r.get("bonifici")), (False, ["tr_a", "tr_b"]),
                         "stornato solo in parte: l'host ha ancora qualcosa in piu'")
        for s in (_StripeLista(lettura={"data": "x"}), _StripeLista(lettura=TimeoutError("t"))):
            with self.subTest(non_so=repr(s.lettura)[:30]):
                r = ProviderConnect("sk", fetch=s).stato_versamento("acct_1", "R")
                self.assertEqual((r["stato"], r["bonifico"]), ("", ""), r)


class TestF18UnaRispostaInattesaDeiBonificiNonPortaIDatiNelRegistro(unittest.TestCase):
    """F18 (11/11, variante di F12 trovata con variant-analysis): `risposta_inattesa: %.200r` in
    `bonifico_di` metteva nel motivo -- che finisce nel registro -- i primi 200 caratteri
    dell'oggetto arrivato da Stripe, con quello che c'e' dentro (email, nomi, metadati). Resta
    solo COSA e' arrivato: id, tipo, stato, come in fase85 (`_in_breve`)."""

    def test_il_motivo_dice_cosa_e_arrivato_non_cosa_c_e_dentro(self):
        strana = {"object": "list", "has_more": False,
                  "data": [{"id": "cus_1", "object": "customer", "email": "ospite@privato.it",
                            "name": "Mario Rossi"}]}
        r = ProviderConnect("sk", fetch=_StripeLista(lettura=strana)).bonifico_di("acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertTrue(r["motivo"].startswith("risposta_inattesa: "), r)
        self.assertIn("list", r["motivo"], "il tipo dell'oggetto arrivato resta")
        for privato in ("ospite@privato.it", "Mario Rossi"):
            self.assertNotIn(privato, r["motivo"])
        import fase101_stripe_connect as _f101
        with open(_f101.__file__, encoding="utf-8") as fh:
            self.assertNotIn('risposta_inattesa: %', fh.read(),
                             "nessun motivo deve copiare l'oggetto intero")


class _StripeDeiVersamenti:
    """Stripe finto per B1 (9/12): il bonifico della piattaforma (transfer) arriva sul conto
    dell'host come pagamento `py_` (`destination_payment`), e il versamento dell'host alla sua
    banca (payout, letto col header Stripe-Account) lo contiene fra i suoi movimenti
    (`GET /v1/balance_transactions?payout=`). Forme prese dalle letture vere su Stripe LIVE del
    9/12 (tr 412 -> py -> po paid) e da docs.stripe.com/api/payouts/object e
    /api/balance_transactions/list (lette il 9/12/2026). `pagine_bt` = movimenti per pagina."""

    ACCT = "acct_HOST"

    def __init__(self, transfer=None, payouts=(), movimenti=None, guasti=(), pagine_bt=100):
        self.transfer = transfer
        self.payouts = [dict(p) for p in payouts]
        self.movimenti = dict(movimenti or {})
        self.guasti = set(guasti)
        self.pagine_bt = pagine_bt
        self.chiamate = []

    def __call__(self, url, body, headers):
        if body is not None:
            raise AssertionError("B1 e' SOLA LETTURA: nessun POST verso Stripe")
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.chiamate.append((u.path, q, headers.get("Stripe-Account")))
        for g in self.guasti:
            if u.path.startswith(g):
                raise TimeoutError("The read operation timed out")
        if u.path == "/v1/transfers":
            dati = [self.transfer] if self.transfer and q.get("destination") == self.ACCT else []
            return {"object": "list", "data": [dict(t) for t in dati], "has_more": False}
        if u.path.startswith("/v1/transfers/"):
            return dict(self.transfer)
        if u.path == "/v1/payouts":
            da = int(q.get("created[gte]", "0"))
            # come Stripe: «with the most recently created payouts appearing first»
            dati = sorted((p for p in self.payouts if p["created"] >= da),
                          key=lambda p: p["created"], reverse=True)
            return {"object": "list", "data": dati, "has_more": False}
        if u.path == "/v1/balance_transactions":
            tutti = self.movimenti.get(q.get("payout"), [])
            da = [m["id"] for m in tutti].index(q["starting_after"]) + 1 \
                if "starting_after" in q else 0
            pagina = tutti[da:da + min(int(q.get("limit", "10")), self.pagine_bt)]
            return {"object": "list", "data": pagina, "has_more": da + len(pagina) < len(tutti)}
        raise AssertionError("chiamata inattesa: " + url)


class TestB1_IlBonificoAllHostSiSegueFinoInBanca(unittest.TestCase):
    """B1 (9/12, «autorizzato» del fondatore nella chat 1023ef53). Il bonifico all'host restava
    'in_transito' per sempre (fase83: «in produzione nessuno scrive 'pagato'»): misurato il 9/12
    su Stripe LIVE, i 412 del 4/11 erano ARRIVATI in banca il 9/11 e da noi dicevano ancora «in
    viaggio»; e un versamento FALLITO non lo avrebbe detto nessuno. `stato_versamento` lo legge
    da Stripe, solo GET. ⛔ docs.stripe.com/api/payouts/object: «Some payouts that fail might
    initially show as `paid`, then change to `failed`» (entro 5 giorni lavorativi): un 'paid'
    recente NON e' ancora «arrivato»."""

    ORA = calendar.timegm((2026, 12, 9, 12, 0, 0))
    GIORNO = 86400
    PY = "py_DELLHOST"

    def _tr(self, **altro):
        t = {"id": "tr_1", "object": "transfer", "amount": 412, "currency": "eur",
             "destination": _StripeDeiVersamenti.ACCT, "metadata": {"riferimento": "RIF1"},
             "reversed": False, "amount_reversed": 0, "destination_payment": self.PY,
             "created": self.ORA - 40 * self.GIORNO}
        t.update(altro)
        return t

    def _po(self, pid, stato, arrivo_giorni_fa, **altro):
        p = {"id": pid, "object": "payout", "amount": 412, "currency": "eur", "status": stato,
             "automatic": True, "reconciliation_status": "completed",
             "arrival_date": self.ORA - arrivo_giorni_fa * self.GIORNO,
             "created": self.ORA - (arrivo_giorni_fa + 1) * self.GIORNO, "failure_code": None}
        p.update(altro)
        return p

    @staticmethod
    def _mov(*sorgenti):
        return [{"id": "txn_%d" % i, "object": "balance_transaction", "type": "payment",
                 "source": s} for i, s in enumerate(sorgenti)]

    def _stato(self, stripe):
        c = ProviderConnect(CHIAVE_FINTA, fetch=stripe)
        return c.stato_versamento(_StripeDeiVersamenti.ACCT, "RIF1", ora=self.ORA)

    def test_arrivato_in_banca_da_piu_di_una_settimana(self):
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)],
                                 {"po_1": self._mov("py_ALTRO", self.PY)})
        r = self._stato(s)
        self.assertEqual(r["stato"], "arrivato", r)
        self.assertEqual(r["payout"], "po_1")
        self.assertEqual(r["bonifico"], "tr_1")

    def test_pagato_da_poco_resta_in_viaggio(self):
        """Stripe: un 'paid' puo' diventare 'failed' nei giorni dopo. Due giorni non bastano."""
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 2)],
                                 {"po_1": self._mov(self.PY)})
        self.assertEqual(self._stato(s)["stato"], "in_viaggio")

    def test_il_confine_dei_giorni_di_attesa(self):
        attesa = ProviderConnect.GIORNI_ESITO_PAYOUT * self.GIORNO
        for arrivo, atteso in ((self.ORA - attesa, "arrivato"),
                               (self.ORA - attesa + 1, "in_viaggio")):
            with self.subTest(atteso):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 0,
                                                               arrival_date=arrivo)],
                                         {"po_1": self._mov(self.PY)})
                self.assertEqual(self._stato(s)["stato"], atteso)
        self.assertGreaterEqual(ProviderConnect.GIORNI_ESITO_PAYOUT, 7,
                                "meno di 5 giorni lavorativi: un 'paid' puo' ancora fallire")

    def test_in_volo_verso_la_banca_e_in_viaggio(self):
        for stato in ("pending", "in_transit"):
            with self.subTest(stato):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", stato, 0)],
                                         {"po_1": self._mov(self.PY)})
                self.assertEqual(self._stato(s)["stato"], "in_viaggio")

    def test_versamento_fallito_o_annullato_e_fallito_col_codice(self):
        for stato in ("failed", "canceled"):
            with self.subTest(stato):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", stato, 12,
                                                               failure_code="account_closed")],
                                         {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual(r["stato"], "fallito", r)
                self.assertEqual(r["payout"], "po_1")
                self.assertIn("account_closed", r["motivo"])

    def test_un_versamento_arrivato_vince_su_uno_fallito(self):
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_2", "paid", 11),
                                              self._po("po_1", "failed", 20)],
                                 {"po_1": self._mov(self.PY), "po_2": self._mov(self.PY)})
        self.assertEqual(self._stato(s)["stato"], "arrivato")

    def test_fallito_e_poi_ripartito_si_segue_fino_in_banca(self):
        """Revisione del 9/12: quando un versamento fallisce i soldi tornano nel saldo con un
        movimento suo («returns the funds from the failed payout back in your balance»,
        `failure_balance_transaction`, docs.stripe.com/api/payouts/object): il versamento dopo
        contiene QUEL movimento, non il py. Senza seguirlo, 'fallito' per sempre."""
        for stato_dopo, arrivo, atteso in (("paid", 11, "arrivato"), ("pending", 0, "in_viaggio"),
                                           ("paid", 1, "in_viaggio")):
            with self.subTest(stato_dopo=stato_dopo, arrivo=arrivo):
                s = _StripeDeiVersamenti(
                    self._tr(),
                    [self._po("po_2", stato_dopo, arrivo),
                     self._po("po_1", "failed", 20, failure_code="account_closed",
                              failure_balance_transaction="txn_RITORNO")],
                    {"po_1": self._mov(self.PY),
                     "po_2": [{"id": "txn_RITORNO", "type": "payout_failure", "source": "po_1"}]})
                r = self._stato(s)
                self.assertEqual(r["stato"], atteso, r)
                self.assertEqual(r["payout"], "po_2")

    def test_fallito_coi_soldi_ancora_nel_saldo_e_fallito(self):
        for ritorno in ("txn_RITORNO", {"id": "txn_RITORNO"}, None):
            with self.subTest(ritorno=ritorno):
                s = _StripeDeiVersamenti(self._tr(), [self._po(
                    "po_1", "failed", 20, failure_code="account_closed",
                    failure_balance_transaction=ritorno)], {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual(r["stato"], "fallito", r)
                self.assertIn("account_closed", r["motivo"])

    def test_un_versamento_fallito_senza_elenco_grida_se_il_bonifico_non_si_trova(self):
        """Revisione del 9/12: un versamento fallito di cui Stripe non elenca i movimenti non si
        scarta: se il bonifico non e' in nessun altro, puo' essere li' -> allarme (fondatore 9/12:
        «noi siamo per cose serie»). Se il bonifico e' arrivato altrove, tace."""
        fallito = self._po("po_9", "failed", 15, reconciliation_status="not_applicable",
                           failure_code="no_account")
        r = self._stato(_StripeDeiVersamenti(self._tr(), [fallito], {}))
        self.assertEqual(r["stato"], "fallito", r)
        self.assertIn("po_9", r["motivo"])
        r = self._stato(_StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12), fallito],
                                             {"po_1": self._mov(self.PY)}))
        self.assertEqual(r["stato"], "arrivato", r)

    def test_un_fallito_seguito_da_un_versamento_che_non_si_legge_puo_essere_gia_ripartito(self):
        """Voce 307, porta 3 del 31/12: l'host che ha corretto l'IBAN e rifatto il versamento a mano
        (Stripe non ne elenca i movimenti) leggeva «non e' riuscito» coi soldi gia' in banca. Lo stato
        resta 'fallito', perche' il giro orario deve gridare; 'forse_ripartito' lo dice al pannello."""
        def fallito(giorni_fa, **altro):
            return self._po("po_F", "failed", giorni_fa, failure_code="no_account", **altro)

        def muto(giorni_fa, riconciliato="not_applicable"):
            return self._po("po_M", "paid", giorni_fa, reconciliation_status=riconciliato)
        cieco = {"reconciliation_status": "not_applicable"}
        nostro, altrui = {"po_F": self._mov(self.PY)}, {"po_F": self._mov("py_ALTRUI")}
        for nome, versamenti, movimenti, atteso in (
                ("rifatto a mano", [muto(3), fallito(15)], nostro, ("fallito", True)),
                ("rifatto adesso", [muto(0, "in_progress"), fallito(2)], nostro, ("fallito", True)),
                ("il fallito non si legge", [muto(3), fallito(15, **cieco)], {}, ("fallito", True)),
                ("il muto era prima", [fallito(3), muto(15)], nostro, ("fallito", False)),
                ("muto prima e fallito cieco", [fallito(3, **cieco), muto(15)], {}, ("fallito", True)),
                ("nessun altro", [fallito(15)], nostro, ("fallito", False)),
                ("fallito di altri soldi", [fallito(3), muto(15)], altrui, ("", False))):
            with self.subTest(nome):
                r = self._stato(_StripeDeiVersamenti(self._tr(), versamenti, movimenti))
                self.assertEqual((r["stato"], r["forse_ripartito"]), atteso, r)

    def test_lo_storno_dice_quanto(self):
        r = self._stato(_StripeDeiVersamenti(self._tr(amount_reversed=100)))
        self.assertEqual(r["stato"], "stornato", r)
        self.assertIn("100 su 412", r["motivo"])

    def test_bonifico_stornato_senza_leggere_i_versamenti(self):
        for altro in ({"reversed": True, "amount_reversed": 412}, {"amount_reversed": 100}):
            with self.subTest(altro):
                s = _StripeDeiVersamenti(self._tr(**altro), [self._po("po_1", "paid", 12)],
                                         {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual(r["stato"], "stornato", r)
                self.assertNotIn("/v1/payouts", [c[0] for c in s.chiamate])

    def test_fermo_nel_saldo_dell_host_e_in_viaggio(self):
        """Gli 0,11 del 9/11: sotto il minimo di 1 EUR restano nel saldo, in nessun payout."""
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)],
                                 {"po_1": self._mov("py_ALTRO")})
        r = self._stato(s)
        self.assertEqual(r["stato"], "in_viaggio", r)
        self.assertEqual(r["payout"], "")

    def test_un_versamento_che_non_si_puo_aprire_e_non_so(self):
        """`payout=` vale solo per i versamenti AUTOMATICI (reference di balance_transactions):
        con uno illeggibile, «in nessun versamento» non e' dimostrato."""
        for ric in ("not_applicable", "in_progress"):
            with self.subTest(ric):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12,
                                                               reconciliation_status=ric)],
                                         {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual(r["stato"], "", r)
                self.assertIn("po_1", r["motivo"])

    def test_stripe_che_non_risponde_e_non_so_e_non_solleva(self):
        for guasto in ("/v1/transfers", "/v1/transfers/", "/v1/payouts",
                       "/v1/balance_transactions"):
            with self.subTest(guasto):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)],
                                         {"po_1": self._mov(self.PY)}, guasti=[guasto])
                r = self._stato(s)
                self.assertEqual(r["stato"], "", r)
                self.assertTrue(r["motivo"], r)

    def test_nessun_bonifico_su_stripe_e_non_so(self):
        """Un bonifico preso in carico A MANO (R1) e' 'in_transito' senza transfer."""
        r = self._stato(_StripeDeiVersamenti(None))
        self.assertEqual(r["stato"], "")
        self.assertEqual(r["motivo"], "nessun_bonifico_su_stripe")

    def test_il_bonifico_senza_pagamento_sul_conto_dell_host_e_non_so(self):
        r = self._stato(_StripeDeiVersamenti(self._tr(destination_payment=None)))
        self.assertEqual(r["stato"], "", r)

    def test_i_versamenti_si_leggono_sul_conto_dell_host_dal_giorno_del_bonifico(self):
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)],
                                 {"po_1": self._mov(self.PY)})
        self._stato(s)
        per_via = {}
        for via, q, conto in s.chiamate:
            per_via.setdefault(via, []).append((q, conto))
        self.assertEqual([c for _, c in per_via["/v1/transfers"]], [None],
                         "il bonifico e' della piattaforma: niente Stripe-Account")
        (q_po, conto_po), = per_via["/v1/payouts"]
        self.assertEqual(conto_po, _StripeDeiVersamenti.ACCT)
        self.assertEqual(q_po.get("created[gte]"), str(self.ORA - 40 * self.GIORNO))
        (q_bt, conto_bt), = per_via["/v1/balance_transactions"]
        self.assertEqual(conto_bt, _StripeDeiVersamenti.ACCT)
        self.assertEqual(q_bt.get("payout"), "po_1")

    def test_i_movimenti_si_leggono_anche_nelle_pagine_dopo(self):
        s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)],
                                 {"po_1": self._mov("py_a", "py_b", "py_c", self.PY)}, pagine_bt=2)
        self.assertEqual(self._stato(s)["stato"], "arrivato")

    def test_argomenti_non_validi_non_chiamano_stripe(self):
        s = _StripeDeiVersamenti(self._tr())
        c = ProviderConnect(CHIAVE_FINTA, fetch=s)
        for acct, rif in (("", "RIF1"), ("non_un_conto", "RIF1"), (_StripeDeiVersamenti.ACCT, "")):
            self.assertEqual(c.stato_versamento(acct, rif, ora=self.ORA)["stato"], "")
        self.assertEqual(s.chiamate, [])

    def _numeri(self, r):
        return {k: r.get(k) for k in ("importo_cents", "valuta", "partito_ts", "arrivo_ts")}

    def test_i_numeri_di_stripe_escono_insieme_allo_stato(self):
        """Voce 307: l'host legge quanto, quando e' partito e quando arriva, e a dirlo e' Stripe:
        l'importo e la partenza sono del bonifico (transfer), l'arrivo e' del versamento (payout)
        che lo contiene, non del primo della lista."""
        partito = self.ORA - 40 * self.GIORNO
        altro = self._po("po_ALTRO", "paid", 30)
        for stato_po, giorni, atteso in (("paid", 12, "arrivato"), ("in_transit", 0, "in_viaggio"),
                                         ("pending", -2, "in_viaggio"),
                                         ("failed", 12, "fallito")):
            with self.subTest(stato_po):
                s = _StripeDeiVersamenti(self._tr(), [altro, self._po("po_1", stato_po, giorni)],
                                         {"po_ALTRO": self._mov("py_ALTRO"),
                                          "po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual((r["stato"], r["payout"]), (atteso, "po_1"))
                self.assertEqual(self._numeri(r), {
                    "importo_cents": 412, "valuta": "EUR", "partito_ts": partito,
                    # un versamento fallito non arriva: nessuna data
                    "arrivo_ts": 0 if atteso == "fallito" else self.ORA - giorni * self.GIORNO})

    def test_nel_saldo_dell_host_c_e_la_partenza_e_nessuna_data_d_arrivo(self):
        r = self._stato(_StripeDeiVersamenti(self._tr()))
        self.assertEqual((r["stato"], r["payout"]), ("in_viaggio", ""))
        self.assertEqual(self._numeri(r), {"importo_cents": 412, "valuta": "EUR", "arrivo_ts": 0,
                                           "partito_ts": self.ORA - 40 * self.GIORNO})

    def test_stornato_dice_quanto_era_partito(self):
        r = self._stato(_StripeDeiVersamenti(self._tr(reversed=True, amount_reversed=412)))
        self.assertEqual((r["stato"], r["importo_cents"], r["valuta"], r["arrivo_ts"]),
                         ("stornato", 412, "EUR", 0))

    def test_quando_non_si_sa_nessun_numero_inventato(self):
        """Stripe muto, nessun bonifico su Stripe, argomenti non validi: zero e vuoto, mai la cifra
        che abbiamo noi (chi legge deve poter dire «non lo so»)."""
        vuoti = {"importo_cents": 0, "valuta": "", "partito_ts": 0, "arrivo_ts": 0}
        for nome, s in (("muto", _StripeDeiVersamenti(self._tr(), guasti=("/v1/transfers",))),
                        ("nessuno", _StripeDeiVersamenti(None))):
            with self.subTest(nome):
                r = self._stato(s)
                self.assertEqual(r["stato"], "")
                self.assertEqual(self._numeri(r), vuoti)

    def test_forse_ripartito_lo_dice_solo_un_fallito(self):
        """Voce 470: chi e' arrivato, in viaggio, stornato o sconosciuto non e' «forse ripartito»."""
        versato = {"po_1": self._mov(self.PY)}
        for atteso, s in (
                ("arrivato", _StripeDeiVersamenti(self._tr(), [self._po("po_1", "paid", 12)], versato)),
                ("in_viaggio", _StripeDeiVersamenti(self._tr(), [self._po("po_1", "in_transit", 0)],
                                                    versato)),
                ("stornato", _StripeDeiVersamenti(self._tr(reversed=True, amount_reversed=412))),
                ("", _StripeDeiVersamenti(None)),
                ("", _StripeDeiVersamenti(self._tr(), guasti=("/v1/payouts",)))):
            with self.subTest(atteso):
                r = self._stato(s)
                self.assertEqual((r["stato"], r["forse_ripartito"]), (atteso, False), r)

    def test_una_data_d_arrivo_storta_non_diventa_un_giorno(self):
        for storta in (None, "2026-12-09", True, -5):
            with self.subTest(repr(storta)):
                s = _StripeDeiVersamenti(self._tr(), [self._po("po_1", "in_transit", 0,
                                                               arrival_date=storta)],
                                         {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual((r["stato"], r["arrivo_ts"]), ("in_viaggio", 0))

    def _un_versamento_al_giorno(self, giorni, primo_fallito=False):
        """Il bonifico entra nel primo versamento dopo la partenza, poi l'host ne riceve uno al
        giorno; col primo fallito, i soldi ripartono quattro versamenti dopo."""
        versamenti = [self._po("po_%d" % g, "paid", g) for g in range(giorni + 1)]
        movimenti = {"po_%d" % g: self._mov("py_ALTRO_%d" % g) for g in range(giorni)}
        movimenti["po_%d" % giorni] = self._mov("py_ALTRO", self.PY)
        if primo_fallito:
            versamenti[giorni].update(status="failed", failure_code="account_closed",
                                      failure_balance_transaction="txn_RITORNO")
            movimenti["po_%d" % (giorni - 4)].append(
                {"id": "txn_RITORNO", "type": "payout_failure", "source": "po_%d" % giorni})
        return _StripeDeiVersamenti(self._tr(created=self.ORA - (giorni + 2) * self.GIORNO),
                                    versamenti, movimenti)

    def test_le_domande_a_stripe_non_crescono_coi_giorni(self):
        """Terza porta della voce 307: per un bonifico di sei mesi fa si chiedevano a Stripe i
        movimenti di ogni versamento fatto da allora, a ogni riga aperta dall'host. Il bonifico sta
        in uno dei primi: si legge dal piu' vecchio e ci si ferma li'."""
        for fallito, dentro, massimo in ((False, 0, 4), (True, 4, 8)):
            quante = set()
            for giorni in (15, 60, 180):
                with self.subTest(giorni=giorni, fallito=fallito):
                    s = self._un_versamento_al_giorno(giorni, fallito)
                    r = self._stato(s)
                    self.assertEqual((r["stato"], r["payout"]),
                                     ("arrivato", "po_%d" % (giorni - dentro)), r)
                    quante.add(len(s.chiamate))
            self.assertEqual(quante, {massimo})


class _StripeDueFacce(_StripeDeiVersamenti):
    """Il bonifico letto nella LISTA e riletto da solo (`/v1/transfers/<id>`) puo' essere diverso:
    fra le due letture Stripe lo puo' stornare. `dettaglio` e' la seconda lettura."""

    def __init__(self, transfer, dettaglio, *a, **k):
        super().__init__(transfer, *a, **k)
        self.dettaglio = dettaglio

    def __call__(self, url, body, headers):
        if urllib.parse.urlsplit(url).path.startswith("/v1/transfers/"):
            super().__call__(url, body, headers)
            return dict(self.dettaglio)
        return super().__call__(url, body, headers)


class TestMutazione16_12_IlVersamentoDellHostSenzaPuntiCiechi(unittest.TestCase):
    """Mutazione del 16/12 sul percorso del denaro (casella 5 del blocco 1): dieci punti di
    `bonifico_di`, `_lista` e `stato_versamento` si potevano rompere con le prove verdi. Una prova
    per punto; ognuna vista ROSSA col suo guasto dentro prima di essere tenuta."""

    _B1 = TestB1_IlBonificoAllHostSiSegueFinoInBanca
    ORA, GIORNO, PY = _B1.ORA, _B1.GIORNO, _B1.PY
    _tr, _po, _stato = _B1._tr, _B1._po, _B1._stato
    _mov = staticmethod(_B1._mov)

    def test_un_errore_che_non_si_sa_leggere_e_non_risponde(self):
        """Riga `muto = True`: se capire l'errore va a sua volta in errore, nel dubbio Stripe
        «non risponde» e si riprova (D19: lo stato impossibile si costruisce a mano)."""
        class CodiceCheCambia(Exception):
            letture = 0

            @property
            def code(self):
                CodiceCheCambia.letture += 1
                if CodiceCheCambia.letture > 1:
                    raise RuntimeError("seconda lettura")
                return 400

        r = ProviderConnect("sk", fetch=_StripeLista(lettura=CodiceCheCambia("x"))).bonifico_di(
            "acct_1", "R")
        self.assertFalse(r["ok"])
        self.assertIs(r.get("non_risponde"), True, r)

    def test_una_lista_con_un_elemento_senza_id_e_una_risposta_inattesa(self):
        for strano in ({"object": "payout", "status": "paid"},
                       {"id": "", "object": "payout", "status": "paid"}):
            with self.subTest(strano=strano):
                p = dict(strano, created=self.ORA - self.GIORNO)
                r = self._stato(_StripeDeiVersamenti(self._tr(), [p]))
                self.assertEqual(r["stato"], "", r)
                self.assertIn("risposta_inattesa", r["motivo"])

    def test_lo_storno_si_vede_da_ognuna_delle_tre_letture(self):
        pulito = {"reversed": False, "amount_reversed": 0}
        for nome, lista, riletto in (
                ("solo la lista", {"reversed": True, "amount_reversed": 0}, None),
                ("solo la rilettura", pulito, {"reversed": True, "amount_reversed": 0}),
                ("solo l'importo riletto", pulito, {"reversed": False, "amount_reversed": 5})):
            with self.subTest(nome):
                tr = self._tr(**lista)
                s = (_StripeDeiVersamenti(tr, [self._po("po_1", "paid", 12)],
                                          {"po_1": self._mov(self.PY)}) if riletto is None else
                     _StripeDueFacce(tr, self._tr(**riletto), [self._po("po_1", "paid", 12)],
                                     {"po_1": self._mov(self.PY)}))
                r = self._stato(s)
                self.assertEqual(r["stato"], "stornato", r)
                self.assertNotIn("/v1/payouts", [c[0] for c in s.chiamate])

    def test_senza_pagamento_dell_host_o_senza_data_non_si_cercano_i_versamenti(self):
        for nome, altro in (("non e' un pagamento py_", {"destination_payment": "po_x"}),
                            ("senza data", {"created": None}),
                            ("data booleana", {"created": True})):
            with self.subTest(nome):
                s = _StripeDeiVersamenti(self._tr(**altro), [self._po("po_1", "paid", 12)],
                                         {"po_1": self._mov(self.PY)})
                r = self._stato(s)
                self.assertEqual(r["stato"], "", r)
                self.assertTrue(r["motivo"].startswith("bonifico senza pagamento"), r)
                self.assertNotIn("/v1/payouts", [c[0] for c in s.chiamate])

    def test_il_fallito_senza_elenco_dice_il_codice_di_Stripe(self):
        fallito = self._po("po_9", "failed", 15, reconciliation_status="not_applicable",
                           failure_code="no_account")
        r = self._stato(_StripeDeiVersamenti(self._tr(), [fallito], {}))
        self.assertEqual(r["stato"], "fallito", r)
        self.assertIn("codice no_account", r["motivo"])

    def test_argomenti_non_validi_lo_dicono(self):
        c = ProviderConnect(CHIAVE_FINTA, fetch=_StripeDeiVersamenti(self._tr()))
        for acct, rif in (("", "RIF1"), ("non_un_conto", "RIF1"), (None, "RIF1"),
                          (_StripeDeiVersamenti.ACCT, ""), (_StripeDeiVersamenti.ACCT, None)):
            with self.subTest(acct=acct, rif=rif):
                self.assertEqual(c.stato_versamento(acct, rif, ora=self.ORA)["motivo"],
                                 "argomenti_non_validi")
        senza = ProviderConnect("", fetch=_StripeDeiVersamenti(self._tr()))
        self.assertEqual(senza.stato_versamento(_StripeDeiVersamenti.ACCT, "RIF1")["motivo"],
                         "argomenti_non_validi")


if __name__ == "__main__":
    unittest.main()
