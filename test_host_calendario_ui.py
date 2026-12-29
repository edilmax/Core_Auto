"""
Guardia UI pannelli (statica, zero browser): ogni helper JS USATO in una pagina
deve essere DEFINITO nella stessa pagina (le pagine deploy/*.html sono
self-contained: un solo <script> inline, nessun include condiviso).

Bug #34 (provato staticamente): host.html chiamava money() — definita SOLO in
admin.html/index.html (copia-incolla cross-pagina) — dentro il handler del
bottone "💶 Prezzi": ReferenceError alla prima cella con prezzo, calendario
prezzi MORTO nel browser mentre la suite era verde (gap #1: niente E2E).
"""
import json
import os
import re
import shutil
import subprocess  # nosec B404 - si lancia solo node, sui pezzi veri della pagina
import unittest

BASE = os.path.dirname(os.path.abspath(__file__))
PAGINE = ("host.html", "index.html", "admin.html")
HELPERS = ("money", "fmt", "valExp", "valSym", "toCents")


def _testo(pagina):
    with open(os.path.join(BASE, "deploy", pagina), encoding="utf-8") as f:
        return f.read()


class TestHelperDefinitiPerPagina(unittest.TestCase):
    def test_helper_usati_sono_definiti_nella_stessa_pagina(self):
        for pagina in PAGINE:
            t = _testo(pagina)
            for nome in HELPERS:
                tutti = len(re.findall(r"(?<![\w.$])%s\(" % nome, t))
                defs = len(re.findall(r"function\s+%s\(" % nome, t)) + \
                    len(re.findall(r"(?:const|let|var)\s+%s\s*=" % nome, t))
                chiamate = tutti - len(re.findall(r"function\s+%s\(" % nome, t))
                if chiamate > 0:
                    self.assertGreater(
                        defs, 0,
                        "%s: %s() usato %d volte ma MAI definito in pagina "
                        "(classe bug #34)" % (pagina, nome, chiamate))

    def test_host_niente_money(self):
        """host.html usa fmt() (sua, per-valuta): money() non deve riapparire."""
        self.assertNotIn("money(", _testo("host.html"))

    def test_host_calendario_prezzi_gestisce_chiuso(self):
        """La vista prezzi colora anche lo stato 'chiuso' (emesso da fase119).

        2026-07-18 (semaforo universale): il controllo per-stringa `c.stato==='chiuso'`
        e' stato sostituito dalla mappa UNICA `SEMAFORO`, che DEVE coprire il dialetto
        di fase119 (prenotato/venduto/chiuso) e la vista prezzi DEVE usarla."""
        t = _testo("host.html")
        i = t.index("const SEMAFORO")
        mappa = t[i:i + 220]
        for stato in ("chiuso:", "prenotato:", "venduto:"):
            self.assertIn(stato, mappa, "SEMAFORO non copre lo stato %s" % stato)
        # la vista prezzi consulta la mappa (non piu' if per-stringa)
        self.assertIn("SEMAFORO[c.stato]", t)


class TestNessunaCasellaDiPrezzoPARTEGIASCRITTA(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    LA FAMIGLIA, non l'esemplare (METODO v4, PARTE 10 direzione 7 «valori scritti a mano»):
    una casella del pannello che SCRIVE un prezzo non parte mai con un numero dentro.
    Il 2026-09-15 il fondatore ha caricato un annuncio a 1 EUR e il pannello ha aperto il
    periodo a 90: `r_prezzo` partiva con `value="90"`, `d_prezzo` e `p_prezzo` con
    `value="95"` — presenti dal commit ae36668 del 13/7 e mai tolti. Chi non le cambia
    vende alla cifra di qualcun altro, e l'ospite paga quella.

    ⛔ Gli id NON sono scritti a mano: si LEGGONO dal pannello (chi manda
    `prezzo_notte_cents` o `prezzo_netto_cents` al server). Una casella nuova entra da sola
    nel perimetro, ed e' il motivo per cui questa guardia chiude la famiglia invece di
    inseguire i tre esemplari di oggi.
    ⛔ COSA NON ESAMINA (D18 punto 3): le caselle che non fissano un prezzo per notte
    (tassa di soggiorno, sconti, unita') e i due calcolatori che non mandano niente al
    server (`tr_prezzo` della trasparenza, `dp_base` del prezzo suggerito).
    """

    RE_CASELLE = re.compile(
        r"(?:prezzo_notte_cents|prezzo_netto_cents)\s*:\s*toCents\(\s*"
        r"document\.getElementById\('([^']+)'\)")

    def test_le_caselle_che_scrivono_un_prezzo_partono_VUOTE(self):
        t = _testo("host.html")
        ids = sorted(set(self.RE_CASELLE.findall(t)))
        # PREMESSA (sbaglio S1: il vuoto non e' una misura). Se la lettura non trovasse piu'
        # nessuna casella, «nessuna e' precompilata» sarebbe un verde che non ha guardato.
        self.assertGreaterEqual(
            len(ids), 3,
            "misura non valida: nel pannello ho letto %d caselle che scrivono un prezzo "
            "(attese almeno 3: annuncio, giorno, periodo). La lettura non parla piu' del "
            "codice di oggi." % len(ids))
        precompilate = []
        for nome in ids:
            tag = re.search(r"<input[^>]*\bid=\"%s\"[^>]*>" % re.escape(nome), t)
            self.assertIsNotNone(
                tag, "la casella %s e' usata dal pannello ma non ha un <input> in pagina" % nome)
            val = re.search(r"\bvalue=\"([^\"]*)\"", tag.group(0))
            if val and val.group(1).strip():
                precompilate.append("%s=%s" % (nome, val.group(1)))
        self.assertEqual(
            precompilate, [],
            "queste caselle di PREZZO partono gia' scritte, e l'host che non le cambia vende "
            "a quella cifra: %s (lette %d caselle dal pannello)"
            % (", ".join(precompilate), len(ids)))

    def test_ogni_casella_di_prezzo_RIFIUTA_il_vuoto(self):
        """⛔ IL VUOTO NON E' ZERO, ma il pannello lo trasformava in zero.

        Per `BV.toCents` (deploy/app.js) una casella vuota vale zero: svuotarla e
        premere il pulsante aprirebbe le notti IN REGALO, con un «✅» in faccia. E' il
        difetto che nasce dalla riparazione di sopra, quindi la riparazione porta con se'
        il suo rifiuto — e questa guardia pretende che ci sia per OGNI casella di prezzo
        letta dal pannello, non per le tre di oggi (D19: una difesa si mette alla prova).
        ⛔ COSA NON ESAMINA (D18 punto 3): che il rifiuto stia PRIMA della chiamata al
        server — quello lo vede il giro col browser, non una lettura del sorgente.
        """
        t = _testo("host.html")
        ids = sorted(set(self.RE_CASELLE.findall(t)))
        self.assertGreaterEqual(
            len(ids), 3,
            "misura non valida: ho letto %d caselle di prezzo nel pannello" % len(ids))
        senza_rifiuto = [
            nome for nome in ids
            if not re.search(
                r"if\(!document\.getElementById\('%s'\)\.value\.trim\(\)\)" % re.escape(nome), t)]
        self.assertEqual(
            senza_rifiuto, [],
            "queste caselle di prezzo non rifiutano il vuoto, e un vuoto vale ZERO: %s "
            "(lette %d caselle dal pannello)" % (", ".join(senza_rifiuto), len(ids)))


class TestLaCifraScrittaDaUnaPersona(unittest.TestCase):
    """Voce 435: «1.200,00» metteva la casa in vendita a un euro e venti. In una casella `type=number`
    il browser butta via un separatore PRIMA che la pagina legga, e quello che resta e' «1.20000».
    Le caselle che muovono soldi sono di testo e le legge `BV.toCents`; se la cifra si puo' leggere
    in due modi non parte niente.
    COSA NON ESAMINA: i calcolatori che non mandano niente al server (`SOLO_CONTI`), il filtro del
    prezzo nella ricerca dell'ospite, e che cosa scrive davvero una tastiera (lo fa il browser)."""

    SOLO_CONTI = {"tr_prezzo", "dp_base", "dp_occ"}
    PAGINE_COI_SOLDI = ("host.html", "admin.html")
    RE_LETTE = re.compile(r"[tT]oCents\(\s*document\.getElementById\('([^']+)'(?:\+i)?\)\.value")

    def _node(self, programma):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: i pezzi della pagina non si possono eseguire qui")
        e = subprocess.run([node, "-"], input=programma, capture_output=True,  # nosec B603  # noqa: S603
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, e.returncode, e.stderr[-900:])
        return json.loads(e.stdout)

    def _leggi_cifre(self, coppie):
        """Centesimi letti da `BV.toCents` (app.js vero) per ogni (scritto, valuta); None = si ferma."""
        return self._node("const window = {}, document = {};\n%s\nconsole.log(JSON.stringify(%s.map("
                          "([t, v]) => window.BV.toCents(t, v))));" % (_testo("app.js"), json.dumps(coppie)))

    def test_le_caselle_dei_soldi_sono_di_testo_e_le_legge_una_funzione_sola(self):
        trovate, sbagliate = set(), []
        for pagina in self.PAGINE_COI_SOLDI:
            t = _testo(pagina)
            for nome in set(self.RE_LETTE.findall(t)):
                trovate.add(nome)
                tag = re.search(r'<input[^>]*\bid="%s(?:\$\{i\})?"[^>]*>' % re.escape(nome), t)
                self.assertIsNotNone(tag, "%s: %s non ha un <input>" % (pagina, nome))
                if 'type="text"' not in tag.group(0) or 'inputmode="decimal"' not in tag.group(0):
                    sbagliate.append("%s %s" % (pagina, nome))
            altre = set(re.findall(r"parseFloat\(document\.getElementById\('([^']+)'", t)) - self.SOLO_CONTI
            self.assertEqual(set(), altre, "%s: soldi letti senza BV.toCents" % pagina)
        self.assertEqual({"p_prezzo", "p_tax_pp", "d_prezzo", "r_prezzo", "eur_", "pzp_"}, trovate)
        self.assertEqual([], sbagliate, "qui il browser cambia la cifra prima che la leggiamo noi")

    def test_la_stessa_cifra_scritta_in_ogni_modo_vale_uguale(self):
        """La cifra la compone Python, coi quattro modi di mettere i separatori; la legge la pagina."""
        attese = {}
        for cent in (1, 99, 120, 8999, 95050, 99999, 100000, 120000, 120050, 1234500, 123456789):
            intero, resto = divmod(cent, 100)
            for migliaia, virgola in (("", "."), ("", ","), (".", ","), (",", ".")):
                scritto = "{:,}".format(intero).replace(",", migliaia)
                attese[scritto + virgola + "%02d" % resto, "EUR"] = cent
                if resto % 10 == 0:
                    attese[scritto + virgola + "%d" % (resto // 10), "EUR"] = cent
                if not resto:
                    attese[scritto, "EUR"] = cent
                    attese[scritto, "JPY"] = intero
                    attese[" " + scritto + " ", "EUR"] = cent
        attese["", "EUR"] = 0        # il vuoto lo rifiuta gia' chi chiama
        self.assertGreater(len(attese), 60, "PREMESSA: le scritture provate sono poche")
        coppie = sorted(attese)
        lette = dict(zip(coppie, self._leggi_cifre(coppie)))
        self.assertEqual({}, {c: (attese[c], lette[c]) for c in coppie if attese[c] != lette[c]})

    def test_una_cifra_che_si_legge_in_due_modi_non_diventa_un_numero(self):
        """Le prime tre sono quello che un `type=number` lasciava di «1.200,00», «1.200,50», «1.200.000»."""
        coppie = [(t, "EUR") for t in (
            "1.20000", "1.20050", "1.200000", "0.125", "1.2000", "1.20.30", "1.200.5", "1,2,3", "1.200,00,1",
            "1 200", "-5", "+5", "12e3", "abc", "€ 5", ".", ",50", "0.500", "0,500", "1200.500")]
        coppie += [("1200.50", "JPY"), ("1200,5", "JPY"), ("1.200,50", "JPY")]
        lette = self._leggi_cifre(coppie)
        self.assertEqual([], [(c, n) for c, n in zip(coppie, lette) if n is not None])

    def _premo(self, bottone, campi):
        """(quello che parte verso il server, la scritta) premendo il pulsante vero di `host.html`."""
        pezzi = re.findall(r"(?ms)^document\.getElementById\('%s'\)\.onclick = async \(\)=>\{.*?^\};"
                           % bottone, _testo("host.html"))
        self.assertEqual(1, len(pezzi), "PREMESSA: il pulsante %s non si trova" % bottone)
        return self._node("""const window = {}, nodi = {}, scritti = %s;
const document = {getElementById: id => nodi[id] || (nodi[id] =
  {value: id in scritti ? scritti[id] : '2', checked: false, textContent: ''})};
%s
const toCents = window.BV.toCents, T = k => k, fraseErrore = c => c, confirm = () => true, CURRENT_VALUTA = 'EUR';
const nuovaChiaveInvio = () => 'chiave', casaInvio = () => 'casa', CASE_SENZA_RISPOSTA = new Set();
const caricaMiei = () => {}, PIN_MANUALE = false, BASE_CARICATO = 0;
let CHIAVE_INVIO = null, partito = null;
const post = async (u, corpo) => { partito = corpo; return {status: 422, data: {errore: 'risposta_finta'}}; };
%s
nodi['%s'].onclick().then(() => console.log(JSON.stringify([partito,
  Object.keys(nodi).filter(k => k.startsWith('msg')).map(k => nodi[k].textContent).join(' ')])));
""" % (json.dumps(campi), _testo("app.js"), pezzi[0], bottone))

    def test_i_tre_pulsanti_dell_host_si_fermano_davanti_a_una_cifra_non_chiara(self):
        annuncio = {"p_valuta": "EUR", "p_paese": "FR", "p_slug": "", "p_tax_pp": "2,50"}
        for bottone, casella, voce, altre in (
                ("btnPubblica", "p_prezzo", "prezzo_notte_cents", annuncio),
                ("btnPubblica", "p_tax_pp", "tassa_pp_notte_cents", dict(annuncio, p_prezzo="95")),
                ("btnDisp", "d_prezzo", "prezzo_netto_cents", {}),
                ("btnRange", "r_prezzo", "prezzo_netto_cents", {})):
            with self.subTest(bottone=bottone, casella=casella):
                partito, _detto = self._premo(bottone, dict(altre, **{casella: "1.200,50"}))
                self.assertEqual(120050, (partito or {}).get(voce))
                partito, detto = self._premo(bottone, dict(altre, **{casella: "1.20000"}))
                self.assertIsNone(partito, "la cifra non e' chiara ed e' partita lo stesso")
                self.assertIn("cifra_non_chiara", detto)

    def test_la_frase_che_spiega_c_e_in_tutte_le_lingue(self):
        frasi = self._node("const window = {}, document = {};\n%s\nconsole.log(JSON.stringify(Object.keys("
                           "window.BV.ERR_AUTH).map(l => window.BV.fraseErrore('cifra_non_chiara', l))));"
                           % _testo("app.js"))
        self.assertEqual((8, 8), (len(frasi), len(set(frasi))))
        self.assertEqual([], [f for f in frasi if "1200" not in f])


class TestUnEtichettaDiStatoNonNominaUnaCAUSASOLA(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    FAMIGLIA «testi che mentono» (modo di rompersi n. 3): lo stato `trattenuto` del payout lo
    scrivono TRE punti del prodotto — prenotazione cancellata, controversia aperta, subentro
    (`fase83_server.py`) — ma il pannello lo chiama «Trattenuto (cancellata)», in tutte e 8
    le lingue. Il 2026-09-15 il fondatore ha letto quella riga su un rimborso pieno e ha
    chiesto perche' gli «trattenessero» dei soldi che nessuno stava tenendo.

    La guardia lega il TESTO al CODICE: conta i punti che scrivono lo stato e, se sono piu'
    di uno, pretende che l'etichetta non nomini una causa sola — in ogni lingua.
    ⛔ COSA NON ESAMINA (D18 punto 3): la CIFRA mostrata (e' giusta: e' la quota dell'host,
    prezzo meno tariffa tecnica) e le altre tre etichette di stato.
    """

    # lingua -> (parola che nomina la CANCELLAZIONE, parola che nomina la CONTROVERSIA)
    PAROLE = {
        "it": ("cancella", "controversia"), "en": ("cancel", "dispute"),
        "es": ("cancela", "disputa"), "fr": ("annul", "litige"),
        "de": ("storn", "streit"), "pt": ("cancela", "disputa"),
        "ja": ("キャンセル", "異議"), "zh": ("取消", "争议"),
    }

    def test_l_etichetta_del_trattenuto_non_dice_solo_cancellata(self):
        import fase83_server
        with open(fase83_server.__file__, encoding="utf-8") as f:
            sorgente = f.read()
        cause = len(re.findall(r"aggiorna_stato\([^)]*\"trattenuto\"\)", sorgente))
        # PREMESSA (sbaglio S1): se un solo punto scrivesse quello stato, nominarlo NON
        # sarebbe una bugia e questa guardia non starebbe misurando niente.
        self.assertGreater(
            cause, 1,
            "misura non valida: i punti che scrivono lo stato «trattenuto» sono %d. Se e' "
            "tornato a uno solo, questa guardia va riscritta con il motivo" % cause)
        t = _testo("host.html")
        bugiarde = []
        for riga in t.splitlines():
            testa = riga.strip()[:4]
            for lingua, (cancellazione, controversia) in self.PAROLE.items():
                if not testa.startswith(lingua + ":{"):
                    continue
                m = re.search(r"st_trat:\"([^\"]*)\"", riga)
                if not m:
                    continue
                etichetta = m.group(1)
                if (cancellazione in etichetta.lower()
                        and controversia not in etichetta.lower()):
                    bugiarde.append("%s=%s" % (lingua, etichetta))
        self.assertEqual(
            len(bugiarde), 0,
            "lo stato «trattenuto» lo scrivono %d cause diverse, e queste etichette ne "
            "nominano UNA sola: %s" % (cause, " · ".join(bugiarde)))

    def test_la_legenda_degli_incassi_SPIEGA_anche_lo_stato_fermo(self):
        """La legenda elenca gli altri tre stati e salta proprio quello che ha fatto
        chiedere «perche'?» al fondatore. Chi legge deve trovarci la riga che spiega."""
        t = _testo("host.html")
        senza = []
        for riga in t.splitlines():
            for lingua in ("it", "en"):
                if not riga.strip()[:4].startswith(lingua + ":{"):
                    continue
                mp = re.search(r"pay_p:\"([^\"]*)\"", riga)
                ms = re.search(r"st_trat:\"([^\"]*)\"", riga)
                if not (mp and ms):
                    continue
                # la legenda deve nominare lo stato con la SUA etichetta, non a parole mie
                primo = ms.group(1).split("(")[0].strip()
                if primo and primo.lower() not in mp.group(1).lower():
                    senza.append("%s (manca «%s»)" % (lingua, primo))
        self.assertEqual(
            senza, [],
            "la legenda degli incassi non spiega lo stato dei soldi fermi: %s"
            % " · ".join(senza))


class TestUnAnnuncioNuovoNonParteConCoseCheLHostNonHaScritto(unittest.TestCase):
    """⛔ VOCE 204 (giro dell'host, 30/10; visto anche nell'annuncio vero del fondatore il
    3/11). Il campo «Servizi» partiva scritto `wifi,piscina`: chi non lo cambiava pubblicava
    una piscina che non ha (all'ospite si promette una cosa falsa). LA FAMIGLIA: i campi che
    il pannello stesso svuota per un annuncio nuovo (l'elenco si LEGGE dal pannello, non si
    scrive qui) non devono avere un valore gia' scritto nella pagina."""

    def test_i_campi_dell_annuncio_nuovo_partono_vuoti(self):
        t = _testo("host.html")
        m = re.search(r"\[((?:'p_[a-z_]+',?)+)\]\.forEach\(id=>document\.getElementById\(id\)"
                      r"\.value=''\)", t)
        self.assertIsNotNone(m, "misura non valida: non trovo l'elenco dei campi che il "
                                "pannello svuota per un annuncio nuovo")
        ids = re.findall(r"'(p_[a-z_]+)'", m.group(1))
        self.assertIn("p_serv", ids, "PREMESSA: il campo dei servizi e' nell'elenco")
        scritti = []
        for nome in ids:
            tag = re.search(r"<(?:input|textarea)[^>]*\bid=\"%s\"[^>]*>" % re.escape(nome), t)
            self.assertIsNotNone(tag, "il campo %s non ha un <input>/<textarea>" % nome)
            val = re.search(r"\bvalue=\"([^\"]*)\"", tag.group(0))
            if val and val.group(1).strip():
                scritti.append("%s=%s" % (nome, val.group(1)))
        self.assertEqual([], scritti,
                         "QUESTI CAMPI DI UN ANNUNCIO NUOVO PARTONO GIA' SCRITTI, e chi non li "
                         "cambia pubblica cose che non ha: %s" % ", ".join(scritti))


class TestLaTassaDiSoggiornoSiScriveNellaMoneta(unittest.TestCase):
    """⛔ VOCE 211 (giro dell'host, 30/10; confermata dal vivo il 3/11). La casella della
    tassa di soggiorno voleva i CENTESIMI («200 = 2,00 €»), l'unica del pannello: il prezzo
    si scrive in euro. Chi scriveva 2 dichiarava 2 centesimi: l'ospite pagava 0,08 su due
    notti in due, e al Comune l'host deve 8 € — la differenza di tasca sua. Visto sul banco
    e nell'annuncio vero del fondatore. La casella si scrive come il prezzo (nella moneta
    dell'annuncio, `toCents`/`fromCents`), e nessuna lingua parla piu' di centesimi."""

    def test_si_manda_e_si_rilegge_nella_moneta_dell_annuncio(self):
        t = _testo("host.html")
        manda = re.search(r"tassa_pp_notte_cents\s*:\s*toCents\(\s*document\.getElementById"
                          r"\('p_tax_pp'\)\.value\s*,\s*valp\s*\)", t)
        rilegge = re.search(r"getElementById\('p_tax_pp'\)\.value\s*=\s*fromCents\("
                            r"\s*d\.tassa_pp_notte_cents", t)
        self.assertEqual((True, True), (bool(manda), bool(rilegge)),
                         "LA TASSA NON SI SCRIVE NELLA MONETA DELL'ANNUNCIO: chi scrive 2 "
                         "dichiara 2 centesimi (manda=%s, rilegge=%s)" % (bool(manda),
                                                                          bool(rilegge)))

    def test_nessuna_lingua_chiede_i_centesimi(self):
        t = _testo("host.html")
        frasi = re.findall(r"\b(l_tax|h_tax)\s*:\s*\"([^\"]*)\"", t)
        # PREMESSA (S1): etichetta e suggerimento in tutte e 8 le lingue
        self.assertEqual(16, len(frasi), "misura non valida: lette %d frasi l_tax/h_tax"
                         % len(frasi))
        sbagliate = [f for _k, f in frasi
                     if re.search(r"cent|セント|（分）|200 =", f, re.IGNORECASE)]
        self.assertEqual([], sbagliate,
                         "LE FRASI DELLA TASSA CHIEDONO ANCORA I CENTESIMI: %s" % sbagliate)


class TestLaMonetaDellAnnuncioSiVedeAccantoAlPrezzoEAllaTassa(unittest.TestCase):
    """⛔ 4/11, il fondatore: «l'importante che sia facile e comprensibile per ogni host di ogni
    nazione». La valuta si sceglie in un menu SOPRA, e le caselle del prezzo e della tassa dicevano
    solo «nella tua valuta» / «nella moneta dell'annuncio»: un host giapponese doveva ricordarsi lui
    cosa aveva scelto, e le due caselle chiedevano i centesimi anche per lo yen, che non li ha.
    Accanto alle due etichette compare la moneta scelta, aggiornata a ogni cambio del menu e quando
    si apre un annuncio salvato; il passo delle caselle segue i decimali della valuta (`BV.valExp`).
    La prova col browser vero (yen -> «JPY», passo 1) sta in `collaudi/host_pubblica_foto.js`."""

    def _etichetta(self, t, id_input):
        m = re.search(r"<label[^>]*>(?:(?!</label>).)*id=\"%s\"" % id_input, t, re.S)
        return m.group(0) if m else ""

    def test_accanto_al_prezzo_e_alla_tassa_c_e_il_posto_della_moneta(self):
        t = _testo("host.html")
        prezzo, tassa = self._etichetta(t, "p_prezzo"), self._etichetta(t, "p_tax_pp")
        self.assertTrue(prezzo and tassa, "misura non valida: etichette non trovate")
        self.assertEqual((True, True), ('class="val-ann"' in prezzo, 'class="val-ann"' in tassa),
                         "LA MONETA NON SI VEDE ACCANTO AL PREZZO E ALLA TASSA: l'host straniero non "
                         "sa in cosa sta scrivendo")

    def test_la_moneta_si_aggiorna_al_cambio_e_all_apertura_e_il_passo_segue_i_decimali(self):
        t = _testo("host.html")
        corpo = re.search(r"function mostraValutaAnnuncio\(\)\s*\{(.*?)\n\}", t, re.S)
        self.assertIsNotNone(corpo, "manca la funzione che scrive la moneta accanto alle caselle")
        c = corpo.group(1)
        self.assertIn(".val-ann", c)
        self.assertIn("BV.valExp(", c, "la tastiera delle caselle non segue i decimali della valuta")
        self.assertRegex(c, r"\.inputMode=e>0\?'decimal':'numeric'")
        self.assertRegex(t, r"(\w+)=document\.getElementById\('p_valuta'\);[^}]*\1\.addEventListener"
                            r"\('change',\s*mostraValutaAnnuncio\)",
                         "cambiando valuta l'etichetta resterebbe sulla moneta di prima")
        self.assertRegex(t, r"getElementById\('p_valuta'\)\.value=val;\s*mostraValutaAnnuncio\(\);",
                         "aprendo un annuncio salvato in yen l'etichetta direbbe la moneta di prima")


if __name__ == "__main__":
    unittest.main(verbosity=2)
