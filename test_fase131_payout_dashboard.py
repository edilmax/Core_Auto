"""Test Fase 131 - Payout dashboard. SQLite :memory:.
E le guardie di `TestIBuchiDelGiudice` (2026-09-04), nate dai 24 mutanti sopravvissuti al giro
intero del Giudice con i sei occhi (dedicato + cinque che importano il modulo)."""
import sqlite3
import threading
import unittest

from fase131_payout_dashboard import PayoutDashboard, crea_payout_dashboard


def pd():
    p = crea_payout_dashboard(":memory:")
    p.inizializza_schema()
    return p


class TestPayout(unittest.TestCase):
    def test_maturato_e_riepilogo_per_valuta(self):
        p = pd()
        self.assertTrue(p.registra_maturato("p1", "h1", 9700, "USD"))
        self.assertTrue(p.registra_maturato("p2", "h1", 5000, "EUR"))
        r = p.riepilogo("h1")
        self.assertEqual(r["USD"]["maturato"], 9700)
        self.assertEqual(r["EUR"]["maturato"], 5000)

    def test_transizioni_valide(self):
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        self.assertTrue(p.aggiorna_stato("p1", "in_transito"))
        self.assertTrue(p.aggiorna_stato("p1", "pagato"))
        self.assertFalse(p.aggiorna_stato("p1", "maturato"))   # pagato è terminale

    def test_transizione_illegale(self):
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        self.assertFalse(p.aggiorna_stato("p1", "pagato"))     # maturato->pagato no
        self.assertFalse(p.aggiorna_stato("p1", "boh"))

    def test_da_pagare(self):
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        p.registra_maturato("p2", "h1", 3000, "USD")
        p.aggiorna_stato("p2", "in_transito")
        self.assertEqual(p.da_pagare("h1", "USD"), 12700)
        p.aggiorna_stato("p2", "pagato")
        self.assertEqual(p.da_pagare("h1", "USD"), 9700)       # pagato escluso

    def test_input_invalido(self):
        p = pd()
        self.assertFalse(p.registra_maturato("p1", "h1", -5, "USD"))
        self.assertFalse(p.registra_maturato("p1", "h1", 100, "EURO"))
        self.assertFalse(p.registra_maturato("", "h1", 100, "USD"))

    def test_idempotente(self):
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        p.registra_maturato("p1", "h1", 9999, "USD")           # IGNORE
        self.assertEqual(p.riepilogo("h1")["USD"]["maturato"], 9700)

    def test_host_vuoto(self):
        self.assertEqual(pd().riepilogo("hX"), {})


class _ConnConGara:
    """Connessione vera: subito dopo la lettura dello stato, un altro processo lo cambia."""

    def __init__(self, con, gara):
        self._c, self._gara = con, gara

    def __enter__(self):
        self._c.__enter__()
        return self

    def __exit__(self, *a):
        return self._c.__exit__(*a)

    def close(self):
        self._c.close()

    def execute(self, sql, *a):
        cur = self._c.execute(sql, *a)
        if not sql.startswith("SELECT stato"):
            return cur
        righe = cur.fetchall()
        self._gara(self._c)
        import types
        return types.SimpleNamespace(fetchone=lambda: righe[0] if righe else None)


class TestPY4LaTransizioneNonScavalcaUnCambioNelFrattempo(unittest.TestCase):
    def test_lo_stato_cambiato_fra_lettura_e_scrittura_non_si_sovrascrive(self):
        p = pd()
        self.assertTrue(p.registra_in_attesa("R1", "h1", 1000, "EUR"))
        vero = p._apri
        fatto = []

        def gara(con):
            if not fatto:
                fatto.append(1)
                con.execute("UPDATE payout SET stato='trattenuto' WHERE prenotazione_id='R1'")

        p._apri = lambda: _ConnConGara(vero(), gara)
        esito = p.aggiorna_stato("R1", "maturato")
        p._apri = vero
        self.assertEqual(fatto, [1])
        self.assertIs(esito, False)
        self.assertEqual(p.info("R1")["stato"], "trattenuto")


class _ConnCheEsplode:
    """Una connessione che esplode a ogni istruzione: esercita il ramo `except` di OGNI metodo.
    `_apri` ingoia l'errore del PRAGMA (e' un `except sqlite3.Error`), quindi si arriva al metodo."""

    def execute(self, *a, **k):
        raise sqlite3.OperationalError("disco rotto (finto)")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestIBuchiDelGiudice(unittest.TestCase):
    """Guardie nate dai 24 mutanti SOPRAVVISSUTI al giro intero del Giudice del 2026-09-04
    (62 punti, sei occhi: dedicato + cinque che importano il modulo; 38 uccisi). Ognuna porta
    nel nome le righe dei mutanti, e' stata vista ROSSA contro di loro prima che verde (D20)
    e difende un contratto scritto nel modulo. Nessun mutante e' stato dichiarato equivalente (B6)."""

    def test_riga46_98_119_un_payout_a_ZERO_si_registra_e_vale_zero_non_viene_rifiutato(self):
        # Col mutante `_pos(0)` vale -1 (o il confine `< 0` diventa `<= 0`) e un payout a ZERO viene
        # rifiutato. Zero e' un importo legittimo (quota host azzerata da una controversia): «un
        # payout a zero e' un numero, non un buco». Nessuno dei sei occhi registrava uno zero.
        p = pd()
        self.assertIs(p.registra_maturato("p0", "h1", 0, "USD"), True)
        self.assertEqual(p.riepilogo("h1"), {"USD": {"maturato": 0}})
        self.assertEqual(p.info("p0")["minori"], 0)
        self.assertIs(p.registra_in_attesa("a0", "h1", 0, "EUR"), True)
        self.assertEqual(p.stato_di("a0"), "in_attesa")
        # e sotto zero resta rifiutato: il confine e' 0, non 1
        self.assertIs(p.registra_maturato("neg", "h1", -1, "USD"), False)
        self.assertEqual(p.stato_di("neg"), "")

    def test_riga109_e_sorelle_un_errore_del_DB_lascia_nel_log_L_ECCEZIONE_non_solo_la_frase(self):
        # Il modulo ha DODICI rami d'errore uguali (uno per metodo) e la stessa mutazione
        # (`exc_info=True` -> `False`) e' sopravvissuta in ognuno. ⛔ `False` non e' `None`:
        # «assertIsNotNone» lo lascerebbe vivo (lezione gia' pagata dal progetto). La guardia
        # pretende LA COSA, del tipo giusto: la tupla (tipo, eccezione, traceback) con dentro
        # l'eccezione del disco rotto. Senza traceback, un errore del DB sui soldi dell'host si
        # scoprirebbe da una frase generica: nessuno saprebbe COSA e' rotto.
        p = PayoutDashboard(lambda: _ConnCheEsplode(), orologio=lambda: 1)
        chiamate = [
            ("registra_maturato", ("p1", "h1", 100, "EUR"), False),    # 109
            ("registra_in_attesa", ("p1", "h1", 100, "EUR"), False),   # 130
            ("rimuovi", ("p1",), False),                               # 145
            ("aggiorna_stato", ("p1", "in_transito"), False),          # 164
            ("aumenta_payout", ("p1", 5), False),                      # 232
            ("info", ("p1",), None),                                   # 251
            ("imposta_importo", ("p1", 5), False),                     # 327
            ("riallinea_maturato", ("p1", 5), False),                  # busta A3
        ]
        for nome, args, atteso in chiamate:
            with self.subTest(metodo=nome):
                with self.assertLogs("core_auto.payout_dashboard", level="WARNING") as cm:
                    self.assertEqual(getattr(p, nome)(*args), atteso)
                rec = cm.records[-1]
                self.assertIsInstance(rec.exc_info, tuple,
                                      "%s: exc_info=%r (False non e' un traceback)" % (nome, rec.exc_info))
                self.assertIsInstance(rec.exc_info[1], sqlite3.OperationalError, nome)
        # `tutti` (V1 del B1c, 11/12) non torna piu' [] e `stato_di` (voce 351, 26/12) non torna
        # piu' '': SOLLEVANO, e lasciano lo stesso il traceback. Voci 329 e 374 (27/12):
        # `riepilogo`, `conta_pagati` ed `elenca` davano {}, 0 e [], cioe' «nessun bonifico»
        for nome, args in (("tutti", ()), ("stato_di", ("p1",)), ("riepilogo", ("h1",)),
                           ("conta_pagati", ("h1",)), ("elenca", ("h1",))):
            with self.subTest(metodo=nome):
                with self.assertLogs("core_auto.payout_dashboard", level="WARNING") as cm:
                    with self.assertRaises(sqlite3.OperationalError):
                        getattr(p, nome)(*args)
                self.assertIsInstance(cm.records[-1].exc_info, tuple,
                                      "%s: exc_info senza traceback" % nome)
                self.assertIsInstance(cm.records[-1].exc_info[1], sqlite3.OperationalError)
        with self.assertRaises(sqlite3.OperationalError):       # voce 466: a richiesta anche `info`
            p.info("p1", solleva=True)

    def test_riga203_240_261_318_un_id_che_non_e_una_stringa_non_trova_niente_nemmeno_se_il_numero_coincide(self):
        # SQLite confronta '123' (TEXT) con 123 (INTEGER) applicando l'affinita' TEXT: senza la
        # guardia `isinstance(..., str)` un intero troverebbe la riga. Col mutante (and -> or) la
        # guardia lascia passare i non-stringa: un chiamante che sbaglia tipo legge o modifica
        # soldi altrui.
        p = pd()
        self.assertIs(p.registra_maturato("123", "456", 9700, "USD"), True)
        self.assertEqual(p.stato_di(123), "")                                        # 203
        self.assertIsNone(p.info(123))                                               # 240
        self.assertEqual(p.elenca(456), [])                                          # 261
        self.assertIs(p.imposta_importo(123, 500), False)                            # 318
        self.assertEqual(p.info("123")["minori"], 9700)                              # l'importo non e' stato toccato
        self.assertEqual(p.stato_di("123"), "maturato")
        self.assertEqual(len(p.elenca("456")), 1)

    def test_riga267_270_295_un_filtro_vuoto_o_non_stringa_non_filtra_niente(self):
        p = pd()
        p.registra_maturato("p1", "h1", 100, "USD")
        p.registra_in_attesa("p2", "h1", 200, "EUR")
        tutti = [r["prenotazione_id"] for r in p.elenca("h1")]
        self.assertEqual(tutti, ["p1", "p2"])
        for vuoto in ("", None, 0, 123):
            with self.subTest(filtro=vuoto):
                self.assertEqual([r["prenotazione_id"] for r in p.elenca("h1", stato=vuoto)], tutti)    # 267
                self.assertEqual([r["prenotazione_id"] for r in p.elenca("h1", valuta=vuoto)], tutti)   # 270
                self.assertEqual([r["prenotazione_id"] for r in p.tutti(stato=vuoto)], tutti)           # 295
        self.assertEqual([r["prenotazione_id"] for r in p.elenca("h1", stato="in_attesa")], ["p2"])
        self.assertEqual([r["prenotazione_id"] for r in p.elenca("h1", valuta=" eur ")], ["p2"])

    def test_riga263_292_un_limite_fuori_misura_ricade_sul_predefinito_e_non_fa_esplodere_la_lettura(self):
        p = pd()
        for i in range(3):
            p.registra_maturato("p%d" % i, "h1", 100, "USD")
        for limite in (0, -1, 5001, "5", 2.5, None):
            with self.subTest(limite=limite):
                self.assertEqual(len(p.tutti(limit=limite)), 3)                       # 292: ricade su 2000
                self.assertEqual(len(p.elenca("h1", limit=limite)), 3)                # 263: ricade su 200
        self.assertEqual(len(p.tutti(limit=2)), 2)
        self.assertEqual(len(p.elenca("h1", limit=2)), 2)

    # Le tre guardie qui sotto chiudono gli 11 mutanti che sopravvivono al SOLO test dedicato
    # (li uccidevano gli altri cinque occhi): cosi' il dedicato basta da solo, e un giro sul
    # modulo costa 0,1 s di normale invece di 68.
    def test_riga46_119_120_un_importo_o_un_id_non_validi_sono_rifiutati_anche_dal_payout_in_attesa(self):
        # `_pos` vuole un int vero, non bool, >= 0 (col mutante and -> or passano float e bool, e una
        # stringa fa esplodere il confronto); `registra_in_attesa` ha la stessa guardia d'ingresso di
        # `registra_maturato`, ma nessun test la esercitava con ingressi sbagliati.
        p = pd()
        for pid, host, minori, valuta in (("p1", "h1", 2.5, "USD"), ("p1", "h1", True, "USD"),
                                         ("p1", "h1", "5", "USD"), ("p1", "h1", None, "USD"),
                                         ("p1", "h1", -5, "USD"), ("p1", "", 100, "USD"),
                                         ("", "h1", 100, "USD"), ("p1", "h1", 100, "EURO"),
                                         ("p1", "h1", 100, "")):
            with self.subTest(pid=pid, host=host, minori=minori, valuta=valuta):
                self.assertIs(p.registra_maturato(pid, host, minori, valuta), False)      # 46
                self.assertIs(p.registra_in_attesa(pid, host, minori, valuta), False)     # 119, 120
        self.assertEqual(p.tutti(), [], "un ingresso rifiutato non lascia righe")

    def test_riga143_223_224_318_rimuovi_dice_True_e_aumenta_o_imposta_l_importo_solo_con_un_delta_o_una_quota_positivi(self):
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        for delta in (0, -5, True, 2.5, "5", None):
            with self.subTest(delta=delta):
                self.assertIs(p.aumenta_payout("p1", delta), False)                        # 223, 224
                self.assertIs(p.imposta_importo("p1", delta), False)                       # 318
                self.assertEqual(p.info("p1")["minori"], 9700)
        self.assertIs(p.aumenta_payout("p1", 300), True)
        self.assertEqual(p.info("p1")["minori"], 10000)
        self.assertIs(p.aumenta_payout("manca", 300), False)                               # nessuna riga toccata
        self.assertIs(p.imposta_importo("p1", 4200), True)
        self.assertEqual(p.info("p1")["minori"], 4200)
        self.assertIs(p.imposta_importo("manca", 4200), False)
        self.assertIs(p.rimuovi("p1"), True)                                               # 143
        self.assertIsNone(p.info("p1"))
        self.assertIs(p.rimuovi("p1"), True, "idempotente: rimuovere il gia' rimosso e' True")

    def test_139_imposta_importo_e_rimuovi_SOLO_SE_LO_STATO_E_ANCORA_quello_chiesto(self):
        # Voce 139: la compensazione della penale legge i 'maturato' e scrive dopo. Se nel mezzo il
        # bonifico e' stato fermato (contestazione) o tolto, non lo tocca, e lo deve sapere.
        p = pd()
        p.registra_maturato("p1", "h1", 9700, "USD")
        self.assertTrue(p.aggiorna_stato("p1", "trattenuto"))
        self.assertIs(p.imposta_importo("p1", 4200, solo_se_stato="maturato"), False)
        self.assertIs(p.rimuovi("p1", solo_se_stato="maturato"), False)
        self.assertEqual((p.stato_di("p1"), p.info("p1")["minori"]), ("trattenuto", 9700),
                         "un bonifico FERMATO e' stato ridotto o tolto")
        self.assertIs(p.imposta_importo("manca", 4200, solo_se_stato="maturato"), False)
        self.assertIs(p.rimuovi("manca", solo_se_stato="maturato"), False,
                      "con lo stato chiesto, togliere cio' che non c'e' NON e' fatto")
        p.registra_maturato("p2", "h1", 9700, "USD")
        self.assertIs(p.imposta_importo("p2", 4200, solo_se_stato="maturato"), True)
        self.assertEqual(p.info("p2")["minori"], 4200)
        self.assertIs(p.rimuovi("p2", solo_se_stato="maturato"), True)
        self.assertIsNone(p.info("p2"))

    def test_466_imposta_importo_e_rimuovi_SOLO_SE_VALE_ANCORA_quanto_letto(self):
        # Voce 466: due processi leggono lo stesso bonifico e gli tolgono una penale ciascuno.
        # L'importo si scrive intero: il secondo, che ha letto la cifra vecchia, non scrive.
        p = pd()
        for rif in ("p1", "p2"):
            p.registra_maturato(rif, "h1", 9000, "EUR")
        self.assertIs(p.imposta_importo("p1", 7000, solo_se_stato="maturato", se_minori=9000), True)
        self.assertIs(p.imposta_importo("p1", 6000, solo_se_stato="maturato", se_minori=9000), False)
        self.assertIs(p.rimuovi("p1", solo_se_stato="maturato", se_minori=9000), False)
        self.assertEqual({r["prenotazione_id"]: r["minori"] for r in p.elenca("h1")},
                         {"p1": 7000, "p2": 9000})
        self.assertIs(p.rimuovi("p1", solo_se_stato="maturato", se_minori=7000), True)
        self.assertEqual([r["prenotazione_id"] for r in p.elenca("h1")], ["p2"])

    def test_A3_riallinea_maturato_scrive_la_quota_SOLO_dove_deve_e_dice_se_l_ha_scritta(self):
        # Busta A3 di Proton, colpo 2: la scrittura sola dell'arbitro non aveva nessuna prova fra
        # gli occhi di fase131. Da 'trattenuto', 'maturato' e 'in_attesa' (colpo 1) scrive quota,
        # stato 'maturato' e l'ora, e dice True; da 'in_transito'/'pagato', su una riga che non
        # c'e', con una quota non positiva o un riferimento che non e' una stringa non scrive e
        # dice False. ⛔ `True` fisso direbbe «scritto» su una riga mai riscritta: l'arbitro
        # pagherebbe subito il pieno.
        ora = [1]
        p = crea_payout_dashboard(":memory:", orologio=lambda: ora[0])
        p.inizializza_schema()
        for rif, arrivo in (("t", "trattenuto"), ("m", "maturato"), ("a", "in_attesa")):
            with self.subTest(da=arrivo):
                ora[0] = 1
                p.registra_maturato(rif, "h1", 17400, "EUR")
                if arrivo == "trattenuto":
                    p.aggiorna_stato(rif, "trattenuto")
                elif arrivo == "in_attesa":
                    p.rimuovi(rif)
                    p.registra_in_attesa(rif, "h1", 17400, "EUR")
                ora[0] = 777
                self.assertIs(p.riallinea_maturato(rif, 8700), True)
                r = p.info(rif)
                self.assertEqual((r["stato"], r["minori"]), ("maturato", 8700))
                self.assertEqual([x["ts"] for x in p.tutti() if x["prenotazione_id"] == rif], [777],
                                 "l'ora della riga non e' quella della scrittura (FIFO delle penali)")
        for rif, arrivo in (("i", "in_transito"), ("g", "pagato")):
            with self.subTest(da=arrivo):
                p.registra_maturato(rif, "h1", 17400, "EUR")
                p.aggiorna_stato(rif, "in_transito")
                if arrivo == "pagato":
                    p.aggiorna_stato(rif, "pagato")
                self.assertIs(p.riallinea_maturato(rif, 8700), False)
                self.assertEqual((p.stato_di(rif), p.info(rif)["minori"]), (arrivo, 17400),
                                 "un bonifico partito o pagato e' stato riscritto")
        self.assertIs(p.riallinea_maturato("manca", 8700), False)
        p.registra_maturato("z", "h1", 17400, "EUR")
        p.aggiorna_stato("z", "trattenuto")
        for quota in (0, -1, True):
            with self.subTest(quota=quota):
                self.assertIs(p.riallinea_maturato("z", quota), False)
        p.registra_maturato("123", "h1", 17400, "EUR")
        p.aggiorna_stato("123", "trattenuto")
        self.assertIs(p.riallinea_maturato(123, 8700), False)
        self.assertIs(p.riallinea_maturato("", 8700), False)
        self.assertEqual([(p.stato_di(x), p.info(x)["minori"]) for x in ("z", "123")],
                         [("trattenuto", 17400)] * 2, "una quota rifiutata ha scritto lo stesso")

    def test_A4_1_riallinea_maturato_con_se_minori_scrive_SOLO_sulla_riga_letta(self):
        # Prova A4_1 (28/10): l'arbitro legge la riga, calcola la quota e poi scrive. Se nel mezzo
        # una compensazione di penale ha ridotto la riga, la quota calcolata sulla riga vecchia
        # restituirebbe all'host la parte gia' usata per la penale: con `se_minori` scrive solo se
        # l'importo e' ancora quello letto, e dice False se non ha scritto.
        p = pd()
        p.registra_maturato("p1", "h1", 17400, "EUR")
        self.assertIs(p.imposta_importo("p1", 14400, solo_se_stato="maturato"), True)  # la penale
        self.assertIs(p.riallinea_maturato("p1", 8700, se_minori=17400), False)
        self.assertEqual((p.stato_di("p1"), p.info("p1")["minori"]), ("maturato", 14400),
                         "la quota calcolata su una riga che non c'e' piu' e' stata scritta")
        self.assertIs(p.riallinea_maturato("p1", 5700, se_minori=14400), True)
        self.assertEqual((p.stato_di("p1"), p.info("p1")["minori"]), ("maturato", 5700))
        p.registra_maturato("p2", "h1", 17400, "EUR")
        p.aggiorna_stato("p2", "trattenuto")
        self.assertIs(p.riallinea_maturato("p2", 8700, se_minori=17400), True)
        self.assertEqual((p.stato_di("p2"), p.info("p2")["minori"]), ("maturato", 8700))

    def test_riga343_il_ledger_in_memoria_si_usa_anche_da_un_altro_thread(self):
        # Il web server serve ogni richiesta in un thread diverso: `check_same_thread=False` esiste
        # per questo. Col mutante (False -> True) la prima scrittura da un altro thread fallisce in
        # silenzio (ProgrammingError catturato -> False): il payout dell'host non viene mai registrato.
        p = pd()
        esiti = []
        t = threading.Thread(target=lambda: esiti.append(p.registra_maturato("p1", "h1", 100, "USD")))
        t.start()
        t.join(5)
        self.assertEqual(esiti, [True])
        self.assertEqual(p.stato_di("p1"), "maturato")


class TestFB1LaRitenutaTrattenutaSiSegnaColBonifico(unittest.TestCase):
    """FB1 (11/11): `trattieni_ritenuta` riduce il bonifico e segna la ritenuta in UNA scrittura,
    una volta sola e mai fino a zero; un archivio di prima riceve la colonna senza perdere righe."""

    def test_una_volta_sola_e_la_penale_dopo_non_la_disfa(self):
        p = pd()
        p.registra_maturato("p1", "h1", 18000, "EUR")
        self.assertEqual(p.ritenuta_trattenuta("p1"), 0)
        self.assertTrue(p.trattieni_ritenuta("p1", 4200))
        self.assertEqual((p.info("p1")["minori"], p.ritenuta_trattenuta("p1")), (13800, 4200))
        self.assertFalse(p.trattieni_ritenuta("p1", 4200), "una seconda volta NON si toglie")
        self.assertTrue(p.imposta_importo("p1", 13100))          # una penale dopo
        self.assertEqual((p.info("p1")["minori"], p.ritenuta_trattenuta("p1")), (13100, 4200))

    def test_al_confine_non_si_azzera_il_bonifico(self):
        for minori, esito, resta in ((4200, False, 4200), (4201, True, 1)):
            with self.subTest(minori=minori):
                p = pd()
                p.registra_maturato("p1", "h1", minori, "EUR")
                self.assertIs(p.trattieni_ritenuta("p1", 4200), esito)
                self.assertEqual(p.info("p1")["minori"], resta)

    def test_importi_assurdi_e_bonifico_assente(self):
        p = pd()
        p.registra_maturato("p1", "h1", 18000, "EUR")
        for r in (0, -5, True, "4200", None):
            with self.subTest(r=r):
                self.assertFalse(p.trattieni_ritenuta("p1", r))
        self.assertFalse(p.trattieni_ritenuta("nessuno", 100))
        self.assertEqual(p.ritenuta_trattenuta("nessuno"), 0)
        self.assertEqual(p.info("p1")["minori"], 18000)

    def test_PR312_un_numero_al_posto_del_nome_non_tocca_il_bonifico_123(self):
        # SQLite confronta il numero 123 col testo «123»: se il controllo sul nome passasse
        # (`or` al posto di `and`) la ritenuta si toglierebbe, e si leggerebbe, sul bonifico
        # di un'ALTRA prenotazione per una chiamata sbagliata.
        p = pd()
        p.registra_maturato("123", "h1", 18000, "EUR")             # ritenuta ancora da togliere
        self.assertIs(p.trattieni_ritenuta(123, 100), False)
        self.assertEqual((p.info("123")["minori"], p.ritenuta_trattenuta("123")), (18000, 0))
        p.registra_maturato("456", "h1", 18000, "EUR")
        self.assertTrue(p.trattieni_ritenuta("456", 4200))         # premessa: ritenuta segnata
        self.assertEqual(p.ritenuta_trattenuta(456), 0)

    def test_un_archivio_di_prima_riceve_la_colonna_e_tiene_le_righe(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        f = os.path.join(d, "payout.db")
        con = sqlite3.connect(f)
        with con:
            con.execute("CREATE TABLE payout (prenotazione_id TEXT PRIMARY KEY, host_id TEXT NOT "
                        "NULL, minori INTEGER NOT NULL, valuta TEXT NOT NULL, stato TEXT NOT "
                        "NULL, ts INTEGER NOT NULL)")
            con.execute("INSERT INTO payout VALUES ('p1','h1',9700,'EUR','maturato',1)")
        con.close()
        p = crea_payout_dashboard(f)
        p.inizializza_schema()
        p.inizializza_schema()                                   # ogni avvio: niente errori
        self.assertEqual((p.info("p1")["minori"], p.ritenuta_trattenuta("p1")), (9700, 0))
        self.assertTrue(p.trattieni_ritenuta("p1", 2000))
        self.assertEqual(p.info("p1")["minori"], 7700)


class TestCR2_PresoAManoStaNelRegistroDeiBonifici(unittest.TestCase):
    """CR2 (/code-review dell'11 e del 12/12). «Lo pago io a mano» lo diceva solo una riga del
    giornale, che per scelta puo' mancare (il giornale non rompe mai un pagamento): il guardiano
    e il pulsante lo DEDUCEVANO da altre righe, e sbagliavano (un bonifico Connect preso per uno a
    mano, o il contrario). Il fatto si scrive nel registro dei bonifici, nella STESSA scrittura
    che porta il bonifico in viaggio: o ci sono tutti e due, o nessuno."""

    def test_preso_a_mano_si_scrive_con_lo_stato_e_si_legge(self):
        p = pd()
        p.registra_maturato("a1", "h1", 1100, "EUR")
        p.registra_maturato("c1", "h1", 1100, "EUR")
        self.assertIs(p.aggiorna_stato("a1", "in_transito", a_mano=True), True)
        self.assertIs(p.aggiorna_stato("c1", "in_transito"), True)       # un bonifico Connect
        self.assertEqual((p.info("a1")["a_mano"], p.info("c1")["a_mano"]), (True, False))
        self.assertEqual({r["prenotazione_id"]: r["a_mano"]
                          for r in p.tutti(stato="in_transito")}, {"a1": True, "c1": False})
        self.assertIs(p.aggiorna_stato("a1", "pagato"), True)
        self.assertIs(p.info("a1")["a_mano"], True, "chiuso in 'pagato' ha perso la sua storia")

    def test_a_mano_solo_partendo_e_solo_se_lo_stato_cambia(self):
        p = pd()
        p.registra_maturato("a2", "h1", 1100, "EUR")
        self.assertIs(p.aggiorna_stato("a2", "pagato", a_mano=True), False,
                      "premessa: da 'maturato' a 'pagato' non si passa")
        self.assertIs(p.info("a2")["a_mano"], False, "un rifiuto ha scritto «a mano»")
        self.assertIs(p.aggiorna_stato("a2", "trattenuto", a_mano=True), False,
                      "«a mano» vale solo per un bonifico che parte ('in_transito')")
        self.assertEqual((p.info("a2")["stato"], p.info("a2")["a_mano"]), ("maturato", False))

    def test_un_archivio_di_prima_riceve_la_colonna_e_tiene_le_righe(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        f = os.path.join(d, "payout.db")
        con = sqlite3.connect(f)
        with con:
            con.execute("CREATE TABLE payout (prenotazione_id TEXT PRIMARY KEY, host_id TEXT NOT "
                        "NULL, minori INTEGER NOT NULL, valuta TEXT NOT NULL, stato TEXT NOT "
                        "NULL, ts INTEGER NOT NULL)")
            con.execute("INSERT INTO payout VALUES ('v1','h1',11,'EUR','in_transito',1)")
        con.close()
        p = crea_payout_dashboard(f)
        p.inizializza_schema()
        p.inizializza_schema()                                   # ogni avvio: niente errori
        self.assertEqual((p.info("v1")["stato"], p.info("v1")["a_mano"]), ("in_transito", False))


class _Raccogli:
    """Le righe ERROR del registro dei bonifici, anche quando non ce n'e' nessuna (assertLogs
    di Python 3.9 fallisce sul silenzio, e il silenzio qui va PROVATO, regola ferrea 10)."""

    def __enter__(self):
        import logging
        self.righe = []
        raccolta = self.righe

        class _H(logging.Handler):
            def emit(self, rec):
                if rec.levelno >= logging.ERROR:
                    raccolta.append(rec.getMessage())

        self._h, self._log = _H(), logging.getLogger("core_auto.payout_dashboard")
        self._log.addHandler(self._h)
        # il raccoglitore prova di essere ACCESO, o un silenzio qui non direbbe niente
        # (un `logging.disable` lasciato da un'altra prova lo renderebbe sordo)
        self._log.error("controllo del raccoglitore")
        if raccolta != ["controllo del raccoglitore"]:
            self._log.removeHandler(self._h)
            raise AssertionError("raccoglitore sordo: %r" % raccolta)
        raccolta.clear()
        return self

    def __exit__(self, *a):
        self._log.removeHandler(self._h)


class TestB2IlBonificoTrattenutoGridaSubito(unittest.TestCase):
    """B2 (10/12, decisione del fondatore del 9/12: «se e' istantaneo e' meglio perche' uno lo
    sa ... e provvede, anche manualmente»). Un bonifico all'host che diventa 'trattenuto' scrive
    UNA riga ERROR col codice nel momento in cui succede: il watchdog legge gli ERROR ogni 10
    minuti e li manda su Telegram (fase178.errori_freschi). Prima lo dicevano solo alcuni dei
    punti di fase83 che lo fermano; il posto unico e' la transizione, qui."""

    def _riga(self, p, rif, verso):
        with _Raccogli() as r:
            esito = p.aggiorna_stato(rif, verso)
        return esito, r.righe

    def test_da_maturato_a_trattenuto_una_riga_col_codice_e_l_importo(self):
        p = pd()
        p.registra_maturato("R1", "h1", 41200, "EUR")
        esito, righe = self._riga(p, "R1", "trattenuto")
        self.assertIs(esito, True)
        self.assertEqual(len(righe), 1, righe)
        for pezzo in ("BONIFICO TRATTENUTO | RIF: R1 | 41200 EUR | host: h1 | era: maturato",
                      "codice: payout_trattenuto |"):
            self.assertIn(pezzo, righe[0])

    def test_da_in_attesa_a_trattenuto_grida_uguale(self):
        p = pd()
        p.registra_in_attesa("R2", "h1", 500, "EUR")
        esito, righe = self._riga(p, "R2", "trattenuto")
        self.assertIs(esito, True)
        self.assertEqual(len(righe), 1, righe)
        self.assertIn("codice: payout_trattenuto |", righe[0])
        self.assertIn("era: in_attesa", righe[0])

    def test_gia_partito_verso_l_host_ha_il_suo_codice(self):
        p = pd()
        p.registra_maturato("R3", "h1", 900, "EUR")
        p.aggiorna_stato("R3", "in_transito")
        esito, righe = self._riga(p, "R3", "trattenuto")
        self.assertIs(esito, True)
        self.assertEqual(len(righe), 1, righe)
        self.assertIn("BONIFICO PARTITO E TRATTENUTO | RIF: R3 | 900 EUR", righe[0])
        self.assertIn("codice: payout_trattenuto_gia_partito |", righe[0])
        self.assertIn("era: in_transito", righe[0])

    def test_su_telegram_arrivano_riferimento_e_importo(self):
        """Il watchdog manda i primi 160 caratteri della riga del registro, col prefisso di
        main_casavip davanti (fase178.errori_freschi): riferimento e importo devono starci."""
        rif = "163409893d66e3edde6a9c62"                 # lunghezza di un riferimento vero
        for prima in ("maturato", "in_transito"):
            p = pd()
            p.registra_maturato(rif, "h_17a6ce057d83c49b", 41200, "EUR")
            if prima == "in_transito":
                p.aggiorna_stato(rif, "in_transito")
            _, righe = self._riga(p, rif, "trattenuto")
            riga = "2026-12-10 10:00:00,123 ERROR core_auto.payout_dashboard " + righe[0]
            self.assertIn("RIF: %s | 41200 EUR" % rif, riga.strip()[:160], prima)

    def test_un_riferimento_illeggibile_ha_un_nome_non_il_vuoto(self):
        p = pd()
        p.registra_maturato("€€€", "h1", 900, "EUR")
        _, righe = self._riga(p, "€€€", "trattenuto")
        self.assertIn("RIF: riferimento_vuoto_o_illeggibile |", righe[0])

    def test_un_allarme_che_si_rompe_non_fa_sembrare_non_fermato_il_bonifico(self):
        """D19: lo stato impossibile si costruisce a mano. La riga e' gia' 'trattenuto':
        se l'allarme esplode, chi chiama deve leggere True, o crede di doverla fermare a mano
        (fase83 scrive «bonifico_non_trattenuto»)."""
        p = pd()
        p.registra_maturato("R10", "h1", 900, "EUR")

        def esplode(*_a):
            raise RuntimeError("info rotto")
        p.info = esplode
        with self.assertLogs("core_auto.payout_dashboard", "WARNING") as cm:
            self.assertIs(p.aggiorna_stato("R10", "trattenuto"), True)
        self.assertEqual(p.stato_di("R10"), "trattenuto")
        # il giudice della CI sulla PR #388: `exc_info=True` -> `False` sopravviveva. Il
        # motivo del guasto deve arrivare nel registro, non solo la frase.
        rec = [r for r in cm.records if "allarme del bonifico trattenuto non scritto"
               in r.getMessage()]
        self.assertEqual(len(rec), 1, [r.getMessage() for r in cm.records])
        self.assertIsInstance(rec[0].exc_info, tuple,
                              "exc_info=%r (False non e' un traceback)" % (rec[0].exc_info,))
        self.assertIsInstance(rec[0].exc_info[1], RuntimeError)

    def test_tace_sulle_transizioni_sane(self):
        p = pd()
        p.registra_in_attesa("R4", "h1", 900, "EUR")
        with _Raccogli() as r:
            self.assertIs(p.aggiorna_stato("R4", "maturato"), True)
            self.assertIs(p.aggiorna_stato("R4", "in_transito"), True)
            self.assertIs(p.aggiorna_stato("R4", "pagato"), True)
        self.assertEqual(r.righe, [])

    def test_tace_quando_lo_sblocco_fa_ripartire_il_bonifico(self):
        p = pd()
        p.registra_maturato("R5", "h1", 900, "EUR")
        p.aggiorna_stato("R5", "trattenuto")
        esito, righe = self._riga(p, "R5", "in_transito")
        self.assertIs(esito, True)
        self.assertEqual(righe, [])

    def test_una_volta_sola_e_mai_su_una_transizione_rifiutata(self):
        p = pd()
        p.registra_maturato("R6", "h1", 900, "EUR")
        p.aggiorna_stato("R6", "trattenuto")
        esito, righe = self._riga(p, "R6", "trattenuto")       # gia' trattenuto
        self.assertEqual((esito, righe), (False, []))
        p.registra_maturato("R7", "h1", 900, "EUR")
        p.aggiorna_stato("R7", "in_transito")
        p.aggiorna_stato("R7", "pagato")
        esito, righe = self._riga(p, "R7", "trattenuto")       # pagato e' la fine
        self.assertEqual((esito, righe), (False, []))
        esito, righe = self._riga(p, "NON_ESISTE", "trattenuto")
        self.assertEqual((esito, righe), (False, []))

    def test_tace_se_un_altro_ha_cambiato_lo_stato_nel_frattempo(self):
        p = pd()
        p.registra_maturato("R8", "h1", 900, "EUR")
        vero = p._apri
        p._apri = lambda: _ConnConGara(vero(), lambda con: con.execute(
            "UPDATE payout SET stato='in_transito' WHERE prenotazione_id='R8'"))
        esito, righe = self._riga(p, "R8", "trattenuto")
        p._apri = vero
        self.assertEqual((esito, righe), (False, []))

    def test_il_riferimento_non_puo_scrivere_righe_finte_nel_registro(self):
        p = pd()
        rif = "R9\n2026-12-10 00:00:00 ERROR finto"
        p.registra_maturato(rif, "h1", 900, "EUR")
        esito, righe = self._riga(p, rif, "trattenuto")
        self.assertIs(esito, True)
        self.assertEqual(len(righe), 1, righe)
        self.assertNotIn("\n", righe[0])
        self.assertIn("RIF: R92026-12-1000:00:00ERRORfinto", righe[0])


class TestV1_UnaLetturaGuastaOTroncataNonSembraNessunBonifico(unittest.TestCase):
    """V1 (variant-analysis dell'11/12, chiusa nel B1c). `tutti` e' letto dal giro orario che
    PAGA (fase83 `_ritenta_bonifici_fermi`, `_segui_bonifici_in_viaggio`) e dal Guardiano.
    (a) Su un errore del database tornava [], cioe' «nessun bonifico»: il giro orario non
    pagava nessuno e taceva, e la sua docstring diceva il contrario («un registro che non si
    legge solleva»). (b) Oltre il tetto le righe piu' recenti non si leggevano, in silenzio."""

    class _ConnRotta:
        def execute(self, *_a, **_k):
            raise sqlite3.OperationalError("disk I/O error")

        def close(self):
            pass

    def test_V1a_un_database_guasto_solleva_e_non_dice_nessun_bonifico(self):
        p = pd()
        p.registra_maturato("p1", "h1", 100, "EUR")
        p._apri = lambda: self._ConnRotta()
        with self.assertLogs("core_auto.payout_dashboard", "WARNING"):
            with self.assertRaises(sqlite3.OperationalError,
                                   msg="un registro guasto letto come «nessun bonifico»"):
                p.tutti(stato="maturato")

    def test_V1b_oltre_il_tetto_lo_dice_con_un_ERROR_e_legge_il_tetto(self):
        p = pd()
        for i in range(4):
            p.registra_maturato("p%d" % i, "h1", 100, "EUR")
        with self.assertLogs("core_auto.payout_dashboard", "ERROR") as log:
            righe = p.tutti(stato="maturato", limit=3)
        self.assertEqual([r["prenotazione_id"] for r in righe], ["p0", "p1", "p2"])
        self.assertTrue(any("tetto_raggiunto" in r and "maturato" in r for r in log.output),
                        log.output)

    def test_V1b_al_tetto_esatto_tace(self):
        """L'altra direzione (regola ferrea 10): righe uguali al tetto non sono righe perse."""
        p = pd()
        for i in range(3):
            p.registra_maturato("p%d" % i, "h1", 100, "EUR")
        import fase131_payout_dashboard as F
        from unittest import mock
        with mock.patch.object(F.logger, "error") as errore:   # assertNoLogs: Python >= 3.10
            self.assertEqual(len(p.tutti(limit=3)), 3)
        errore.assert_not_called()


class TestLaPaginaDeiBonificiDellHost(unittest.TestCase):
    """Voce 307 (23/12, il fondatore): «I tuoi incassi» dava solo i totali per valuta, e l'host non
    vedeva quale bonifico, di quale prenotazione. `pagina_host` da' le righe una pagina alla volta,
    dalla piu' recente, col conto di quante sono; la ricerca va per codice della prenotazione."""

    def _pieno(self):
        ora = [1000]
        p = crea_payout_dashboard(":memory:", orologio=lambda: ora[0])
        p.inizializza_schema()
        for i, rif in enumerate(("aaaa1111ff", "aaaa2222ff", "bbbb3333ff")):
            ora[0] = 1000 + i * 10
            self.assertTrue(p.registra_maturato(rif, "h1", 100 * (i + 1), "EUR"))
        ora[0] = 5000
        self.assertTrue(p.registra_maturato("cccc4444ff", "h2", 999, "EUR"))
        return p

    def _rif(self, pagina):
        return [r["prenotazione_id"] for r in pagina["righe"]]

    def test_le_righe_dalla_piu_recente_col_totale_e_solo_le_sue(self):
        pag = self._pieno().pagina_host("h1")
        self.assertEqual(self._rif(pag), ["bbbb3333ff", "aaaa2222ff", "aaaa1111ff"])
        self.assertEqual(pag["totale"], 3)
        self.assertEqual(pag["righe"][0],
                         {"prenotazione_id": "bbbb3333ff", "minori": 300, "valuta": "EUR",
                          "stato": "maturato", "ts": 1020, "a_mano": False})

    def test_una_pagina_alla_volta_e_nessuna_riga_persa_o_doppia(self):
        p = self._pieno()
        prima, seconda = p.pagina_host("h1", limit=2), p.pagina_host("h1", limit=2, offset=2)
        self.assertEqual(self._rif(prima) + self._rif(seconda),
                         ["bbbb3333ff", "aaaa2222ff", "aaaa1111ff"])
        self.assertEqual((prima["totale"], seconda["totale"]), (3, 3),
                         "il totale e' di tutte le pagine, non di quella aperta")

    def test_nello_stesso_secondo_l_ordine_non_balla(self):
        """Tre bonifici nati nello stesso secondo: senza un secondo ordine la stessa riga puo'
        uscire in due pagine e un'altra in nessuna."""
        p = crea_payout_dashboard(":memory:", orologio=lambda: 7)
        p.inizializza_schema()
        for rif in ("r2", "r3", "r1"):
            p.registra_maturato(rif, "h1", 1, "EUR")
        self.assertEqual([self._rif(p.pagina_host("h1", limit=1, offset=i))[0]
                          for i in range(3)], ["r3", "r2", "r1"])

    def test_la_ricerca_prende_il_codice_come_lo_legge_l_host(self):
        p = self._pieno()
        for scritto, attesi in (("BVIP-AAAA-1111", ["aaaa1111ff"]), ("aaaa1111", ["aaaa1111ff"]),
                                (" bvip aaaa ", ["aaaa2222ff", "aaaa1111ff"]),
                                ("AAAA2222FF", ["aaaa2222ff"]), ("zzzz", []),
                                ("bbb", ["bbbb3333ff"]), ("BVIPB", ["bbbb3333ff"]),
                                # chi comincia a scrivere il codice non ha ancora detto quale
                                *((inizio, ["bbbb3333ff", "aaaa2222ff", "aaaa1111ff"])
                                  for inizio in ("", " ", "b", "BV", "bvi", "bvip", "BVIP-"))):
            with self.subTest(scritto):
                pag = p.pagina_host("h1", cerca=scritto)
                self.assertEqual(self._rif(pag), attesi)
                self.assertEqual(pag["totale"], len(attesi))

    def test_la_penale_restituita_si_cerca_col_numero_che_l_host_legge(self):
        """Porta 3 del 31/12: la riga mostrava «ND-2027-000001» e quel numero, scritto nella
        ricerca, rispondeva «Nessun bonifico con questo codice»."""
        p = self._pieno()
        self.assertTrue(p.registra_maturato("stornoND-ND-2027-000001", "h1", 60, "EUR"))
        for scritto in ("ND-2027-000001", "nd 2027", "N"):
            with self.subTest(scritto):
                self.assertEqual(self._rif(p.pagina_host("h1", cerca=scritto)),
                                 ["stornoND-ND-2027-000001"])
        self.assertEqual(p.pagina_host("h1", cerca="ND-2027-000002"), {"totale": 0, "righe": []})
        self.assertEqual(p.pagina_host("h2", cerca="ND-2027"), {"totale": 0, "righe": []})

    def test_i_segni_speciali_della_ricerca_non_prendono_tutto(self):
        """«%» e «_» in SQL vogliono dire «qualsiasi cosa»: qui sono segni che un codice non ha, e
        una ricerca fatta solo di quelli non trova niente, invece di trovare tutto."""
        p = self._pieno()
        for scritto in ("%", "_", "-", "a%1", "%%%%", "' OR 1=1 --", "vip", "bvipbvip"):
            with self.subTest(scritto):
                self.assertEqual(p.pagina_host("h1", cerca=scritto), {"totale": 0, "righe": []})

    def test_il_bonifico_di_un_altro_host_non_si_trova_nemmeno_col_codice_intero(self):
        self.assertEqual(self._pieno().pagina_host("h1", cerca="cccc4444ff"),
                         {"totale": 0, "righe": []})

    def test_preso_in_carico_a_mano_si_vede(self):
        p = self._pieno()
        self.assertTrue(p.aggiorna_stato("aaaa1111ff", "in_transito", a_mano=True))
        riga = p.pagina_host("h1", cerca="aaaa1111")["righe"][0]
        self.assertEqual((riga["stato"], riga["a_mano"], riga["ts"]), ("in_transito", True, 5000))

    def test_un_archivio_che_non_si_legge_solleva_e_non_dice_nessun_bonifico(self):
        class _Rotta:
            def execute(self, *a):
                raise sqlite3.OperationalError("database disk image is malformed")

            def close(self):
                pass
        p = self._pieno()
        p._apri = lambda: _Rotta()
        with self.assertLogs("core_auto.payout_dashboard", "WARNING") as reg:
            with self.assertRaises(sqlite3.OperationalError):
                p.pagina_host("h1")
        self.assertIs(reg.records[-1].exc_info[0], sqlite3.OperationalError)   # col suo perche'


class TestIlFrenoSiVedeAncheDaQui(unittest.TestCase):
    """Voce 470 (31/12). Il giro del Giudice sul blocco dei soldi accende solo i file dedicati, e le
    prove del freno stanno in `test_freno_bonifici.py`: rovesciando cinque righe di questo modulo
    (chi e' nuovo, chi si dimentica, chi e' gia' stato guardato) qui restava tutto verde."""

    STORTO, ALTRO = ("R1", "I2", "storto"), ("R2", "I3", "altro")

    def setUp(self):
        self.pd = crea_payout_dashboard(":memory:", orologio=lambda: 1000)
        self.pd.inizializza_schema()

    def test_a_una_persona_si_dicono_solo_i_fermi_nuovi(self):
        self.assertEqual(self.pd.segna_fermi([self.STORTO], True), [self.STORTO])
        self.assertEqual(self.pd.segna_fermi([self.STORTO, self.ALTRO], True), [self.ALTRO])
        self.assertEqual(self.pd.segna_fermi([self.STORTO, self.ALTRO], True), [])

    def test_un_conto_guardato_che_c_e_ancora_non_riferma_il_bonifico(self):
        self.pd.segna_fermi([self.STORTO], True)
        self.assertIs(self.pd.fermo_guardato(1), True)
        self.assertEqual(self.pd.segna_fermi([self.STORTO], True), [])
        self.assertEqual(self.pd.fermi_guardati(), {self.STORTO})
        self.assertEqual(self.pd.fermo_di("R1"), "")

    def test_un_conto_guardato_che_e_guarito_e_poi_torna_riferma(self):
        self.pd.segna_fermi([self.STORTO], True)
        self.assertIs(self.pd.fermo_guardato(1), True)
        self.pd.segna_fermi([], False)              # giro a meta': non sa se e' guarito
        self.assertEqual(self.pd.fermi_guardati(), {self.STORTO})
        self.pd.segna_fermi([], True)               # giro intero: guarito, si dimentica
        self.assertEqual(self.pd.fermi_guardati(), set())
        self.assertEqual(self.pd.segna_fermi([self.STORTO], True), [self.STORTO])
        self.assertEqual(self.pd.fermo_di("R1"), "I2")

    def test_ho_guardato_vale_una_volta_e_resta_scritto(self):
        self.pd.segna_fermi([self.STORTO, self.ALTRO], True)
        self.assertEqual([self.pd.fermo_guardato(n) for n in (1, 1, 77)], [True, False, False])
        self.assertEqual(self.pd.fermi_guardati(), {self.STORTO})
        self.assertEqual([self.pd.fermo_di(r) for r in ("R1", "R2")], ["", "I3"])

    def test_dimenticare_vale_una_volta_e_non_lascia_niente_scritto(self):
        self.pd.segna_fermi([self.STORTO, self.ALTRO], True)
        self.assertEqual([self.pd.fermo_guardato(n, dimentica=True) for n in (1, 1, 77)],
                         [True, False, False])
        self.assertEqual(self.pd.fermi_guardati(), set())
        self.assertEqual([f["chi"] for f in self.pd.fermi_aperti()], ["R2"])


if __name__ == "__main__":
    unittest.main()
