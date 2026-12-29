"""CIN — Codice Identificativo Nazionale (C1 del mega-audit legge, 2026-07-20).

Reg. UE 2024/1028 + DL 145/2023: dal 20/05/2026 le piattaforme devono RACCOGLIERE,
ESPORRE e pretendere il CIN per gli annunci di alloggi in ITALIA (multe 500-5.000EUR
per annuncio senza codice). Guardie:
  - MOTORE (fase57): campo `cin` opzionale, formato alfanumerico 6..30 normalizzato
    MAIUSCOLO; round-trip su INSERT e UPDATE; migrazione idempotente su DB esistenti.
  - POLICY (fase83): pubblicare in ITALIA senza CIN = 422 `cin_obbligatorio_italia`;
    bozza senza CIN ammessa; estero senza CIN ammesso; il motore resta neutro.
  - ESPOSIZIONE: il CIN esce nel dettaglio pubblico (obbligo di mostrarlo ai clienti)
    e nella vista owner (per il form di modifica).
"""
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404 - lancia solo node con una riga della pagina
import tempfile
import threading
import unittest
from unittest import mock

from fase57_vetrina import valida_scheda
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256

CIN_OK = "IT012034B4ABC1DEFG"


class TestMotoreCin(unittest.TestCase):
    def _base(self, **extra):
        d = {"host_id": "h1", "slug": "casa", "titolo": "Casa", "citta": "Roma",
             "prezzo_notte_cents": 10000, "capacita": 2}
        d.update(extra)
        return d

    def test_formato_cin(self):
        ok, _, s = valida_scheda(self._base(cin="it012034b4abc1defg"))
        self.assertTrue(ok)
        self.assertEqual(s.cin, "IT012034B4ABC1DEFG")     # normalizzato MAIUSCOLO
        ok, _, s = valida_scheda(self._base())            # senza cin: retro-compatibile
        self.assertTrue(ok)
        self.assertEqual(s.cin, "")
        for cattivo in ("ABC", "X" * 31, "IT-0120/34", "IT 012", 12345, None):
            ok, cod, _ = valida_scheda(self._base(cin=cattivo))
            self.assertFalse(ok, cattivo)
            self.assertEqual(cod, "cin_non_valido", cattivo)

    def test_un_codice_che_non_ha_la_forma_del_cin_e_rifiutato(self):
        """27/12: passava qualunque scritta di sole lettere e cifre («CIAOCIAO»). La forma e' quella
        del decreto del Ministero del Turismo 16726 del 6/6/2024: IT, provincia ISTAT (3 cifre),
        comune ISTAT (3 cifre), classificazione (2 caratteri: una lettera e una cifra), coda
        alfanumerica «di max 8 caratteri»."""
        for finto in ("CIAOCIAO", "ABC123", "123456789012345678",
                      "FR012034B4ABC1DEFG",      # non e' italiano
                      "012034B4ABC1DEFG",        # manca IT
                      "IT01203XB4ABC1DEF",       # il comune non e' un numero
                      "IT012034B4",              # manca la coda
                      "IT012034B4ABC1DEFGH",     # coda troppo lunga
                      "IT01203444ABC1DEFG",      # classificazione senza lettera
                      "IT012034BBABC1DEFG",      # classificazione senza cifra
                      "IT٠١٢٠٣٤B4ABC1DEFG",      # cifre di un altro alfabeto
                      "IT012034B4ÀBC1DEFG",
                      "IT012034B4ABC1\nDEF"):
            with self.subTest(finto=finto):
                ok, cod, _ = valida_scheda(self._base(cin=finto))
                self.assertEqual((False, "cin_non_valido"), (ok, cod))
        # l'altra direzione: la coda e' «di max 8», quindi una piu' corta e' un codice vero
        for vero in (CIN_OK, " IT058091C2X5V0ABCD ", "IT012034B4A", "IT001001A100000000"):
            with self.subTest(vero=vero):
                ok, cod, s = valida_scheda(self._base(cin=vero))
                self.assertEqual((True, vero.strip()), (ok, s.cin if s else cod))

    def test_migrazione_idempotente_e_roundtrip(self):
        from fase57_vetrina import crea_catalogo
        d = tempfile.mkdtemp()
        try:
            db = os.path.join(d, "v.db")
            # DB "vecchio" senza colonna cin: la crea la migrazione senza toccare i dati
            v = crea_catalogo(db)
            ok, _, s = valida_scheda(self._base(cin=CIN_OK))
            v.pubblica(s, [])
            det = v.dettaglio("casa")
            self.assertEqual(det["cin"], CIN_OK)
            # UPDATE: cambio cin -> round-trip
            ok, _, s2 = valida_scheda(self._base(cin="IT999888A1XYZ2WQRS", titolo="Casa2"))
            v.pubblica(s2, [])
            self.assertEqual(v.dettaglio("casa")["cin"], "IT999888A1XYZ2WQRS")
            # doppia inizializzazione = nessun errore (ALTER idempotente)
            crea_catalogo(db)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestPolicyItalia(unittest.TestCase):
    def setUp(self):
        self.dir = d = tempfile.mkdtemp()
        os.environ["UPLOAD_DIR"] = f"{d}/uploads"
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db", db_messaggi=f"{d}/m.db",
            db_garanzia=f"{d}/g.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@cin.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.tk = {"X-Host-Token": c["token"]}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _pub(self, **extra):
        d = {"titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 10000, "capacita": 2}
        d.update(extra)
        return self.g("POST", "/api/host/pubblica", d, self.tk)

    def test_italia_senza_cin_bloccata(self):
        for paese in ("IT", "it", "Italia", "ITALY", " ita "):
            s, o = self._pub(paese=paese)
            self.assertEqual(s, 422, (paese, o))
            self.assertEqual(o.get("errore"), "cin_obbligatorio_italia", paese)

    def test_italia_con_cin_pubblicata_ed_esposta(self):
        s, o = self._pub(paese="IT", cin=CIN_OK, slug="casa-cin")
        self.assertEqual(s, 201, o)
        s, det = self.g("GET", "/api/catalogo/casa-cin")
        self.assertEqual(s, 200, det)
        self.assertEqual(det.get("cin"), CIN_OK, "il CIN DEVE essere esposto al pubblico")
        # e nella vista owner (per il form di modifica)
        s, own = self.r.gestisci("GET", "/api/host/alloggio", {"slug": "casa-cin"},
                                 None, self.tk)
        self.assertEqual(s, 200, own)
        self.assertEqual(own.get("cin"), CIN_OK)

    def test_il_cin_si_legge_anche_nella_pagina_che_trova_google(self):
        """Voce 427: la finestra della home lo scriveva, `/alloggio/<slug>` no; e' la pagina della
        mappa del sito e dei link condivisi. All'estero la riga non c'e'."""
        from fase83_server import pagina_alloggio_html
        self.assertEqual(201, self._pub(paese="IT", cin=CIN_OK, slug="casa-it")[0])
        self.assertEqual(201, self._pub(paese="ES", slug="casa-es")[0])
        # senza i commenti: una riga chiusa in <!-- --> c'e' nel sorgente e l'ospite non la legge
        visibile = re.sub(r"(?s)<!--.*?-->", "", pagina_alloggio_html(self.sis, "casa-it"))
        self.assertIn("<p>CIN: %s</p>" % CIN_OK, visibile)
        self.assertNotIn("CIN", pagina_alloggio_html(self.sis, "casa-es"))

    def test_il_cin_si_legge_anche_nei_cartellini_e_nel_feed(self):
        """Voce 427, seconda parte (trovata dalla seconda chat sulla PR 460): la legge lo vuole in
        OGNI annuncio. I cartellini della ricerca e il feed, che altri siti ripubblicano, sono
        annunci col prezzo e non lo scrivevano. All'estero la riga non c'e'."""
        from fase83_server import feed_rss_xml
        self.assertEqual(201, self._pub(paese="IT", cin=CIN_OK, slug="casa-it")[0])
        self.assertEqual(201, self._pub(paese="ES", slug="casa-es")[0])
        s, o = self.g("GET", "/api/catalogo")
        carte = {c["slug"]: c for c in o["risultati"]}
        self.assertEqual({"casa-it": CIN_OK, "casa-es": ""},
                         {k: c.get("cin") for k, c in carte.items()}, "il server non lo manda")
        voci = re.findall(r"<item>.*?</item>", re.sub(r"(?s)<!--.*?-->", "", feed_rss_xml(self.sis)))
        self.assertEqual(2, len(voci), "PREMESSA")
        for voce in voci:
            testo = re.search(r"<description>(.*?)</description>", voce).group(1)
            self.assertEqual("casa-it" in voce, "CIN: " + CIN_OK in testo, voce)
            self.assertEqual("casa-it" in voce, "CIN" in testo, voce)
        # la pagina vera: `cardHtml` eseguita sulle carte vere del server
        qui = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(qui, "deploy", "index.html"), encoding="utf-8") as f:
            funzione = re.search(r"(?ms)^function cardHtml\(a\)\{.*?^\}", f.read())
        self.assertIsNotNone(funzione, "PREMESSA: il cartellino non si trova nella pagina")
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: il cartellino non si puo' disegnare qui")
        # un CIN salvato prima che la forma si guardasse non deve diventare un pezzo di pagina
        storto = dict(carte["casa-it"], cin="<img src=x>")
        prova = """const favSet = () => new Set(), t = k => k, money = c => '' + c, stelle = () => '';
const esc = s => String(s).replace(/</g, '&lt;');
%s
console.log(JSON.stringify(%s.map(cardHtml)));""" % (
            funzione.group(0), json.dumps([carte["casa-it"], carte["casa-es"], storto]))
        e = subprocess.run([node, "-e", prova], capture_output=True, text=True, timeout=60)  # nosec B603  # noqa: S603
        disegni = [re.sub(r"(?s)<!--.*?-->", "", h) for h in json.loads(e.stdout or "[]")]
        self.assertEqual(3, len(disegni), e.stderr[-400:])
        self.assertIn(">CIN: %s<" % CIN_OK, disegni[0], "il cartellino non lo scrive")
        self.assertNotIn("CIN", disegni[1])
        self.assertIn("CIN: &lt;img src=x>", disegni[2])
        self.assertNotRegex(disegni[0], r"(hidden|display:\s*none)[^>]*>CIN", "c'e' ma non si vede")

    def _nella_pagina(self, regola, dati, raccogli, quanti=1):
        """Esegue con node il pezzo VERO di `deploy/index.html` che `regola` trova, coi `dati` del
        server, e torna quello che `raccogli` mette in `esito`. Cio' che il pezzo usa e qui non
        serve e' un oggetto che accetta tutto: si guarda solo quello che il pezzo SCRIVE."""
        qui = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(qui, "deploy", "index.html"), encoding="utf-8") as f:
            pezzi = re.findall(regola, f.read())
        self.assertEqual(quanti, len(pezzi), "PREMESSA: il pezzo non si trova nella pagina")
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: il pezzo della pagina non si puo' eseguire qui")
        prova = """const U = new Proxy(function () {}, {apply: () => U, construct: () => U, set: () => true,
  get: (_, k) => k === 'then' ? undefined : k === Symbol.toPrimitive ? () => '' : U});
const casella = (c = new Set()) => new Proxy({style: {}, figli: [], textContent: '', dataset: {},
  classList: {add: x => c.add(x), remove: x => c.delete(x), contains: x => c.has(x)},
  appendChild(x) { this.figli.push(x); }}, {get: (o, k) => k in o ? o[k] : U});
const caselle = {}, esito = [], dopo = [], DATI = %s;
const noti = {esito, caselle, dopo, DATI, r: DATI, msgs: casella(), api: async () => DATI,
  esc: s => String(s).replace(/</g, '&lt;'), money: c => '' + c, t: k => k, mt: k => k,
  L: {layerGroup: () => U, marker: () => ({addTo() { return this; }, bindPopup(h) { esito.push(h); }})},
  document: {createElement: casella, getElementById: id => caselle[id] = caselle[id] || casella(),
    addEventListener: U}, setTimeout: f => dopo.push(f), window: {L: U, apri: x => esito.push(x)}};
with (new Proxy(noti, {has: (o, k) => k in o || !(k in globalThis),
    get: (o, k) => k in o ? o[k] : k === Symbol.unscopables ? undefined : U})) {
  %s
  (async () => { %s; console.log(JSON.stringify(esito)); })();
}""" % (json.dumps(dati), "".join(pezzi), raccogli)
        e = subprocess.run([node, "-e", prova], capture_output=True, text=True, timeout=60)  # nosec B603  # noqa: S603
        self.assertEqual(0, e.returncode, e.stderr[-600:])
        return json.loads(e.stdout)

    def _una_in_italia_e_una_fuori(self):
        dove = {"lat_micro": 41890000, "lon_micro": 12492000}
        self.assertEqual(201, self._pub(paese="IT", cin=CIN_OK, slug="casa-it", **dove)[0])
        self.assertEqual(201, self._pub(paese="ES", slug="casa-es", titolo="Fuori", **dove)[0])

    def test_il_cin_si_legge_anche_sulla_mappa(self):
        """Voce 427, terza parte (trovata dalla seconda chat sulla PR 460): il fumetto della mappa ha
        titolo e prezzo, quindi e' un annuncio anche lui."""
        self._una_in_italia_e_una_fuori()
        s, mappa = self.g("GET", "/api/mappa")
        self.assertEqual({"casa-it": CIN_OK, "casa-es": ""},
                         {f["properties"]["slug"]: f["properties"].get("cin")
                          for f in mappa["features"]}, "il server non lo manda")
        fumetti = self._nella_pagina(r"(?ms)^async function caricaMappaPin\(\)\{.*?^\}", mappa,
                                     "await caricaMappaPin()")
        self.assertEqual(2, len(fumetti), "PREMESSA")
        for fumetto in fumetti:
            self.assertEqual("casa-it" in fumetto, ">CIN: %s<" % CIN_OK in fumetto, fumetto)
            self.assertEqual("casa-it" in fumetto, "CIN" in fumetto, fumetto)

    def test_il_cin_si_legge_anche_nelle_case_proposte_dalla_chat(self):
        """Voce 427, terza parte: la chat propone le case col prezzo, nella frase e nei pulsanti."""
        self._una_in_italia_e_una_fuori()
        for lingua in ("it", "en"):
            s, r = self.g("POST", "/api/chatbot",
                          {"testo": "trovami un alloggio", "citta": "Roma", "lang": lingua})
            self.assertEqual((200, "cerca", 2), (s, r.get("intento"), len(r.get("lista") or [])), r)
            righe = [x for x in r["risposta"].splitlines() if re.match(r"\d\. ", x)]
            pulsanti = self._nella_pagina(
                r"(?s)if\(r&&r\.lista&&r\.lista\.length\)\{.*?\n      \} \}", r,
                "esito.push(...msgs.figli.map(b => b.figli.map(f => f.textContent).join('')))")
            for scritte in (righe, pulsanti):
                self.assertEqual(2, len(scritte), r)
                for scritta in scritte:
                    self.assertEqual("Fuori" not in scritta, "CIN: " + CIN_OK in scritta, scritta)
                    self.assertEqual("Fuori" not in scritta, "CIN" in scritta, scritta)

    def test_la_casa_proposta_dalla_chat_si_apre_quando_la_tocchi(self):
        """Voce 433: nel riquadro della chat `apri` era il pulsante che lo apre, non la funzione che
        apre l'annuncio: l'ospite toccava la casa e non succedeva niente."""
        self._una_in_italia_e_una_fuori()
        s, r = self.g("POST", "/api/chatbot", {"testo": "trovami un alloggio", "citta": "Roma"})
        self.assertEqual(["casa-es", "casa-it"], [c["slug"] for c in r["lista"]], "PREMESSA")
        self.assertEqual(["casa-es", "casa-it"], self._nella_pagina(
            r"(?ms)^\(function\(\)\{\n  const apri=document\.getElementById\('cbApri'\).*?^\}\)\(\);", r,
            "caselle.cbInput.value = 'trovami un alloggio';"
            "await caselle.cbForm.onsubmit({preventDefault() {}});"
            "caselle.cbMsgs.figli.filter(x => x.className === 'bot cbAnnuncio').forEach(x => x.onclick())"))

    def test_toccata_la_casa_la_chat_si_fa_da_parte_e_sa_di_quale_si_parla(self):
        """Voce 433, seconda parte (trovata dalla seconda chat col browser): il riquadro restava
        davanti a «Prenota», e alla domanda dopo la chat non sapeva quale casa era aperta. Terza parte
        (ancora lei): chiusa la scheda la chat restava legata a quella casa e non cercava piu'
        niente, e di una casa aperta dalla mappa non sapeva. Qui gira la funzione vera che apre."""
        self._una_in_italia_e_una_fuori()
        s, r = self.g("POST", "/api/chatbot", {"testo": "trovami un alloggio", "citta": "Roma"})
        self.assertEqual(["casa-es", "casa-it"], [c["slug"] for c in r["lista"]], "PREMESSA")
        self.assertEqual(["", False, True, "casa-it", "", "casa-es", ""], self._nella_pagina(
            r"(?ms)^async function apri\(slug\)\{.*?^\}\n|^document\.getElementById\('close'\)\.onclick.*?\n"
            r"|^\(function\(\)\{\n  const apri=document\.getElementById\('cbApri'\).*?^\}\)\(\);", r,
            "api = async (dove, o) => { if (dove !== '/api/chatbot') return {};"
            "  esito.push(JSON.parse(o.body).slug); return DATI; };"
            "let aperta; window.apri = x => aperta = apri(x);"
            "const chiedi = async x => { caselle.cbInput.value = x;"
            "  await caselle.cbForm.onsubmit({preventDefault() {}}); };"
            "caselle.cbPannello.hidden = true; caselle.cbApri.onclick();"
            "await chiedi('trovami un alloggio'); esito.push(caselle.cbPannello.hidden);"
            "caselle.cbMsgs.figli.filter(x => x.className === 'bot cbAnnuncio')[1].onclick();"
            "await aperta; esito.push(caselle.cbPannello.hidden); await chiedi('avete il wifi?');"
            "caselle.close.onclick(); await chiedi(\"cercami un'altra casa a Roma\");"
            "await apri('casa-es'); await chiedi('e qui?');"
            "caselle.close.onclick(); await chiedi('quanto guadagna un host?')", 3))

    APRE = r"(?ms)^let I18N = .*?\n|^async function apri\(slug\)\{.*?^\}\n"

    def test_si_prenota_la_casa_toccata_per_ultima_anche_se_la_prima_risponde_dopo(self):
        """Voce 436 (trovata dalla seconda chat col browser): la risposta lenta della prima casa si
        scriveva sopra la seconda. L'ospite leggeva il nome di una e prenotava l'altra. Il ritardo si
        prova su ognuna delle tre risposte che la scheda aspetta."""
        giuste = ["casa-es", "prezzo di casa-es", "casa-es", "★ casa-es"]
        self.assertEqual([giuste] * 3, self._nella_pagina(
            self.APRE, {},
            "for (const passo of ['/api/catalogo/', '/api/recensioni/', '/api/concierge/quote']) {"
            "  let lenta; api = (dove, o) => new Promise(ok => {"
            "    const slug = o ? JSON.parse(o.body).alloggio_id : /casa-../.exec(dove)[0];"
            "    const rispondi = () => ok({titolo: slug, quote_token: 'prezzo di ' + slug,"
            "      recensioni: [{voto: slug}]});"
            "    if (slug === 'casa-it' && dove.startsWith(passo)) lenta = rispondi; else rispondi(); });"
            "  const prima = apri('casa-it'); await new Promise(r => setImmediate(r));"
            "  await apri('casa-es'); lenta(); await prima;"
            "  esito.push([caselle.mTitolo.textContent, QUOTE, caselle.modal.dataset.slug,"
            "    /★ casa-../.exec(caselle.mRecensioni.innerHTML)[0]]); }", 2))

    def test_cambiate_le_date_mentre_arriva_il_prezzo_vale_quello_delle_date_nuove(self):
        """Voce 436, terza strada (seconda chat): la scheda si apre quando arriva il prezzo, e con la
        rete lenta intanto si fa in tempo a cambiare le date o gli ospiti. Si prenotavano quelli di
        prima, che la scheda non scrive. Senza cambi si chiede una volta sola."""
        self.assertEqual([["2,1,1", 2], ["1,2,1", 2], ["1,1,2", 2], ["1,1,1", 1]], self._nella_pagina(
            self.APRE, {},
            "const campi = ['checkin', 'checkout', 'ospiti']; setInterval = () => 0;"
            "for (const campo of [...campi, null]) {"
            "  campi.forEach(c => document.getElementById(c).value = '1'); let lenta, chiesti = 0;"
            "  api = (dove, o) => new Promise(ok => { const d = o ? JSON.parse(o.body) : {};"
            "    const rispondi = () => ok({titolo: 'casa', scade_a: 9e9,"
            "      quote_token: [d.check_in, d.check_out, d.party].join()});"
            "    if (o && !chiesti++) lenta = rispondi; else rispondi(); });"
            "  const aperta = apri('casa-it'); await new Promise(r => setImmediate(r));"
            "  if (campo) document.getElementById(campo).value = '2';"
            "  lenta(); await aperta; esito.push([QUOTE, chiesti]); }", 2))

    def test_con_una_casa_aperta_se_ne_tocca_un_altra_e_il_prezzo_vecchio_sparisce(self):
        """Voce 436, l'altra strada: la chat sta sopra la scheda, quindi con una casa aperta se ne
        puo' toccare un'altra. Finche' il prezzo nuovo non arriva non si prenota niente; se la casa
        nuova non si legge, resta com'era quella di prima."""
        self.assertEqual([["casa-it", "prezzo di casa-it", ""], ["casa-it", "prezzo di casa-it", ""],
                          ["casa-es", None, "none", ""], ["casa-es", "prezzo di casa-es", ""]],
                         self._nella_pagina(
            self.APRE, {},
            "const giro = () => new Promise(r => setImmediate(r)); let lenta; setInterval = () => 0;"
            "const letto = () => [caselle.mTitolo.textContent, QUOTE, caselle.btnPrenota.style.display];"
            "api = (dove, o) => new Promise(ok => {"
            "  const slug = o ? JSON.parse(o.body).alloggio_id : /casa-../.exec(dove)[0];"
            "  if (slug === 'casa-no') return ok({errore: 'non_trovato'});"
            "  const rispondi = () => ok({titolo: slug, quote_token: 'prezzo di ' + slug, scade_a: 9e9});"
            "  if (slug === 'casa-es' && o) lenta = rispondi; else rispondi(); });"
            "await apri('casa-it'); esito.push(letto());"
            "await apri('casa-no'); esito.push(letto());"
            "const seconda = apri('casa-es'); await giro();"
            "esito.push([...letto(), caselle.mQuote.innerHTML]);"
            "lenta(); await seconda; esito.push(letto())", 2))

    def test_la_chat_non_si_apre_da_sola_sopra_la_casa_che_si_sta_guardando(self):
        """Voce 437 (trovata dalla seconda chat): dopo mezzo minuto la chat si presentava da sola e
        sul telefono copriva «Prenota». Se una casa e' stata toccata non si presenta piu'."""
        self.assertEqual(["si presenta", "toccata una casa"], self._nella_pagina(
            self.APRE + r"|^\(function\(\)\{\n  const apri=document\.getElementById\('cbApri'\).*?^\}\)\(\);",
            {}, "caselle.cbPannello.hidden = true; caselle.cbApri.click = () => esito.push('si presenta');"
            "dopo.forEach(f => f()); esito.push('toccata una casa');"
            "apri('casa-it'); dopo.forEach(f => f())", 3))

    def test_la_casa_toccata_si_apre_sopra_una_chat_gia_aperta(self):
        """Voce 437, seconda strada (trovata dalla seconda chat): la chat si era aperta PRIMA; poi si
        tocca una casa dell'elenco e la scheda si apriva sotto, con «Prenota» coperto. Il pulsante
        della chat lo dice anche a chi usa un lettore di schermo."""
        casa = {"titolo": "Casa", "lingua": {}, "recensioni": []}
        self.assertEqual([False, "aria-expanded=false", True, "casa-it"], self._nella_pagina(
            self.APRE, casa, "const chat = document.getElementById('cbPannello'); chat.hidden = false;"
            "document.getElementById('cbApri').setAttribute = (k, v) => esito.push(k + '=' + v);"
            "esito.push(chat.hidden); await apri('casa-it');"
            "esito.push(chat.hidden, caselle.modal.dataset.slug)", 2))

    def test_la_finestra_della_home_lo_scrive_davvero(self):
        self._una_in_italia_e_una_fuori()
        for slug, atteso in (("casa-it", "CIN: " + CIN_OK), ("casa-es", "")):
            s, casa = self.g("GET", "/api/catalogo/" + slug)
            self.assertEqual([atteso], self._nella_pagina(
                r"(?ms)^async function apri\(slug\)\{.*?^\}", casa,
                "await apri('x'); esito.push(caselle.mCin.textContent)"))

    def test_un_cin_storto_gia_in_archivio_non_diventa_un_pezzo_di_pagina(self):
        """Salvato prima che la forma si guardasse: dove si scrive HTML va scritto come testo."""
        from fase83_server import feed_rss_xml, pagina_alloggio_html
        self._una_in_italia_e_una_fuori()
        con = sqlite3.connect(self.dir + "/c.db")
        try:
            with con:
                con.execute("UPDATE alloggi SET cin='<img src=x>' WHERE slug='casa-it'")
        finally:
            con.close()
        fumetti = self._nella_pagina(r"(?ms)^async function caricaMappaPin\(\)\{.*?^\}",
                                     self.g("GET", "/api/mappa")[1], "await caricaMappaPin()")
        for dove, scritto in (("mappa", "".join(fumetti)), ("feed", feed_rss_xml(self.sis)),
                              ("pagina", pagina_alloggio_html(self.sis, "casa-it"))):
            self.assertIn("CIN: &lt;img src=x", scritto, dove)
            self.assertNotIn("<img src=x", scritto, dove)

    def test_bozza_italia_senza_cin_ammessa(self):
        s, o = self._pub(paese="IT", stato="bozza", slug="casa-bozza")
        self.assertEqual(s, 201, o)

    def test_estero_senza_cin_ammesso(self):
        # il paese VUOTO non e' «estero»: e' un paese che manca (17/11, sotto)
        for paese in ("ES", "FR", "US"):
            s, o = self._pub(paese=paese, slug="casa-%s" % paese.lower())
            self.assertEqual(s, 201, (paese, o))

    def test_senza_paese_un_annuncio_non_va_online(self):
        """17/11, misurato in produzione: «casa-test», citta' Roma, paese «XX» (la voce «—» del
        pannello), senza CIN e PUBBLICATA. Per il codice una casa a Roma «non e' in Italia»:
        online senza CIN (Reg. UE 2024/1028) e senza la ritenuta sugli affitti brevi al
        pagamento (`_in_italia`, `opera_ritenuta`). Dove sta la casa lo deve dire l'host."""
        for paese in ("", "XX", " xx ", None):
            with self.subTest(paese=paese):
                extra = {} if paese is None else {"paese": paese}
                s, o = self._pub(slug="casa-np-%d" % (len(paese) if paese else 0), **extra)
                self.assertEqual((422, "paese_obbligatorio"), (s, o.get("errore")),
                                 "un annuncio senza paese va online: %r" % (o,))
        # la regola da sola, con quello che puo' arrivare dall'archivio o da una chiamata storta
        from fase83_server import _manca_per_pubblicare as regola
        for paese, cin, atteso in ((" xx ", CIN_OK, "paese_obbligatorio"),
                                   ("\tXX\n", "", "paese_obbligatorio"),
                                   (" ", CIN_OK, "paese_obbligatorio"),
                                   (None, CIN_OK, "paese_obbligatorio"),
                                   (42, CIN_OK, "paese_obbligatorio"),
                                   (" it ", "", "cin_obbligatorio_italia"),
                                   ("Italia", "   ", "cin_obbligatorio_italia"),
                                   ("IT", None, "cin_obbligatorio_italia"),
                                   # comincia bene e finisce male: la forma si guarda tutta
                                   ("IT", CIN_OK[:10] + "ABCDEFGH-X", "cin_non_valido"),
                                   ("IT", "X" + CIN_OK, "cin_non_valido"),
                                   (" it ", CIN_OK, None), ("ES", "", None), ("JP", None, None)):
            with self.subTest(regola=(paese, cin)):
                self.assertEqual(atteso, regola(paese, cin))

    def test_un_paese_che_non_e_nell_elenco_non_va_online(self):
        """Voce 426: «Italien» o «IT.» non erano nei modi di dire Italia, quindi per il server una
        casa a Roma era «estero»: in vetrina senza CIN, e senza ritenuta al pagamento. Vale per
        tutte le strade che mettono online: salvataggio, pulsante dell'host, pulsante admin."""
        for n, paese in enumerate(("Italien", "Italie", "Itália", "IT.", "I T", "IT\u200b", "ＩＴ",
                                   "380", "Repubblica Italiana", "Roma", "ZZ", "EU", "Spagna")):
            with self.subTest(paese=paese):
                slug = "casa-strana-%d" % n
                s, o = self._pub(paese=paese, slug=slug)
                self.assertEqual((422, "paese_obbligatorio"), (s, o.get("errore")), o)
                self.assertIsNone(self.sis.catalogo.dettaglio(slug), "in vetrina senza CIN")
                # la bozza si salva come sempre, e da li' nessun pulsante la mette online
                s, o = self._pub(paese=paese, slug=slug, stato="bozza")
                self.assertEqual(201, s, o)
                for rotta, h in (("/api/host/stato", self.tk),
                                 ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
                    s, o = self.g("POST", rotta, {"slug": slug, "stato": "pubblicato"}, h)
                    self.assertEqual((422, "paese_obbligatorio"), (s, o.get("errore")), (rotta, o))
                self.assertIsNone(self.sis.catalogo.dettaglio(slug), "in vetrina senza CIN")

    def test_ogni_paese_del_menu_va_online_e_l_elenco_e_uno_solo(self):
        """L'altra direzione: il server non rifiuta nessun paese che il pannello fa scegliere, e non
        ne accetta uno che il pannello non ha."""
        import fase83_server
        qui = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(qui, "deploy", "host.html"), encoding="utf-8") as f:
            pagina = f.read()
        menu = pagina[pagina.index('<select id="p_paese">'):]
        menu = set(re.findall(r'<option value="([A-Z]{2})"', menu[:menu.index("</select>")]))
        resto = pagina[pagina.index("getElementById('p_paese'), gia="):]
        resto = set(re.findall(r"\b[A-Z]{2}\b", resto[resto.index("('AD "):resto.index(".split(")]))
        self.assertGreater(len(menu), 10, "PREMESSA: il menu del pannello non si legge")
        self.assertGreater(len(resto), 200, "PREMESSA: l'elenco del pannello non si legge")
        self.assertEqual(menu | resto, set(getattr(fase83_server, "PAESI_ISO", ())))
        for paese in sorted((menu | resto) - {"IT"}):
            with self.subTest(paese=paese):
                self.assertIsNone(fase83_server._manca_per_pubblicare(paese.lower(), ""))

    def test_un_annuncio_importato_arriva_come_bozza(self):
        """17/11, variante: `/api/host/importa` (fase77) costruiva la scheda senza paese ne' CIN
        con lo stato di serie «pubblicato», e non passava da nessun controllo: una casa a Roma
        importata da Booking andava online subito, senza CIN. Arriva in bozza: l'host sceglie il
        paese (e il CIN in Italia) e pubblica dal pannello, coi controlli di tutti."""
        s, r = self.g("POST", "/api/host/importa",
                      {"sorgente": "canonico", "dati": {"titolo": "Importata", "citta": "Roma",
                                                        "prezzo_notte": "80.00", "capacita": 2}},
                      self.tk)
        _slug = (r.get("risultati") or [{}])[0].get("slug")
        self.assertTrue(s == 200 and r.get("importati") == 1 and _slug, (s, r))
        self.assertEqual("bozza", self.sis.catalogo.dettaglio_owner(_slug).get("stato"),
                         "un annuncio importato va online senza paese ne' CIN")
        s, det = self.g("GET", "/api/catalogo/" + _slug)
        self.assertNotEqual(200, s, "l'annuncio importato e' gia' in vetrina: %r" % (det,))

    def test_senza_paese_la_bozza_si_salva(self):
        # l'altra direzione: come per il CIN, la bozza resta salvabile
        s, o = self._pub(paese="XX", stato="bozza", slug="casa-np-bozza")
        self.assertEqual(201, s, o)

    def _bozza_poi_stato(self, rotta, headers, paese, cin=""):
        """Bozza salvata (ammessa anche senza CIN o senza paese), poi «Pubblica» dalla lista."""
        slug = self._slug_st(rotta, paese, cin)
        s, o = self._pub(paese=paese, cin=cin, stato="bozza", slug=slug)
        self.assertEqual(201, s, o)
        s, o = self.g("POST", rotta, {"slug": slug, "stato": "pubblicato"}, headers)
        return s, o, self.sis.catalogo.dettaglio_owner(slug).get("stato")

    @staticmethod
    def _slug_st(rotta, paese, cin):
        return "casa-%s-%s-%s" % ("adm" if "admin" in rotta else "host",
                                  (paese or "vuoto").lower(), "cin" if cin else "nocin")

    def test_il_pulsante_pubblica_non_scavalca_cin_e_paese(self):
        """18/11, terza variante: `/api/host/stato` (pulsante «Pubblica» di «I miei alloggi»)
        metteva online QUALUNQUE bozza, senza guardare ne' paese ne' CIN. E la quarta: la stessa
        cosa dal pannello admin (`/api/admin/alloggio_stato`, «ripubblica»). La regola e' una
        sola per tutte le strade."""
        for rotta, h in (("/api/host/stato", self.tk),
                         ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
            for paese, atteso in (("IT", "cin_obbligatorio_italia"), ("XX", "paese_obbligatorio"),
                                  ("", "paese_obbligatorio")):
                with self.subTest(rotta=rotta, paese=paese):
                    s, o, stato = self._bozza_poi_stato(rotta, h, paese)
                    self.assertEqual((422, atteso, "bozza"), (s, o.get("errore"), stato),
                                     "una bozza senza i dati di legge va online: %r" % (o,))
                    # SOSPENDERE resta sempre possibile, anche senza CIN ne' paese: e' come il
                    # fondatore ha tolto `casa-test` dalla vetrina il 18/11
                    slug = self._slug_st(rotta, paese, "")
                    s, o = self.g("POST", rotta, {"slug": slug, "stato": "sospeso"}, h)
                    self.assertEqual((200, "sospeso"), (
                        s, self.sis.catalogo.dettaglio_owner(slug).get("stato")), o)
            # un annuncio che non c'e': «rifiutato» come prima, non un errore del server
            s, o = self.g("POST", rotta, {"slug": "casa-che-non-esiste", "stato": "pubblicato"}, h)
            self.assertEqual((422, "rifiutato"), (s, o.get("stato")), o)

    def test_il_pulsante_pubblica_funziona_coi_dati_giusti(self):
        # l'altra direzione: con il CIN in Italia, o all'estero, «Pubblica» va online
        for rotta, h in (("/api/host/stato", self.tk),
                         ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
            for paese, cin in (("IT", CIN_OK), ("ES", "")):
                with self.subTest(rotta=rotta, paese=paese):
                    s, o, stato = self._bozza_poi_stato(rotta, h, paese, cin)
                    self.assertEqual((200, "pubblicato"), (s, stato), o)
                    # sospendere resta sempre possibile (anche senza CIN: e' il modo di uscire)
                    s, o = self.g("POST", rotta, {"slug": self._slug_st(rotta, paese, cin),
                                                  "stato": "sospeso"}, h)
                    self.assertEqual(200, s, o)

    def test_la_gara_pubblica_contro_salvataggio_senza_cin(self):
        """18/11, la gara di `_host_stato` (e del «ripubblica» admin): la regola legge paese e
        CIN, POI scrive 'pubblicato' con un'altra operazione. Se in mezzo l'host salva la stessa
        bozza togliendo il CIN, la scrittura mette online i dati letti PRIMA: annuncio in Italia
        pubblicato senza CIN. Qui il salvataggio viene lanciato proprio fra la lettura e la
        scrittura; lettura-e-scrittura devono essere UN gesto, come il salvataggio."""
        for rotta, h in (("/api/host/stato", self.tk),
                         ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
            with self.subTest(rotta=rotta):
                a = self._gara_stato_contro_salvataggio(rotta, h)
                self.assertFalse(a.get("stato") == "pubblicato" and not a.get("cin"),
                                 "in Italia online senza CIN dopo la gara: %r" % (a,))

    def _gara_stato_contro_salvataggio(self, rotta, h):
        """«Pubblica» su una bozza italiana col CIN; il salvataggio che toglie il CIN parte fra
        la lettura della regola e la scrittura dello stato. Torna l'annuncio come resta."""
        slug = "casa-gara-" + ("adm" if "admin" in rotta else "host")
        s, o = self._pub(paese="IT", cin=CIN_OK, stato="bozza", slug=slug)
        self.assertEqual(201, s, o)
        vero = self.sis.catalogo.imposta_stato
        salvato, fili = threading.Event(), []

        def senza_cin():
            self._pub(paese="IT", cin="", stato="bozza", slug=slug)
            salvato.set()

        def scrittura_in_ritardo(sl, st):
            fili.append(threading.Thread(target=senza_cin))
            fili[0].start()
            salvato.wait(1.0)   # senza serratura il salvataggio entra qui
            return vero(sl, st)

        with mock.patch.object(self.sis.catalogo, "imposta_stato", scrittura_in_ritardo):
            self.g("POST", rotta, {"slug": slug, "stato": "pubblicato"}, h)
        self.assertEqual(1, len(fili), "la scrittura dello stato non e' passata di qui")
        fili[0].join(5)
        self.assertFalse(fili[0].is_alive(), "il salvataggio concorrente e' bloccato")
        return self.sis.catalogo.dettaglio_owner(slug)

    def test_cin_storpio_422(self):
        for finto in ("cattivo!", "CIAOCIAO"):
            s, o = self._pub(paese="IT", cin=finto, slug="casa-storpia")
            self.assertEqual((422, "cin_non_valido"), (s, o.get("dettaglio")), o)
            self.assertIsNone(self.sis.catalogo.dettaglio_owner("casa-storpia"))

    def test_un_cin_inventato_salvato_prima_non_torna_online_col_pulsante(self):
        """27/12: gli annunci di prova col CIN inventato sono gia' nell'archivio. «Pubblica» dalla
        lista (host e admin) non ripassa dalla scheda: guardava solo che il campo fosse pieno."""
        for rotta, h in (("/api/host/stato", self.tk),
                         ("/api/admin/alloggio_stato", {"X-Admin-Key": "ak"})):
            with self.subTest(rotta=rotta):
                s, o, stato = self._bozza_poi_stato(rotta, h, "IT", CIN_OK)
                self.assertEqual((200, "pubblicato"), (s, stato), "PREMESSA: %r" % (o,))
                slug = self._slug_st(rotta, "IT", CIN_OK)
                self.assertEqual(200, self.g("POST", rotta, {"slug": slug, "stato": "sospeso"}, h)[0])
                con = sqlite3.connect(f"{self.dir}/c.db")
                try:
                    with con:
                        n = con.execute("UPDATE alloggi SET cin='CIAOCIAO' WHERE slug=?",
                                        (slug,)).rowcount
                finally:
                    con.close()
                self.assertEqual(1, n, "PREMESSA")
                s, o = self.g("POST", rotta, {"slug": slug, "stato": "pubblicato"}, h)
                self.assertEqual((422, "cin_non_valido", "sospeso"),
                                 (s, o.get("errore"),
                                  self.sis.catalogo.dettaglio_owner(slug)["stato"]), o)

    def test_il_pannello_usa_la_stessa_forma_del_server(self):
        """Il pannello ferma il codice prima di spedirlo, e con la stessa regola del server: due
        regole diverse rifiuterebbero un CIN vero da una parte sola."""
        from fase57_vetrina import FORMA_CIN
        qui = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(qui, "deploy", "host.html"), encoding="utf-8") as f:
            pagina = f.read()
        righe = [r for r in pagina.split("\n") if "cin" in r and ".test(" in r and "fraseErrore" in r]
        self.assertEqual(1, len(righe), "il pannello non controlla la forma del CIN")
        # 27/12, trovato rileggendo: con una casa all'estero il campo e' nascosto, ma un CIN rimasto
        # scritto li' fermava il salvataggio con un errore su un campo che l'host non vede.
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: la riga della pagina non si puo' eseguire qui")
        riga = re.search(r"(?m)^ *const cin *=.*$", pagina)
        self.assertIsNotNone(riga, "il CIN da spedire non si decide in un punto solo")
        self.assertRegex(pagina, r"(?m)^ +cin,$")
        prova = """const c = {}; const document = {getElementById: i => ({value: c[i]})};
console.log(JSON.stringify([['IT', ' it1 '], ['', 'x'], ['FR', 'x']].map(([p, v]) => {
  c.p_paese = p; c.p_cin = v; %s return cin; })));""" % riga.group(0)
        e = subprocess.run([node, "-e", prova], capture_output=True, text=True, timeout=60)  # nosec B603  # noqa: S603
        self.assertEqual(["IT1", "X", ""], json.loads(e.stdout or "null"), e.stderr[-400:])
        self.assertIn("/^" + FORMA_CIN.pattern + "$/.test(", righe[0])
        self.assertIn("fraseErrore('cin_non_valido')", righe[0])


if __name__ == "__main__":
    unittest.main()
