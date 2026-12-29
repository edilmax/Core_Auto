"""Test rotte /api/messaggi (fase113 cablato nel server fase83). Puro via gestisci."""
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import unittest
from datetime import datetime, timezone

from fase57_vetrina import SchedaAlloggio
from fase83_server import crea_router, pagina_voucher_html
from fase113_messaggistica import crea_messaggistica
from fase185_testi_legali import ANNI_CONSERVAZIONE_CHAT
from fase187_fuso_orario import giorno_e_ora


class Sys:
    attivo = True

    def __init__(self, con_msg=True):
        self.registro_host = None
        self.messaggistica = None
        if con_msg:
            self.messaggistica = crea_messaggistica(":memory:")
            self.messaggistica.inizializza_schema()


H = {"X-Host-Key": "k"}


class TestMessaggiEndpoint(unittest.TestCase):
    def _router(self, con_msg=True):
        return crea_router(Sys(con_msg), host_key="k")

    def test_invia_e_thread(self):
        r = self._router()
        s, c = r.gestisci("POST", "/api/messaggi", {},
                          json.dumps({"prenotazione_id": "REF1", "guest_id": "g@x.it",
                                      "testo": "A che ora il check-in?"}), H)
        self.assertEqual(s, 201)
        s2, c2 = r.gestisci("GET", "/api/messaggi", {"prenotazione_id": "REF1"}, None, H)
        self.assertEqual(s2, 200)
        self.assertEqual(len(c2["messaggi"]), 1)
        self.assertEqual(c2["messaggi"][0]["mittente"], "host")

    def test_maschera_pii(self):
        r = self._router()
        r.gestisci("POST", "/api/messaggi", {},
                   json.dumps({"prenotazione_id": "R", "guest_id": "g@x.it",
                               "testo": "scrivimi a mario@gmail.com"}), H)
        c = r.gestisci("GET", "/api/messaggi", {"prenotazione_id": "R"}, None, H)[1]
        self.assertNotIn("mario@gmail.com", c["messaggi"][0]["testo"])

    def test_unauth(self):
        s, _ = self._router().gestisci("POST", "/api/messaggi", {}, "{}", {})
        self.assertEqual(s, 401)

    def test_gated_senza_modulo(self):
        s, c = crea_router(Sys(con_msg=False), host_key="k").gestisci(
            "POST", "/api/messaggi", {}, "{}", H)
        self.assertEqual(s, 503)

    def test_campi_invalidi(self):
        s, _ = self._router().gestisci("POST", "/api/messaggi", {},
                                       json.dumps({"prenotazione_id": "R"}), H)
        self.assertEqual(s, 422)


class TestLaChatEDellaPrenotazioneEDelSuoHost(unittest.TestCase):
    """V1 della busta 6 (Compito 50, 2026-10-05): `POST /api/messaggi` prendeva prenotazione e
    guest_id dal corpo senza controllare niente, e `fase113.thread` restituisce un thread VUOTO se
    anche una sola riga ha un partecipante diverso. Una riga con guest_id diverso da 'ospite' --
    anche scritta per sbaglio dall'host della prenotazione nel modulo manuale del pannello --
    toglieva la chat all'ospite e all'arbitro e spegneva `_subentro_per_disaccordo`: la garanzia
    si sbloccava da sola e i soldi andavano all'host malgrado il disaccordo scritto. E un host
    estraneo che conosceva un riferimento scriveva nella chat di una prenotazione non sua.
    Sistema vero, due host veri, la prenotazione vera (il pendente) dell'host A."""

    CHECKIN = 1_800_000_000

    def setUp(self):
        import shutil
        import tempfile
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"m" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db",
            db_messaggi=f"{d}/m.db", db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db",
            db_payout=f"{d}/y.db", db_pendenti=f"{d}/p.db", file_referral=f"{d}/ref.json"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak")
        a = self.sis.registro_host.registra("a@host.it", "password-a-1", accetta_termini=True)
        b = self.sis.registro_host.registra("b@host.it", "password-b-1", accetta_termini=True)
        self.assertTrue(a.ok and b.ok)
        self.hid_a, self.tok_a, self.tok_b = a.host_id, a.token, b.token
        self.assertTrue(self.sis.pagamenti_pendenti.registra(
            "RIF-A", alloggio_id="casa-di-a", check_in="2027-03-01", check_out="2027-03-03",
            host_id=self.hid_a))
        self.msg = self.sis.messaggistica

    def _post(self, tok, corpo):
        return self.r.gestisci("POST", "/api/messaggi", {}, json.dumps(corpo),
                               {"X-Host-Token": tok})

    def test_L_HOST_DELLA_PRENOTAZIONE_NON_PUO_SVUOTARE_LA_CHAT_DELL_OSPITE(self):
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "la doccia non va"))
        s, _ = self._post(self.tok_a, {"prenotazione_id": "RIF-A", "guest_id": "mario",
                                       "testo": "non e' vero"})
        self.assertEqual(201, s)
        testi = [m["testo"] for m in self.msg.thread("RIF-A", "ospite")]
        self.assertIn("la doccia non va", testi)      # l'ospite e l'arbitro la vedono ancora
        self.assertIn("non e' vero", testi)           # e vedono anche la risposta dell'host

    def test_IL_SUBENTRO_PER_DISACCORDO_RESTA_ACCESO(self):
        import fase83_server as S
        self.assertTrue(self.sis.garanzia.apri("RIF-A", 17000, alloggio_id="casa-di-a",
                                               ora_checkin_ts=self.CHECKIN))
        self.msg._now = lambda: self.CHECKIN + 3600
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "la doccia non va"))
        self.msg._now = lambda: self.CHECKIN + 7200
        s, _ = self._post(self.tok_a, {"prenotazione_id": "RIF-A", "guest_id": "mario",
                                       "testo": "non e' vero"})
        self.assertEqual(201, s)
        self.assertEqual(["RIF-A"], S._subentro_per_disaccordo(
            self.sis, ora_ts=self.CHECKIN + 24 * 3600 + 60))
        self.assertEqual("contestato", self.sis.garanzia.stato("RIF-A")["stato"])

    def test_UN_ALTRO_HOST_NON_SCRIVE_NELLA_CHAT_DI_UNA_PRENOTAZIONE_NON_SUA(self):
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "ciao"))
        s, _ = self._post(self.tok_b, {"prenotazione_id": "RIF-A", "guest_id": "ospite",
                                       "testo": "paga qui"})
        self.assertEqual(403, s)
        self.assertEqual(["ciao"], [m["testo"] for m in self.msg.thread("RIF-A", "ospite")])
        self.assertEqual(["ciao"], [m["testo"] for m in self.msg.thread("RIF-A", self.hid_a)])

    def test_UN_ALTRO_HOST_NON_LEGGE_LA_CHAT_DI_UNA_PRENOTAZIONE_NON_SUA(self):
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "ciao"))
        s, c = self.r.gestisci("GET", "/api/messaggi", {"prenotazione_id": "RIF-A"}, None,
                               {"X-Host-Token": self.tok_b})
        self.assertEqual(403, s)
        self.assertNotIn("messaggi", c)

    def test_UNA_PRENOTAZIONE_CHE_NON_ESISTE_NON_HA_CHAT(self):
        s, _ = self._post(self.tok_a, {"prenotazione_id": "NON-ESISTE", "guest_id": "ospite",
                                       "testo": "ciao"})
        self.assertEqual(404, s)
        s, _ = self.r.gestisci("GET", "/api/messaggi", {"prenotazione_id": "NON-ESISTE"}, None,
                               {"X-Host-Token": self.tok_a})
        self.assertEqual(404, s)

    def test_SE_IL_PADRONE_NON_SI_PUO_LEGGERE_SI_NEGA(self):
        # D19: lo stato «impossibile» costruito a mano -- il catalogo che non risponde.
        def _guasto(*_a, **_k):
            raise RuntimeError("catalogo giu'")
        self.sis.catalogo.host_di_alloggio = _guasto
        # 20/11 (variante del punto (1)): si nega ancora, ma col VERO motivo -- l'archivio non
        # risponde, riprova (503) -- e non «non e' tua» a chi la chat ce l'ha davvero; il
        # registro dice codice e prenotazione
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, c = self._post(self.tok_a, {"prenotazione_id": "RIF-A", "guest_id": "ospite",
                                           "testo": "ciao"})
        self.assertEqual((503, "storage_non_disponibile"), (s, c.get("errore")))
        self.assertTrue(any("codice: proprietario_non_verificabile" in r and "RIF-A" in r
                            for r in reg.output), reg.output)
        self.assertEqual([], self.msg.thread("RIF-A", self.hid_a))

    def test_SENZA_UN_PADRONE_LEGGIBILE_NESSUN_HOST_ENTRA(self):
        # il pendente senza host_id (come in V7) su un annuncio che il catalogo non conosce
        self.assertTrue(self.sis.pagamenti_pendenti.registra(
            "RIF-ORFANO", alloggio_id="casa-sparita", check_in="2027-03-01",
            check_out="2027-03-03", host_id=""))
        for tok in (self.tok_a, self.tok_b):
            s, _ = self._post(tok, {"prenotazione_id": "RIF-ORFANO", "guest_id": "ospite",
                                    "testo": "ciao"})
            self.assertEqual(403, s)

    def test_IL_PADRONE_SI_RILEGGE_DALL_ANNUNCIO(self):
        # il pendente non porta il padrone, l'annuncio si': decide l'annuncio
        self.assertTrue(self.sis.pagamenti_pendenti.registra(
            "RIF-X", alloggio_id="casa-di-a", check_in="2027-03-01", check_out="2027-03-03",
            host_id=""))
        self.sis.catalogo.host_di_alloggio = \
            lambda slug: self.hid_a if slug == "casa-di-a" else None
        s, _ = self._post(self.tok_a, {"prenotazione_id": "RIF-X", "guest_id": "ospite",
                                       "testo": "ciao"})
        self.assertEqual(201, s)
        s, _ = self._post(self.tok_b, {"prenotazione_id": "RIF-X", "guest_id": "ospite",
                                       "testo": "ciao"})
        self.assertEqual(403, s)

    def test_IL_PADRONE_SCRIVE_E_LEGGE_LA_SUA_CHAT(self):
        s, _ = self._post(self.tok_a, {"prenotazione_id": "RIF-A", "guest_id": "ospite",
                                       "testo": "benvenuto"})
        self.assertEqual(201, s)
        s, c = self.r.gestisci("GET", "/api/messaggi", {"prenotazione_id": "RIF-A"}, None,
                               {"X-Host-Token": self.tok_a})
        self.assertEqual(200, s)
        self.assertEqual(["benvenuto"], [m["testo"] for m in c["messaggi"]])


class TestOgniMessaggioDiceIlGiornoEL_Ora(unittest.TestCase):
    """Voce 306. Il fondatore, 23/12: «la chat non mette sia per me e l'ospite data e ora, e' una
    prova se qualcosa va storto e noi ci tuteliamo». L'ora era nell'archivio e nessuna delle tre
    pagine la scriveva; dalla cinquantunesima in poi le conversazioni sparivano dal pannello
    dell'host senza dirlo, e un archivio illeggibile sembrava «nessuno ti ha scritto»."""

    CHECKIN = TestLaChatEDellaPrenotazioneEDelSuoHost.CHECKIN
    setUp = TestLaChatEDellaPrenotazioneEDelSuoHost.setUp
    # la stessa ora di Roma d'estate e d'inverno: due istanti UTC diversi
    ESTATE = int(datetime(2026, 7, 1, 12, 5, tzinfo=timezone.utc).timestamp())
    INVERNO = int(datetime(2026, 12, 29, 13, 5, tzinfo=timezone.utc).timestamp())

    def _casa(self, fuso):
        self.sis.catalogo.pubblica(SchedaAlloggio(
            host_id=self.hid_a, slug="casa-di-a", titolo="Casa di A", citta="Roma",
            prezzo_notte_cents=10000, capacita=2, fuso=fuso))

    def _due_messaggi(self):
        for ora, chi, testo in ((self.ESTATE, "ospite", "arrivo tardi"),
                                (self.INVERNO, self.hid_a, "va bene")):
            self.msg._now = lambda ora=ora: ora
            self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", chi, testo))

    def _voucher(self):
        return self.sis.firma.codifica({"tipo": "voucher", "riferimento": "RIF-A",
                                        "alloggio_id": "casa-di-a", "check_in": "2027-03-01",
                                        "check_out": "2027-03-03"})

    def _nelle_tre_pagine(self):
        """{pagina: le ore di ogni messaggio}, dalle tre rotte vere."""
        esiti = {}
        for pagina, rotta, domanda, chiave in (
                ("ospite", "/api/voucher/messaggi", {"voucher_token": self._voucher()}, {}),
                ("host", "/api/messaggi", {"prenotazione_id": "RIF-A"}, {"X-Host-Token": self.tok_a}),
                ("admin", "/api/admin/messaggi", {"riferimento": "RIF-A"}, {"X-Admin-Key": "ak"})):
            s, c = self.r.gestisci("GET", rotta, domanda, None, chiave)
            self.assertEqual(200, s, (pagina, c))
            esiti[pagina] = [m.get("quando") for m in c["messaggi"]]
        return esiti

    def test_LA_STESSA_ORA_NELLE_TRE_PAGINE_ED_E_QUELLA_DELLA_CASA(self):
        self._casa("Europe/Rome")
        self._due_messaggi()
        attese = ["2026-07-01 14:05 (Rome)", "2026-12-29 14:05 (Rome)"]
        self.assertEqual({"ospite": attese, "host": attese, "admin": attese},
                         self._nelle_tre_pagine())

    def test_SENZA_IL_FUSO_DELLA_CASA_L_ORA_E_UTC_E_LO_DICE(self):
        self._due_messaggi()                                 # la casa non e' nel catalogo
        attese = ["2026-07-01 12:05 (UTC)", "2026-12-29 13:05 (UTC)"]
        self.assertEqual({"ospite": attese, "host": attese, "admin": attese},
                         self._nelle_tre_pagine())

    def test_CON_LA_PRENOTAZIONE_ILLEGGIBILE_I_MESSAGGI_SI_LEGGONO_LO_STESSO(self):
        # D19: lo stato «impossibile» a mano. Chi decide sui soldi legge la chat, con l'ora in UTC.
        self._casa("Europe/Rome")
        self._due_messaggi()

        def _guasto(*_a, **_k):
            raise RuntimeError("archivio giu'")
        self.sis.pagamenti_pendenti.info = _guasto
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, c = self.r.gestisci("GET", "/api/admin/messaggi", {"riferimento": "RIF-A"}, None,
                                   {"X-Admin-Key": "ak"})
        self.assertEqual((200, ["2026-07-01 12:05 (UTC)", "2026-12-29 13:05 (UTC)"]),
                         (s, [m.get("quando") for m in c["messaggi"]]))
        self.assertTrue(any("codice: fuso_non_letto" in r and "RIF-A" in r
                            and "RuntimeError: archivio giu'" in r for r in reg.output), reg.output)

    def _conversazioni(self):
        return self.r.gestisci("GET", "/api/host/conversazioni", {}, None,
                               {"X-Host-Token": self.tok_a})

    def test_NESSUNA_CONVERSAZIONE_SPARISCE_DALL_ELENCO(self):
        self._casa("Europe/Rome")
        self.msg._now = lambda: self.INVERNO
        quante = 1200                                         # oltre ogni taglio «tondo»
        for i in range(quante):
            self.assertTrue(self.msg.invia("RIF-%04d" % i, self.hid_a, "ospite", "ospite", "ciao"))
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "la prima"))
        self.assertTrue(self.msg.invia("RIF-A", self.hid_a, "ospite", "ospite", "l'ultima"))
        s, c = self._conversazioni()
        self.assertEqual(200, s)
        viste = [x["prenotazione_id"] for x in c["conversazioni"]]
        self.assertEqual(["RIF-A"] + ["RIF-%04d" % i for i in reversed(range(quante))], viste)
        self.assertEqual([2] + [1] * quante, [x["messaggi"] for x in c["conversazioni"]])
        prima = c["conversazioni"][0]
        self.assertEqual(("l'ultima", 2, "2026-12-29 14:05 (Rome)", "Casa di A", "2027-03-01",
                          "2027-03-03"),
                         tuple(prima.get(k) for k in ("ultimo_testo", "messaggi", "quando",
                                                      "alloggio", "check_in", "check_out")))
        self.assertTrue(str(prima.get("codice")).startswith("BVIP-"), prima)

    def test_UN_ARCHIVIO_ILLEGGIBILE_NON_E_NESSUNA_CONVERSAZIONE(self):
        def _non_si_apre():
            raise RuntimeError("archivio giu'")
        for guasto in (_non_si_apre, lambda: sqlite3.connect(":memory:")):   # o si apre e non si legge
            self.msg._cf = guasto
            with self.subTest(guasto=guasto.__name__), \
                    self.assertLogs("core_auto.server", level="ERROR") as reg:
                s, c = self._conversazioni()
                self.assertEqual((503, {"errore": "storage_non_disponibile", "riprova": True}), (s, c))
                self.assertTrue(any("codice: conversazioni_illeggibili" in r and "Traceback" in r
                                    for r in reg.output), reg.output)

    # ── quello che si legge davvero nelle tre pagine ──────────────────────────────────────
    def _node(self, programma):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: i pezzi della pagina non si possono eseguire qui")
        e = subprocess.run([node, "-"], input=programma, capture_output=True,  # nosec B603  # noqa: S603
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, e.returncode, e.stderr[-900:])
        return json.loads(e.stdout)

    def _pezzo(self, testo, regola):
        trovati = re.findall(regola, testo)
        self.assertEqual(1, len(trovati), "PREMESSA: il pezzo %s non si trova" % regola)
        return trovati[0]

    BANCO = """const window = {}, nodi = {};
const document = {getElementById: id => nodi[id] || (nodi[id] = {style: {display: 'none'}, innerHTML: '', textContent: ''})};
const API = '', T = k => k, key = () => '', authHeaders = () => ({}), fraseErrore = c => c, codRete = e => '' + e;
const RISPOSTA = %s;
const getJson = async () => RISPOSTA, fetchTempo = async () => ({status: 200, json: async () => RISPOSTA});
"""
    MESSAGGI = {"messaggi": [
        {"mittente": "ospite", "testo": "arrivo <i>tardi</i>", "ts": 1, "quando": "2026-07-01 14:05 (Rome)"},
        {"mittente": "h", "testo": "va bene", "ts": 2, "quando": "<i>2026</i>"}]}

    @staticmethod
    def _pagina(nome):
        dove = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", nome)
        with open(dove, encoding="utf-8") as f:
            return f.read()

    def _scritto_nelle_pagine(self):
        comune = self._pagina("app.js")
        host, admin = self._pagina("host.html"), self._pagina("admin.html")
        self.sis.pagamenti_pendenti.conferma("RIF-A")         # la chat c'e' solo a pagamento avvenuto
        voucher = pagina_voucher_html(self.sis, self._voucher(), "it")
        banco = self.BANCO % json.dumps(self.MESSAGGI) + comune + "\nconst esc = window.BV.esc, escH = esc;\n"
        fine = "\n%s.then(() => console.log(JSON.stringify(nodi['%s'].innerHTML)));"
        return {
            "host": self._node(banco + "let CV_RIF = null;\n"
                               + self._pezzo(host, r"(?ms)^async function apriConv\(.*?^\}")
                               + fine % ("apriConv('RIF-A')", "cv_msgs")),
            "host, per riferimento": self._node(
                banco + self._pezzo(host, r"(?ms)^async function caricaThread\(.*?^\}")
                + "\nnodi.msg_pren = {value: 'RIF-A'};" + fine % ("caricaThread()", "msgThread")),
            "admin": self._node(banco + self._pezzo(admin, r"(?ms)^async function vediChat\(.*?^\}")
                                + fine % ("vediChat('RIF-A', 0)", "chat_0")),
            "ospite": self._node(self.BANCO % "null" + "const BVL = {};\n"
                                 + self._pezzo(voucher, r"function esc\(x\)\{.*?\}\);\}")
                                 + self._pezzo(voucher, r"(?s)function rendi\(ms\)\{.*?scrollHeight;\}")
                                 + "\nrendi(%s);console.log(JSON.stringify(nodi.chBox.innerHTML));"
                                 % json.dumps(self.MESSAGGI["messaggi"])),
        }

    def test_NESSUNA_VISTA_DELLA_CHAT_RESTA_FUORI_DA_QUESTE_PROVE(self):
        # chi aggiunge un posto dove si legge la chat lo aggiunge anche qui, se no nessuno lo guarda
        qui = os.path.dirname(os.path.abspath(__file__))
        viste = {}
        for dove in glob.glob(os.path.join(qui, "deploy", "*.*")) + glob.glob(os.path.join(qui, "fase*.py")):
            if dove.endswith((".html", ".js", ".py")):
                with open(dove, encoding="utf-8") as f:
                    quante = len(re.findall(r"/api/(?:admin/|voucher/)?messaggi\?", f.read()))
                if quante:
                    viste[os.path.basename(dove)] = quante
        self.assertEqual({"admin.html": 1, "host.html": 2, "fase83_server.py": 1}, viste)
        self.assertEqual(sum(viste.values()), len(self._scritto_nelle_pagine()))

    def test_LE_TRE_PAGINE_SCRIVONO_L_ORA_ACCANTO_AL_MESSAGGIO(self):
        for pagina, scritto in self._scritto_nelle_pagine().items():
            with self.subTest(pagina=pagina):
                self.assertIn("arrivo &lt;i&gt;tardi&lt;/i&gt;", scritto)
                self.assertIn("2026-07-01 14:05 (Rome)", scritto)
                self.assertIn("&lt;i&gt;2026", scritto)
                self.assertNotIn("<i>", scritto)

    def test_IN_OGNI_PAGINA_SI_CAPISCE_CHI_HA_SCRITTO(self):
        # chi guarda vede i suoi messaggi a destra e quelli dell'altro a sinistra, o legge i nomi
        attesi = {"host": ["left", "right"], "ospite": ["right", "left"], "admin": ["Cliente", "Host"],
                  "host, per riferimento": ["ospite", "tu"]}
        scritte = self._scritto_nelle_pagine()
        self.assertEqual(set(attesi), set(scritte))
        for pagina, scritto in scritte.items():
            with self.subTest(pagina=pagina):
                primo, trovato, secondo = scritto.partition("va bene")
                self.assertTrue(trovato, scritto)
                dell_ospite, trovato, dell_host = primo.partition("arrivo ")
                self.assertTrue(trovato, scritto)
                segni = r"text-align:\s*(left|right)|(Cliente|Host|ospite|tu):?</b>"
                self.assertEqual([[attesi[pagina][0]], [attesi[pagina][1]]],
                                 [[a or b for a, b in re.findall(segni, pezzo)]
                                  for pezzo in (dell_ospite, dell_host)], scritto)

    def test_L_ELENCO_DELL_HOST_DICE_QUANTE_NE_MANCANO_E_LE_APRE(self):
        righe = [{"prenotazione_id": "r%03d" % i, "codice": "BVIP-%04d" % i, "alloggio": "Casa <b>",
                  "check_in": "2027-03-01", "check_out": "2027-03-03", "messaggi": 7,
                  "ultimo_mittente": "ospite" if i else "h", "ultimo_testo": "ciao <i>%d</i>" % i,
                  "quando": "2026-12-29 14:05 (Rome)"} for i in range(63)]
        host = self._pagina("host.html")
        pezzo = self._pezzo(host, r"(?ms)^let CV_RIF=null.*?^async function caricaConversazioni\(.*?^\}")
        chiuso, aperto = self._node(
            self.BANCO % json.dumps({"conversazioni": righe}) + self._pagina("app.js")
            + "\nconst escH = window.BV.esc;\n" + pezzo + """
(async () => { await caricaConversazioni(); const prima = nodi.cv_lista.innerHTML;
  const tasto = /<button[^>]*onclick="([^"]+)"/.exec(prima);
  if (tasto) { await eval(tasto[1]); await new Promise(r => setTimeout(r, 0)); }
  console.log(JSON.stringify([prima, nodi.cv_lista.innerHTML])); })();""")
        self.assertEqual((50, 63), (chiuso.count("apriConv("), aperto.count("apriConv(")))
        self.assertIn("(13)", chiuso)                         # quante non si vedono, scritto
        self.assertNotIn("<button", aperto)
        for scritto in ("BVIP-0000", "Casa &lt;b&gt;", "2027-03-01", "2026-12-29 14:05 (Rome)", "7 msg",
                        "🏠 ciao &lt;i&gt;0&lt;/i&gt;", "👤 ciao &lt;i&gt;1&lt;/i&gt;"):
            self.assertIn(scritto, chiuso)
        self.assertNotIn("<i>", aperto)

    def test_SE_CADE_LA_RETE_L_ELENCO_LO_DICE(self):
        host = self._pagina("host.html")
        pezzo = self._pezzo(host, r"(?ms)^let CV_RIF=null.*?^async function caricaConversazioni\(.*?^\}")
        scritto = self._node(
            self.BANCO % "null" + self._pagina("app.js") + "\nconst escH = window.BV.esc;\n"
            + pezzo.replace("getJson(", "caduta(")
            + "\nasync function caduta(){ throw 'rete giu'; }"
            + "\ncaricaConversazioni().then(() => console.log(JSON.stringify(nodi.cv_lista.innerHTML)));")
        self.assertIn("rete giu", scritto)

    def test_UN_ISTANTE_ASSURDO_NON_FERMA_LA_CHAT(self):
        for ts, fuso, atteso in ((0, "Asia/Tokyo", "1970-01-01 09:00 (Tokyo)"),
                                 (0, "America/Argentina/Buenos_Aires", "1969-12-31 21:00 (Buenos Aires)"),
                                 (0, "Non/Esiste", "1970-01-01 00:00 (UTC)"),
                                 (0, None, "1970-01-01 00:00 (UTC)"),
                                 (0, "", "1970-01-01 00:00 (UTC)"),
                                 (10 ** 20, "Europe/Rome", ""), (None, "Europe/Rome", ""),
                                 (True, "Europe/Rome", ""), ("1", "Europe/Rome", "")):
            with self.subTest(ts=ts, fuso=fuso):
                self.assertEqual(atteso, giorno_e_ora(ts, fuso))

    def test_IL_PANNELLO_DICE_DOPO_QUANTO_LE_CHAT_SI_CANCELLANO(self):
        # lo stesso termine che applica il server e che promette l'informativa
        frasi = re.findall(r'cv_p:"([^"]*)"', self._pagina("host.html"))
        self.assertGreaterEqual(len(frasi), 2, "PREMESSA: le frasi del riquadro non si trovano")
        for frase in frasi:
            self.assertRegex(frase, r"\b%d (anni|years)\b" % ANNI_CONSERVAZIONE_CHAT)


if __name__ == "__main__":
    unittest.main()
