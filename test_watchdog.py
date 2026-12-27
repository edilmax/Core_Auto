"""Collaudo WATCHDOG / AUTO-DIAGNOSI (fase178) — il sistema nervoso.

Kimi-NTU: Testare (ogni guasto simulato fa scattare l'allarme giusto), Isolare (read-only,
nessun dato toccato), Verificare (verdetto deterministico), Scalare (soglie da config).
Invarianti:
  1. sistema SANO -> ok=True, zero allarmi;
  2. catena hash MANOMESSA -> allarme 'catena' critico (riga puntata);
  3. backup VECCHIO oltre soglia -> allarme 'backup'; ASSENTE -> critico;
  4. disco oltre soglia -> allarme 'disco' (critico >=95%);
  5. un DB atteso SPARITO -> allarme 'db_mancanti' critico;
  6. uptime ko -> allarme 'uptime' critico;
  7. l'endpoint admin /api/admin/diagnosi e' READ-ONLY (nessuna riga nuova da nessuna
     parte) e richiede auth.
"""
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess  # nosec B404 - esegue una shell POSIX su righe di uno script NOSTRO, mai input esterno
import sys
import tempfile
import time
import unittest

import fase178_watchdog as wd
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase177_financial_controller import crea_financial_controller
from test_gatekeeper import server_a_riposo


class TestValutaPura(unittest.TestCase):
    def test_sano(self):
        r = wd.valuta({"uptime_ok": True, "catena": {"ok": True, "righe": 3},
                       "eta_backup_sec": 3600, "disco_pct": 40,
                       "db_presenti": ["finanza", "catalogo"]},
                      db_attesi=["finanza", "catalogo"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["allarmi"], [])

    def test_uptime_ko(self):
        r = wd.valuta({"uptime_ok": False})
        self.assertFalse(r["ok"])
        self.assertEqual(r["allarmi"][0]["cod"], "uptime")
        self.assertEqual(r["allarmi"][0]["grav"], "critico")

    def test_catena_manomessa(self):
        r = wd.valuta({"catena": {"ok": False, "seq_rotta": 7}})
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("catena", cod)
        self.assertIn("7", [a["msg"] for a in r["allarmi"]][cod.index("catena")])

    def test_backup_vecchio_e_assente(self):
        r = wd.valuta({"eta_backup_sec": 20 * 3600}, max_eta_backup_sec=8 * 3600)
        self.assertEqual([a["cod"] for a in r["allarmi"]], ["backup"])
        self.assertEqual(r["allarmi"][0]["grav"], "avviso")
        r2 = wd.valuta({"eta_backup_sec": None})
        self.assertEqual(r2["allarmi"][0]["grav"], "critico")

    def test_disco(self):
        self.assertTrue(wd.valuta({"disco_pct": 84}, max_disco_pct=85)["ok"])
        self.assertEqual(wd.valuta({"disco_pct": 88}, max_disco_pct=85)["allarmi"][0]["grav"],
                         "avviso")
        self.assertEqual(wd.valuta({"disco_pct": 96}, max_disco_pct=85)["allarmi"][0]["grav"],
                         "critico")

    def test_db_mancanti(self):
        r = wd.valuta({"db_presenti": ["catalogo"]}, db_attesi=["catalogo", "finanza"])
        self.assertEqual(r["allarmi"][0]["cod"], "db_mancanti")
        self.assertIn("finanza", r["allarmi"][0]["msg"])


class TestBattitoDelGuardiano(unittest.TestCase):
    """SE IL GUARDIANO DEI SOLDI SMETTE DI BATTERE, NESSUNO SE NE ACCORGE.

    `fase186_guardiano` gira in un thread daemon e confronta i nostri conti con Stripe una
    volta al giorno. Misurato sui log del VPS il 2026-08-15: batte davvero, alle 20:26, a 24
    ore esatte. Ma se quel thread morisse, o il tick smettesse, i log semplicemente
    TACEREBBERO -- e il silenzio somiglia alla pace. Nessuno grida sull'ASSENZA.

    E' il buco che l'industria chiama «dead man's switch», e la logica e' rovesciata rispetto
    a un allarme normale: invece di gridare quando qualcosa va storto, si grida quando un
    segnale ATTESO non arriva. Il lavoro lascia un battito alla fine di ogni giro; se il
    battito non arriva entro il tempo previsto, scatta l'allarme.

    ⛔ Il segnale va lasciato ALLA FINE e SOLO SE il giro e' riuscito: se il guardiano muore a
    meta', non deve restare un battito che dice «sto bene».

    LA SOGLIA E' 25 ORE, NON 24, e non e' un numero scelto a occhio: le fonti prescrivono
    «intervallo + grazia» (24h + 1h) proprio per non gridare su un ritardo normale. Un allarme
    che grida per niente viene spento da chi lo riceve -- regola ferrea 10, che considera il
    falso allarme grave quanto quello mancato.

    Sta qui e non altrove perche' `watchdog.sh` gira gia' ogni 10 minuti sul VPS (crontab
    misurato il 2026-08-15), grida gia' su Telegram, ha gia' l'anti-spam, e passa gia'
    `--dati` sulla cartella dove il battito viene scritto. Non serve un impianto nuovo:
    serve un anello.
    """

    def test_un_battito_FRESCO_non_fa_gridare_nessuno(self):
        """L'altra direzione (D18 punto 2): a macchina sana deve TACERE."""
        r = wd.valuta({"eta_battito_guardiano_sec": 3600})
        self.assertEqual([a["cod"] for a in r["allarmi"]], [],
                         "grida su un guardiano che ha battuto un'ora fa: %r" % (r["allarmi"],))

    def test_un_battito_VECCHIO_grida_e_dice_da_quanto(self):
        r = wd.valuta({"eta_battito_guardiano_sec": 30 * 3600})
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("guardiano_muto", cod,
                      "il guardiano non batte da 30 ore e nessuno lo dice: %r" % (r,))
        a = r["allarmi"][cod.index("guardiano_muto")]
        self.assertEqual(a["grav"], "critico",
                         "un guardiano fermo sui SOLDI non e' un avviso: e' critico")
        self.assertIn("30", a["msg"], "il messaggio non dice da quanto tempo: %r" % (a,))

    def test_un_battito_MAI_LASCIATO_grida(self):
        """Nessun file = o non ha mai girato, o qualcuno l'ha cancellato. Vale uguale."""
        r = wd.valuta({"eta_battito_guardiano_sec": None})
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("guardiano_muto", cod, "battito assente scambiato per silenzio: %r" % (r,))
        self.assertEqual(r["allarmi"][cod.index("guardiano_muto")]["grav"], "critico")

    def test_se_NON_e_stato_misurato_non_si_GIUDICA(self):
        """La disciplina che questo modulo applica gia' ai backup (riga 143): la chiave
        ASSENTE significa «non l'ho guardato», e non si giudica cio' che non si e' guardato.
        Senza questo, il watchdog in modalita' REMOTA (dal PC, che il volume non lo vede)
        griderebbe «guardiano muto» a ogni giro: un falso allarme perenne."""
        r = wd.valuta({"uptime_ok": True})
        self.assertNotIn("guardiano_muto", [a["cod"] for a in r["allarmi"]],
                         "giudica un battito che non ha misurato: %r" % (r["allarmi"],))

    def test_LA_SOGLIA_E_INTERVALLO_PIU_GRAZIA_non_un_numero_a_caso(self):
        """24h esatte NON devono gridare (il giro puo' ritardare di poco); oltre le 25 si'.

        Il margine di un'ora e' quello che le fonti prescrivono per un lavoro giornaliero, ed
        esiste per non trasformare la normale variazione dei tempi in un allarme.
        """
        self.assertEqual([a["cod"] for a in wd.valuta(
            {"eta_battito_guardiano_sec": 24 * 3600})["allarmi"]], [],
            "grida a 24 ore esatte: il giro puo' ritardare di minuti, e un allarme che "
            "scatta per un ritardo normale viene spento (regola ferrea 10)")
        self.assertIn("guardiano_muto", [a["cod"] for a in wd.valuta(
            {"eta_battito_guardiano_sec": 25 * 3600 + 1})["allarmi"]],
            "oltre intervallo + grazia il guardiano e' fermo, e va detto")

    def test_il_battito_si_SCRIVE_e_si_RILEGGE(self):
        """La misura vera, non la funzione pura: scrivo il battito e ne rileggo l'eta'."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(wd.eta_battito_guardiano_sec(d),
                          "prima di ogni giro il battito non c'e': deve dire None, non 0")
        wd.segna_battito_guardiano(d, ora=1000)
        self.assertEqual(wd.eta_battito_guardiano_sec(d, ora=1600), 600,
                         "l'eta' del battito non torna")

    def test_IL_TICK_LASCIA_DAVVERO_IL_BATTITO(self):
        """COLLAUDO 2 — CABLAGGIO: non basta che la funzione esista, deve chiamarla qualcuno.

        Qui NON si cerca una stringa nel sorgente: un commento la soddisferebbe (sbaglio S6).
        Si avvia il router VERO, che fa partire il tick del Guardiano, e si pretende che il
        battito compaia sul disco. E' l'unico modo di sapere che l'anello e' attaccato -- ed
        e' la lezione che questo progetto ha gia' pagato tre volte in due giorni: l'audit dei
        documenti scollegato, il campo `non_eseguiti` che nessuno stampava, e questo.

        Se qualcuno domani togliesse la riga del battito dal tick, `fase178` resterebbe
        perfetto e testato -- e l'allarme sull'assenza non scatterebbe MAI, perche' il
        segnale non arriverebbe mai. Questo test diventa rosso lo stesso giorno.

        ⛔ PERCHE' `servi()` E NON `crea_router()`. I tick NON nascono nel router: nascono
        dentro `servi()` (fase83_server.py:9598), fra l'apertura del socket (10116) e
        `serve_forever()` (10335). Provato: con `crea_router` restava vivo UN SOLO thread, il
        principale, e questo test dava un rosso FINTO -- accusava il battito mentre a non
        partire erano i tick. Quindi `servi()` gira in un thread daemon: parte davvero, e
        `serve_forever()` blocca solo quel thread, che muore col processo.

        ⚠️ E deliberatamente NON si usa `inspect.getsource` per cercare la riga nel sorgente,
        come fa il test gemello in `test_email_ciclo.py:287`: quella e' una guardia che un
        COMMENTO soddisferebbe (sbaglio S6). Qui il battito o compare sul disco o non compare.
        """
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo="%s/c.db" % d,
            db_inventario="%s/i.db" % d, db_registro_host="%s/r.db" % d,
            db_pendenti="%s/p.db" % d, db_finanza="%s/finanza.db" % d))
        # La premessa: il tick nasce solo se il sistema ha pendenti E inventario
        # (fase83_server.py:10164). Senza questa verifica il test potrebbe passare o
        # fallire per un motivo che non c'entra niente col battito (sbaglio S7).
        self.assertIsNotNone(getattr(sis, "pagamenti_pendenti", None),
                             "premessa non valida: senza `pagamenti_pendenti` il tick del "
                             "Guardiano non nasce proprio, e questo test non prova niente")
        self.assertIsNotNone(getattr(sis, "inventario", None),
                             "premessa non valida: senza `inventario` il tick non nasce")
        import threading as _thr
        from fase83_server import servi
        self.addCleanup(server_a_riposo, sis)
        _thr.Thread(target=servi, args=(sis,), daemon=True,
                    kwargs={"host": "127.0.0.1", "porta": 0,   # porta 0 = la sceglie il sistema
                            "host_key": "hk", "admin_key": "ak"}).start()
        percorso = os.path.join(d, wd.NOME_BATTITO)
        for _ in range(200):                  # il tick e' un thread: gli si da' tempo di girare
            if os.path.exists(percorso):
                break
            time.sleep(0.05)
        self.assertTrue(
            os.path.exists(percorso),
            "il tick del Guardiano e' partito ma NON ha lasciato il battito: la funzione "
            "esiste e nessuno la chiama, quindi l'allarme sull'assenza non scattera' mai "
            "(regola #23: COSTRUITO non e' COLLEGATO)")
        eta = wd.eta_battito_guardiano_sec(d)
        self.assertIsNotNone(eta, "il battito c'e' sul disco ma non si riesce a rileggerne l'eta'")
        self.assertLess(eta, 120,
                        "il battito c'e' ma e' vecchio di %rs: non l'ha lasciato questo giro" % eta)

    def test_senza_una_CARTELLA_VERA_il_battito_non_si_scrive(self):
        """`db_finanza` vale `:memory:` di serie: `os.path.dirname(":memory:")` e' la stringa
        vuota. Timbrare un battito in un posto che non esiste sarebbe un segnale FINTO --
        peggio di nessun segnale, perche' rassicura. Deve dire di no, non esplodere."""
        self.assertFalse(wd.segna_battito_guardiano(""),
                         "ha finto di scrivere un battito senza una cartella")
        self.assertFalse(wd.segna_battito_guardiano(os.path.join(tempfile.gettempdir(),
                                                                 "cartella_che_non_esiste_xyz")),
                         "ha scritto un battito in una cartella inesistente")


class TestIlTickLasciaLEsitoEIlRapportoArrivaSEMPRE(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    COLLAUDO 2 — CABLAGGIO, come il test gemello del battito: non basta che
    `segna_esito_guardiano` esista, deve chiamarla il tick. E il rapporto del Guardiano
    deve partire OGNI giorno, anche quando tutto quadra — altrimenti «tutto quadra» e «il
    provider email e' morto» si scrivono uguale: silenzio. Se il provider e' spento, il
    tick lo dice come tutti gli altri rami (WARNING «EMAIL NON INVIATA» + `email_ko`),
    cosi' la salute lo espone e il watchdog lo grida.
    """

    class _Provider(object):
        def __init__(self):
            self.chiamate = []

        def invia(self, destinatario, oggetto, corpo_html):
            self.chiamate.append((oggetto, corpo_html))
            return True

    def _avvia(self, provider):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo="%s/c.db" % d,
            db_inventario="%s/i.db" % d, db_registro_host="%s/r.db" % d,
            db_pendenti="%s/p.db" % d, db_finanza="%s/finanza.db" % d,
            email_alert="allarmi@esempio.test"))
        self.assertIsNotNone(getattr(sis, "pagamenti_pendenti", None),
                             "premessa non valida: senza pendenti il tick non nasce")
        sis.email_provider = provider
        import threading as _thr
        from fase83_server import servi
        self.addCleanup(server_a_riposo, sis)
        _thr.Thread(target=servi, args=(sis,), daemon=True,
                    kwargs={"host": "127.0.0.1", "porta": 0,
                            "host_key": "hk", "admin_key": "ak"}).start()
        percorso = os.path.join(d, wd.NOME_ESITO)
        for _ in range(200):
            if os.path.exists(percorso):
                break
            time.sleep(0.05)
        return d, percorso

    def test_IL_TICK_LASCIA_DAVVERO_L_ESITO(self):
        d, percorso = self._avvia(self._Provider())
        self.assertTrue(os.path.exists(percorso),
                        "il tick del Guardiano e' girato e NON ha lasciato l'esito: il watchdog "
                        "non sapra' mai cosa ha trovato (COSTRUITO non e' COLLEGATO)")
        esito = wd.leggi_esito_guardiano(d)
        self.assertIsNotNone(esito, "l'esito c'e' sul disco ma non si rilegge")
        self.assertIn("pulito", esito)

    def test_il_rapporto_parte_ANCHE_quando_tutto_quadra(self):
        prov = self._Provider()
        self._avvia(prov)
        for _ in range(100):
            if prov.chiamate:
                break
            time.sleep(0.05)
        self.assertTrue(prov.chiamate,
                        "su una macchina sana il Guardiano non ha mandato NESSUNA email: "
                        "«tutto quadra» e «provider morto» sono indistinguibili")
        self.assertTrue(any("Guardiano" in o for o, _ in prov.chiamate),
                        "l'email partita non e' il rapporto del Guardiano: %r"
                        % ([o for o, _ in prov.chiamate],))

    def test_col_provider_SPENTO_il_tick_conta_e_registra(self):
        from fase83_server import email_ko_totale
        import logging as _lg
        prima = email_ko_totale()
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            _lg.getLogger("core_auto.server").warning("segnaposto")
            self._avvia(None)
            for _ in range(100):
                if email_ko_totale() > prima:
                    break
                time.sleep(0.05)
        self.assertGreater(email_ko_totale(), prima,
                           "provider spento: il rapporto del Guardiano e' sparito senza "
                           "contare, e /api/health non se ne accorge")
        self.assertTrue([r for r in reg.output if "EMAIL NON INVIATA" in r
                         and "guardiano" in r.lower()],
                        "provider spento e nessuna riga sul rapporto del Guardiano: %r"
                        % ([r for r in reg.output if "EMAIL" in r],))


class TestUnErroreFrescoArrivaSuTelegramEntroDieciMinuti(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    Il fondatore, 2026-09-14: «il Telegram arrivava gia', ma era a 24 ore: se il danno
    succede adesso io lo devo sapere subito». Tutto cio' che conta scrive gia' una riga
    ERROR o CRITICAL nel registro nel momento in cui succede -- il webhook che fallisce,
    la controversia aperta, l'avviso all'host non partito, l'intrusione nel Bunker, gli
    invarianti orari violati. Ma quelle righe le rileggeva solo il Guardiano, una volta
    al giorno (`fase186._guasti_isolati`). Il watchdog gira ogni 10 minuti e ha gia'
    Telegram: qui impara a leggere il registro degli ULTIMI minuti, e a gridare.
    Chiave assente = non misurato = non si giudica (dal PC il volume non si vede).
    """

    def _riga(self, quando_ts, livello, testo):
        import datetime
        t = datetime.datetime.utcfromtimestamp(quando_ts).strftime("%Y-%m-%d %H:%M:%S,000")
        return "%s %s core_auto.server %s" % (t, livello, testo)

    def test_errori_freschi_gridano_critico_e_mostrano_la_riga(self):
        r = wd.valuta({"errori_freschi": {"conta": 2, "minuti": 15,
                                          "esempi": ["... ERROR core_auto.server CONTROVERSIA "
                                                     "APERTA | riferimento: BVI***01"]}})
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("errori_freschi", cod,
                      "due errori negli ultimi minuti e il watchdog tace: si saprebbe domani. %r" % (r,))
        a = r["allarmi"][cod.index("errori_freschi")]
        self.assertEqual(a["grav"], "critico")
        self.assertIn("CONTROVERSIA", a["msg"], "l'allarme non mostra la riga: chi lo riceve "
                                                 "non sa cosa e' successo: %r" % (a,))

    def test_nessun_errore_fresco_non_fa_gridare(self):
        """L'altra direzione (D18 punto 2)."""
        r = wd.valuta({"errori_freschi": {"conta": 0, "minuti": 15, "esempi": []}})
        self.assertNotIn("errori_freschi", [a["cod"] for a in r["allarmi"]])

    def test_se_il_registro_non_e_stato_letto_non_si_giudica(self):
        r = wd.valuta({"uptime_ok": True})
        self.assertNotIn("errori_freschi", [a["cod"] for a in r["allarmi"]])

    def test_la_diagnosi_legge_il_registro_vero_e_distingue_fresco_vecchio_e_avviso(self):
        import calendar
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ora = int(time.time())
        # 1) registro assente -> non misurato, nessun allarme
        r = wd.diagnosi(dir_dati=d, dir_backup=d, uptime_ok=True)
        self.assertNotIn("errori_freschi", [a["cod"] for a in r["allarmi"]])
        # 2) solo un ERROR vecchio di due ore e un WARNING fresco -> silenzio
        with open(os.path.join(d, "app.log"), "w", encoding="utf-8") as f:
            f.write(self._riga(ora - 7200, "ERROR", "roba di due ore fa") + "\n")
            f.write(self._riga(ora - 60, "WARNING", "miniatura non salvata (ISOLATO)") + "\n")
        r = wd.diagnosi(dir_dati=d, dir_backup=d, uptime_ok=True)
        self.assertNotIn("errori_freschi", [a["cod"] for a in r["allarmi"]],
                         "grida su un errore vecchio o su un avviso: falso allarme. %r" % (r["allarmi"],))
        # 3) un CRITICAL di un minuto fa -> grida, con la riga dentro
        with open(os.path.join(d, "app.log"), "a", encoding="utf-8") as f:
            f.write(self._riga(ora - 60, "CRITICAL", "BUNKER: accesso negato (ip mascherato)") + "\n")
        r = wd.diagnosi(dir_dati=d, dir_backup=d, uptime_ok=True)
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("errori_freschi", cod,
                      "un CRITICAL di un minuto fa nel registro vero e il watchdog non lo dice: %r"
                      % (r["allarmi"],))
        self.assertIn("BUNKER", r["allarmi"][cod.index("errori_freschi")]["msg"])
        self.assertEqual(r["misure"]["errori_freschi"]["conta"], 1)
        _ = calendar  # il formato delle date e' quello UTC di main_casavip, come in fase186

    def test_il_lettore_non_conta_la_riga_del_Guardiano_ne_le_sonde_DICHIARATE_del_giudice(self):
        """⛔ D20 — vista ROSSA prima della riparazione (`4 != 3`: contava la riga del
        Guardiano stesso). Misurato sul server il 14/9: 33 sonde del NOSTRO giudice
        (`collaudi/verifica_produzione.py`, a ogni deploy) piu' la riga-riassunto del
        Guardiano sono diventate «7 stati anomali», due Telegram per deploy e un promemoria
        ogni 6 ore per un giorno intero. Due cose che scriviamo NOI misurando, non guasti:
        (1) `GUARDIANO: N stato/i anomalo/i` e' gia' l'allarme `guardiano_anomalo`, e riletta
        si autoalimenta; (2) `BUNKER: accesso NEGATO` dentro una finestra che il giudice ha
        DICHIARATO e' una sonda nostra. Le due direzioni stanno nella stessa prova: una
        negazione NON dichiarata e un ERROR vero contano ancora («meno guardie», il
        fondatore, 15/9: una sola, completa)."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ora = int(time.time())
        with open(os.path.join(d, "app.log"), "w", encoding="utf-8") as f:
            f.write(self._riga(ora - 700, "CRITICAL",
                               "GUARDIANO: 7 stato/i anomalo/i -> {'guasti_isolati': {}}") + "\n")
            f.write(self._riga(ora - 595, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                               "motivo=sessione_assente_o_manomessa ip=203.0.113.9") + "\n")
            f.write(self._riga(ora - 300, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                               "motivo=sessione_assente_o_manomessa ip=198.51.100.7") + "\n")
            f.write(self._riga(ora - 100, "ERROR", "CONTROVERSIA APERTA | riferimento: BVI***01") + "\n")
        # senza nessuna dichiarazione: la riga del Guardiano non conta, le due negazioni si'
        r = wd.errori_freschi(d, ora=ora)
        self.assertEqual(r["conta"], 3,
                         "il lettore conta la riga-riassunto del Guardiano stesso, oppure perde "
                         "una negazione NON dichiarata: %r" % (r,))
        self.assertFalse(any("GUARDIANO" in e for e in r["esempi"]), r["esempi"])
        # il giudice dichiara la sua finestra: la negazione dentro sparisce, quella fuori resta
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=ora - 600, fine=ora - 590),
                        "misura non valida: la dichiarazione non e' stata scritta")
        r = wd.errori_freschi(d, ora=ora)
        self.assertEqual(r["conta"], 2,
                         "una negazione DENTRO la finestra dichiarata dal giudice conta ancora "
                         "come intrusione, oppure una FUORI e' sparita: %r" % (r,))
        self.assertTrue(any("198.51.100.7" in e for e in r["esempi"])
                        and any("CONTROVERSIA" in e for e in r["esempi"]), r["esempi"])

    def test_il_lettore_onora_TUTTE_le_finestre_dichiarate_non_solo_l_ultima(self):
        """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.
        Lo stesso difetto del Guardiano (`test_guardiano`, «TUTTE le finestre»), visto dal
        lettore dei dieci minuti: due verifiche a cinque minuti l'una dall'altra (un deploy e
        subito la batteria) e il Telegram gridava per le sonde della prima, perche' la seconda
        dichiarazione cancellava la prima. Un'intrusione fuori da tutte e due conta ancora."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ora = int(time.time())
        sonda = ("BUNKER: accesso NEGATO azione=prove_legali "
                 "motivo=sessione_assente_o_manomessa ip=203.0.113.9")
        with open(os.path.join(d, "app.log"), "w", encoding="utf-8") as f:
            f.write(self._riga(ora - 600, "CRITICAL", sonda) + "\n")
            f.write(self._riga(ora - 300, "CRITICAL", sonda) + "\n")
            f.write(self._riga(ora - 60, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                               "motivo=sessione_assente_o_manomessa ip=198.51.100.7") + "\n")
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=ora - 605, fine=ora - 595))
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=ora - 305, fine=ora - 295))
        r = wd.errori_freschi(d, ora=ora)
        self.assertEqual(r["conta"], 1,
                         "le sonde della verifica PRECEDENTE contano come intrusioni (resta solo "
                         "l'ultima finestra), oppure l'intrusione vera e' sparita: %r" % (r,))
        self.assertTrue(all("198.51.100.7" in e for e in r["esempi"]), r["esempi"])


class TestLEsitoDelGuardianoArrivaAUnaPersona(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    Il Guardiano dei soldi trova conti che non tornano con Stripe, escrow bloccati,
    bonifici fermi — e lo dice con UNA email, SOLO se il provider email e' acceso
    (`fase83_server._tick_guardiano`). Se il provider e' spento, o la casella non la legge
    nessuno, l'allarme piu' grave della macchina muore in un log. Il battito (dead man's
    switch) dice solo «il Guardiano e' vivo», non «cosa ha trovato».

    Qui si chiude l'anello con lo stesso attrezzo del battito: il tick lascia anche l'ESITO
    dell'ultimo giro in un file accanto al battito, e il watchdog — che gira ogni 10 minuti
    sul VPS e grida gia' su Telegram — lo legge e grida `guardiano_anomalo` finche' non e'
    risolto. Un allarme sui soldi che ha un solo canale non e' un allarme.
    Censimento «porta per un uomo solo» del 2026-09-14, fronti allarmi e notifiche.
    """

    def test_un_esito_ANOMALO_grida_critico_e_dice_cosa(self):
        r = wd.valuta({"esito_guardiano": {"pulito": False,
                                           "dettaglio": "2 stati anomali: escrow_bloccato, "
                                                        "bonifico_fermo"}})
        cod = [a["cod"] for a in r["allarmi"]]
        self.assertIn("guardiano_anomalo", cod,
                      "il Guardiano ha trovato soldi fermi e il watchdog non lo dice: %r" % (r,))
        a = r["allarmi"][cod.index("guardiano_anomalo")]
        self.assertEqual(a["grav"], "critico", "soldi fermi non sono un avviso: sono critico")
        self.assertIn("escrow_bloccato", a["msg"],
                      "l'allarme non dice COSA ha trovato il Guardiano: %r" % (a,))

    def test_un_esito_PULITO_non_fa_gridare_nessuno(self):
        """L'altra direzione (D18 punto 2): a conti che tornano deve TACERE."""
        r = wd.valuta({"esito_guardiano": {"pulito": True, "dettaglio": "tutto quadra"}})
        self.assertNotIn("guardiano_anomalo", [a["cod"] for a in r["allarmi"]],
                         "grida su un Guardiano che ha trovato tutto in ordine: %r" % (r,))

    def test_se_l_esito_NON_e_stato_misurato_non_si_giudica(self):
        """Chiave assente = non guardato (la stessa disciplina del battito e dei backup):
        dal PC, che il volume non lo vede, non deve nascere un falso allarme perenne."""
        r = wd.valuta({"uptime_ok": True})
        self.assertNotIn("guardiano_anomalo", [a["cod"] for a in r["allarmi"]])

    def test_l_esito_si_SCRIVE_si_RILEGGE_e_la_diagnosi_lo_vede(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.assertIsNone(wd.leggi_esito_guardiano(d), "un file mai scritto non e' un esito")
        self.assertTrue(wd.segna_esito_guardiano(d, pulito=False,
                                                 dettaglio="1 stato anomalo: bonifico_fermo"))
        letto = wd.leggi_esito_guardiano(d)
        self.assertEqual((letto or {}).get("pulito"), False, "esito riletto storto: %r" % (letto,))
        self.assertIn("bonifico_fermo", (letto or {}).get("dettaglio", ""))
        # e la diagnosi completa (quella che il bash lancia) lo porta fino all'allarme
        r = wd.diagnosi(dir_dati=d, dir_backup=d, uptime_ok=True)
        self.assertIn("guardiano_anomalo", [a["cod"] for a in r["allarmi"]],
                      "la diagnosi non legge l'esito scritto sul disco: %r" % (r["allarmi"],))
        # e un esito pulito scritto DOPO spegne l'allarme
        self.assertTrue(wd.segna_esito_guardiano(d, pulito=True, dettaglio="tutto quadra"))
        r = wd.diagnosi(dir_dati=d, dir_backup=d, uptime_ok=True)
        self.assertNotIn("guardiano_anomalo", [a["cod"] for a in r["allarmi"]])

    def test_senza_una_CARTELLA_VERA_l_esito_non_si_scrive(self):
        """Come il battito: `db_finanza` vale `:memory:` di serie, e la cartella e' la
        stringa vuota. Un esito timbrato nel nulla sarebbe un segnale finto."""
        self.assertFalse(wd.segna_esito_guardiano("", pulito=True, dettaglio="x"))


class TestLaSaluteDiceSeIlGuardianoEVIVO(unittest.TestCase):
    """DA FUORI SI DEVE POTER VEDERE CHE LA SENTINELLA INTERNA E' MORTA.

    Il battito (classe qui sopra) e' un file dentro il volume del server, e lo legge il
    watchdog che gira SUL VPS. Ma la ricerca sul «dead man's switch» e' categorica: *«se il
    server cade, cadono insieme il lavoro e il suo controllo»*. Serve una testa FUORI -- e una
    testa fuori il volume non lo vede: puo' solo fare una richiesta HTTP.

    Percio' `/api/health` -- l'indirizzo che `watchdog.sh` interroga gia' (`WATCHDOG_URL`) --
    porta ANCHE lo stato del battito. Una sola richiesta dice due cose: il sito risponde, e la
    sentinella dei soldi e' viva.

    ⛔ DUE PRECAUZIONI, CHE SONO LA DIFFERENZA FRA UN BENE E UN DANNO:

    1. `status` resta **"ok"** anche col Guardiano muto. Se cambiasse, nginx e il watchdog del
       VPS crederebbero che il SITO e' giu' mentre e' soltanto cieco: si spegnerebbe un sito
       sano dentro i monitoraggi. Un falso allarme di quel calibro fa piu' danno del difetto
       che vorrebbe segnalare (regola ferrea 10).
    2. Se il battito non e' MISURABILE (giornale in memoria, cartella assente) si dice
       **"sconosciuto"**, mai "ok". E' lo sbaglio S7 -- e in questa stessa famiglia di
       indirizzi e' GIA' SUCCESSO: *«la sonda /api/health/db SALTA i percorsi vuoti, quindi
       continuava a dire ok»* (`test_avvio_e_ripristino.py:28`), sopra una perdita di soldi.
    """

    def _sistema(self, cartella=None):
        d = cartella if cartella is not None else tempfile.mkdtemp()
        if cartella is None:
            self.addCleanup(shutil.rmtree, d, True)
        return crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo="%s/c.db" % d,
            db_inventario="%s/i.db" % d, db_registro_host="%s/r.db" % d,
            db_pendenti="%s/p.db" % d, db_finanza="%s/finanza.db" % d)), d

    def _salute(self, sis):
        stato, corpo = crea_router(sis, host_key="hk", admin_key="ak").gestisci(
            "GET", "/api/health", {}, None, {})[:2]
        return stato, corpo

    def test_col_battito_FRESCO_la_salute_dice_che_il_guardiano_e_vivo(self):
        sis, d = self._sistema()
        wd.segna_battito_guardiano(d)
        stato, corpo = self._salute(sis)
        self.assertEqual(stato, 200)
        self.assertEqual(corpo.get("guardiano"), "ok",
                         "la salute non dice che il Guardiano e' vivo: da fuori nessuno puo' "
                         "accorgersi che la sentinella dei soldi e' morta. Risposta: %r" % (corpo,))

    def test_col_guardiano_MUTO_lo_dice_MA_status_resta_ok(self):
        """L'errore che farebbe piu' danno del difetto: spegnere un sito sano."""
        sis, d = self._sistema()
        wd.segna_battito_guardiano(d, ora=int(time.time()) - 40 * 3600)   # 40 ore fa
        stato, corpo = self._salute(sis)
        self.assertEqual(corpo.get("guardiano"), "muto",
                         "battito di 40 ore e la salute non lo segnala: %r" % (corpo,))
        self.assertEqual(stato, 200, "un Guardiano muto NON e' un sito giu'")
        self.assertEqual(corpo.get("status"), "ok",
                         "`status` e' cambiato per colpa del Guardiano: nginx e il watchdog "
                         "del VPS crederanno che il sito e' GIU' mentre e' solo cieco, e "
                         "spegneranno un sito sano nei monitoraggi. Risposta: %r" % (corpo,))

    def test_se_NON_E_MISURABILE_dice_sconosciuto_e_non_ok(self):
        """Giornale in memoria: non c'e' nessuna cartella dove il battito possa esistere.
        Rispondere "ok" sarebbe dichiarare sano cio' che non si e' guardato (S7)."""
        sis = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=b"h" * 32))
        _stato, corpo = self._salute(sis)
        self.assertEqual(corpo.get("guardiano"), "sconosciuto",
                         "senza una cartella il battito non e' misurabile, e dirlo «ok» "
                         "sarebbe un verde che non ha guardato niente: %r" % (corpo,))

    def test_la_salute_non_puo_ESPLODERE_per_colpa_del_battito(self):
        """La pagina della salute la interroga nginx e il watchdog ogni 10 minuti: se si
        rompesse per un guasto nel controllo del battito, avremmo trasformato una diagnosi
        in un guasto. La lettura sta dentro un `try` e in caso di problemi dice «sconosciuto»."""
        sis, d = self._sistema()
        rotto = os.path.join(d, wd.NOME_BATTITO)
        os.mkdir(rotto)            # una CARTELLA dove ci si aspetta un file: getmtime confonde
        stato, corpo = self._salute(sis)
        self.assertEqual(stato, 200, "la salute e' esplosa per colpa del battito")
        self.assertIn(corpo.get("guardiano"), ("ok", "muto", "sconosciuto"),
                      "stato del guardiano non riconoscibile: %r" % (corpo,))


class TestVerificheReali(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_catena_file_ok_e_manomessa(self):
        db = os.path.join(self.dir, "finanza.db")
        fc = crea_financial_controller(db)
        fc.inizializza_schema()
        for i in range(3):
            fc.emetti_nota(tipo="debito", riferimento="R%d" % i, soggetto="host:h",
                           importo_cents=1000 + i, valuta="EUR", causale="t", emittente="a")
        self.assertTrue(wd.verifica_catena_file(db)["ok"])
        # manomissione (drop trigger + update)
        con = sqlite3.connect(db)
        con.execute("DROP TRIGGER lg_no_update")
        with con:
            con.execute("UPDATE libro_giornale SET importo_cents=9 WHERE seq=2")
        con.close()
        r = wd.verifica_catena_file(db)
        self.assertFalse(r["ok"])
        self.assertEqual(r["seq_rotta"], 2)

    def test_catena_file_assente_o_vuoto(self):
        self.assertTrue(wd.verifica_catena_file(os.path.join(self.dir, "non_c_e.db"))["ok"])

    def test_eta_backup(self):
        bkp = os.path.join(self.dir, "backup")
        os.makedirs(bkp)
        self.assertIsNone(wd.eta_backup_sec(bkp))
        f = os.path.join(bkp, "catalogo-x.db.gz")
        open(f, "w").close()
        vecchio = int(time.time()) - 20 * 3600
        os.utime(f, (vecchio, vecchio))
        self.assertGreaterEqual(wd.eta_backup_sec(bkp), 19 * 3600)

    def test_diagnosi_read_only_su_disco(self):
        # una diagnosi non deve creare nulla nella cartella dati
        prima = set(os.listdir(self.dir))
        wd.diagnosi(dir_dati=self.dir, dir_backup=os.path.join(self.dir, "b"),
                    uptime_ok=True)
        self.assertEqual(set(os.listdir(self.dir)), prima)


class TestEndpointDiagnosi(unittest.TestCase):
    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_finanza=f"{d}/finanza.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, h=None):
        return self.r.gestisci("GET", "/api/admin/diagnosi", {}, None, h or {})

    def test_auth_e_read_only(self):
        s, _ = self.g()
        self.assertEqual(s, 401)                          # senza chiave admin
        s, _ = self.g({"X-Admin-Key": "sbagliata"})
        self.assertEqual(s, 401)
        # con chiave: risponde e NON scrive nel giornale
        mv_prima = self.sis.finanza.movimenti("qualsiasi")
        s, rep = self.g({"X-Admin-Key": "ak"})
        self.assertEqual(s, 200)
        self.assertIn("ok", rep)
        self.assertIn("allarmi", rep)
        self.assertEqual(self.sis.finanza.verifica_catena()["ok"], True)
        self.assertEqual(len(self.sis.finanza.movimenti("qualsiasi")), len(mv_prima))

    def test_data_dir_vuota_usa_fallback(self):
        """BUG scovato al collaudo live Incr.10/11: nel container DATA_DIR esiste ma
        VUOTA -> environ.get(..., default) ritorna '' (il default scatta solo se la
        chiave MANCA) -> diagnosi su cartelle inesistenti ('0 db' con /data pieno).
        Col fix l'endpoint usa il fallback di _data_dir() (dirname di DB_FINANZA)."""
        import os
        prima_dd = os.environ.get("DATA_DIR")
        prima_fin = os.environ.get("DB_FINANZA")
        os.environ["DATA_DIR"] = ""                      # esattamente il caso prod
        os.environ["DB_FINANZA"] = f"{self.dir}/finanza.db"
        try:
            s, rep = self.g({"X-Admin-Key": "ak"})
            self.assertEqual(s, 200)
            # la cartella del DB finanza contiene i .db del setUp: DEVE vederli
            self.assertGreaterEqual(len(rep["misure"]["db_presenti"]), 1)
        finally:
            for k, v in (("DATA_DIR", prima_dd), ("DB_FINANZA", prima_fin)):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class TestCanaleDiAllarmeNonPuoEssereMUTO(unittest.TestCase):
    """IL WATCHDOG DEVE ACCORGERSI SE L'ALLARME NON PARTE.

    Il modulo puro (fase178) e' collaudato sopra, ma NESSUNO leggeva lo script che
    CONSEGNA l'allarme -- e li' c'era il buco: `curl` senza `-f` esce con codice 0 anche
    quando il server risponde 401/404. PROVATO SUL CAMPO il 2026-07-30:
        curl -sS  ...token_inventato...  -> uscita 0   (la shell crede sia andata bene)
        curl -sSf ...token_inventato...  -> uscita 22  (fallimento visto)
    Con la forma senza `-f`, il ramo `|| log "invio Telegram fallito"` NON scattava MAI:
    se il token veniva revocato o ruotato, gli allarmi smettevano di partire e non lo
    scopriva nessuno. Un guardiano che grida in un telefono staccato non serve a niente --
    e da oggi il Guardiano (fase186) sa anche dire quando e' cieco, quindi la sua voce
    deve arrivare.

    Nota di metodo: qui NON si controlla che la stringa "-f" esista "da qualche parte"
    nel file (errore gia' commesso in questo progetto con `server_tokens`, dove il
    controllo passava mentre uno dei due blocchi nginx era scoperto). Si isola la
    funzione `telegram()` e si guarda IL SUO curl.
    """

    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "watchdog.sh")

    def _corpo_funzione(self, nome):
        """Estrae il corpo di `nome(){ ... }` dallo script (fino alla graffa in colonna 0)."""
        with open(self.SCRIPT, encoding="utf-8", errors="replace") as f:
            righe = f.read().split("\n")
        dentro, corpo = False, []
        for r in righe:
            if not dentro and r.startswith(nome + "(){"):
                dentro = True
                continue
            if dentro:
                if r.startswith("}"):
                    break
                corpo.append(r)
        self.assertTrue(corpo, "funzione %s() non trovata in %s" % (nome, self.SCRIPT))
        return "\n".join(corpo)

    def test_il_curl_che_manda_l_allarme_FALLISCE_sugli_errori_HTTP(self):
        corpo = self._corpo_funzione("telegram")
        self.assertIn("curl", corpo, "telegram() non usa curl?! %r" % corpo)
        # -f (o --fail) e' l'unica cosa che rende il codice d'uscita affidabile
        self.assertTrue(("-f " in corpo) or ("--fail" in corpo) or ("-sSf" in corpo)
                        or ("-fsS" in corpo),
                        "il curl che consegna l'allarme non ha -f: con un token revocato "
                        "esce 0, il ramo di errore non scatta e restiamo senza allarmi "
                        "SENZA SAPERLO.\n%s" % corpo)

    def test_e_il_fallimento_dell_invio_viene_registrato(self):
        """Accorgersene non basta: dev'esserci il ramo che lo scrive."""
        corpo = self._corpo_funzione("telegram")
        self.assertIn("||", corpo, "manca il ramo di errore sull'invio: %s" % corpo)
        self.assertIn("log ", corpo, "il fallimento dell'invio non viene registrato: %s" % corpo)


class TestWatchdogTrediciBuchiTrovatiDallaMutazione(unittest.TestCase):
    """⛔ TREDICI BUCHI VERI NEL GUARDIANO (mutazione, 2026-08-02).

    Campagna su tutti e 27 i punti di `fase178_watchdog`: 14 uccisi, 13 sopravvissuti --
    quasi meta' del modulo scoperto. Un solo file di prove (questo), usato tutto dalla
    campagna: nessuna scorciatoia, sono buchi reali.

    E' il modulo piu' delicato di tutti in un senso preciso: **se sbaglia lui, tutto il
    resto diventa cieco**. Non gestisce dati, dice se qualcosa e' rotto -- e un guardiano
    che si sbaglia o tace e' peggio di nessun guardiano, perche' ci si fida.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # ── IL DIFETTO CAPITALE DI UN GUARDIANO ─────────────────────────────────────────
    def test_un_giornale_ILLEGGIBILE_non_e_un_giornale_integro(self):
        """⛔ IL PEGGIORE DEI TREDICI.

            except sqlite3.Error:
                return {"ok": False, "errore": "apertura_fallita"}

        Con `ok: True` il guardiano risponde **«catena integra»** quando non e' nemmeno
        riuscito ad APRIRE il libro dei soldi. Dichiara sano cio' che non ha potuto
        guardare -- ed e' lo strumento su cui contano tutti gli altri per accorgersene.

        Le tre situazioni vanno tenute DISTINTE, e sono tre risposte diverse:
          · file che non c'e'          -> ok, «assente» (installazione nuova: nessun allarme)
          · tabella non ancora creata  -> ok, «assente» (idem)
          · file che NON SI APRE       -> **NON ok**, «apertura_fallita» (qualcosa non va)
        Confonderle significa o gridare al lupo a ogni avvio, o tacere mentre il libro
        e' irraggiungibile.
        """
        # 1) file assente -> ok, e lo dice
        r = wd.verifica_catena_file(os.path.join(self.dir, "non-esiste.db"))
        self.assertTrue(r["ok"], "un file che non c'e' viene scambiato per una manomissione: "
                                 "falso allarme a ogni installazione nuova")
        self.assertTrue(r.get("assente"))

        # 2) file che esiste ma NON e' un database -> NON ok
        rotto = os.path.join(self.dir, "rotto.db")
        with open(rotto, "wb") as f:
            f.write(b"questo non e' un database sqlite" * 50)
        r2 = wd.verifica_catena_file(rotto)
        self.assertFalse(r2.get("assente"), "un file illeggibile marcato come «assente»")
        self.assertFalse(r2["ok"],
                         "il guardiano dichiara la catena INTEGRA su un libro che non "
                         "riesce nemmeno ad aprire: %r" % (r2,))

        # 3) database vero ma senza la tabella -> ok, «assente»
        vuoto = os.path.join(self.dir, "vuoto.db")
        con = sqlite3.connect(vuoto)
        con.execute("CREATE TABLE altro (x INTEGER)")
        con.commit()
        con.close()
        r3 = wd.verifica_catena_file(vuoto)
        self.assertTrue(r3["ok"], "un database senza ancora il giornale fa gridare il "
                                  "guardiano: falso allarme al primo avvio")
        self.assertTrue(r3.get("assente"))

    def test_un_libro_che_non_si_APRE_e_uno_che_non_si_LEGGE_sono_guasti(self):
        """Gli altri due rami di guasto, quelli che quasi non si raggiungono mai -- e
        proprio per questo non erano provati da nessuno.

          · `connect` che fallisce: succede davvero se al posto del file c'e' una CARTELLA
            (o mancano i permessi). Deve dire NON ok, non «assente»;
          · la tabella C'E' in elenco ma la lettura fallisce: non e' un'installazione
            nuova, e' un guasto -- e va detto.

        Sono i due rami che, se rispondessero «ok», renderebbero il guardiano cieco proprio
        nei casi in cui serve.
        """
        # (a) al posto del file c'e' una cartella -> connect fallisce
        cartella = os.path.join(self.dir, "sono_una_cartella.db")
        os.makedirs(cartella)
        r = wd.verifica_catena_file(cartella)
        self.assertFalse(r["ok"], "un libro che non si apre viene dichiarato integro: %r" % (r,))
        self.assertFalse(r.get("assente"), "scambiato per «assente»: %r" % (r,))

        # (b) la tabella c'e', ma leggerla fallisce -> guasto, non installazione nuova
        vero = os.path.join(self.dir, "finanza.db")
        con = sqlite3.connect(vero)
        con.execute("CREATE TABLE libro_giornale (seq INTEGER)")
        con.commit()
        con.close()
        import fase178_watchdog as modulo
        vero_connect = modulo.sqlite3.connect

        class _ConnCheRompeLaLettura:
            def __init__(self, c):
                self._c = c
                self.row_factory = None

            def execute(self, sql, *a):
                if "libro_giornale" in sql:
                    raise sqlite3.DatabaseError("database disk image is malformed")
                return self._c.execute(sql, *a)

            def close(self):
                self._c.close()

        modulo.sqlite3.connect = lambda p, **k: _ConnCheRompeLaLettura(vero_connect(p, **k))
        try:
            r2 = wd.verifica_catena_file(vero)
        finally:
            modulo.sqlite3.connect = vero_connect
        self.assertFalse(r2["ok"],
                         "la tabella c'e' ma non si legge, e il guardiano dice che va "
                         "tutto bene: %r" % (r2,))
        self.assertFalse(r2.get("assente"),
                         "un guasto di lettura scambiato per installazione nuova: %r" % (r2,))

    # ── LE SOGLIE, ALL'ISTANTE ESATTO ───────────────────────────────────────────────
    def test_le_soglie_scattano_al_punto_GIUSTO(self):
        """Tre confini, e ognuno cambia il verdetto solo NEL PUNTO ESATTO:

          · backup vecchio ESATTAMENTE quanto la soglia -> ancora buono (`>` stretto);
          · disco ESATTAMENTE alla soglia               -> allarme (`>=`);
          · disco ESATTAMENTE al 95%                    -> **critico**, non «avviso».

        Il terzo non e' un dettaglio: «avviso» e «critico» finiscono in due posti diversi
        (il critico sveglia la gente). Un disco pieno significa che SQLite smette di
        scrivere, cioe' il sito fermo: e' il caso in cui la differenza fra i due livelli
        vale davvero qualcosa.
        """
        SOGLIA_ETA, SOGLIA_DISCO = 8 * 3600, 85

        def codici(misure):
            r = wd.valuta(misure, max_eta_backup_sec=SOGLIA_ETA, max_disco_pct=SOGLIA_DISCO)
            return {a["cod"]: a["grav"] for a in r["allarmi"]}

        # backup: esattamente alla soglia = ancora buono; un secondo oltre = avviso
        self.assertNotIn("backup", codici({"eta_backup_sec": SOGLIA_ETA}),
                         "un backup vecchio esattamente quanto la soglia fa gia' scattare "
                         "l'allarme: si grida un secondo troppo presto, ogni volta")
        self.assertIn("backup", codici({"eta_backup_sec": SOGLIA_ETA + 1}))

        # disco: esattamente alla soglia = allarme (un punto sotto, no)
        self.assertNotIn("disco", codici({"disco_pct": SOGLIA_DISCO - 1}))
        self.assertIn("disco", codici({"disco_pct": SOGLIA_DISCO}),
                      "il disco ha raggiunto la soglia e il guardiano tace")

        # gravita': esattamente 95 = critico
        self.assertEqual("avviso", codici({"disco_pct": 94})["disco"])
        self.assertEqual("critico", codici({"disco_pct": 95})["disco"],
                         "al 95% esatto l'allarme e' declassato ad «avviso»: quello e' il "
                         "livello che sveglia qualcuno, e non scatta")
        self.assertEqual("critico", codici({"disco_pct": 99})["disco"])

    # ── LA RIGA DI COMANDO: e' cosi' che il guardiano parla al mondo ────────────────
    def _cli(self, *argomenti):
        """Esegue il modulo come lo esegue il bash del server, e legge il suo JSON."""
        import io
        import json as _json
        import runpy
        import sys
        vecchio_argv, vecchio_out = sys.argv, sys.stdout
        cattura = io.StringIO()
        sys.argv = ["fase178_watchdog.py", "--dati", self.dir, "--backup", self.dir] + \
                   list(argomenti)
        sys.stdout = cattura
        codice = 0
        try:
            runpy.run_path("fase178_watchdog.py", run_name="__main__")
        except SystemExit as e:
            codice = e.code
        finally:
            sys.argv, sys.stdout = vecchio_argv, vecchio_out
        testo = cattura.getvalue().strip()
        try:
            return codice, _json.loads(testo)
        except Exception:
            self.fail("il guardiano non ha stampato un JSON leggibile: %r" % (testo[:300],))

    def test_la_riga_di_comando_riporta_l_uptime_come_gli_e_stato_detto(self):
        """`up = True if a.uptime == "ok" else False if a.uptime == "ko" else None`

        Quattro guasti diversi su una riga sola, e tutti e quattro rovesciano il verdetto
        sull'UPTIME -- che e' l'unica cosa che il guardiano non puo' misurare da solo (un
        processo non puo' dire «sono morto»: glielo dice il controllo esterno). Se questa
        riga sbaglia, un sito GIU' viene riportato come su, o viceversa.

        Si prova attraverso la riga di comando vera, che e' come il bash del server lo
        interroga: provarlo sulla funzione interna non proverebbe questa riga.
        """
        _, ko = self._cli("--uptime", "ko")
        self.assertIn("uptime", [a["cod"] for a in ko["allarmi"]],
                      "detto «sito GIU'», il guardiano non se ne lamenta: %r" % (ko,))
        self.assertFalse(ko["ok"])

        _, ok = self._cli("--uptime", "ok")
        self.assertNotIn("uptime", [a["cod"] for a in ok["allarmi"]],
                         "detto «sito su», il guardiano grida lo stesso: falso allarme "
                         "a ogni giro (%r)" % (ok,))

        _, salta = self._cli("--uptime", "skip")
        self.assertNotIn("uptime", [a["cod"] for a in salta["allarmi"]],
                         "senza informazione sull'uptime il guardiano se la inventa")

    def test_il_codice_di_uscita_dice_la_verita_al_bash(self):
        """Il bash del server guarda il codice d'uscita, non il testo: 0 = tutto bene,
        1 = qualcosa non va. Se quello mente, l'allarme non parte mai -- o parte sempre."""
        codice_ko, _ = self._cli("--uptime", "ko")
        self.assertEqual(1, codice_ko, "sito dichiarato GIU' e il guardiano esce 0: "
                                       "nessun allarme partira' mai")
        codice_ok, r = self._cli("--uptime", "ok")
        self.assertEqual(0 if r["ok"] else 1, codice_ok,
                         "il codice d'uscita non corrisponde al verdetto: %r" % (r,))


class TestIlGuardianoDEVEGuardareANCHELaCI(unittest.TestCase):
    """La CI puo' restare ROSSA per giorni senza che nessuno lo sappia.

    Successo davvero: `master` e' rimasta rossa da lunedi' 31 agosto, e il rosso e'
    stato visto solo 37 ore dopo. Il guardiano gira ogni 10 minuti sul VPS e ha gia'
    il canale che funziona (Telegram, provato nelle due direzioni il 2026-09-01), ma
    guarda solo la MACCHINA: uptime, giornale, backup, disco, db. Non guarda la CI,
    che e' l'unico posto dove si vede che il CODICE e' rotto. Il canale c'era, la
    domanda no.

    Questa guardia pretende TRE direzioni, non due (ferrea 10, D18 punto 2):
      · CI rossa  -> GRIDA
      · CI verde  -> TACE
      · CI ignota -> TACE. E' quella che conta davvero: un giro ancora in corso, o
        GitHub irraggiungibile, non sono un guasto del prodotto. Un allarme che grida
        per quelli e' un falso allarme, e un falso allarme e' un difetto quanto un
        allarme mancato -- perche' insegna a ignorare i segnali, e finisce spento.

    Il tri-stato non e' inventato qui: `uptime_ok` lo usa gia' (True/False/None), e
    `--uptime skip` esiste apposta. Questa guardia ricalca quel precedente.

    ⛔ MA «IGNOTA» PUO' DURARE, E ALLORA IL SILENZIO MENTE. Un solo giro senza
    risposta e' normale e si tace. Venti giri di fila no: la quota di GitHub e' 60
    chiamate l'ora **per indirizzo IP, condivisa** con qualunque altra cosa chiami
    GitHub da quel server, quindi basta un secondo strumento per mandare il watchdog
    in 403 a ogni giro. Rete giu', endpoint cambiato, repository reso privato: tutti
    finiscono in «ignota». E in tutti questi casi il guardiano tace, **e il suo
    silenzio si legge come «tutto bene»**: la cecita' diventa indistinguibile dalla
    salute. E' lo stesso difetto del rinnovo del certificato morto in silenzio.
    ⇒ Quindi la cecita' PROLUNGATA e' un allarme di suo, con un codice DIVERSO: «non
    riesco a leggere la CI da X ore» e' una notizia vera, e non e' «la CI e' rossa».

    Non serve un meccanismo nuovo: e' lo stesso schema del battito del Guardiano dei
    soldi, che questo modulo ha gia' (`segna_battito_guardiano` timbra quando il giro
    RIESCE, `eta_battito_guardiano_sec` misura l'eta', e `valuta` grida se manca o e'
    vecchio). Qui si timbra quando la CI si e' riuscita a LEGGERE, **non quando e'
    verde**: leggere «rossa» E' una lettura riuscita.
    ⛔ E la differenza non e' un dettaglio, e' il motivo per cui va scritta qui: se si
    timbrasse sul verde, una CI rossa per giorni si presenterebbe **anche** come
    «cieca» -- due allarmi per un fatto solo. Cioe' rumore, e il rumore insegna a
    ignorare proprio il rosso che si voleva far vedere. E' il difetto che questo
    progetto teme di piu', ed e' facile da reintrodurre «semplificando».

    ⚠️ LIMITI DICHIARATI (D18 punto 3), cioe' cosa questa guardia NON copre:
      · non prova la RETE: `valuta()` e' pura e riceve misure gia' prese. Che il
        `curl` funzioni davvero e' provato altrove, fuori dalla suite;
      · non sorveglia il caso in cui il watchdog stesso non gira piu': un processo
        morto non timbra niente e non grida niente. Quello lo vede solo la testa
        REMOTA, da fuori;
      · la soglia delle ore e' una scelta, non una misura.
    """

    def test_ci_rossa_GRIDA(self):
        r = wd.valuta({"ci_ok": False})
        self.assertIn("ci", [a["cod"] for a in r["allarmi"]],
                      "la CI e' ROSSA e il guardiano non produce nessun allarme con "
                      "codice `ci`: il rosso resta invisibile, che e' esattamente il "
                      "caso delle 37 ore. Allarmi visti: %r" % (r["allarmi"],))
        grav = [a["grav"] for a in r["allarmi"] if a["cod"] == "ci"][0]
        self.assertEqual("critico", grav,
                         "un `master` rotto e' critico, non un avviso")
        self.assertFalse(r["ok"], "CI rossa e il verdetto complessivo dice che va "
                                  "tutto bene: il bash guarda QUESTO")

    def test_ci_verde_TACE(self):
        r = wd.valuta({"ci_ok": True})
        self.assertNotIn("ci", [a["cod"] for a in r["allarmi"]],
                         "la CI e' VERDE e il guardiano grida lo stesso: un allarme "
                         "che suona sempre viene spento (ferrea 10)")

    def test_ci_ignota_TACE(self):
        """Giro ancora in corso, o GitHub irraggiungibile: non e' un guasto nostro.

        Due forme della stessa cosa: la domanda posta senza risposta (`None`) e la
        domanda mai posta (chiave assente, come nel giro REMOTO=1 dal PC).
        """
        for misure in ({"ci_ok": None}, {}):
            r = wd.valuta(misure)
            self.assertNotIn("ci", [a["cod"] for a in r["allarmi"]],
                             "senza risposta da GitHub il guardiano si inventa un "
                             "rosso e sveglia qualcuno per niente (misure=%r)"
                             % (misure,))

    def test_ci_CIECA_da_troppo_tempo_GRIDA(self):
        """Il terzo stato. Un giro cieco si tace; venti di fila sono una notizia.

        Codice DIVERSO da `ci`: «non riesco a leggere la CI» e «la CI e' rossa» hanno
        rimedi opposti, e un allarme che li confonde manda a cercare nel posto
        sbagliato (e' l'osservabile debole della ferrea 9).

        ⛔ Nessuna soglia passata di proposito: TRENTA GIORNI devono far gridare
        qualunque soglia sensata. Cosi' questa prova non fissa un numero che non e'
        stato misurato, e soprattutto **non puo' diventare verde da sola** il giorno
        che il parametro esiste: passera' solo se `valuta` GIUDICA davvero l'eta'.
        Una prova che diventa verde perche' e' comparso un parametro non ha visto
        niente, ed e' la definizione di verde finto.
        """
        vecchia = wd.valuta({"eta_lettura_ci_sec": 30 * 24 * 3600})
        self.assertIn("ci_cieca", [a["cod"] for a in vecchia["allarmi"]],
                      "la CI non si riesce a leggere da TRENTA GIORNI e il guardiano tace: "
                      "il silenzio si legge come «tutto bene» mentre nessuno sta piu' "
                      "guardando niente. Allarmi visti: %r" % (vecchia["allarmi"],))
        self.assertFalse(vecchia["ok"])

        mai = wd.valuta({"eta_lettura_ci_sec": None})
        self.assertIn("ci_cieca", [a["cod"] for a in mai["allarmi"]],
                      "non e' MAI riuscito a leggere la CI e non lo dice a nessuno: "
                      "e' il caso peggiore, perche' sembra identico a un impianto sano")

    def test_ci_letta_da_POCO_tace(self):
        r = wd.valuta({"eta_lettura_ci_sec": 600})
        self.assertNotIn("ci_cieca", [a["cod"] for a in r["allarmi"]],
                         "la CI e' stata letta dieci minuti fa e il guardiano grida "
                         "«cieco»: un allarme che suona sempre viene spento")

    def test_cecita_non_giudicata_se_non_e_stata_MISURATA(self):
        """Stessa disciplina di `eta_backup_sec` e del battito: la chiave ASSENTE vuol
        dire «non l'ho guardato», e non si giudica cio' che non si e' guardato.

        Senza questo, la testa REMOTA (`REMOTO=1` dal PC, che la CI non la interroga)
        griderebbe «cieco» a ogni giro: un falso allarme perenne.
        """
        r = wd.valuta({"uptime_ok": True})
        self.assertNotIn("ci_cieca", [a["cod"] for a in r["allarmi"]],
                         "nessuno ha misurato la lettura della CI e il guardiano "
                         "grida lo stesso: %r" % (r["allarmi"],))


class TestUnROSSOGIASUPERATONonPuoGRIDAREPERSEMPRE(unittest.TestCase):
    """UN CONTROLLO CHE E' FALLITO E POI E' PASSATO NON E' UN GUASTO: E' UN GUASTO RISOLTO.

    ⛔ IL DIFETTO VERO, MISURATO IL 2026-09-07 SU `ae69c1f` (master).
    La sentinella esterna fallisce un giro per un buco di rete, e lo rifa' 4 ore dopo:

        00:06:18  il-sito-risponde-e-la-sentinella-e-viva  ->  failure
        04:39:01  il-sito-risponde-e-la-sentinella-e-viva  ->  success   (LO STESSO controllo)

    GitHub elenca TUTTI E DUE i tentativi sotto lo stesso commit -- e' il suo modo di
    tenere lo storico, non un errore. Ma `watchdog.sh` conta le conclusioni una per una,
    senza chiedersi quale sia l'ULTIMA di ogni controllo: quindi vede ancora un rosso e
    grida. Misurato sul registro del VPS: allarme ogni 10 minuti dalle 04:50 alle 08:50,
    circa VENTICINQUE allarmi per un rosso che era gia' stato smentito alle 04:39.

    🔑 E non si spegne da solo. Finche' master resta su quel commit, quel `failure` resta
    nella lista: l'unica cosa che zittisce l'allarme e' un commit nuovo. Cioe' il guardiano
    non puo' piu' tornare sereno per conto suo, qualunque cosa faccia la macchina.

    ⛔ PERCHE' E' GRAVE QUANTO UN ALLARME MANCATO (regola ferrea 10). Un allarme che suona
    quando tutto va bene insegna a ignorarlo, e il giorno che suona per un guasto vero e'
    gia' stato declassato a rumore. Qui e' peggio del solito, perche' il messaggio dice
    *«c'e' un difetto che nessuno sta vedendo»*: manda a cercare un guasto che non c'e'.

    Nota di metodo: qui NON si cerca una parola nel testo dello script -- un commento la
    soddisferebbe (sbaglio S6, gia' pagato con `server_tokens`). Si ESTRAGGONO dallo
    script vero le righe che decidono, e si ESEGUONO passando un caso finto. Se cambiano
    forma, questa guardia non le trova e lo dice, invece di passare per inerzia.
    """

    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "watchdog.sh")

    def _risposta_github(self, tentativi):
        """Un corpo come quello vero di GitHub.

        `tentativi` = [(nome, conclusione, quando), ...]. L'ora c'e' perche' e' l'unica
        cosa che dice quale tentativo e' l'ULTIMO: l'ordine nella lista non lo dice, e
        fidarsene sarebbe una premessa non dichiarata che un giorno cade in silenzio.
        """
        return json.dumps({"check_runs": [
            {"name": n, "status": "completed", "conclusion": c, "started_at": q}
            for n, c, q in tentativi]})

    def _shell_posix(self):
        """La shell con cui si esegue uno script `sh`, o None. E si PROVA che funzioni.

        Su Linux basta il PATH. Su Windows la suite parte da PowerShell, il cui PATH non ha
        `sh` -- ed e' lo sbaglio S11: la stessa domanda dà due risposte a seconda della
        shell da cui la fai. Una shell POSIX c'e' lo stesso, la installa Git: si ricava da
        dove sta `git`, invece di arrendersi e saltare il controllo.

        ⛔ E OGNI CANDIDATA SI METTE ALLA PROVA PRIMA DI USARLA (D18 punto 1: un metro
        storto va scoperto dal metro). Misurato il 2026-09-07 su questa macchina:
        `shutil.which("bash")` da PowerShell risponde `C:\\Windows\\system32\\bash.EXE`,
        che NON e' una shell -- e' il lanciatore di WSL, e senza distribuzione installata
        stampa «Sottosistema Windows per Linux non ha distribuzioni installate» **in UTF-16
        sullo standard output**, con stderr VUOTO ed esito 1. Un candidato che esiste, si
        lancia, e non e' quello che credi: senza questa prova la guardia sarebbe diventata
        rossa parlando dello script, mentre il guasto era nel suo stesso attrezzo (S3).
        """
        candidate = []
        trovata = shutil.which("sh")
        if trovata:
            candidate.append(trovata)
        git = shutil.which("git")
        if git:
            radice = os.path.dirname(os.path.dirname(git))   # ...\Git\cmd\git.exe -> ...\Git
            for pezzi in (("bin", "sh.exe"), ("usr", "bin", "sh.exe"),
                          ("bin", "bash.exe"), ("usr", "bin", "bash.exe")):
                candidate.append(os.path.join(radice, *pezzi))
        # `bash` dal PATH per ULTIMO, apposta: su Windows e' quasi sempre WSL.
        trovata = shutil.which("bash")
        if trovata:
            candidate.append(trovata)

        for c in candidate:
            if os.path.exists(c) and self._risponde_pronta(c):
                return c
        return None

    def _risponde_pronta(self, shell):
        """True solo se quel binario ESEGUE davvero e risponde quello che ci si aspetta.

        ⛔ Non basta che il file esista: `C:\\Windows\\system32\\bash.EXE` esiste, si lancia,
        e non e' una shell. La domanda non e' «c'e' qualcosa?» ma «c'e' LA cosa?».
        """
        try:
            p = subprocess.run(  # nosec B603 - nessuna shell=True, comando costante  # noqa: S603
                [shell, "-c", "printf pronta"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return False
        return p.returncode == 0 and p.stdout.strip() == "pronta"

    def _righe_che_giudicano(self):
        """Le righe DELLO SCRIPT che trasformano la risposta di GitHub in ko/ok."""
        with open(self.SCRIPT, encoding="utf-8", errors="replace") as f:
            righe = f.read().replace("\r\n", "\n").split("\n")
        inizio = next((i for i, r in enumerate(righe) if r.strip().startswith("rossi=")), None)
        self.assertIsNotNone(
            inizio, "in %s non c'e' piu' nessuna riga che comincia con `rossi=`: questa "
                    "guardia non sa piu' dove guardare. Va ri-ancorata, non tolta."
                    % self.SCRIPT)
        fine = next((i for i in range(inizio, len(righe)) if "CI=ko" in righe[i]), None)
        self.assertIsNotNone(fine, "trovato `rossi=` ma non la riga che assegna CI=ko")
        return "\n".join(righe[inizio:fine + 1])

    def _giudizio_dello_script(self, tentativi):
        """Esegue quelle righe con una risposta finta e restituisce il verdetto (ko/ok)."""
        sh = self._shell_posix()
        # ⛔ QUI NON SI SALTA. Un `skipTest` perche' «manca la shell» sarebbe un test che si
        #    assolve da solo per una condizione che riguarda proprio cio' che deve
        #    verificare (uno script sh): sparirebbe dal rapporto come «saltato» e nessuno
        #    lo leggerebbe piu'. Lo prende gia' `prima_di_lanciare.py`, controllo 3, e ha
        #    bocciato la prima stesura di questa classe. Una shell POSIX non e' opzionale
        #    in questo progetto: su Linux c'e' sempre, su Windows la porta Git.
        self.assertIsNotNone(
            sh, "nessuna shell POSIX trovata, nemmeno quella di Git: qui non si puo' "
                "eseguire uno script del progetto, e questo e' un guasto dell'ambiente "
                "da riparare -- non un collaudo da saltare")
        blocco = self._righe_che_giudicano()
        # `$PY` e' l'interprete che lo script si cerca da solo poco piu' sopra: qui gli si
        # passa QUESTO, cosi' la guardia prova la riga vera senza dipendere dal PATH della
        # shell -- che su Windows e su Linux non e' lo stesso (sbaglio S11).
        programma = ("PY=%s\nJ=\"$(cat)\"\n" % shlex.quote(sys.executable.replace("\\", "/"))
                     + blocco + '\nprintf "%s" "$CI"\n')
        # ⛔ QUESTO `nosec` NON SI TOGLIE, E QUI C'E' IL PERCHE' (chiesto dalla corsia B il
        #    2026-09-08: «fra sei mesi qualcuno lo trovera' e vorra' toglierlo»).
        #    La regola di casa e' giusta -- se un sottoprocesso non compra niente, non si
        #    apre, e il `nosec` sarebbe permanente per nulla (vedi `test_pipeline_ci.py`,
        #    dove il TextTestRunner in-processo ha sostituito un sottoprocesso inutile).
        #    Qui pero' compra l'unica cosa che Python non sa fare: ESEGUIRE UNA SHELL POSIX.
        #    Le due alternative sono tutt'e due peggio del rilievo:
        #      · riscrivere in Python la logica di `watchdog.sh` -> una SECONDA copia del
        #        criterio, cioe' due giudici e nessuno che sappia quale credere: e'
        #        esattamente la malattia che questa guardia esiste per curare;
        #      · cercare parole nel file -> un commento la soddisferebbe (sbaglio S6, gia'
        #        pagato con `server_tokens`).
        #    Nessuna `shell=True`, comando in lista, e il programma eseguito sono righe
        #    ESTRATTE dal nostro stesso script piu' una risposta finta costruita qui dentro:
        #    nessun input esterno tocca questa chiamata.
        p = subprocess.run(  # nosec B603 - vedi il blocco qui sopra  # noqa: S603
            [sh, "-c", programma], input=self._risposta_github(tentativi),
            capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, "le righe estratte non girano: %s" % p.stderr)
        verdetto = p.stdout.strip()
        self.assertNotEqual(verdetto, "cieco",
                            "il verdetto e' «cieco»: l'interprete passato come $PY non ha "
                            "prodotto un numero, quindi questa guardia starebbe misurando "
                            "se stessa invece dello script (sbaglio S3). stderr=%r"
                            % p.stderr)
        return verdetto

    def test_un_controllo_RIFATTO_e_PASSATO_non_e_piu_rosso(self):
        """Il caso vero del 2026-09-07: stesso controllo, prima fallito e poi passato."""
        verdetto = self._giudizio_dello_script([
            ("altro-job", "success", "2026-09-06T22:25:00Z"),
            ("il-sito-risponde-e-la-sentinella-e-viva", "failure", "2026-09-07T00:06:18Z"),
            ("il-sito-risponde-e-la-sentinella-e-viva", "success", "2026-09-07T04:39:01Z"),
        ])
        self.assertEqual(
            verdetto, "ok",
            "il guardiano conta ancora il tentativo VECCHIO: dice %r mentre l'ultimo "
            "esito di ogni controllo e' verde. Cosi' l'allarme non puo' spegnersi finche' "
            "master non si sposta, e grida ogni 10 minuti per un guasto gia' risolto "
            "(regola ferrea 10: un falso allarme e' grave quanto uno mancato)." % verdetto)

    def test_ma_un_rosso_ANCORA_IN_PIEDI_deve_continuare_a_gridare(self):
        """L'altra direzione, obbligatoria: riparando non si deve diventare ciechi.

        Un controllo il cui ULTIMO esito e' rosso resta un allarme, anche se prima era
        passato. Senza questa meta', la riparazione potrebbe spegnere l'allarme sempre --
        e un guardiano muto e' il difetto che questo file esiste per impedire.
        """
        verdetto = self._giudizio_dello_script([
            ("altro-job", "success", "2026-09-07T01:00:00Z"),
            ("un-controllo", "success", "2026-09-07T01:00:00Z"),   # prima andava
            ("un-controllo", "failure", "2026-09-07T05:00:00Z"),   # ADESSO e' rotto
        ])
        self.assertEqual(verdetto, "ko",
                         "l'ultimo esito di `un-controllo` e' rosso e il guardiano tace "
                         "(%r): questo e' l'allarme mancato." % verdetto)

    def test_NON_decide_l_ORDINE_nella_lista_ma_QUANDO(self):
        """Lo stesso caso, con i due tentativi elencati AL CONTRARIO.

        ⛔ Serve a impedire una riparazione comoda e sbagliata: «tieni l'ultimo elemento
        della lista». GitHub non promette nessun ordine, e una riparazione che ci si
        appoggia funziona finche' l'ordine non cambia -- poi sbaglia in silenzio, che e'
        il modo peggiore. Qui il rosso e' scritto DOPO il verde, ma e' PIU' VECCHIO.
        """
        verdetto = self._giudizio_dello_script([
            ("un-controllo", "success", "2026-09-07T04:39:01Z"),   # il piu' RECENTE
            ("un-controllo", "failure", "2026-09-07T00:06:18Z"),   # piu' vecchio, ma dopo
        ])
        self.assertEqual(verdetto, "ok",
                         "il verdetto e' %r: sta decidendo l'ORDINE nella lista invece "
                         "dell'ora. Funzionerebbe oggi e sbaglierebbe il giorno che "
                         "GitHub cambia l'ordine, senza dirlo a nessuno." % verdetto)

    def test_e_un_JOB_SCADUTO_resta_rosso(self):
        """`cancelled` non e' fra i buoni: e' il caso vero del 1 settembre, gia' scritto
        nello script. Qui si pretende che la riparazione non se lo porti via."""
        self.assertEqual(
            self._giudizio_dello_script([("un-job", "cancelled", "2026-09-07T05:00:00Z")]),
            "ko", "un job SCADUTO non viene piu' visto come rosso")


class TestIlWatchdogGuardaLOrologioDelServer(unittest.TestCase):
    """⛔ D20 — scritta PRIMA del blocco nello script e vista ROSSA senza. Ricerca R3
    (2026-09-15): se l'orologio del server deriva oltre 5 minuti, Stripe rifiuta i webhook
    come replay (fase87, tolleranza 300 s = librerie Stripe) e i pagamenti restano fermi SENZA
    una riga d'errore: un guasto muto per costruzione, che si vede solo da fuori. Il watchdog
    chiede a `timedatectl`. Qui si eseguono LE RIGHE VERE dello script -- non una copia in
    Python, non una ricerca di parole (sbaglio S6) -- con l'esito di `timedatectl` finto, e le
    due direzioni stanno nella stessa prova («meno guardie», il fondatore, 15/9). La shell
    POSIX si trova e si prova come fa la classe qui sopra, che ne presta i due metodi."""

    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "watchdog.sh")
    _shell_posix = TestUnROSSOGIASUPERATONonPuoGRIDAREPERSEMPRE._shell_posix
    _risponde_pronta = TestUnROSSOGIASUPERATONonPuoGRIDAREPERSEMPRE._risponde_pronta

    def _righe_dell_orologio(self):
        with open(self.SCRIPT, encoding="utf-8", errors="replace") as f:
            righe = f.read().replace("\r\n", "\n").split("\n")
        inizio = next((i for i, r in enumerate(righe)
                       if r.startswith("# ── l'orologio del server")), None)
        self.assertIsNotNone(inizio, "in %s non c'e' il blocco dell'orologio del server: se "
                                     "l'hanno spostato questa guardia va ri-ancorata, non tolta"
                                     % self.SCRIPT)
        fine = next((i for i in range(inizio, len(righe))
                     if righe[i].startswith("# ── fine orologio")), None)
        self.assertIsNotNone(fine, "trovato l'inizio del blocco dell'orologio ma non la fine")
        return "\n".join(righe[inizio:fine + 1])

    def _allarmi(self, esito_timedatectl):
        sh = self._shell_posix()
        self.assertIsNotNone(sh, "nessuna shell POSIX trovata, nemmeno quella di Git: e' un "
                                 "guasto dell'ambiente da riparare, non un collaudo da saltare")
        programma = ('REMOTO=0\nattivi=""\nadd(){ attivi="$attivi$1\n"; }\n'
                     'NTP_SYNC_OVERRIDE=%s\n' % esito_timedatectl
                     + self._righe_dell_orologio() + '\nprintf "%s" "$attivi"\n')
        p = subprocess.run(  # nosec B603 - righe ESTRATTE dal nostro script, nessun input esterno  # noqa: S603
            [sh, "-c", programma], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, "le righe estratte non girano: %s" % p.stderr)
        return p.stdout

    def test_orologio_NON_sincronizzato_grida_e_sincronizzato_tace(self):
        self.assertIn("ntp|critico|", self._allarmi("no"),
                      "timedatectl dice `no` e il watchdog tace: i pagamenti si fermerebbero "
                      "in silenzio, che e' l'allarme mancato")
        self.assertEqual("", self._allarmi("yes").strip(),
                         "timedatectl dice `yes` e il watchdog grida: falso allarme (ferrea 10)")


class TestIlTelegramPortaTutteLeRigheAncheLUltima(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sullo script di produzione (2026-09-16).

    IL DIFETTO, misurato sul registro del VPS: dal 18/7 il watchdog ha composto 386 allarmi
    Telegram e 330 avevano UNA riga sola -- e sono arrivati al fondatore VUOTI (intestazione e
    data, nessun motivo). Con due allarmi si leggeva solo il primo. Il Guardiano dei soldi, che
    e' quasi sempre l'ultima riga, non e' MAI stato letto da nessuno.

    La causa e' una riga: `printf '%s' "$attivi" | while read ...`. `attivi` esce da una
    sostituzione `$(...)`, che toglie l'a-capo finale; `read` sull'ultima riga senza a-capo
    riempie le variabili ma ritorna 1, e il `while` non esegue il corpo: l'ultima riga si perde
    SEMPRE. Nessuna guardia lo controllava: c'erano prove sul CANALE (`curl -f`), nessuna sul
    TESTO che arriva a una persona.

    Qui si ESEGUONO le righe vere che compongono il messaggio, con `telegram` sostituita da una
    funzione che stampa il testo e `date` fissata: le due direzioni stanno nella stessa prova
    (con due allarmi si leggono tutti e due, con uno si legge quello, e non compare niente in
    piu'). La shell POSIX si trova e si prova come nelle classi qui sopra.
    """

    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "watchdog.sh")
    _shell_posix = TestUnROSSOGIASUPERATONonPuoGRIDAREPERSEMPRE._shell_posix
    _risponde_pronta = TestUnROSSOGIASUPERATONonPuoGRIDAREPERSEMPRE._risponde_pronta

    def _righe_che_compongono(self):
        with open(self.SCRIPT, encoding="utf-8", errors="replace") as f:
            righe = f.read().replace("\r\n", "\n").split("\n")
        inizio = next((i for i, r in enumerate(righe) if r.strip().startswith('testo="')), None)
        self.assertIsNotNone(inizio, "in %s non c'e' piu' la riga `testo=\"` che compone il Telegram: "
                                     "questa guardia va ri-ancorata, non tolta" % self.SCRIPT)
        fine = next((i for i in range(inizio, len(righe)) if 'telegram "$testo"' in righe[i]), None)
        self.assertIsNotNone(fine, "trovato `testo=\"` ma non la riga `telegram \"$testo\"`")
        return "\n".join(righe[inizio:fine + 1])

    def _corpo_del_messaggio(self, *allarmi):
        """Le righe FRA l'intestazione e la data: devono essere esattamente gli allarmi."""
        sh = self._shell_posix()
        self.assertIsNotNone(sh, "nessuna shell POSIX trovata, nemmeno quella di Git: e' un guasto "
                                 "dell'ambiente da riparare, non un collaudo da saltare")
        # `attivi` si costruisce come nello script, dentro `$(...)`: e' proprio quella sostituzione a
        # togliere l'a-capo finale. Costruirlo in un altro modo proverebbe un'altra cosa (sbaglio S3).
        programma = ("scope=vps\n"
                     "attivi=\"$(printf '%s' " + shlex.quote("\n".join(sorted(allarmi))) + ")\"\n"
                     "telegram(){ printf '%s' \"$1\"; }\n"
                     "date(){ echo 2026-09-16 12:00; }\n"
                     + self._righe_che_compongono() + "\n")
        p = subprocess.run(  # nosec B603 - righe ESTRATTE dal nostro script, nessun input esterno  # noqa: S603
            [sh, "-s"], input=programma, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, "le righe estratte non girano: %s" % p.stderr)
        righe = p.stdout.split("\n")
        self.assertTrue(len(righe) >= 2 and "WATCHDOG" in righe[0] and righe[-1].endswith("UTC"),
                        "il messaggio non ha la forma attesa (intestazione ... data UTC): %r" % p.stdout)
        return righe[1:-1]

    def test_con_due_allarmi_si_leggono_TUTTI_E_DUE_e_con_uno_si_legge_QUELLO(self):
        corpo = self._corpo_del_messaggio("a|critico|PRIMA RIGA", "b|avviso|ULTIMA RIGA")
        self.assertEqual(corpo, ["\U0001f534 PRIMA RIGA", "⚠️ ULTIMA RIGA"],
                         "il Telegram NON porta tutte le righe: e' il messaggio vuoto o a meta' che il "
                         "fondatore riceve dal 18/7 (330 allarmi su 386 arrivati vuoti). Corpo letto: %r"
                         % (corpo,))
        self.assertEqual(self._corpo_del_messaggio("guardiano_anomalo|critico|SOLA RIGA"),
                         ["\U0001f534 SOLA RIGA"],
                         "con un allarme solo il Telegram arriva VUOTO: e' proprio il caso del Guardiano dei "
                         "soldi, che non e' mai stato letto")


if __name__ == "__main__":
    unittest.main()
