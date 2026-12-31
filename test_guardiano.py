"""GUARDIA — il Guardiano degli stati impossibili (fase186) VEDE davvero le anomalie.

Nato dall'audit del 2026-07-22: tre indagini convergevano su una lacuna — nessuno
controlla in automatico gli stati che non dovrebbero poter esistere, e nessuno grida.
Il Guardiano colma quel buco. Ma un guardiano che non ha mai visto un'anomalia non e' un
guardiano: e' un ornamento. Qui gli si mette davanti, uno per uno, ogni stato impossibile
e si pretende che se ne accorga; e su un sistema sano deve tacere.

Stati messi alla prova:
  · ESCROW BLOCCATO: una garanzia il cui rilascio automatico e' passato da giorni;
  · BONIFICO FERMO: un payout 'maturato' vecchio di settimane;
  · PAYOUT ORFANO: un payout dovuto a un host che non esiste;
  · e su tutto pulito -> nessun allarme (mai gridare al lupo per un ritardo normale).
"""

import dataclasses
import shutil
import tempfile
import time
import unittest
from unittest import mock

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
import fase186_guardiano as G
import fase202_invarianti_archivi as archivi
import fase83_server
from test_freno_bonifici import _BancoDelFreno


class _Base(unittest.TestCase):

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"G" * 32, con_registrazione_host=True,
            db_catalogo="%s/c.db" % d, db_inventario="%s/i.db" % d,
            db_registro_host="%s/r.db" % d, db_garanzia="%s/g.db" % d,
            db_payout="%s/y.db" % d, db_pendenti="%s/p.db" % d,
            db_accettazioni="%s/a.db" % d, db_tassa_comunale="%s/t.db" % d))
        self.now = int(time.time())


class TestSistemaSanoNessunAllarme(_Base):

    def test_su_tutto_pulito_il_guardiano_TACE(self):
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertTrue(rep["pulito"], "grida su un sistema sano: %s" % rep["anomalie"])
        self.assertEqual(rep["conta"], 0)


class TestControlloCieco(_Base):
    """«PULITO» e «NON HO POTUTO GUARDARE» non sono la stessa cosa.

    Il Guardiano avvolge tutti i suoi controlli in `_prova`, che cattura qualunque errore e
    ritorna None; il chiamante fa `if ric:` e la categoria SPARISCE dall'elenco. Poi
    `conta = 0` -> `pulito = True` -> nessuna email. Tradotto: se un controllo va in errore,
    il Guardiano dichiara che va tutto bene mentre e' CIECO su quel fronte -- e i fronti sono
    otto, fra cui la riconciliazione con Stripe e gli escrow che pagano l'host.

    E' lo stesso difetto di forma trovato altrove il 2026-07-30 (il test che pretendeva il
    comando che spegne il sito, il log che diceva «blocco temporaneo» su un'app murata, il
    credito «non consumato» confuso con «niente da consumare»): uno strumento che rassicura
    invece di controllare.

    VISTO ROSSO sul codice vecchio: con un archivio guasto rispondeva pulito=True, conta=0.
    """

    class _ArchivioRotto:
        """Qualunque cosa gli si chieda, esplode. Simula un DB corrotto o irraggiungibile."""
        def __getattr__(self, nome):
            def _boom(*a, **k):
                raise RuntimeError("archivio guasto: %s" % nome)
            return _boom

    def test_un_controllo_che_esplode_NON_puo_diventare_tutto_pulito(self):
        self.sys.garanzia = self._ArchivioRotto()          # rompe il controllo escrow
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertFalse(rep["pulito"],
                         "un controllo esploso e' stato scambiato per «tutto a posto»: %r" % rep)
        self.assertGreater(rep["conta"], 0, "il conteggio ignora i controlli ciechi: %r" % rep)
        self.assertIn("controllo_cieco", rep["anomalie"],
                      "il Guardiano deve DICHIARARE cosa non ha potuto guardare: %r" % rep)

    def test_l_allarme_dice_QUALE_controllo_e_cieco(self):
        """Non basta gridare: serve sapere su cosa siamo ciechi, o l'email e' inutile."""
        self.sys.payout = self._ArchivioRotto()            # rompe bonifici fermi/orfani
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        ciechi = rep["anomalie"].get("controllo_cieco") or []
        self.assertTrue(any("payout" in str(c) for c in ciechi),
                        "l'elenco dei ciechi non nomina il controllo rotto: %r" % (ciechi,))

    def test_e_l_email_di_allarme_lo_scrive(self):
        self.sys.garanzia = self._ArchivioRotto()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        html = G.riassunto_html(rep)
        self.assertIn("non ha potuto", html.lower(),
                      "l'email non spiega che un controllo non ha potuto girare: %s" % html[:400])


class TestControlloCiecoSILENZIOSO(_Base):
    """LA STESSA MALATTIA DELLA CLASSE QUI SOPRA, MA SENZA RUMORE -- e per questo peggiore.

    `TestControlloCieco` copre la forma RUMOROSA: un archivio esplode, `_prova` cattura
    l'eccezione e mette il controllo fra i ciechi. Funziona.

    Ma `_riconciliazione` (fase186_guardiano.py) esce con `None` in DUE situazioni diverse:
      · riga 76 -> Stripe non e' configurato: NON HO GUARDATO;
      · riga 84 -> `rep["ok"]`: HO GUARDATO E TUTTO QUADRA.
    Chi chiama riceve lo stesso identico valore, e `_prova` mette fra i ciechi **solo chi
    solleva un'eccezione**. Quindi la prima situazione non lascia traccia da nessuna parte:
    niente anomalia, niente cieco, `conta` resta 0, `pulito` diventa True. Non c'e' nemmeno
    una riga di log, mentre la forma rumorosa almeno ne scrive una.

    E' esattamente il buco che il commento a `scansiona` (riga 316) dichiara di aver chiuso:
    *«un controllo fallito NON e' un controllo pulito»*. Chiuso per una forma su due.

    MISURATO il 2026-08-15 sul banco di prova di questo file, che non passa nessuna chiave
    Stripe (`ConfigCasaVIP.stripe_secret_key` vale "" di serie, fase81:59):
        pulito = True | conta = 0 | anomalie = []
    Cioe' il Guardiano dichiara tutto a posto AVENDO SALTATO il confronto dei conti con la
    banca, che e' il controllo piu' importante che ha. Il test «su tutto pulito il Guardiano
    TACE», in cima a questo file, oggi passa APPOGGIANDOSI a questo difetto.

    ⛔ E la riparazione non puo' essere «alzare un allarme»: senza Stripe non c'e' nessuna
    anomalia da segnalare, e gridare sarebbe un FALSO ALLARME (regola ferrea 10, che li
    considera gravi quanto un allarme mancato -- insegnano a ignorare i segnali). La forma
    giusta e' quella che il progetto usa gia' ovunque, dal pre-volo al pre-fatto: i
    NON ESEGUITI si dichiarano A PARTE, e un non eseguito non e' un successo (sbaglio S7).
    """

    def _pretendi_niente_stripe(self):
        """La premessa di questi tre test: il banco NON ha una chiave Stripe.

        Non la si IMPOSTA (`ConfigCasaVIP` e' un dataclass frozen: assegnare solleva
        `FrozenInstanceError`), la si VERIFICA. E la si verifica invece di darla per buona,
        perche' il giorno che qualcuno mettesse una chiave nel banco questi tre test
        smetterebbero di provare cio' che dicono e resterebbero verdi: e' lo sbaglio S7,
        un controllo che da' OK quando la premessa manca.
        """
        self.assertFalse(
            getattr(self.sys.config, "stripe_secret_key", "") or "",
            "premessa non valida: il banco di prova ha una chiave Stripe, quindi la "
            "riconciliazione VIENE eseguita e questi test non provano piu' niente")

    def test_SENZA_STRIPE_il_rapporto_DICHIARA_di_non_aver_guardato(self):
        """Il Guardiano deve dire cosa NON ha potuto controllare, non solo cosa ha trovato."""
        self._pretendi_niente_stripe()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        non_eseguiti = rep.get("non_eseguiti") or []
        self.assertTrue(
            any("riconcili" in str(c) for c in non_eseguiti),
            "il confronto dei conti con Stripe NON e' stato eseguito (manca la chiave) e il "
            "rapporto non lo dichiara da nessuna parte: dice «tutto quadra» su un fronte che "
            "non ha nemmeno guardato. Rapporto: %r" % (rep,))

    def test_ma_NON_diventa_un_FALSO_ALLARME(self):
        """L'altra direzione (D18 punto 2): dichiararlo non vuol dire gridare.

        Senza Stripe non c'e' NIENTE che non va: c'e' una cosa che non si e' potuta
        guardare. Se questa distinzione si perde, il Guardiano manda un'email ogni giorno
        su una macchina sana -- e un allarme sempre acceso viene spento da chi lo riceve.
        """
        self._pretendi_niente_stripe()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertTrue(rep["pulito"],
                        "senza Stripe non c'e' nessuna ANOMALIA: c'e' un controllo non "
                        "eseguito. Trasformarlo in allarme e' un falso allarme: %r" % (rep,))
        self.assertEqual(rep["conta"], 0, "un non eseguito non si conta fra le anomalie")
        self.assertNotIn("riconciliazione_stripe", rep["anomalie"])

    def test_e_CHI_LEGGE_L_EMAIL_lo_vede(self):
        """COSTRUITO non basta: dev'essere COLLEGATO a chi decide (regola #23).

        Un rapporto che dichiara i non eseguiti in un campo che nessuno stampa non protegge
        nessuno. Il gemello rumoroso ha gia' la sua prova (`test_e_l_email_di_allarme_lo
        _scrive`): qui si pretende la stessa cosa per la forma silenziosa.
        """
        self._pretendi_niente_stripe()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        html = G.riassunto_html(rep).lower()
        self.assertIn("non eseguit", html,
                      "l'email non dice che un controllo non ha potuto girare, quindi chi la "
                      "legge crede che sia stato guardato tutto: %s" % html[:400])


class TestGiroTroncatoNonEUnVerdetto(_Base):
    """UN GIRO CHE NON HA FINITO DI GUARDARE NON DEVE DIRE NE' «ok» NE' «allarme».

    La classe qui sopra copre la premessa MANCANTE: non ho guardato perche' non potevo
    (niente chiave Stripe). Questa copre il caso opposto e piu' insidioso -- la premessa
    C'E', il giro PARTE, e si ferma a meta'.

    Perche' non e' un dettaglio. `fase182` legge Stripe a pagine e si ferma a un tetto
    anti-runaway (`_MAX_PAGINE`); il giornale invece lo legge INTERO. Quindi un giro
    troncato non perde fantasmi: ne INVENTA. Le sessioni che non ha fatto in tempo a
    leggere diventano «solo_giornale», cioe' prenotazioni sanissime che risultano
    incassate da noi e sconosciute a Stripe. `fase182` lo sa, lo dichiara (`parziale`,
    `troncati`) e lo dichiara proprio perche' chi legge non scambi quel referto per un
    verdetto -- il suo commento lo scrive per esteso.

    MISURATO il 2026-08-28 su 8354e10: quei due campi non li legge NESSUNO.
        grep -rn "parziale\\|troncati" --include=*.py .    (fuori da fase182 e collaudi/)
        -> zero righe
    `_riconciliazione` guarda solo `rep["ok"]` e ricostruisce le anomalie dagli elenchi.
    Quindi oggi un giro troncato manda un'email di ALLARME CRITICO che elenca
    prenotazioni sane. E' un falso allarme sui soldi, e la regola ferrea 10 lo considera
    grave quanto un allarme mancato: insegna a ignorare i segnali.
    E capita proprio quando i movimenti sono tanti -- cioe' quando i soldi sono tanti.

    Lo strumento giusto il progetto ce l'ha gia' e lo usa un ramo piu' in la':
    `NON_ESEGUITO` e il canale `non_eseguiti`. Un giro troncato appartiene li': non e'
    «qualcosa non va», e' «non ho finito di guardare» (sbaglio S7).

    ⛔ COSA QUESTA GUARDIA NON COPRE (D18 punto 3), perche' non sembri chiuso di piu':
    la GIUNTURA fra `fase83_server._tick_guardiano` e questo referto resta scoperta.
    L'email parte solo `if not rep.get("pulito")`, quindi un non eseguito su una macchina
    per il resto sana non raggiunge nessuno. Quello dipende da una decisione del fondatore
    (la mail anche quando tutto quadra) e qui NON si asserisce: una guardia che pretende
    una decisione non ancora presa nasce rossa per finta, e verrebbe spenta invece che
    ascoltata. E il pezzo a monte non e' comunque raggiungibile da un test: e' una
    funzione annidata, avviata come thread demone con un ciclo infinito.
    """

    # Non e' una chiave e non deve somigliarne a una: `_riconciliazione` guarda solo se
    # la stringa e' vuota o piena (`if not sk`), quindi qui basta che sia piena.
    _NON_UNA_CHIAVE = "banco-di-prova-nessuna-chiave-vera"

    def _banco_col_giro_troncato(self):
        """Stripe CONFIGURATO (se no si ricade nella classe sopra) e `riconcilia`
        sostituita da un referto TRONCATO: nessuna rete, nessuno Stripe vero."""
        import fase182_riconciliazione as R
        # Il banco SENZA chiave si tiene da parte: serve al confronto del secondo test.
        self.sys_senza_chiave = self.sys
        self.sys = crea_sistema(dataclasses.replace(
            self.sys.config, stripe_secret_key=self._NON_UNA_CHIAVE))
        self.addCleanup(setattr, R, "riconcilia", R.riconcilia)
        R.riconcilia = lambda *a, **k: {
            "ok": False, "giorni": 30, "da_ts": self.now - 30 * 86400,
            "parziale": True, "troncati": ["checkout/sessions"],
            "fantasmi": 2, "sessioni_pagate": 2, "incassi_giornale": 4,
            "solo_stripe": [],
            # I DUE FANTASMI INVENTATI DAL TRONCAMENTO: prenotazioni sane, incassate
            # davvero, che Stripe conosce benissimo -- solo, non siamo arrivati a leggerle.
            "solo_giornale": [{"riferimento": "prova-una", "cents": 12000, "valuta": "EUR"},
                              {"riferimento": "prova-due", "cents": 9500, "valuta": "EUR"}],
            "importo_diverso": [],
            "confronti": {"incassi": {"stripe": {}, "giornale": {}, "delta": {}},
                          "rimborsi": {"stripe": {}, "giornale": {}, "delta": {}},
                          "transfer": {"stripe": {}, "giornale": {}, "delta": {}}}}

    def _pretendi_che_il_confronto_SIA_PARTITO(self):
        """La premessa, verificata e non supposta.

        Senza questo controllo i due test qui sotto passerebbero per il motivo sbagliato:
        `_riconciliazione` uscirebbe con `NON_ESEGUITO` gia' alla prima riga (manca la
        chiave), e la guardia direbbe verde senza aver mai toccato il codice del
        troncamento -- proverebbe la classe sopra, non questa. E' lo sbaglio S7 applicato
        alla guardia stessa: un controllo che da' OK quando la premessa manca."""
        self.assertTrue(
            getattr(self.sys.config, "stripe_secret_key", "") or "",
            "premessa non valida: senza chiave il confronto non parte nemmeno, e questi "
            "test proverebbero la premessa mancante invece del giro troncato")
        self.assertIsNotNone(
            getattr(self.sys, "finanza", None),
            "premessa non valida: senza giornale il confronto non parte nemmeno")

    def test_un_giro_TRONCATO_non_grida_su_prenotazioni_sane(self):
        """Prima meta': niente falso allarme. I fantasmi li ha inventati il tetto."""
        self._banco_col_giro_troncato()
        self._pretendi_che_il_confronto_SIA_PARTITO()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn(
            "riconciliazione_stripe", rep["anomalie"],
            "il giro si e' fermato al tetto (`parziale` vero, `troncati` non vuoto) e il "
            "Guardiano lo tratta come un verdetto: grida su prenotazioni SANE, che "
            "risultano fantasmi solo perche' Stripe non e' stato letto fino in fondo. "
            "Un falso allarme sui soldi si impara a ignorare (ferrea 10). Rapporto: %r"
            % (rep["anomalie"],))
        self.assertTrue(rep["pulito"],
                        "un giro non finito non e' un'anomalia: e' un controllo a meta'")
        self.assertEqual(rep["conta"], 0, "un giro troncato non si conta fra le anomalie")

    def test_e_DICHIARA_di_non_aver_finito_di_guardare(self):
        """Seconda meta', ed e' quella che impedisce di 'riparare' col silenzio.

        Se un giro troncato smettesse di gridare e basta, avremmo scambiato un allarme
        falso con un punto cieco muto -- e sul percorso dei soldi il secondo e' peggio,
        perche' un allarme fastidioso lo noti e un silenzio no. Deve finire fra i non
        eseguiti. Come si chiami la riga lo decide la riparazione: qui si pretende che
        ci sia."""
        self._banco_col_giro_troncato()
        self._pretendi_che_il_confronto_SIA_PARTITO()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertTrue(
            any("riconcili" in str(c) for c in (rep.get("non_eseguiti") or [])),
            "il confronto con Stripe si e' fermato a meta' e il rapporto non lo dichiara "
            "da nessuna parte: chi legge non ha modo di sapere che il controllo piu' "
            "importante ha guardato solo un pezzo. non_eseguiti: %r"
            % (rep.get("non_eseguiti"),))
        # ⛔ E NON DEVE DIRLO CON LA BUGIA COMODA. La riparazione piu' economica che
        # soddisfa l'asserzione qui sopra e' un `return NON_ESEGUITO` secco sul giro
        # troncato: verde qui, e nel referto ci finirebbe «manca la chiave Stripe o il
        # giornale» MENTRE LA CHIAVE C'E' e il giro e' partito. Sarebbe una riga falsa in
        # un rapporto operativo, cioe' il difetto che questa guardia nasce per impedire,
        # travestito da riparazione. Le due situazioni devono restare DISTINGUIBILI da chi
        # legge -- lo stesso principio per cui `NON_ESEGUITO` e `None` restano
        # distinguibili da chi chiama (il commento a `_riconciliazione` lo dice).
        # Il testo non lo detta questa guardia: pretende solo che i due non coincidano.
        mio = [c for c in (rep.get("non_eseguiti") or []) if "riconcili" in str(c)]
        rep_senza_chiave = G.scansiona(self.sys_senza_chiave, ora=lambda: self.now)
        suo = [c for c in (rep_senza_chiave.get("non_eseguiti") or [])
               if "riconcili" in str(c)]
        self.assertNotEqual(
            mio, suo,
            "un giro TRONCATO e una chiave MANCANTE dichiarano la stessa identica riga, "
            "quindi il rapporto dice «manca la chiave» a chiave presente: chi legge "
            "cerchera' una chiave che c'e' invece di guardare il tetto delle pagine. "
            "troncato=%r · senza chiave=%r" % (mio, suo))


class TestIlDoppioPagamentoArrivaAlGuardiano(_Base):
    """g2 (25/11, «autorizzato»): fase182 nomina la prenotazione pagata piu' volte, e il
    Guardiano la deve portare nella sua email col nome delle sessioni. Nessuna prova lo
    guardava: misurato il 25/11 sui guasti che il giudice della CI genera sulle righe cambiate.
    Stripe CONFIGURATO e `riconcilia` sostituita da un referto: nessuna rete."""

    def test_il_doppio_pagamento_finisce_nell_email_col_nome_delle_sessioni(self):
        import fase182_riconciliazione as R
        # la stessa stringa piena e finta della classe del giro troncato, presa per nome:
        # scritta qui come testo, bandit la leggeva come una password nel codice (B106, CI 25/11)
        self.sys = crea_sistema(dataclasses.replace(
            self.sys.config, stripe_secret_key=TestGiroTroncatoNonEUnVerdetto._NON_UNA_CHIAVE))
        self.assertIsNotNone(getattr(self.sys, "finanza", None),
                             "PREMESSA: senza giornale il confronto non parte nemmeno")
        doppio = [{"riferimento": "R1", "sessioni": ["cs_a", "cs_b"], "cents": [25000, 25000],
                   "valuta": "EUR", "nota": "piu' sessioni pagate sulla stessa prenotazione"}]
        self.addCleanup(setattr, R, "riconcilia", R.riconcilia)
        R.riconcilia = lambda *a, **k: {
            "ok": False, "parziale": False, "fantasmi": 1, "solo_stripe": [],
            "solo_giornale": [], "importo_diverso": [], "doppio_pagamento": doppio,
            "confronti": {}}
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        visto = (rep["anomalie"].get("riconciliazione_stripe") or {}).get("doppio_pagamento")
        self.assertEqual(doppio, visto,
                         "LA PRENOTAZIONE PAGATA DUE VOLTE NON ARRIVA AL GUARDIANO: %r"
                         % (rep["anomalie"],))
        self.assertIn("cs_b", G.riassunto_html(rep),
                      "l'email del Guardiano non dice QUALE pagamento e' doppio")


class TestGuastiIsolatiNelRegistro(_Base):
    """I GUASTI ISOLATI NON POSSONO FINIRE DOVE NESSUNO GUARDA.

    Nel solo `fase83_server.py` ci sono 165 punti in cui un errore viene ingoiato di
    proposito (isolamento: un pezzo rotto non deve far cadere tutto) e finisce SOLO nel
    registro `app.log`. In tutto il progetto quel file ha UN solo lettore: un pannello
    manuale, dietro doppia chiave, che mostra al massimo le ultime 300 righe di un file
    rotante da 5MB. Tradotto: un guasto isolato su denaro o serrature poteva restare
    invisibile per sempre.

    Qui il Guardiano -- che gira gia' ogni giorno e manda gia' l'email -- impara a leggerlo.
    Guarda SOLO gli ERROR (non i warning): sono i casi gravi, e sul server vero oggi sono
    ZERO, quindi non produce affaticamento da allarmi (regola 10: un falso allarme e' un
    difetto).

    VISTO ROSSO: prima di questa correzione il Guardiano non leggeva il registro e restava
    'pulito' anche con errori freschi dentro.
    """

    def _sistema_con_registro(self, righe=None):
        """Sistema il cui `db_finanza` sta in una cartella temporanea: e' da li' che il
        Guardiano ricava dove leggere `app.log` -- dalla CONFIGURAZIONE, non dall'ambiente.
        Legarlo a una variabile d'ambiente faceva leggere l'app.log dello SVILUPPATORE."""
        import os
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        if righe is not None:
            with open(os.path.join(d, "app.log"), "w", encoding="utf-8") as f:
                f.write("\n".join(righe) + "\n")
        return crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"G" * 32, con_registrazione_host=True,
            db_catalogo="%s/c.db" % d, db_inventario="%s/i.db" % d,
            db_registro_host="%s/r.db" % d, db_garanzia="%s/g.db" % d,
            db_payout="%s/y.db" % d, db_pendenti="%s/p.db" % d,
            db_accettazioni="%s/a.db" % d, db_tassa_comunale="%s/t.db" % d,
            db_finanza="%s/finanza.db" % d))

    def _riga(self, quando_ts, livello, testo):
        import datetime
        t = datetime.datetime.utcfromtimestamp(quando_ts).strftime("%Y-%m-%d %H:%M:%S,000")
        return "%s %s core_auto.server %s" % (t, livello, testo)

    def test_errori_freschi_nel_registro_sono_un_ALLARME(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 600, "INFO", "avvio ok"),
            self._riga(self.now - 500, "ERROR", "consumo credito single-use FALLITO"),
            self._riga(self.now - 400, "ERROR", "RIMBORSO ADMIN INCOMPLETO rif=abc"),
        ])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertFalse(rep["pulito"], "errori freschi nel registro e il Guardiano tace: %r" % rep)
        self.assertIn("guasti_isolati", rep["anomalie"], rep["anomalie"])

    def test_solo_avvisi_e_informazioni_NON_fanno_gridare(self):
        """Prova di rimozione: 131 warning nel codice sono normali, non sono allarmi."""
        sis = self._sistema_con_registro([
            self._riga(self.now - 300, "INFO", "tutto regolare"),
            self._riga(self.now - 200, "WARNING", "prova foto: bolla non scritta (ISOLATO)"),
        ])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertTrue(rep["pulito"], "grida su semplici avvisi: %r" % rep["anomalie"])

    def test_errori_VECCHI_non_gridano_per_sempre(self):
        """Un errore di un mese fa non deve tenere l'allarme acceso in eterno."""
        sis = self._sistema_con_registro(
            [self._riga(self.now - 40 * 86400, "ERROR", "roba vecchissima")])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertTrue(rep["pulito"], "un errore vecchio grida ancora: %r" % rep["anomalie"])

    def test_registro_ASSENTE_non_e_un_allarme(self):
        """Impianto appena nato: nessun log -> silenzio (lezione del falso allarme marche)."""
        sis = self._sistema_con_registro(None)      # cartella vera, nessun app.log dentro
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertTrue(rep["pulito"], "grida su un impianto senza registro: %r" % rep["anomalie"])

    def test_il_livello_CRITICO_conta_come_un_guasto_e_non_di_meno(self):
        """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

        Il lettore del registro filtrava la parola ` ERROR `. Ma il livello piu' grave che
        il codice sa scrivere e' `logger.critical`, che `main_casavip` scrive come
        ` CRITICAL `: un tentativo d'intrusione nel Bunker (`fase83_server.py`, BUNKER),
        il kill-switch globale, la cancellazione FORZATA di un host con obblighi
        (`fase156_erasure.py`) finivano nel registro e l'unico lettore automatico li
        saltava apposta. Il peggio era invisibile e il meno grave no.
        Censimento «porta per un uomo solo» del 2026-09-14, fronte allarmi, rilievo 1."""
        sis = self._sistema_con_registro([
            self._riga(self.now - 300, "CRITICAL",
                       "BUNKER: accesso negato, chiave admin errata (ip mascherato)"),
        ])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertFalse(rep["pulito"],
                         "una riga CRITICAL fresca nel registro e il Guardiano tace: il livello "
                         "piu' grave e' l'unico che nessuno legge. %r" % (rep,))
        self.assertIn("guasti_isolati", rep["anomalie"], rep["anomalie"])
        self.assertTrue(any("BUNKER" in e for e in rep["anomalie"]["guasti_isolati"]["esempi"]),
                        "l'esempio riportato non e' la riga CRITICAL: %r"
                        % (rep["anomalie"]["guasti_isolati"],))

    def test_il_Guardiano_non_conta_la_sua_riga_ne_le_sonde_DICHIARATE_del_giudice(self):
        """⛔ D20 — vista ROSSA prima della riparazione (`conta 4 != 3`: leggeva la propria
        riga-riassunto). Il 14/9, appena ha imparato a leggere i CRITICAL, il Guardiano ha
        gridato «7 stati anomali» per 33 sonde del NOSTRO giudice
        (`collaudi/verifica_produzione.py`, a ogni deploy) — e il giorno dopo avrebbe riletto
        la SUA riga `GUARDIANO: 7 stato/i anomalo/i`, che e' CRITICAL, tenendo l'allarme
        acceso da solo. Rimedio: il giudice DICHIARA la finestra delle sue sonde
        (`fase178.dichiara_sonde_giudice`) e il lettore salta quelle righe e la propria. Una
        negazione NON dichiarata e un ERROR vero contano ancora: le due direzioni in una
        sola guardia («meno guardie», il fondatore, 15/9)."""
        import os
        sis = self._sistema_con_registro([
            self._riga(self.now - 7200, "CRITICAL",
                       "GUARDIANO: 7 stato/i anomalo/i -> {'guasti_isolati': {}}"),
            self._riga(self.now - 3600, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                       "motivo=sessione_assente_o_manomessa ip=203.0.113.9"),
            self._riga(self.now - 1800, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                       "motivo=sessione_assente_o_manomessa ip=198.51.100.7"),
            # un ERROR vero (fino al 29/9 qui c'era la riga di una CONTROVERSIA APERTA: da D22
            # non e' piu' un guasto, la segnala `_controversie_aperte` col suo nome)
            self._riga(self.now - 300, "ERROR", "RIMBORSO ADMIN INCOMPLETO rif=BVI***01"),
        ])
        gi = G.scansiona(sis, ora=lambda: self.now)["anomalie"].get("guasti_isolati") or {}
        self.assertEqual(gi.get("conta"), 3,
                         "il Guardiano conta la propria riga-riassunto, oppure perde una "
                         "negazione NON dichiarata: %r" % (gi,))
        # il giudice dichiara la finestra della sonda di un'ora fa: quella sparisce, l'altra resta
        from fase178_watchdog import dichiara_sonde_giudice
        dati = os.path.dirname(sis.config.db_finanza)
        self.assertTrue(dichiara_sonde_giudice(dati, inizio=self.now - 3605, fine=self.now - 3595),
                        "misura non valida: la dichiarazione non e' stata scritta")
        gi = G.scansiona(sis, ora=lambda: self.now)["anomalie"].get("guasti_isolati") or {}
        self.assertEqual(gi.get("conta"), 2,
                         "una negazione DENTRO la finestra dichiarata conta ancora come "
                         "intrusione, oppure una FUORI e' sparita: %r" % (gi,))

    def test_il_Guardiano_onora_TUTTE_le_finestre_delle_sue_24_ore_non_solo_l_ultima(self):
        """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

        Misurato sul server il 2026-09-27: il giro intero delle 18:06:25Z ha scritto
        «GUARDIANO: 6 stato/i anomalo/i» contando le negazioni CRITICAL del 26/9 (20:38 e
        23:41), tutte dall'IP di questo computer (101.57.50.246, riconfermato con
        api.ipify.org il 28/9): le NOSTRE sonde. Erano state dichiarate, ma
        `dichiara_sonde_giudice` riscriveva il file a ogni verifica e ne restava UNA finestra,
        l'ultima: le sonde dei giri precedenti tornavano intrusioni per 24 ore. Bastano due
        verifiche nello stesso giorno (un deploy e la batteria). Come i silenzi di Alertmanager
        (ognuno col suo startsAt/endsAt, molti attivi insieme): qui due giri del giudice a otto
        ore di distanza, due righe CRITICAL ciascuno dentro la propria finestra, e
        un'intrusione vera FUORI da tutte e due. Il Guardiano conta quella, e solo quella."""
        import os
        sonda = ("BUNKER: accesso NEGATO azione=prove_legali "
                 "motivo=sessione_assente_o_manomessa ip=203.0.113.9")
        sis = self._sistema_con_registro([
            self._riga(self.now - 36000, "CRITICAL", sonda),
            self._riga(self.now - 35999, "CRITICAL", sonda),
            self._riga(self.now - 7200, "CRITICAL", sonda),
            self._riga(self.now - 7199, "CRITICAL", sonda),
            self._riga(self.now - 3600, "CRITICAL", "BUNKER: accesso NEGATO azione=prove_legali "
                       "motivo=sessione_assente_o_manomessa ip=198.51.100.7"),
        ])
        from fase178_watchdog import dichiara_sonde_giudice
        dati = os.path.dirname(sis.config.db_finanza)
        for inizio, fine in ((self.now - 36005, self.now - 35995),
                             (self.now - 7205, self.now - 7195)):
            self.assertTrue(dichiara_sonde_giudice(dati, inizio=inizio, fine=fine),
                            "misura non valida: la dichiarazione non e' stata scritta")
        gi = G.scansiona(sis, ora=lambda: self.now)["anomalie"].get("guasti_isolati") or {}
        self.assertEqual(gi.get("conta"), 1,
                         "le sonde di un giro PRECEDENTE del giudice contano come intrusioni "
                         "(resta solo l'ultima finestra), oppure l'intrusione vera e' sparita: %r"
                         % (gi,))
        self.assertTrue(gi["esempi"] and all("198.51.100.7" in e for e in gi["esempi"]),
                        "l'esempio non e' l'intrusione vera: %r" % (gi,))

    def test_le_finestre_scadute_si_buttano_ma_non_prima_che_il_Guardiano_le_rilegga(self):
        """Le finestre non si accumulano per sempre (Alertmanager butta i silenzi scaduti dopo
        `--data.retention`), ma una finestra non puo' sparire finche' il lettore piu' lungo
        (`_guasti_isolati`, ORE_GUASTI_ISOLATI) puo' ancora incontrare le sue righe: sarebbe
        lo stesso falso allarme, rimandato. Il limite lo tiene questa prova, non la memoria."""
        import os
        import fase178_watchdog as wd
        self.assertGreaterEqual(wd.MAX_ETA_SONDE_GIUDICE_SEC, G.ORE_GUASTI_ISOLATI * 3600,
                                "le finestre si buttano prima che il Guardiano smetta di "
                                "rileggerne le righe: le nostre sonde tornano intrusioni")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        t, m = self.now, wd.MAX_ETA_SONDE_GIUDICE_SEC
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=t - 5, fine=t))
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=t + m - 5, fine=t + m))
        self.assertEqual(wd.finestra_sonde_giudice(d), [(t - 5, t), (t + m - 5, t + m)],
                         "una finestra ancora dentro la conservazione e' stata buttata")
        self.assertTrue(wd.dichiara_sonde_giudice(d, inizio=t + m + 1, fine=t + m + 1))
        self.assertEqual(wd.finestra_sonde_giudice(d), [(t + m - 5, t + m), (t + m + 1, t + m + 1)],
                         "una finestra scaduta resta nel file: si accumulano per sempre")
        with open(os.path.join(d, wd.NOME_SONDE_GIUDICE)) as f:
            self.assertEqual(len(f.read().splitlines()), 2)


class TestContaGiustaEControversieColLoroNome(_Base):
    """D21 e D22, trovati il 29/9 sera dall'allarme vero della prova con la carta.

    D21: «3 stato/i anomalo/i» per UN errore nel registro -- il conteggio sommava ogni campo
    del riquadro (il numero, le 24 ore, l'esempio). Il «7» del 15/9 erano 34 righe.
    D22: la controversia aperta di a2c63fd8 (una riga ERROR voluta) arrivava come «guasto
    ingoiato che nessuno leggerebbe»: un fatto giusto da segnalare, col nome sbagliato.
    Scritte PRIMA della riparazione e viste ROSSE.
    """
    RIGA_CONTROVERSIA = ("CONTROVERSIA APERTA | riferimento: %s | messaggio: l'ospite contesta "
                         "il servizio, il bonifico all'host e' trattenuto e serve una "
                         "decisione dell'arbitro")
    # gli attrezzi del banco del registro, presi in prestito senza ereditarne le prove
    _sistema_con_registro = TestGuastiIsolatiNelRegistro._sistema_con_registro
    _riga = TestGuastiIsolatiNelRegistro._riga

    def test_UN_errore_nel_registro_e_UN_guasto_non_tre(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 500, "ERROR", "consumo credito single-use FALLITO")])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertEqual(rep["conta"], 1, rep["anomalie"])
        self.assertIn("trovato 1 stato/i anomalo/i", G.riassunto_html(rep))

    def test_DUE_errori_sono_due(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 500, "ERROR", "consumo credito single-use FALLITO"),
            self._riga(self.now - 400, "ERROR", "RIMBORSO ADMIN INCOMPLETO rif=abc")])
        self.assertEqual(G.scansiona(sis, ora=lambda: self.now)["conta"], 2)

    def test_una_controversia_aperta_ha_il_SUO_nome_e_non_e_un_guasto(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 500, "ERROR", self.RIGA_CONTROVERSIA % "a2c63fd8")])
        sis.garanzia.apri("a2c63fd8", 30000, alloggio_id="casa", ora_checkin_ts=self.now)
        self.assertTrue(sis.garanzia.contesta("a2c63fd8", "servizio")["ok"])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertNotIn("guasti_isolati", rep["anomalie"], rep["anomalie"])
        self.assertEqual([c["prenotazione_id"] for c in rep["anomalie"]["controversia_aperta"]],
                         ["a2c63fd8"])
        self.assertEqual(rep["conta"], 1)
        self.assertIn("Controversie aperte", G.riassunto_html(rep))

    def test_decisa_la_controversia_il_Guardiano_TACE(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 500, "ERROR", self.RIGA_CONTROVERSIA % "a2c63fd8")])
        sis.garanzia.apri("a2c63fd8", 30000, alloggio_id="casa", ora_checkin_ts=self.now)
        sis.garanzia.contesta("a2c63fd8", "servizio")
        self.assertTrue(sis.garanzia.risolvi("a2c63fd8", rimborso_ospite_cents=0)["ok"])
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertTrue(rep["pulito"], rep["anomalie"])

    def test_un_riquadro_senza_numero_e_UNA_anomalia(self):
        """Sopravvissuto del giro sul diff (fase186:445): il cambio valuta fermo e' un
        riquadro di quattro campi e resta UNA anomalia (col vecchio conto erano due)."""
        class _Tassi:
            def stato(self, ora):
                return {"configurato": True, "mai_riuscito": True, "eta_ore": None,
                        "ultimo_ok_ts": None}
        self.sys.tassi = _Tassi()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertIn("cambio_valuta_fermo", rep["anomalie"], rep["anomalie"])
        self.assertEqual(rep["conta"], 1, rep["anomalie"])

    def test_un_archivio_che_non_sa_elencare_le_controversie_e_CIECO(self):
        """Sopravvissuto del giro sul diff (fase186:350). Prima pretendeva «pulito»: V2 del B1c
        (11/12) l'ha girata, perche' un archivio che non sa rispondere non ha guardato niente
        (la riga 142 del guardiano chiama un [] su guasto «una BUGIA travestita»). Cieco, e
        lo dice: nessun'altra anomalia inventata."""
        class _GaranziaSenzaElenco:
            def aperte_scadute(self, **kw):
                return []

            def aperte(self, **kw):
                return []
        self.sys.garanzia = _GaranziaSenzaElenco()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(rep["anomalie"], {"controllo_cieco": ["_controversie_aperte"]})

    def test_un_elenco_delle_controversie_ROTTO_e_un_controllo_CIECO(self):
        class _GaranziaRotta:
            def aperte_scadute(self, **kw):
                return []

            def contestate(self, **kw):
                raise RuntimeError("archivio guasto")
        self.sys.garanzia = _GaranziaRotta()
        with self.assertLogs("core_auto.guardiano", level="ERROR"):
            rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertIn("_controversie_aperte", rep["anomalie"].get("controllo_cieco", []))

    def test_un_guasto_vero_accanto_alla_controversia_resta_un_guasto(self):
        sis = self._sistema_con_registro([
            self._riga(self.now - 500, "ERROR", self.RIGA_CONTROVERSIA % "a2c63fd8"),
            self._riga(self.now - 400, "ERROR", "RIMBORSO ADMIN INCOMPLETO rif=abc")])
        sis.garanzia.apri("a2c63fd8", 30000, alloggio_id="casa", ora_checkin_ts=self.now)
        sis.garanzia.contesta("a2c63fd8", "servizio")
        rep = G.scansiona(sis, ora=lambda: self.now)
        self.assertEqual(rep["anomalie"]["guasti_isolati"]["conta"], 1, rep["anomalie"])
        self.assertEqual(rep["conta"], 2)


class TestEscrowBloccato(_Base):

    def test_una_garanzia_scaduta_da_giorni_e_un_allarme(self):
        gar = self.sys.garanzia
        # apro una garanzia con check-in vecchissimo -> il rilascio e' gia' passato
        vecchio = self.now - 10 * 86400
        gar.apri("pren-vecchia", 30000, alloggio_id="casa", ora_checkin_ts=vecchio)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertFalse(rep["pulito"])
        self.assertIn("escrow_bloccato", rep["anomalie"])
        self.assertEqual(rep["anomalie"]["escrow_bloccato"][0]["prenotazione_id"],
                         "pren-vecchia")

    def test_una_garanzia_appena_aperta_NON_allarma(self):
        self.sys.garanzia.apri("pren-fresca", 30000, alloggio_id="casa",
                               ora_checkin_ts=self.now)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("escrow_bloccato", rep["anomalie"],
                         "grida su un escrow appena aperto (ritardo normale)")


class TestBonificoFermoEOrfano(_Base):

    def _registra_host(self, hid="h_reale"):
        # un host che esiste davvero, cosi' il suo payout non risulta orfano
        self.sys.registro_host.registra("h@g.it", "password1", host_id_forzato=hid) \
            if hasattr(self.sys.registro_host, "registra") else None
        return hid

    def test_payout_maturato_vecchio_e_un_bonifico_fermo(self):
        pay = self.sys.payout
        # host ESISTENTE (altrimenti il payout risulterebbe 'orfano', non 'fermo')
        e = self.sys.registro_host.registra("e@g.it", "password1", accetta_termini=True)
        self.assertTrue(getattr(e, "ok", False), "registrazione host fallita: %r" % e)
        hid = e.host_id
        # riga maturato vecchia di 20 giorni
        pay.registra_maturato("pren-ferma", hid, 25000, "EUR")
        # invecchio la riga a mano (il ts di registrazione e' 'ora')
        con = pay._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?",
                        (self.now - 20 * 86400, "pren-ferma"))
        con.close()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertFalse(rep["pulito"])
        self.assertIn("bonifico_fermo", rep["anomalie"])

    def test_bonifico_fermo_il_confine_al_secondo(self):
        """Mutazione sul PC dell'11/12: `<` diventato `<=` sulla soglia dei bonifici fermi non
        lo vedeva nessuno. Alla soglia esatta tace, un secondo dopo grida."""
        e = self.sys.registro_host.registra("confine@g.it", "password1", accetta_termini=True)
        self.assertTrue(getattr(e, "ok", False), "registrazione host fallita: %r" % e)
        self.sys.payout.registra_maturato("pren-fermo-confine", e.host_id, 25000, "EUR")
        self._sposta("pren-fermo-confine", self.now - G.GIORNI_PAYOUT_FERMO * 86400)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("bonifico_fermo", rep["anomalie"], "grida alla soglia esatta")
        self._sposta("pren-fermo-confine", self.now - G.GIORNI_PAYOUT_FERMO * 86400 - 1)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual([r["prenotazione_id"] for r in rep["anomalie"].get("bonifico_fermo", [])],
                         ["pren-fermo-confine"])

    def _in_viaggio_da(self, rif, giorni, stato="in_transito", conto=True):
        e = self.sys.registro_host.registra("%s@g.it" % rif, "password1", accetta_termini=True)
        self.assertTrue(getattr(e, "ok", False), "registrazione host fallita: %r" % e)
        if conto:    # un bonifico Connect parte solo verso un host col conto Stripe (B1c, 11/12)
            self.assertTrue(self.sys.registro_host.imposta_stripe_account(
                e.host_id, "acct_%s" % rif.replace("-", "")), "premessa: conto non collegato")
        pay = self.sys.payout
        pay.registra_maturato(rif, e.host_id, 11, "EUR")
        self.assertIs(pay.aggiorna_stato(rif, "in_transito"), True)
        if stato == "pagato":
            self.assertIs(pay.aggiorna_stato(rif, "pagato"), True)
        con = pay._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?",
                        (self.now - giorni * 86400, rif))
        con.close()

    def test_B2_bonifico_partito_e_mai_arrivato_e_un_allarme(self):
        """B2 (10/12). Il caso vero: 0,11 EUR partiti il 9/11 e da 30 giorni fermi nel saldo
        dell'host su Stripe, in nessun versamento (letto il 9/12, solo GET). Il giro orario di
        B1 lo porta in 'pagato' solo quando arriva in banca: se non arriva mai resta
        'in_transito', e prima di B2 nessuno lo diceva."""
        self._in_viaggio_da("pren-0-11", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertFalse(rep["pulito"])
        righe = rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []
        self.assertEqual([(r["prenotazione_id"], r["giorni_in_viaggio"]) for r in righe],
                         [("pren-0-11", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)])
        self.assertIn("bonifico_in_viaggio_senza_esito", G._TITOLI)
        import html
        self.assertIn(html.escape(G._TITOLI["bonifico_in_viaggio_senza_esito"]),
                      G.riassunto_html(rep))

    def test_B2_un_bonifico_in_viaggio_da_poco_NON_allarma(self):
        self._in_viaggio_da("pren-fresca", G.GIORNI_IN_VIAGGIO_SENZA_ESITO - 1)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("bonifico_in_viaggio_senza_esito", rep["anomalie"])

    def test_B2_il_confine_della_soglia_al_secondo(self):
        """Il giudice della CI sulla PR #388: `ts < soglia_viaggio` -> `<=` sopravviveva (le
        prove stavano a un giorno dal confine). Esattamente alla soglia tace, un secondo
        oltre grida."""
        self._in_viaggio_da("pren-al-confine", G.GIORNI_IN_VIAGGIO_SENZA_ESITO)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("bonifico_in_viaggio_senza_esito", rep["anomalie"])
        pay = self.sys.payout
        con = pay._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?",
                        (self.now - G.GIORNI_IN_VIAGGIO_SENZA_ESITO * 86400 - 1,
                         "pren-al-confine"))
        con.close()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        righe = rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []
        self.assertEqual([r["prenotazione_id"] for r in righe], ["pren-al-confine"])

    def test_B2_un_giornale_guasto_non_acceca_i_controlli_di_prima(self):
        """Revisione /ship della PR #388 (11/12): `_preso_a_mano` legge il giornale senza
        except dentro il giro di `_payout_anomali`, e un giornale guasto accecava anche
        `bonifico_fermo` e `payout_orfano`, che il giornale non lo leggono. Il guasto deve
        accecare SOLO il controllo nuovo, e dirlo."""
        self._in_viaggio_da("pren-viaggio", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)
        e = self.sys.registro_host.registra("fermo@g.it", "password1", accetta_termini=True)
        pay = self.sys.payout
        pay.registra_maturato("pren-ferma-2", e.host_id, 25000, "EUR")
        con = pay._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?",
                        (self.now - 20 * 86400, "pren-ferma-2"))
        con.close()

        class _GiornaleRotto:
            def movimenti(self, *_a, **_k):
                raise RuntimeError("giornale guasto")
        self.sys.finanza = _GiornaleRotto()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        fermi = rep["anomalie"].get("bonifico_fermo") or []
        self.assertEqual([r["prenotazione_id"] for r in fermi], ["pren-ferma-2"],
                         "il giornale guasto ha accecato i bonifici fermi: %r"
                         % (rep["anomalie"],))
        ciechi = rep["anomalie"].get("controllo_cieco") or []
        self.assertNotIn("_payout_anomali", ciechi)
        # CR2 (12/12): il controllo dei 21 giorni non legge piu' il giornale («a mano» sta nel
        # registro dei bonifici), quindi un giornale guasto non lo acceca: grida lo stesso
        self.assertFalse(any("viaggio" in str(c) for c in ciechi), ciechi)
        self.assertEqual([r["prenotazione_id"] for r in
                          rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []],
                         ["pren-viaggio"], "il giornale guasto ha accecato i 21 giorni")

    def test_B2_un_registro_dei_bonifici_monco_e_cieco_non_pulito(self):
        """Mutazione sul PC della correzione (11/12): `pay is None or not hasattr(...)` ->
        `and` sopravviveva. Un registro dei bonifici che non sa elencarli non e' «nessun
        bonifico in viaggio»: il controllo nuovo si dichiara cieco."""
        self.sys.payout = object()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        ciechi = rep["anomalie"].get("controllo_cieco") or []
        self.assertIn("_payout_in_viaggio", ciechi)

    def test_B2_oltre_5000_righe_vede_ancora_i_bonifici_in_viaggio(self):
        """Revisione /ship della PR #388 (11/12): `tutti(limit=5000)` su TUTTI gli stati, dai
        piu' vecchi: dopo 5000 bonifici 'pagato' (B1 li accumula) quelli in viaggio da
        troppo non entravano piu' nella lettura."""
        self._in_viaggio_da("pren-dopo-5000", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)
        pay = self.sys.payout
        vecchio = self.now - 400 * 86400
        con = pay._apri()
        with con:
            con.executemany(
                "INSERT INTO payout (prenotazione_id, host_id, minori, valuta, stato, ts) "
                "VALUES (?, 'h_vecchio', 100, 'EUR', 'pagato', ?)",
                [("vecchia-%05d" % i, vecchio + i) for i in range(5000)])
        con.close()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        righe = rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []
        self.assertEqual([r["prenotazione_id"] for r in righe], ["pren-dopo-5000"])

    def test_B2_un_bonifico_arrivato_non_allarma_mai(self):
        self._in_viaggio_da("pren-arrivata", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 30, "pagato")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("bonifico_in_viaggio_senza_esito", rep["anomalie"])

    def test_B2_la_soglia_lascia_a_Stripe_il_tempo_di_dire_arrivato(self):
        """B1 scrive 'pagato' solo GIORNI_ESITO_PAYOUT giorni dopo l'arrivo del versamento
        (un versamento puo' passare da paid a failed), e il versamento arriva qualche giorno
        dopo il bonifico (misurato: 4/11 -> 9/11). Una soglia piu' corta griderebbe su ogni
        bonifico sano (regola ferrea 10)."""
        from fase101_stripe_connect import ProviderConnect
        self.assertGreaterEqual(G.GIORNI_IN_VIAGGIO_SENZA_ESITO,
                                ProviderConnect.GIORNI_ESITO_PAYOUT + 7)

    def test_B2_un_bonifico_pagato_A_MANO_non_allarma(self):
        """Revisione del 10/12 sera (code-review): «Lo pago io a mano» (R1) porta il bonifico in
        'in_transito' e lo paga una persona dalla banca, fuori da Stripe: B1 non lo vede mai
        arrivare e nessuno lo porta in 'pagato'. Senza questa esclusione, dopo la soglia, il
        guardiano griderebbe ogni giorno «mai arrivato» su un bonifico pagato (regola ferrea 10).
        Preso a mano come lo prende `_bonifico_a_mano` (CR2: il segno nel registro, e la riga)."""
        self._preso_a_mano_da("pren-a-mano", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 30)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertNotIn("bonifico_in_viaggio_senza_esito", rep["anomalie"])

    def test_B2_un_bonifico_Connect_col_giornale_allarma_lo_stesso(self):
        """L'altra direzione: la riga 'payout_host' di un bonifico partito su Stripe non basta a
        zittire l'allarme, conta solo la presa in carico a mano."""
        self._in_viaggio_da("pren-connect", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 30)
        self.assertIsNotNone(self.sys.finanza.movimento(
            tipo="payout_host", riferimento="pren-connect", soggetto="host:h", importo_cents=11,
            valuta="EUR", causale="bonifico all'host via Stripe Connect", evento_id=None),
            "premessa non valida: la riga del giornale non e' stata scritta")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        righe = rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []
        self.assertEqual([r["prenotazione_id"] for r in righe], ["pren-connect"])

    @staticmethod
    def _causale_a_mano_di_fase83():
        """La causale che `_bonifico_a_mano` passa DAVVERO al giornale, letta dal codice
        eseguibile (ast, non i commenti): se fase83 la cambia, queste prove la seguono, e la
        guardia sotto dice se il guardiano la riconosce ancora."""
        import ast
        import os
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fase83_server.py"),
                  encoding="utf-8") as f:
            albero = ast.parse(f.read())
        for nodo in ast.walk(albero):
            if isinstance(nodo, ast.FunctionDef) and nodo.name == "_bonifico_a_mano":
                for chiamata in ast.walk(nodo):
                    if isinstance(chiamata, ast.Call) and getattr(chiamata.func, "attr", "") \
                            == "_giornale":
                        for kw in chiamata.keywords:
                            if kw.arg == "causale":
                                return ast.literal_eval(kw.value)
        raise AssertionError("misura non valida: in fase83 `_bonifico_a_mano` non scrive piu' "
                             "nel giornale con una causale")

    def test_payout_a_host_inesistente_e_ORFANO(self):
        # payout dovuto a un host che NON e' nel registro -> residuo di cancellazione
        self.sys.payout.registra_maturato("pren-orfana", "host_fantasma", 40000, "EUR")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertFalse(rep["pulito"])
        self.assertIn("payout_orfano", rep["anomalie"])
        self.assertEqual(rep["anomalie"]["payout_orfano"][0]["host_id"], "host_fantasma")

    # ── B1c-3 (11/12): il bonifico preso A MANO che nessuno conferma ──────────────────────
    def _preso_a_mano_da(self, rif, giorni, stato="in_transito"):
        """Come fase83 `_bonifico_a_mano`: il segno «a mano» nel registro (CR2) e la riga del
        giornale; poi, se chiesto, «Bonifico fatto dalla banca» ('pagato')."""
        self._preso_a_mano_nel_registro(rif)
        if stato == "pagato":
            self.assertIs(self.sys.payout.aggiorna_stato(rif, "pagato"), True)
        self._sposta(rif, self.now - giorni * 86400)
        self.assertIsNotNone(self.sys.finanza.movimento(
            tipo="payout_host", riferimento=rif, soggetto="host:h", importo_cents=11,
            valuta="EUR", causale=self._causale_a_mano_di_fase83(), evento_id=None),
            "premessa non valida: la riga del giornale non e' stata scritta")

    def _a_mano(self, rep):
        return [r["prenotazione_id"]
                for r in rep["anomalie"].get("bonifico_a_mano_mai_confermato") or []]

    def test_B1c3_un_bonifico_preso_A_MANO_e_mai_confermato_e_un_allarme(self):
        """«Lo pago io a mano» toglieva il bonifico da OGNI controllo per sempre: se la persona
        poi non faceva il bonifico dalla banca, l'host restava senza soldi e nessuno lo diceva.
        Dopo la soglia il guardiano grida, col suo titolo nell'email."""
        self._preso_a_mano_da("pren-dimenticata", 30)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), ["pren-dimenticata"],
                         "un bonifico preso a mano e mai confermato da 30 giorni non grida: %r"
                         % (rep["anomalie"],))
        self.assertNotIn("bonifico_in_viaggio_senza_esito", rep["anomalie"])
        import html
        self.assertIn(html.escape(G._TITOLI["bonifico_a_mano_mai_confermato"]),
                      G.riassunto_html(rep))

    def _sposta(self, rif, ts):
        con = self.sys.payout._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?", (ts, rif))
        con.close()

    def test_B1c3_il_confine_della_soglia_al_secondo(self):
        self._preso_a_mano_da("pren-confine", 0)
        self._sposta("pren-confine", self.now - G.ORE_A_MANO_SENZA_CONFERMA * 3600)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [], "grida su un bonifico a mano appena fatto")
        self._sposta("pren-confine", self.now - G.ORE_A_MANO_SENZA_CONFERMA * 3600 - 1)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), ["pren-confine"])
        self.assertEqual(rep["anomalie"]["bonifico_a_mano_mai_confermato"][0]
                         ["ore_senza_conferma"], G.ORE_A_MANO_SENZA_CONFERMA)

    def test_B1c3_la_soglia_e_quella_decisa_dal_fondatore(self):
        """Il fondatore, 11/12: «e' meglio saperlo subito, massimo in un'ora, 2» («prima
        anticipiamo e meno figure di merda»). Non sotto l'ora: chi ha preso in carico il
        bonifico deve avere il tempo di entrare in banca e farlo."""
        self.assertGreaterEqual(G.ORE_A_MANO_SENZA_CONFERMA, 1)
        self.assertLessEqual(G.ORE_A_MANO_SENZA_CONFERMA, 2)

    def _preso_a_mano_nel_registro(self, rif, conto=True):
        """Come lo prende in carico fase83 `_bonifico_a_mano` (CR2): stato e «a mano» nella
        stessa scrittura del registro dei bonifici; la riga del giornale qui MANCA (B1c-4)."""
        e = self.sys.registro_host.registra("%s@g.it" % rif, "password1", accetta_termini=True)
        if conto:
            self.assertTrue(self.sys.registro_host.imposta_stripe_account(
                e.host_id, "acct_%s" % rif.replace("-", "")), "premessa: conto non collegato")
        self.sys.payout.registra_maturato(rif, e.host_id, 11, "EUR")
        self.assertIs(self.sys.payout.aggiorna_stato(rif, "in_transito", a_mano=True), True)
        return e.host_id

    def test_B1c4_preso_a_mano_SENZA_la_riga_del_giornale_grida_lo_stesso(self):
        """/code-review e caccia agli errori silenziosi, 11/12: la riga «bonifico A MANO» puo'
        non essere scritta (il giornale non rompe mai un pagamento). CR2 (12/12): l'allarme non
        lo DEDUCE da altre righe, lo legge nel registro dei bonifici, scritto con lo stato."""
        oltre = self.now - G.ORE_A_MANO_SENZA_CONFERMA * 3600 - 1
        self._preso_a_mano_nel_registro("pren-a-mano-con-conto")
        self._sposta("pren-a-mano-con-conto", oltre)
        self._preso_a_mano_nel_registro("pren-a-mano-senza-conto", conto=False)
        self._sposta("pren-a-mano-senza-conto", oltre)
        self._in_viaggio_da("pren-connect-3", 0)
        self._sposta("pren-connect-3", oltre)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(sorted(self._a_mano(rep)),
                         ["pren-a-mano-con-conto", "pren-a-mano-senza-conto"],
                         "un bonifico in mano a una persona senza la sua riga nel giornale non "
                         "grida, o un Connect grida come se fosse a mano: %r" % (rep["anomalie"],))

    def test_CR2_un_Connect_partito_dopo_un_rifiuto_non_e_un_bonifico_a_mano(self):
        """CR2 (/code-review dell'11/12, rilievo vero). Stripe rifiuta (riga 'payout_manuale'),
        il giro orario ritenta e il bonifico Connect PARTE, ma la sua riga del giornale si perde.
        Prima il guardiano lo credeva «preso a mano»: dopo 2 ore gridava di confermarlo dalla
        banca (un falso allarme che spinge a pagare a mano, cioe' due volte), e il controllo dei
        21 giorni smetteva di seguirlo. Resta un bonifico in viaggio."""
        self._in_viaggio_da("pren-rifiutata-poi-partita", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)
        self.assertIsNotNone(self.sys.finanza.movimento(
            tipo="payout_manuale", riferimento="pren-rifiutata-poi-partita", soggetto="host:h",
            importo_cents=11, valuta="EUR", causale="Stripe ha rifiutato il bonifico",
            evento_id=None), "premessa non valida: la riga del rifiuto non e' stata scritta")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [], "un Connect partito grida «a mano»: %r"
                         % (rep["anomalie"],))
        self.assertEqual([r["prenotazione_id"] for r in
                          rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []],
                         ["pren-rifiutata-poi-partita"], "il controllo dei 21 giorni l'ha perso")

    def test_CR2_ripreso_a_mano_poi_trattenuto_poi_partito_con_Connect_non_e_a_mano(self):
        """/code-review del commit CR2 (12/12, rilievo vero): preso a mano (riga «bonifico A
        MANO» nel giornale), poi trattenuto, poi rilasciato e partito con Connect, la cui riga
        del giornale si perde. Il registro dice `a_mano` 0 (la partenza Connect lo azzera), ma il
        ripiego «tutte le righe dicono A MANO» lo rifaceva «a mano»: allarme che spinge a pagare
        due volte, e il controllo dei 21 giorni lo perdeva. Decide solo il registro."""
        rif = "pren-a-mano-poi-connect"
        self._preso_a_mano_nel_registro(rif)
        self.assertIsNotNone(self.sys.finanza.movimento(
            tipo="payout_host", riferimento=rif, soggetto="host:h", importo_cents=11,
            valuta="EUR", causale=self._causale_a_mano_di_fase83(), evento_id=None),
            "premessa: la riga «bonifico A MANO» non e' stata scritta")
        self.assertIs(self.sys.payout.aggiorna_stato(rif, "trattenuto"), True, "premessa")
        self.assertIs(self.sys.payout.aggiorna_stato(rif, "in_transito"), True, "premessa")
        self.assertIs(self.sys.payout.info(rif)["a_mano"], False, "premessa: partenza Connect")
        self._sposta(rif, self.now - G.GIORNI_IN_VIAGGIO_SENZA_ESITO * 86400 - 1)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [], "un Connect partito grida «a mano»: %r"
                         % (rep["anomalie"],))
        self.assertEqual([r["prenotazione_id"] for r in
                          rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []],
                         [rif], "il controllo dei 21 giorni l'ha perso")

    def test_CR2_a_mano_non_dipende_dal_conto_Stripe_di_oggi(self):
        """/code-review del 12/12: si decideva dal conto Stripe che l'host ha OGGI. Un host senza
        conto, preso a mano (riga del giornale persa), che poi collega un conto, usciva
        dall'allarme delle 2 ore e restava solo quello dei 21 giorni."""
        hid = self._preso_a_mano_nel_registro("pren-conto-dopo", conto=False)
        self._sposta("pren-conto-dopo", self.now - G.ORE_A_MANO_SENZA_CONFERMA * 3600 - 1)
        self.assertTrue(self.sys.registro_host.imposta_stripe_account(hid, "acct_dopo"),
                        "premessa: conto non collegato")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), ["pren-conto-dopo"])

    def test_B1c3_un_bonifico_a_mano_CONFERMATO_tace(self):
        self._preso_a_mano_da("pren-confermata", 30, "pagato")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [])

    def test_B1c3_un_bonifico_Connect_non_e_un_bonifico_a_mano(self):
        self._in_viaggio_da("pren-connect-2", 10)
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [])

    def test_B1c3_un_host_che_non_c_e_piu_non_vuol_dire_senza_conto_Stripe(self):
        """/code-review dell'11/12, rilievo vero: `info_host` risponde None per un host che non
        esiste piu', e «nessun conto Stripe» ne faceva un bonifico «in mano a una persona»: il
        pulsante «Bonifico fatto dalla banca» lo chiudeva senza rileggere Stripe, e il controllo
        dei 21 giorni lo perdeva. Senza la riga «bonifico A MANO» non si sa: resta in viaggio
        (e lo dice anche `payout_orfano`)."""
        pay = self.sys.payout
        pay.registra_maturato("pren-host-sparito", "host_fantasma", 11, "EUR")
        self.assertIs(pay.aggiorna_stato("pren-host-sparito", "in_transito"), True)
        self._sposta("pren-host-sparito",
                     self.now - G.GIORNI_IN_VIAGGIO_SENZA_ESITO * 86400 - 1)
        self.assertIs(G._in_mano_a_una_persona(self.sys, pay.info("pren-host-sparito")), False,
                      "un host sparito e' stato preso per un host senza conto Stripe")
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [])
        self.assertEqual([r["prenotazione_id"] for r in
                          rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []],
                         ["pren-host-sparito"])

    def test_B1c3_senza_registro_degli_host_resta_un_bonifico_in_viaggio(self):
        """Ramo difensivo (D19), stato costruito a mano: senza il registro degli host non si sa
        se l'host ha un conto Stripe, e un bonifico senza righe nel giornale resta a
        `_payout_in_viaggio`, non diventa «preso a mano» (sopravviveva `return False` ->
        `True` alla mutazione sul PC dell'11/12)."""
        self._in_viaggio_da("pren-senza-registro", G.GIORNI_IN_VIAGGIO_SENZA_ESITO + 1)
        self.sys.registro_host = None
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), [], "senza registro e' diventato «preso a mano»")
        self.assertEqual([r["prenotazione_id"] for r in
                          rep["anomalie"].get("bonifico_in_viaggio_senza_esito") or []],
                         ["pren-senza-registro"], "il bonifico e' sparito dal controllo: %r"
                         % (rep["anomalie"],))

    def test_CR2_un_giornale_guasto_non_acceca_piu_l_allarme_a_mano(self):
        """Prima (B1c-3) l'allarme leggeva il giornale, e un giornale guasto lo rendeva CIECO.
        Con CR2 legge solo il registro dei bonifici: col giornale guasto grida lo stesso."""
        self._preso_a_mano_da("pren-a-mano-2", 30)

        class _GiornaleRotto:
            def movimenti(self, *_a, **_k):
                raise RuntimeError("giornale guasto")
        self.sys.finanza = _GiornaleRotto()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(self._a_mano(rep), ["pren-a-mano-2"])
        self.assertNotIn("_presi_a_mano_mai_confermati",
                         rep["anomalie"].get("controllo_cieco") or [])

    # ── V3 (11/12): il registro degli host guasto accecava gli orfani IN SILENZIO ─────────
    def test_V3_un_registro_degli_host_guasto_acceca_gli_orfani_e_lo_dice(self):
        e = self.sys.registro_host.registra("v3@g.it", "password1", accetta_termini=True)
        pay = self.sys.payout
        pay.registra_maturato("pren-ferma-v3", e.host_id, 25000, "EUR")
        con = pay._apri()
        with con:
            con.execute("UPDATE payout SET ts=? WHERE prenotazione_id=?",
                        (self.now - 20 * 86400, "pren-ferma-v3"))
        con.close()
        reg = self.sys.registro_host

        class _RegistroRotto:
            def esiste_host(self, *_a, **_k):
                raise RuntimeError("registro degli host guasto")

            def __getattr__(self, nome):
                return getattr(reg, nome)
        self.sys.registro_host = _RegistroRotto()
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        ciechi = rep["anomalie"].get("controllo_cieco") or []
        self.assertIn("_payout_orfani", ciechi,
                      "il controllo degli orfani e' saltato in silenzio: %r" % (rep["anomalie"],))
        self.assertEqual([r["prenotazione_id"] for r in rep["anomalie"].get("bonifico_fermo") or []],
                         ["pren-ferma-v3"], "il guasto ha accecato anche i bonifici fermi")


class TestV2_UnArchivioMoncoECiecoNonPulito(_Base):
    """V2 (variant-analysis dell'11/12, chiusa nel B1c). «hasattr -> return []»: un archivio
    che non sa rispondere alla domanda del controllo usciva PULITO, mentre la riga 142 dello
    stesso guardiano chiama un [] su guasto «una BUGIA travestita». Un archivio che MANCA
    (None, funzione spenta) resta pulito; uno che c'e' ma non risponde e' CIECO."""

    def _ciechi(self):
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        return rep["anomalie"].get("controllo_cieco") or []

    def test_V2_ogni_archivio_monco_acceca_il_suo_controllo(self):
        e = self.sys.registro_host.registra("v2@g.it", "password1", accetta_termini=True)
        self.sys.payout.registra_maturato("pren-v2", e.host_id, 100, "EUR")
        casi = (("garanzia", ("_escrow_bloccati", "_soldi_su_rimborsata",
                              "_controversie_aperte")),
                ("payout", ("_payout_anomali", "_payout_orfani")),
                ("pagamenti_pendenti", ("_soldi_su_rimborsata", "_hold_fantasma")),
                ("inventario", ("_hold_fantasma",)))
        for nome, attesi in casi:
            with self.subTest(archivio=nome):
                vero = getattr(self.sys, nome)
                setattr(self.sys, nome, object())
                try:
                    ciechi = self._ciechi()
                finally:
                    setattr(self.sys, nome, vero)
                for c in attesi:
                    self.assertIn(c, ciechi, "%s monco: %s esce pulito (%r)" % (nome, c, ciechi))

    def test_V2_un_archivio_spento_resta_pulito(self):
        """L'altra direzione: una funzione spenta (None) non e' un guasto."""
        for nome in ("garanzia", "pagamenti_pendenti", "inventario"):
            with self.subTest(archivio=nome):
                vero = getattr(self.sys, nome)
                setattr(self.sys, nome, None)
                try:
                    self.assertEqual(self._ciechi(), [])
                finally:
                    setattr(self.sys, nome, vero)

    def test_V2_le_prenotazioni_illeggibili_accecano_i_soldi_su_rimborsata(self):
        """Variante della variante: `_stato_rimborso` ingoiava l'errore di `pp.info` e diceva
        «non rimborsata», cioe' nessuna perdita, su ogni bonifico."""
        e = self.sys.registro_host.registra("v2b@g.it", "password1", accetta_termini=True)
        self.sys.payout.registra_maturato("pren-v2b", e.host_id, 100, "EUR")
        pp = self.sys.pagamenti_pendenti

        class _PendentiRotti:
            def info(self, *_a, **_k):
                raise RuntimeError("archivio delle prenotazioni guasto")

            def __getattr__(self, nome):
                return getattr(pp, nome)
        self.sys.pagamenti_pendenti = _PendentiRotti()
        self.assertIn("_soldi_su_rimborsata", self._ciechi())


class TestV1_IlTettoDelleLettureSiDice(_Base):
    """V1 (11/12): le letture del guardiano hanno un tetto; arrivati al tetto, le righe oltre
    non sono state guardate e il controllo non puo' dirsi completo. Lo dice con un ERROR,
    che il giro dei guasti isolati e il watchdog portano al fondatore."""

    def test_V1_con_l_ARCHIVIO_VERO_si_leggono_tutte_le_righe_sotto_il_tetto(self):
        """/code-review dell'11/12, rilievo vero: fase160 riporta un `limit` oltre il suo
        massimo al valore di partenza (2001 -> 500 per le garanzie, 501 -> 100 per le
        controversie). La «riga in piu'» chiesta da V1 faceva leggere al guardiano MENO righe
        di prima, e l'ERROR del tetto non poteva mai scattare. Le prove V1 qui sotto usano un
        archivio finto che non ha quel taglio: questa usa quello VERO."""
        gar = self.sys.garanzia
        vecchio = self.now - 10 * 86400
        for i in range(750):           # 600 restano 'in_garanzia', 150 contestate qui sotto
            self.assertTrue(gar.apri("pren-tetto-%03d" % i, 100, alloggio_id="casa",
                                     ora_checkin_ts=vecchio), "premessa: garanzia non aperta")
        for i in range(150):
            self.assertTrue(gar.contesta("pren-tetto-%03d" % i, "prova").get("ok"),
                            "premessa: contestazione non registrata")
        lette = []
        vera = gar.aperte

        def _aperte(**k):
            righe = vera(**k)
            lette.append(len(righe))
            return righe
        gar.aperte = _aperte
        rep = G.scansiona(self.sys, ora=lambda: self.now)
        self.assertEqual(lette, [600], "garanzie aperte lette dal guardiano: %r su 600" % (lette,))
        self.assertEqual(len(rep["anomalie"].get("escrow_bloccato") or []), 600,
                         "escrow bloccati visti: le 600 non contestate e scadute")
        self.assertEqual(len(rep["anomalie"].get("controversia_aperta") or []), 150,
                         "controversie viste su 150 aperte")

    def test_V1_garanzie_aperte_al_tetto_lo_dicono(self):
        class _GaranziaPiena:
            def aperte(self, *, limit):
                return [{"prenotazione_id": "g%d" % i, "sblocco_auto_ts": 0}
                        for i in range(limit)]

            def aperte_scadute(self, *, ora_ts, grazia_ore, limit=500):
                return []

            def contestate(self, *, limit):
                return []
        self.sys.garanzia = _GaranziaPiena()
        with self.assertLogs("core_auto.guardiano", "ERROR") as log:
            G.scansiona(self.sys, ora=lambda: self.now)
        self.assertTrue(any("tetto_raggiunto" in r for r in log.output), log.output)

    def test_V1_al_tetto_ESATTO_tace_e_oltre_taglia(self):
        """Caccia agli errori silenziosi (11/12): con esattamente `tetto` righe non c'e' niente
        di non guardato, e gridare sarebbe un falso allarme (regola ferrea 10). Solo la riga in
        piu' chiesta apposta dice che ce ne sono oltre; quella non si guarda come le altre.
        Il tetto e' `G.TETTO_GARANZIE` (CR1, 12/12: il +1 sta nel massimo di fase160)."""
        from unittest import mock

        class _GaranziaGiusta:
            def aperte(self, *, limit):
                return [{"prenotazione_id": "g%d" % i, "sblocco_auto_ts": 0}
                        for i in range(min(limit, G.TETTO_GARANZIE))]

            def aperte_scadute(self, *, ora_ts, grazia_ore, limit=500):
                return []

            def contestate(self, *, limit):
                return []
        self.sys.garanzia = _GaranziaGiusta()
        with mock.patch.object(G.logger, "error") as errore:
            G.scansiona(self.sys, ora=lambda: self.now)
        errore.assert_not_called()
        with self.assertLogs("core_auto.guardiano", "ERROR"):
            self.assertEqual(G._al_tetto([{"n": 1}, {"n": 2}, {"n": 3}], 2, "prova"),
                             [{"n": 1}, {"n": 2}])

    def test_V1_sotto_il_tetto_tace(self):
        from unittest import mock
        with mock.patch.object(G.logger, "error") as errore:   # assertNoLogs: Python >= 3.10
            G.scansiona(self.sys, ora=lambda: self.now)
        errore.assert_not_called()


class TestRiassuntoEmail(_Base):

    def test_l_email_di_allarme_e_costruita_e_XSS_safe(self):
        rep = {"conta": 1, "pulito": False,
               "anomalie": {"payout_orfano": [{"host_id": "<script>x</script>",
                                               "minori": 100}]}}
        html = G.riassunto_html(rep)
        self.assertIn("Guardiano", html)
        self.assertNotIn("<script>x", html, "il riassunto non e' XSS-safe")
        self.assertIn("&lt;script&gt;", html)

    def test_il_rapporto_pulito_non_dice_allarme_e_non_mente_sul_silenzio(self):
        """16/11, mail vista dal fondatore («autorizzato»): dal 14/9 il rapporto parte OGNI
        giorno anche quando tutto quadra (fase83, giro quotidiano), ma il corpo era rimasto
        quello dell'allarme: titolo rosso «&#9888; Il Guardiano ha trovato 0 stato/i
        anomalo/i» e «Se questo elenco e' vuoto non ricevi nulla», falso perche' la mail
        arrivava. Un allarme che grida a vuoto insegna a ignorarlo (regola ferrea 10)."""
        html = G.riassunto_html({"conta": 0, "pulito": True, "anomalie": {},
                                 "non_eseguiti": []})
        for falso in ("&#9888;", "stato/i anomalo/i", "non ricevi nulla",
                      "non dovrebbero poter esistere", "#c0392b"):
            self.assertNotIn(falso, html, "il rapporto PULITO dice ancora %r" % falso)
        self.assertIn("tutto quadra", html)
        self.assertIn("ogni giorno", html, "non dice che il silenzio e' l'allarme")

    def test_l_allarme_vero_resta_rosso(self):
        # anche lo stato impossibile (D19): «pulito» con anomalie dentro resta un allarme
        for pulito in (False, True):
            with self.subTest(pulito=pulito):
                html = G.riassunto_html({"conta": 1, "pulito": pulito,
                                         "anomalie": {"payout_orfano": [{"host_id": "h"}]}})
                self.assertIn("&#9888; Il Guardiano ha trovato 1 stato/i anomalo/i", html)
                self.assertIn("#c0392b", html)
                self.assertNotIn("tutto quadra", html)

    def test_pulito_con_controlli_non_eseguiti_non_dice_tutto_controllato(self):
        html = G.riassunto_html({"conta": 0, "pulito": True, "anomalie": {},
                                 "non_eseguiti": ["stripe: chiave assente"]})
        self.assertNotIn("&#9888; Il Guardiano ha trovato", html)
        self.assertIn("Controlli NON ESEGUITI (1)", html)
        self.assertIn("stripe: chiave assente", html)
        self.assertNotIn("tutto quadra", html,
                         "«tutto quadra» con un controllo che non ha guardato e' un verde finto")

    def test_un_elenco_lungo_dice_quanti_ne_ha_lasciati_fuori(self):
        """Revisione della M3 (16/11): la mail mostra le prime 5 voci di ogni elenco e taceva
        sulle altre -- con 8 prenotazioni rotte ne nominava 5. Il taglio resta (la mail e' un
        avviso, non il registro), ma si dice; e a 5 voci esatte non c'e' niente da dire."""
        for n, coda in ((7, "e altri 2 non mostrati qui"), (5, None)):
            with self.subTest(n=n):
                html = G.riassunto_html({"conta": n, "pulito": False,
                                         "anomalie": {"x": ["R-%d" % i for i in range(n)]}})
                self.assertIn("R-4", html)
                self.assertNotIn("R-5", html)
                if coda:
                    self.assertIn(coda, html, "la mail ha tagliato l'elenco senza dirlo")
                else:
                    self.assertNotIn("non mostrati", html)


class TestEndpointManuale(_Base):
    """La rotta a richiesta `/api/bunker/guardiano`: stesso controllo del giro giornaliero,
    ma eseguito subito. Deve essere protetta (bunker) e READ-ONLY."""

    def test_endpoint_richiede_il_bunker_e_e_read_only(self):
        import json as _j
        from fase83_server import crea_router
        r = crea_router(self.sys, host_key="hk", admin_key="ak",
                        base_url="https://bookinvip.com")
        # senza sessione bunker -> se il bunker e' configurato, 403; se non lo e' (come qui,
        # nei test), l'operazione read-only puo' passare. In entrambi i casi NON deve
        # sollevare ne' 500, e su un sistema pulito il referto e' 'pulito'.
        st, corpo = r.gestisci("GET", "/api/bunker/guardiano", {}, None,
                               {"X-Admin-Key": "ak"})
        self.assertIn(st, (200, 403), corpo)
        if st == 200:
            self.assertIn("pulito", corpo)


class TestNonSollevaMai(_Base):

    def test_scansiona_non_solleva_su_sistema_rotto(self):
        class Rotto:
            def __getattr__(self, n):
                raise RuntimeError("giu")
        try:
            rep = G.scansiona(Rotto())
        except Exception as e:
            self.fail("il guardiano solleva su sistema rotto: %s" % e)
        self.assertIsInstance(rep, dict)


class TestIlFrenoRileggeIContiSeNessunoGliDiceDiNo(_BancoDelFreno):
    """Voce 457. Sta qui, e non con le altre in `test_freno_bonifici`, perche' il Giudice accende
    otto file per riga e su queste righe interroga il Guardiano."""

    def test_chi_non_dice_di_aver_letto_i_conti_li_fa_rileggere(self):
        rif = self._pronta()
        rec = self.sis.pagamenti_pendenti.info(rif)
        netto = int(self.sis.payout.info(rif)["minori"])
        self.r._freno_ai_bonifici()
        self.assertEqual("", self.r._conti_fermi(rif, rec), "a conti sani non ferma nessuno")
        self._segno_meno()
        with fase83_server._BONIFICI_LOCK, self.assertLogs("core_auto.server", "ERROR"):
            self.assertEqual("conti_da_rileggere", self.r._conti_fermi(rif, rec))
            self.assertEqual("conti_non_tornano",
                             self.r._trasferisci_sotto_chiave(rif, netto, False, False))
            self.assertEqual([], self._pagati(), "pagato senza rileggere i conti di tutti")
            self.r._trasferisci_sotto_chiave(rif, netto, False, False, conti_letti=True)
        self.assertEqual([rif], self._pagati(), "a fermarlo era solo la rilettura")

    def test_dopo_24_ore_il_giro_paga_coi_conti_che_ha_appena_letto(self):
        rif, _ = self._bonifico_con(self.stripe)             # l'ospite non dice niente
        with mock.patch.object(archivi, "scansiona_archivi",
                               side_effect=archivi.scansiona_archivi) as letture:
            self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + 900 * 86400)
        self.assertEqual(([rif], 0), (self._pagati(), letture.call_count),
                         "una lettura di tutti gli archivi per ogni bonifico del giro")


if __name__ == "__main__":
    unittest.main(verbosity=2)
