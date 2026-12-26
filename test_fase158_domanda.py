"""Test cold-start: domanda/waitlist (fase158) + Credito Fondatore riscattato nel concierge
con guardia floor (sconto finanziato dalla NOSTRA commissione, mai in perdita; host invariato).
"""
import contextlib
import json
import shutil
import tempfile
import unittest
from html import unescape

from fase59_concierge import FirmaQuote
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase158_domanda import crea_gestore_domanda, nome_citta
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (lotto D, 2026-10-10): il passato non si vende piu',
# e le date fisse di questo file si quotano con l'orologio del preventivo fermo al 1 gennaio 2026,
# prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()

SEG = b"d" * 32
HK = {"X-Host-Key": "hk"}


class TestDomandaModulo(unittest.TestCase):
    def setUp(self):
        self.d = crea_gestore_domanda(":memory:", firma=FirmaQuote(SEG))
        self.d.inizializza_schema()

    def test_registra_dedup_e_conta(self):
        self.assertTrue(self.d.registra("a@x.it", "Roma"))
        self.assertTrue(self.d.registra("a@x.it", "Roma"))      # dedup
        self.assertTrue(self.d.registra("b@x.it", "Roma"))
        self.assertTrue(self.d.registra("a@x.it", "Milano"))
        self.assertEqual(self.d.conta("Roma"), 2)
        self.assertEqual(self.d.conta(), 3)                     # 3 righe (a-Roma,b-Roma,a-Milano)
        self.assertEqual(self.d.per_citta()[0]["citta"], "roma")
        self.assertIn("a@x.it", self.d.email_citta("Roma"))

    def test_email_invalida_rifiutata(self):
        self.assertFalse(self.d.registra("non-email", "Roma"))
        self.assertFalse(self.d.registra("a@x.it", ""))

    def test_credito_token_firmato(self):
        tok = self.d.emette_credito_fondatore("a@x.it", "Roma")
        v = FirmaQuote(SEG).decodifica(tok)
        self.assertEqual(v["tipo"], "credito_fondatore")
        self.assertEqual(v["credito_cents"], 500)

    def test_senza_firma_o_email_o_citta_il_buono_non_nasce(self):
        """Ognuna delle tre basta da sola: senza citta' il buono sarebbe spendibile ovunque."""
        senza_firma = crea_gestore_domanda(":memory:", firma=None)
        senza_firma.inizializza_schema()
        for gestore, email, citta in ((senza_firma, "a@x.it", "Roma"), (self.d, "non-email", "Roma"),
                                      (self.d, "a@x.it", "  ")):
            with self.subTest(email=email, citta=citta):
                self.assertIsNone(gestore.emette_credito_fondatore(email, citta))

    def test_un_nome_di_citta_arriva_a_sessanta_lettere(self):
        self.assertEqual(nome_citta("R" * 60), "R" * 60)
        self.assertEqual((nome_citta("R" * 61), nome_citta("- '"), nome_citta(None)), ("", "", ""))


class TestIlBuonoPromessoEAncoraBuonoQuandoLaCittaApre(unittest.TestCase):
    """Il buono dura 180 giorni da quando ci si iscrive e l'email promette che lo si trovera'
    all'apertura: una citta' che apre dopo 180 giorni consegnava un buono gia' scaduto."""

    def setUp(self):
        from fase167_credito_single_use import crea_registro_crediti_usati
        self.cartella = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cartella, ignore_errors=True)
        self.ora = 1767225600
        self.usati = crea_registro_crediti_usati(self.cartella + "/u.db")
        self.usati.inizializza_schema()
        self.d = crea_gestore_domanda(self.cartella + "/d.db", firma=FirmaQuote(SEG),
                                      orologio=lambda: self.ora, usati=self.usati)
        self.d.inizializza_schema()

    def _emette(self):
        return self.d.emette_credito_fondatore("a@x.it", "Roma")

    @staticmethod
    def _id(token):
        return token.rsplit(".", 1)[-1]

    def test_quasi_scaduto_si_rinnova_e_quello_vecchio_non_vale_piu(self):
        from fase158_domanda import GIORNI_RESIDUI_MIN, GIORNI_VALIDITA
        primo = self._emette()
        self.ora += (GIORNI_VALIDITA - GIORNI_RESIDUI_MIN) * 86400
        self.assertEqual(self._emette(), primo)                     # ne restano 30 giusti: e' quello
        self.ora += 1
        nuovo = self._emette()
        self.assertNotEqual(nuovo, primo)
        self.assertEqual(FirmaQuote(SEG).decodifica(nuovo)["exp"],
                         self.ora + GIORNI_VALIDITA * 86400)
        self.assertTrue(self.usati.usato(self._id(primo)))          # un buono solo, mai due
        self.assertFalse(self.usati.usato(self._id(nuovo)))
        self.assertEqual(self._emette(), nuovo)

    def test_chi_lo_ha_speso_non_ne_riceve_un_altro_nemmeno_dopo_la_scadenza(self):
        from fase158_domanda import GIORNI_VALIDITA
        self.usati.consuma(self._id(self._emette()), "BVIP-1")
        self.assertIsNone(self._emette())
        self.ora += (GIORNI_VALIDITA + 1) * 86400
        self.assertIsNone(self._emette())

    def test_se_il_registro_dei_buoni_spesi_non_risponde_non_ne_nasce_un_altro(self):
        from fase158_domanda import GIORNI_VALIDITA
        self._emette()
        self.ora += (GIORNI_VALIDITA + 1) * 86400
        with mock.patch.object(self.usati, "consuma", side_effect=RuntimeError("giu'")):
            with self.assertRaises(RuntimeError):
                self._emette()

    def _venti_insieme(self, gesto):
        import threading
        via, visti = threading.Barrier(20), []

        def uno():
            via.wait()
            visti.append(gesto())
        fili = [threading.Thread(target=uno) for _ in range(20)]
        for f in fili:
            f.start()
        for f in fili:
            f.join()
        self.assertEqual(len(visti), 20)
        return visti

    def test_venti_richieste_nello_stesso_istante_un_buono_solo(self):
        from fase158_domanda import GIORNI_VALIDITA
        for giro, avanti in enumerate((0, GIORNI_VALIDITA + 1)):    # alla nascita e al rinnovo
            with self.subTest(giro=giro):
                self.ora += avanti * 86400
                self.assertEqual(len(set(self._venti_insieme(self._emette))), 1)

    def test_venti_salvataggi_dell_host_insieme_avvisano_una_volta_sola(self):
        self.d.registra("a@x.it", "Roma")
        self.d.registra("a@x.it", "Milano")
        visti = self._venti_insieme(lambda: self.d.segna_avvisato("a@x.it", " ROMA "))
        self.assertEqual(sorted(visti), [False] * 19 + [True])
        self.assertEqual(self.d.da_avvisare("Roma"), [])
        self.assertEqual(self.d.da_avvisare("Milano"), [("a@x.it", "")])    # l'altra citta' no
        self.d.registra("a@x.it", "Roma", lang="de")                # lo richiede: si avvisa ancora
        self.assertEqual(self.d.da_avvisare("Roma"), [("a@x.it", "de")])


class TestRiscattoNelConcierge(unittest.TestCase):
    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db",
            db_messaggi=f"{d}/m.db", db_domanda=f"{d}/dom.db", file_referral=f"{d}/ref.json",
            commissione_bps=1500))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        self.g("POST", "/api/host/pubblica", {
            "host_id": "demo", "slug": "casa", "titolo": "Casa", "citta": "Roma",
            "paese": "IT", "cin": "IT012034B4ABC1DEFG",
            "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
            "servizi": [], "immagini": []}, HK)
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
            "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, body=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {},
                               json.dumps(body) if body is not None else None, h or {})

    def _credito(self):
        s, c = self.g("POST", "/api/domanda", {"email": "a@x.it", "citta": "Roma"})
        self.assertEqual(s, 201)
        # REGOLA NUOVA (fondatore, 2026-09-23): la rotta NON emette crediti per una
        # citta' che ha GIA' alloggi (qui: casa e' pubblicata nel setUp). Il token per
        # provare lo sconto lo emette il gestore, con la stessa firma del sistema.
        self.assertEqual(c["credito_cents"], 0,
                         "credito emesso su citta' CON alloggi: regola 'solo quando non "
                         "ci sono alloggi' violata")
        return self.sis.domanda.emette_credito_fondatore("a@x.it", "roma")

    def test_credito_sconta_ospite_da_nostra_commissione(self):
        ct = self._credito()
        _, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": "2026-09-10", "check_out": "2026-09-12",
            "party": 1, "credito_token": ct})
        self.assertEqual(q["sconto_credito_cents"], 500)        # 5,00 applicati
        self.assertEqual(q["prezzo_guest_cents"], 19500)        # ospite paga -5
        self.assertEqual(q["netto_host_cents"], 17000)          # HOST INVARIATO (netto-15%)
        # la nostra presa = comm - sconto = 3000-500 = 2500 (> costi) -> nessuna perdita

    def test_floor_credito_non_applicato_se_niente_margine(self):
        # prenotazione piccola: la commissione non copre i costi -> sconto 0 (mai in perdita)
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
            "unita_totali": 1, "prezzo_netto_cents": 800})          # 8,00/notte
        ct = self._credito()
        _, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": "2026-09-20", "check_out": "2026-09-21",
            "party": 1, "fonte": "diretto", "credito_token": ct})
        self.assertEqual(q["sconto_credito_cents"], 0)          # protetti: niente sconto
        self.assertEqual(q["prezzo_guest_cents"], q["prezzo_netto_cents"])

    # ── IL BUONO E' INTERO DAL MINIMO IN SU (voce 317 c, deciso dal fondatore il 25/12/2026) ──
    def _preventivo(self, prezzo, credito=None, commissione_bps=0):
        """Una notte a `prezzo`, con la commissione di quell'host (zero nei primi mesi)."""
        self.sis.concierge._commissione_all = lambda n, *a: n * commissione_bps // 10000
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
            "unita_totali": 1, "prezzo_netto_cents": prezzo}, HK)
        corpo = {"alloggio_id": "casa", "check_in": "2026-09-10", "check_out": "2026-09-11",
                 "party": 1}
        if credito:
            corpo["credito_token"] = credito
        s, q = self.g("POST", "/api/concierge/quote", corpo)
        self.assertEqual(s, 200, q)
        self.assertEqual(q["prezzo_netto_cents"], prezzo)       # la premessa: e' quel prezzo
        return q

    def test_il_buono_e_intero_anche_con_l_host_a_commissione_zero(self):
        from fase158_domanda import CREDITO_FONDATORE_CENTS, MINIMO_CREDITO_CENTS
        for bps in (0, 300, 500, 800, 1000):
            for prezzo in (MINIMO_CREDITO_CENTS, 30000, 100000):
                with self.subTest(commissione_bps=bps, prezzo=prezzo):
                    senza = self._preventivo(prezzo, commissione_bps=bps)
                    con = self._preventivo(prezzo, self._credito(), bps)
                    self.assertEqual(con["sconto_credito_cents"], CREDITO_FONDATORE_CENTS)
                    self.assertEqual(con["totale_cents"],
                                     senza["totale_cents"] - CREDITO_FONDATORE_CENTS)
                    # il buono lo paghiamo noi: all'host non manca un centesimo
                    self.assertGreaterEqual(con["netto_host_cents"], senza["netto_host_cents"])

    def test_sotto_il_minimo_il_buono_non_sconta_niente(self):
        from fase158_domanda import MINIMO_CREDITO_CENTS
        for bps in (0, 1000):
            with self.subTest(commissione_bps=bps):
                q = self._preventivo(MINIMO_CREDITO_CENTS - 1, self._credito(), bps)
                self.assertEqual(q["sconto_credito_cents"], 0)
                self.assertEqual(q["prezzo_guest_cents"], q["prezzo_netto_cents"])

    def test_un_buono_di_citta_non_sconta_mai_piu_del_buono(self):
        """Il minimo di 200 euro e' calcolato su 5 euro di buono: un buono piu' grosso, anche
        firmato da noi, toglierebbe piu' di quanto incassiamo."""
        import time
        grosso = self.sis.firma.codifica({
            "tipo": "credito_fondatore", "email": "a@x.it", "citta": "roma", "valuta": "EUR",
            "credito_cents": 5000, "exp": int(time.time()) + 86400, "nonce": "grosso"})
        self.assertEqual(self._preventivo(30000, grosso)["sconto_credito_cents"], 500)

    def test_il_buono_vale_solo_nella_sua_citta(self):
        milano = self.sis.domanda.emette_credito_fondatore("a@x.it", "Milano")
        self.assertEqual(self._preventivo(30000, milano, 1000)["sconto_credito_cents"], 0)
        # maiuscole e spazi non cambiano la citta'
        roma = self.sis.domanda.emette_credito_fondatore("b@x.it", "  ROMA ")
        self.assertEqual(self._preventivo(30000, roma, 1000)["sconto_credito_cents"], 500)

    def test_se_lo_sconto_non_si_calcola_il_preventivo_esce_lo_stesso_e_si_scrive_perche(self):
        buono = self._credito()
        with mock.patch.object(self.sis.concierge, "_citta_all", side_effect=RuntimeError("giu'")), \
                self.assertLogs("core_auto.concierge", "WARNING") as righe:
            self.assertEqual(self._preventivo(30000, buono)["sconto_credito_cents"], 0)
        riga = [r for r in righe.records if "sconto_non_calcolato" in r.getMessage()]
        self.assertTrue(riga and riga[0].exc_info, "si legge anche l'errore, non solo che c'e' stato")

    def test_senza_citta_nessun_buono(self):
        for corpo in ({"email": "a@x.it"}, {"email": "a@x.it", "citta": "  "}):
            with self.subTest(corpo=corpo):
                s, c = self.g("POST", "/api/domanda", corpo)
                self.assertEqual(s, 201, c)                     # l'email si tiene lo stesso
                self.assertEqual(c["credito_cents"], 0)

    # ── SI PROMETTE SOLO IL BUONO CHE C'E' (voce 335 d) ──
    @contextlib.contextmanager
    def _posta(self):
        """La porta delle email al posto del fornitore: chi spedisce DENTRO la richiesta, senza
        passare dalla coda su disco, qui non si vede -- e se la posta fallisce l'avviso promesso
        si perde (la citta' apre una volta sola). -> elenco di (indirizzo, oggetto, html)"""
        from test_cold_start_flywheel import _FiloSubito
        partite = []
        with mock.patch.object(self.sis, "email_provider", mock.Mock(coda_email=None),
                               create=True), \
                mock.patch("fase83_server._FILO_AVVISI", _FiloSubito), \
                mock.patch("fase83_server._spedisci_email",
                           side_effect=lambda _prov, *a, **_k: partite.append(a[:3])):
            yield partite

    def _iscrivi(self, citta, lang="it", email=None):
        """(risposta, oggetto, html) di un'iscrizione, con la posta finta. Ogni volta una persona
        nuova, se non si dice chi: a una persona sola arrivano al massimo tre conferme l'ora."""
        self.persone = getattr(self, "persone", 0) + 1
        with self._posta() as partite:
            s, c = self.g("POST", "/api/domanda", {
                "email": email or "p%d@x.it" % self.persone, "citta": citta, "lang": lang})
        self.assertEqual(s, 201, c)
        self.assertEqual(len(partite), 1)
        return c, partite[0][1], partite[0][2]

    def test_l_email_e_la_pagina_promettono_il_buono_solo_se_e_nato_e_dicono_il_minimo(self):
        from fase158_domanda import CREDITO_FONDATORE_CENTS, MINIMO_CREDITO_CENTS
        buono, minimo = str(CREDITO_FONDATORE_CENTS // 100), str(MINIMO_CREDITO_CENTS // 100)
        visti = set()
        for lang in ("it", "en", "es", "fr", "de", "pt", "ja", "zh"):
            with self.subTest(lang=lang, buono=True):               # Napoli: nessun alloggio
                c, oggetto, html = self._iscrivi("Napoli", lang)
                self.assertEqual(c["credito_cents"], 500)
                for testo in (html, c["messaggio"]):
                    self.assertIn("Napoli", testo)
                    self.assertIn(buono, testo)
                    self.assertIn(minimo, testo)
                visti.add(html)
            with self.subTest(lang=lang, buono=False):              # Roma: la casa c'e' gia'
                c, oggetto, html = self._iscrivi("Roma", lang)
                self.assertEqual(c["credito_cents"], 0)
                for testo in (oggetto, html, c["messaggio"]):
                    self.assertIn("Roma", testo)
                    self.assertNotIn(buono, testo)
        self.assertEqual(len(visti), 8)                             # ognuno nella sua lingua

    def test_non_si_dice_sei_in_lista_a_chi_non_ricevera_mai_niente(self):
        """Seconda lettura del 25/12/2026: nella citta' gia' aperta l'avviso non parte (e' gia'
        aperta), e senza una citta' non sappiamo quando partire. «Sei in lista» era falso."""
        from fase83_server import ETICHETTE_UI
        for citta, chiave in (("Roma", "wl_gia_aperta_tpl"), ("", "wl_senza_citta")):
            for lang in ("it", "en", "es", "fr", "de", "pt", "ja", "zh"):
                with self.subTest(citta=citta, lang=lang):
                    c, oggetto, html = self._iscrivi(citta, lang)
                    giusta = ETICHETTE_UI[chiave][lang].replace("%s", citta)
                    self.assertEqual(c["messaggio"], giusta)
                    self.assertEqual(unescape(html), "<p>%s</p>" % giusta)
                    self.assertEqual(oggetto, giusta.rstrip(".。"))
                    self.assertNotIn(ETICHETTE_UI["wl_msg_tpl"][lang].split("%s")[0] or "リスト",
                                     c["messaggio"])

    def test_la_riga_del_buono_che_non_vale_dice_anche_la_scadenza_e_la_prenotazione_ferma(self):
        """Buono scaduto, o fermo su una prenotazione non pagata (30 minuti): tutte le condizioni
        scritte erano rispettate e il buono valeva zero, senza un perche'."""
        from fase83_server import ETICHETTE_UI
        detto = {"it": ("data", "non pagata"), "en": ("date", "unpaid"),
                 "es": ("fecha", "sin pagar"), "fr": ("date", "non payée"),
                 "de": ("Datum", "unbezahlten"), "pt": ("data", "não paga"),
                 "ja": ("期限", "未払い"), "zh": ("日期", "未付款")}
        for lang, parole in detto.items():
            for parola in parole:
                with self.subTest(lang=lang, parola=parola):
                    self.assertIn(parola, ETICHETTE_UI["buono_non_qui"][lang])

    def test_la_risposta_del_sito_non_consegna_il_buono_a_chi_scrive_l_indirizzo(self):
        """Revisione del 25/12/2026: chiunque scriveva l'email di un altro riceveva nella risposta
        il suo buono, e lo spendeva. Il buono arriva solo nella casella di posta di chi e' in lista;
        nemmeno l'email di conferma lo porta."""
        for giro in range(2):                                       # alla nascita, e gia' nato
            with self.subTest(giro=giro):
                c, _oggetto, html = self._iscrivi("Napoli", email="anna@x.it")
                self.assertEqual(c["credito_cents"], 500)           # la premessa: il buono c'e'
                buono = self.sis.domanda.emette_credito_fondatore("anna@x.it", "Napoli")
                for testo in (json.dumps(c), html):
                    self.assertNotIn(buono, testo)
                    self.assertNotIn(buono.rsplit(".", 1)[-1], testo)
                self.assertEqual(set(c), {"ok", "credito_cents", "messaggio"})

    def test_si_dice_prima_che_se_ne_usa_uno_solo_per_carta(self):
        """Il blocco «una carta, uno sconto» (25/9/2026) scatta DOPO il pagamento: chi ha due buoni
        e una carta sola pagava, e si vedeva rendere i soldi e rifiutare la prenotazione."""
        from fase83_server import ETICHETTE_UI
        lingue = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
        for lang in lingue:
            c, _o, html = self._iscrivi("Napoli", lang, lang + "@x.it")
            for testo in (c["messaggio"], html):
                self.assertIn(ETICHETTE_UI["buono_per_carta"][lang], unescape(testo))
        partite = self._apre_napoli()
        for lang in lingue:
            self.assertIn(ETICHETTE_UI["buono_per_carta"][lang], unescape(partite[lang + "@x.it"][1]))

    def test_nell_email_non_entra_niente_di_scritto_da_chi_si_iscrive_che_non_sia_una_citta(self):
        """Voce 337: l'indirizzo lo sceglie chi scrive, quindi quello che mette come citta'
        partirebbe dal nostro indirizzo verso chiunque: un link, anche senza HTML, e' uno spam."""
        for finta in ('<a href="https://x.example">Roma</a>', "https://x.example/vinci",
                      "vai su x.example", "Roma\nBcc: tutti", "chiama 899123456", "R" * 61):
            with self.subTest(citta=finta):
                c, oggetto, html = self._iscrivi(finta)
                for testo in (oggetto, html):
                    for pezzo in ("x.example", "<a ", "&lt;", "Bcc", "899", "RRR"):
                        self.assertNotIn(pezzo, testo)
                self.assertEqual(c["credito_cents"], 0)
        for vera in ("L'Aquila", "Reggio nell’Emilia", "Saint-Denis", "St. Moritz", "東京", "กรุงเทพ",
                     "Bolzano (BZ)"):
            with self.subTest(citta=vera):
                c, oggetto, _html = self._iscrivi(vera)
                self.assertIn(vera, oggetto)
                self.assertEqual(c["credito_cents"], 500)

    def test_la_pagina_per_gli_host_non_mostra_frasi_scritte_da_estranei(self):
        """La mappa della domanda e' pubblica: chi si iscriveva con «vinci su x.example» al posto
        della citta' ci scriveva la sua pubblicita'."""
        for n, citta in enumerate(("Napoli", "vinci su x.example")):
            self.g("POST", "/api/domanda", {"email": "p%d@x.it" % n, "citta": citta})
        s, c = self.g("GET", "/api/domanda/citta")
        self.assertEqual((s, [x["citta"] for x in c["citta"]]), (200, ["napoli"]))

    def test_una_persona_riceve_al_massimo_tre_conferme_in_un_ora(self):
        """Chi scrive l'indirizzo di un altro non lo riempie di posta; l'iscrizione resta."""
        with self._posta() as partite:
            for n, citta in enumerate(("Napoli", "Bari", "Lecce", "Torino", "Genova")):
                s, c = self.g("POST", "/api/domanda", {"email": " V@x.it", "citta": citta})
                self.assertEqual(s, 201, (n, c))
            self.assertEqual(len(partite), 3)
            self.g("POST", "/api/domanda", {"email": "altra@x.it", "citta": "Napoli"})
            self.assertEqual(len(partite), 4)                       # gli altri non c'entrano
        self.assertEqual(self.sis.domanda.conta(), 6)

    def test_da_un_solo_computer_non_si_iscrive_mezzo_mondo(self):
        """P3.23: nessun limite di frequenza. Largo apposta: dietro un indirizzo solo puo' esserci
        un'intera rete di telefoni."""
        da = {"X-Forwarded-For": "203.0.113.7"}
        esiti = [self.g("POST", "/api/domanda", {"email": "a%d@x.it" % n, "citta": "Napoli"},
                        da)[0] for n in range(40)]
        self.assertEqual(esiti[:30], [201] * 30)
        self.assertEqual(set(esiti[30:]), {429})
        s, _ = self.g("POST", "/api/domanda", {"email": "b@x.it", "citta": "Napoli"},
                      {"X-Forwarded-For": "203.0.113.8"})
        self.assertEqual(s, 201)

    def _apre_napoli(self, prezzo=30000):
        """La prima casa a Napoli: parte l'email «aperta» a chi era in lista.
        -> {indirizzo: (oggetto, html)}"""
        self.sis.concierge._commissione_all = lambda n, *a: 0
        with self._posta() as partite:
            s, c = self.g("POST", "/api/host/pubblica", {
                "host_id": "demo", "slug": "vesuvio", "titolo": "Vesuvio", "citta": "Napoli",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG", "descrizione": "x",
                "prezzo_notte_cents": prezzo, "capacita": 2, "servizi": [], "immagini": []}, HK)
        self.assertEqual(s, 201, c)
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "vesuvio", "da": "2026-09-01", "a": "2026-09-30",
            "unita_totali": 1, "prezzo_netto_cents": prezzo}, HK)
        self.assertEqual(len({a for a, _o, _h in partite}), len(partite))    # una a testa
        return {a: (oggetto, html) for a, oggetto, html in partite}

    def test_quando_la_citta_apre_l_email_porta_un_buono_che_sconta_davvero(self):
        """Dal messaggio al preventivo: lingua di chi si e' iscritto, minimo, scadenza, e il
        buono preso DAL LINK toglie 5 euro su quella casa."""
        import calendar
        import re
        import time
        from urllib.parse import unquote
        from fase158_domanda import GIORNI_VALIDITA
        lingue = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
        for lang in lingue:
            self._iscrivi("Napoli", lang, lang + "@x.it")
        partite, visti = self._apre_napoli(), set()
        self.assertEqual(sorted(partite), sorted(lang + "@x.it" for lang in lingue))
        for lang in lingue:
            with self.subTest(lang=lang):
                oggetto, html = partite[lang + "@x.it"]
                self.assertIn("Napoli", oggetto)
                for pezzo in ("Napoli", "200"):
                    self.assertIn(pezzo, html)
                # un link solo: chi apriva quello senza buono pagava il prezzo pieno, e niente glielo
                # diceva. Dopo il `#`: il buono non finisce nei registri di nessun server
                link, = [unescape(x) for x in re.findall(r'href="([^"]*)"', html)]
                self.assertIn("apri=vesuvio", link.split("#")[0])
                token = unquote(link.split("#credito=")[1])
                # l'ultimo giorno scritto vale tutto, anche dove finisce per ultimo (UTC-12)
                giorno, = re.findall(r"\d{4}-\d\d-\d\d", html)
                fine = calendar.timegm(time.strptime(giorno, "%Y-%m-%d")) + 36 * 3600
                exp = self.sis.firma.decodifica(token)["exp"]
                self.assertTrue(fine <= exp < fine + 86400, (giorno, exp))
                self.assertGreater(exp, time.time() + (GIORNI_VALIDITA - 1) * 86400)
                s, q = self.g("POST", "/api/concierge/quote", {
                    "alloggio_id": "vesuvio", "check_in": "2026-09-10",
                    "check_out": "2026-09-11", "party": 1, "credito_token": token})
                self.assertEqual((s, q.get("sconto_credito_cents")), (200, 500), q)
                visti.add(html.split("<a ")[0])                     # la frase, senza il link
        self.assertEqual(len(visti), 8)

    def test_un_buono_gia_speso_non_si_promette_di_nuovo(self):
        self._iscrivi("Napoli", email="a@x.it")
        buono = self.sis.domanda.emette_credito_fondatore("a@x.it", "Napoli")
        self.sis.credito_usati.consuma(buono.rsplit(".", 1)[-1], "BVIP-1")
        c, _o, html = self._iscrivi("Napoli", email="a@x.it")
        self.assertEqual(c["credito_cents"], 0)
        self.assertNotIn("200", html)
        _o, html = self._apre_napoli()["a@x.it"]
        self.assertIn("/alloggio/vesuvio", html)                    # la casa gliela si dice
        self.assertNotIn("credito=", html)
        self.assertNotIn("200", html)

    def test_il_preventivo_per_email_ha_lo_stesso_sconto_della_pagina(self):
        self._preventivo(30000)
        posta = mock.Mock()
        with mock.patch.object(self.sis, "email_provider", posta, create=True):
            s, c = self.g("POST", "/api/preventivo/email", {
                "email": "a@x.it", "alloggio_id": "casa", "check_in": "2026-09-10",
                "check_out": "2026-09-11", "party": 1, "lang": "it",
                "credito_token": self._credito()})
        self.assertEqual(s, 200, c)
        (_a, _o, html), _kw = posta.invia.call_args_list[-1]
        self.assertIn("300.00", html)                               # il prezzo
        self.assertIn("-5.00", html)                                # il buono, detto
        self.assertIn("295.00", html)                               # il totale
        self.assertIn("#credito=", html)                            # e il link lo riporta

    def test_se_il_catalogo_non_risponde_non_si_promette_niente(self):
        with mock.patch.object(self.sis.catalogo, "cerca", side_effect=RuntimeError("giu'")):
            with self.assertLogs("core_auto", level="WARNING") as righe:
                c, _oggetto, _html = self._iscrivi("Napoli")
        self.assertEqual(c["credito_cents"], 0)
        riga = [r for r in righe.records if "buono_non_emesso" in r.getMessage()]
        self.assertTrue(riga and riga[0].exc_info, "si legge anche il perche'")

    def test_una_lingua_che_non_abbiamo_diventa_italiano_e_non_un_errore(self):
        """Quella salvata qui decide in che lingua arriva l'email dell'apertura, mesi dopo."""
        for n, (lang, attesa) in enumerate((("de", "de"), ("xx", "it"), (["de"], "it"), (None, "it"))):
            with self.subTest(lang=lang):
                s, c = self.g("POST", "/api/domanda", {
                    "email": "l%d@x.it" % n, "citta": "Lecce %s" % "abcd"[n], "lang": lang})
                self.assertEqual(s, 201, c)
                self.assertEqual(self.sis.domanda.da_avvisare("Lecce %s" % "abcd"[n]),
                                 [("l%d@x.it" % n, attesa)])

    def test_i_link_delle_email_portano_al_sito_da_cui_partono(self):
        for base, atteso in (("https://copia.example", "https://copia.example"),
                             ("", "https://bookinvip.com")):
            with self.subTest(base=base), mock.patch.object(self.r, "_base_url", base):
                self.assertEqual(self.r._link_con_buono("t.1", apri="casa"),
                                 atteso + "/?apri=casa#credito=t.1")
                with self._posta() as partite:          # senza buono: il link e' l'annuncio
                    self.r._avvisa_lista(mock.Mock(**{
                        "da_avvisare.return_value": [("a@x.it", "it")],
                        "emette_credito_fondatore.return_value": None}),
                        self.sis.email_provider, "Napoli", "casa")
                self.assertIn('href="%s/alloggio/casa"' % atteso, partite[0][2])

    def test_la_chat_non_promette_un_buono_che_non_e_nato(self):
        for citta, nato in (("Napoli", True), ("Roma", False), ("", False)):
            with self.subTest(citta=citta):
                s, c = self.g("POST", "/api/chatbot", {"testo": "a@x.it", "citta": citta})
                self.assertEqual(s, 200, c)
                self.assertTrue(c.get("attesa_registrata"), c)      # la premessa
                self.assertEqual("5" in c["risposta"], nato, c["risposta"])
                self.assertEqual("200" in c["risposta"], nato, c["risposta"])
        _s, c = self.g("POST", "/api/chatbot", {"testo": "a@x.it", "citta": "Napoli", "lang": "de"})
        self.assertIn("Gutschein", c["risposta"])                   # nella lingua della pagina

    def test_la_chat_che_chiede_l_email_dice_prima_quanto_vale_il_buono_e_da_quanto(self):
        """Voce 317 (c): il minimo si legge PRIMA di lasciare l'email. La chat prometteva «un
        Credito di benvenuto per te», senza cifra ne' minimo."""
        for lang in ("it", "en"):
            for citta, promesso in (("Napoli", True), ("Roma", False)):
                with self.subTest(lang=lang, citta=citta):
                    s, c = self.g("POST", "/api/chatbot", {
                        "citta": citta, "testo": "trovami una casa / find me a home", "lang": lang})
                    self.assertEqual((s, c.get("intento")), (200, "cerca"), c)
                    self.assertEqual("lista" in c, not promesso)    # a Roma la casa c'e'
                    self.assertEqual(" 5 €" in c["risposta"], promesso, c["risposta"])
                    self.assertEqual(" 200 €" in c["risposta"], promesso, c["risposta"])

    def test_la_chat_non_promette_niente_se_il_catalogo_non_risponde(self):
        """`silent-failure-hunter`, 25/12/2026: un errore del catalogo diventava «ancora niente a
        Roma, ti avviso appena apriamo, con un buono», anche dove le case ci sono."""
        with mock.patch.object(self.sis.catalogo, "cerca", side_effect=RuntimeError("giu'")):
            s, c = self.g("POST", "/api/chatbot", {"citta": "Roma", "testo": "trovami una casa"})
        self.assertEqual((s, c.get("intento")), (200, "cerca"), c)
        self.assertNotIn("€", c["risposta"])
        self.assertNotIn("Ancora niente", c["risposta"])

    def test_dove_si_promette_il_buono_si_dice_che_vale_in_euro(self):
        """`_sconto_credito` sconta solo gli annunci in euro: chi apriva una casa in franchi
        leggeva tutte le condizioni, le rispettava, e il buono valeva zero."""
        from fase83_server import ETICHETTE_UI
        detto = {"it": "in euro", "en": "in euros", "es": "en euros", "fr": "en euros",
                 "de": "in Euro", "pt": "em euros", "ja": "ユーロ建て", "zh": "以欧元计价"}
        for lang, parole in detto.items():
            for chiave in ("buono_per_carta", "buono_non_qui"):
                with self.subTest(lang=lang, chiave=chiave):
                    self.assertIn(parole, ETICHETTE_UI[chiave][lang])

    def test_conta_domanda_prova_sociale(self):
        self._credito()
        s, c = self.g("GET", "/api/domanda/conta", q={"citta": "Roma"})
        self.assertEqual(s, 200)
        self.assertEqual(c["richieste"], 1)


class TestLeDateDellaListaDAttesaNONSonoCaselleDiTestoLibero(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    `POST /api/domanda` e' pubblica (nessuna autenticazione: fase83_server.py:7406). L'email
    ha un tetto a 254 (fase158_domanda.py:64) e la citta' a 120 (fase83_server.py:7425). Ma
    `check_in` e `check_out` passano GREZZI: `str(dati.get("check_in", ""))` a
    fase83_server.py:7427-7428, e `str(check_in or "")` a fase158_domanda.py:113. Nessuna
    pulizia, nessun tetto, nessun controllo che siano date. L'unico limite e' quello di
    nginx sul corpo intero: `client_max_body_size 1m` (deploy/nginx.casavip.conf:16).
    ⇒ due caselle di TESTO LIBERO fino a ~un milione di caratteri, da chiunque, salvate
    sotto un'email come chiave primaria — cioe' legate a una persona identificata — senza
    consenso e senza un termine di conservazione.

    Trovato il 2026-09-14 dal censimento delle 21 tabelle che il «cancellami» non tocca:
    e' la stessa forma per cui e' caduta la scheda di `domanda` — «non sono date, sono
    caselle». Qui si pretende il comportamento che il NOME della colonna promette: cio'
    che finisce in `check_in`/`check_out` ha la misura di una data, non di una lettera.
    """

    def setUp(self):
        import dataclasses
        import os
        self.dir = tempfile.mkdtemp()
        campi = {f.name: os.path.join(self.dir, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        self.sis = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=SEG, **campi))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        self.db = campi["db_domanda"]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_un_romanzo_in_check_in_non_viene_archiviato_come_se_fosse_una_data(self):
        import sqlite3
        lettera = ("Mario Rossi, via Verdi 12, Roma, tel 3331234567, allergico a " +
                   "x" * 30000)
        s, c = self.r.gestisci("POST", "/api/domanda", {},
                               json.dumps({"email": "lista@esempio.test", "citta": "Roma",
                                           "check_in": lettera, "check_out": lettera}), {})
        # La rotta puo' rifiutare (422) oppure accettare ripulendo: tutte e due vanno bene.
        # Quello che NON va bene e' archiviare la lettera intera.
        con = sqlite3.connect("file:%s?mode=ro" % self.db, uri=True)
        try:
            riga = con.execute("SELECT check_in, check_out FROM domanda "
                               "WHERE email='lista@esempio.test'").fetchone()
        finally:
            con.close()
        if s in (200, 201):
            self.assertIsNotNone(riga, "misura non valida: 200 ma nessuna riga archiviata")
        if riga is None:
            self.assertNotIn(s, (200, 201))
            return
        for nome, valore in (("check_in", riga[0]), ("check_out", riga[1])):
            self.assertLessEqual(
                len(valore or ""), 32,
                "`%s` ha archiviato %d caratteri di testo libero arrivato da una rotta "
                "pubblica senza autenticazione: non e' una data, e' una lettera legata a "
                "un'email. Risposta della rotta: %s %r" % (nome, len(valore or ""), s, c))
            self.assertNotIn("3331234567", valore or "",
                             "`%s` conserva un numero di telefono scritto nel campo della "
                             "data" % nome)


if __name__ == "__main__":
    unittest.main()
