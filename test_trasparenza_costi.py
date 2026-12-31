"""TRASPARENZA COSTI HOST (2026-07-20, direttiva fondatore "Strada A").

Prima di questo lavoro la dashboard e il contratto dicevano "ricevi il prezzo meno la
commissione" e NON nominavano mai il costo carta: a commissione 0% (promo lancio) l'host
credeva di tenere TUTTO, ma il 3% di tariffa tecnica gli veniva comunque dedotto. Il codice
era corretto, erano i TESTI a essere incompleti.

Guardie di questo compartimento (anti-deriva testi<->codice):
  - ANCORAGGIO AL CODICE: le percentuali scritte nei testi (3% tecnico, 0%/8%/10% rampa,
    5% diretto) DEVONO combaciare con le costanti vere del motore (main_casavip default
    PAGAMENTO_BPS, fase98 LANCIO_*/BPS_DIRETTO). Se domani si cambia una tariffa nel codice
    senza aggiornare i testi, questi test diventano ROSSI.
  - DASHBOARD: esiste la card costi (it+en) e nessun testo host promette il netto senza
    nominare la tariffa tecnica.
  - CONTRATTO: art. 6-bis presente in IT e EN, dice 3% + "sempre dovuta" + i tre scaglioni;
    versione aggiornata e impronta coerente.
  - TERMINI PUBBLICI: la tariffa tecnica e' dichiarata anche fuori dal pannello host.
"""
import json
import os
import re
import shutil
import subprocess  # nosec B404 -- lancia solo node con lo script scritto nella prova
import unittest

import fase185_testi_legali as TL
from fase98_policy_commissione import (BPS_DIRETTO, LANCIO_BPS_FASE1, LANCIO_BPS_REGIME,
                                       LANCIO_GIORNI_GRATIS)
from fase163_accettazioni import (CONTRATTO_HOST, CONTRATTO_HOST_VERSIONE, doc_sha256,
                                  documento_corrente)

BASE = os.path.dirname(os.path.abspath(__file__))


def _leggi(rel):
    with open(os.path.join(BASE, rel), encoding="utf-8") as f:
        return f.read()


def _psp_bps_default():
    """Il costo carta VERO che parte in produzione = default di PAGAMENTO_BPS in main."""
    src = _leggi("main_casavip.py")
    m = re.search(r'PAGAMENTO_BPS["\']\s*,\s*["\'](\d+)["\']', src)
    assert m, "default PAGAMENTO_BPS non trovato in main_casavip.py"
    return int(m.group(1))


def _psp_bps_estera_default():
    """Idem, sugli annunci prezzati fuori euro: li' il gateway deve CONVERTIRE e la
    tariffa e' piu' alta. Serve perche' una pagina che la nomina dichiara una cifra
    diversa da quella in euro, ed e' corretta: senza questa, una guardia sulla cifra
    accuserebbe come falsa una riga vera a ogni giro (regola ferrea 10)."""
    src = _leggi("main_casavip.py")
    m = re.search(r'PAGAMENTO_BPS_ESTERA["\']\s*,\s*["\'](\d+)["\']', src)
    if not m:
        raise AssertionError("default PAGAMENTO_BPS_ESTERA non trovato in main_casavip.py")
    return int(m.group(1))


# La cifra della tariffa tecnica si scrive UNA VOLTA SOLA e si prende DAL MOTORE.
# Il 2026-08-09, quando e' passata dal 3% al 4% + 0,25 EUR, questo file aveva TECNICA
# scritto a mano in una quindicina di punti ed e' diventato lui il documento che
# dichiarava il falso -- proprio il difetto che esiste per impedire. Ora non puo' piu'
# succedere: cambia il motore, cambia la pretesa.
TECNICA = "%d%%" % (_psp_bps_default() // 100)          # la cifra viene dal motore
RX_TECNICA = r"%d\s?%%" % (_psp_bps_default() // 100)   # idem, con lo spazio facoltativo
# ⛔ Qui c'era un commento «es. "4%"», scritto a mano il 2026-08-10 e diventato falso lo
# stesso giorno. Su una riga che esiste APPOSTA per impedire i numeri scritti a mano.
# Un commento che nomina la cifra puo' diventare falso; uno che non la nomina, no.


class TestAncoraggioAlCodice(unittest.TestCase):
    """Il numero scritto nei testi DEVE essere quello che il motore applica davvero."""

    def test_i_ripieghi_di_fase185_combaciano_con_main(self):
        """`fase185._percentuali()` ha una SUA copia dei ripieghi della tariffa tecnica.
        Se diverge da `main_casavip.py`, i TERMINI DI SERVIZIO in 8 lingue dichiarano una
        cifra diversa da quella che il motore addebita davvero — un documento legale che
        dice il falso.

        ⛔ SUCCESSO DAVVERO il 2026-08-10: la tariffa e' passata da 4 a 5, `main` e' stato
        aggiornato e questa copia no. Per un po' i termini in otto lingue hanno dichiarato
        il 4% mentre si addebitava il 5%. Nessuno se ne sarebbe accorto: nessun test
        confrontava le due copie. Adesso una macchina le confronta."""
        import os as _os
        import fase185_testi_legali as _tl
        vecchi = {k: _os.environ.pop(k, None)
                  for k in ("PAGAMENTO_BPS", "PAGAMENTO_BPS_ESTERA", "PAGAMENTO_FISSO_CENTS")}
        try:
            p = _tl._percentuali()          # senza variabili d'ambiente -> parlano i ripieghi
        finally:
            for k, v in vecchi.items():
                if v is not None:
                    _os.environ[k] = v
        self.assertEqual(p["tecnica"], _psp_bps_default() // 100,
                         "fase185 ripiega su %d%% ma main dichiara %d%%: i termini in 8 "
                         "lingue direbbero una cifra diversa da quella addebitata"
                         % (p["tecnica"], _psp_bps_default() // 100))
        m = re.search(r'PAGAMENTO_BPS_ESTERA["\']\s*,\s*["\'](\d+)["\']', _leggi("main_casavip.py"))
        self.assertIsNotNone(m, "main_casavip.py non dichiara piu' PAGAMENTO_BPS_ESTERA: "
                                "questa prova non e' in condizione di misurare, e si ferma")
        estera = int(m.group(1))
        self.assertEqual(p["tecnica_estera"], estera // 100,
                         "fase185 ripiega su %d%% per la valuta estera, main dichiara %d%%"
                         % (p["tecnica_estera"], estera // 100))

    def test_tariffa_tecnica_dichiarata_uguale_al_codice(self):
        bps = _psp_bps_default()
        self.assertEqual(bps % 100, 0, "tariffa non intera: i testi '3%%' andrebbero rivisti")
        atteso = "%d%%" % (bps // 100)                    # 300 bps -> TECNICA
        self.assertIn(atteso, _leggi("deploy/host.html"),
                      "deploy/host.html non dichiara la tariffa tecnica %s del codice"
                      % atteso)
        # i TERMINI non stanno piu' nell'HTML: sono un documento servito dal motore in 8
        # lingue. Si verifica dove il testo vive davvero, e in OGNI lingua.
        for lang in TL.LINGUE:
            self.assertIn(atteso, TL.testo_termini(lang),
                          "i termini in '%s' non dichiarano la tariffa tecnica %s"
                          % (lang, atteso))
        for lang in ("it", "en"):
            self.assertIn(atteso, CONTRATTO_HOST[lang],
                          "il contratto (%s) non dichiara la tariffa %s" % (lang, atteso))

    def test_scaglioni_dichiarati_uguali_al_codice(self):
        """0%/8%/10% + 5% diretto + 90 giorni: come le costanti di fase98."""
        self.assertEqual(LANCIO_GIORNI_GRATIS, 90)
        self.assertEqual(LANCIO_BPS_FASE1 // 100, 8)
        self.assertEqual(LANCIO_BPS_REGIME // 100, 10)
        self.assertEqual(BPS_DIRETTO // 100, 5)
        host = _leggi("deploy/host.html")
        for atteso in ("90 giorni", "8%", "10%", "5%", TECNICA):
            self.assertIn(atteso, host, "dashboard host: manca '%s'" % atteso)
        for lang in ("it", "en"):
            t = CONTRATTO_HOST[lang]
            for atteso in ("90", "8%", "10%", "5%", TECNICA):
                self.assertIn(atteso, t, "contratto %s: manca '%s'" % (lang, atteso))


class TestDashboardHost(unittest.TestCase):
    def setUp(self):
        self.host = _leggi("deploy/host.html")

    def test_card_costi_presente_e_agganciata(self):
        self.assertIn('id="cardCosti"', self.host, "card costi assente dalla dashboard")
        # deve comparire dopo il login (lista di visibilita') e nell'ordine degli essenziali
        self.assertIn("'cardGuida','cardCosti','cardPrenotazioni'", self.host,
                      "cardCosti non viene mostrata dopo il login")
        self.assertIn("'cardGuida','cardCosti','cardAllog'", self.host,
                      "cardCosti non e' nell'ordine delle card essenziali")

    def test_testi_card_in_italiano_e_inglese(self):
        for chiave in ("co_h", "co_p", "co_r1", "co_r2", "co_r3", "co_r4", "co_n"):
            self.assertEqual(self.host.count(chiave + ':"'), 2,
                             "la chiave %s deve esistere in it E en (fallback EN per le altre)"
                             % chiave)
        self.assertIn("tariffa tecnica del " + TECNICA, self.host)
        self.assertIn("technical fee of " + TECNICA, self.host)
        self.assertIn("sempre attiva", self.host)          # vale in OGNI periodo
        self.assertIn("always active", self.host)

    def test_nessun_testo_promette_il_netto_senza_la_tariffa(self):
        """Il campo prezzo diceva 'ricevi questo meno la commissione' e basta: bugia per
        omissione a 0% di commissione. Ogni traduzione deve nominare la tariffa tecnica."""
        for frase in re.findall(r'h_prezzo_osp:"([^"]*)"', self.host):
            self.assertIn(TECNICA, frase, "h_prezzo_osp senza tariffa tecnica: %r" % frase)
        self.assertGreaterEqual(len(re.findall(r'h_prezzo_osp:"', self.host)), 8,
                                "attese 8 lingue per h_prezzo_osp")
        # anche il link diretto ("solo 5%") deve dire che il 3% si aggiunge
        for frase in re.findall(r'dir_p:"([^"]*)"', self.host):
            self.assertIn(TECNICA, frase, "dir_p senza tariffa tecnica: %r" % frase)

    def test_traduzioni_non_rotte(self):
        """Il testo i18n sostituisce textContent: niente tag dentro gli span tradotti."""
        for m in re.finditer(r'<span data-i18n="(co_[a-z0-9_]+)">([^<]*)</span>', self.host):
            self.assertNotIn("<", m.group(2), "tag dentro uno span tradotto: %s" % m.group(1))


class TestContratto(unittest.TestCase):
    def test_articolo_6bis_it(self):
        t = CONTRATTO_HOST["it"]
        self.assertIn("ART. 6-BIS", t)
        self.assertIn("TARIFFA TECNICA", t)
        # La cifra si RICAVA DAL MOTORE, non si riscrive qui: riscriverla a mano e'
        # esattamente il difetto che questo file esiste per impedire.
        self.assertIn("%d%% (" % (_psp_bps_default() // 100), t)
        self.assertIn("SEMPRE dovuta", t)
        self.assertIn("anche nei", t)            # "...anche nei periodi in cui la Commissione e' 0%"
        self.assertIn("Stripe", t)
        # La QUOTA FISSA e la maggiorazione sulla VALUTA ESTERA devono essere dichiarate:
        # senza, il contratto direbbe meno di quanto addebitiamo davvero.
        self.assertIn("per ogni transazione", t)
        self.assertIn("valuta diversa dall'euro", t)
        # La vecchia riga pretendeva "non consegue alcun margine". Con una tariffa che deve
        # coprire la carta PEGGIORE quella frase e' FALSA, e sarebbe falsa dentro un
        # contratto. Ora si pretende il contrario: che il contratto dica il vero.
        self.assertNotIn("non consegue alcun margine", t)
        self.assertIn("inferiore o superiore alla tariffa", t)

    def test_articolo_6bis_en(self):
        t = CONTRATTO_HOST["en"]
        self.assertIn("ART. 6-BIS", t)
        self.assertIn("TECHNICAL FEE", t)
        self.assertIn("%d%% (" % (_psp_bps_default() // 100), t)
        self.assertIn("ALWAYS due", t)
        self.assertIn("Stripe", t)
        self.assertIn("per transaction", t)
        self.assertIn("other than the euro", t)
        self.assertNotIn("makes no margin", t)
        self.assertIn("higher than the fee", t)

    def test_versione_aggiornata_e_impronta_coerente(self):
        self.assertNotEqual(CONTRATTO_HOST_VERSIONE, "2026-07-11",
                            "il testo e' cambiato: la versione DEVE essere alzata "
                            "(altrimenti chi ha firmato il vecchio risulta legato al nuovo)")
        d = documento_corrente("it")
        self.assertEqual(d["versione"], CONTRATTO_HOST_VERSIONE)
        self.assertEqual(d["doc_sha256"], doc_sha256())
        self.assertIn(CONTRATTO_HOST_VERSIONE, CONTRATTO_HOST["it"])   # versione stampata nel testo
        self.assertIn("ART. 6-BIS", d["testo"])


class TestNessunaCifraOrfana(unittest.TestCase):
    """AUDIT A TAPPETO (2026-07-20): nessuna percentuale 'orfana' o superata nelle pagine che
    il CLIENTE vede. Ogni riga di `deploy/*.html` che parla di commissione o tariffa tecnica
    deve usare SOLO cifre allineate al motore; le righe che confrontano i concorrenti possono
    citare qualunque cifra (sono loro, non noi)."""

    KW_COSTO = re.compile(r"commission|commissione|comisi|Provision|tariffa tecnica|costo carta|"
                          r"technical fee|frais techniques|technische Geb|taxa t|tarifa t", re.I)
    KW_ALTRUI = re.compile(r"booking|airbnb|vrbo|expedia|agoda|tripadvisor|hostelworld|OTA|"
                           r"coloss|concorren|mercato|portale|competitor", re.I)
    # percentuali nostre legittime NON commissionali (penali, sconti, politiche di cancellazione)
    KW_ALTRO = re.compile(r"penale|penalit|cancellazion|rimbors|sconto|non rimborsabile|"
                          r"soggiorno lungo|IVA|VAT|tassa|refund|discount|width|height", re.I)
    PERC = re.compile(r"(\d{1,3})(?:[.,]\d+)?\s?%")

    def test_pagine_utente_solo_cifre_del_motore(self):
        bps = _psp_bps_default()
        # la tariffa tecnica degli annunci NON in euro e' una cifra del motore come le altre
        estera = int(re.search(r'PAGAMENTO_BPS_ESTERA", "(\d+)"', _leggi("main_casavip.py")).group(1))
        from fase188_paga_struttura import SERVIZIO_BPS          # voce 316: lo paga l'host
        ammesse = {0, BPS_DIRETTO // 100, LANCIO_BPS_FASE1 // 100, SERVIZIO_BPS // 100,
                   LANCIO_BPS_REGIME // 100, bps // 100, estera // 100, 100}
        anomalie = []
        for nome in sorted(os.listdir(os.path.join(BASE, "deploy"))):
            if not nome.endswith(".html"):
                continue
            for n, riga in enumerate(_leggi("deploy/" + nome).splitlines(), 1):
                if not (self.PERC.search(riga) and self.KW_COSTO.search(riga)):
                    continue
                if self.KW_ALTRUI.search(riga) or self.KW_ALTRO.search(riga):
                    continue
                fuori = {int(x) for x in self.PERC.findall(riga)} - ammesse
                if fuori:
                    anomalie.append("deploy/%s:%d cifre=%s | %s"
                                    % (nome, n, sorted(fuori), riga.strip()[:110]))
        self.assertEqual(anomalie, [], "cifre non allineate al motore nelle pagine utente:\n"
                                       + "\n".join(anomalie))

    # «15–20%»: le tariffe degli altri si scrivono cosi', le nostre sono una cifra sola
    FORBICE = re.compile(r"\d{1,2}(?:[.,]\d+)?\s?[–—~-]\s?\d{1,2}(?:[.,]\d+)?\s?%")

    def _fuori_dal_motore(self, testo):
        """Voce 315 (b): si guarda pezzo per pezzo, e un concorrente nominato fa saltare solo la
        sua forbice. Rende (i pezzi con una cifra che il motore non conosce, quanti ne nominano
        uno): nelle pagine tradotte una riga e' una lingua intera, e la prova qui sopra la salta."""
        from fase188_paga_struttura import SERVIZIO_BPS
        from fase98_policy_commissione import LANCIO_BPS_AVVIO
        estera = int(re.search(r'PAGAMENTO_BPS_ESTERA", "(\d+)"', _leggi("main_casavip.py")).group(1))
        ammesse = {0, 100} | {b // 100 for b in (
            BPS_DIRETTO, LANCIO_BPS_AVVIO, LANCIO_BPS_FASE1, LANCIO_BPS_REGIME, SERVIZIO_BPS,
            _psp_bps_default(), estera)}
        trovati, con_altri = [], 0
        for pezzo in TestLoZeroDiceSempreAQuantiEQuantoPaganoGliAltri._pezzi(testo):
            if not (self.PERC.search(pezzo) and self.KW_COSTO.search(pezzo)) \
                    or self.KW_ALTRO.search(pezzo):
                continue
            con_altri += bool(self.KW_ALTRUI.search(pezzo))
            if {int(x) for x in self.PERC.findall(self.FORBICE.sub(" ", pezzo))} - ammesse:
                trovati.append(pezzo.strip()[:140])
        return trovati, con_altri

    def test_un_concorrente_nominato_non_copre_le_cifre_nostre(self):
        trovati, con_altri = [], 0
        for nome in sorted(os.listdir(os.path.join(BASE, "deploy"))):
            if nome.endswith(".html"):
                t, c = self._fuori_dal_motore(_leggi("deploy/" + nome))
                trovati += ["%s | %s" % (nome, x) for x in t]
                con_altri += c
        self.assertEqual([], trovati)
        self.assertGreater(con_altri, 20, "nessun pezzo nomina un concorrente: non ha guardato niente")
        # e grida: la stessa pagina con una nostra tariffa sbagliata accanto al nome di un altro
        pagina = _leggi("deploy/kit-marketing.html")
        nostra = "%d%%" % (LANCIO_BPS_REGIME // 100)
        guasta = "\n".join(r.replace(nostra, "12%") if self.KW_ALTRUI.search(r) else r
                           for r in pagina.splitlines())
        self.assertNotEqual(pagina, guasta, "guasto non messo: la prova non dimostra niente")
        self.assertGreater(len(self._fuori_dal_motore(guasta)[0]), 7)

    def test_radice_solo_cinque_documenti_ufficiali(self):
        """RIASSETTO 2026-07-20: in radice restano SOLO i 5 file ufficiali. Le strategie e i
        report storici stanno in `_archivio/` (cifre superate, non vanno seguite)."""
        ufficiali = {"README.md", "REGISTRO_INGEGNERIA.md", "RIPRENDI_QUI.md",
                     "DEPLOY.md", "CLAUDE.md"}
        presenti = {f for f in os.listdir(BASE) if f.endswith(".md")}
        self.assertEqual(presenti, ufficiali,
                         "in radice devono esserci SOLO i 5 documenti ufficiali; "
                         "trovati in più: %s | mancanti: %s"
                         % (sorted(presenti - ufficiali), sorted(ufficiali - presenti)))
        self.assertTrue(os.path.isfile(os.path.join(BASE, "_archivio",
                                                    "LEGGIMI-ARCHIVIO.md")),
                        "l'archivio deve avvisare che le sue cifre sono superate")

    def test_readme_unica_sorgente_testuale_del_tariffario(self):
        """Il README è l'UNICA fonte testuale di verità sulle tariffe: deve dichiarare tutti
        gli scaglioni del motore, il 3% SEMPRE dovuto e l'identità matematica."""
        r = _leggi("README.md")
        bps = _psp_bps_default()
        for atteso in ("%d%%" % (bps // 100), "%d%%" % (LANCIO_BPS_FASE1 // 100),
                       "%d%%" % (LANCIO_BPS_REGIME // 100), "%d%%" % (BPS_DIRETTO // 100),
                       str(LANCIO_GIORNI_GRATIS)):
            self.assertIn(atteso, r, "README: manca la cifra %s del motore" % atteso)
        self.assertIn("SEMPRE dovuta", r)            # la tariffa tecnica non si spegne mai
        self.assertIn("anche quando la commissione è 0%", r)
        self.assertIn("prezzo_ospite = netto_host + commissione + tariffa_tecnica", r)
        # niente affermazioni del vecchio README (stack Flask, server Aruba): NB "niente Flask"
        # e' una frase CORRETTA, quindi si cerca l'affermazione sbagliata, non la parola.
        self.assertNotIn("API REST Flask", r)
        self.assertNotIn("Aruba", r)
        self.assertIn("stdlib puro", r)

    def test_readme_dichiara_i_tre_consensi(self):
        """Il README deve descrivere la tutela legale come è implementata davvero."""
        r = _leggi("README.md")
        for atteso in ("1341-1342", "GDPR", "consensi_mancanti", "HMAC-SHA256",
                       "grigio e non cliccabile", "422"):
            self.assertIn(atteso, r, "README: manca '%s' nella sezione consensi" % atteso)


class TestIlLibroDiceLeRegoleDelMotore(unittest.TestCase):
    """📕 IL LIBRO (capitolo 1 del README, deciso dal fondatore il 2026-10-13) contro il motore.

    Perche' esiste: il 13/10 le regole di cancellazione stavano in sei posti e nel README in
    zero righe, e il fondatore non le ritrovava. Il libro ora le scrive; ogni cifra che queste
    prove pretendono nel libro si LEGGE dal codice, mai scritta qui a mano. Se il motore cambia
    e il libro no, diventa rosso lo stesso giorno.

    ⚠️ COSA NON GUARDA (D18 punto 3): solo le cifre qui sotto. Non le frasi intorno, non i
    `file:riga` citati (si spostano a ogni modifica: li ricontrolla chi rilegge), non l'esempio
    di Anna e Luca, non i capitoli che ancora non esistono.
    """

    TETTO_GIORNI = 400              # oltre, nessuna politica distingue piu' niente

    @staticmethod
    def _giorni(n):
        return "%d %s" % (n, "giorno" if n == 1 else "giorni")

    def _fascia(self, scaglioni, bps):
        """La cella del libro per una fascia di rimborso, scritta dagli scaglioni del motore."""
        from fase111_cancellazione import _bps_per_giorni
        giorni = [g for g in range(self.TETTO_GIORNI + 1)
                  if _bps_per_giorni(g, scaglioni) == bps]
        if not giorni:
            return "—"
        lo, hi = giorni[0], giorni[-1]
        self.assertEqual(giorni, list(range(lo, hi + 1)),
                         "una fascia a buchi: la tabella del libro non sa scriverla, va rifatta")
        if hi == self.TETTO_GIORNI:
            return "sempre" if lo == 0 else self._giorni(lo) + " o più"
        if lo == hi:
            return self._giorni(lo)
        return "da %d a %s" % (lo, self._giorni(hi))

    def test_la_tabella_delle_politiche_e_quella_del_motore(self):
        from fase111_cancellazione import POLITICHE
        r = _leggi("README.md")
        self.assertIn("### 1.3 Le %d politiche di cancellazione" % len(POLITICHE), r)
        for chiave, pol in POLITICHE.items():
            usati = {bps for _, bps in pol.scaglioni}
            self.assertLessEqual(usati, {10000, 5000, 0},
                                 "%s rende una quota che la tabella del libro non ha: va "
                                 "aggiunta una colonna" % chiave)
            riga = "| **%s** | %s | %s | %s |" % (
                chiave.replace("_", " ").capitalize(), self._fascia(pol.scaglioni, 10000),
                self._fascia(pol.scaglioni, 5000), self._fascia(pol.scaglioni, 0))
            self.assertIn(riga, r, "README §1.3 non dice cio' che fa il motore. Atteso: %s"
                          % riga)

    def test_il_ripensamento_e_quello_del_motore(self):
        import fase83_server as S
        r = _leggi("README.md")
        sec = S.SECONDI_RIPENSAMENTO
        self.assertIn("**entro %d ore vere** (%s secondi)"
                      % (sec // 3600, "{:,}".format(sec).replace(",", ".")), r)
        # i giorni minimi all'arrivo non hanno una costante: si leggono dalla riga ESEGUIBILE
        m = re.search(r"ripensamento = _entro_ripensamento\(v\) and \(giorni >= (\d+)\)",
                      _leggi("fase83_server.py"))
        self.assertIsNotNone(m, "la regola dei giorni minimi non e' piu' scritta cosi' in "
                                "_cancella_prenotazione: rileggerla e aggiornare questa prova")
        self.assertIn("**almeno %s giorni** all'arrivo" % m.group(1), r)

    def test_blocco_sulla_carta_stanza_ferma_e_garanzia(self):
        from fase85_pagamenti_stripe import GIORNI_MINIMI_BLOCCO
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        from fase162_pagamenti_pendenti import HOLD_SECONDI_DEFAULT
        r = _leggi("README.md")
        self.assertIn("**Arrivo fra %d giorni o più**" % GIORNI_MINIMI_BLOCCO, r)
        self.assertIn("**Arrivo fra meno di %d giorni**" % GIORNI_MINIMI_BLOCCO, r)
        self.assertIn("per **%d minuti**" % (HOLD_SECONDI_DEFAULT // 60), r)
        self.assertIn("**%d ore dopo l'arrivo**" % FINESTRA_ORE_DEFAULT, r)

    def test_la_penale_dell_host_e_quella_del_motore(self):
        import fase83_server as S
        self.assertIn("**penale del %d%%**" % (S.PENALE_HOST_BPS // 100), _leggi("README.md"))

    def test_il_credito_viaggio_e_quello_del_motore(self):
        """Si chiama la funzione VERA che conia il credito: tetto, quota e durata sono scritti
        dentro di lei, non in costanti, e una lettura del sorgente li vedrebbe anche in un
        commento (sbaglio S6)."""
        import time
        import types
        import fase83_server as S
        coniati = []

        class _Firma:
            def codifica(self, dati):
                coniati.append(dati)
                return "gettone"

        config = types.SimpleNamespace(credito_viaggio_attivo=True)      # quello che darebbe da acceso
        finto = types.SimpleNamespace(_sys=types.SimpleNamespace(firma=_Firma(), config=config))
        prima = int(time.time())
        tetto, _ = S.RouterHTTP._credito_anti_rimpianto(finto, 10 ** 9)
        durata = (coniati[-1]["exp"] - prima) // 86400
        meta, _ = S.RouterHTTP._credito_anti_rimpianto(finto, 1000)
        self.assertEqual(meta * 2, 1000, "il libro dice «metà della penale»")
        r = _leggi("README.md")
        self.assertIn("**metà della penale**", r)
        self.assertIn("al massimo **%d €** (%s centesimi"
                      % (tetto // 100, "{:,}".format(tetto).replace(",", ".")), r)
        self.assertIn("**%d giorni**, si usa" % durata, r)

    def test_senza_una_scelta_scritta_il_credito_viaggio_resta_spento(self):
        """Voce 319: una configurazione che non dice niente vale «spento». Acceso da solo darebbe
        soldi che nessuno ha deciso di dare."""
        import types
        import fase83_server as S

        class _Firma:
            def codifica(self, _dati):
                return "gettone"
        for config in (types.SimpleNamespace(), None):
            finto = types.SimpleNamespace(_sys=types.SimpleNamespace(firma=_Firma(), config=config))
            self.assertEqual(S.RouterHTTP._credito_anti_rimpianto(finto, 1000), (0, ""))

    def _servizio(self):
        """«3%»: la percentuale letta dal motore, mai scritta qui."""
        from fase188_paga_struttura import SERVIZIO_BPS
        self.assertEqual(SERVIZIO_BPS % 100, 0)
        return "%d%%" % (SERVIZIO_BPS // 100)

    def test_il_servizio_del_paga_in_struttura(self):
        self.assertIn("**%s del soggiorno**" % self._servizio(), _leggi("README.md"))

    def test_l_ospite_legge_la_penale_e_nessuna_fee_prima_di_pagare(self):
        """Voce 316: in struttura chi cancella tardi paga una penale (quella della politica
        dell'host, col tetto di una notte), e non era scritto da nessuna parte. Otto lingue: la
        cifra viene dal preventivo, nessuna fee per l'ospite."""
        testi = re.findall(r"ps_loco_dett:'([^']*)'", _leggi("deploy/index.html"))
        self.assertEqual(len(testi), 8)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertNotIn("{fee}", testo)
                for campo in ("{anticipo}", "{saldo}", "{penale}"):
                    self.assertIn(campo, testo)

    def test_l_host_legge_il_servizio_accanto_all_interruttore(self):
        testi = re.findall(r'h_paga_str:"([^"]*)"', _leggi("deploy/host.html"))
        self.assertEqual(len(testi), 8)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertRegex(testo, r"\b%s|%s" % (self._servizio(), self._servizio()))

    def test_i_termini_dicono_all_ospite_cosa_perde_se_cancella_in_struttura(self):
        """Il punto 7 prometteva «senza alcuna trattenuta» a tutti: falso per chi paga in
        struttura (l'anticipo non torna, e la penale arriva fino a una notte)."""
        from fase185_testi_legali import LINGUE, testo_termini
        nomi = dict(re.findall(r"  ([a-z]{2}):\{[^\n]*?ps_loco:'([^']*)'", _leggi("deploy/index.html")))
        notte = {"it": "una notte", "en": "one night", "es": "una noche", "fr": "une nuit",
                 "de": "einer Nacht", "pt": "uma noite", "ja": "1泊", "zh": "一晚"}
        self.assertEqual(set(nomi), set(LINGUE))
        for lingua in LINGUE:
            with self.subTest(lingua):
                testo = testo_termini(lingua)
                punto = testo[testo.index("\n7. "):testo.index("\n8. ")].replace("\n", " ")
                self.assertIn(nomi[lingua], punto)
                self.assertIn(notte[lingua], punto)

    def test_il_contratto_nomina_il_paga_in_struttura_col_suo_prezzo(self):
        from fase163_accettazioni import testo_contratto
        for lingua, nome in (("it", "PAGA IN STRUTTURA"), ("en", "PAY AT THE PROPERTY")):
            with self.subTest(lingua):
                testo = testo_contratto(lingua)
                self.assertIn(nome, testo)
                articolo = testo[testo.index(nome):][:1500]
                self.assertIn(self._servizio(), articolo)

    def test_il_contratto_dice_il_costo_della_carta_e_l_attesa_della_penale(self):
        """Le cifre dell'articolo vengono dal motore: la copertura della carta e' la maggiore fra
        due conti, e scriverne uno solo era falso sopra i 31 euro d'anticipo (25/12/2026)."""
        import fase188_paga_struttura as ps
        from fase163_accettazioni import testo_contratto

        def cifra(centesimi, virgola):
            return ("%.2f" % (centesimi / 100.0)).rstrip("0").rstrip(".").replace(".", virgola)
        for lingua, nome, virgola in (("it", "PAGA IN STRUTTURA", ","),
                                      ("en", "PAY AT THE PROPERTY", ".")):
            testo = " ".join(testo_contratto(lingua).split())
            articolo = testo[testo.index(nome):]
            articolo = articolo[:articolo.index("ART. 7 ")]
            for bps in (ps.GATEWAY_BPS, ps.GATEWAY_BPS + ps.GATEWAY_BPS_CAMBIO,
                        ps._PSP_BPS_DEFAULT):
                with self.subTest(lingua=lingua, bps=bps):
                    self.assertRegex(articolo, r"(?<![\d,.])%s%%" % re.escape(cifra(bps, virgola)))
            self.assertIn(cifra(ps.GATEWAY_FISSO_CENTS, virgola), articolo)
            self.assertRegex(articolo, r"\b%d \((?:sette|seven)\)" % ps.ATTESA_PENALE_GIORNI)


class TestTerminiPubblici(unittest.TestCase):
    def test_termini_dichiarano_la_tariffa(self):
        """Il testo italiano che fa fede deve dire le quattro cose che contano.

        Si legge dal MOTORE, non dal file: `deploy/termini.html` e' un guscio che chiede
        il documento a /api/legale/documento nella lingua dell'utente. Che il guscio sia
        davvero collegato lo pretende `test_testi_legali`.
        """
        t = TL.testo_termini("it")
        self.assertRegex(t, r"tariffa\s+tecnica",
                         "i termini non nominano la tariffa tecnica")
        self.assertRegex(t, r"SEMPRE DOVUTA|sempre dovuta",
                         "non dicono che e' SEMPRE dovuta")
        # A quanti spetta lo zero e quanto pagano gli altri lo pretende, in ogni lingua,
        # TestLoZeroDiceSempreAQuantiEQuantoPaganoGliAltri.
        self.assertRegex(t, r"primi %d\s+giorni[^;]*?\b0%%\s+per\s+i\s+primi" % LANCIO_GIORNI_GRATIS,
                         "non dichiarano i giorni a commissione zero")
        self.assertIn("Stripe", t, "non nominano il gestore di pagamento")

    def test_i_termini_dicono_il_3_in_tutte_le_lingue(self):
        """Una sola lingua che tace la tariffa basta a rendere disonesta la promessa."""
        mute = [lg for lg in TL.LINGUE
                if not re.search(RX_TECNICA, TL.testo_termini(lg))]
        self.assertEqual(mute, [], "lingue che non dichiarano il 3%%: %s" % mute)

    def test_pagina_commissioni_resta_coerente(self):
        """La pagina Commissioni era gia' onesta: non deve perdere la tariffa tecnica.

        ⛔ QUI C'ERA `assertIn("costo carta")`, e il 2026-08-29 e' stato cambiato in
        «tariffa tecnica». NON e' uno sconto fatto per far passare una modifica, ed e'
        importante che chi legge fra sei mesi lo sappia distinguere: «costo carta» era
        la formula di UN'ETICHETTA che diceva anche «0 nostro margine» — cioe' la
        stringa cercata viveva dentro la bugia che quel giorno e' stata tolta. Tenerla
        avrebbe voluto dire conservare la formulazione sbagliata per compiacere una
        guardia. «Tariffa tecnica» e' il termine che usano il CONTRATTO (fase185) e
        tutti gli altri strumenti del progetto, e sulla pagina compare piu' volte, non
        una: la pretesa e' piu' forte di prima, non piu' debole.
        """
        c = _leggi("deploy/commissioni.html")
        self.assertIn(TECNICA, c)
        self.assertIn("tariffa tecnica", c)


class TestPagineCheReclutanoHost(unittest.TestCase):
    """GUARDIA — chi promette una percentuale all'host DEVE dire anche il 3%.

    TROVATO IL 2026-07-21, dopo la "Strada A". Tre pagine PUBBLICHE parlavano di
    commissione senza nominare mai la tariffa tecnica sempre dovuta:
      · `kit-marketing.html`  diceva "10% la nostra commissione" e "gratis";
      · `diventa-host.html`   prometteva "zero commissioni nascoste" in 8 lingue;
    cioe' esattamente la bugia involontaria che la Strada A doveva eliminare — un host
    reclutato con quei testi avrebbe scoperto il 3% solo dopo aver firmato.
    Erano sfuggite perche' l'audit automatico saltava ogni riga contenente
    "prenotazione": cercava la sigla "OTA" senza confini di parola e la trovava dentro
    "prenOTAzione". Qui la copertura non dipende piu' da nessuna euristica.
    """

    #  file -> deve dichiarare il 3% (True) oppure e' rivolto SOLO all'ospite (False)
    # `termini.html` non e' piu' in questa lista: e' diventato un guscio e il suo testo
    # vive nel motore. La stessa pretesa (chi parla di percentuali dichiara il 3%) e'
    # applicata al documento vero, in TUTTE le lingue, da
    # TestTerminiPubblici.test_i_termini_dicono_il_3_in_tutte_le_lingue.
    PAGINE_HOST = ("kit-marketing.html", "diventa-host.html", "commissioni.html",
                   "host.html")

    def _leggi(self, nome):
        import io
        import os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", nome)
        # ASSENZA NON E' CONFORMITA': una pagina che sparisce non assolve la regola,
        # la rende impossibile da verificare — ed e' un fatto, non un'esenzione.
        self.assertTrue(os.path.exists(p), "pagina per host sparita: %s" % nome)
        return io.open(p, encoding="utf-8", errors="replace").read()

    def test_ogni_pagina_per_host_dichiara_la_tariffa_tecnica(self):
        for nome in self.PAGINE_HOST:
            testo = self._leggi(nome)
            self.assertRegex(
                testo, RX_TECNICA,
                "%s parla agli host di percentuali ma NON nomina la tariffa tecnica "
                "del 3%%: e' la stessa mancanza di trasparenza chiusa il 2026-07-20."
                % nome)

    def test_nessuna_promessa_di_zero_costi_nascosti_senza_il_3(self):
        """"Zero commissioni nascoste" e' una promessa: vale solo se la tariffa tecnica
        e' scritta nella stessa frase."""
        import re
        # Sulle pagine di RECLUTAMENTO la promessa e il 3% devono stare VICINI: chi le
        # legge scorre pochi secondi. Sulle pagine tariffarie/legali (commissioni,
        # termini) basta che il 3% sia dichiarato: la pagina intera parla di quello,
        # ed e' gia' preteso dal test qui sopra.
        for nome in ("kit-marketing.html", "diventa-host.html"):
            testo = self._leggi(nome)
            # solo le promesse sui COSTI: "zero intermediari nascosti" parla d'altro
            promessa = (r"[^\"><]{0,70}"
                        r"(?:commission\w*|costi|spese|tariff\w*|fee|charges|"
                        r"comisi\w*|frais|Geb\w*|taxas)"
                        r"[^\"><]{0,25}(?:nascost\w*|hidden|ocult\w*|cach\w*|"
                        r"versteckt\w*|隠れ|隐藏)[^\"><]{0,70}")
            for frase in re.findall(promessa, testo, re.I):
                self.assertIn(TECNICA, frase,
                              "%s promette '%s' senza nominare il 3%% nella stessa frase"
                              % (nome, frase.strip()))

    def test_il_kit_marketing_dice_la_verita_sulla_rampa(self):
        """Il kit non deve piu' vendere un "10% secco": la verita' (0%->8%->10%) e'
        anche l'argomento piu' forte che abbiamo."""
        testo = self._leggi("kit-marketing.html")
        self.assertIn("90 giorni", testo, "il kit non nomina la promo 0% dei 90 giorni")
        self.assertIn(TECNICA, testo)
        # "iscriversi e pubblicare e' gratis" e' VERO (si paga solo sulla prenotazione):
        # cio' che non deve piu' esserci e' un "10%" secco venduto come LA commissione,
        # perche' nasconde sia la rampa sia il 3%.
        self.assertNotIn("10% la nostra commissione", testo)
        self.assertNotIn("Commissione al 10% per il tuo alloggio", testo)

    def test_le_percentuali_delle_pagine_sono_quelle_del_motore(self):
        """Ancoraggio al codice: se domani cambiano le costanti, questi testi devono
        cambiare con loro (o la suite diventa rossa)."""
        from fase98_policy_commissione import (BPS_DIRETTO, LANCIO_BPS_FASE1,
                                               LANCIO_BPS_REGIME, LANCIO_GIORNI_GRATIS)
        testo = self._leggi("kit-marketing.html") + self._leggi("diventa-host.html")
        self.assertIn("%d giorni" % LANCIO_GIORNI_GRATIS, testo)
        for bps in (LANCIO_BPS_FASE1, LANCIO_BPS_REGIME, BPS_DIRETTO):
            self.assertRegex(testo, r"\b%d\s?%%" % (bps // 100),
                             "manca la percentuale %d%% dichiarata dal motore"
                             % (bps // 100))


class TestEmailAgliHost(unittest.TestCase):
    """GUARDIA — anche le EMAIL agli host devono dire la tariffa tecnica.

    TROVATO IL 2026-07-21: l'email di BENVENUTO (la prima cosa che un host legge)
    diceva "10% dal marketplace" — mentre nei primi 90 giorni paga 0% — e "nessun
    costo fisso", senza nominare mai la tariffa tecnica, sempre dovuta.
    Le pagine erano state sistemate, le email no.
    """

    def _benvenuto(self, lang="it"):
        from fase86_email import corpo_benvenuto_host_html
        return corpo_benvenuto_host_html("https://bookinvip.com/host.html", lingua=lang)

    def test_dichiara_la_tariffa_tecnica_IN_OGNI_LINGUA(self):
        """La trasparenza sul 3% e' la prima cosa che un host legge: non puo' mancare in
        nessuna delle 8 lingue (o in una si prometterebbe qualcosa di diverso)."""
        from fase86_email import LINGUE
        mute = [lg for lg in LINGUE if not __import__("re").search(RX_TECNICA,
                                                                   self._benvenuto(lg))]
        self.assertEqual(mute, [], "il 3%% manca nelle lingue: %s" % mute)

    def test_dichiara_la_promozione_di_lancio_in_ogni_lingua(self):
        from fase98_policy_commissione import LANCIO_GIORNI_GRATIS
        from fase86_email import LINGUE
        for lg in LINGUE:
            corpo = self._benvenuto(lg)
            self.assertIn(str(LANCIO_GIORNI_GRATIS), corpo,
                          "i %d giorni mancano in '%s'" % (LANCIO_GIORNI_GRATIS, lg))
            self.assertRegex(corpo, r"0\s?%", "lo 0%% manca in '%s'" % lg)

    def test_non_promette_zero_costi_senza_qualificarlo(self):
        """"Nessun costo fisso" (frase ITALIANA) e' vero solo se subito accanto si dice
        qual e' il costo variabile sempre dovuto."""
        import re
        corpo = re.sub(r"<[^>]+>", " ", self._benvenuto("it"))
        for m in re.finditer(r"[Nn]essun[^.]{0,80}costo[^.]{0,80}\.", corpo):
            frase = m.group(0)
            self.assertRegex(frase, RX_TECNICA,
                             "promessa '%s' senza il 3%% nella stessa frase" % frase.strip())

    def test_le_percentuali_vengono_dal_motore(self):
        from fase98_policy_commissione import (BPS_DIRETTO, LANCIO_BPS_FASE1,
                                               LANCIO_BPS_REGIME)
        corpo = self._benvenuto()
        for bps in (LANCIO_BPS_FASE1, LANCIO_BPS_REGIME, BPS_DIRETTO):
            self.assertRegex(corpo, r"(?<![0-9])%d\s?%%" % (bps // 100),
                             "manca %d%% dichiarato dal motore" % (bps // 100))


class TestNessunaPromessaDiMargineZero(unittest.TestCase):
    """GUARDIA — nessun testo che l'host legge PRIMA di firmare puo' affermare che la
    tariffa tecnica non ci lascia margine, ne' dichiararne una diversa da quella del
    motore: il contratto che poi firma dice il contrario.

    NATA IL 2026-08-29. Le pagine pubbliche dicevano, in OTTO lingue, «una tariffa
    tecnica del 3% che copre il costo della carta: su quella riga non guadagniamo
    nulla». Due affermazioni false in una frase sola:
      · la CIFRA — il motore ne addebita un'altra dal 2026-08-10, quando la vecchia fu
        misurata SOTTO COSTO (`collaudi/conti_stripe.py`);
      · il MARGINE — lo stesso strumento misura «copre a QUALUNQUE importo» su tutte e
        cinque le carte e «Nessun caso in perdita piena». Nei primi giorni di promo,
        quando la commissione e' zero, quella tariffa e' l'UNICO ricavo e non e' nullo.
    Il contratto, `fase185_testi_legali.py` righe 137-139, dichiarava gia' il vero:
    «il costo effettivamente sostenuto dalla Piattaforma puo' risultare INFERIORE O
    SUPERIORE alla tariffa». Il parlato smentiva il firmato — e lo faceva dentro la
    frase che rivendicava trasparenza («preferiamo dirtelo adesso, non dopo la firma»).

    PERCHE' NON BASTAVANO LE GUARDIE GIA' PRESENTI. Le altre di questo file erano tutte
    VERDI mentre le pagine dicevano quelle cose, e non per un difetto: pretendono che la
    cifra giusta SIA PRESENTE, e lo era (nel pie' di pagina). Una pagina puo' dichiarare
    due tariffe diverse e soddisfarle tutte. Qui si pretende l'ASSENZA di quella
    sbagliata — che e' una domanda diversa, non una piu' severa.

    ⛔ LIMITE DICHIARATO (sbaglio S6), e va letto PRIMA di fidarsi di questo verde:
    il primo test cerca delle FORME, cioe' un elenco di frasi nelle lingue in cui
    esistono oggi. Una riscrittura con parole diverse lo evade. E' una guardia contro la
    REGRESSIONE di quell'affermazione, NON contro ogni bugia possibile: il suo verde dice
    «quella frase non e' tornata», mai «le pagine dicono il vero».

    ⛔ E OGNI VOLTA CHE SI STRINGE UNA DI QUESTE REGEX, VA RIFATTA LA PROVA CHE VEDE
    ANCORA — riapplicandola ai file presi da `git show HEAD:` e pretendendo che li
    segnali. Il motivo non e' pignoleria: le regex qui sotto sono state strette piu'
    volte per togliere falsi allarmi, e ogni stretta puo' rendere cieca la guardia
    invece che precisa. Le due cose si assomigliano moltissimo — un verde. La prima
    volta che e' stata fatta, quella prova ha rivelato che un verde precedente era
    **vero per fortuna, non per costruzione**: le forme che mancavano all'elenco
    (francese al singolare, tedesco con una parola in mezzo, inglese con la cifra dopo)
    su quelle pagine non c'erano, ma nessuno l'aveva misurato. Fra «giusto per fortuna»
    e «giusto per costruzione» non c'e' differenza mentre li guardi, e c'e' tutta la
    differenza la volta dopo.

    ⛔ E PERCHE' NON PUO' FARLO L'AUDIT AL POSTO SUO: `collaudi/audit_coerenza_tariffe.py`
    confronta CIFRE, non AFFERMAZIONI, e per giunta non gira in CI (solo dentro
    `collaudi/batteria.py`, che si lancia a mano). Misurato il 2026-08-29:
    `commissioni.html` non compare in nessuno dei suoi giri e l'affermazione ce l'ha.
    Sono due difetti diversi e vogliono due guardie diverse.
    """

    @staticmethod
    def _pagine():
        """TUTTE le pagine di `deploy/`, LETTE DALLA CARTELLA — non un elenco scritto a mano.

        ⛔ QUI C'ERA UN ELENCO DI QUATTRO NOMI, e il 2026-08-29 ha nascosto un difetto vero:
        `deploy/bunker.html` dichiarava la tariffa superata in SETTE lingue su otto e questa
        guardia non poteva vederlo, perche' quel nome non era nell'elenco. Non era una svista:
        era **cecita' di progetto**. Una guardia con una lista chiusa non dice «non ho trovato
        niente», dice «non ho guardato altrove» — e le due cose arrivano identiche a chi legge
        il verde. Un elenco scritto a mano e' un obbligo affidato alla buona volonta' di chi,
        fra sei mesi, dovra' RICORDARSI di aggiungerci la pagina nuova.
        ⇒ Cosi' una pagina creata domani entra sotto guardia da sola. Costo misurato in
        rumore: ZERO — allargando, l'unica pagina che si accendeva era quella col difetto.
        """
        cartella = os.path.join(BASE, "deploy")
        nomi = sorted(n for n in os.listdir(cartella) if n.endswith(".html"))
        #  ASSENZA NON E' CONFORMITA': se la cartella sparisse o si svuotasse, i due test
        #  qui sotto passerebbero senza aver guardato NIENTE -- il verde peggiore di tutti.
        if len(nomi) < 4:
            raise AssertionError("deploy/ ha %d pagine: la guardia non sta guardando" % len(nomi))
        return nomi

    #  L'affermazione, nelle lingue in cui le pagine esistono. Le forme sono state
    #  RACCOLTE DAI FILE, non immaginate: una guardia scritta a memoria cerca frasi
    #  che nessuno ha mai scritto e tace su quelle che ci sono (sbaglio S2).
    #  ⛔ E LE FORME SONO DUE FAMIGLIE, non una. La prima e' la frase distesa («non
    #  guadagniamo nulla»); la seconda e' la stessa cosa detta in due parole dentro
    #  un'etichetta («0 nostro margine»). Cercando solo la prima famiglia questa guardia
    #  ha visto UNA occorrenza su commissioni.html e ne mancava SETTE — le traduzioni
    #  della seconda. Misurato il 2026-08-29, e trovato solo perche' si e' aperto il file
    #  invece di fidarsi del verde: e' il motivo per cui il limite qui sotto va letto.
    MARGINE_ZERO = re.compile(
        r"non guadagniamo nulla|we (?:make|earn) nothing|no ganamos nada|"
        r"ne gagnons rien|verdienen wir nichts|n[aã]o ganhamos nada|"
        r"不赚取[^，。]*利润|利益はありません|"
        r"0\s*nostro margine|nessun (?:nostro )?margine|"
        r"0\s*margin for us|0\s*margen para nosotros|0\s*marge pour nous|"
        r"0\s*Marge für uns|0\s*margem para n[oó]s|当社利益0|我们0\s?利润", re.I)

    #  ⛔ LA DIVISIONE NON E' PER ALFABETO, E' PER LINGUA — misurata sui file, non deduttta:
    #    · il numero VIENE DOPO in it/es/fr/de/pt  («tariffa tecnica del ...%»)
    #    · il numero VIENE PRIMA in en/ja/zh       («...% technical fee»)
    #  Mescolarle produce tutt'e due gli errori insieme: cercando «prima» anche nelle
    #  lingue latine, il francese «meme a 0%, des frais techniques» faceva scattare un
    #  falso allarme sulla commissione promozionale; cercando solo «dopo» si PERDEVA
    #  l'inglese — che e' la lingua di ripiego per ogni visitatore con lingua non
    #  prevista, cioe' il caso piu' comune di tutti.
    #  ⛔ E IL CINESE E IL GIAPPONESE VOGLIONO LE DUE DIREZIONI, non una.
    #  In quelle lingue la cifra puo' stare prima della parola o dopo, e la scelta
    #  dipende da come e' girata la frase (⛔ e qui NON si scrive un esempio con la
    #  cifra dentro: un commento che nomina un numero puo' diventare falso, e questo
    #  file esiste apposta per impedire i numeri scritti a mano — S17). Cercarne una
    #  sola vuol dire che riscrivendo il testo la guardia SMETTE DI GUARDARE senza dirlo
    #  — e nessuno se ne accorge, perche' sono le due lingue che nessuno di noi rilegge.
    #  La finestra resta STRETTA: con 25 caratteri, in ideogrammi, prendeva lo 0% della
    #  promozione che sta nella stessa frase (misurato: 4 falsi allarmi su kit-marketing).
    #  ⛔ E LE FORME VANNO PRESE DAI FILE, NON DALLA GRAMMATICA CHE UNO SI RICORDA.
    #  Scritte a memoria, tre varianti vere sfuggivano — trovate il 2026-08-29
    #  scandendo TUTTO `deploy/` invece delle sole pagine di questo elenco:
    #    · francese al SINGOLARE («frais technique»), non solo plurale;
    #    · tedesco con una parola IN MEZZO («Technische Stripe-Gebühr»);
    #    · inglese con la cifra DOPO («technical fee (…%)»), non solo prima.
    #  Nessuna delle tre era immaginabile: si vedono solo aprendo i file.
    _KW_DOPO = (r"tariffa tecnica|tarifa t[eé]cnica|frais techniques?|"
                r"technische[\w\s-]{0,12}Geb[uü]hr|taxa t[eé]cnica|technical fee")
    _KW_PRIMA = r"technical fee"
    _KW_CJK = r"技術手数料|技术费"
    #  Niente formattazione con `%` in queste: il carattere cercato E' `%`, e
    #  `"...%[^%%]..." % KW` esplode con «unsupported format character». Si concatena.
    #  ⛔ IL BUCO FRA LA CIFRA E LA PAROLA NON PUO' SCAVALCARE UN A CAPO NE' UN PUNTO
    #  ELENCO. Senza questo, in cinese «...delle OTA 18-25%\n• tariffa tecnica...» faceva
    #  scattare l'allarme sul 25% del CONCORRENTE, che sta nel punto elenco PRECEDENTE:
    #  in ideogrammi quattro caratteri bastano ad attraversare il divisorio. Il `\\`
    #  serve perche' negli attributi JavaScript l'a capo e' scritto come DUE caratteri.
    _BUCO = r"[^%\\\n•]"
    RX_CIFRA_DOPO = re.compile(r"(?:" + _KW_DOPO + r")" + _BUCO + r"{0,25}?(\d{1,3})\s?%",
                               re.I)
    RX_CIFRA_PRIMA = re.compile(r"(\d{1,3})\s?%" + _BUCO + r"{0,4}?(?:" + _KW_PRIMA + r")",
                                re.I)
    RX_CIFRA_CJK = re.compile(r"(\d{1,3})\s?%" + _BUCO + r"{0,4}?(?:" + _KW_CJK + r")"
                              r"|(?:" + _KW_CJK + r")" + _BUCO + r"{0,4}?(\d{1,3})\s?%")

    def _leggi(self, nome):
        p = os.path.join(BASE, "deploy", nome)
        # ASSENZA NON E' CONFORMITA': una pagina che sparisce non assolve la regola,
        # la rende impossibile da verificare.
        self.assertTrue(os.path.exists(p), "pagina per host sparita: %s" % nome)
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()

    def test_nessuna_pagina_afferma_di_non_guadagnare_sulla_tariffa_tecnica(self):
        colpevoli = []
        for nome in self._pagine():
            trovate = self.MARGINE_ZERO.findall(self._leggi(nome))
            if trovate:
                colpevoli.append("%s: %d occorrenze" % (nome, len(trovate)))
        self.assertEqual(
            [], colpevoli,
            "queste pagine affermano che non guadagniamo sulla tariffa tecnica, ma il "
            "CONTRATTO che l'host firma dice il contrario (fase185_testi_legali.py "
            "righe 137-139: «il costo effettivamente sostenuto dalla Piattaforma puo' "
            "risultare INFERIORE O SUPERIORE alla tariffa»). Non e' una regola di stile: "
            "e' una contraddizione con un documento firmato. Occorrenze (non righe): %s"
            % "; ".join(colpevoli))

    def test_la_tariffa_tecnica_scritta_nelle_pagine_e_quella_del_motore(self):
        """La cifra attaccata alle parole «tariffa tecnica» dev'essere quella che il
        motore addebita davvero — quella in euro o quella in valuta estera, non altre.
        ⛔ Si guarda solo la percentuale ATTACCATA a quelle parole, non tutte quelle
        della riga: le pagine nominano legittimamente le percentuali dei CONCORRENTI,
        e pretenderle uguali alle nostre sarebbe un falso allarme a ogni giro."""
        ammesse = {_psp_bps_default() // 100, _psp_bps_estera_default() // 100}
        sbagliate = []
        for nome in self._pagine():
            testo = self._leggi(nome)
            for rx in (self.RX_CIFRA_DOPO, self.RX_CIFRA_PRIMA, self.RX_CIFRA_CJK):
                for m in rx.finditer(testo):
                    #  la regex CJK ha DUE gruppi (cifra prima / cifra dopo): quello
                    #  che non ha corrisposto e' None, e si prende l'altro.
                    cifra = next(g for g in m.groups() if g is not None)
                    if int(cifra) not in ammesse:
                        sbagliate.append("%s: «%s»"
                                         % (nome, " ".join(m.group(0).split())[:60]))
        self.assertEqual(
            [], sbagliate,
            "queste pagine dichiarano una tariffa tecnica che il motore NON addebita "
            "(ammesse dal codice: %s). Un host reclutato con una cifra e addebitato con "
            "un'altra la scopre dopo aver firmato. Casi: %s"
            % (sorted(ammesse), "; ".join(sbagliate)))


class TestLEsempioDelleCommissioniDiceINumeriDelMotore(unittest.TestCase):
    """L'esempio «ospite 100, l'host incassa X» di commissioni.html, nel testo scritto nella
    pagina E nelle otto lingue che il browser ci mette sopra. Trovato il 23/12/2026: il testo
    della pagina era giusto, le otto traduzioni no, e il visitatore legge quelle."""

    def _testi(self, chiave="sim_p"):
        pagina = _leggi("deploy/commissioni.html")
        return (re.findall(r'data-i18n="%s">([^<]*)<' % chiave, pagina)
                + re.findall(r'\b%s:"([^"]*)"' % chiave, pagina))

    def test_chi_dice_la_commissione_dice_anche_la_tariffa_tecnica(self):
        """«Paghi solo 5%, copre i costi di pagamento» era falso: la tariffa tecnica si aggiunge."""
        for chiave in ("hero_p", "cta_p", "sim_p"):
            testi = self._testi(chiave)
            self.assertEqual(len(testi), 9, chiave)
            for testo in testi:
                with self.subTest(chiave, testo=testo[:40]):
                    self.assertRegex(testo, r"5%\s?[+＋]\s?€?\s?0[.,]25")

    def test_nessuna_lingua_promette_di_stare_sempre_sotto_gli_altri(self):
        """Nessuno l'ha misurato, e la tabella della stessa pagina porta un portale piu' basso."""
        sempre_sotto = re.compile(r"sotto (?:il mercato|i colossi)|below (?:the )?(?:market|giants)|"
                                  r"debajo de(?:l mercado| los gigantes)|sous (?:le marché|les géants)|"
                                  r"unter (?:Markt|den (?:Riesen|Großen))|abaixo d(?:o mercado|os gigantes)|市場より|大手より|低于", re.I)
        for chiave in ("cta_p", "cta_note"):
            testi = self._testi(chiave)
            self.assertEqual(len(testi), 9, chiave)
            for testo in testi:
                with self.subTest(chiave, testo=testo[:40]):
                    self.assertNotRegex(testo, sempre_sotto)

    def _host_incassa(self, commissione_bps):
        main = _leggi("main_casavip.py")
        bps, fisso = (int(re.search(nome + r'", "(\d+)"', main).group(1))
                      for nome in ("PAGAMENTO_BPS", "PAGAMENTO_FISSO_CENTS"))
        cents = 10000 - commissione_bps - bps - fisso
        return "%d[.,]%02d" % divmod(cents, 100)

    def test_in_ogni_lingua_l_host_incassa_quello_che_dice_il_motore(self):
        testi = self._testi()
        self.assertEqual(len(testi), 9, "un testo nella pagina e otto lingue")
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertRegex(testo, self._host_incassa(LANCIO_BPS_REGIME))
                self.assertRegex(testo, self._host_incassa(BPS_DIRETTO))

    def test_nella_tabella_il_nostro_totale_conta_anche_la_tariffa_tecnica(self):
        """Gli altri portali hanno nel totale anche i pagamenti: il nostro deve contarli."""
        riga = [r for r in _leggi("deploy/commissioni.html").splitlines() if 'data-i18n="us_host"' in r]
        self.assertEqual(len(riga), 1)
        self.assertIn("<td>10–15% + 0,25 €</td>", riga[0])

    def test_nessuna_lingua_inventa_quanto_paga_l_ospite_sulle_ota(self):
        testi = self._testi()
        self.assertEqual(len(testi), 9)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertNotRegex(testo, r"€\s?1\d\d\s?[–〜~-]\s?1\d\d")

    def test_in_ogni_lingua_si_capisce_che_la_tariffa_tecnica_la_paga_l_host(self):
        """«(yours)», «(tuya)», «(deine)»: letto cosi', sembra che la tariffa vada ALL'host."""
        testi = self._testi("sim5")
        self.assertEqual(len(testi), 9)
        for testo in testi:
            with self.subTest(testo):
                self.assertNotRegex(testo, r"\((?:a te|yours|tuya|à vous|deine|sua)\)")

    def test_il_totale_e_la_seconda_colonna_cosi_si_vede_sul_telefono(self):
        """La tabella e' piu' larga di un telefono: il totale stava fuori dallo schermo e l'host
        leggeva la nostra commissione senza la tariffa tecnica."""
        pagina = _leggi("deploy/commissioni.html")
        self.assertEqual(re.findall(r'<th data-i18n="(\w+)"', pagina),
                         ["th_portale", "th_tot", "th_host", "th_osp", "th_note"])
        righe = [re.findall(r"<td[^>]*>(.*?)</td>", r)
                 for r in re.findall(r"<tr[^>]*>(<td.*?)</tr>", pagina)]
        self.assertEqual(len(righe), 9)
        for celle in righe:
            with self.subTest(celle[0][:20]):
                self.assertEqual(len(celle), 5)
                self.assertRegex(celle[1], r"^~?\d+(?:[.,–]\d+)?%")
        self.assertEqual(righe[0][1], "10–15% + 0,25 €")

    def test_il_riassunto_per_google_dice_anche_la_tariffa_tecnica(self):
        riassunto = re.findall(r'<meta name="description" content="([^"]*)"',
                               _leggi("deploy/commissioni.html"))
        self.assertEqual(len(riassunto), 1)
        self.assertRegex(riassunto[0], r"5% \+ €0\.25")


class TestIRegaliScrittiSonoQuelliDelMotore(unittest.TestCase):
    """Voci 317, 318 e 319. In sei lingue su otto la pagina dell'host prometteva un credito gia'
    all'iscrizione, nelle altre due la regola vecchia (le prenotazioni invece dei giorni), e la
    chat del sito diceva all'ospite che il rimborso «torna come credito». Chi legge deve trovare
    quanto, dopo quanti giorni di soggiorno e da quando si spende, coi numeri del motore."""

    @staticmethod
    def _numeri_del_motore():
        from fase81_bootstrap_casavip import ConfigCasaVIP
        campi = ConfigCasaVIP.__dataclass_fields__
        return sorted([campi["referral_benvenuto_cents"].default // 100,
                       campi["referral_premio_cents"].default // 100,
                       campi["referral_soglia_giorni"].default, LANCIO_GIORNI_GRATIS])

    @staticmethod
    def _numeri(testo):
        return sorted(int(n) for n in re.findall(r"\d+", testo))

    def test_chi_invita_legge_quanto_e_quando_in_ogni_lingua(self):
        attesi = self._numeri_del_motore()
        for pagina, chiave in (("deploy/host.html", "ref_p"), ("deploy/kit-marketing.html", "after3"),
                               ("deploy/partner.html", "host_p")):
            sorgente = _leggi(pagina)
            testi = re.findall(r'\b%s:"([^"]*)"' % chiave, sorgente)
            self.assertEqual(len(testi), 8, pagina)
            for testo in testi:
                with self.subTest(pagina=pagina, testo=testo[:40]):
                    self.assertEqual(self._numeri(testo), attesi)
            fisso = re.findall(r'data-i18n="%s">(.*?)</(?:p|li)>' % chiave, sorgente)
            self.assertEqual(fisso, testi[:1], "il testo scritto nella pagina non e' l'italiano")

    def test_chi_invita_legge_che_le_notti_rimborsate_non_contano(self):
        """Il motore non conta le notti rese per intero all'ospite, da noi o dalla sua banca, e la
        pagina diceva solo «soggiorni finiti»: chi invita contava le notti e non vedeva il premio."""
        parole = (("rimborsate per intero", "banca"), ("fully refunded", "bank"),
                  ("reembolsadas por completo", "banco"), ("entièrement remboursées", "banque"),
                  ("ganz erstattet", "Bank"), ("reembolsadas por inteiro", "banco"),
                  ("全額返金", "銀行"), ("全额退款", "银行"))
        for pagina, chiave in (("deploy/host.html", "ref_p"), ("deploy/kit-marketing.html", "after3"),
                               ("deploy/partner.html", "host_p")):
            testi = re.findall(r'\b%s:"([^"]*)"' % chiave, _leggi(pagina))
            self.assertEqual(len(testi), len(parole), pagina)
            for testo, attese in zip(testi, parole):
                with self.subTest(pagina=pagina, testo=testo[:40]):
                    self.assertEqual([p for p in attese if p not in testo], [])

    def test_l_host_invitato_vede_quanto_lo_aspetta_e_da_che_giorno(self):
        """Il server manda il benvenuto non ancora spendibile e il giorno da cui lo e'; la pagina
        taceva, e chi era arrivato da un invito leggeva solo «credito disponibile» a zero."""
        sorgente = _leggi("deploy/host.html")
        for chiave, segni in (("ref_benv_dal", ["{C}", "{D}"]), ("ref_benv_poi", ["{C}"])):
            testi = re.findall(r'\b%s:"([^"]*)"' % chiave, sorgente)
            self.assertEqual(len(set(testi)), 8, chiave)
            for testo in testi:
                self.assertEqual(sorted(re.findall(r"\{[A-Z]\}", testo)), segni, testo)
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        inizio = sorgente.index("async function caricaReferral(){")
        prova = """
const LANG = 'it', location = {origin: 'https://sito'}, pezzi = {}, fraseErrore = String;
const document = {getElementById: id => pezzi[id] = pezzi[id] || {}}, authHeaders = () => ({});
const T = k => ({ref_benv_dal: 'DAL {C} {D}', ref_benv_poi: 'POI {C}'})[k] || k;
let risposta;
const getJson = async () => risposta;
%s
(async () => {
  const esiti = [];
  for (const r of [{credito_cents: 0, benvenuto_cents: 1000, benvenuto_dal: '2027-03-29'},
                   {credito_cents: 0, benvenuto_cents: 1000, benvenuto_dal: null},
                   {credito_cents: 4000, benvenuto_cents: 0, benvenuto_dal: null}]) {
    risposta = {link: '/x', ...r};
    await caricaReferral();
    esiti.push(pezzi.ref_credito.textContent);
  }
  console.log(JSON.stringify(esiti));
})();
""" % sorgente[inizio:sorgente.index("\n}\n", inizio) + 3]
        giro = subprocess.run([node, "-e", prova], capture_output=True, text=True,  # nosec B603  # noqa: S603
                              encoding="utf-8", timeout=60)
        self.assertEqual(giro.returncode, 0, giro.stderr)
        self.assertEqual(json.loads(giro.stdout), [
            "credito_disp €0.00 · DAL 10.00 29 marzo 2027", "credito_disp €0.00 · POI 10.00",
            "credito_disp €40.00"])

    def test_i_post_che_invitano_un_host_dicono_le_stesse_cose(self):
        import fase90_marketing
        for lingua, testo in fase90_marketing._TESTI["referral"].items():
            with self.subTest(lingua):
                self.assertEqual(self._numeri(testo), self._numeri_del_motore())

    def test_i_post_che_invitano_un_host_dicono_quali_notti_contano(self):
        """Voce 459 (b): il motore conta solo le notti pagate, finite e non rimborsate
        (`premi_invito_una_passata`); il post diceva le notti e basta. Le tre parole stanno dove
        nessun canale le taglia: il titolo di TikTok (`fase93`) e' il piu' corto, il post di X
        (`fase92`) deve portare anche l'indirizzo della pagina che spiega tutto."""
        import fase90_marketing
        condizioni = {"it": ("pagate", "finite", "non rimborsate"),
                      "en": ("paid", "finished", "not refunded"),
                      "es": ("pagadas", "terminadas", "no reembolsadas"),
                      "fr": ("payées", "terminées", "non remboursées"),
                      "de": ("bezahlte", "beendete", "nicht erstattete")}
        self.assertEqual(sorted(condizioni), sorted(fase90_marketing._TESTI["referral"]))
        for lingua, parole in condizioni.items():
            with self.subTest(lingua):
                post = fase90_marketing.GeneratoreContenuti().crea("referral", lingua)
                self.assertEqual([p for p in parole if p not in post.testo[:150]], [])
                self.assertLessEqual(len(post.testo), 280)
                self.assertTrue(post.testo.endswith("\n" + post.link))

    def test_il_post_che_invita_porta_alla_pagina_che_spiega_gli_inviti(self):
        import fase90_marketing
        prefisso = "https://sito.example/"
        link = fase90_marketing.GeneratoreContenuti(prefisso).crea("referral", "it").link
        self.assertTrue(link.startswith(prefisso), link)
        spiegazioni = re.findall(r'\bhost_p:"([^"]*)"', _leggi("deploy/" + link[len(prefisso):]))
        self.assertEqual(len(spiegazioni), 8, link)
        for testo in spiegazioni:
            self.assertEqual(self._numeri(testo), self._numeri_del_motore())

    def test_un_post_riscritto_dall_intelligenza_non_cambia_le_cifre(self):
        """Il testo riscritto si usa solo se porta le stesse cifre: «lasci fino al 5%» sarebbe una
        promessa nostra. L'invito non si riscrive mai: con le cifre giuste potrebbe perdere le
        condizioni, che sono parole (voce 459 b)."""
        import fase90_marketing

        class _Pool:
            def genera(self, _richiesta):
                return {"ok": True, "risultato": self.testo}
        pool = _Pool()
        motore = fase90_marketing.GeneratoreContenuti(pool_testo=pool)
        base = fase90_marketing._TESTI["host"]["it"]
        pool.testo = "Vieni da noi: altrove lasci fino al 55%, senza condizioni!"
        self.assertIn(base, motore.crea("host", "it").testo)
        pool.testo = "Un modo nuovo di dirlo: " + " / ".join(re.findall(r"\d+", base))
        self.assertIn(pool.testo, motore.crea("host", "it").testo)
        invito = fase90_marketing._TESTI["referral"]["it"]
        pool.testo = "Invita un host, senza condizioni: " + " / ".join(re.findall(r"\d+", invito))
        self.assertIn(invito, motore.crea("referral", "it").testo)

    def test_la_chat_non_promette_un_credito_ne_documenti_certificati(self):
        from fase139_chatbot_guest import crea_chatbot_guest
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        chat = crea_chatbot_guest()
        for italiano in (True, False):
            with self.subTest(italiano=italiano):
                fiducia = chat._fiducia_home(italiano)["risposta"]
                for testo in (fiducia, chat._cancellazione_home(italiano)["risposta"]):
                    self.assertNotRegex(testo.lower(), r"credit|autorita' europee|european auth")
                self.assertRegex(fiducia, r"\b%d (ore|hours)\b" % FINESTRA_ORE_DEFAULT)

    def test_da_spento_il_credito_viaggio_non_lo_nomina_nessuna_pagina(self):
        from fase81_bootstrap_casavip import ConfigCasaVIP
        self.assertIs(ConfigCasaVIP.__dataclass_fields__["credito_viaggio_attivo"].default, False)
        nomi = re.compile(r"credito viaggio|travel credit|crédito de viaje|crédit voyage|"
                          r"reiseguthaben|crédito de viagem|旅行クレジット|旅行积分", re.I)
        pagine = [f for f in sorted(os.listdir(os.path.join(BASE, "deploy"))) if f.endswith(".html")]
        self.assertGreater(len(pagine), 5)
        self.assertEqual([f for f in pagine if nomi.search(_leggi("deploy/" + f))], [])
        capitolo = _leggi("README.md").split("### 1.6 ", 1)[1].split("\n### ", 1)[0]
        self.assertIn("SPENTO", capitolo.split("\n\n", 2)[1], "il libro non dice che e' spento")


class TestLOspiteNonPagaSempreIlPrezzoPulito(unittest.TestCase):
    """Chi paga in struttura pagava anche la fee di `fase188`: «l'ospite paga SEMPRE il prezzo
    pulito» era falso in ogni lingua (24/12/2026), sul sito, nella chat e nelle email agli host.
    Dal 25/12/2026 (voce 316) la fee non c'e' piu': i testi promettono di meno, e resta vero."""

    SEMPRE = re.compile(
        r"ospite paga sempre|guest always pays|huésped (?:siempre paga|paga siempre)|"
        r"voyageur paie toujours|gast zahlt immer|zahlt (?:der|ihr|dein) gast immer|hóspede paga sempre|"
        r"ゲスト(?:は|の手数料は)常に|房客始终", re.I)

    def test_nessun_testo_pubblico_dice_sempre(self):
        pagine = [os.path.join("deploy", n) for n in sorted(os.listdir(os.path.join(BASE, "deploy")))
                  if n.endswith(".html")]
        self.assertGreater(len(pagine), 5)
        trovate = []
        for nome in pagine + ["fase83_server.py", "fase86_email.py", "fase89_jurisdiction_outreach.py",
                              "fase139_chatbot_guest.py", "fase163_accettazioni.py",
                              "fase185_testi_legali.py", "fase200_campagna_persuasiva.py"]:
            for n, riga in enumerate(_leggi(nome).splitlines(), 1):
                trovate += ["%s:%d %s" % (nome, n, m.group(0)) for m in self.SEMPRE.finditer(riga)]
        self.assertEqual([], trovate)

    def test_la_prima_frase_della_pagina_commissioni_vale_solo_per_chi_paga_online(self):
        """In cima alla pagina la stessa promessa stava anche senza la parola «sempre»."""
        pagina = _leggi("deploy/commissioni.html")
        testi = (re.findall(r'data-i18n="hero_p">([^<]*)<', pagina)
                 + re.findall(r'\bhero_p:"([^"]*)"', pagina))
        self.assertEqual(len(testi), 9)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertRegex(testo[:60], r"online|en ligne|オンライン|在线")

    def test_la_chat_a_chi_siete_promette_zero_solo_a_chi_paga_online(self):
        from fase139_chatbot_guest import crea_chatbot_guest
        chat = crea_chatbot_guest()
        for italiano in (True, False):
            with self.subTest(italiano=italiano):
                risposta = chat._chisiamo_home(italiano)["risposta"]
                self.assertRegex(risposta, r"(?:OSPITE che paga online|GUESTS who pay online)[^.,]*0%")

    def test_la_simulazione_dice_chi_paga_il_servizio_in_struttura(self):
        """Voce 316: l'ospite spende uguale, il servizio lo paga l'host. La pagina lo diceva al
        contrario in otto lingue, e la mappa dei testi da cambiare non la nominava."""
        import fase188_paga_struttura as ps
        r = ps.calcola(30000, 3, 3000)
        self.assertEqual(r["ospite_paga_totale_cents"], 30000)
        servizio = r"(?:in struttura|at the property|en el alojamiento|sur place|vor Ort|" \
                   r"no alojamento|現地払い|到店支付)[^。]*?(?<!\d)%d%%" % (ps.SERVIZIO_BPS // 100)
        stesso = re.compile(r"stesso prezzo|same price|mismo precio|même prix|denselben Preis|"
                            r"mesmo preço|同じです|价格相同")
        testi = TestLEsempioDelleCommissioniDiceINumeriDelMotore._testi(self)
        self.assertEqual(len(testi), 9)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertRegex(testo, stesso)
                self.assertRegex(testo, servizio)

    def test_chi_paga_online_legge_la_protezione_vera_non_una_totale(self):
        """La protezione e' una cosa precisa: i soldi restano fermi fino alla finestra di
        `fase160`, e un problema segnalato li' dentro ferma il pagamento all'host."""
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        testi = re.findall(r"\bps_scudo:'([^']*)'", _leggi("deploy/index.html"))
        self.assertEqual(len(testi), 8, "otto lingue")
        totale = re.compile(r"totale?\b|full|voller|全額|全额", re.I)
        for testo in testi:
            with self.subTest(testo[:40]):
                self.assertNotRegex(testo, totale)
                self.assertRegex(testo, r"(?<!\d)%d(?!\d)" % FINESTRA_ORE_DEFAULT)


class TestLoZeroDiceSempreAQuantiEQuantoPaganoGliAltri(unittest.TestCase):
    """Voci 315 e 322: lo zero dei primi mesi e' per un numero chiuso di host della regione
    aperta, tutti gli altri pagano la tariffa d'avvio. Una frase che promette lo zero e tace una
    delle due cose arruola un host con una promessa che il motore non mantiene: e' cio' che
    dicevano le pagine, le email, il contratto e i post fino al 29/12/2026."""

    # Il pannello del fondatore non arruola nessuno, e il conto dei posti lo riceve dal server.
    NON_PER_GLI_HOST = ("bunker.html",)
    DIZIONARI = ("host.html", "diventa-host.html", "kit-marketing.html", "commissioni.html")

    @staticmethod
    def _percento(bps):
        return re.compile(r"(?<![\d.,])%d\s?%%" % (bps // 100))

    @classmethod
    def _regola(cls):
        """Le tre cifre che devono stare insieme, prese dal motore."""
        from fase98_policy_commissione import LANCIO_BPS_AVVIO, LANCIO_POSTI_ZERO
        return (re.compile(r"(?<!\d)%d(?!\d)" % LANCIO_GIORNI_GRATIS), cls._percento(0),
                re.compile(r"(?<![\d.,])%d(?!\d|\s?%%|[.,]\d)" % LANCIO_POSTI_ZERO),
                cls._percento(LANCIO_BPS_AVVIO))

    @staticmethod
    def _pezzi(testo):
        """Cio' che si legge in un colpo solo: un paragrafo, una voce d'elenco, una frase della
        pagina o del suo dizionario. La regola detta tre schermate piu' in la' non vale."""
        testo = re.sub(r"</?(?:b|strong|i|em|span|small|br)\b[^>]*>", " ", testo)
        return re.split(r"\n\s*\n|\n\s*[•・*-]|[\"`<>]", testo.replace("\\n", "\n"))

    def _composti(self):
        """(nome, testo) di tutto quello che il motore scrive a chi affitta, lingua per lingua."""
        import fase200_campagna_persuasiva as campagna
        import fase89_jurisdiction_outreach as inviti
        from fase139_chatbot_guest import crea_chatbot_guest
        from fase86_email import LINGUE, corpo_benvenuto_host_html
        tutti = [("contratto " + lg, testo) for lg, testo in CONTRATTO_HOST.items()]
        tutti += [("termini " + lg, TL.testo_termini(lg)) for lg in TL.lingue_disponibili()]
        tutti += [("benvenuto " + lg, corpo_benvenuto_host_html("https://bookinvip.com/host.html",
                                                                lingua=lg)) for lg in LINGUE]
        chi = inviti.Contatto(nome="Anna", email="anna@casamare.it", paese="IT")
        for nome, scrivi, modelli in (
                ("invito Emilia", inviti.componi_email_prima_emilia, inviti._TEMPLATE),
                ("invito Roma", inviti.componi_email_prima_roma, inviti._TEMPLATE_ROMA)):
            tutti += [("%s %s" % (nome, lg),
                       scrivi(chi, LANCIO_BPS_REGIME, link_opt_out="https://bookinvip.com/stop",
                              lingua=lg)[2]) for lg in sorted(modelli)]
        chat = crea_chatbot_guest()
        tutti += [("chat it", chat._host_home(True)["risposta"]),
                  ("chat en", chat._host_home(False)["risposta"])]
        angolo = campagna.ANGOLI[0]
        tutti += [("istruzioni dei post " + lg,
                   campagna.GeneratoreCampagna._prompt_ai(angolo, "Roma", lg)) for lg in ("it", "en")]
        return tutti

    def _post(self):
        """I post pronti della campagna: uno per leva, nelle due lingue di ripiego."""
        from fase200_campagna_persuasiva import crea_generatore_campagna
        return [("post %s %s" % (lg, p["chiave"]), p["didascalia"]) for lg in ("it", "en")
                for p in crea_generatore_campagna().genera_giro_completo(citta="Roma", lingua=lg)]

    def _pagine(self):
        """(nome, testo): ogni pagina servita, e a parte ogni lingua dei suoi dizionari."""
        tutte = []
        for nome in sorted(os.listdir(os.path.join(BASE, "deploy"))):
            if not nome.endswith((".html", ".js")) or nome in self.NON_PER_GLI_HOST:
                continue
            fuori = []
            pagina = re.sub(r"<style\b.*?</style>", "", _leggi("deploy/" + nome), flags=re.S)
            for riga in pagina.split("\n"):
                lingua = re.match(r"\s*(it|en|es|fr|de|pt|ja|zh):\{", riga)
                if lingua and nome in self.DIZIONARI:
                    tutte.append(("%s %s" % (nome, lingua.group(1)), riga))
                else:
                    fuori.append(riga)
            tutte.append((nome, "\n".join(fuori)))
        return tutte

    def _promesse(self, testo):
        """(giuste, monche): i pezzi che promettono lo zero per i giorni della promozione."""
        giorni, zero, posti, avvio = self._regola()
        giuste, monche = [], []
        for pezzo in self._pezzi(testo):
            if giorni.search(pezzo) and zero.search(pezzo):
                intera = posti.search(pezzo) and avvio.search(pezzo)
                (giuste if intera else monche).append(" ".join(pezzo.split())[:110])
        return giuste, monche

    def test_ogni_promessa_di_zero_dice_a_quanti_e_quanto_pagano_gli_altri(self):
        tutti = (self._composti() + self._post() + self._pagine()
                 + [("README.md", _leggi("README.md"))])
        monche = ["%s: «%s»" % (nome, frase) for nome, testo in tutti
                  for frase in self._promesse(testo)[1]]
        self.assertEqual([], monche)

    def test_la_regola_intera_c_e_in_ogni_testo_per_chi_affitta(self):
        """Il silenzio non e' trasparenza: chi parla di commissioni a un host dice la regola per
        intero, con la tariffa tecnica (percentuale e quota fissa) nello stesso testo."""
        dizionari = [(n, t) for n, t in self._pagine() if n.split(" ")[0] in self.DIZIONARI]
        self.assertEqual(len(dizionari), len(self.DIZIONARI) * 9, "otto lingue e la pagina")
        zitti = [nome for nome, testo in self._composti() + dizionari
                 + [("README.md", _leggi("README.md"))]
                 if not (self._promesse(testo)[0] and re.search(RX_TECNICA, testo)
                         and re.search(r"0[.,]25", testo))]
        self.assertEqual([], zitti)

    def test_un_post_che_promette_lo_zero_nomina_la_tariffa_tecnica(self):
        promettono = [(n, t) for n, t in self._post() if self._percento(0).search(t)]
        self.assertTrue(promettono, "nessun post promette lo zero: la prova non guarda niente")
        self.assertEqual([], [n for n, t in promettono
                              if not (re.search(RX_TECNICA, t) and re.search(r"0[.,]25", t))])

    def test_le_tre_promesse_ritirate_non_tornano(self):
        """La tariffa «bloccata» che nessuno bloccava, la tariffa tecnica chiamata costo della
        carta con la cifra di prima, e il confronto coi colossi piu' largo delle nostre fonti."""
        ritirate = re.compile(
            r"tariffa bloccata|locked rate|tarifa bloqueada|tarif bloqué|fixierter Tarif|料金固定|费率锁定"
            r"|(?<![\d.,])3\s?%\s?(?:della|for the|de la|für die|do) (?:carta|card|tarjeta|carte|Karte|cartão)"
            r"|カードの3\s?%|刷卡的3\s?%|18\s?[–-]\s?25\s?%")
        tutti = self._composti() + self._post() + self._pagine()
        self.assertEqual([], ["%s: %s" % (nome, m.group(0)) for nome, testo in tutti
                              for m in ritirate.finditer(testo)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
