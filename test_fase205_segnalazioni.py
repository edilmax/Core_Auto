"""Contatti e segnalazioni (fase205, voce 384): la pagina, il modulo pubblico, la decisione di una
persona, il fermo dell'annuncio, le email in 8 lingue. Dalla rotta vera, con archivi su file."""
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess  # nosec B404 - lancia solo node con lo script della pagina
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

import fase205_segnalazioni as f205
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
from fase185_testi_legali import GESTORE
from test_gatekeeper import server_a_riposo

QUI = os.path.dirname(os.path.abspath(__file__))
SEGN = {"tipo": "truffa", "dove": "https://bookinvip.com/?apri=casa-mare",
        "motivo": "La casa nelle foto e' la mia e non l'affitto.", "nome": "Ada Bianchi",
        "email": "ada@example.com", "buona_fede": True, "lang": "de"}
MOTIVO = "Le foto sono di un'altra casa: art. 640 c.p., annuncio ingannevole."


class TestArchivio(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.ora = [1_800_000_000]
        self.a = f205.crea_segnalazioni(self.d + "/s.db", orologio=lambda: self.ora[0])
        self.a.inizializza_schema()

    def test_gli_elementi_dell_articolo_16_servono_tutti(self):
        for campo, valore, errore in (
                ("tipo", "boh", "tipo_non_valido"), ("tipo", ["truffa"], "tipo_non_valido"),
                ("dove", "qui", "indirizzo_mancante"), ("dove", None, "indirizzo_mancante"),
                ("motivo", "x" * 19, "motivo_troppo_corto"),
                ("buona_fede", False, "buona_fede_richiesta"),
                ("buona_fede", "true", "buona_fede_richiesta"),
                ("nome", "A", "nome_non_valido"), ("email", "ada", "email_non_valida"),
                ("email", "", "email_non_valida")):
            with self.subTest(campo=campo, valore=valore):
                self.assertEqual({"errore": errore}, self.a.registra({**SEGN, campo: valore}))
        self.assertEqual([], self.a.elenco())
        # sul confine si passa: 5, 20 e 2 lettere bastano
        for campo, valore in (("motivo", "x" * 20), ("dove", "casa5"), ("nome", "Al")):
            with self.subTest(campo=campo, valore=valore):
                self.assertTrue(self.a.registra({**SEGN, campo: valore}).get("ok"))

    def test_per_l_abuso_di_minori_nome_ed_email_non_si_chiedono(self):
        """Art. 16.2.c. Ma un'email scritta male si dice: chi l'ha messa aspetta una risposta."""
        muta = {**SEGN, "tipo": "minori", "nome": "", "email": ""}
        self.assertEqual("", self.a.registra(muta)["email"])
        self.assertEqual({"errore": "email_non_valida"}, self.a.registra({**muta, "email": "x"}))

    def test_il_tetto_del_giorno_e_poi_si_riparte(self):
        with mock.patch.object(f205, "MAX_GIORNO", 2):
            for _ in range(2):
                self.assertTrue(self.a.registra(SEGN)["ok"])
            self.assertEqual({"errore": "riprova_piu_tardi"}, self.a.registra(SEGN))
            self.ora[0] += 86400
            self.assertTrue(self.a.registra(SEGN)["ok"])

    def test_una_decisione_sola_e_le_aperte_in_cima(self):
        primo = self.a.registra(SEGN)["id"]
        self.ora[0] += 10
        secondo = self.a.registra(SEGN)["id"]
        self.ora[0] += 10
        terzo = self.a.registra(SEGN)["id"]
        self.assertTrue(self.a.decidi(primo, "respinta", MOTIVO))
        self.assertFalse(self.a.decidi(primo, "accolta", "altro", "casa"))
        self.assertIsNone(self.a.fermo("casa"), "una decisione persa non ferma niente")
        self.assertEqual([secondo, terzo, primo], [r["id"] for r in self.a.elenco()])
        self.assertEqual(("respinta", MOTIVO),
                         tuple(self.a.una(primo)[k] for k in ("stato", "motivazione")))
        self.assertIsNone(self.a.una("SGN-NO"))

    def test_si_cancellano_le_decise_da_un_anno_e_il_fermo_resta(self):
        aperta, decisa = self.a.registra(SEGN)["id"], self.a.registra(SEGN)["id"]
        self.assertTrue(self.a.decidi(decisa, "accolta", MOTIVO, "casa-mare"))
        self.ora[0] += f205.GIORNI_CONSERVAZIONE * 86400
        self.assertEqual(0, self.a.cancella_scadute(), "al giorno esatto si tiene ancora")
        self.ora[0] += 1
        self.assertEqual(1, self.a.cancella_scadute())
        self.assertEqual([aperta], [r["id"] for r in self.a.elenco()])
        self.assertEqual(decisa, self.a.fermo("casa-mare"))
        self.a.libera("casa-mare")
        self.assertIsNone(self.a.fermo("casa-mare"))

    def test_una_segnalazione_cancellata_non_resta_nei_byte_del_file(self):
        """Nome ed email di chi segnala: «cancellata» vuol dire anche dal file e dal suo appoggio
        (-wal). Un'altra connessione resta aperta, come in produzione: senza, SQLite svuota il -wal
        da se' chiudendo l'ultima e la prova passerebbe anche senza il rimedio."""
        ident = self.a.registra({**SEGN, "email": "segreta-7f3a9c@example.com"})["id"]
        self.assertTrue(self.a.decidi(ident, "respinta", MOTIVO))
        altra = sqlite3.connect(self.d + "/s.db")
        self.addCleanup(altra.close)
        altra.execute("SELECT count(*) FROM segnalazioni").fetchall()
        self.ora[0] += f205.GIORNI_CONSERVAZIONE * 86400 + 1
        self.assertEqual(1, self.a.cancella_scadute())
        for suffisso in ("", "-wal"):
            with open(self.d + "/s.db" + suffisso, "rb") as f:
                self.assertNotIn(b"segreta-7f3a9c", f.read(), "rimasta nel file s.db" + suffisso)

    def test_in_memoria_funziona_come_su_file(self):
        """27/12: l'elenco si rompeva con l'archivio in memoria, quello di chi prova il pannello."""
        m = f205.crea_segnalazioni(":memory:")
        m.inizializza_schema()
        ident = m.registra(SEGN)["id"]
        self.assertEqual([ident], [r["id"] for r in m.elenco()])
        self.assertEqual(ident, m.una(ident)["id"])
        # il server risponde da un filo diverso da quello che ha aperto l'archivio
        letti = []
        filo = threading.Thread(target=lambda: letti.append(m.una(ident)["id"]))
        filo.start()
        filo.join()
        self.assertEqual([ident], letti)

    def test_un_archivio_rotto_solleva(self):
        self.a.registra(SEGN)
        with sqlite3.connect(self.d + "/s.db") as con:
            con.execute("DROP TABLE segnalazioni")
            con.execute("DROP TABLE annunci_fermi")
        con.close()
        for fare in (lambda: self.a.registra(SEGN), self.a.elenco, lambda: self.a.una("x"),
                     lambda: self.a.decidi("x", "accolta", MOTIVO), self.a.cancella_scadute,
                     lambda: self.a.fermo("x"), lambda: self.a.libera("x")):
            self.assertRaises(sqlite3.Error, fare)


class TestTestiEPagina(unittest.TestCase):
    def test_ogni_testo_in_otto_lingue_coi_segnaposto_giusti(self):
        for chiave, voci in f205.TESTI.items():
            with self.subTest(chiave=chiave):
                self.assertEqual(set(f205.LINGUE), set(voci))
                self.assertTrue(all(v.strip() for v in voci.values()))
                buchi = {tuple(re.findall(r"\{\w+\}", v)) for v in voci.values()}
                self.assertEqual(1, len(buchi), "segnaposto diversi fra le lingue")
        self.assertEqual(f205.TESTI["ok"]["en"], f205.testo("ok", "xx"))

    def test_la_pagina_dice_chi_siamo_e_ogni_campo_ha_la_sua_etichetta(self):
        for lng in f205.LINGUE:
            with self.subTest(lingua=lng):
                p = f205.pagina_contatti_html(lng, GESTORE)
                for dato in ("ragione_sociale", "indirizzo", "piva", "email"):
                    self.assertIn(GESTORE[dato], p)
                self.assertIn('<html lang="%s">' % lng, p)
                self.assertEqual([lng], re.findall(r'\?lang=(\w+)" aria-current="page"', p))
                # i testi del copione in soli caratteri ASCII: reggono qualunque codifica
                self.assertIn(json.dumps(f205.testo("err_campi", lng)), p)
                self.assertIn(str(f205.GIORNI_CONSERVAZIONE), p)
                self.assertNotRegex(p, r"\{giorni\}|%s|%%")
                campi = set(re.findall(r'<(?:input|select|textarea) id="(\w+)"', p))
                self.assertEqual({"tipo", "dove", "motivo", "nome", "email", "fede"}, campi)
                self.assertEqual(campi - {"fede"}, set(re.findall(r'<label for="(\w+)"', p)))
        self.assertNotIn("REA", p)
        self.assertIn("REA MB-1", f205.pagina_contatti_html("it", {**GESTORE, "rea": "MB-1"}))
        self.assertIn('<html lang="en">', f205.pagina_contatti_html("<x>", GESTORE))

    def test_la_pagina_vera_manda_il_modulo_e_dice_l_esito(self):
        """Il copione della pagina ESEGUITO (node), con risposte finte del server."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        prova = """
const pezzi = {}, el = i => pezzi[i] = pezzi[i] || {style: {}, value: i, checked: true, reset() { this.vuoto = 1; }};
const document = {getElementById: el}, location = {search: '?annuncio=https%%3A%%2F%%2Fx%%2Fcasa'};
let risposta, corpo; const fetch = async (u, o) => { corpo = [u, JSON.parse(o.body)];
  if (!risposta) throw Error('rete'); return {status: risposta, json: async () => ({id: 'SGN-1'})}; };
%s
(async () => { const letti = [];
  for (risposta of [201, 422, 429, 503, 0]) {
    await el('f').onsubmit({preventDefault() {}}); letti.push([el('esito').textContent, el('invia').disabled]);
  }
  console.log(JSON.stringify([letti, corpo, el('f').vuoto]));
})();"""
        for lng in f205.LINGUE:
            with self.subTest(lingua=lng):
                copione = re.search(r"<script>(.*)</script>",
                                    f205.pagina_contatti_html(lng, GESTORE), re.S).group(1)
                e = subprocess.run([node, "-e", prova % copione], capture_output=True,  # nosec B603  # noqa: S603
                                   text=True, encoding="utf-8", timeout=60)
                letti, corpo, vuoto = json.loads(e.stdout or "[0,0,0]")

                def t(chiave):
                    return f205.testo(chiave, lng)  # noqa: B023
                self.assertEqual([[t("ok").replace("{id}", "SGN-1"), False], [t("err_campi"), False]]
                                 + [[t("err_riprova"), False]] * 3, letti, e.stderr[-600:])
                self.assertEqual(["/api/segnalazioni", {
                    "tipo": "tipo", "dove": "https://x/casa", "motivo": "motivo", "nome": "nome",
                    "email": "email", "buona_fede": True, "lang": lng}], corpo)
                self.assertEqual(1, vuoto)


class TestRotte(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        # il server vero, acceso in una prova qui sotto, non deve uscire in rete
        spenta = mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0"})
        spenta.start()
        self.addCleanup(spenta.stop)
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo=self.d + "/c.db",
            db_inventario=self.d + "/i.db", db_registro_host=self.d + "/r.db",
            db_accettazioni=self.d + "/a.db", db_segnalazioni=self.d + "/s.db",
            email_alert="capo@example.com"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        self.sis.email_provider = object()
        self.posta = []
        p = mock.patch("fase83_server._spedisci_email",
                       lambda _p, a, o, c, t="", r="": self.posta.append((a, o, c, t)))
        p.start()
        self.addCleanup(p.stop)
        s, o = self.g("POST", "/api/host/registrazione", {
            "email": "host@example.com", "password": "password123", "accetta_termini": True,
            "accetta_clausole": True, "accetta_privacy": True, "lang": "fr",
            "versione": CONTRATTO_HOST_VERSIONE, "doc_sha256": doc_sha256()})
        self.assertEqual(201, s, o)
        self.host = {"X-Host-Token": o["token"]}
        s, o = self.pubblica("pubblicato")
        self.assertIn(s, (200, 201), o)
        self.posta.clear()

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def pubblica(self, stato=None):
        casa = {"slug": "casa-mare", "titolo": "Casa Mare", "citta": "Lyon", "paese": "FR",
                "prezzo_notte_cents": 9000, "capacita": 2}
        return self.g("POST", "/api/host/pubblica",
                      {**casa, "stato": stato} if stato else casa, self.host)

    def stato(self):
        return self.sis.catalogo.dettaglio_owner("casa-mare")["stato"]

    def segnala(self, **altro):
        return self.g("POST", "/api/segnalazioni", {**SEGN, **altro})

    def decidi(self, ident, esito="accolta", h=None, **altro):
        return self.g("POST", "/api/admin/segnalazioni/decidi",
                      {"id": ident, "esito": esito, "motivazione": MOTIVO, **altro},
                      h or {"X-Admin-Key": "ak"})

    def test_chi_segnala_ha_la_conferma_e_il_fondatore_lo_sa(self):
        s, o = self.segnala()
        self.assertEqual((201, True), (s, o.get("ok")), o)
        self.assertNotIn("email", o)
        (a1, o1, c1, _), (a2, o2, c2, _) = self.posta
        self.assertEqual(("ada@example.com", "Meldung %s eingegangen" % o["id"]), (a1, o1))
        self.assertIn(f205.testo("m_ricevuta", "de"), c1)
        self.assertEqual("capo@example.com", a2)
        self.assertIn(o["id"], o2)
        self.assertNotIn("ada@example.com", o2 + c2, "i dati di chi segnala restano nel pannello")
        s, e = self.g("GET", "/api/admin/segnalazioni", h={"X-Admin-Key": "ak"})
        self.assertEqual((200, [o["id"]]), (s, [r["id"] for r in e["segnalazioni"]]))

    def test_senza_email_nessuna_conferma_ma_il_fondatore_lo_sa(self):
        s, _ = self.segnala(tipo="minori", nome="", email="")
        self.assertEqual((201, ["capo@example.com"]), (s, [m[0] for m in self.posta]))

    def test_errori_chiari_e_niente_posta(self):
        self.assertEqual((422, {"errore": "motivo_troppo_corto"}), self.segnala(motivo="boh"))
        self.assertEqual(400, self.r.gestisci("POST", "/api/segnalazioni", {}, "{", {})[0])
        self.assertEqual(400, self.r.gestisci("POST", "/api/segnalazioni", {}, "[1]", {})[0])
        with mock.patch.object(f205, "MAX_GIORNO", 0):
            self.assertEqual((429, {"errore": "riprova_piu_tardi"}), self.segnala())
        self.assertEqual([], self.posta)

    def test_se_l_archivio_non_scrive_non_si_dice_ricevuta(self):
        def rotto(*_a, **_k):
            raise sqlite3.OperationalError("disk I/O error")
        for metodo, chiama in (
                ("registra", self.segnala), ("una", lambda: self.decidi("SGN-1")),
                ("elenco", lambda: self.g("GET", "/api/admin/segnalazioni",
                                          h={"X-Admin-Key": "ak"}))):
            with self.subTest(metodo=metodo), \
                    mock.patch.object(self.sis.segnalazioni, metodo, rotto), \
                    self.assertLogs("core_auto.server", "ERROR") as reg:
                self.assertEqual((503, {"errore": "service_unavailable"}), chiama())
            self.assertTrue(reg.records[-1].exc_info, "il registro deve dire anche il perche'")
        self.assertEqual([], self.posta)

    def test_con_la_posta_spenta_la_segnalazione_e_ricevuta_e_il_registro_lo_dice(self):
        self.sis.email_provider = None
        with self.assertLogs("core_auto.server", "ERROR") as reg:
            s, o = self.segnala()
        self.assertEqual((201, {"ok": True, "id": self.sis.segnalazioni.elenco()[0]["id"]}), (s, o))
        self.assertIn("codice: email_spenta", reg.output[-1])
        self.assertEqual([], self.posta)

    def test_cinque_all_ora_per_indirizzo(self):
        ip = {"X-Real-IP": "203.0.113.9"}
        with mock.patch.object(self.r, "_client_ip", lambda h: (h or {}).get("X-Real-IP", "")):
            esiti = [self.g("POST", "/api/segnalazioni", SEGN, ip)[0] for _ in range(6)]
            self.assertEqual([201] * 5 + [429], esiti)
            self.assertEqual(201, self.g("POST", "/api/segnalazioni", SEGN,
                                         {"X-Real-IP": "203.0.113.10"})[0])
        # tre conferme l'ora per casella: l'indirizzo lo scrive chiunque
        self.assertEqual(3, sum(m[0] == "ada@example.com" for m in self.posta))

    def test_accolta_l_annuncio_si_ferma_e_l_host_sa_perche(self):
        ident = self.segnala()[1]["id"]
        self.posta.clear()
        s, o = self.decidi(ident, sospendi="casa-mare")
        self.assertEqual((200, {"ok": True, "host_avvisato": True}, "sospeso"),
                         (s, o, self.stato()))
        (a1, o1, c1, _), (a2, o2, c2, _) = self.posta
        self.assertEqual(("ada@example.com", "Meldung %s: die Entscheidung" % ident), (a1, o1))
        self.assertIn(f205.testo("m_accolta", "de"), c1)
        self.assertEqual(("host@example.com", "Votre annonce « casa-mare » a été suspendue"), (a2, o2))
        self.assertIn(f205.testo("m_host", "fr"), c2.replace("&#x27;", "'"))
        for corpo in (c1, c2):
            self.assertIn("art. 640 c.p.", corpo)
        self.assertNotIn("Ada", c2, "l'host non riceve il nome di chi segnala")
        self.assertEqual((409, {"errore": "segnalazione_gia_decisa"}), self.decidi(ident))
        self.assertEqual(2, len(self.posta))

    def test_un_annuncio_fermato_lo_riattiva_solo_l_admin(self):
        """Prima bastava «Pubblica» nel pannello dell'host, e la sospensione non valeva niente."""
        self.decidi(self.segnala()[1]["id"], sospendi="casa-mare")
        fermo = (422, {"errore": "annuncio_fermato"})
        ripubblica = {"slug": "casa-mare", "stato": "pubblicato"}
        s, _ = self.g("POST", "/api/admin/alloggio_stato", {**ripubblica, "stato": "sospeso"},
                      {"X-Admin-Key": "ak"})
        self.assertEqual(200, s, "risospenderla dal pannello admin non toglie il fermo")
        self.assertEqual(fermo, self.g("POST", "/api/host/stato", ripubblica, self.host))
        self.assertEqual(fermo, self.pubblica("pubblicato"))
        self.assertIn(self.pubblica()[0], (200, 201), "correggere l'annuncio resta permesso")
        self.assertEqual("sospeso", self.stato())

        def rotto(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")
        for metodo, rotta, h in (("fermo", "/api/host/stato", self.host),
                                 ("libera", "/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
            with self.subTest(metodo=metodo), \
                    mock.patch.object(self.sis.segnalazioni, metodo, rotto), \
                    self.assertLogs("core_auto.server", "ERROR"):
                self.assertEqual((503, "sospeso"), (self.g("POST", rotta, ripubblica, h)[0],
                                                    self.stato()))
        with mock.patch.object(self.sis.segnalazioni, "fermo", rotto), \
                self.assertLogs("core_auto.server", "ERROR"):
            self.assertEqual((503, "sospeso"), (self.pubblica("pubblicato")[0], self.stato()))
        s, _ = self.g("POST", "/api/admin/alloggio_stato", ripubblica, {"X-Admin-Key": "ak"})
        self.assertEqual((200, "pubblicato"), (s, self.stato()))
        for st in ("sospeso", "pubblicato"):
            s, _ = self.g("POST", "/api/host/stato", {**ripubblica, "stato": st}, self.host)
            self.assertEqual((200, st), (s, self.stato()), "tolto il fermo, l'host comanda di nuovo")

    def test_il_fermo_di_una_casa_cancellata_non_cade_su_un_altro_host(self):
        """27/12, trovato dalla revisione: il fermo sta sull'indirizzo e resta quando la casa si
        cancella. Un altro host con lo stesso titolo prendeva quell'indirizzo e non pubblicava mai."""
        self.decidi(self.segnala()[1]["id"], sospendi="casa-mare")
        con = sqlite3.connect(self.d + "/c.db")
        with con:
            con.execute("DELETE FROM alloggi WHERE slug='casa-mare'")
        con.close()
        s, o = self.g("POST", "/api/host/pubblica", {
            "titolo": "Casa Mare", "citta": "Lyon", "paese": "FR", "prezzo_notte_cents": 9000,
            "capacita": 2, "stato": "pubblicato"}, self.host)
        self.assertIn(s, (200, 201), o)
        self.assertEqual("pubblicato", self.sis.catalogo.dettaglio_owner("casa-mare-2")["stato"])

    def test_se_l_host_non_si_raggiunge_il_pannello_lo_dice(self):
        ident = self.segnala()[1]["id"]
        with mock.patch.object(self.sis.registro_host, "info_host",
                               side_effect=sqlite3.OperationalError("x")), \
                self.assertLogs("core_auto.server", "ERROR") as reg:
            s, o = self.decidi(ident, sospendi="casa-mare")
        self.assertEqual((200, {"ok": True, "host_avvisato": False}, "sospeso"),
                         (s, o, self.stato()))
        self.assertTrue(reg.records[-1].exc_info, "il registro deve dire anche il perche'")

    def test_respinta_non_ferma_niente(self):
        ident = self.segnala()[1]["id"]
        self.posta.clear()
        self.assertEqual(200, self.decidi(ident, "respinta")[0])
        self.assertEqual("pubblicato", self.stato())
        self.assertEqual(["ada@example.com"], [m[0] for m in self.posta])
        self.assertIn(f205.testo("m_respinta", "de"), self.posta[0][2])
        # chi non ha lasciato l'email non ne riceve una (e non parte verso il vuoto); 20 lettere
        # di motivazione bastano
        muta = self.segnala(tipo="minori", nome="", email="")[1]["id"]
        self.posta.clear()
        self.assertEqual(200, self.decidi(muta, "respinta", motivazione="x" * 20)[0])
        self.assertEqual([], self.posta)

    def test_una_decisione_storta_non_cambia_niente(self):
        ident = self.segnala()[1]["id"]
        self.posta.clear()
        for atteso, altro in (
                ((422, {"errore": "campi_non_validi"}), {"esito": "boh"}),
                ((422, {"errore": "campi_non_validi"}), {"sospendi": 7}),
                ((422, {"errore": "campi_non_validi"}), {"esito": "respinta", "sospendi": "casa-mare"}),
                ((422, {"errore": "motivo_troppo_corto"}), {"motivazione": "no"}),
                ((422, {"errore": "alloggio_non_trovato"}), {"sospendi": "non-c-e"}),
                ((404, {"errore": "segnalazione_non_trovata"}), {"id": "SGN-NO"})):
            with self.subTest(altro=altro):
                self.assertEqual(atteso, self.g(
                    "POST", "/api/admin/segnalazioni/decidi",
                    {"id": ident, "esito": "accolta", "motivazione": MOTIVO, **altro},
                    {"X-Admin-Key": "ak"}))
        self.assertEqual(("aperta", "pubblicato", []),
                         (self.sis.segnalazioni.una(ident)["stato"], self.stato(), self.posta))

    def test_nel_registro_la_decisione_resta_una_riga_sola(self):
        """CodeQL 246 (27/12). Oggi un esito fuori da ESITI si ferma prima; qui l'elenco si allarga a
        mano (D19): la riga che il Guardiano legge non dipende da quel controllo."""
        falso = "respinta\nADMIN_ACTION | OGGETTO: finta"
        muta = self.segnala(tipo="minori", nome="", email="")[1]["id"]
        with mock.patch.object(f205, "ESITI", f205.ESITI + (falso,)), \
                self.assertLogs("core_auto.server", "WARNING") as reg:
            self.assertEqual(200, self.decidi(muta, falso)[0])
        riga, = [m for m in reg.output if "Segnalazione->" in m]
        self.assertNotIn("\n", riga)

    def test_ci_entra_solo_chi_puo_sospendere(self):
        ident = self.segnala()[1]["id"]
        for h, atteso in (({"X-Admin-Key": "no"}, 401), (self.host, 401)):
            self.assertEqual(atteso, self.g("GET", "/api/admin/segnalazioni", h=h)[0])
            self.assertEqual(atteso, self.decidi(ident, h=h)[0])
        with mock.patch.object(self.r, "_puo_azione", lambda _h, a: a != "alloggio_stato"):
            self.assertEqual(403, self.g("GET", "/api/admin/segnalazioni", h={"X-Admin-Key": "ak"})[0])
            self.assertEqual(403, self.decidi(ident)[0])
        with mock.patch.object(self.r, "_bunker_ok_o_field", lambda _h, azione: False):
            self.assertEqual((403, {"errore": "bunker_richiesto"}), self.decidi(ident))
        self.assertEqual("aperta", self.sis.segnalazioni.una(ident)["stato"])

    def test_due_decisioni_insieme_ne_vince_una(self):
        ident, esiti, via = self.segnala()[1]["id"], [], threading.Barrier(8)
        self.posta.clear()

        def clic(esito):
            via.wait()
            esiti.append(self.decidi(ident, esito)[0])
        fili = [threading.Thread(target=clic, args=(e,)) for e in ("accolta", "respinta") * 4]
        for f in fili:
            f.start()
        for f in fili:
            f.join()
        self.assertEqual([200] + [409] * 7, sorted(esiti))
        self.assertEqual(1, len(self.posta))

    def test_il_giro_orario_cancella_le_scadute(self):
        from fase83_server import segnalazioni_una_passata
        ident = self.segnala()[1]["id"]
        self.assertTrue(self.sis.segnalazioni.decidi(ident, "respinta", MOTIVO))
        with sqlite3.connect(self.d + "/s.db") as con:
            con.execute("UPDATE segnalazioni SET decisa_ts=1")
        con.close()
        with self.assertLogs("core_auto.server", "INFO") as reg:
            self.assertEqual(1, segnalazioni_una_passata(self.sis))
            self.assertEqual(0, segnalazioni_una_passata(self.sis))
        self.assertEqual(1, sum("cancellate oltre il termine" in r for r in reg.output),
                         "un giro senza niente da cancellare non scrive niente")
        self.assertIsNone(self.sis.segnalazioni.una(ident))
        self.sis.segnalazioni.cancella_scadute = mock.Mock(side_effect=sqlite3.OperationalError("x"))
        with self.assertLogs("core_auto.server", "ERROR") as reg:
            self.assertEqual(0, segnalazioni_una_passata(self.sis))
        self.assertTrue(reg.records[-1].exc_info, "il registro deve dire anche il perche'")

    def test_la_pagina_si_apre_dal_server_vero_e_la_home_ci_porta(self):
        import fase83_server
        ambiente = {"UPLOAD_DIR": self.d + "/uploads",
                    "OUTREACH_OPTOUT_FILE": self.d + "/optout.json"}
        presa = socket.socket()
        presa.bind(("127.0.0.1", 0))
        porta = presa.getsockname()[1]
        presa.close()
        giro = threading.Event()
        self.addCleanup(server_a_riposo, self.sis)
        with mock.patch.dict(os.environ, ambiente), \
                mock.patch.object(self.sis.segnalazioni, "cancella_scadute",
                                  lambda: giro.set() or 0):
            threading.Thread(target=fase83_server.servi, daemon=True, kwargs={
                "sistema": self.sis, "porta": porta, "cartella_statica": self.d,
                "host_key": "hk", "admin_key": "ak"}).start()
            self.assertTrue(giro.wait(20), "il giro orario non parte col server")
            fine = time.time() + 20
            while True:
                try:
                    with urllib.request.urlopen(  # nosec B310  # noqa: S310
                            "http://127.0.0.1:%d/contatti?lang=ja" % porta, timeout=20) as r:
                        corpo = r.read().decode("utf-8")
                        tipo = r.headers["Content-Type"]
                    break
                except OSError:
                    if time.time() > fine:
                        raise
                    time.sleep(0.05)
        self.assertEqual("text/html; charset=utf-8", tipo)
        self.assertEqual(f205.pagina_contatti_html("ja", GESTORE), corpo)
        with open(os.path.join(QUI, "deploy", "index.html"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r'<a [^>]*href="/contatti"')


class TestCablaggio(unittest.TestCase):
    def test_l_archivio_vive_su_file_in_produzione(self):
        with open(os.path.join(QUI, "docker-compose.casavip.yml"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^ +DB_SEGNALAZIONI: /data/\w+\.db\b")
        with open(os.path.join(QUI, "main_casavip.py"), encoding="utf-8") as f:
            self.assertIn('db_segnalazioni=os.environ.get("DB_SEGNALAZIONI"', f.read())

    def test_il_pannello_passa_da_esc_ogni_testo_di_chi_segnala(self):
        """Nome, indirizzo e motivo li scrive uno sconosciuto: senza esc() girano da admin."""
        with open(os.path.join(QUI, "deploy", "admin.html"), encoding="utf-8") as f:
            pagina = f.read()
        pezzo = pagina[pagina.index("async function caricaSegnalazioni"):
                       pagina.index("async function decidiSegnalazione")]
        usi = re.findall(r"\$\{([^}]*\bs\.[^}]*)\}", pezzo)
        self.assertGreaterEqual(len(usi), 7, usi)
        for uso in usi:
            self.assertRegex(uso, r"^(esc\(|T\(|new Date\(|s\.\w+===)", uso)
        chiavi = set(re.findall(r"T\('(sg_\w+)'\)", pagina)) | set(
            re.findall(r'data-i18n(?:-ph)?="(sg_\w+)"', pagina)) | {"sg_t_" + t for t in f205.TIPI} \
            | {"sg_accolta", "sg_respinta"}
        for k in sorted(chiavi):
            self.assertEqual(8, len(re.findall(r"[,{]%s:" % k, pagina)), k)


if __name__ == "__main__":
    unittest.main(verbosity=2)
