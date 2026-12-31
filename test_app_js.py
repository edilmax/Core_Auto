# -*- coding: utf-8 -*-
"""GUARDIE del compartimento 3 — app.js FONTE UNICA (Single Source of Truth).

Proteggono tre cose:
1) la fonte unica esiste e le 3 pagine importano da li' (alias), senza RIDEFINIRE
   in locale cio' che e' stato unificato (la ridefinizione = torna la divergenza);
2) i sigilli escape aggiunti in questo compartimento non possono sparire
   (galleria modale ospite, badge servizi, tabella "I miei alloggi", onclick admin);
3) le MEZZE-MISURE di escape (togliere solo <>) sono vietate per sempre nelle pagine.
"""
import io
import json
import os
import re
import shutil
import subprocess  # nosec B404 - lancia solo node con lo script scritto nella prova
import tempfile
import time
import unittest

RADICE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(RADICE, 'deploy')
PAGINE = ('index.html', 'host.html', 'admin.html')


def _leggi(nome):
    with io.open(os.path.join(BASE, nome), encoding='utf-8') as f:
        return f.read()


class TestFonteUnica(unittest.TestCase):
    def test_app_js_definisce_tutto(self):
        app = _leggi('app.js')
        for pezzo in ('BV.esc =', 'BV.VALUTE =', 'BV.valExp =', 'BV.valSym =',
                      'BV.money =', 'BV.toCents =', 'BV.fromCents =',
                      'BV.linguaIniziale =', 'BV.fetchTempo =', 'BV.codRete =',
                      'BV.getJson =', 'BV.post =', 'BV.ERR_FRASI =',
                      'BV.fraseErrore =', 'BV.conScudo =', 'BV.scudoTasti =',
                      'window.BV = BV'):
            self.assertIn(pezzo, app, pezzo)

    def test_pagine_importano_e_non_ridefiniscono(self):
        # gli ALIAS ci sono; le vecchie COPIE locali non possono tornare
        vietati = ('const _ESC', 'const _ESC_H', 'const A_VEXP', 'const A_VSYM',
                   'const VEXP', 'const VSYM', 'function money(', 'function fmt(',
                   'function esc(', 'function escH(', 'function pickLang(',
                   'function linguaIniziale(', 'function conScudo(',
                   'async function conScudo(', 'function scudoTasti(',
                   'async function getJson(', 'async function fetchTempo(',
                   'function codRete(', 'const ERR_T')
        for p in PAGINE:
            html = _leggi(p)
            self.assertIn('<script src="/app.js', html, p)
            for v in vietati:
                self.assertNotIn(v, html, '%s: RIDEFINIZIONE vietata: %s' % (p, v))
        # alias chiave per pagina (il resto lo copre la guardia helper-per-pagina)
        self.assertIn('const esc = BV.esc;', _leggi('index.html'))
        self.assertIn('const escH = BV.esc;', _leggi('host.html'))
        self.assertIn('const esc = BV.esc;', _leggi('admin.html'))

    def test_csp_nginx_permette_app_js(self):
        # senza 'self' in script-src la CSP BLOCCHEREBBE app.js -> sito senza JS condiviso
        conf = _leggi('nginx.casavip.ssl.conf')
        self.assertIn("script-src 'self'", conf)


class TestSigilliEscape(unittest.TestCase):
    def test_index_galleria_e_badge_escapati(self):
        html = _leggi('index.html')
        # galleria del modale: l'URL foto (fornito dall'host) va escapato nell'attributo src
        self.assertIn('src="${esc(u)}"', html)
        # badge servizi (testo libero dell'host): escapati in card E modale
        self.assertEqual(html.count('${esc(s)}'), 2, 'badge servizi: attesi 2 punti escapati')
        # recensioni: escape pieno, non mezza-misura
        self.assertIn('${esc(txt)}', html)

    def test_host_tabelle_e_righe_escapate(self):
        html = _leggi('host.html')
        for pezzo in ('<td>${escH(a.titolo)}</td>', '<td>${escH(a.citta)}</td>',
                      'data-t="${escH(a.titolo||\'\')}"', 'data-s="${escH(a.slug)}"',
                      'data-r="${escH(r.riferimento)}"',
                      'onclick="apriConv(\'${escH(c.prenotazione_id)}\')"'):
            self.assertIn(pezzo, html, pezzo)

    def test_admin_onclick_e_righe_escapate(self):
        html = _leggi('admin.html')
        self.assertIn("vediChat('${esc(c.prenotazione_id)}'", html)
        self.assertIn("risolviCtr('${esc(c.prenotazione_id)}'", html)
        self.assertIn('data-a="${esc(p.alloggio_id)}"', html)
        self.assertIn('<td>${esc(p.alloggio_id)}</td>', html)

    def test_niente_mezze_misure(self):
        # la firma della mezza-misura (togliere solo < e > o solo le virgolette)
        # non deve MAI tornare nelle pagine: sembra una difesa e non lo e'
        for p in PAGINE:
            html = _leggi(p)
            self.assertNotIn("replace(/[<>]/g,'')", html, p)
            self.assertNotIn('replace(/"/g,\'\')', html, p)
            self.assertNotIn("replace(/[<>&]/g", html, p)
            self.assertNotIn("replace(/</g,'&lt;')", html, p)


class TestPuliziaMinori(unittest.TestCase):
    """Compartimenti ⑤ (pulizie censite) e ④ lato ospite (niente prompt)."""

    def test_niente_service_worker_registrato(self):
        # index e host DISINSTALLANO ("sito sempre fresco"): il register non deve tornare
        for p in ('index.html', 'host.html'):
            html = _leggi(p)
            self.assertNotIn('serviceWorker.register', html, p)
            self.assertIn('getRegistrations', html, p)

    def test_date_default_vive_mai_fisse(self):
        self.assertIn('BV.dataISO = function', _leggi('app.js'))
        self.assertIn('BV.dataISO(7)', _leggi('index.html'))
        for pezzo in ('BV.dataISO(0)', 'BV.dataISO(14)', 'BV.dataISO(30)'):
            self.assertIn(pezzo, _leggi('host.html'), pezzo)
        # niente piu' date scritte fisse negli input (invecchiano e diventano passate)
        for p in ('index.html', 'host.html'):
            self.assertNotIn('value="2026-', _leggi(p), p)

    def test_capacita_mai_non_numero(self):
        self.assertIn("parseInt(document.getElementById('p_cap').value)||1", _leggi('host.html'))

    def test_css_hover_admin_corretto(self):
        html = _leggi('admin.html')
        self.assertIn('button.danger:hover', html)
        self.assertNotIn('.button.danger:hover', html)

    def test_pagine_minori_con_timeout(self):
        for p in ('contratto-host.html', 'diventa-host.html'):
            html = _leggi(p)
            self.assertIn('<script src="/app.js', html, p)
            self.assertIn('BV.fetchTempo(', html, p)
            self.assertNotIn('await fetch(', html, p)


"""───────────────────────────────────────────────────────────────────────────────────
IL CERCATORE DI GERGO — funzione PURA, cosi' si puo' mettere alla prova da sola.

Trova le righe in cui un codice del server (`.errore`, `.motivo`, `.dettaglio` — tutti e
tre sono codici: `fase83_server.py:8850` risponde `{"errore": ..., "dettaglio": codice}`)
finisce in qualcosa che l'utente LEGGE, senza passare da `fraseErrore`, cioe' dal
vocabolario delle 8 lingue.

⛔ I CONFRONTI NON SONO STAMPE. `d.errore==='bunker_richiesto'` e `!d.errore` decidono, non
mostrano: contarli sarebbe un falso allarme, e un falso allarme e' un difetto quanto un
allarme mancato (regola ferrea 10). La prima stesura ne segnalava 12 invece di 6.
───────────────────────────────────────────────────────────────────────────────────"""
_CODICE_DEL_SERVER = re.compile(r"\.(motivo|errore|dettaglio)\b")
_USCITE_VERSO_L_UTENTE = ('innerHTML', 'textContent', 'alert(', 'msg(', 'placeholder')


def righe_che_mostrano_un_codice(righe):
    """[(numero, riga)] delle righe colpevoli. PURA: si prova su testo inventato."""
    colpevoli = []
    for n, riga in enumerate(righe, 1):
        spoglia = riga.strip()
        if spoglia.startswith('//') or spoglia.startswith('*') or spoglia.startswith('/*'):
            continue                                   # i commenti non finiscono a schermo
        senza_confronti = re.sub(
            r"!?\s*\w+\.(motivo|errore|dettaglio)\s*(===|!==|==|!=)\s*[^\s&|)]+", "", riga)
        senza_confronti = re.sub(r"!\w+\.(motivo|errore|dettaglio)\b", "", senza_confronti)
        if not _CODICE_DEL_SERVER.search(senza_confronti):
            continue
        if not any(u in riga for u in _USCITE_VERSO_L_UTENTE):
            continue                                   # il codice c'e', ma non va a schermo
        if 'fraseErrore' in riga:
            continue                                   # passa dal vocabolario: e' il modo giusto
        colpevoli.append((n, spoglia[:160]))
    return colpevoli


class TestNessunCodiceInternoInFacciaAllOspite(unittest.TestCase):
    """Il vocabolario degli errori (`BV.ERR_AUTH`) e l'ultima spiaggia di `BV.fraseErrore`.

    DIFETTO VIVO, trovato il 2026-08-18 dal percorso col browser (`collaudi/
    percorso_ospite_host.js`, atto 'rifiuto'): con il gateway dei pagamenti muto, l'ospite
    legge a schermo **`pagamento_non_disponibile`** -- il nostro codice interno -- proprio
    mentre sta cercando di pagare. E' la stessa classe di difetto gia' corretta per
    `motivo` in `index.html` («l'ospite leggeva 'pieno', 'min_notti' cosi' com'erano»),
    rimasta aperta sul ramo `errore`.

    ⛔ E LA CAUSA NON E' LA PAROLA MANCANTE, E' L'ULTIMA SPIAGGIA. `BV.fraseErrore`, quando
    il codice non e' nel vocabolario, restituisce **il codice**. Misurato lo stesso giorno:
    il percorso di prenotazione puo' produrre ~24 codici e 13 non hanno traduzione -- quindi
    tradurne uno per uno sarebbe una cura che lascia viva la malattia, e il prossimo codice
    aggiunto ricomincerebbe da capo. Si chiude la CLASSE (regola ferrea 11: il difetto sta
    in chi chiama, non nel singolo caso), e si traduce a mano solo cio' che un ospite VERO
    incontra davvero.
    """

    # DENOMINATORE DICHIARATO (ogni guardia dichiara il suo, CLAUDE.md). NON sono tutti i
    # codici del server: sono quelli che un ospite ONESTO puo' incontrare percorrendo il
    # sito -- cercare, farsi un preventivo, prenotare. Restano fuori di proposito quelli
    # raggiungibili solo manomettendo la richiesta (`payload_non_oggetto`, `quote_corrotta`,
    # `party_non_valido`...): li' un codice grezzo non fa danno a nessun cliente vero, e
    # pretenderne la traduzione sarebbe lavoro che nessuno legge.
    CODICI_CHE_L_OSPITE_INCONTRA = (
        'pagamento_non_disponibile',   # il gateway non risponde: succede MENTRE paga
        'transazioni_sospese',         # blocco globale acceso
        'quote_scaduta',               # il preventivo e' scaduto guardando la pagina
        'quote_non_valida',
        'preventivo_scaduto',          # ha lasciato la pagina aperta e poi ha premuto Prenota
        'prenotazione_in_corso',       # doppio clic, o due schede, sullo stesso preventivo (24/11)
        'prenotazione_annullata',      # torna su un link di pagamento ormai morto
        'non_quotabile',               # il prezzo non si riesce a calcolare per quelle date
        'date_non_valide',             # partenza prima dell'arrivo
        'alloggio_non_disponibile',
        'non_disponibile',
        'service_unavailable',
        'credito_gia_usato',
    )

    # ⛔ COSA RESTA FUORI, DICHIARATO (D18 punto 3). Gli altri codici del server NON sono
    # tradotti a mano ed e' una scelta: o sono raggiungibili solo manomettendo la richiesta
    # (`payload_non_oggetto`, `quote_corrotta`, `party_non_valido`, `json_non_valido`...), o
    # dicono all'ospite la stessa cosa di un codice che c'e' gia' (`not_found` e
    # `catalogo_non_disponibile`). Per tutti loro vale la frase generica dell'ultima spiaggia,
    # provata dal terzo controllo qui sotto: nessuno di essi puo' piu' uscire in chiaro.

    LINGUE = ('it', 'en', 'es', 'fr', 'de', 'pt', 'ja', 'zh')

    def _vocabolario(self):
        """{lingua: set(codici)} letto DAL FILE VERO, non da una copia scritta qui.

        ⛔ COME SI LEGGE, E PERCHE' COSI'. Nel file ogni lingua sta su UNA RIGA
        (`it:{chiave:'frase',...},`): si prende la riga e si estraggono le chiavi. La prima
        stesura di questa guardia cercava invece il blocco con un'espressione regolare
        `(.*?)\\}` sull'intero testo, e il 2026-08-18 ha prodotto un FALSO ALLARME -- accusava
        l'italiano di non tradurre tre codici che traduce eccome (verificato caricando
        `app.js` in un motore JavaScript vero: 32 codici identici in tutte e 8 le lingue).
        Un falso allarme e' un difetto quanto un allarme mancato: insegna a ignorare il rosso
        (regola ferrea 10). ⚠️ Se un giorno il vocabolario non sara' piu' «una lingua per
        riga», questa guardia lo dice CON QUESTE PAROLE invece di accusare il prodotto.
        """
        sorgente = _leggi('app.js')
        inizio = sorgente.find('BV.ERR_AUTH = {')
        self.assertNotEqual(inizio, -1, "non trovo la definizione `BV.ERR_AUTH = {` in "
                                        "app.js: il vocabolario degli errori e' stato "
                                        "spostato o rinominato, e questa guardia non sa "
                                        "piu' cosa sta leggendo (NON e' un difetto del "
                                        "prodotto: e' questa guardia da aggiornare)")
        fine = sorgente.find('BV.fraseErrore', inizio)
        self.assertGreater(fine, inizio, "non trovo la fine del vocabolario")
        righe = sorgente[inizio:fine].splitlines()
        fuori = {}
        for lingua in self.LINGUE:
            riga = [r for r in righe if r.strip().startswith('%s:{' % lingua)]
            self.assertEqual(len(riga), 1,
                             "la lingua %r non sta su UNA riga sua nel vocabolario (trovate "
                             "%d righe): il formato e' cambiato e questa guardia va "
                             "aggiornata -- non e' un difetto del prodotto"
                             % (lingua, len(riga)))
            # ⛔ LE DUE VIRGOLETTE, non una: l'italiano scrive `email_non_valida:"L'indirizzo
            # ..."` con le DOPPIE, perche' la frase contiene un apostrofo. Cercando solo
            # l'apice questa guardia perdeva 3 chiavi su 32 e accusava l'italiano di non
            # tradurle (falso allarme del 2026-08-18, il secondo dello stesso lettore).
            fuori[lingua] = set(re.findall(r"""[\{,]([a-z][a-z_0-9]*):["']""", riga[0]))
            self.assertTrue(fuori[lingua], "la lingua %r risulta VUOTA: si e' rotto il "
                                           "lettore di questa guardia, non il prodotto"
                            % lingua)
        return fuori

    def test_ogni_lingua_traduce_ESATTAMENTE_gli_stessi_codici(self):
        """Una traduzione a macchie e' peggio di nessuna: chi parla giapponese vedrebbe il
        codice grezzo dove un italiano legge una frase, e nessuno se ne accorgerebbe."""
        voc = self._vocabolario()
        riferimento = voc['it']
        for lingua in self.LINGUE:
            mancanti = sorted(riferimento - voc[lingua])
            in_piu = sorted(voc[lingua] - riferimento)
            self.assertEqual((mancanti, in_piu), ([], []),
                             "la lingua %r non allinea l'italiano: mancano %s, in piu' %s"
                             % (lingua, mancanti, in_piu))

    def test_i_codici_che_l_OSPITE_incontra_sono_TUTTI_tradotti(self):
        voc = self._vocabolario()
        for lingua in self.LINGUE:
            mancanti = [c for c in self.CODICI_CHE_L_OSPITE_INCONTRA if c not in voc[lingua]]
            self.assertEqual(mancanti, [],
                             "in %r un ospite vero puo' vedere questi codici INTERNI invece "
                             "di una frase: %s" % (lingua, mancanti))

    def test_un_codice_SCONOSCIUTO_non_finisce_mai_in_faccia_all_ospite(self):
        """La rete che chiude la CLASSE. Senza questa, ogni codice nuovo aggiunto al server
        nasce gia' capace di uscire in chiaro, e lo si scopre da un cliente."""
        sorgente = _leggi('app.js')
        inizio = sorgente.find('BV.fraseErrore = function')
        self.assertNotEqual(inizio, -1, 'BV.fraseErrore non esiste piu\'')
        corpo = sorgente[inizio:sorgente.find('\n  };', inizio)]
        self.assertNotIn("return String(cod", corpo,
                         "ULTIMA SPIAGGIA GUASTA: quando il codice non e' nel vocabolario, "
                         "fraseErrore restituisce IL CODICE. E' cosi' che l'ospite legge "
                         "'pagamento_non_disponibile' mentre paga. Deve restituire una "
                         "frase generica presa dal vocabolario.")
        voc = self._vocabolario()
        for lingua in self.LINGUE:
            self.assertIn('generico', voc[lingua],
                          "manca la frase generica in %r: senza, l'ultima spiaggia non ha "
                          "niente da dire e tornerebbe a stampare il codice" % lingua)

    def test_un_codice_ASSENTE_torna_VUOTO_cosi_la_catena_dei_tentativi_prosegue(self):
        """DIFETTO MIO, introdotto e trovato lo stesso giorno (2026-08-18), dal percorso col
        browser e non da una rilettura.

        Chi mostra l'errore all'ospite INCATENA i tentativi:
        `fraseErrore(r.motivo) || fraseErrore(r.errore) || t('errore')`. Appena l'ultima
        spiaggia ha cominciato a rispondere con la frase generica, ha risposto anche quando
        il codice era ASSENTE (`r.motivo` non c'e' quasi mai): la catena si fermava al PRIMO
        anello, sempre, e la traduzione buona -- quella del pagamento -- non veniva MAI
        raggiunta. Un difetto invisibile leggendo il codice: a schermo compariva una frase
        umana e sensata, solo che era quella sbagliata."""
        sorgente = _leggi('app.js')
        inizio = sorgente.find('BV.fraseErrore = function')
        corpo = sorgente[inizio:sorgente.find('\n  };', inizio)]
        self.assertIn("if(cod==null || cod==='') return '';", corpo,
                      "l'assenza di codice deve tornare STRINGA VUOTA: se torna una frase, "
                      "la catena `fraseErrore(motivo)||fraseErrore(errore)` si ferma al "
                      "primo anello e l'ospite legge sempre il messaggio generico")
        # e la catena dev'essere ancora una catena: se sparisse, questa guardia sorveglierebbe
        # una precauzione che non serve piu' a nessuno, cioe' diventerebbe un ornamento.
        self.assertIn("fraseErrore(r.motivo)||fraseErrore(r.errore)", _leggi('index.html'),
                      'il checkout non incatena piu\' i due tentativi: se e\' voluto, questa '
                      'guardia va riscritta insieme al cambiamento')

    def test_il_cercatore_di_gergo_VEDE_il_colpevole_e_NON_grida_sull_innocente(self):
        """D18 punto 1: lo strumento che misura si mette alla prova PRIMA di misurare. Se il
        cercatore si rompesse e tornasse sempre una lista vuota, la guardia qui sotto
        passerebbe per sempre senza aver guardato niente -- il verde peggiore di tutti."""
        colpevoli = [
            "st.textContent='X '+((d&&d.errore)||r.status);",
            "box.innerHTML='<b>'+esc(d.errore||r.status)+'</b>';",
            "m.textContent='X '+((d&&d.dettaglio)||'');",
            "msg('X '+(r.motivo||res.status), false);",
        ]
        innocenti = [
            "st.textContent='X '+fraseErrore((d&&d.errore)||'');",          # passa dal vocabolario
            "if(res.status===403 && d && d.errore==='bunker_richiesto'){ m.textContent=T('x'); }",
            "if(!d.errore && d.url){ o.innerHTML='<a>'+d.url+'</a>'; }",     # solo un confronto
            "const guasto = q.errore && (q._http>=500);",                   # non va a schermo
            "// d.errore finiva in innerHTML: corretto il 2026-08-18",       # commento
        ]
        for riga in colpevoli:
            self.assertEqual(len(righe_che_mostrano_un_codice([riga])), 1,
                             'il cercatore NON vede un colpevole: %r' % riga)
        for riga in innocenti:
            self.assertEqual(righe_che_mostrano_un_codice([riga]), [],
                             'il cercatore grida su un innocente: %r' % riga)

    def test_NESSUNA_pagina_mostra_un_codice_del_server_senza_il_vocabolario(self):
        """LA CACCIA, su TUTTE le pagine. Nata il 2026-08-18 dall'ordine del fondatore
        «controlla altro che potrebbe uscire in futuro, o quando sistemerai altre cose».

        Trovati e chiusi quel giorno **6 punti** che nessuno aveva mai guardato: 4 in
        `admin.html` e -- i piu' gravi, perche' li legge un CLIENTE che paga -- **2 in
        `host.html`** (il rapporto SEO e il caricamento di un alloggio da modificare).
        ⛔ Il denominatore e' dichiarato e controllato: se un giorno le pagine sparissero
        dal conteggio, questa guardia direbbe «zero colpevoli» senza aver aperto niente."""
        pagine = sorted(x for x in os.listdir(BASE) if x.endswith('.html'))
        self.assertGreaterEqual(len(pagine), 12,
                                'trovate solo %d pagine in deploy/: il lettore si e\' rotto, '
                                'non il prodotto' % len(pagine))
        accuse = []
        for nome in pagine:
            for n, riga in righe_che_mostrano_un_codice(_leggi(nome).splitlines()):
                accuse.append('%s:%d  %s' % (nome, n, riga))
        self.assertEqual(accuse, [],
                         'queste righe mostrano all\'utente un CODICE del server invece di '
                         'una frase: passale da fraseErrore(...) come tutte le altre.\n      '
                         + '\n      '.join(accuse))


class TestIlBonificoAManoDiceImportoEValutaVeri(unittest.TestCase):
    """R1 (21/10): «Lo pago io a mano» si preme PRIMA di un bonifico vero dalla banca, e la
    conferma dice quanto pagare. Scriveva «€» fisso e divideva l'importo per 100 per OGNI valuta
    (`auEur`): su un annuncio in yen, che non ha decimali, una cifra cento volte piu' piccola.
    Si formatta con `money(importo, valuta)` di app.js, che conosce i decimali di ogni valuta."""

    def test_nessuna_frase_del_pulsante_scrive_l_euro_fisso(self):
        html = _leggi('admin.html')
        for chiave in ('au_amano_conf', 'au_amano_ok'):
            frasi = re.findall(chiave + r':"([^"]*)"', html)
            self.assertEqual(len(frasi), 8, '%s: non e\' nelle 8 lingue' % chiave)
            for frase in frasi:
                self.assertNotIn('€', frase, '%s: «€» fisso nella frase: %s' % (chiave, frase))

    def test_il_pulsante_formatta_con_la_valuta_del_bonifico(self):
        html = _leggi('admin.html')
        corpo = re.search(r'async function pagoAMano\(.*?\n\}', html, re.S)
        self.assertIsNotNone(corpo, 'pagoAMano non si trova piu\'')
        self.assertNotIn('auEur(', corpo.group(0), 'il pulsante divide per 100 anche lo yen')
        self.assertIn('money(cents, valuta)', corpo.group(0))
        self.assertIn('money(d.importo_cents, d.valuta)', corpo.group(0))
        chiamate = [r for r in html.splitlines() if 'onclick="pagoAMano(' in r]
        self.assertEqual(len(chiamate), 1, 'il pulsante non si trova, o c\'e\' due volte')
        self.assertIn('d.payout.valuta', chiamate[0], 'il pulsante non passa la valuta')

    def test_f2_il_pulsante_c_e_anche_sul_bonifico_trattenuto(self):
        """(f2) 13/12, /code-review: il server accetta un 'trattenuto' tornato indietro tutto da
        Stripe, ma il pannello disegnava il pulsante solo su 'maturato': la strada c'era e
        nessuno poteva prenderla. Decide sempre il server (`_bonifico_a_mano`)."""
        html = _leggi('admin.html')
        chiamate = [r for r in html.splitlines() if 'onclick="pagoAMano(' in r]
        self.assertEqual(len(chiamate), 1, 'il pulsante non si trova, o c\'e\' due volte')
        self.assertIn("d.payout.stato==='trattenuto'", chiamate[0],
                      'sul bonifico trattenuto il pulsante non compare')
        self.assertIn("d.payout.stato==='maturato'", chiamate[0])


class TestIlRifiutoPerRuoloNonParlaDelBunker(unittest.TestCase):
    """23/12 (differential-review sulla cura dei ruoli): un operatore di supporto col bunker GIA'
    sbloccato premeva «Revoca» (o «Storna», «Lo pago io a mano», «Bonifico fatto»), il server
    rispondeva 403 'permesso_negato_ruolo' e la pagina scriveva «sblocca il Bunker»: un consiglio
    che non puo' funzionare. Il 403 del bunker si riconosce dal suo codice, non dal numero."""

    def test_i_quattro_gesti_riconoscono_il_403_del_bunker_dal_codice(self):
        html = _leggi('admin.html')
        for nome in ('stornaPenale', 'pagoAMano', 'bonificoFatto', 'verStato'):
            corpo = re.search(r'async function ' + nome + r'\(.*?\n\}', html, re.S)
            self.assertIsNotNone(corpo, nome)
            rami = [r for r in corpo.group(0).splitlines() if 'r.status===403' in r]
            self.assertEqual(len(rami), 1, nome)
            self.assertIn("d.errore==='bunker_richiesto'", rami[0], nome)

    def test_il_rifiuto_per_ruolo_ha_la_sua_frase_nelle_8_lingue(self):
        html = _leggi('admin.html')
        riga = [r for r in html.splitlines() if r.startswith('const fraseErrore =')]
        self.assertEqual(len(riga), 1)
        self.assertIn("'permesso_negato_ruolo'", riga[0])
        self.assertIn("T('no_ruolo')", riga[0])
        self.assertEqual(len(re.findall(r'\bno_ruolo:"[^"]+"', html)), 8)


class TestLaCancellazioneBloccataDicePerche(unittest.TestCase):
    """23/12 (`collaudi/admin_cancella_browser.js`, visto rosso col browser vero): un host con un
    ospite pagato in arrivo non si cancella, il server risponde coi motivi e i numeri, e la pagina
    scriveva «Residui rimasti:» VUOTO, cioe' «cancellato a meta'». I motivi si leggono dal motore
    (albero sintattico di fase156), non da una lista ricopiata: uno nuovo domani senza la sua
    frase fa diventare rossa questa guardia lo stesso giorno."""

    def test_ogni_motivo_del_blocco_ha_la_sua_frase_nelle_8_lingue(self):
        import ast
        with open(os.path.join(RADICE, 'fase156_erasure.py'), encoding='utf-8') as f:
            albero = ast.parse(f.read())
        fun = [n for n in ast.walk(albero)
               if isinstance(n, ast.FunctionDef) and n.name == 'obblighi_pendenti']
        self.assertEqual(len(fun), 1)
        motivi = {t.slice.value for n in ast.walk(fun[0]) if isinstance(n, ast.Assign)
                  for t in n.targets if isinstance(t, ast.Subscript)
                  and isinstance(t.value, ast.Name) and t.value.id == 'motivi'
                  and isinstance(t.slice, ast.Constant)}
        # il denominatore si dichiara (D18): se il lettore si rompe, non dice «tutto a posto»
        self.assertGreaterEqual(len(motivi), 5, sorted(motivi))
        html = _leggi('admin.html')
        m = re.search(r'const DEL_PERCHE=\{(.*?)\};', html, re.S)
        self.assertIsNotNone(m, 'la pagina non ha l\'elenco motivo -> frase del blocco')
        elenco = dict(re.findall(r"(\w+):'(\w+)'", m.group(1)))
        self.assertEqual(sorted(motivi - set(elenco)), [], 'motivi del server senza frase')
        for chiave in [elenco[c] for c in sorted(motivi)] + ['del_bloc', 'del_legge']:
            frasi = re.findall(r'\b' + chiave + r':"([^"]+)"', html)
            self.assertEqual(len(frasi), 8, '%s: non e\' nelle 8 lingue' % chiave)


class TestCR2bOgniRifiutoDeiBonificiAManoHaLaSuaFrase(unittest.TestCase):
    """CR2b (13/12). I due pulsanti dei bonifici a mano («Lo pago io a mano», «Bonifico fatto
    dalla banca») mostrano il perche' di un rifiuto da un elenco codice -> frase
    (AU_AMANO_PERCHE, AU_FATTO_PERCHE). Un codice nuovo del server che manca nell'elenco finisce
    nella frase generica: «doppio pagamento» e «Stripe risponde ma non sa» sarebbero usciti come
    «errore». I codici si leggono dal SERVER (albero sintattico di fase83), non da una lista
    ricopiata qui: un codice aggiunto domani fa diventare rossa questa guardia lo stesso giorno."""

    def _funzioni(self):
        import ast
        with open(os.path.join(RADICE, 'fase83_server.py'), encoding='utf-8') as f:
            albero = ast.parse(f.read())
        return ast, {n.name: n for n in ast.walk(albero) if isinstance(n, ast.FunctionDef)}

    def _elenco(self, html, nome):
        m = re.search(r'const ' + nome + r'=\{(.*?)\};', html, re.S)
        self.assertIsNotNone(m, nome + ' non si trova piu\' in admin.html')
        return dict(re.findall(r"(\w+):'(\w+)'", m.group(1)))

    def test_ogni_rifiuto_dei_due_pulsanti_ha_la_sua_frase_nelle_8_lingue(self):
        ast, fun = self._funzioni()
        fatto = set()                    # «bonifico fatto»: i rifiuti 404 e 409 (non i guasti 5xx)
        for n in ast.walk(fun['_admin_bonifico_fatto']):
            if (isinstance(n, ast.Return) and isinstance(n.value, ast.Tuple)
                    and isinstance(n.value.elts[0], ast.Constant)
                    and n.value.elts[0].value in (404, 409)
                    and isinstance(n.value.elts[1], ast.Dict)):
                corpo = n.value.elts[1]
                fatto |= {v.value for k, v in zip(corpo.keys, corpo.values)
                          if isinstance(k, ast.Constant) and k.value == 'errore'
                          and isinstance(v, ast.Constant)}
        amano = {n.value.value for n in ast.walk(fun['_bonifico_a_mano'])
                 if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)
                 and n.value.value}

        def _valori(nodo):                 # una costante, o le due strade di un `a if c else b`
            if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
                return {nodo.value}
            if isinstance(nodo, ast.IfExp):
                return _valori(nodo.body) | _valori(nodo.orelse)
            return set()
        # (f2) 13/12: `return codice` -- il codice sta in una variabile. Prima questo lettore la
        # saltava, e «contestazione_banca» sarebbe uscito al pannello come frase generica
        nomi = {n.value.id for n in ast.walk(fun['_bonifico_a_mano'])
                if isinstance(n, ast.Return) and isinstance(n.value, ast.Name)}
        for n in ast.walk(fun['_bonifico_a_mano']):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in nomi
                                                 for t in n.targets):
                amano |= _valori(n.value)
        amano.discard('')
        # il denominatore si dichiara (D18): se il lettore si rompe, non dice «tutto a posto»
        self.assertGreaterEqual(len(fatto), 5, sorted(fatto))
        self.assertGreaterEqual(len(amano), 5, sorted(amano))
        for nuovo in ('stripe_incerto', 'doppio_su_stripe', 'contestazione_banca'):
            self.assertIn(nuovo, fatto | amano, 'il lettore non vede i codici del server')
        html = _leggi('admin.html')
        for nome, codici in (('AU_FATTO_PERCHE', fatto), ('AU_AMANO_PERCHE', amano)):
            elenco = self._elenco(html, nome)
            mancano = sorted(codici - set(elenco))
            self.assertEqual(mancano, [], '%s: rifiuti del server senza la loro frase (uscirebbe '
                             'la frase generica): %s' % (nome, mancano))
            for codice in codici:
                frasi = re.findall(elenco[codice] + r':"([^"]+)"', html)
                self.assertEqual(len(frasi), 8, '%s -> %s: non e\' nelle 8 lingue'
                                 % (codice, elenco[codice]))

    def test_registro_dei_bonifici_illeggibile_ha_la_sua_frase_in_tutti_e_due(self):
        """Voce 351 (26/12): e' un 503, e la guardia qui sopra guarda solo i rifiuti. Ma chi sta
        per fare un bonifico dalla banca deve leggere «non pagarlo», non «errore»."""
        html = _leggi('admin.html')
        for nome in ('AU_FATTO_PERCHE', 'AU_AMANO_PERCHE'):
            frase = self._elenco(html, nome).get('registro_illeggibile')
            self.assertIsNotNone(frase, nome)
            self.assertEqual(8, len(re.findall(frase + r':"([^"]+)"', html)), nome)

    def test_ogni_rifiuto_per_un_rimborso_ha_la_sua_frase_nelle_8_lingue(self):
        """Voce 414 (28/12): questi codici li da' `_ospite_gia_rimborsato`, che la guardia dei due
        pulsanti qui sopra non legge."""
        ast, fun = self._funzioni()
        codici = {v.value for n in ast.walk(fun['_ospite_gia_rimborsato'])
                  if isinstance(n, ast.Dict) for k, v in zip(n.keys, n.values)
                  if isinstance(k, ast.Constant) and k.value == 'errore'}
        self.assertEqual({'stripe_non_risponde', 'fermato_da_una_guardia',
                          'ospite_rimborsato_in_parte'}, codici)
        html = _leggi('admin.html')
        elenco = self._elenco(html, 'AU_AMANO_PERCHE')
        for codice in codici:
            self.assertEqual(8, len(re.findall(elenco[codice] + r':"([^"]+)"', html)), codice)


class TestIlRimborsoDiCortesiaSiConfermaVedendoLaCifra(unittest.TestCase):
    """Voce 414, caso b08 (28/12). L'ospite ha riavuto una parte dal sito di Stripe: l'host ha la
    sua quota intera e la differenza la mettiamo noi, ma solo se chi gestisce ha LETTO quanto. La
    funzione vera della pagina si ESEGUE (node) con risposte finte del server."""

    SEGNI = ('{E}', '{R}', '{D}', '{r}')

    def _esegui(self, lingua, risposte, si):
        node = shutil.which('node')
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        html = _leggi('admin.html')
        testi = html[html.index('const TR={'):html.index('const SUPP=')]
        inizio = html.index('async function pagoAMano(')
        prova = """
%s
const LANG = '%s', T = k => TR[LANG][k], st = {textContent: ''}, API = '';
const document = {getElementById: () => st}, bunkerAttivo = () => true, key = () => 'k';
const bunkerHdr = h => h, money = (c, v) => '<' + c + ' ' + v + '>', auditApri = async () => {};
const fraseErrore = c => 'GENERICA ' + c, codRete = String;
const risposte = %s, si = %s, domande = [], mandati = [];
const confirm = t => { domande.push(t); return si.shift(); };
const fetchTempo = async (u, o) => { mandati.push(JSON.parse(o.body)); const [s, d] = risposte.shift();
  return {status: s, json: async () => d}; };
%s
(async () => { await pagoAMano('rif1', 17400, 'JPY');
  console.log(JSON.stringify([domande, mandati, st.textContent])); })();
""" % (testi, lingua, json.dumps(risposte), json.dumps(si),
            html[inizio:html.index('async function bonificoFatto(', inizio)])
        with tempfile.TemporaryDirectory() as cartella:      # troppo lungo per `node -e`
            copione = os.path.join(cartella, 'prova.js')
            with io.open(copione, 'w', encoding='utf-8') as f:
                f.write(prova)
            esito = subprocess.run([node, copione], capture_output=True, text=True,  # nosec B603  # noqa: S603
                                   encoding='utf-8', timeout=60)
        return json.loads(esito.stdout or '[null, null, null]') + [esito.stderr[-600:]]

    @staticmethod
    def _parte(nostri):
        return [409, {'errore': 'ospite_rimborsato_in_parte', 'nostri_cents': nostri,
                      'restano_cents': 17400 - nostri, 'importo_cents': 17400, 'valuta': 'JPY'}]

    FATTO = [200, {'importo_cents': 17400, 'valuta': 'JPY'}]

    # se ha sbagliato l'host la differenza non e' nostra (voce 421): va detto prima del si'
    COLPA_DELL_HOST = {
        'it': "Se il rimborso è per colpa dell'host, NON confermare.",
        'en': "If the refund is the host's fault, do NOT confirm.",
        'es': 'Si el reembolso es por culpa del anfitrión, NO confirmes.',
        'fr': "Si le remboursement est dû à une faute de l'hôte, NE confirmez PAS.",
        'de': 'Wenn der Gastgeber an der Erstattung schuld ist, NICHT bestätigen.',
        'pt': 'Se o reembolso for por culpa do anfitrião, NÃO confirmes.',
        'ja': '返金の原因がホストにある場合は、確認しないでください。',
        'zh': '如果退款是房东的过错造成的，请勿确认。'}

    def test_si_legge_la_cifra_in_ogni_lingua_e_solo_quella_si_conferma(self):
        for lingua, avviso in self.COLPA_DELL_HOST.items():
            with self.subTest(lingua):
                domande, mandati, stato, err = self._esegui(
                    lingua, [self._parte(17300), self.FATTO], [True, True])
                self.assertEqual([{'riferimento': 'rif1'},
                                  {'riferimento': 'rif1', 'confermo_nostri_cents': 17300}],
                                 mandati, err)
                self.assertEqual(2, len(domande))
                for pezzo in ('<17400 JPY>', '<100 JPY>', '<17300 JPY>', 'rif1', avviso):
                    self.assertIn(pezzo, domande[1])
                for segno in self.SEGNI + ('€', 'undefined'):
                    self.assertNotIn(segno, domande[1])
                self.assertTrue(stato.startswith('✅'), stato)

    def test_chi_dice_di_no_non_manda_niente_e_legge_perche(self):
        domande, mandati, stato, err = self._esegui('it', [self._parte(100)], [True, False])
        self.assertEqual((2, [{'riferimento': 'rif1'}]), (len(domande), mandati), err)
        self.assertTrue(stato.startswith('❌'), stato)
        self.assertIn('la differenza che metteremmo noi non è stata confermata', stato)
        for guasto in ('GENERICA', 'undefined', 'ospite_rimborsato_in_parte'):
            self.assertNotIn(guasto, stato)

    def test_se_la_cifra_cambia_si_chiede_di_nuovo_quella_nuova(self):
        domande, mandati, stato, err = self._esegui(
            'it', [self._parte(100), self._parte(350), self.FATTO], [True, True, True])
        self.assertEqual([None, 100, 350], [m.get('confermo_nostri_cents') for m in mandati], err)
        self.assertIn('<350 JPY>', domande[2])
        self.assertTrue(stato.startswith('✅'), stato)

    def test_ogni_altro_rifiuto_non_chiede_nessuna_conferma(self):
        for codice in ('fermato_da_una_guardia', 'stripe_non_risponde', 'garanzia_aperta'):
            with self.subTest(codice):
                domande, mandati, stato, err = self._esegui(
                    'it', [[409, {'errore': codice}]], [True, True])
                self.assertEqual((1, 1), (len(domande), len(mandati)), err)
                self.assertTrue(stato.startswith('❌'), stato)


class TestQuelloCheArrivaDaFuoriNonEntraNellaPagina(unittest.TestCase):
    """Voce 313. La lingua arriva dall'indirizzo, dalla memoria del browser o da un menu; il nome
    dell'altro portale da un menu. Le funzioni VERE delle pagine si eseguono (node) con valori
    che nessun menu ha: nella pagina deve finire solo qualcosa di nostro."""

    # le prime tre le ha OGNI oggetto JavaScript di suo: `T[u]` le trova anche se non sono lingue
    CATTIVE = ('constructor', 'toString', '__proto__', '"><img src=x onerror=alert(1)>', '')
    # pagina -> (funzione che sceglie, dizionario da cui sceglie)
    CHI_SCEGLIE = {'grazie.html': ('lingua', 'T'), 'annullato.html': ('lingua', 'T'),
                   'privacy.html': ('scegliLingua', 'CORNICE'),
                   'termini.html': ('scegliLingua', 'CORNICE')}

    def _node(self, copione):
        node = shutil.which('node')
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        with tempfile.TemporaryDirectory() as cartella:
            percorso = os.path.join(cartella, 'prova.js')
            with io.open(percorso, 'w', encoding='utf-8') as f:
                f.write(copione)
            esito = subprocess.run([node, percorso], capture_output=True, text=True,  # nosec B603  # noqa: S603
                                   encoding='utf-8', timeout=60)
        self.assertEqual(0, esito.returncode, esito.stderr[-600:])
        return json.loads(esito.stdout)

    @staticmethod
    def _funzione(html, nome):
        """Il testo di una funzione della pagina: dalla sua riga alla prima graffa a inizio riga."""
        inizio = html.index(nome)
        return html[inizio:html.index('\n}', inizio) + 2]

    def _scelte(self, pagina, cattive):
        """Che lingua sceglie la pagina: (dall'indirizzo, dalla memoria, dal browser) per ogni valore."""
        nome, diz = self.CHI_SCEGLIE[pagina]
        html = _leggi(pagina)
        inizio = html.index('const %s = {' % diz)
        return self._node("""
%s
%s
let indirizzo = '', memoria = null, browser = 'en';
const location = {get search(){ return '?lang=' + encodeURIComponent(indirizzo); }};
const localStorage = {getItem: () => memoria};
Object.defineProperty(globalThis, 'navigator',
                      {configurable: true, value: {get language(){ return browser; }}});
const prova = (u, m, b) => { indirizzo = u; memoria = m; browser = b; return %s(); };
console.log(JSON.stringify([Object.keys(%s), %s.map(c => [prova(c, null, 'de-DE'),
                                                         prova('', c, 'de-DE'), prova('', null, c)])]));
""" % (html[inizio:html.index('\n};', inizio) + 3], self._funzione(html, 'function %s()' % nome),
       nome, diz, json.dumps(cattive)))

    def test_una_lingua_che_non_e_nostra_non_viene_scelta(self):
        for pagina in self.CHI_SCEGLIE:
            lingue, scelte = self._scelte(pagina, self.CATTIVE)
            self.assertEqual(8, len(lingue), pagina)
            for cattiva, trovate in zip(self.CATTIVE, scelte):
                with self.subTest(pagina=pagina, valore=cattiva):
                    self.assertEqual(['de', 'de', 'en'], trovate)

    def test_ogni_lingua_nostra_viene_scelta_da_dovunque_arrivi(self):
        for pagina in self.CHI_SCEGLIE:
            lingue, _ = self._scelte(pagina, [])
            for lingua, trovate in zip(lingue, self._scelte(pagina, lingue)[1]):
                with self.subTest(pagina=pagina, lingua=lingua):
                    self.assertEqual([lingua] * 3, trovate)

    def _home(self, chiesta):
        """`caricaI18N` della home: (LANG, lingua del documento, link ai contatti, memoria, chiamata)."""
        html = _leggi('index.html')
        supp = re.search(r'^const SUPP = .*$', html, re.M).group(0)
        return self._node("""
%s
let LANG = 'fr', I18N = null; const chiamate = [], salvate = [], piede = {href: ''};
const document = {documentElement: {lang: ''}, getElementById: () => piede};
const localStorage = {setItem: (k, v) => salvate.push(v)};
const api = async u => { chiamate.push(u); return {}; }, applicaTraduzioni = () => {};
%s
caricaI18N(%s).then(() => console.log(JSON.stringify(
  [LANG, document.documentElement.lang, piede.href, salvate, chiamate])));
""" % (supp, self._funzione(html, 'async function caricaI18N('), json.dumps(chiesta)))

    def test_la_home_scrive_solo_una_lingua_nostra(self):
        for chiesta, attesa in [(c, 'fr') for c in self.CATTIVE] + [('ja', 'ja'), ('it', 'it')]:
            with self.subTest(chiesta):
                self.assertEqual([attesa, attesa, '/contatti?lang=' + attesa, [attesa],
                                  ['/api/i18n?lang=' + attesa]], self._home(chiesta))

    def _confronto(self, ota):
        """Il pulsante del confronto prezzi nel pannello dell'host: che cosa scrive nella pagina."""
        html = _leggi('host.html')
        inizio = html.index("document.getElementById('btnTrasp').onclick")
        return self._node("""
const window = globalThis;
%s
const escH = window.BV.esc, authHeaders = () => ({}), T = k => k, fraseErrore = String;
const cose = {tr_prezzo: {value: '100'}, tr_ota: {value: %s}, msgTrasp: {}, btnTrasp: {}};
const getJson = async () => ({scenario_nostro: {host_netto_cents: 9000},
  scenario_ota: {host_netto_cents: 8000}, guadagno_extra_host_cents: 1000});
{ const document = {getElementById: id => cose[id]};
%s
}
cose.btnTrasp.onclick().then(() => console.log(JSON.stringify(cose.msgTrasp.innerHTML)));
""" % (_leggi('app.js'), json.dumps(ota), html[inizio:html.index('\n};', inizio) + 3]))

    def test_il_nome_dell_altro_portale_si_scrive_come_testo(self):
        self.assertIn(' booking ', self._confronto('booking'))
        scritto = self._confronto('<img src=x onerror=alert(1)>')
        self.assertNotIn('<img', scritto)
        self.assertIn('&lt;img', scritto)
        self.assertIn('80.00', scritto)

    def _nessuno_vicino(self, raggio):
        """La frase della ricerca qui vicino che non trova case: che cosa scrive nella pagina."""
        html = _leggi('index.html')
        inizio = html.rindex('ris.innerHTML = `', 0, html.index("t('nessun_raggio_pre')"))
        return self._node("""
const window = globalThis;
%s
const esc = window.BV.esc, t = k => k, ris = {};
{ const document = {getElementById: () => ({value: %s})};
%s
}
console.log(JSON.stringify(ris.innerHTML));
""" % (_leggi('app.js'), json.dumps(raggio), html[inizio:html.index('</div>`;', inizio) + 8]))

    def test_i_chilometri_della_ricerca_si_scrivono_come_testo(self):
        self.assertIn(' 25 km', self._nessuno_vicino('25'))
        scritto = self._nessuno_vicino('<img src=x onerror=alert(1)>')
        self.assertNotIn('<img', scritto)
        self.assertIn('&lt;img', scritto)


class TestOgniBonificoColSuoDettaglio(unittest.TestCase):
    """Voce 307. L'host legge ogni bonifico: quale prenotazione, quanto, quando e' partito, a che
    punto e'. Le funzioni vere di `host.html` si ESEGUONO (node, con `app.js` vero) e le risposte
    del server sono finte; la pagina intera la guarda `collaudi/esame_bonifici_host.py`."""

    LINGUE = ('it', 'en', 'es', 'fr', 'de', 'pt', 'ja', 'zh')
    # il 3 gennaio a mezzanotte UTC: a Los Angeles e' ancora il 2, e la banca lavora per giorni
    ARRIVO = 1798934400

    def _esegui(self, lingua, corpo, fuso='Europe/Rome'):
        node = shutil.which('node')
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        html = _leggi('host.html')
        prova = """
const window = {}; %s
const BV = window.BV; %s
let LANG = '%s'; const T = k => BV.t(TR, LANG, k), escH = BV.esc, fmt = BV.money;
const fraseErrore = c => BV.fraseErrore(c, LANG), authHeaders = () => ({'X-Host-Token': 't'});
// una pagina ridotta all'osso: ogni nodo ricorda che cosa ci si scrive, e un elenco i suoi riquadri
const nodi = {}, chieste = []; let risponde = () => ({});
function nodo() {
  let h = ''; const n = {style: {}, value: '', open: false, figli: []};
  Object.defineProperty(n, 'innerHTML', {get: () => h, set: v => { h = v;
    n.figli = [...v.matchAll(/<details class="bonUno"/g)].map(() => ({open: false, lastElementChild: nodo()})); }});
  n.querySelectorAll = () => n.figli; return n;
}
const document = {getElementById: id => nodi[id] || (nodi[id] = nodo())};
const getJson = async p => { chieste.push(p); return risponde(p); };
%s
const testo = h => h.replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ').trim();
(async () => { console.log(JSON.stringify(await (async () => { %s })())); })();
""" % (_leggi('app.js'), html[html.index('const TR = {'):html.index('const SUPP = ')], lingua,
            html[html.index('async function caricaPayout('):html.index('async function caricaRichieste(')],
            corpo)
        with tempfile.TemporaryDirectory() as cartella:      # troppo lungo per `node -e`
            copione = os.path.join(cartella, 'prova.js')
            with io.open(copione, 'w', encoding='utf-8') as f:
                f.write(prova)
            esito = subprocess.run([node, copione], capture_output=True, text=True,  # nosec B603  # noqa: S603
                                   encoding='utf-8', timeout=60, env=dict(os.environ, TZ=fuso))
        self.assertEqual('', esito.stderr[-900:])
        return json.loads(esito.stdout)

    # il 31 dicembre in tutti e due i fusi delle prove
    PARTENZA = 1798711200
    PASSATO, LONTANO = 1600000000, 4102444800       # una data gia' passata (2020) e una no (2100)

    def _uno(self, da_noi='pagato', a_mano=False, valuta='EUR', aspetta='', **stripe):
        """La risposta del server su un bonifico; `stripe` = i campi che dice Stripe (nessuno: non gli si chiede)."""
        b = {'riferimento': 'abcd1234ef', 'codice': 'BVIP-ABCD-1234', 'alloggio': 'Casa al mare',
             'check_in': '2026-12-20', 'check_out': '2026-12-23', 'importo_cents': 17400,
             'valuta': valuta, 'stato': da_noi, 'ts': self.PARTENZA, 'a_mano': a_mano,
             'penale_resa': False, 'aspetta': aspetta}
        s = dict({'stato': 'in_viaggio', 'numero': 'tr_1', 'nel_saldo': False, 'importo_cents': 17400,
                  'valuta': valuta, 'partito_ts': self.PARTENZA, 'arrivo_ts': 0}, **stripe) if stripe else None
        return {'bonifico': b, 'stripe': s, 'combacia': True if s else None}

    def test_ogni_caso_ha_la_sua_frase_in_ogni_lingua(self):
        casi = {'non pagato': self._uno('in_attesa'), 'maturato': self._uno('maturato'),
                'aspetta la partita iva': self._uno('maturato', aspetta='partita_iva'),
                'aspetta il conto': self._uno('maturato', aspetta='conto'),
                'aspetta la verifica': self._uno('maturato', aspetta='verifica'),
                'aspetta i dati fiscali': self._uno('maturato', aspetta='dati_fiscali'),
                'aspetta noi': self._uno('maturato', aspetta='a_mano'),
                'lo controlliamo noi': self._uno('maturato', aspetta='controllo'),
                'Stripe controlla il conto': self._uno('maturato', aspetta='stripe_controlla'),
                'il conto non si sa': self._uno('maturato', aspetta='non_lo_so'),
                'fallito, forse rifatto': self._uno(stato='forse_ripartito'),
                'fermo': self._uno('trattenuto'), 'pagato a mano': self._uno('pagato', a_mano=True),
                'nel saldo': self._uno(nel_saldo=True),
                'in viaggio': self._uno(stato='in_viaggio', arrivo_ts=self.LONTANO),
                'doveva arrivare': self._uno(stato='in_viaggio', arrivo_ts=self.PASSATO),
                'su un altro conto': self._uno(stato='altro_conto'),
                'arrivato': self._uno(stato='arrivato', arrivo_ts=self.PASSATO),
                'fallito': self._uno(stato='fallito', arrivo_ts=self.PASSATO),
                'stornato': self._uno(stato='stornato'), 'non si sa': self._uno(stato=''),
                'non si sa, senza numeri': dict(self._uno(), stripe={'stato': ''})}
        for lingua in self.LINGUE:
            frasi = self._esegui(lingua, 'const c = %s; const f = {}; for (const k in c) '
                                 'f[k] = [fraseBonifico(c[k].bonifico, c[k].stripe), testo(bonDettaglio(c[k]))];'
                                 ' return f;' % json.dumps(casi))
            with self.subTest(lingua):
                self.assertEqual(frasi['non si sa'][0], frasi['non si sa, senza numeri'][0])
                sole = {k: v[0] for k, v in frasi.items() if k != 'non si sa, senza numeri'}
                self.assertEqual(len(sole), len(set(sole.values())), sole)      # nessuna frase per due casi
                for nome, (frase, intero) in frasi.items():
                    self.assertTrue(frase.strip(), nome)
                    self.assertTrue(intero.startswith(frase), nome)
                    for guasto in ('undefined', 'null', 'NaN', 'Invalid', 'bon_', 'in_viaggio'):
                        self.assertNotIn(guasto, intero, nome)

    def test_a_mano_la_frase_segue_a_che_punto_e(self):
        """Pagato a mano non vuol dire per sempre «lo paghiamo noi»: se poi si ferma e' fermo, se e'
        fatto e' fatto. E il giorno dell'arrivo previsto non e' ancora un ritardo."""
        oggi = int(time.time()) // 86400 * 86400
        casi = [self._uno('trattenuto', a_mano=True), self._uno('in_transito', a_mano=True),
                self._uno('pagato', a_mano=True), self._uno('in_transito', stato='in_viaggio', arrivo_ts=oggi),
                self._uno('in_transito', stato='in_viaggio', arrivo_ts=oggi - 2 * 86400)]
        frasi, testi = self._esegui('it', 'return [%s.map(d => fraseBonifico(d.bonifico, d.stripe)), ["bon_f_trat",'
                                    ' "bon_a_mano", "bon_a_mano_ok", "bon_f_via", "bon_f_passata"].map(T)];'
                                    % json.dumps(casi))
        self.assertEqual(testi, frasi)

    def test_la_penale_che_torna_non_e_una_prenotazione_senza_casa(self):
        righe = self._elenco("""risponde = () => pagina(1, 1); await caricaBonifici(1);
  return [testo(document.getElementById('bon_lista').innerHTML), T('bon_penale')];""", penale_resa=True, alloggio='',
                             check_in='', check_out='', stato='maturato', aspetta='a_mano')
        self.assertTrue(righe[0].startswith(righe[1] + ' € 174.00 BVIP-0000 '), righe)

    def test_le_otto_lingue_dicono_cose_diverse(self):
        # una chiave mancante in una lingua cade sull'inglese: qui si vede
        chiavi = ['bon_apri', 'bon_cerca', 'bon_nessuno', 'bon_f_mat', 'bon_f_trat', 'bon_a_mano',
                  'bon_f_boh', 'bon_f_saldo', 'bon_f_via', 'bon_f_arr', 'bon_f_fal', 'bon_f_sto',
                  'bon_l_str', 'bon_l_par', 'bon_l_arr', 'bon_l_num', 'bon_l_agg', 'bon_diverso',
                  'bon_p_iva', 'bon_p_conto', 'bon_p_ver', 'bon_p_dati', 'bon_a_mano_ok', 'bon_f_conto',
                  'bon_f_passata', 'bon_penale', 'bon_p_str', 'bon_p_boh', 'bon_f_rif', 'bon_p_noi']
        testi = {n: self._esegui(n, 'return %s.map(T);' % json.dumps(chiavi)) for n in self.LINGUE}
        for i, chiave in enumerate(chiavi):
            with self.subTest(chiave):
                self.assertEqual(8, len({testi[n][i] for n in self.LINGUE}), [testi[n][i] for n in self.LINGUE])

    def test_i_numeri_sono_quelli_di_stripe_e_lo_yen_non_ha_centesimi(self):
        d = self._uno(valuta='JPY', arrivo_ts=self.ARRIVO)
        for fuso in ('America/Los_Angeles', 'Asia/Tokyo'):
            t = self._esegui('it', 'return testo(bonDettaglio(%s));' % json.dumps(d), fuso)
            with self.subTest(fuso):
                self.assertEqual(2, t.count('¥ 17400'), t)          # la nostra cifra e quella di Stripe
                self.assertIn('3 gennaio 2027', t)                 # il giorno della banca, da ogni fuso
                self.assertIn('tr_1', t)
                self.assertRegex(t, r'31 dicembre 2026[^0-9]+\d\d:\d\d')     # la partenza ha anche l'ora

    def test_una_cifra_diversa_da_quella_di_stripe_si_vede(self):
        d = dict(self._uno(importo_cents=17000), combacia=False)
        t = self._esegui('it', 'return [testo(bonDettaglio(%s)), T("bon_diverso"), testo(bonDettaglio(%s))];'
                         % (json.dumps(d), json.dumps(dict(d, combacia=None))))
        self.assertIn('€ 174.00', t[0])
        self.assertIn('€ 170.00', t[0])
        self.assertIn(t[1], t[0])
        self.assertNotIn(t[1], t[2])

    ELENCO = """const uno = %s; const pagina = (n, tot) => ({bonifici: Array.from({length: n}, (_, i) =>
  ({...uno, riferimento: 'rif' + i, codice: 'BVIP-000' + i})), totale: tot, page: 1, pagine: Math.ceil(tot / 10), limit: 10});
"""

    def _elenco(self, corpo, lingua='it', **uno):
        return self._esegui(lingua, self.ELENCO % json.dumps(dict(self._uno()['bonifico'], **uno)) + corpo)

    def test_un_guasto_non_sembra_nessun_incasso(self):
        rotto, vuoto, cerca = self._elenco("""
  const box = document.getElementById('bon_lista'), esiti = [];
  risponde = () => ({errore: 'service_unavailable', _http: 503}); await caricaBonifici(1); esiti.push(testo(box.innerHTML));
  risponde = () => pagina(0, 0); await caricaBonifici(1); esiti.push(testo(box.innerHTML));
  document.getElementById('bon_cerca').value = 'BVIP-ZZ'; await caricaBonifici(1); esiti.push(testo(box.innerHTML));
  return esiti;""")
        self.assertTrue(rotto.startswith('⚠️'), rotto)
        self.assertEqual('Nessun incasso ancora.', vuoto)
        self.assertNotIn(cerca, (rotto, vuoto, ''))

    def test_l_elenco_dice_quale_prenotazione_quanto_e_a_che_punto(self):
        t, crudo, chieste = self._elenco("""
  risponde = () => pagina(2, 12); document.getElementById('bon_cerca').value = ' BVIP-A5 & ';
  await caricaBonifici(1); const h = document.getElementById('bon_lista').innerHTML;
  return [testo(h), h, chieste];""", alloggio='<img src=x onerror=alert(1)>', stato='trattenuto')
        for pezzo in ('BVIP-0000', 'BVIP-0001', '€ 174.00', '20 dic 2026', '23 dic 2026', 'Fermo', '1 di 2'):
            self.assertIn(pezzo, t)
        self.assertNotIn('<img', crudo)
        self.assertEqual(['/api/host/bonifici?page=1&cerca=BVIP-A5%20%26'], chieste)

    def test_il_dettaglio_si_chiede_solo_aprendolo_e_l_errore_sta_li(self):
        prima, dopo, rotto, chieste = self._elenco("""
  risponde = () => pagina(2, 2); await caricaBonifici(1); chieste.length = 0;
  const [a, b] = document.getElementById('bon_lista').figli; const prima = [a, b].map(x => x.lastElementChild.innerHTML);
  risponde = () => (%s); a.open = true; await a.ontoggle(); a.open = false; await a.ontoggle();
  risponde = () => ({errore: 'rete_lenta'}); b.open = true; await b.ontoggle();
  return [prima, testo(a.lastElementChild.innerHTML), testo(b.lastElementChild.innerHTML), chieste];"""
                                                    % json.dumps(self._uno(nel_saldo=True)))
        self.assertEqual(['', ''], prima)
        self.assertIn('€ 174.00', dopo)
        self.assertTrue(rotto.startswith('⚠️'), rotto)
        self.assertEqual(['/api/host/bonifico?rif=rif0', '/api/host/bonifico?rif=rif1'], chieste)

    def test_riaperto_non_si_richiede_ma_quello_che_non_si_e_letto_si(self):
        # un bonifico pronto e non partito dice «riprova piu' tardi» o «lo leggi qui appena abbiamo finito»
        chieste = self._elenco("""
  risponde = () => pagina(6, 6); await caricaBonifici(1); chieste.length = 0;
  const righe = document.getElementById('bon_lista').figli, esiti = [%s, %s, %s, {errore: 'rete_lenta'}, %s, %s];
  for (const [i, det] of righe.entries()) { risponde = () => esiti[i];
    for (let volta = 0; volta < 3; volta++) { det.open = true; await det.ontoggle(); det.open = false; await det.ontoggle(); } }
  return chieste;""" % (json.dumps(self._uno(stato='arrivato')), json.dumps(self._uno('trattenuto')),
                        json.dumps(self._uno(stato='')), json.dumps(self._uno('maturato', aspetta='non_lo_so')),
                        json.dumps(self._uno('maturato', aspetta='controllo'))))
        self.assertEqual([1, 1, 3, 3, 3, 3],
                         [chieste.count('/api/host/bonifico?rif=rif%d' % i) for i in range(6)])

    def test_le_frasi_non_dicono_piu_di_quello_che_sappiamo(self):
        """L'altro versamento puo' essere partito PRIMA di quello fallito. E mentre controlliamo i conti
        puo' mancare anche altro (il conto Stripe, la partita IVA): «non devi fare niente» sarebbe falso."""
        for lingua, poi, niente in (('it', 'dopo', 'niente'), ('en', 'afterwards', 'need to'),
                                    ('es', 'después', 'nada'), ('fr', 'ensuite', 'rien'),
                                    ('de', 'danach', 'nichts'), ('pt', 'depois', 'nada'),
                                    ('ja', 'そのあと', '必要ありません'), ('zh', '之后', '无需')):
            rifatto, noi = self._esegui(lingua, 'return [T("bon_f_rif"), T("bon_p_noi")];')
            with self.subTest(lingua):
                self.assertNotIn(poi, rifatto)
                self.assertNotIn(niente, noi)

    def test_una_pagina_che_non_c_e_piu_porta_all_ultima_e_non_gira_in_tondo(self):
        chieste, dentro, storta = self._elenco("""
  const box = document.getElementById('bon_lista'); let giri = 0;
  risponde = p => p.includes('page=3&') ? pagina(0, 12) : pagina(2, 12); await caricaBonifici(3);
  const chi = chieste.slice(), dentro = testo(box.innerHTML);
  risponde = () => { if (++giri > 20) throw new Error('gira in tondo'); return pagina(0, 12); }; await caricaBonifici(2);
  return [chi, dentro, testo(box.innerHTML)];""")
        self.assertEqual(['/api/host/bonifici?page=%d&cerca=' % n for n in (3, 2)], chieste)
        self.assertIn('BVIP-0001', dentro)
        self.assertTrue(storta.startswith('⚠️'), storta)      # ci sono, e non si vedono: e' un guasto

    def test_una_risposta_in_ritardo_non_copre_quella_giusta(self):
        # si scrive ancora mentre la prima ricerca e' in viaggio; poi si esce, e un altro host entra
        finale, uscito, aperto = self._elenco("""
  const box = document.getElementById('bon_lista'), attese = []; risponde = () => new Promise(r => attese.push(r));
  const uno1 = caricaBonifici(1), due = caricaBonifici(1);
  attese[1](pagina(1, 1)); await due; attese[0](pagina(0, 0)); await uno1; const finale = testo(box.innerHTML);
  document.getElementById('bon_box').open = true; const tre = caricaBonifici(1); chiudiBonifici();
  attese[2](pagina(1, 1)); await tre;
  return [finale, box.innerHTML, document.getElementById('bon_box').open];""")
        self.assertIn('BVIP-0000', finale)
        self.assertEqual(('', False), (uscito, aperto))

    def test_il_riepilogo_scrive_gli_importi_nella_loro_moneta(self):
        t = self._esegui('it', """risponde = () => ({payout: {JPY: {pagato: 17400}, EUR: {maturato: 16001}}});
  await caricaPayout(); return testo(document.getElementById('payout_lista').innerHTML);""")
        self.assertIn('¥ 17400', t)
        self.assertIn('€ 160.01', t)

    def test_i_pezzi_sono_collegati_alla_pagina(self):
        html = _leggi('host.html')
        card = html[html.index('id="cardPayout"'):html.index('id="cardCarta"')]
        for pezzo in ('<details id="bon_box"', 'id="bon_cerca"', 'for="bon_cerca"', 'id="bon_lista"'):
            self.assertIn(pezzo, card)
        uscita = html[html.index('function aggiornaAuthUI('):html.index('function stessoHost(')
                      if 'function stessoHost(' in html else html.index('async function verificaSessione(')]
        self.assertIn('chiudiBonifici()', uscita)
        for lingua, falso in (('it', 'fine soggiorno'), ('en', 'end of stay'), ('es', 'final de la estancia'),
                              ('fr', 'fin de séjour'), ('de', 'Ende des Aufenthalts'),
                              ('pt', 'fim da estadia'), ('ja', '滞在終了後'), ('zh', '入住结束后')):
            with self.subTest(lingua):      # i soldi partono dopo l'arrivo, non a fine soggiorno
                self.assertNotIn(falso, self._esegui(lingua, 'return T("pay_p");'))


if __name__ == '__main__':
    unittest.main()
