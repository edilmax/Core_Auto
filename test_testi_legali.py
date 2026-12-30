"""GUARDIA — i testi legali multilingua (fase185): termini e privacy.

PERCHE' (fondatore, 2026-07-21): «privacy e termini e altre cose del genere tutte le
lingue per coerenza» — e prima ancora: «sul sito clicco termini e lo leggo solo italiano
e anche privacy».

Aveva ragione: otto pagine pubbliche erano solo in italiano, fra cui l'informativa GDPR e
i termini contrattuali. Il capitolato non le vedeva perche' SALTAVA le pagine senza
dizionario — il caso peggiore trattato come "non applicabile".

Qui si presidia il modulo che porta quei testi in tutte le lingue. Due principi:

  1. **Assenza non e' conformita'**: una lingua dichiarata ma non fornita e' una
     violazione, non un'esenzione. Una bandiera che apre una pagina vuota e' peggio di
     una bandiera che non c'e'.
  2. **Una sola lingua fa fede**: le traduzioni servono a far capire; il testo che
     vincola resta l'italiano, e ogni versione deve dirlo. Su un'informativa GDPR una
     traduzione approssimativa senza questa clausola sarebbe un rischio, non un servizio.

Le pagine `privacy.html` e `termini.html` sono nominate qui apposta: prima di oggi
nessun test le citava, e una pagina che nessuno guarda puo' mentire per mesi.
"""

import inspect
import io
import os
import re
import unittest

import fase185_testi_legali as L

QUI = os.path.dirname(os.path.abspath(__file__))


def _leggi(p):
    with io.open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


class TestModuloTestiLegali(unittest.TestCase):

    def setUp(self):
        import fase185_testi_legali as tl
        self.tl = tl

    def test_dichiara_le_lingue_del_prodotto(self):
        self.assertGreaterEqual(len(self.tl.LINGUE), 8,
                                "il prodotto dichiara 8 lingue: qui ne mancano")
        self.assertEqual(self.tl.LINGUA_CHE_FA_FEDE, "it")

    def test_ogni_lingua_FORNITA_produce_un_testo_completo(self):
        """Non si controlla che la lingua sia dichiarata: si controlla che il testo
        esista davvero e sia lungo abbastanza da non essere un abbozzo."""
        for documento in ("termini", "privacy"):
            fornite = self.tl.lingue_disponibili(documento)
            self.assertIn("it", fornite, "%s senza italiano" % documento)
            for lang in fornite:
                d = self.tl.documento(documento, lang)
                self.assertNotIn("errore", d, "%s[%s]: %s" % (documento, lang, d))
                # La soglia dipende dalla SCRITTURA: 1500 caratteri giapponesi o
                # cinesi contengono quanto ~3500 latini. Misurare tutte le lingue con
                # lo stesso metro segnalerebbe come "monche" traduzioni complete —
                # ed e' quello che e' successo il 2026-07-21 (giapponese 1500,
                # cinese 1200 caratteri: verificati COMPLETI, finiscono con la
                # clausola sulla lingua).
                minimo = 900 if lang in ("ja", "zh", "ko") else 2500
                self.assertGreater(
                    len(d["testo"]), minimo,
                    "%s[%s] e' solo %d caratteri (minimo %d per questa scrittura): "
                    "traduzione monca" % (documento, lang, len(d["testo"]), minimo))
                self.assertTrue(d["tradotto"])

    def test_ogni_versione_dichiara_QUALE_LINGUA_FA_FEDE(self):
        """La clausola che rende sicure le traduzioni di un testo legale."""
        for documento in ("termini", "privacy"):
            for lang in self.tl.lingue_disponibili(documento):
                testo = self.tl.documento(documento, lang)["testo"]
                self.assertRegex(
                    testo, # "ITALIEN" copre il tedesco ITALIENISCHE e il francese ITALIENNE: cercare
                    # solo "ITALIAN" li mancava entrambi (difetto del test, 2026-07-21)
                    r"(?i)(ITALIAN|ITALIEN|ITALIANA|ITALIANO|イタリア|意大利)",
                    "%s[%s] non dichiara che fa fede l'italiano: una traduzione "
                    "senza questa clausola crea ambiguita' legale" % (documento, lang))

    def test_le_percentuali_vengono_dal_motore(self):
        """Era la causa della bugia «10%» rimasta per mesi in contraddizione col 13%
        realmente addebitato: le cifre non si scrivono a mano nei testi."""
        from fase98_policy_commissione import (BPS_DIRETTO, LANCIO_BPS_FASE1,
                                               LANCIO_BPS_REGIME, LANCIO_GIORNI_GRATIS)
        testo = self.tl.testo_termini("it")
        for bps in (LANCIO_BPS_FASE1, LANCIO_BPS_REGIME, BPS_DIRETTO):
            self.assertIn("%d%%" % (bps // 100), testo,
                          "manca la percentuale %d%% del motore" % (bps // 100))
        self.assertIn("%d giorni" % LANCIO_GIORNI_GRATIS, testo)
        # la tariffa tecnica si prende DAL MOTORE, non si riscrive qui: e' il numero che
        # `_percentuali()` passa al modello, e questa prova becca il caso in cui il
        # segnaposto sparisce dal testo e i termini smettono di dichiararla.
        _tec = "%d%%" % self.tl._percentuali()["tecnica"]
        self.assertIn(_tec, testo, "i termini non dichiarano la tariffa tecnica " + _tec)

    def test_la_penale_e_quella_del_motore(self):
        from fase83_server import PENALE_HOST_BPS
        self.assertIn("%d%%" % (PENALE_HOST_BPS // 100), self.tl.testo_termini("it"))

    def test_ogni_lingua_ha_una_IMPRONTA_diversa(self):
        """Se due lingue avessero la stessa impronta, una sarebbe copia dell'altra:
        cioe' NON tradotta."""
        for documento in ("termini", "privacy"):
            impronte = {}
            for lang in self.tl.lingue_disponibili(documento):
                d = self.tl.documento(documento, lang)
                self.assertEqual(len(d["doc_sha256"]), 64)
                self.assertNotIn(d["doc_sha256"], impronte,
                                 "%s[%s] e' identico a [%s]: non e' tradotto"
                                 % (documento, lang, impronte.get(d["doc_sha256"])))
                impronte[d["doc_sha256"]] = lang

    def test_una_lingua_non_fornita_ripiega_sullINGLESE_DICENDOLO(self):
        """Ripiegare va bene; ripiegare in silenzio no: chi legge deve sapere che sta
        vedendo un ripiego perche' la sua lingua non c'e' (ancora).

        Il ripiego era l'ITALIANO: chi chiedeva 'xx' (o swahili, o russo) riceveva il
        testo italiano. Su un prodotto mondiale «non conosco questa lingua» non puo'
        voler dire «italiano»: si serve l'INGLESE, si dichiara `lang: en` (la lingua
        REALMENTE servita, altrimenti il campo mentirebbe) e resta scritto che in caso
        di divergenza fa fede l'italiano."""
        d = self.tl.documento("privacy", "xx")
        self.assertFalse(d["tradotto"], "dichiara tradotta una lingua che non esiste")
        self.assertEqual(d["lang"], "en")
        self.assertEqual(d["testo"], self.tl.documento("privacy", "en")["testo"])
        self.assertEqual(d["lingua_che_fa_fede"], "it")
        self.assertIn("it", d["lingue"])

    def test_i_dati_del_titolare_sono_UNA_VOLTA_SOLA(self):
        """Se l'indirizzo cambia, deve cambiare in tutte le lingue insieme: altrimenti
        una traduzione resta con la sede vecchia e nessuno se ne accorge."""
        for documento in ("termini", "privacy"):
            for lang in self.tl.lingue_disponibili(documento):
                testo = self.tl.documento(documento, lang)["testo"]
                self.assertIn(self.tl.GESTORE["piva"], testo,
                              "%s[%s] non riporta la partita IVA" % (documento, lang))
                self.assertIn(self.tl.GESTORE["email"], testo)

    def test_nessun_segnaposto_lasciato_a_meta(self):
        for documento in ("termini", "privacy"):
            for lang in self.tl.lingue_disponibili(documento):
                testo = self.tl.documento(documento, lang)["testo"]
                for spia in ("TODO", "XXX", "lorem ipsum", "TRANSLATE", "{", "}"):
                    self.assertNotIn(spia, testo,
                                     "%s[%s] contiene '%s': testo non finito"
                                     % (documento, lang, spia))

    def test_la_privacy_copre_i_punti_obbligatori_del_GDPR(self):
        """Artt. 13-14: un'informativa che non dice questi punti non e' un'informativa."""
        obbligatori = {
            "it": ["Titolare", "base giuridica", "diritti", "reclamo", "conserv"],
            "en": ["controller", "legal basis", "rights", "complaint", "keep"],
        }
        for lang, parole in obbligatori.items():
            if lang not in self.tl.lingue_disponibili("privacy"):
                continue
            testo = self.tl.testo_privacy(lang).lower()
            for parola in parole:
                self.assertIn(parola.lower(), testo,
                              "privacy[%s] non tratta '%s'" % (lang, parola))

    def test_il_modulo_non_solleva_mai(self):
        for documento in ("termini", "privacy", "", None, "inventato", 123):
            for lang in ("it", "", None, "ZZ", "it-IT", 42, "a" * 200):
                try:
                    d = self.tl.documento(documento, lang)
                except Exception as e:
                    self.fail("documento(%r, %r) ha sollevato %s"
                              % (documento, lang, type(e).__name__))
                self.assertIsInstance(d, dict)


class TestPagineLegaliPubbliche(unittest.TestCase):
    """`privacy.html` e `termini.html`: da oggi sono GUSCI, non testi.

    Prima erano HTML statico in italiano — il fondatore se n'e' accorto da solo
    («clicco termini e lo leggo solo italiano»). Ora prendono il documento da
    /api/legale/documento nella lingua dell'utente, quindi cio' che va sorvegliato
    cambia natura: non piu' "la pagina contiene la frase giusta", ma **la pagina e'
    collegata al motore ed espone tutte le lingue**.

    NOTA SU UN FINTO VERDE GIA' PAGATO. La verifica del 3% viveva qui e si SALTAVA DA
    SOLA quando la pagina non nominava le commissioni: appena il testo e' uscito
    dall'HTML, il controllo e' evaporato senza che nulla diventasse rosso. Ora quella
    verifica sta dove sta il testo — sul documento vero, in TUTTE le lingue.
    """

    def _pagina(self, nome):
        p = os.path.join(QUI, "deploy", nome)
        self.assertTrue(os.path.exists(p), "pagina legale sparita: %s" % nome)
        return _leggi(p)

    def test_le_pagine_legali_chiamano_il_motore(self):
        """La chiamata dev'essere VIVA, non raccontata.

        La prima stesura cercava la stringa "/api/legale/documento" in tutta la pagina.
        Provata col guasto vero — chiamata spenta, commento lasciato intatto — restava
        VERDE: si accontentava del commento che DESCRIVE la chiamata. Sarebbe stata
        cieca proprio al difetto per cui e' nata (il pezzo scollegato). Ora i commenti
        si tolgono prima di guardare, e si pretende la chiamata dentro un fetch().
        """
        for nome, doc in (("termini.html", "termini"), ("privacy.html", "privacy")):
            vivo = re.sub(r"/\*.*?\*/", " ", self._pagina(nome), flags=re.S)
            vivo = re.sub(r"(?m)^\s*//.*$", " ", vivo)
            self.assertRegex(
                vivo, r"fetch\(\s*['\"`]/api/legale/documento",
                "%s non CHIAMA il motore (un commento non basta): tornerebbe statica"
                % nome)
            self.assertRegex(vivo, r"const DOC\s*=\s*'%s'" % doc,
                             "%s chiede il documento sbagliato" % nome)

    def test_le_pagine_legali_offrono_tutte_le_lingue(self):
        for nome in ("termini.html", "privacy.html"):
            testo = self._pagina(nome)
            for lang in L.LINGUE:
                self.assertRegex(testo, r"\b%s\s*:\s*\{\s*torna:" % lang,
                                 "%s non ha la cornice in '%s'" % (nome, lang))

    def test_le_pagine_legali_non_contengono_piu_testo_legale_fisso(self):
        """Se il testo tornasse dentro l'HTML, tornerebbe anche in una lingua sola."""
        for nome in ("termini.html", "privacy.html"):
            testo = self._pagina(nome)
            for frase in ("BookinVIP e' una piattaforma", "Commissione di piattaforma",
                          "BOZZA NON VINCOLANTE", "Ultimo aggiornamento:"):
                self.assertNotIn(frase, testo,
                                 "%s e' tornata statica: contiene '%s'" % (nome, frase))

    def test_nessun_segreto_nelle_pagine_legali(self):
        for nome in ("privacy.html", "termini.html"):
            testo = self._pagina(nome)
            for spia in ("sk_live", "sk_test", "whsec_", "ADMIN_KEY"):
                self.assertNotIn(spia, testo, "%s contiene '%s'" % (nome, spia))

    def test_il_documento_esce_dal_marcatore_senza_marcatura_viva(self):
        """La pagina inserisce il testo con innerHTML: deve passare da esc()."""
        for nome in ("termini.html", "privacy.html"):
            testo = self._pagina(nome)
            self.assertIn("function esc(", testo)
            self.assertIn("comeHtml(", testo)
            self.assertNotIn("innerHTML = d.testo", testo,
                             "%s inserisce il testo senza ripulirlo" % nome)


class TestTariffaTecnicaInOgniLingua(unittest.TestCase):
    """La regola vale sul TESTO, non sulla pagina: chi nomina la commissione deve
    nominare anche la tariffa tecnica sempre dovuta. In tutte e otto le lingue, o in
    una si prometterebbe qualcosa di diverso."""

    def test_ogni_lingua_dichiara_la_tariffa_tecnica(self):
        tecnica = L._percentuali()["tecnica"]
        mute = []
        for lang in L.LINGUE:
            testo = L.testo_termini(lang)
            if not re.search(r"%d\s?%%" % tecnica, testo):
                mute.append(lang)
        self.assertEqual(mute, [],
                         "queste lingue non dichiarano la tariffa tecnica del %d%%: %s"
                         % (tecnica, mute))

    def test_ogni_lingua_porta_le_stesse_percentuali(self):
        """Nessuna lingua puo' promettere una percentuale diversa da un'altra."""
        insiemi = {}
        for lang in L.LINGUE:
            insiemi[lang] = sorted(set(re.findall(r"(\d+)\s?%", L.testo_termini(lang))))
        riferimento = insiemi[L.LINGUA_CHE_FA_FEDE]
        diverse = [lg for lg, v in insiemi.items() if v != riferimento]
        self.assertEqual(diverse, [],
                         "percentuali diverse fra le lingue (%s fa fede con %s): %s"
                         % (L.LINGUA_CHE_FA_FEDE, riferimento,
                            {lg: insiemi[lg] for lg in diverse}))

    def test_nessun_segnaposto_dimenticato_in_nessuna_lingua(self):
        for nome in ("termini", "privacy"):
            for lang in L.LINGUE:
                testo = L.documento(nome, lang)["testo"]
                resti = re.findall(r"\{[A-Z0-9_]+\}", testo)
                self.assertEqual(resti, [],
                                 "%s/%s ha segnaposto non riempiti: %s"
                                 % (nome, lang, resti))


class TestLaConservazioneDelleComunicazioniInOgniLingua(unittest.TestCase):
    """Per quanto tempo teniamo le comunicazioni di una prenotazione: dichiarato
    nell'informativa, in TUTTE le lingue, con il numero che usa il motore che cancella.

    PERCHE' (coda dei lavori 1c, «autorizzato» dal fondatore l'11 settembre 2026): il §4
    elencava quattro categorie e non quella che il §1 dichiara di trattare — le
    comunicazioni con la controparte. Non e' un'informativa generica: e' un'informativa
    INCOMPLETA, e sono due difetti diversi. L'art. 13.2.a del GDPR chiede il termine di
    conservazione, e l'EDPB chiede termini DISTINTI per categoria dove ha senso: dire
    «per il tempo necessario» non basta, e tacere su una categoria basta ancora meno.

    ⛔ IL NUMERO NON SI SCRIVE IN QUESTO FILE, e nemmeno nei testi. Il modulo lo dichiara
    una volta sola e `_componi` lo sostituisce in tutte le lingue: cosi' testo e motore
    non POSSONO divergere. E' il rimedio che il modulo si e' già dato per le percentuali
    dopo che otto lingue hanno continuato a dichiarare una tariffa che il motore non
    addebitava piu' (vedi il commento dentro `_percentuali`).
    """

    # La parola «anni» come la scrive OGNI traduzione. Non e' inventata: e' quella che il
    # §4 usa già nella riga delle scritture contabili, letta da com'e' scritta oggi.
    ANNI_NELLA_LINGUA = {"it": "anni", "en": "years", "es": "anos", "fr": "ans",
                         "de": "Jahre", "pt": "anos", "ja": "年", "zh": "年"}

    def _anni(self):
        """D18 punto 1 — misura prima se stessa: senza il numero non c'e' niente da
        confrontare, e un confronto senza termine di paragone non dice «uguali», dice
        «misura non valida» (sbaglio S1). Quindi ROSSO, mai un salto."""
        anni = getattr(L, "ANNI_CONSERVAZIONE_CHAT", None)
        self.assertIsInstance(
            anni, int,
            "il modulo dei testi legali non dichiara ANNI_CONSERVAZIONE_CHAT: "
            "l'informativa non ha da nessuna parte per quanto tempo si tengono le "
            "comunicazioni della prenotazione")
        self.assertGreater(anni, 0, "un termine di conservazione nullo o negativo")
        return anni

    def _sezione_conservazione(self, lang):
        """Il §4 di quella lingua. Se non si trova NON si cerca in tutto il documento:
        una dichiarazione sulla conservazione vale nella sezione della conservazione, e
        un ripiego piu' largo renderebbe questo controllo incapace di fallire."""
        testo = L.testo_privacy(lang)
        m = re.search(r"^4\..*?(?=^5\.)", testo, re.S | re.M)
        self.assertIsNotNone(
            m, "privacy[%s]: la sezione sulla conservazione (4.) non si trova, "
               "quindi questo controllo non ha guardato niente" % lang)
        return m.group(0)

    def test_il_modulo_dichiara_per_quanti_anni_si_tengono_le_comunicazioni(self):
        self._anni()

    def test_ogni_lingua_lo_dichiara_nella_sezione_della_conservazione(self):
        anni = self._anni()
        mute = []
        for lang in L.LINGUE:
            parola = self.ANNI_NELLA_LINGUA.get(lang)
            self.assertIsNotNone(
                parola, "lingua %s senza la sua parola per «anni»: questo controllo non "
                        "puo' giudicarla, e un controllo che non giudica non e' verde" % lang)
            # (?<!\d) perche' «12 anni» non deve poter soddisfare un termine di 2 anni.
            if not re.search(r"(?<!\d)%d\s?%s" % (anni, re.escape(parola)),
                             self._sezione_conservazione(lang)):
                mute.append(lang)
        self.assertEqual(
            mute, [],
            "queste lingue non dichiarano per quanto tempo si tengono le comunicazioni "
            "della prenotazione (%d %s): %s" % (anni, self.ANNI_NELLA_LINGUA["it"], mute))

    def test_nessuna_lingua_promette_un_termine_DIVERSO_da_quello_che_fa_fede(self):
        """Due traduzioni che promettono termini diversi sono il modo di rompersi n.3
        (testi che mentono) nella forma peggiore: nessuna delle due e' rotta da sola."""
        anni = self._anni()
        atteso = sorted(set(re.findall(
            r"(?<!\d)(\d+)\s?%s" % re.escape(self.ANNI_NELLA_LINGUA["it"]),
            self._sezione_conservazione(L.LINGUA_CHE_FA_FEDE))))
        self.assertIn(str(anni), atteso,
                      "la lingua che fa fede non dichiara il termine del modulo")
        diverse = {}
        for lang in L.LINGUE:
            trovati = sorted(set(re.findall(
                r"(?<!\d)(\d+)\s?%s" % re.escape(self.ANNI_NELLA_LINGUA[lang]),
                self._sezione_conservazione(lang))))
            if trovati != atteso:
                diverse[lang] = trovati
        self.assertEqual(diverse, {},
                         "termini in anni diversi fra le lingue (%s fa fede con %s): %s"
                         % (L.LINGUA_CHE_FA_FEDE, atteso, diverse))


class TestOgniPromessaDiConservazioneHaIlSuoMeccanismo(unittest.TestCase):
    """⛔ L'informativa promette PIU' tempi di conservazione. Il codice ne applica UNO.

    Misurato il 12 settembre 2026: le uniche cancellazioni a tempo che esistono sono
    tecniche (gettoni usa-e-getta, cache, coda, prenotazioni non pagate dopo 26 ore) piu'
    quella delle comunicazioni, scritta quel giorno. Nessun giro cancella i dati di un
    account chiuso dopo il termine promesso, ne' i dati tecnici di sicurezza.

    ⛔ QUESTA GUARDIA NON RIPARA IL BUCO: lo tiene CONTATO. E' la differenza fra un debito
    scritto e un debito dimenticato — e su questo progetto un debito dimenticato e' stato
    ogni volta il modo in cui si torna indietro. Se domani si aggiunge una promessa
    all'informativa senza dire con quale meccanismo si mantiene, questa diventa rossa lo
    stesso giorno; e se una riga sparisce dall'informativa, pure.

    ⚠️ Le righe «nessun meccanismo» qui sotto NON sono assoluzioni: sono lavoro dichiarato,
    e due di esse chiedono una decisione che nessun programma puo' prendere (che cosa
    conta come «dati di account» quando restano obblighi fiscali sugli stessi fatti).
    """

    MECCANISMI = {
        "Dati di account": (
            "", "nessun giro cancella i dati di un account chiuso dopo il termine "
                "promesso. Serve prima una decisione: cosa conta come «dati di account» "
                "quando sugli stessi fatti restano obblighi fiscali"),
        "Comunicazioni e prove di una prenotazione (messaggi in chat e foto allegate)": (
            "fase83_server.conservazione_una_passata", ""),
        "Dati contabili e fiscali": (
            "", "qui il termine e' un obbligo di CONSERVARE, non di cancellare: il "
                "giornale li tiene, e nessuno li toglie dopo. Da decidere se il termine "
                "promesso vada inteso come un massimo"),
        "Prove di accettazione": (
            "", "trattenute per legge e dichiarate in `fase156_erasure."
                "TRATTENUTI_PER_LEGGE` col loro perche'. Nessun giro le cancella alla fine "
                "del periodo di prescrizione, e quel periodo non e' ancora scritto"),
        "Dati tecnici di sicurezza": (
            "", "indirizzo IP e dispositivo vivono dentro le prove di accettazione e nei "
                "registri: nessun giro li cancella dopo il termine promesso"),
        "Dati del check-in": ("fase83_server.checkin_conservazione_una_passata", ""),
    }

    def _categorie(self):
        """Le categorie dichiarate nel paragrafo 4 dell'informativa che fa fede: ogni riga
        che apre con un nome seguito da due punti. Si leggono dal TESTO SERVITO, non da un
        elenco: una promessa aggiunta domani entra nel conto da sola."""
        testo = L.testo_privacy(L.LINGUA_CHE_FA_FEDE)
        m = re.search(r"^4\..*?(?=^5\.)", testo, re.S | re.M)
        self.assertIsNotNone(m, "misura non valida: la sezione 4 non si trova")
        return [r.split(":", 1)[0].strip()
                for r in m.group(0).split("\n")[1:]
                if re.match(r"^[A-Z][^:]{3,}:", r)]

    def test_ogni_categoria_promessa_ha_la_sua_riga(self):
        categorie = self._categorie()
        self.assertTrue(categorie, "misura non valida: nessuna categoria nel paragrafo 4")
        senza = sorted(set(categorie) - set(self.MECCANISMI))
        self.assertEqual(
            senza, [],
            "l'informativa promette un tempo di conservazione per queste categorie e "
            "nessuno ha scritto con quale meccanismo si mantiene: %s" % senza)

    def test_nessuna_riga_parla_di_una_promessa_che_NON_ESISTE_PIU(self):
        categorie = self._categorie()
        fantasmi = sorted(set(self.MECCANISMI) - set(categorie))
        self.assertEqual(
            fantasmi, [],
            "queste righe descrivono promesse che l'informativa non fa piu': %s" % fantasmi)

    def test_dove_il_meccanismo_MANCA_il_motivo_e_scritto(self):
        vuote = sorted(nome for nome, (meccanismo, motivo) in self.MECCANISMI.items()
                       if not str(meccanismo).strip() and not str(motivo).strip())
        self.assertEqual(vuote, [],
                         "queste categorie non hanno ne' un meccanismo ne' un motivo "
                         "scritto: una promessa senza nessuno dei due e' una bugia che "
                         "nessuno ha deciso di dire: %s" % vuote)

    def test_il_meccanismo_DICHIARATO_esiste_davvero(self):
        """Un nome di funzione scritto qui e mai verificato invecchierebbe come tutto il
        resto (famiglia 20.3): si importa e si guarda che ci sia."""
        import importlib
        for nome, (meccanismo, _motivo) in sorted(self.MECCANISMI.items()):
            if not str(meccanismo).strip():
                continue
            modulo, _, funzione = meccanismo.rpartition(".")
            try:
                m = importlib.import_module(modulo)
            except Exception as e:
                self.fail("%s dichiara il meccanismo %s, ma %s non si importa: %s"
                          % (nome, meccanismo, modulo, e))
            self.assertTrue(callable(getattr(m, funzione, None)),
                            "%s dichiara il meccanismo %s, che non esiste"
                            % (nome, meccanismo))


class TestLaProvaDelConsensoLegaLeParoleCheLaPersonaHaLETTO(unittest.TestCase):
    """L'informativa promette, al suo paragrafo 3, che la prova firmata dimostra **cosa hai
    accettato**: versione del documento e sua impronta crittografica. Qui si misura se lo fa.

    ⛔ IL DIFETTO CHE QUESTA CLASSE DESCRIVE (misurato il 12 settembre 2026). L'impronta del
    consenso si calcola su `deploy/privacy.html`, che dal giorno in cui le pagine legali sono
    diventate GUSCI non contiene piu' il testo: le parole arrivano da `/api/legale/documento`,
    cioe' da `fase185`. Quindi la prova lega la **cornice**, non l'informativa — e due
    informative diverse servite dalla stessa cornice hanno la stessa impronta. In piu' le due
    `PRIVACY_VERSIONE` (questo modulo e `fase163`) sono numeri indipendenti: chi si registra
    legge una versione e firma un'altra.
    ⛔ E' il modo di rompersi n.3 (testi che mentono) applicato a una PROVA LEGALE, che e' il
    posto peggiore: un documento che promette di dimostrare qualcosa e non lo dimostra e' piu'
    dannoso del silenzio, perche' ci si difende in giudizio contando su di lui.
    """

    def _fase163(self):
        import fase163_accettazioni as A
        return A

    def test_la_versione_FIRMATA_e_quella_STAMPATA(self):
        """Due numeri indipendenti per lo stesso documento sono due verita': la persona legge
        l'una e la sua prova nomina l'altra."""
        A = self._fase163()
        self.assertEqual(
            A.PRIVACY_VERSIONE, L.PRIVACY_VERSIONE,
            "la prova del consenso nomina una versione dell'informativa diversa da quella "
            "che l'utente legge: firmata %r, stampata %r"
            % (A.PRIVACY_VERSIONE, L.PRIVACY_VERSIONE))

    def test_il_testo_su_cui_si_firma_e_QUELLO_CHE_SI_LEGGE(self):
        """Non «assomiglia»: contiene le parole. Si cerca l'intestazione della sezione sulla
        conservazione, che esiste nel testo servito e NON nella cornice."""
        A = self._fase163()
        A._privacy_cache.clear()
        try:
            firmato = A.testo_privacy()
        finally:
            A._privacy_cache.clear()
        servito = L.testo_privacy(L.LINGUA_CHE_FA_FEDE)
        m = re.search(r"^4\..*$", servito, re.M)
        self.assertIsNotNone(m, "misura non valida: il testo servito non ha la sezione 4")
        self.assertIn(
            m.group(0).strip(), firmato,
            "il testo su cui si calcola l'impronta del consenso NON contiene le parole "
            "dell'informativa servita: la prova lega la cornice della pagina, non il documento")

    def test_se_CAMBIA_il_testo_servito_CAMBIA_l_impronta_della_prova(self):
        """La proprieta' vera, e l'unica che regge in tribunale: l'impronta deve dipendere dal
        documento. Se non cambia quando il documento cambia, non lo sta misurando."""
        A = self._fase163()
        originale = L._PRIVACY[L.LINGUA_CHE_FA_FEDE]
        A._privacy_cache.clear()
        prima = A.privacy_sha256()
        try:
            L._PRIVACY[L.LINGUA_CHE_FA_FEDE] = originale + "\n11. CLAUSOLA AGGIUNTA DAL BANCO\n"
            A._privacy_cache.clear()
            dopo = A.privacy_sha256()
        finally:
            L._PRIVACY[L.LINGUA_CHE_FA_FEDE] = originale
            A._privacy_cache.clear()
        self.assertNotEqual(
            prima, dopo,
            "aggiunta una clausola all'informativa servita, l'impronta del consenso non e' "
            "cambiata: quella impronta non dimostra COSA e' stato accettato")


class TestLIndirizzoDelGestoreEQuelloVero(unittest.TestCase):
    """D1 della prova vera (29/9): la ricevuta e i testi legali dicevano «Via Paletro 11», il
    fondatore l'ha letto sulla ricevuta vera: e' «Via Palestro 11». La ricevuta ne aveva una
    COPIA a mano (fase83) invece di leggere `GESTORE`: due posti, e la correzione di uno solo
    avrebbe lasciato l'altro sbagliato."""

    GIUSTO, SBAGLIATO = "Via Palestro 11, 20821 Meda (MB)", "Paletro"

    def test_termini_e_privacy_in_ogni_lingua(self):
        for nome in ("termini", "privacy"):
            for lg in L.lingue_disponibili(nome):
                with self.subTest(documento=nome, lingua=lg):
                    testo = L.documento(nome, lg)["testo"]
                    self.assertIn(self.GIUSTO, testo)
                    self.assertNotIn(self.SBAGLIATO, testo)

    def test_la_ricevuta_legge_il_gestore_e_non_una_copia(self):
        import fase83_server as S
        sorgente = inspect.getsource(S.pagina_ricevuta_html)
        self.assertNotIn(self.SBAGLIATO, sorgente)
        self.assertNotIn("11795700969", sorgente,
                         "la ricevuta tiene di nuovo una copia a mano dei dati del gestore")
        self.assertIn("GESTORE", sorgente)


class TestIPostiEIGiorniSonoDettiComeFaIlCodice(unittest.TestCase):
    """Voce 452: un posto a zero e' di un account solo alla volta, i giorni si riconoscono anche
    da un secondo account e dalla casa, e l'impronta si lascia pubblicando, non solo
    cancellandosi. Lo dicono i Termini, il contratto e l'informativa, in ogni lingua."""

    UN_ACCOUNT = {
        "it": "un solo account alla volta", "en": "one account at a time",
        "es": "una sola cuenta a la vez", "fr": "un seul compte a la fois",
        "de": "jeweils nur einem Konto", "pt": "uma so conta de cada vez",
        "ja": "同時に一つのアカウント", "zh": "同一时间只属于一个账户"}
    PUBBLICANDO = {
        "it": "Quando pubblichi un annuncio", "en": "When you publish a listing",
        "es": "Cuando publicas un anuncio", "fr": "Lorsque vous publiez une annonce",
        "de": "Wenn Sie eine Anzeige veroeffentlichen", "pt": "Quando publica um anuncio",
        "ja": "掲載を公開する際", "zh": "在您发布房源时"}

    def _dice(self, testo, frase):
        self.assertIn(re.sub(r"\s+", "", frase), re.sub(r"\s+", "", testo))

    def test_i_termini_e_il_contratto(self):
        import fase163_accettazioni as A
        self.assertEqual(set(self.UN_ACCOUNT), set(L.LINGUE))
        for lang, frase in self.UN_ACCOUNT.items():
            with self.subTest(lingua=lang):
                self._dice(L.testo_termini(lang), frase)
        for lang in ("it", "en"):
            with self.subTest(contratto=lang):
                self._dice(A.testo_contratto(lang), self.UN_ACCOUNT[lang])

    def test_l_informativa(self):
        self.assertEqual(set(self.PUBBLICANDO), set(L.LINGUE))
        for lang, frase in self.PUBBLICANDO.items():
            with self.subTest(lingua=lang):
                self._dice(L.testo_privacy(lang), frase)

    # Voce 454: le impronte sono di email, codici fiscali e casa. Il telefono non si impronta
    # (`test_del_telefono_non_resta_nessuna_impronta`), e l'informativa non dice il contrario.
    DI_CHE_COSA = {
        "it": "(non i dati) di email, codice fiscale/P.IVA e codice identificativo della struttura",
        "en": "(not the data) of email, tax number and property identification code",
        "es": "(no los datos) de email, numero fiscal y codigo identificativo del alojamiento",
        "fr": "(et non les donnees) de l'e-mail, du numero fiscal et du code d'identification",
        "de": "(nicht die Daten) von E-Mail, Steuernummer und Objektkennzeichen",
        "pt": "(nao os dados) de email, numero fiscal e codigo de identificacao do alojamento",
        "ja": "メールアドレス・納税者番号・物件識別コードの「不可逆な指紋」",
        "zh": "保留电子邮箱、税号及房源识别码的「不可逆指纹」"}

    def test_l_informativa_dice_di_che_cosa_resta_l_impronta(self):
        self.assertEqual(set(self.DI_CHE_COSA), set(L.LINGUE))
        for lang, frase in self.DI_CHE_COSA.items():
            with self.subTest(lingua=lang):
                self._dice(L.testo_privacy(lang), frase)

    # Voce 456: l'impronta si lascia anche salvando dopo i dati fiscali, e porta la regione.
    ANCHE_QUANDO_E_COSA = {
        "it": ("quando in seguito salvi i dati fiscali", "alla regione"),
        "en": ("when you later save your tax data", "the region"),
        "es": ("cuando mas tarde guardas tus datos fiscales", "la region"),
        "fr": ("lorsque vous enregistrez ensuite vos donnees fiscales", "la region"),
        "de": ("wenn Sie spaeter Ihre Steuerdaten speichern", "der Region"),
        "pt": ("quando mais tarde guarda os seus dados fiscais", "a regiao"),
        "ja": ("その後に税務情報を保存する際", "地域"),
        "zh": ("其后保存税务信息时", "所在地区")}

    def test_l_informativa_dice_tutte_le_volte_e_tutto_quello_che_resta(self):
        self.assertEqual(set(self.ANCHE_QUANDO_E_COSA), set(L.LINGUE))
        for lang, frasi in self.ANCHE_QUANDO_E_COSA.items():
            for frase in frasi:
                with self.subTest(lingua=lang, frase=frase):
                    self._dice(L.testo_privacy(lang), frase)


class TestLInformativaNominaTuttoQuelloCheSiSalvaDellHost(unittest.TestCase):
    """Voce 456: il telefono era sparito dall'informativa, ma il server lo salva. Qui comanda la
    tabella VERA degli host: ogni colonna ha la sua parola nell'informativa che fa fede, o il
    motivo per cui non ce l'ha. Una colonna nuova senza ne' l'una ne' l'altro e' rossa."""

    PAROLA = {
        "email": "email", "pw_hash": "password", "salt": "password",
        "ragione_sociale": "ragione sociale", "paese": "paese", "telefono": "telefono",
        "telegram_chat_id": "Telegram", "line_token": "LINE", "wechat_webhook": "WeChat",
        "codice_fiscale": "codice fiscale", "partita_iva": "partita IVA",
        "indirizzo_fiscale": "indirizzo", "iban": "IBAN",
        "stripe_account_id": "Stripe", "stripe_customer_id": "Stripe",
        "stripe_payment_method": "Stripe", "termini_versione": "versione del documento",
        "termini_ts": "data e ora", "creato_ts": "data di prima iscrizione",
        "verifica_stato": "esito", "verifica_ts": "esito"}
    MOTIVO = {
        "host_id": "numero nostro, non dice niente della persona",
        "stato": "se l'account e' attivo o sospeso",
        "tipo_soggetto": "persona o azienda: lo dice gia' il codice fiscale o la partita IVA",
        "verifica_note": "scritta da chi gestisce il sito, non dall'host",
        "verifica_da": "chi ha fatto la verifica, non l'host",
        "piva_vies_esito": "risposta del registro pubblico sulla partita IVA gia' nominata",
        "piva_vies_ts": "come sopra", "piva_vies_prova": "come sopra",
        "piva_vies_nome": "come sopra",
        "data_nascita": "nessuna pagina la chiede: lo controlla la prova qui sotto"}
    # I recapiti facoltativi, in ogni lingua (punto 1).
    TELEFONO = {
        "it": "telefono e recapiti per gli avvisi", "en": "telephone and contact details for alerts",
        "es": "telefono y contactos para los avisos",
        "fr": "telephone et coordonnees pour les alertes",
        "de": "Telefon und Kontaktdaten fuer Benachrichtigungen",
        "pt": "telefone e contactos para os avisos",
        "ja": "電話番号と通知用の連絡先", "zh": "电话及接收通知的联系方式"}

    @staticmethod
    def _punto_1(lang):
        """Solo il punto che elenca i dati: «telefono» detto altrove non vale."""
        return re.sub(r"\s+", " ", re.split(r"(?m)^[12]\. ", L.testo_privacy(lang))[1])

    def test_ogni_colonna_ha_la_sua_parola_o_il_suo_motivo(self):
        from fase88_registro_host import crea_registro_host
        con = crea_registro_host(":memory:", b"informativa-e-colonne")._apri()
        try:
            colonne = {r["name"] for r in con.execute("PRAGMA table_info(host)")}
        finally:
            con.close()
        self.assertIn("telefono", colonne)          # la tabella si e' letta davvero
        self.assertEqual(colonne, set(self.PAROLA) | set(self.MOTIVO))
        self.assertEqual(set(self.PAROLA) & set(self.MOTIVO), set())
        testo = re.sub(r"\s+", " ", L.testo_privacy("it"))
        for colonna, parola in sorted(self.PAROLA.items()):
            with self.subTest(colonna=colonna):
                self.assertIn(parola, testo)

    def test_i_recapiti_facoltativi_stanno_fra_i_dati_in_ogni_lingua(self):
        self.assertEqual(set(self.TELEFONO), set(L.LINGUE))
        for lang, frase in self.TELEFONO.items():
            with self.subTest(lingua=lang):
                punto = self._punto_1(lang)
                self.assertIn(re.sub(r"\s", "", frase), re.sub(r"\s", "", punto))
                for canale in ("Telegram", "LINE", "WeChat"):
                    self.assertIn(canale, punto)

    def test_nessuna_pagina_chiede_la_data_di_nascita_all_host(self):
        """Il giorno che una pagina la chiede, va scritta nell'informativa."""
        cartella = os.path.join(QUI, "deploy")
        pagine = [n for n in os.listdir(cartella) if n.endswith((".html", ".js"))]
        self.assertIn("host.html", pagine)
        self.assertEqual([n for n in pagine
                          if "data_nascita" in _leggi(os.path.join(cartella, n))], [])


class TestUnaVersioneFirmataNonCambiaParole(unittest.TestCase):
    """Correggere l'indirizzo (D1) cambia le parole dell'informativa, e quindi l'impronta del
    consenso. Se la VERSIONE resta la stessa, due testi diversi portano lo stesso nome e la
    prova di chi ha gia' accettato non dice piu' QUALE testo ha accettato; e la
    ri-accettazione guarda solo la versione (`fase163.ha_accettato_corrente`), quindi nessuno
    verrebbe richiamato. Le versioni gia' accettate in produzione si inchiodano qui con la
    loro impronta: cambiare le parole obbliga a una versione nuova."""

    FIRMATE = {
        "2026-09-12": "5a11dc068b7a15fde65ae338c014778253a006edd8a8214a4dc557e8f6e6f25b",
        "2026-09-29": "d972fb06ca3186e32068263bf94a267e3c9a74ad497abf4d7252e1ff5fe0d0b1",
        "2026-10-01": "28f0a88bb792d73e9939e06d8d557e6857ca854948dd4064c446a2cef792330f",
    }

    def test_la_versione_corrente_se_gia_firmata_ha_le_SUE_parole(self):
        import fase163_accettazioni as A
        A._privacy_cache.clear()
        try:
            impronta = A.privacy_sha256()
        finally:
            A._privacy_cache.clear()
        if A.PRIVACY_VERSIONE in self.FIRMATE:
            self.assertEqual(
                impronta, self.FIRMATE[A.PRIVACY_VERSIONE],
                "l'informativa %s e' gia' stata accettata con altre parole: il testo e' "
                "cambiato, serve una versione nuova" % A.PRIVACY_VERSIONE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
