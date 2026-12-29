"""Test Fase 139 - Chatbot guest. Provider e LLM iniettati: nessuna rete."""
import unittest

from fase139_chatbot_guest import classifica_intento, crea_chatbot_guest


class CatFinto:
    def dettaglio(self, slug):
        return {"citta": "Roma", "servizi": ["wifi", "pet"], "capacita": 4}


class Resp:
    def __init__(self, status, corpo):
        self.status = status
        self.corpo = corpo


class ConFinto:
    def quota(self, r):
        if r["check_in"] == "2026-08-01":
            return Resp(200, {"prezzo_guest_cents": 11200, "valuta": "EUR",
                              "quote_token": "tok.a.b"})
        return Resp(409, {"errore": "non_disponibile"})


class TestIntento(unittest.TestCase):
    def test_classifica(self):
        self.assertEqual(classifica_intento("quanto costa?"), "prezzo")
        self.assertEqual(classifica_intento("c'è il wifi?"), "servizi")
        self.assertEqual(classifica_intento("dove si trova"), "posizione")
        self.assertEqual(classifica_intento("blabla random"), "fallback")
        self.assertEqual(classifica_intento(""), "fallback")


class TestChatbot(unittest.TestCase):
    def setUp(self):
        self.b = crea_chatbot_guest(CatFinto(), ConFinto())

    def test_prezzo_dal_core(self):
        r = self.b.rispondi("casa-1", "quanto costa?",
                            contesto={"check_in": "2026-08-01", "check_out": "2026-08-03"})
        self.assertEqual(r["fonte"], "concierge")
        self.assertEqual(r["prezzo_guest_cents"], 11200)
        self.assertIn("112.00", r["risposta"])
        self.assertEqual(r["quote_token"], "tok.a.b")

    def test_prezzo_senza_date_chiede(self):
        r = self.b.rispondi("casa-1", "prezzo?")
        self.assertEqual(r["fonte"], "richiesta_dati")

    def test_disponibilita(self):
        ok = self.b.rispondi("casa-1", "è disponibile?",
                             contesto={"check_in": "2026-08-01", "check_out": "2026-08-03"})
        self.assertIn("Disponibile", ok["risposta"])
        ko = self.b.rispondi("casa-1", "disponibile?",
                             contesto={"check_in": "2026-12-01", "check_out": "2026-12-03"})
        self.assertIn("Non disponibile", ko["risposta"])

    def test_servizi_e_posizione_dal_catalogo(self):
        self.assertIn("wifi", self.b.rispondi("casa-1", "che servizi?")["risposta"])
        self.assertIn("Roma", self.b.rispondi("casa-1", "dove si trova?")["risposta"])

    def test_animali_da_servizi(self):
        self.assertIn("ammessi", self.b.rispondi("casa-1", "posso portare il cane?")["risposta"])

    def test_fallback_usa_llm_se_presente(self):
        b = crea_chatbot_guest(CatFinto(), ConFinto(), llm=lambda t: "Risposta LLM")
        self.assertEqual(b.rispondi("c", "domanda strana xyz")["fonte"], "llm")

    def test_fallback_canned_senza_llm(self):
        self.assertEqual(self.b.rispondi("c", "domanda strana xyz")["fonte"], "canned")

    def test_money_guard_llm_non_tocca_prezzo(self):
        # anche con LLM, il prezzo resta dal concierge (fonte=concierge), non dall'LLM
        b = crea_chatbot_guest(CatFinto(), ConFinto(), llm=lambda t: "€9999 inventato")
        r = b.rispondi("casa-1", "quanto costa?",
                       contesto={"check_in": "2026-08-01", "check_out": "2026-08-03"})
        self.assertEqual(r["fonte"], "concierge")
        self.assertEqual(r["prezzo_guest_cents"], 11200)


class TestLaRottaPubblicaDelConcierge(unittest.TestCase):
    """/api/chatbot (La Suite, 2026-09-19): il desk dell'albergo esposto ALLA PAGINA.
    Costruzione per-richiesta (it/en) sul SISTEMA VERO: catalogo e concierge di fase81,
    niente finti -- perche' la guardia deve vedere il cablaggio che usa l'ospite."""

    @classmethod
    def setUpClass(cls):
        import datetime
        import json
        import tempfile
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        from fase83_server import crea_router
        from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
        cls.d = tempfile.mkdtemp(prefix="chatbot_rotta_")
        cfg = ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"C" * 32, con_registrazione_host=True,
            db_catalogo=cls.d + "/c.db", db_inventario=cls.d + "/i.db",
            db_registro_host=cls.d + "/r.db", db_accettazioni=cls.d + "/a.db",
            db_pendenti=cls.d + "/p.db", db_payout=cls.d + "/po.db",
            db_finanza=cls.d + "/f.db", db_garanzia=cls.d + "/g.db",
            db_tassa_comunale=cls.d + "/t.db", valuta="EUR")
        sistema = crea_sistema(cfg)
        cls.r = crea_router(sistema, host_key="hk", admin_key="ak")
        j = json.dumps

        def g(m, p, b=None, h=None):
            return cls.r.gestisci(m, p, {}, j(b) if b is not None else None, h or {})

        cls.g = staticmethod(g)
        s, c = g("POST", "/api/host/registrazione",
                 {"email": "host@chatrotta.it", "password": "password1",
                  "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                  "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        if s != 201:
            raise AssertionError("registrazione: %s %r" % (s, c))
        tok = c["token"]
        s, c = g("POST", "/api/host/pubblica",
                 {"slug": "casa-chat", "titolo": "Casa Chat", "citta": "Roma", "paese": "IT",
                  "cin": "IT058091C2X5V0ABCD", "prezzo_notte_cents": 12000, "capacita": 3},
                 {"X-Host-Token": tok})
        if s != 201:
            raise AssertionError("pubblica: %s %r" % (s, c))
        oggi = datetime.date.today()
        s, c = g("POST", "/api/host/disponibilita_range",
                 {"alloggio_id": "casa-chat", "da": oggi.isoformat(),
                  "a": (oggi + datetime.timedelta(days=90)).isoformat(),
                  "unita_totali": 2, "prezzo_netto_cents": 12000},
                 {"X-Host-Token": tok})
        if s != 200:
            raise AssertionError("disponibilita: %s %r" % (s, c))

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_il_saluto_arriva_dalla_rotta(self):
        s, c = self.g("POST", "/api/chatbot", {"testo": "ciao!", "lang": "it"})
        self.assertEqual(200, s, c)
        self.assertTrue(c.get("risposta"), "concierge muto sul saluto: %r" % (c,))
        self.assertEqual("saluto", c.get("intento"))

    def test_senza_testo_la_reception_dice_422(self):
        s, c = self.g("POST", "/api/chatbot", {"testo": "   "})
        self.assertEqual(422, s)
        self.assertEqual("testo_mancante", c.get("errore"))

    def test_il_monologo_viene_cappato_non_rifiutato(self):
        s, c = self.g("POST", "/api/chatbot", {"testo": "a" * 5000 + " quanto costa?"})
        self.assertEqual(200, s, "un ospite prolisso si legge, non si manda via: %r" % (c,))
        self.assertTrue(c.get("risposta"))

    def test_lo_slug_contesto_porta_la_risposta_giusta(self):
        import datetime
        oggi = datetime.date.today()
        ci = (oggi + datetime.timedelta(days=7)).isoformat()
        co = (oggi + datetime.timedelta(days=9)).isoformat()
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "quanto costa?", "slug": "casa-chat", "lang": "it",
                       "check_in": ci, "check_out": co})
        self.assertEqual(200, s, c)
        self.assertEqual("prezzo", c.get("intento"))
        # 2 notti x 120,00 = totale 240,00: il numero VERO dell'annuncio, e la frase
        # di fiducia ("preventivo firmato") che la Home promette nel badge
        self.assertIn("240", str(c.get("risposta")),
                      "il concierge non dice il totale vero (2 notti x 120): %r" % (c,))
        self.assertIn("firmato", str(c.get("risposta")),
                      "manca la promessa di fiducia del badge: %r" % (c,))

    def test_la_reception_non_si_lascia_intasare(self):
        # il buttafuori per IP (fase179): dopo la soglia, 429 -- lo stesso trattamento
        # delle chiavi, perche' anche il desk e' una porta
        s, c = 0, {}
        for _ in range(10):
            s, c = self.g("POST", "/api/chatbot", {"testo": "ciao"},
                          h={"X-Forwarded-For": "203.0.113.77"})
        self.assertEqual(429, s,
                         "il concierge e' rimasto aperto a raffica: %r" % (c,))

    def test_la_mail_in_chat_legge_solo_il_testo_cappato(self):
        # CodeQL py/polynomial-redos (24/10, GML 30): il testo si cappa a 500, ma il
        # controllo «e' un'email?» rileggeva il campo GREZZO. Un indirizzo che sta
        # tutto OLTRE il cap non e' cio' che il desk ha letto: non si registra.
        s, c = self.g("POST", "/api/chatbot", {"testo": "a" * 600 + "@posta.it"},
                      h={"X-Forwarded-For": "203.0.113.81"})
        self.assertEqual(200, s, c)
        self.assertNotEqual("attesa", c.get("intento"),
                            "il controllo della mail ha letto oltre il cap: %r" % (c,))

    def test_un_testo_enorme_non_blocca_il_desk(self):
        # la regex della mail e' quadratica su «a@b.b.b...@»: misurato 16003
        # caratteri = 0,37 s, e nginx lascia passare 1 MB. Col cap gira su 500.
        import time
        testo = "a@" + "b." * 20000 + "@"
        t0 = time.perf_counter()
        s, c = self.g("POST", "/api/chatbot", {"testo": testo},
                      h={"X-Forwarded-For": "203.0.113.82"})
        durata = time.perf_counter() - t0
        self.assertEqual(200, s, c)
        self.assertLess(durata, 1.0,
                        "40 KB di testo hanno tenuto il desk %.2f s" % durata)



class TestIlDeskDellaHome(unittest.TestCase):
    """LE TRE FAMIGLIE del desk della Home (La Suite): CERCA alloggi con la ricerca
    vera del catalogo, risponde sui GUADAGNI con i numeri veri di fase98, e sulla
    FIDUCIA citando le macchine reali. Senza slug: e' la Home."""

    @classmethod
    def setUpClass(cls):
        import datetime
        import json
        import tempfile
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        from fase83_server import crea_router
        from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
        cls.d = tempfile.mkdtemp(prefix="desk_home_")
        cfg = ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"D" * 32, con_registrazione_host=True,
            db_catalogo=cls.d + "/c.db", db_inventario=cls.d + "/i.db",
            db_registro_host=cls.d + "/r.db", db_accettazioni=cls.d + "/a.db",
            db_pendenti=cls.d + "/p.db", db_payout=cls.d + "/po.db",
            db_finanza=cls.d + "/f.db", db_garanzia=cls.d + "/g.db",
            db_tassa_comunale=cls.d + "/t.db", valuta="EUR")
        sistema = crea_sistema(cfg)
        cls.r = crea_router(sistema, host_key="hk", admin_key="ak")
        j = json.dumps

        def g(m, p, b=None, h=None):
            return cls.r.gestisci(m, p, {}, j(b) if b is not None else None, h or {})

        cls.g = staticmethod(g)
        s, c = g("POST", "/api/host/registrazione",
                 {"email": "host@desk.it", "password": "password1",
                  "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                  "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        if s != 201:
            raise AssertionError("registrazione: %s %r" % (s, c))
        tok = c["token"]
        s, c = g("POST", "/api/host/pubblica",
                 {"slug": "loft-desk", "titolo": "Loft del Desk", "citta": "Roma",
                  "paese": "IT", "cin": "IT058091C2X5V0ABCD",
                  "prezzo_notte_cents": 9500, "capacita": 4},
                 {"X-Host-Token": tok})
        if s != 201:
            raise AssertionError("pubblica: %s %r" % (s, c))
        oggi = datetime.date.today()
        s, c = g("POST", "/api/host/disponibilita_range",
                 {"alloggio_id": "loft-desk", "da": oggi.isoformat(),
                  "a": (oggi + datetime.timedelta(days=120)).isoformat(),
                  "unita_totali": 2, "prezzo_netto_cents": 9500},
                 {"X-Host-Token": tok})
        if s != 200:
            raise AssertionError("disponibilita: %s %r" % (s, c))

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_il_desk_cerca_e_trova_con_prezzo(self):
        import datetime
        oggi = datetime.date.today()
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "trovami un alloggio", "citta": "Roma", "party": 2,
                       "check_in": (oggi + datetime.timedelta(days=7)).isoformat(),
                       "check_out": (oggi + datetime.timedelta(days=9)).isoformat(),
                       "lang": "it"})
        self.assertEqual(200, s, c)
        self.assertEqual("cerca", c.get("intento"))
        self.assertIn("Loft del Desk", str(c.get("risposta")),
                      "il desk non cita l'alloggio vero: %r" % (c,))
        self.assertIn(" a notte - CIN: IT058091C2X5V0ABCD", str(c.get("risposta")),
                      "nella risposta il CIN manca o e' attaccato al prezzo: %r" % (c,))
        lista = c.get("lista") or []
        self.assertTrue(any(e.get("slug") == "loft-desk" for e in lista),
                        "la lista cliccabile non contiene l'alloggio vero: %r" % (lista,))
        self.assertTrue(any("95" in str(e.get("prezzo")) for e in lista),
                        "manca il prezzo a notte: %r" % (lista,))
        self.assertEqual(["IT058091C2X5V0ABCD"],
                         [e.get("cin") for e in lista if e.get("slug") == "loft-desk"],
                         "la lista cliccabile non porta il CIN: %r" % (lista,))

    def test_il_desk_risponde_all_host_con_i_numeri_veri(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "sono un host, quante commissioni pago?", "lang": "it"})
        self.assertEqual(200, s, c)
        risposta = str(c.get("risposta"))
        self.assertIn("0%", risposta, "manca lo 0%% dei primi giorni: %r" % (risposta,))
        self.assertIn("94,75", risposta.replace(".", ",") if False else risposta.replace(".", ","),
                      "manca l'esempio vero su 100 EUR: %r" % (risposta,))

    def test_il_desk_risponde_sulla_fiducia_col_motore(self):
        s, c = self.g("POST", "/api/chatbot", {"testo": "posso fidarmi? e' sicuro?", "lang": "it"})
        self.assertEqual(200, s, c)
        risposta = str(c.get("risposta"))
        self.assertIn("GARANZIA", risposta, "manca l'escrow: %r" % (risposta,))
        self.assertIn("FIRMATO", risposta, "manca il prezzo firmato: %r" % (risposta,))
        self.assertIn("recensioni", risposta.lower(), "manca la promessa recensioni: %r" % (risposta,))

    def test_senza_citta_il_desk_chiede_e_non_inventa(self):
        s, c = self.g("POST", "/api/chatbot", {"testo": "trovami un alloggio", "lang": "it"})
        self.assertEqual(200, s, c)
        risposta = str(c.get("risposta"))
        self.assertIn("citta", risposta.lower(),
                      "il desk cerca senza citta' invece di chiederla: %r" % (risposta,))


    def test_il_desk_dice_chi_siamo(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "chi siete? cosa e' Bookin VIP?", "lang": "it"})
        self.assertEqual(200, s, c)
        self.assertEqual("chisiamo", c.get("intento"), "intento sbagliato: %r" % (c,))
        self.assertIn("0%", str(c.get("risposta")),
                      "manca lo 0%% dell'ospite: %r" % (c,))

    def test_il_desk_non_si_dice_il_piu_basso_del_mercato(self):
        """Un primato su tutto il mercato non l'ha mai misurato nessuno: non si promette."""
        for lingua, testo, premessa, primato in (
                ("it", "chi siete? cosa e' Bookin VIP?", "commissioni", "del mercato"),
                ("en", "who are you? what is Bookin VIP?", "commission", "in the market")):
            with self.subTest(lingua=lingua):
                s, c = self.g("POST", "/api/chatbot", {"testo": testo, "lang": lingua})
                self.assertEqual((200, "chisiamo"), (s, c.get("intento")), c)
                risposta = str(c.get("risposta"))
                self.assertIn(premessa, risposta)
                self.assertNotIn(primato, risposta)

    def test_il_desk_spiega_come_funziona(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "come funziona? come pago?", "lang": "it"})
        self.assertEqual(200, s, c)
        r = str(c.get("risposta"))
        self.assertIn("FIRMATO", r, "manca il prezzo firmato: %r" % (r,))
        self.assertIn("voucher", r.lower(), "manca il voucher col PIN: %r" % (r,))
        self.assertIn("GARANZIA", r, "manca l'escrow: %r" % (r,))

    def test_il_desk_contatto_non_inventa_email(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "come vi contatto? mi serve assistenza", "lang": "it"})
        self.assertEqual(200, s, c)
        r = str(c.get("risposta"))
        self.assertEqual("contatto", c.get("intento"), "intento sbagliato: %r" % (c,))
        self.assertNotIn("@", r, "il desk ha inventato un indirizzo: %r" % (r,))

    def test_chi_e_in_difficolta_riceve_le_strade_vere_e_nessuna_promessa(self):
        """Voce 416: la chat non registra e non avvisa nessuno, ma prometteva che la richiesta
        «arriva a chi la puo' risolvere»; e a chi restava fuori dalla porta rispondeva altro.
        Ogni frase si prova dalla home e dalla scheda di un alloggio."""
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        ore = str(FINESTRA_ORE_DEFAULT)
        attese = {
            "it": (("automatico", "nessuna persona", "voucher", "Segnala un problema",
                    ore + " ore", "Contatti", "112"), "risolvere"),
            "en": (("automatic", "nobody", "voucher", "Report a problem",
                    ore + " hours", "Contact", "112"), "whoever can solve")}
        frasi = {
            "it": ("come vi contatto? mi serve assistenza", "non riesco a entrare in casa",
                   "l'host non risponde", "la porta \u00e8 chiusa a chiave: sono chiuso fuori",
                   "le chiavi non funzionano", "ho un problema con la casa",
                   "c\u2019\u00e8 un problema in bagno", "voglio fare un reclamo", "\u00e8 un'emergenza",
                   "la chiave non apre", "la porta non si apre", "sono bloccato fuori dalla casa",
                   "voglio parlare con una persona", "ho bisogno di aiuto", "mi avete truffato",
                   "c'\u00e8 una fuga di gas"),
            "en": ("I need customer service", "I can\u2019t get in", "we are locked out",
                   "the host is not answering", "the key is not working", "the key does not work",
                   "the wifi isn't working", "there is a gas leak",
                   "I have a problem with the house", "this is an emergency",
                   "I want to make a complaint")}
        for lingua, testi in frasi.items():
            presenti, falsa = attese[lingua]
            for testo in testi:
                for slug in ("", "loft-desk"):
                    with self.subTest(testo=testo, slug=slug):
                        s, c = self.g("POST", "/api/chatbot",
                                      {"testo": testo, "lang": lingua, "slug": slug,
                                       "citta": "Roma"})
                        self.assertEqual((200, "contatto"), (s, c.get("intento")), c)
                        risposta = str(c.get("risposta"))
                        self.assertEqual([], [p for p in presenti if p not in risposta], risposta)
                        self.assertNotIn(falsa, risposta)
                        self.assertNotIn("@", risposta)
                        self.assertLess(len(risposta), 1000, "la rotta la taglierebbe")

    def test_le_frasi_di_difficolta_non_rubano_le_altre_domande(self):
        """L'altra direzione della voce 416: chi cerca o chiede non finisce ai contatti."""
        for testo, atteso in (
                ("cerco casa a Roma, \u00e8 urgente", "cerca"),
                ("nessun problema, mostrami le case", "cerca"),
                ("come funziona? come pago?", "come_funziona"),
                ("how does it work?", "come_funziona"),
                ("posso fidarmi?", "fiducia"),
                ("a che ora consegnate le chiavi?", "checkin"),
                ("se cancello, il rimborso?", "cancellazione"),
                ("is there a key box?", "checkin"), ("are pets ok?", "animali"),
                ("my cat, too", "animali"), ("Hi!", "saluto")):
            with self.subTest(testo=testo):
                self.assertEqual(atteso, classifica_intento(testo))

    def test_una_parola_corta_dentro_un_altra_non_conta(self):
        """Voce 416: «chiave» non e' «hi» e «bloccato» non e' «cat»."""
        for testo in ("la chiave gira a vuoto", "il riscaldamento \u00e8 bloccato", "petrolio in casa",
                      "monkeys on the roof"):
            with self.subTest(testo=testo):
                self.assertEqual("fallback", classifica_intento(testo))

    def test_chi_non_viene_capito_sa_dove_trovare_una_persona(self):
        """Voce 416: nessun elenco di frasi le prende tutte. Il «non ho capito» indica i Contatti."""
        for lingua, testo, pagina in (("it", "la caldaia perde acqua", "Contatti"),
                                      ("en", "water is leaking from the ceiling", "Contact")):
            for slug in ("", "loft-desk"):
                with self.subTest(lingua=lingua, slug=slug):
                    s, c = self.g("POST", "/api/chatbot",
                                  {"testo": testo, "lang": lingua, "slug": slug})
                    self.assertEqual((200, "fallback"), (s, c.get("intento")), c)
                    self.assertIn(pagina, str(c.get("risposta")))

    def test_con_la_citta_nella_barra_chi_ha_un_guaio_legge_prima_dove_scrivere(self):
        """Voce 416: con la citta' gia' nella barra ogni frase non capita diventa una ricerca. Le
        case restano, ma PRIMA si legge dove si trova una persona; chi cerca davvero non lo legge."""
        for lingua, pagina, guai, ricerca in (
                ("it", "pagina Contatti", ("la casa \u00e8 sporca", "ciao, manca l'acqua", "\u00e8 una truffa"),
                 "trovami una casa"),
                ("en", "Contact page", ("no hot water", "hello, nobody is here", "this is a scam"),
                 "find me a house")):
            for testo in guai + (ricerca,):
                with self.subTest(testo=testo):
                    _s, c = self.g("POST", "/api/chatbot",
                                   {"testo": testo, "lang": lingua, "citta": "Roma"})
                    risposta = str(c.get("risposta"))
                    if testo == ricerca:
                        self.assertNotIn(pagina, risposta)
                    else:
                        self.assertIn(pagina, risposta)
                    if c.get("intento") == "cerca":
                        self.assertIn("Loft del Desk", risposta)
                        self.assertLess(risposta.find(pagina), risposta.index("Loft del Desk"))
                        self.assertEqual(["loft-desk"], [x["slug"] for x in c["lista"]])
                    self.assertLess(len(risposta), 1000, "la rotta la taglierebbe")

    def test_il_desk_spiega_la_tassa(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "c'e' la tassa di soggiorno?", "lang": "it"})
        self.assertEqual(200, s, c)
        r = str(c.get("risposta"))
        self.assertEqual("tassa", c.get("intento"), "intento sbagliato: %r" % (c,))
        self.assertIn("totale", r.lower(), "la tassa non parla del totale vero: %r" % (r,))

    def test_il_desk_risponde_su_cancellazione_dalla_home(self):
        s, c = self.g("POST", "/api/chatbot",
                      {"testo": "se cancello, il rimborso?", "lang": "it"})
        self.assertEqual(200, s, c)
        r = str(c.get("risposta"))
        self.assertEqual("cancellazione", c.get("intento"), "intento sbagliato: %r" % (c,))
        self.assertIn("checkout", r.lower(),
                      "la cancellazione non rimanda al checkout vero: %r" % (r,))


class TestIlMicrofonoNelPannelloChat(unittest.TestCase):
    """Il dittamo vocale anche nel PANNELLO della chat (2026-09-22, ordine del
    fondatore: stile WhatsApp). Guardia di SORGENTE su deploy/index.html: il tasto
    sta nel form della chat (fra l'input e Invia), SPARISCE dove il browser non
    sa dettare (niente bottoni finti), cio' che dettato finisce nell'input della
    chat, e il suo titolo e' tradotto in 8 lingue come tutto il resto della chat."""

    @classmethod
    def setUpClass(cls):
        import os
        cls.src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "deploy", "index.html"), encoding="utf-8").read()

    def test_il_tasto_sta_nel_form_fra_input_e_invia(self):
        i_input = self.src.index('id="cbInput"')
        i_voce = self.src.index('id="cbVoce"')
        i_manda = self.src.index('id="cbManda"')
        self.assertLess(i_input, i_voce,
                        "il microfono non sta dopo l'input della chat")
        self.assertLess(i_voce, i_manda,
                        "il microfono non sta prima del tasto Invia")

    def test_senza_web_speech_il_tasto_non_esiste(self):
        self.assertIn("document.getElementById('cbVoce')", self.src,
                      "il tasto non e' cablato col gestore letterale")
        self.assertIn("bv.style.display='none'", self.src,
                      "senza Web Speech API il tasto resta visibile: bottone finto")

    def test_la_dettatura_riempie_linput_della_chat(self):
        self.assertIn("inp.value=(inp.value?inp.value.trim()+' ':'')+d", self.src,
                      "la dettatura non scrive nell'input della chat")

    def test_il_titolo_del_tasto_e_tradotto_in_otto_lingue(self):
        from fase83_server import ETICHETTE_UI
        voci = ETICHETTE_UI.get("chat_voce_title", {})
        mancanti = [l for l in ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
                    if not str(voci.get(l, "")).strip()]
        self.assertEqual([], mancanti, "lingue senza titolo del microfono: %r" % (mancanti,))

    def test_la_dettatura_morta_si_fa_vedere_in_chat(self):
        # 2026-09-22, fondatore in produzione: «clicco sul microfono ma non funziona».
        # Il permesso negato (misurato: onerror not-allowed) veniva ingoiato in
        # silenzio da r.onerror=r.onend: zero feedback per l'ospite.
        self.assertIn("voceAvvisa(", self.src,
                      "manca l'avviso visibile quando la dettatura muore")
        self.assertIn("chat_voce_no_perm", self.src,
                      "manca il messaggio per il microfono bloccato")
        self.assertNotIn("r.onerror=r.onend", self.src,
                         "la dettatura torna a ingoiare gli errori in silenzio")

    def test_gli_avvisi_della_dettatura_sono_in_otto_lingue(self):
        from fase83_server import ETICHETTE_UI
        for chiave in ("chat_voce_no", "chat_voce_no_perm"):
            voci = ETICHETTE_UI.get(chiave, {})
            mancanti = [l for l in ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
                        if not str(voci.get(l, "")).strip()]
            self.assertEqual([], mancanti,
                             "%s senza lingue: %r" % (chiave, mancanti))


if __name__ == "__main__":
    unittest.main()
