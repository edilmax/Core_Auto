"""Collaudo GATEKEEPER server-side (zero information leakage).

Invariante centrale: NESSUN byte della struttura di una pagina riservata
(/admin.html, /bunker.html, /host.html e le due interne, /guida-operativa.html e
/kit-marketing.html) viene spedito a chi non ha una sessione valida.
Chi non è autenticato riceve 302 verso il login del ruolo (form soltanto, zero dashboard).
Con sessione valida la pagina è servita ma marcata no-store (dopo il logout non riappare).
L'auth dell'API (header token) resta invariata; il cookie è HttpOnly + Secure + SameSite=Lax.

Girato contro un VERO server HTTP (il gate, i redirect, i cookie e gli header stanno
nell'handler, non nel router) — http.client, redirect NON seguiti, cookie gestiti a mano.
"""
import http.client
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest

import fase203_ical_orologio
import fase83_server
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema


def _porta_libera():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def server_a_riposo(sis):
    """Chi accende `servi` in un filo mette questa in `addCleanup`/`addClassCleanup`. I fili di
    quel server non si spengono: il giro dei blocchi scaduti e quello dell'iCal ripassano finche'
    vive il processo, e senza piu' archivi gridavano ERROR dentro gli `assertLogs` delle prove
    dopo (rosso in CI il 27/12 su una prova delle penali, col codice sano). Senza calendario
    quei due giri tornano subito; gli altri passano ogni ora."""
    sis.inventario = None


class TestUnServerDiProvaSmontatoTace(unittest.TestCase):
    """I due giri frequenti di un server lasciato acceso: con gli archivi spariti gridano, messo
    a riposo no. Se domani un giro si procura gli archivi da un'altra parte, qui si vede."""

    def test_con_gli_archivi_spariti_grida_e_a_riposo_tace(self):
        d = tempfile.mkdtemp()
        # come `test_checkin_questura.py`: prenotazioni in memoria, date su file. Con tutto su
        # file il giro dei blocchi si ferma prima e scrive solo un WARNING.
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"g" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db"))
        shutil.rmtree(d)
        giri = {"STANZE FANTASMA": lambda: fase83_server.sweep_hold_una_passata(sis, None),
                "ical: giro periodico": lambda: fase203_ical_orologio.giro_periodico(sis)}
        for riga, giro in giri.items():
            with self.subTest(riga, stato="archivi spariti"), \
                    self.assertLogs("core_auto", "ERROR") as log:
                giro()
            self.assertIn(riga, "\n".join(log.output))
        server_a_riposo(sis)
        for riga, giro in giri.items():
            with self.subTest(riga, stato="a riposo"), \
                    self.assertLogs("core_auto", "WARNING") as log:
                fase83_server.logger.warning("METRO")      # assertLogs vuole almeno una riga
                giro()
            self.assertEqual([r.getMessage() for r in log.records], ["METRO"])


class TestGatekeeper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        d = cls.dir
        cls.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"g" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_finanza=f"{d}/fin.db", bunker_password="SuperPw@1"))
        cls.host_id = cls.sis.registro_host.registra(
            "gate@x.it", "password12", accetta_termini=True).host_id
        cls.porta = _porta_libera()
        cls.t = threading.Thread(
            target=fase83_server.servi,
            kwargs=dict(sistema=cls.sis, host="127.0.0.1", porta=cls.porta,
                        cartella_statica="deploy", host_key="hk", admin_key="ak"),
            daemon=True)
        cls.addClassCleanup(server_a_riposo, cls.sis)
        cls.t.start()
        # attendi che il server risponda
        for _ in range(200):
            try:
                st, _h, _b, _c = cls._grezzo("GET", "/robots.txt")
                if st == 200:
                    break
            except Exception:
                pass
            time.sleep(0.03)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def _grezzo(cls, metodo, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.porta, timeout=6)
        c.request(metodo, path, body=body, headers=headers or {})
        r = c.getresponse()
        dati = r.read().decode("utf-8", "replace")
        tutti = r.getheaders()
        hd = {k.lower(): v for k, v in tutti}
        cookies = [v for (k, v) in tutti if k.lower() == "set-cookie"]
        c.close()
        return r.status, hd, dati, cookies

    def req(self, metodo, path, headers=None, body=None):
        return self._grezzo(metodo, path, headers, body)

    @staticmethod
    def _valore_cookie(set_cookie_str):
        return set_cookie_str.split(";", 1)[0].split("=", 1)[1]

    # ── 1) chi NON è loggato non riceve struttura: 302 al login ────────────────
    def test_dashboard_senza_sessione_reindirizza(self):
        for pagina, dove in (("/admin.html", "/entra-admin"),
                             ("/bunker.html", "/entra-bunker"),
                             ("/host.html", "/entra-host")):
            st, hd, body, _ = self.req("GET", pagina)
            self.assertEqual(st, 302, pagina)
            self.assertEqual(hd.get("location"), dove, pagina)
            self.assertIn("no-store", hd.get("cache-control", ""), pagina)
            # nessun frammento di dashboard nel corpo del redirect
            self.assertNotIn("adminkey", body)
            self.assertNotIn("/api/admin/rimborso", body)

    # ── 1b) le due pagine INTERNE stanno dietro l'ingresso admin (20/12) ───────
    # Le apriva chiunque ne conoscesse l'indirizzo. Aggiungerle a `_PAGINE_GATED` non bastava:
    # `do_GET` teneva un SECONDO elenco scritto a mano, e chi non c'era usciva da `_statico`.
    # Accanto a ogni pagina, un testo che sta SOLO dentro: la prova 1c ne verifica la presenza.
    INTERNE = (("/guida-operativa.html", "controvers"), ("/kit-marketing.html", "Kit marketing"))

    def _biglietto(self, strada, nome, testa=None, corpo=None):
        _st, _hd, _body, cookies = self.req("POST", strada, testa, corpo)
        sc = next((c for c in cookies if c.startswith(nome + "=")), "")
        self.assertTrue(sc, "PREMESSA MANCANTE: %s non ha dato il biglietto %s" % (strada, nome))
        return sc.split(";", 1)[0]

    def test_pagine_interne_senza_ingresso_rinviano_e_non_spediscono_niente(self):
        for pagina, _testo in self.INTERNE:
            for metodo, path in (("GET", pagina), ("HEAD", pagina), ("GET", pagina + "?lang=en"),
                                 ("GET", "/x" + pagina),
                                 ("GET", pagina.upper().replace(".HTML", ".html"))):
                with self.subTest(metodo=metodo, path=path):
                    st, hd, body, _ = self.req(metodo, path)
                    self.assertEqual((st, hd.get("location"), body), (302, "/entra-admin", ""))
                    self.assertIn("no-store", hd.get("cache-control", ""))

    # ── 1c) con l'ingresso admin si aprono, e non restano in memoria ───────────
    def test_pagine_interne_con_ingresso_admin_si_aprono(self):
        biglietto = self._biglietto("/api/admin/login", "bv_admin", {"X-Admin-Key": "ak"})
        for pagina, testo in self.INTERNE:
            with self.subTest(pagina=pagina):
                st, hd, body, _ = self.req("GET", pagina, {"Cookie": biglietto})
                self.assertEqual(st, 200)
                self.assertIn(testo, body)
                self.assertIn("no-store", hd.get("cache-control", ""))

    # ── 1d) il biglietto dell'host non apre le pagine dell'admin ───────────────
    def test_pagine_interne_il_biglietto_dell_host_non_basta(self):
        biglietto = self._biglietto("/api/host/login", "bv_host", None,
                                    '{"email":"gate@x.it","password":"password12"}')
        for pagina, _testo in self.INTERNE:
            with self.subTest(pagina=pagina):
                st, hd, body, _ = self.req("GET", pagina, {"Cookie": biglietto})
                self.assertEqual((st, hd.get("location"), body), (302, "/entra-admin", ""))

    # ── 2) la pagina di login è pubblica ma contiene SOLO il form ──────────────
    def test_pagina_login_pubblica_senza_dashboard(self):
        st, hd, body, _ = self.req("GET", "/entra-admin")
        self.assertEqual(st, 200)
        self.assertIn("no-store", hd.get("cache-control", ""))
        self.assertIn("noindex", body)
        self.assertIn("/api/admin/login", body)          # il form punta al login
        self.assertNotIn("/api/admin/rimborso", body)    # nessun endpoint sensibile
        self.assertNotIn("Prenotazioni", body)           # nessuna struttura dashboard

    # ── 3) login admin -> cookie firmato -> pagina servita (no-store) ──────────
    def test_admin_login_apre_la_pagina(self):
        st, hd, body, cookies = self.req(
            "POST", "/api/admin/login", {"X-Admin-Key": "ak"})
        self.assertEqual(st, 200, body)
        sc = next((c for c in cookies if c.startswith("bv_admin=")), "")
        self.assertTrue(sc, "manca Set-Cookie bv_admin")
        self.assertIn("HttpOnly", sc)
        self.assertIn("Secure", sc)
        self.assertIn("SameSite=Lax", sc)
        cookie = self._valore_cookie(sc)
        st, hd, body, _ = self.req("GET", "/admin.html", {"Cookie": "bv_admin=" + cookie})
        self.assertEqual(st, 200)
        self.assertIn("no-store", hd.get("cache-control", ""))
        self.assertIn("adminkey", body)                  # ORA sì: struttura dashboard servita

    # ── 3b) l'OPERATORE (fase192) entra dalla PAGINA con email e password (16/12) ──
    # Difetto trovato dal fondatore: /entra-admin chiedeva solo la chiave principale e il
    # pannello mandava solo X-Admin-Key: l'operatore creato nel bunker non poteva entrare.
    # La prova col browser vero e' collaudi/admin_operatore_browser.js; qui il contratto.
    def test_operatore_entra_dalla_pagina_con_email_e_password(self):
        st, _hd, pagina, _ = self.req("GET", "/entra-admin")
        self.assertEqual(st, 200)
        self.assertIn('id="em" type="email"', pagina)
        self.assertIn('id="pw" type="password"', pagina)
        self.assertIn("JSON.stringify({email:em,password:pw})", pagina)
        self.assertIn("bookinvip_admin_op", pagina)       # dove il pannello cerca il biglietto
        aa = self.sis.admin_accounts
        aa.crea("supporto.gate@x.it", "password123", "supporto")
        st, _hd, body, cookies = self.req(
            "POST", "/api/admin/login", {"Content-Type": "application/json"},
            '{"email":"supporto.gate@x.it","password":"password123"}')
        self.assertEqual(st, 200, body)
        self.assertIn("op_token", body)
        sc = next((c for c in cookies if c.startswith("bv_admin=")), "")
        st, _hd, pannello, _ = self.req("GET", "/admin.html",
                                        {"Cookie": "bv_admin=" + self._valore_cookie(sc)})
        self.assertEqual(st, 200)
        self.assertIn("'X-Admin-Op'", pannello)            # il pannello sa mandare il biglietto
        self.assertIn("bookinvip_admin_op", pannello)

    def test_admin_chiave_errata_niente_cookie(self):
        st, hd, body, cookies = self.req(
            "POST", "/api/admin/login", {"X-Admin-Key": "SBAGLIATA"})
        self.assertEqual(st, 401)
        self.assertFalse([c for c in cookies if c.startswith("bv_admin=")])

    # ── 4) cookie manomesso o di livello sbagliato: respinto ───────────────────
    def test_cookie_manomesso_respinto(self):
        st, hd, _b, _ = self.req("GET", "/admin.html",
                                 {"Cookie": "bv_admin=admin|9999999999|x|deadbeef"})
        self.assertEqual(st, 302)

    def test_cookie_di_altro_livello_non_apre(self):
        # un cookie HOST valido non deve aprire la pagina ADMIN
        _s, _h, _b, cookies = self.req(
            "POST", "/api/host/login", None,
            body='{"email":"gate@x.it","password":"password12"}')
        sc = next((c for c in cookies if c.startswith("bv_host=")), "")
        self.assertTrue(sc)
        host_cookie = self._valore_cookie(sc)
        st, _h, _b, _c = self.req("GET", "/admin.html",
                                  {"Cookie": "bv_admin=" + host_cookie})
        self.assertEqual(st, 302)                         # livello 'host' != 'admin'

    # ── 5) host e bunker: login emette il cookie e apre la pagina ──────────────
    def test_host_login_apre_la_pagina(self):
        _s, _h, _b, cookies = self.req(
            "POST", "/api/host/login", None,
            body='{"email":"gate@x.it","password":"password12"}')
        sc = next((c for c in cookies if c.startswith("bv_host=")), "")
        self.assertTrue(sc, "manca Set-Cookie bv_host")
        cookie = self._valore_cookie(sc)
        st, hd, _b, _c = self.req("GET", "/host.html", {"Cookie": "bv_host=" + cookie})
        self.assertEqual(st, 200)
        self.assertIn("no-store", hd.get("cache-control", ""))

    def test_host_registrazione_apre_la_pagina(self):
        # ⛔ VOCE 202 (giro dell'host, 30/10): la pagina d'ingresso, dopo «Registrati»,
        # salva il gettone e va su /host.html; la pagina e' chiusa dal biglietto bv_host e
        # la registrazione non lo dava (il login si'): il nuovo host tornava al modulo
        # d'accesso vuoto, senza una parola. Il primo gesto di ogni host nuovo.
        st, _h, body, cookies = self.req(
            "POST", "/api/host/registrazione", {"Content-Type": "application/json"},
            body='{"email":"nuovo-gate@x.it","password":"password12",'
                 '"accetta_termini":true,"accetta_clausole":true,"accetta_privacy":true}')
        self.assertEqual(st, 201, body)
        sc = next((c for c in cookies if c.startswith("bv_host=")), "")
        self.assertTrue(sc, "la registrazione non da' il biglietto bv_host: "
                            "/host.html rimanda il nuovo host a /entra-host")
        self.assertIn("HttpOnly", sc)
        cookie = self._valore_cookie(sc)
        st, hd, _b, _c = self.req("GET", "/host.html", {"Cookie": "bv_host=" + cookie})
        self.assertEqual(st, 200)
        self.assertIn("no-store", hd.get("cache-control", ""))

    def test_host_registrazione_rifiutata_niente_biglietto(self):
        # la gemella: un account che NON nasce (email gia' registrata) non apre la pagina
        st, _h, body, cookies = self.req(
            "POST", "/api/host/registrazione", {"Content-Type": "application/json"},
            body='{"email":"gate@x.it","password":"password12",'
                 '"accetta_termini":true,"accetta_clausole":true,"accetta_privacy":true}')
        self.assertEqual(st, 422, body)
        self.assertFalse([c for c in cookies if c.startswith("bv_host=")])

    def test_bunker_login_apre_la_pagina(self):
        _s, _h, _b, cookies = self.req(
            "POST", "/api/bunker/login", {"X-Admin-Key": "ak"},
            body='{"codice":"SuperPw@1"}')
        sc = next((c for c in cookies if c.startswith("bv_bunker=")), "")
        self.assertTrue(sc, "manca Set-Cookie bv_bunker")
        cookie = self._valore_cookie(sc)
        st, _h, _b, _c = self.req("GET", "/bunker.html", {"Cookie": "bv_bunker=" + cookie})
        self.assertEqual(st, 200)

    # ── 6) logout: cancella TUTTI i cookie (Max-Age=0) ─────────────────────────
    def test_logout_cancella_i_cookie(self):
        _s, _h, _b, cookies = self.req("POST", "/api/gate/logout")
        nomi = {c.split("=", 1)[0] for c in cookies}
        self.assertEqual(nomi, {"bv_admin", "bv_host", "bv_bunker"})
        for c in cookies:
            self.assertIn("Max-Age=0", c)

    # ── 7) firma scaduta: respinta (livello router, deterministico) ────────────
    def test_cookie_scaduto_respinto(self):
        r = fase83_server.crea_router(self.sis, admin_key="ak")
        self.assertTrue(r._gate_valida(r._gate_firma("admin", 3600), "admin"))
        self.assertFalse(r._gate_valida(r._gate_firma("admin", -5), "admin"))
        # firma di un altro segreto non passa
        self.assertFalse(r._gate_valida("admin|9999999999|x|deadbeef", "admin"))

    # ── post-pagamento: /grazie e /annullato (Stripe success/cancel) DEVONO servire la pagina ──
    def test_pagine_post_pagamento_non_404(self):
        # erano un 404 -> l'ospite DOPO aver pagato vedeva pagina morta (vicolo cieco).
        for p in ("/grazie", "/annullato"):
            st, hd, body, _ = self.req("GET", p)
            self.assertEqual(st, 200, "%s deve servire la pagina (era 404 post-pagamento)" % p)
            self.assertIn("<", body, "%s non serve HTML" % p)

    # ── 8) kill-switch d'emergenza PAGE_GATE=0: serve senza gate ───────────────
    def test_killswitch_disattiva_il_gate(self):
        import os
        os.environ["PAGE_GATE"] = "0"
        try:
            st, hd, body, _ = self.req("GET", "/admin.html")
            self.assertEqual(st, 200)                     # servita anche senza cookie
            self.assertIn("no-store", hd.get("cache-control", ""))
        finally:
            os.environ.pop("PAGE_GATE", None)


class TestIlSitoServeSoloIlSito(unittest.TestCase):
    """⛔ IL DIFETTO, sondato sul sito vero il 30/9 sera: `_statico` serviva a chiunque OGNI
    file in cima a `deploy/` -- `/genera_segreti.sh`, `/backup_casavip.sh`,
    `/nginx.casavip.conf`, `/copia_db.py` rispondevano 200 -- e il 1/10 nel contenitore c'era
    anche una copia `index.html.bak.<numero>`. Spostarli non si puo': il cron del VPS ne chiama
    tre per percorso. Le due direzioni, su una copia di `deploy/` servita dal server vero:
    script, configurazioni e copie -> 404; le pagine e i file che le pagine chiamano -> serviti."""
    WEB = (".html", ".js", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico")
    SONDATI = ("genera_segreti.sh", "backup_casavip.sh", "nginx.casavip.conf", "copia_db.py")
    COPIA = "index.html.bak.1783682091"

    @classmethod
    def setUpClass(cls):
        qui = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy")
        cls.dir = tempfile.mkdtemp()
        cls.sito = os.path.join(cls.dir, "deploy")
        os.mkdir(cls.sito)
        for nome in os.listdir(qui):
            if os.path.isfile(os.path.join(qui, nome)):
                shutil.copyfile(os.path.join(qui, nome), os.path.join(cls.sito, nome))
        shutil.copyfile(os.path.join(qui, "index.html"), os.path.join(cls.sito, cls.COPIA))
        # un file per ogni estensione ammessa, piu' una scritta in maiuscolo: nel repository
        # mancano css e immagini e `manifest.json` non e' versionato, e senza questi una voce
        # tolta dall'elenco della produzione non farebbe diventare rosso niente.
        for nome in ["banco" + e for e in cls.WEB] + ["maiuscole.PNG"]:
            with open(os.path.join(cls.sito, nome), "w", encoding="utf-8") as f:
                f.write("banco " + nome)
        d = cls.dir
        # come test_happy_altro: niente marca temporale in rete, niente pulizia degli
        # uploads veri del computer, e il gate acceso (le pagine riservate devono dare 302).
        cls._env_prec = {k: os.environ.get(k) for k in
                         ("MARCA_TEMPORALE", "UPLOAD_DIR", "OUTREACH_OPTOUT_FILE", "PAGE_GATE")}
        os.environ["MARCA_TEMPORALE"] = "0"
        os.environ["UPLOAD_DIR"] = d + "/uploads"
        os.environ["OUTREACH_OPTOUT_FILE"] = d + "/optout.json"
        os.environ.pop("PAGE_GATE", None)
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"s" * 32,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_finanza=f"{d}/fin.db"))
        cls.porta = _porta_libera()
        cls.addClassCleanup(server_a_riposo, sis)
        threading.Thread(
            target=fase83_server.servi,
            kwargs=dict(sistema=sis, host="127.0.0.1", porta=cls.porta,
                        cartella_statica=cls.sito, host_key="hk", admin_key="ak"),
            daemon=True).start()
        for _ in range(200):
            try:
                pronto = cls._get("/robots.txt")[0] == 200
            except (OSError, http.client.HTTPException):
                pronto = False                      # il server non ascolta ancora
            if pronto:
                break
            time.sleep(0.03)

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._env_prec.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def _get(cls, percorso):
        c = http.client.HTTPConnection("127.0.0.1", cls.porta, timeout=6)
        c.request("GET", percorso)
        r = c.getresponse()
        corpo = r.read().decode("utf-8", "replace")
        c.close()
        return r.status, corpo

    def test_SCRIPT_CONFIGURAZIONI_E_COPIE_NON_ESCONO_DAL_SITO(self):
        fuori = sorted(n for n in os.listdir(self.sito)
                       if os.path.splitext(n)[1].lower() not in self.WEB)
        # S1: un elenco vuoto direbbe «non esce niente» senza aver guardato niente.
        for atteso in self.SONDATI + (self.COPIA,):
            self.assertIn(atteso, fuori, "manca dal banco un file sondato sul sito vero")
        usciti = []
        for nome in fuori:
            with open(os.path.join(self.sito, nome), "rb") as f:
                inizio = f.read(60).decode("utf-8", "replace").strip()
            for percorso in ("/" + nome, "/qualunque/" + nome):
                st, corpo = self._get(percorso)
                if st != 404 or (inizio and inizio in corpo):
                    usciti.append("%s -> %s" % (percorso, st))
        self.assertEqual(usciti, [], "%d richieste su %d hanno avuto il file"
                         % (len(usciti), 2 * len(fuori)))

    def test_UN_FILE_CHE_NON_C_E_O_UN_NOME_RIFIUTATO_DANNO_404(self):
        # la condizione riscritta in `_statico` porta anche i due controlli di prima: il file
        # che non esiste e il nome che `percorso_statico_sicuro` rifiuta (None).
        for percorso in ("/non-esiste.html", "/.env"):
            self.assertEqual(self._get(percorso)[0], 404, percorso)

    def test_LE_PAGINE_E_I_FILE_CHE_CHIAMANO_ESCONO_ANCORA(self):
        riservate = {"admin.html", "bunker.html", "host.html",
                     "guida-operativa.html", "kit-marketing.html"}
        sito = sorted(n for n in os.listdir(self.sito)
                      if os.path.splitext(n)[1].lower() in self.WEB)
        chiamati = set()
        for n in sito:
            if n.endswith((".html", ".js")):
                with open(os.path.join(self.sito, n), encoding="utf-8") as f:
                    chiamati |= set(re.findall(
                        r'["\'](/[A-Za-z0-9_\-]+\.[a-z]+)(?:\?[^"\']*)?["\']', f.read()))
        chiamati = {c for c in chiamati if os.path.isfile(os.path.join(self.sito, c[1:]))}
        # S7: la premessa e' che le pagine chiamino davvero file che stanno in `deploy/`.
        for atteso in ("/app.js", "/icon.svg", "/privacy.html"):
            self.assertIn(atteso, chiamati)
        rotti = []
        for percorso in sorted({"/" + n for n in sito} | chiamati | {"/", "/grazie"}):
            st, _ = self._get(percorso)
            atteso = 302 if os.path.basename(percorso) in riservate else 200
            if st != atteso:
                rotti.append("%s -> %s (atteso %s)" % (percorso, st, atteso))
        self.assertEqual(rotti, [])


if __name__ == "__main__":
    unittest.main()
