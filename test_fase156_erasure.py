"""Test 'tasto cancella tutto + verifica ovunque' (fase156): registra host -> pubblica ->
disponibilita -> prenota -> messaggio, poi cancella_attivita_host -> tutto rimosso da OGNI
archivio + verifica residui 0. Endpoint admin + idempotenza."""
import datetime
import json
import shutil
import tempfile
import unittest
from unittest import mock

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase156_erasure import cancella_attivita_host

SEG = b"e" * 32
HK = {"X-Host-Key": "hk"}
AK = {"X-Admin-Key": "ak"}

# ⛔ DATE CALCOLATE DA OGGI, MAI CABLATE — e questo commento e' una cicatrice, non prudenza.
# Il 2026-08-13 alle 00:03 questo test e' diventato ROSSO DA SOLO, senza che nessuno avesse
# toccato una riga: la suite di poche ore prima era verde. Aveva `check_out 2026-08-12`, e a
# mezzanotte quella prenotazione ha smesso di essere FUTURA -- quindi non era piu' un obbligo
# pendente e `prenotazioni_attive` e' sparito dagli obblighi.
# E' il modo di rompersi 7 della lista, «il tempo che passa», ed e' peggio di un test mancante:
# un test che scade manda a cercare per mezz'ora un difetto che non esiste, e insegna a
# rilanciare la suite «che tanto poi passa» -- che e' come si nasconde un difetto vero.
# 💡 La regola: se un test ha bisogno di una prenotazione NEL FUTURO, si scrive «nel futuro»,
# non una data che un giorno sara' passata. L'intenzione non scade; una cifra sul calendario si'.
_OGGI = datetime.date.today()
DISPO_DA = (_OGGI - datetime.timedelta(days=1)).isoformat()
DISPO_A = (_OGGI + datetime.timedelta(days=40)).isoformat()
CHECK_IN = (_OGGI + datetime.timedelta(days=3)).isoformat()
CHECK_OUT = (_OGGI + datetime.timedelta(days=5)).isoformat()


class TestErasure(unittest.TestCase):
    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db",
            db_messaggi=f"{d}/m.db", file_referral=f"{d}/ref.json", commissione_bps=1500))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@x.it", "password": "passw0rd!", "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True})
        self.hid = c["host_id"]
        self.g("POST", "/api/host/pubblica", {
            "host_id": self.hid, "slug": "casa", "titolo": "Casa", "citta": "Roma",
            "paese": "IT", "cin": "IT012034B4ABC1DEFG",
            "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
            "servizi": [], "immagini": ["https://x/y.jpg"]}, HK)
        self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "casa", "da": DISPO_DA, "a": DISPO_A,
            "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)
        _, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": CHECK_IN, "check_out": CHECK_OUT,
            "party": 1})
        self.g("POST", "/api/concierge/book",
                {"quote_token": q["quote_token"], "email": "o@x.it"})
        self.sis.messaggistica.invia("P1", self.hid, "o@x.it", self.hid, "ciao")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, body=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {},
                               json.dumps(body) if body is not None else None, h or {})

    def test_dati_presenti_prima(self):
        self.assertEqual(self.sis.catalogo.conta_alloggi_host(self.hid), 1)
        self.assertTrue(self.sis.registro_host.esiste_host(self.hid))
        self.assertGreaterEqual(self.sis.inventario.conta_alloggio("casa"), 1)
        self.assertEqual(self.sis.messaggistica.conta_messaggi_host(self.hid), 1)

    def test_host_con_prenotazione_e_RIFIUTATO_senza_forza(self):
        """Dal 2026-07-22: questo host ha una prenotazione FUTURA (un ospite che ha
        pagato). Cancellarlo lo lascerebbe senza stanza -> la cancellazione DEVE
        rifiutare, a meno di forzarla. E' la riparazione (a) dell'audit integrita'."""
        rep = cancella_attivita_host(self.sis, self.hid)
        self.assertFalse(rep.get("ok"))
        self.assertEqual(rep.get("errore"), "obblighi_pendenti")
        self.assertIn("prenotazioni_attive", rep.get("obblighi", {}))
        # e NON ha cancellato nulla: l'host e i dati ci sono ancora
        self.assertTrue(self.sis.registro_host.esiste_host(self.hid))

    def test_cancella_ovunque_e_verifica(self):
        # il meccanismo di WIPE: con forza=True (obbligo legale inderogabile) deve
        # comunque togliere tutto da ogni archivio e verificare 0 residui.
        rep = cancella_attivita_host(self.sis, self.hid, forza=True)
        self.assertTrue(rep["ok"])                         # 0 residui ovunque
        self.assertIn("forzato_nonostante", rep)           # tracciato cosa c'era
        self.assertGreaterEqual(rep["cancellati"]["alloggi"], 1)
        self.assertEqual(rep["cancellati"]["host"], 1)
        self.assertTrue(all(v == 0 for v in rep["residui"].values()))
        # davvero sparito da ogni archivio:
        self.assertIsNone(self.sis.catalogo.dettaglio("casa"))
        self.assertFalse(self.sis.registro_host.esiste_host(self.hid))
        self.assertEqual(self.sis.inventario.conta_alloggio("casa"), 0)
        self.assertEqual(self.sis.messaggistica.conta_messaggi_host(self.hid), 0)

    def test_endpoint_admin(self):
        # senza forza: rifiutato (obblighi) -> 409
        s, c = self.g("POST", "/api/admin/cancella_attivita", {"host_id": self.hid}, AK)
        self.assertEqual(s, 409)
        self.assertEqual(c.get("errore"), "obblighi_pendenti")
        # con forza: eseguito -> 200
        s, c = self.g("POST", "/api/admin/cancella_attivita",
                      {"host_id": self.hid, "forza": True}, AK)
        self.assertEqual(s, 200)
        self.assertTrue(c["ok"])
        # senza chiave admin -> 401
        self.assertEqual(self.g("POST", "/api/admin/cancella_attivita",
                                {"host_id": self.hid}, {})[0], 401)

    def test_idempotente(self):
        # il WIPE e' idempotente: eseguito due volte (forzato, perche' restano obblighi
        # finanziari che di proposito NON si cancellano) lascia 0 residui negli archivi
        # che gestisce. NB: il payout/escrow di una prenotazione forzata resta — va
        # saldato a mano, ed e' giusto che `obblighi_pendenti` continui a segnalarlo.
        cancella_attivita_host(self.sis, self.hid, forza=True)
        rep2 = cancella_attivita_host(self.sis, self.hid, forza=True)
        self.assertTrue(rep2["ok"])
        self.assertTrue(all(v == 0 for v in rep2["residui"].values()))


class _Archivio:
    """Un archivio finto che espone SOLO i metodi che gli si danno.

    Serve a costruire un sistema PARZIALE: e' l'unico modo di provare la resilienza che
    `fase156` dichiara di avere («opera solo sugli store presenti che espongono i metodi»),
    perche' col sistema vero sono sempre tutti presenti.
    """

    def __init__(self, **metodi):
        for nome, f in metodi.items():
            setattr(self, nome, f)


class _Sistema:
    """Un sistema con SOLO gli archivi che gli si passano: gli altri non esistono proprio."""

    def __init__(self, **archivi):
        for nome, a in archivi.items():
            setattr(self, nome, a)


class TestErasureConArchiviMANCANTI(unittest.TestCase):
    """⛔ LO SCENARIO CHE NON ERA MAI STATO PROVATO — e valeva 33 mutanti su 42.

    La mutazione (2026-08-01, tutti e 42 i punti del modulo) ha ucciso **9** guasti su 42:
    il 79% del modulo del **diritto all'oblio** non era protetto. Ma non erano 33 difetti
    diversi: era **UNO scenario mancante**.

    Tutto `fase156` e' costruito su `if archivio is not None **and** hasattr(archivio, "m")`.
    Le prove esistenti usano solo il sistema VERO, dove entrambe le condizioni sono sempre
    vere: cambiare quell'`and` in `or` non si vede da nessuna parte. La resilienza agli
    archivi mancanti -- la proprieta' scritta nel commento in cima al file -- non era mai
    stata messa alla prova.

    Non e' un'ipotesi di laboratorio: gli archivi mancano davvero quando un modulo nuovo non
    e' ancora cablato, quando un archivio non si apre, o su un'istanza ridotta (i motori
    verticali). E il modulo esiste proprio per NON dichiarare un successo che non c'e'
    stato: se sbaglia, una persona crede di essere sparita e noi teniamo i suoi dati.
    """

    def test_se_NESSUN_archivio_si_puo_verificare_la_cancellazione_NON_e_riuscita(self):
        """⛔ LA PROMESSA CENTRALE DEL MODULO, ROVESCIABILE CON UNA PAROLA.

            rep["ok"] = all(v == 0 for v in residui.values()) if residui else False

        Con `False` -> `True`, un sistema in cui **non si e' potuto controllare niente**
        dichiara la cancellazione **riuscita**. E' esattamente il «falso cancellato» che il
        modulo e' stato scritto per impedire: nessun archivio interrogato, zero prove, e
        una persona convinta di essere stata dimenticata mentre i suoi dati sono ancora li'.
        Con `forza=True` perche' senza archivi gli obblighi sono tutti incerti (giustamente)
        e la cancellazione verrebbe rifiutata prima di arrivare alla verifica.
        """
        from fase156_erasure import cancella_attivita_host
        rep = cancella_attivita_host(_Sistema(), "h1", forza=True)
        self.assertEqual({}, rep["residui"], "senza archivi non si verifica nulla")
        self.assertEqual([], rep["verificato_archivi"])
        self.assertFalse(rep["ok"],
                         "ha dichiarato RIUSCITA una cancellazione in cui non ha verificato "
                         "un solo archivio: e' il falso 'cancellato' che questo modulo esiste "
                         "per impedire. rep=%r" % (rep,))

    def test_un_controllo_IMPOSSIBILE_diventa_dubbio_e_BLOCCA_la_cancellazione(self):
        """Un archivio che non c'e' non e' «tutto pulito»: e' «non lo so». Il modulo lo
        scrive in `_incerti`, e la presenza di dubbi basta a RIFIUTARE la cancellazione --
        altrimenti si cancellerebbe sopra dei soldi solo perche' l'archivio che li custodisce
        non rispondeva.

        Si pretende l'elenco ESATTO dei dubbi: con `or` al posto di `and` alcuni rami entrano
        lo stesso e il dubbio **non viene registrato**, cioe' sparisce senza che nessuno lo
        veda. E si pretende **nessun allarme nel registro**: un archivio assente e' una
        condizione nota, non un guasto; segnalarlo come errore riempirebbe i log di falsi
        allarmi, che e' il modo migliore per farli ignorare.
        """
        import logging
        from fase156_erasure import cancella_attivita_host, obblighi_pendenti
        with self.assertRaises(AssertionError):        # nessun allarme a sistema vuoto
            with self.assertLogs("fase156_erasure", level="WARNING"):
                motivi = obblighi_pendenti(_Sistema(), "h1")
        self.assertEqual(["escrow", "in_sospeso", "payout", "prenotazioni"],
                         motivi.get("_incerti"),
                         "l'elenco dei controlli NON eseguiti e' incompleto: un dubbio "
                         "sparito e' un rischio che nessuno vedra' piu'. motivi=%r" % (motivi,))
        rep = cancella_attivita_host(_Sistema(), "h1")
        self.assertEqual("obblighi_pendenti", rep.get("errore"),
                         "ha cancellato pur non avendo potuto controllare NIENTE: rep=%r"
                         % (rep,))
        self.assertFalse(rep["ok"])

    def test_ogni_obbligo_VERO_viene_visto_uno_per_uno(self):
        """I quattro pericoli, ognuno acceso da solo: se anche uno solo smettesse di essere
        visto, si cancellerebbe un host con dei soldi o una persona in ballo. Provati uno
        alla volta, cosi' un rosso dice QUALE si e' rotto (un test che li accende tutti
        insieme direbbe solo «qualcosa non va»)."""
        from fase156_erasure import obblighi_pendenti
        cat = _Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}])
        casi = (
            ("prenotazioni_attive", dict(inventario=_Archivio(
                elenco_prenotazioni=lambda alloggio_id=None, limit=None: [
                    {"rimborsato": False, "check_out": "2099-01-01"}]))),
            ("payout_dovuto", dict(payout=_Archivio(
                riepilogo=lambda h: {"EUR": {"maturato": 5000}}))),
            ("escrow_aperto", dict(garanzia=_Archivio(aperte_per_alloggio=lambda s: 2))),
            ("in_sospeso", dict(pagamenti_pendenti=_Archivio(
                da_approvare=lambda h, limit=None: [{"x": 1}, {"y": 2}]))),
        )
        for atteso, archivi in casi:
            motivi = obblighi_pendenti(_Sistema(catalogo=cat, **archivi), "h1")
            self.assertIn(atteso, motivi,
                          "obbligo non visto: %s (motivi=%r). Un host con questo in ballo "
                          "verrebbe cancellato." % (atteso, motivi))

    def test_su_un_sistema_PARZIALE_non_esplode_e_dichiara_SOLO_cio_che_ha_verificato(self):
        """Regola 15 della ricerca: *ogni controllo dichiari quanti posti ispeziona*. Qui il
        rapporto deve elencare **solo** gli archivi davvero interrogati -- ne' meno (si
        perderebbe la traccia di cosa e' stato pulito) ne' di piu' (dichiarerebbe verifiche
        mai fatte). E con un archivio che ha ancora dati, `ok` deve essere **falso**.
        """
        from fase156_erasure import cancella_attivita_host
        rimasti = {"n": 3}
        cat = _Archivio(alloggi_host=lambda h, limit=None: [],
                        cancella_alloggi_host=lambda h: 0,
                        conta_alloggi_host=lambda h: 0)
        msg = _Archivio(cancella_messaggi_host=lambda h: 1,
                        conta_messaggi_host=lambda h: rimasti["n"])
        sis = _Sistema(catalogo=cat, messaggistica=msg)     # inventario/registro/viral ASSENTI
        rep = cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual(["alloggi", "messaggi"], sorted(rep["verificato_archivi"]),
                         "il rapporto dichiara archivi diversi da quelli davvero "
                         "interrogati: %r" % (rep,))
        self.assertEqual(3, rep["residui"]["messaggi"])
        self.assertFalse(rep["ok"],
                         "sono rimasti 3 messaggi e la cancellazione si dichiara riuscita: "
                         "%r" % (rep,))
        # ...e il verso opposto: quando i residui sono davvero zero, `ok` deve essere vero.
        # Senza questa meta', un `ok` sempre falso passerebbe per prudente.
        rimasti["n"] = 0
        self.assertTrue(cancella_attivita_host(sis, "h1", forza=True)["ok"])


class TestErasureConArchiviINCOMPLETI(unittest.TestCase):
    """⛔ L'ARCHIVIO C'E' MA NON SA FARE QUELLA COSA — lo scenario che mancava davvero.

    Prima diagnosi mia, SBAGLIATA e corretta qui: pensavo bastasse un sistema con archivi
    ASSENTI. Non basta, e la mutazione lo ha dimostrato: su `X is not None and hasattr(X, "m")`
    le due versioni (`and` / `or`) danno lo stesso risultato quando X manca del tutto, perche'
    `hasattr(None, "m")` e' comunque falso. Differiscono in UN caso solo: **l'archivio esiste
    ma non espone quel metodo**.

    Ed e' proprio la situazione che il modulo dichiara di reggere: *«opera solo sugli store
    presenti che espongono i metodi -> aggiungere un nuovo store in futuro non richiede
    toccare questo file»*. Succede davvero quando un archivio e' di una versione precedente,
    o quando un modulo nuovo e' cablato a meta'.
    """

    def _vuoti(self, *nomi):
        return _Sistema(**{n: _Archivio() for n in nomi})

    def test_archivi_SENZA_METODI_non_fanno_esplodere_e_restano_DICHIARATI_come_dubbi(self):
        """Con `or` al posto di `and`, il codice chiama un metodo che non c'e': o esplode e
        porta giu' la cancellazione, o -- peggio -- l'errore viene ingoiato e il controllo
        risulta **fatto** senza essere avvenuto. Qui si pretende la terza via, quella scritta
        nel modulo: saltarlo e **segnarlo come dubbio**."""
        from fase156_erasure import cancella_attivita_host, obblighi_pendenti
        sis = self._vuoti("inventario", "payout", "pagamenti_pendenti",
                          "garanzia", "registro_host", "messaggistica", "viral")
        # il catalogo risponde (elenco vuoto): serve a isolare la proprieta' qui sotto.
        # NB misurato: `_slug_host` NON controlla `hasattr` come fanno tutti gli altri punti,
        # quindi un catalogo privo di `alloggi_host` finisce fra i GUASTI invece che fra gli
        # ASSENTI, e grida. E' un'incoerenza del modulo, segnalata al fondatore: si ripara in
        # produzione (una riga), non piegando la prova.
        sis.catalogo = _Archivio(alloggi_host=lambda h, limit=None: [])
        # ⛔ E NEMMENO UN ALLARME: un archivio che non espone quel metodo e' una condizione
        # NOTA (il modulo e' scritto apposta per reggerla), non un guasto. Segnalarla come
        # errore riempirebbe il registro di falsi allarmi -- e un registro che grida sempre
        # e' un registro che nessuno legge. Senza questa meta', il codice puo' arrivare allo
        # stesso elenco di dubbi passando per un'eccezione ingoiata, e non si vedrebbe.
        with self.assertRaises(AssertionError):
            with self.assertLogs("fase156_erasure", level="WARNING"):
                obblighi_pendenti(sis, "h1")
        motivi = obblighi_pendenti(sis, "h1")
        self.assertEqual(["escrow", "in_sospeso", "payout", "prenotazioni"],
                         motivi.get("_incerti"),
                         "un archivio che non sa rispondere e' sparito dall'elenco dei "
                         "dubbi: motivi=%r" % (motivi,))
        rep = cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual({}, rep["cancellati"],
                         "ha dichiarato cancellazioni su archivi che non sanno cancellare: "
                         "%r" % (rep["cancellati"],))
        self.assertEqual({}, rep["residui"], "residui inventati: %r" % (rep["residui"],))
        self.assertEqual([], rep["verificato_archivi"],
                         "ha dichiarato verifiche mai avvenute: %r" % (rep,))
        self.assertNotIn("impronte_depositate", rep,
                         "ha dichiarato di aver depositato le impronte anti-riciclo su un "
                         "archivio che non sa farlo: %r" % (rep,))
        self.assertFalse(rep["ok"])

    def test_case_ILLEGGIBILI_non_sono_ZERO_case(self):
        """Variante della voce 345 (26/12): col catalogo che non si legge l'host risultava senza
        case, quindi senza ospiti in arrivo e senza garanzie: si cancellava con dentro i soldi."""
        import sqlite3
        from fase156_erasure import obblighi_pendenti

        def rotto(_h, limit=None):
            raise sqlite3.OperationalError("database is locked")
        tolti = []
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=rotto,
                               cancella_alloggi_host=lambda h: tolti.append("catalogo") or 1),
            registro_host=_Archivio(cancella_host=lambda h: tolti.append("registro") or True))
        self.assertIn("alloggi", obblighi_pendenti(sis, "h1").get("_incerti"))
        self.assertEqual("obblighi_pendenti", cancella_attivita_host(sis, "h1").get("errore"))
        with mock.patch("fase156_erasure.logger.critical") as forzata:
            with self.assertRaises(sqlite3.OperationalError):   # la rotta: 503, si ripreme
                cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual([], tolti, "cancellato qualcosa senza sapere quali sono le sue case")
        self.assertFalse(forzata.called, "il registro dice «cancellato per forza» e non e' vero")

    def test_un_ospite_che_parte_OGGI_e_ancora_dentro_casa(self):
        """`check_out >= oggi` diventa `> oggi`: un ospite che lascia la casa **oggi** smette
        di contare come prenotazione attiva, e l'host puo' essere cancellato mentre quella
        persona e' ancora dentro, con la prenotazione che sparisce da sotto. Un giorno di
        differenza, una persona in mezzo a una strada."""
        import datetime
        from fase156_erasure import obblighi_pendenti
        oggi = datetime.date.today().isoformat()
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}]),
            inventario=_Archivio(elenco_prenotazioni=lambda alloggio_id=None, limit=None: [
                {"rimborsato": False, "check_out": oggi}]))
        self.assertEqual(1, obblighi_pendenti(sis, "h1").get("prenotazioni_attive"),
                         "chi parte OGGI non e' stato contato fra le prenotazioni attive")

    def test_una_prenotazione_RIMBORSATA_e_VECCHIA_non_blocca_per_sempre(self):
        """Il verso opposto: `not rimborsato and check_out >= oggi` con un `or` conta come
        attiva anche una prenotazione **rimborsata** o **finita da un pezzo**. L'host non
        riuscirebbe MAI a farsi cancellare -- un diritto GDPR negato da un errore di logica,
        senza che nessuno capisca perche'."""
        from fase156_erasure import obblighi_pendenti
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}]),
            inventario=_Archivio(elenco_prenotazioni=lambda alloggio_id=None, limit=None: [
                {"rimborsato": True, "check_out": "2099-01-01"},      # rimborsata (futura)
                {"rimborsato": False, "check_out": "2000-01-01"}]))   # finita nel 2000
        motivi = obblighi_pendenti(sis, "h1")
        self.assertNotIn("prenotazioni_attive", motivi,
                         "una prenotazione rimborsata o vecchia blocca la cancellazione per "
                         "sempre: %r" % (motivi,))

    def test_un_payout_a_ZERO_non_e_un_payout_dovuto(self):
        """`if tot > 0` diventa `>= 0`: una valuta con **zero** da bonificare finisce fra i
        motivi, e l'host resta bloccato per un debito che non esiste."""
        from fase156_erasure import obblighi_pendenti
        sis = _Sistema(payout=_Archivio(
            riepilogo=lambda h: {"EUR": {"maturato": 0, "in_transito": 0}}))
        motivi = obblighi_pendenti(sis, "h1")
        self.assertNotIn("payout_dovuto", motivi,
                         "zero euro da bonificare vengono contati come debito: %r" % (motivi,))
        # e il verso opposto, senno' basterebbe non guardare mai
        sis2 = _Sistema(payout=_Archivio(riepilogo=lambda h: {"EUR": {"maturato": 1}}))
        self.assertEqual({"EUR": 1}, obblighi_pendenti(sis2, "h1").get("payout_dovuto"))

    def test_un_host_id_VUOTO_viene_rifiutato_prima_di_toccare_qualunque_cosa(self):
        """`not (isinstance(host_id, str) and host_id)` con un `or`: la stringa vuota passa
        il controllo (e' pur sempre una stringa) e la cancellazione **parte** con un
        identificativo vuoto -- cioe' va a colpire chissa' cosa, in ogni archivio."""
        from fase156_erasure import cancella_attivita_host
        toccato = {"n": 0}

        def _conta(*a, **k):
            toccato["n"] += 1
            return 0

        sis = _Sistema(catalogo=_Archivio(alloggi_host=_conta, cancella_alloggi_host=_conta,
                                          conta_alloggi_host=_conta))
        for storto in ("", None, 0, [], {}):
            rep = cancella_attivita_host(sis, storto, forza=True)
            self.assertEqual("host_id_non_valido", rep.get("errore"),
                             "identificativo storto accettato: %r -> %r" % (storto, rep))
        self.assertEqual(0, toccato["n"],
                         "con un identificativo storto ha comunque toccato gli archivi "
                         "%d volte" % toccato["n"])

    def test_un_archivio_che_risponde_VERO_invece_di_un_numero_vale_ZERO(self):
        """`_safe` deve accettare solo interi veri: `isinstance(n, int) and not isinstance(n,
        bool)`. Con un `or`, un archivio che risponde `True` -- e in Python `True` e' 1 --
        farebbe scrivere nel rapporto «1 elemento cancellato» dal nulla. Il rapporto della
        cancellazione e' una prova legale: non puo' contare cose che non esistono."""
        from fase156_erasure import cancella_attivita_host
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [],
                               cancella_alloggi_host=lambda h: True,   # non e' un numero
                               conta_alloggi_host=lambda h: 0))
        rep = cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual(0, rep["cancellati"]["alloggi"],
                         "un 'True' e' stato contato come un elemento cancellato: %r"
                         % (rep["cancellati"],))

    def test_gli_slug_si_leggono_solo_da_voci_VERE(self):
        """`isinstance(a, dict) and a.get("slug")` con un `or`: una voce che non e' un
        dizionario fa esplodere la lettura, e l'eccezione viene ingoiata dal `try` esterno ->
        **l'elenco degli alloggi torna vuoto**. Da li' in poi la cancellazione crede che
        l'host non abbia case: inventario, escrow e prenotazioni non vengono nemmeno
        guardati. Un dato sporco in un archivio spegne mezza cancellazione, in silenzio."""
        from fase156_erasure import obblighi_pendenti
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [
                "non-un-dizionario", {"slug": "casa"}, {"altro": 1}, None]),
            garanzia=_Archivio(aperte_per_alloggio=lambda s: 1 if s == "casa" else 0))
        self.assertEqual(1, obblighi_pendenti(sis, "h1").get("escrow_aperto"),
                         "una voce sporca nel catalogo ha fatto perdere gli alloggi dell'host, "
                         "e con essi l'escrow ancora aperto")

    def test_una_forzatura_su_host_PULITO_non_grida_al_lupo(self):
        """`if obblighi and forza:` con un `or`: basta `forza=True` perche' il modulo scriva
        un **CRITICAL** «ERASURE FORZATA su host con obblighi» anche quando di obblighi non
        ce n'e' nessuno, e infili nel rapporto un `forzato_nonostante` vuoto.

        Il livello CRITICAL e' quello che sveglia la gente di notte e finisce nelle email del
        guardiano: se grida a vuoto, si smette di guardarlo -- e il giorno che grida per una
        forzatura VERA (un host con soldi in ballo cancellato per obbligo legale) nessuno
        alzera' la testa. Un falso allarme e' un difetto, non un fastidio.
        """
        import logging
        from fase156_erasure import cancella_attivita_host
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [],
                               cancella_alloggi_host=lambda h: 0,
                               conta_alloggi_host=lambda h: 0),
            inventario=_Archivio(elenco_prenotazioni=lambda alloggio_id=None, limit=None: []),
            payout=_Archivio(riepilogo=lambda h: {}),
            garanzia=_Archivio(aperte_per_alloggio=lambda s: 0),
            pagamenti_pendenti=_Archivio(da_approvare=lambda h, limit=None: []))
        with self.assertRaises(AssertionError):        # nessun CRITICAL su un host pulito
            with self.assertLogs("fase156_erasure", level="CRITICAL"):
                rep = cancella_attivita_host(sis, "h1", forza=True)
        rep = cancella_attivita_host(sis, "h1", forza=True)
        self.assertNotIn("forzato_nonostante", rep,
                         "ha registrato una forzatura «nonostante gli obblighi» su un host "
                         "che non ne aveva: %r" % (rep,))
        self.assertTrue(rep["ok"])

    def test_un_CIN_vuoto_non_finisce_fra_le_impronte(self):
        """`if isinstance(d, dict) and d.get("cin")` con un `or`: un annuncio con il CIN
        **vuoto** («e' pur sempre un dizionario») passa il controllo e deposita una impronta
        di stringa vuota.

        Le impronte anti-riciclo servono a impedire che un host si cancelli e si ri-registri
        per riprendersi i 90 giorni a commissione zero. Un'impronta vuota e' **la stessa per
        tutti**: da quel momento chiunque risulterebbe «gia' visto», e a host onesti verrebbe
        negata la promozione che gli spetta. E' il difetto gemello di quello trovato il
        2026-07-31 sull'anti-riciclo, dalla parte opposta.
        """
        from fase156_erasure import cancella_attivita_host
        visto = {}
        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}],
                               dettaglio=lambda s: {"cin": ""},      # CIN vuoto
                               cancella_alloggi_host=lambda h: 1,
                               conta_alloggi_host=lambda h: 0),
            registro_host=_Archivio(
                deposita_impronte=lambda h, extra=None: visto.setdefault("extra", extra) and 1,
                cancella_host=lambda h: 1, esiste_host=lambda h: False))
        cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual([], visto.get("extra"),
                         "un CIN vuoto e' stato depositato come impronta: %r -- da quel "
                         "momento vale per chiunque" % (visto.get("extra"),))

    def test_un_CIN_NON_LETTO_viene_DETTO_invece_di_sparire(self):
        """⛔ CORREZIONE DI PRODUZIONE (2026-08-01, autorizzata dal fondatore).

        Qui c'era un `except Exception: pass` **nudo**. Ingoiava tutto, quindi:
          · un CIN non letto spariva senza che nessuno lo sapesse -- e il CIN e' l'impronta
            che impedisce a un host di cancellarsi e ri-registrarsi per riprendersi i 90
            giorni a commissione zero. Il buco restava aperto per sempre, in silenzio;
          · e nessun mutante di quelle righe era uccidibile dall'esterno, perche' qualunque
            cosa andasse storta finiva nello stesso silenzio. Lo strato che nasconde gli
            errori impedisce di provare cio' che ci sta sotto (lezione del 2026-07-31).

        L'isolamento resta -- gli altri alloggi si leggono lo stesso -- cambia solo che il
        fallimento adesso si vede: nel registro **e** nel rapporto.
        """
        import logging
        from fase156_erasure import cancella_attivita_host
        visto = {}

        def _esplode(s):
            raise RuntimeError("catalogo guasto su %s" % s)

        sis = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"},
                                                                   {"slug": "villa"}],
                               dettaglio=_esplode,
                               cancella_alloggi_host=lambda h: 2,
                               conta_alloggi_host=lambda h: 0),
            registro_host=_Archivio(
                # `update`, non `setdefault`: si guarda l'ULTIMA chiamata, senno' la seconda
                # meta' della prova leggerebbe il risultato della prima e non proverebbe niente
                deposita_impronte=lambda h, extra=None: visto.update({"extra": extra}) or 1,
                cancella_host=lambda h: 1, esiste_host=lambda h: False))
        with self.assertLogs("fase156_erasure", level="WARNING") as reg:
            rep = cancella_attivita_host(sis, "h1", forza=True)
        self.assertEqual(["casa", "villa"], rep.get("cin_non_letti"),
                         "un CIN non letto e' sparito dal rapporto: %r" % (rep,))
        self.assertTrue(any(r.exc_info for r in reg.records),
                        "nessuna traccia dell'errore nel registro: %r" % (reg.output,))
        # l'isolamento NON e' stato sacrificato: le impronte si depositano lo stesso
        self.assertEqual([], visto.get("extra"))
        # ...e a catalogo sano il rapporto NON contiene quella chiave (senno' basterebbe
        # scriverla sempre per far passare la meta' di sopra)
        sis.catalogo.dettaglio = lambda s: {"cin": "IT-%s" % s}
        rep2 = cancella_attivita_host(sis, "h1", forza=True)
        self.assertNotIn("cin_non_letti", rep2)
        self.assertEqual(["IT-casa", "IT-villa"], visto["extra"])

        # ⛔ E IL TERZO CASO, quello che distingue davvero: un catalogo che NON ESPONE
        # `dettaglio`. Non e' un guasto -- e' un archivio che quella cosa non la sa fare, e
        # il modulo e' scritto apposta per reggerlo. Deve saltarlo in silenzio, senza
        # inventarsi un fallimento. (Senza questo caso il mutante `and`->`or` di quella riga
        # sopravvive: con un catalogo che ESPLODE le due strade portano allo stesso errore.)
        senza = _Sistema(
            catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}],
                               cancella_alloggi_host=lambda h: 1,
                               conta_alloggi_host=lambda h: 0),
            registro_host=_Archivio(
                deposita_impronte=lambda h, extra=None: visto.update({"extra": extra}) or 1,
                cancella_host=lambda h: 1, esiste_host=lambda h: False))
        # NB: qui NON si puo' pretendere «nessun record», perche' la forzatura emette il suo
        # `critical` (che e' giusto). Si pretende «nessun WARNING»: cioe' nessun GUASTO.
        with self.assertLogs("fase156_erasure", level="WARNING") as reg3log:
            rep3 = cancella_attivita_host(senza, "h1", forza=True)
        self.assertEqual([], [r.getMessage() for r in reg3log.records
                              if r.levelno == logging.WARNING],
                         "un catalogo che non espone `dettaglio` ha prodotto un allarme di "
                         "guasto: non e' rotto, semplicemente quella cosa non la sa fare")
        self.assertNotIn("cin_non_letti", rep3,
                         "un catalogo che non espone `dettaglio` e' stato scambiato per un "
                         "archivio guasto: %r" % (rep3,))
        self.assertEqual([], visto["extra"])

    def test_ogni_guasto_ISOLATO_lascia_la_traccia_dell_errore(self):
        """Le quattro braccia di questo modulo ingoiano i guasti di proposito (un archivio
        rotto non deve fermare gli altri). Proprio per questo la traccia dell'eccezione e'
        l'unica cosa che resta: senza, il registro dice «un passo e' fallito» e nessuno sapra'
        mai quale archivio, ne' perche'. E' la stessa falsa equivalenza corretta lo stesso
        giorno su `fase199`: `exc_info` **e'** osservabile.

        ⚠️ Osservabile FORTE: con `exc_info=False` il campo del record vale `False`, che NON
        e' `None` -- un `assertIsNotNone` passerebbe col guasto dentro.
        """
        from fase156_erasure import cancella_attivita_host, obblighi_pendenti

        def _esplode(*a, **k):
            raise RuntimeError("archivio guasto")

        casi = (
            ("lettura degli alloggi", lambda: obblighi_pendenti(
                _Sistema(catalogo=_Archivio(alloggi_host=_esplode)), "h1")),
            ("payout", lambda: obblighi_pendenti(
                _Sistema(payout=_Archivio(riepilogo=_esplode)), "h1")),
            ("prenotazioni", lambda: obblighi_pendenti(_Sistema(
                catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}]),
                inventario=_Archivio(elenco_prenotazioni=_esplode)), "h1")),
            ("escrow", lambda: obblighi_pendenti(_Sistema(
                catalogo=_Archivio(alloggi_host=lambda h, limit=None: [{"slug": "casa"}]),
                garanzia=_Archivio(aperte_per_alloggio=_esplode)), "h1")),
            ("sospesi", lambda: obblighi_pendenti(
                _Sistema(pagamenti_pendenti=_Archivio(da_approvare=_esplode)), "h1")),
            ("un passo della cancellazione", lambda: cancella_attivita_host(
                _Sistema(catalogo=_Archivio(alloggi_host=lambda h, limit=None: [],
                                            cancella_alloggi_host=_esplode,
                                            conta_alloggi_host=lambda h: 0)),
                "h1", forza=True)),
        )
        import logging
        for nome, azione in casi:
            with self.assertLogs("fase156_erasure", level="WARNING") as reg:
                azione()
            # SOLO i WARNING: il `critical` di «erasure forzata» non e' il resoconto di un
            # guasto ma la registrazione di una decisione presa, e giustamente non porta
            # nessuna traccia da allegare.
            tracce = [r.exc_info for r in reg.records if r.levelno == logging.WARNING]
            self.assertTrue(tracce, "nessun allarme per il guasto su %s" % nome)
            for t in tracce:
                self.assertIsInstance(t, tuple,
                                      "l'allarme su %s non porta la traccia dell'errore "
                                      "(exc_info=%r): resta «qualcosa e' fallito» e basta"
                                      % (nome, t))
                self.assertIsInstance(t[1], BaseException,
                                      "la traccia su %s non contiene l'eccezione: %r"
                                      % (nome, t))


class TestUnHostConPagamentiSTORICIOTTIENELaCancellazione(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    Il difetto piu' grave trovato il 2026-09-12, e non riguarda un dato che resta: riguarda
    una cancellazione che NON AVVIENE. Un host che ha avuto una prenotazione poi rimborsata
    non ha piu' nessun obbligo pendente (`obblighi_pendenti` torna `{}`: niente ospiti in
    arrivo, niente soldi dovuti, niente escrow). Chiede la cancellazione. L'oblio cancella
    tutto cio' che mira — i cinque residui escono tutti a zero — e poi esce `ok=False`,
    perche' nelle tabelle `payout` e `pendenti` restano righe che NESSUNA riga di
    `TRATTENUTI_PER_LEGGE` dichiara. E `fase83_server.py` traduce quel `False` in un
    **409**: la persona si sente rispondere «errore» a un diritto che per legge deve andare
    a buon fine.

    ⛔ Non e' la formula di `ok` a essere sbagliata — un dato che resta senza che nessuno
    sappia perche' NON e' un oblio riuscito, e dire «fatto» sarebbe peggio. A mancare e' la
    dichiarazione: quelle due tabelle sono documenti della transazione commerciale, della
    stessa natura di `libro_giornale`, `note` e `debiti`, che il file gia' dichiara.

    Riprodotto misurando (uscita letterale del banco):
        OBBLIGHI PENDENTI di A prima dell'oblio: {}
        residui                  {"alloggi": 0, "inventario": 0, "messaggi": 0, "host": 0}
        ok                       false
        sporchi_non_dichiarati   {"payout.db": ["payout"], "pendenti.db": ["pendenti"]}
    """

    def setUp(self):
        import dataclasses
        import os
        self.dir = tempfile.mkdtemp()
        campi = {f.name: os.path.join(self.dir, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
            commissione_bps=1500, **campi))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.r.gestisci(
            "POST", "/api/host/registrazione", {},
            json.dumps({"email": "h@storico.it", "password": "passw0rd!",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True}), {})
        self.assertEqual(s, 201, c)
        self.hid = c["host_id"]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_le_righe_di_PAGAMENTO_storiche_non_fanno_fallire_l_oblio(self):
        """Si scrivono le righe che una prenotazione CONCLUSA lascia dietro di se' — un
        payout gia' maturato e un pendente storico — con i metodi veri dei due archivi, e
        poi si chiede la cancellazione. L'host non ha nulla in sospeso."""
        from fase156_erasure import obblighi_pendenti
        rif = "rif-storico-ZZZZ"
        self.assertTrue(
            self.sis.payout.registra_maturato(rif, self.hid, 27000, "EUR"),
            "misura non valida: il payout storico non e' entrato in archivio")
        # ⛔ «pagato», non «maturato»: `_PAYOUT_IN_BALLO` conta maturato e in_transito come
        # soldi ancora dovuti, e allora `obblighi_pendenti` blocca la cancellazione — cosa
        # giusta, ma un altro difetto. Qui il bonifico e' gia' stato fatto: resta solo la
        # RIGA CONTABILE, ed e' quella che deve smettere di far fallire l'oblio.
        # ⛔ E si passa dagli stati VERI: `_TRANSIZIONI` non consente di saltare da
        # «maturato» a «pagato», e fa bene — e' la macchina a stati esplicita che impedisce
        # di costruire a mano uno stato che il prodotto non puo' raggiungere.
        for _stato in ("in_transito", "pagato"):
            self.assertTrue(self.sis.payout.aggiorna_stato(rif, _stato),
                            "misura non valida: il payout non e' passato a «%s»" % _stato)
        self.assertTrue(
            self.sis.pagamenti_pendenti.registra(
                rif, alloggio_id="casa-storico", check_in="2020-01-01",
                check_out="2020-01-03", host_id=self.hid, email="ospite@esempio.test",
                stato="pagato"),
            "misura non valida: il pendente storico non e' entrato in archivio")
        # PREMESSA: l'host dev'essere PULITO, altrimenti il 409 sarebbe giusto e non
        # staremmo misurando questo difetto ma il blocco degli obblighi, che funziona.
        self.assertEqual(obblighi_pendenti(self.sis, self.hid), {},
                         "misura non valida: l'host ha obblighi pendenti, il rifiuto "
                         "sarebbe legittimo e non proverebbe niente")

        rep = cancella_attivita_host(self.sis, self.hid, forza=True)

        self.assertEqual(
            rep.get("sporchi_non_dichiarati") or {}, {},
            "restano archivi sporchi che NESSUNA legge dichiara: %s. `ok` esce False e la "
            "rotta risponde 409 a un host che non ha piu' nulla in sospeso — cioe' il "
            "diritto alla cancellazione non funziona per chi ha avuto una prenotazione"
            % (rep.get("sporchi_non_dichiarati"),))
        self.assertTrue(
            rep.get("ok"),
            "l'oblio esce ok=False su un host pulito: la rotta rispondera' 409. "
            "residui=%r sporchi=%r" % (rep.get("residui"), rep.get("archivi_sporchi")))


class TestUnHostCheHaUsatoIlLINKDIINVITOOTTIENELaCancellazione(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    LA STESSA FAMIGLIA del 409 chiuso con la PR #183, su un archivio che nessuno aveva
    guardato. La #183 ha dichiarato `payout` e `pendenti`; `viral.db` e' rimasto fuori, e
    il difetto e' identico: l'host apre il suo link di invito (la rotta vera e'
    `GET /api/host/referral`, che porta a `fase76_viral_loop.genera_codice`), poi chiede la
    cancellazione, e si sente rispondere **409** — cioe' «errore» a un diritto che per legge
    deve andare a buon fine.

    ⛔ E LA CAUSA E' PEGGIO DEL SINTOMO, perche' e' un passo che FINGE di esserci.
    `fase156_erasure.py:283` si protegge con `hasattr(viral, "cancella_host")`, ma
    `ViralLoopEngine` non espone quel metodo: in tutto il repository `def cancella_host`
    esiste in UN solo posto, `fase88_registro_host.py:636`. Quindi il ramo non e' che
    fallisce: **non scatta mai**, e nessuno se ne accorge perche' `hasattr` lo salta in
    silenzio. Per lo stesso motivo `fase156_erasure.py:324` non aggiunge `referral` ai
    residui — ed e' la ragione per cui `verificato_archivi` sono QUATTRO mentre
    `fase156_erasure.py:337` e `collaudi/esame_oblio.py:5-7` ne dichiarano CINQUE.

    Riprodotto passando dalla rotta vera, nelle due direzioni (uscita letterale del banco):
        A) host SENZA referral:  ok True  · sporchi_non_dichiarati {}                  -> 200
        B) host CON referral:    ok False · sporchi_non_dichiarati
                                   {'viral.db': ['referral_codici']}                   -> 409
        registro: OBLIO INCOMPLETO | host h_e***1c | il dato e' rimasto in 1 archivi che
                  NESSUNA legge dichiara di trattenere (su 24): ['viral.db']
    In produzione l'archivio e' vivo: `data/viral.db` sul VPS contiene 2 codici referral,
    1 evento e 2 crediti (contati senza leggere nessun dato personale).

    ⛔ IL 409 NON E' CHIUSO DA QUESTA CLASSE, ed e' voluto. Il fascicolo `viral.db` (tre
    tabelle nate nella stessa transazione, con dentro DENARO e il dato di un terzo) e'
    una decisione del fondatore, con o senza avvocato — e la riparazione «ovvia»,
    cancellare `referral_codici`, e' dimostrata SBAGLIATA: `referral_eventi.codice`
    conserva lo stesso token, che porta l'host_id in base64, e la scansione di produzione
    cerca solo la sottostringa in chiaro. Il 409 diventerebbe un «fatto» falso. Quindi
    qui si sorvegliano le due cose che valgono QUALUNQUE decisione arrivi: (1) nessun passo
    di `fase156_erasure` finge di esistere dietro un `hasattr` sempre falso (era cosi' il
    2026-09-14: il ramo «referral» non scattava mai, e due file dichiaravano cinque
    residui dove erano quattro); (2) l'oblio non risponde mai «fatto» con il dato ancora
    in `viral.db`, token compresi.
    """

    def setUp(self):
        import dataclasses
        import os
        self.dir = tempfile.mkdtemp()
        campi = {f.name: os.path.join(self.dir, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
            commissione_bps=1500, **campi))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.r.gestisci(
            "POST", "/api/host/registrazione", {},
            json.dumps({"email": "h@invito.it", "password": "passw0rd!",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True}), {})
        self.assertEqual(s, 201, c)
        self.hid = c["host_id"]
        self.token = c.get("token")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _apre_il_suo_link_di_invito(self):
        """Passa dalla ROTTA, non dalla funzione: una prova che chiama la funzione dimostra
        che la funzione va, non che la catena esista."""
        self.assertTrue(self.token, "misura non valida: la registrazione non ha dato token")
        s, c = self.r.gestisci("GET", "/api/host/referral", {}, None,
                               {"X-Host-Token": self.token})
        self.assertEqual(s, 200,
                         "misura non valida: la rotta del link di invito non risponde 200, "
                         "quindi nessuna riga e' stata scritta e il resto non proverebbe "
                         "niente (%s)" % (c,))
        self.assertTrue((c or {}).get("codice"),
                        "misura non valida: la rotta ha risposto 200 senza codice")
        return c

    def _dove_e_rimasto_in_viral_db(self):
        """Un SECONDO metro, scritto qui e diverso da quello di produzione: legge ogni
        tabella di `viral.db` e cerca l'host_id sia in chiaro sia DENTRO i token
        (`<base64>.<firma>`: il payload si decodifica senza nessuna chiave). La scansione
        di produzione cerca solo la sottostringa in chiaro, ed e' proprio il buco che
        questo metro deve vedere."""
        import base64
        import sqlite3
        trovato = []
        con = sqlite3.connect("file:%s?mode=ro" % self.sis.config.db_viral, uri=True)
        try:
            tabelle = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'")]
            for t in tabelle:
                for riga in con.execute('SELECT * FROM "%s"' % t.replace('"', '""')):  # nosec B608  # noqa: S608
                    for v in riga:
                        if not isinstance(v, str):
                            continue
                        if self.hid in v:
                            trovato.append((t, "in chiaro"))
                            break
                        testa = v.split(".")[0]
                        try:
                            dentro = base64.urlsafe_b64decode(testa + "=" * (-len(testa) % 4))
                        except Exception:
                            dentro = b""          # non e' un token: niente da decodificare
                        if self.hid.encode() in dentro:
                            trovato.append((t, "dentro il token"))
                            break
        finally:
            con.close()
        return sorted(set(trovato))

    def _iscrive_un_invitato(self):
        """Un secondo host si iscrive col codice: cosi' il token dell'invitante finisce
        anche in `referral_eventi.codice`, com'e' in produzione (RIPRENDI_QUI.md: 1 evento)."""
        codice = self._apre_il_suo_link_di_invito()["codice"]
        s, c = self.r.gestisci(
            "POST", "/api/host/registrazione", {},
            json.dumps({"email": "b@invitato.it", "password": "passw0rd!",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True, "codice_referral": codice}), {})
        self.assertEqual(s, 201, c)
        self.assertTrue((c.get("referral") or {}).get("ok"),
                        "misura non valida: l'invito non e' stato registrato: %r" % (c,))

    def test_un_host_che_ha_aperto_il_suo_LINK_DI_INVITO_ottiene_la_cancellazione(self):
        """Il 409 vero e proprio (D20: vista ROSSA prima della decisione «autorizzato» sul
        fascicolo `viral.db`). Un host pulito che ha soltanto usato il referral deve
        ottenere la cancellazione: cio' che resta in `viral.db` deve essere DICHIARATO
        con il suo perche', non lasciato a far uscire `ok=False`."""
        from fase156_erasure import obblighi_pendenti
        self._iscrive_un_invitato()
        self.assertEqual(obblighi_pendenti(self.sis, self.hid), {},
                         "misura non valida: l'host ha obblighi pendenti, il rifiuto "
                         "sarebbe legittimo e non proverebbe niente")

        rep = cancella_attivita_host(self.sis, self.hid, forza=True)

        self.assertEqual(
            rep.get("sporchi_non_dichiarati") or {}, {},
            "resta sporco un archivio che NESSUNA legge dichiara: %s. `ok` esce False e la "
            "rotta risponde 409 a un host che ha soltanto usato il suo link di invito"
            % (rep.get("sporchi_non_dichiarati"),))
        self.assertTrue(rep.get("ok"),
                        "l'oblio esce ok=False su un host pulito: la rotta rispondera' 409. "
                        "residui=%r sporchi=%r" % (rep.get("residui"), rep.get("archivi_sporchi")))

    def test_un_host_con_referral_non_riceve_MAI_un_fatto_con_il_dato_ancora_in_viral_db(self):
        """L'invariante che vale QUALUNQUE cosa si decida del fascicolo `viral.db`: o il
        dato della persona esce da tutte le sue tabelle — token compresi — oppure il
        rapporto dice `ok=False` e nomina `viral.db`. Il 409 di oggi e' onesto; un
        «fatto» col dato ancora dentro non lo sarebbe, ed e' esattamente cio' che
        produrrebbe la riparazione «ovvia» (cancellare `referral_codici` e basta:
        `referral_eventi.codice` conserva lo stesso token, e la scansione di produzione
        non lo vede). Vista ROSSA iniettando proprio quella riparazione."""
        codice = self._apre_il_suo_link_di_invito()["codice"]
        # Un secondo host si iscrive col codice: cosi' il token dell'invitante finisce
        # anche in `referral_eventi.codice`, com'e' in produzione (RIPRENDI_QUI.md: 1 evento).
        s, c = self.r.gestisci(
            "POST", "/api/host/registrazione", {},
            json.dumps({"email": "b@invitato.it", "password": "passw0rd!",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True, "codice_referral": codice}), {})
        self.assertEqual(s, 201, c)
        self.assertTrue((c.get("referral") or {}).get("ok"),
                        "misura non valida: l'invito non e' stato registrato: %r" % (c,))
        prima = self._dove_e_rimasto_in_viral_db()
        self.assertIn(("referral_eventi", "dentro il token"), prima,
                      "misura non valida: il token dell'invitante non e' in "
                      "referral_eventi, il buco che questa prova guarda non esiste: %r" % (prima,))

        rep = cancella_attivita_host(self.sis, self.hid, forza=True)

        dopo = self._dove_e_rimasto_in_viral_db()
        if not dopo:
            self.assertTrue(rep.get("ok"),
                            "viral.db e' pulito ma l'oblio esce ok=False: %r"
                            % (rep.get("sporchi_non_dichiarati"),))
            return
        # Il dato e' rimasto: o il rapporto lo DICHIARA tabella per tabella (trattenuto
        # per legge, col suo perche'), oppure dice ok=False e nomina viral.db. Un «fatto»
        # con una tabella che nessuno nomina e' il residuo INVISIBILE — peggio del 409.
        dichiarate = set((rep.get("trattenuti_per_legge") or {}).get("viral.db") or {})
        rimaste = {t for t, _ in dopo}
        if rep.get("ok"):
            self.assertEqual(
                rimaste - dichiarate, set(),
                "l'oblio dice ok=True — alla persona si risponde «fatto» — mentre il suo "
                "identificativo e' ancora in tabelle di viral.db che il rapporto NON dichiara: "
                "%r (rimasto in %r, dichiarate %r). E' il residuo INVISIBILE"
                % (sorted(rimaste - dichiarate), dopo, sorted(dichiarate)))
        else:
            self.assertIn("viral.db", rep.get("archivi_sporchi") or {},
                          "il rapporto non nomina viral.db mentre il dato e' li': %r" % (dopo,))

    def test_nessun_hasattr_di_fase156_punta_a_un_metodo_che_il_sistema_VERO_non_ha(self):
        """La guardia sulla FAMIGLIA, non sull'esemplare. Un `if hasattr(x, "m")` e' un
        passo che si spegne da solo quando `m` non c'e': non fallisce, non scrive niente
        nel rapporto, e nessuno se ne accorge. Qui si legge il SORGENTE di
        `fase156_erasure` con `ast` (non con una regex: una docstring che nomina `hasattr`
        non deve poterla ingannare), si ricostruisce quale componente del sistema e' ogni
        variabile locale (`x = getattr(sistema, "nome", None)`), e per ogni
        `hasattr(x, "metodo")` si pretende che il componente VERO — quello che
        `crea_sistema` costruisce davvero — abbia quel metodo. Un componente spento in
        questo banco non e' giudicabile e viene dichiarato, non contato come buono."""
        import ast
        import inspect
        import fase156_erasure
        albero = ast.parse(inspect.getsource(fase156_erasure))
        componenti = {}
        for n in ast.walk(albero):
            if (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                    and getattr(n.value.func, "id", "") == "getattr"
                    and len(n.value.args) >= 2
                    and isinstance(n.value.args[0], ast.Name)
                    and n.value.args[0].id == "sistema"
                    and isinstance(n.value.args[1], ast.Constant)
                    and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)):
                componenti[n.targets[0].id] = n.value.args[1].value
        controlli = []
        for n in ast.walk(albero):
            if (isinstance(n, ast.Call) and getattr(n.func, "id", "") == "hasattr"
                    and len(n.args) == 2 and isinstance(n.args[0], ast.Name)
                    and isinstance(n.args[1], ast.Constant)
                    and n.args[0].id in componenti):
                controlli.append((componenti[n.args[0].id], n.args[1].value))
        self.assertTrue(controlli, "misura non valida: nessun `hasattr` su un componente "
                                   "del sistema trovato nel sorgente — il metro e' storto")
        morti, non_giudicati = [], []
        for attributo, metodo in controlli:
            oggetto = getattr(self.sis, attributo, None)
            if oggetto is None:
                non_giudicati.append((attributo, metodo))
            elif not hasattr(oggetto, metodo):
                morti.append((attributo, type(oggetto).__name__, metodo))
        self.assertEqual(
            morti, [],
            "questi passi di `fase156_erasure` sono protetti da un `hasattr` che sul "
            "sistema VERO e' sempre falso: non falliscono, NON VENGONO ESEGUITI, e il "
            "rapporto esce senza nominarli. (componente, classe vera, metodo cercato) = %r. "
            "Non giudicabili in questo banco perche' spenti: %r" % (morti, non_giudicati))


class TestIlCancellamiTOGLIEancheIlCALENDARIOesterno(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    L'host collega il calendario della sua casa su Airbnb (`POST /api/host/ical`), che salva
    l'URL in `ical_feed`. Poi chiede la cancellazione dei suoi dati.

    ⛔ La tabella `ical_feed` porta `alloggio_id` e `url`, e NESSUN `host_id` — che e' l'unico
    ago che la scansione degli archivi veri cerca. Quindi l'oblio non solo non cancella quella
    riga: non la VEDE nemmeno per dichiararla sporca, e il rapporto esce `ok=True`. Misurato
    il 2026-09-12 partendo dalla rotta vera: l'indirizzo privato del calendario restava in
    `ical_feed.db` e alla persona si rispondeva «fatto».

    E' la stessa forma del buco che `fase156` dichiarava di aver chiuso — «un archivio nuovo
    viene saltato in silenzio» — chiusa per gli archivi che nominano l'host, rimasta aperta
    per quelli che lo nominano di sbieco, attraverso lo slug del suo alloggio.
    """

    FEED = "https://www.airbnb.it/calendar/ical/SPIA-OBLIO-ICAL-ZZZZ.ics"

    def setUp(self):
        import dataclasses
        import os
        self.dir = tempfile.mkdtemp()
        campi = {f.name: os.path.join(self.dir, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
            commissione_bps=1500, **campi))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@ical.it", "password": "passw0rd!",
                       "accetta_termini": True, "accetta_clausole": True,
                       "accetta_privacy": True})
        self.assertEqual(s, 201, c)
        self.hid, self.tok = c["host_id"], c["token"]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, body=None, h=None):
        return self.r.gestisci(m, p, {},
                               json.dumps(body) if body is not None else None, h or {})

    def _feed_in_archivio(self):
        from fase203_ical_orologio import archivio_di
        return [f for f in (archivio_di(self.sis).elenco() or [])
                if f.get("url") == self.FEED]

    def _collega_calendario(self, slug):
        """⛔ Si salva dall'ARCHIVIO, non dalla rotta `POST /api/host/ical`. La rotta, dopo
        aver salvato, rilegge subito il feed: il test farebbe una chiamata di RETE VERA
        (misurato: `HTTP Error 404` verso airbnb.it, 870 ms) e il suo esito dipenderebbe da
        un servizio di qualcun altro — il modo di rompersi n. 6. Qui il difetto da misurare
        sta nella CANCELLAZIONE, non nel salvataggio: la rotta e' gia' sorvegliata da
        `test_fase203`, e questo e' il banco che costruisce lo stato."""
        from fase203_ical_orologio import archivio_di
        self.assertTrue(archivio_di(self.sis).salva(slug, self.FEED),
                        "misura non valida: il banco non ha salvato il feed")

    def test_l_URL_del_calendario_NON_sopravvive_alla_cancellazione(self):
        s, c = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa-ical", "titolo": "Casa", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 10000, "capacita": 2},
                      {"X-Host-Token": self.tok})
        self.assertIn(s, (200, 201), c)
        self._collega_calendario("casa-ical")
        # PREMESSA (sbaglio S1): se il feed non fosse mai stato salvato, «non c'e' dopo»
        # sarebbe vero per il motivo sbagliato.
        self.assertEqual(len(self._feed_in_archivio()), 1,
                         "misura non valida: il feed non e' mai entrato in archivio")

        rep = cancella_attivita_host(self.sis, self.hid, forza=True)

        self.assertEqual(
            self._feed_in_archivio(), [],
            "dopo il «cancellami» l'indirizzo privato del calendario dell'host e' ancora "
            "in archivio. L'oblio ha dichiarato ok=%r e archivi sporchi=%r: quella riga "
            "non porta l'host_id, quindi non la vede nemmeno per dichiararla"
            % (rep.get("ok"), rep.get("archivi_sporchi")))

    def test_e_se_resta_l_oblio_NON_puo_dichiarare_ok(self):
        """L'altra meta', e vale anche il giorno che la cancellazione fallisse per un altro
        motivo: un dato che sopravvive e un rapporto che dice «fatto» sono la cosa peggiore
        delle due. O sparisce, o l'oblio lo dichiara — mai «ok» con il dato ancora li'."""
        s, _ = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa-ical2", "titolo": "Casa", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 10000, "capacita": 2},
                      {"X-Host-Token": self.tok})
        self.assertIn(s, (200, 201))
        self._collega_calendario("casa-ical2")
        self.assertEqual(len(self._feed_in_archivio()), 1, "misura non valida")
        rep = cancella_attivita_host(self.sis, self.hid, forza=True)
        if self._feed_in_archivio():
            self.assertFalse(rep.get("ok"),
                             "l'URL del calendario e' rimasto E l'oblio dichiara ok=True")


class TestOgniPosizioneLegaleNOMINAUnaTabellaCHEESISTE(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    `TRATTENUTI_PER_LEGGE` dice, TABELLA per TABELLA, perche' un dato resta anche dopo un
    «cancellami». La chiave e' il nome della tabella, e su quel nome si decide tutto:
    `cancella_attivita_host` confronta le tabelle rimaste sporche con questo dizionario, e
    quelle che non combaciano finiscono in `sporchi_non_dichiarati` -> `ok` diventa False e
    la rotta risponde ERRORE a una persona che per legge ha diritto alla cancellazione.

    ⛔ Quindi un nome sbagliato non e' un refuso: e' una posizione legale che non si applica
    a niente, e per di piu' BLOCCA l'oblio invece di permetterlo. Misurato il 2026-09-12
    accendendo il sistema vero (23 archivi, 35 tabelle): due chiavi su quattro nominavano
    tabelle inesistenti -- una diceva `note_credito` mentre la tabella si chiama `note`, e
    l'altra `debiti_host` mentre si chiama `debiti` mentre `debiti_host` e' il nome di un
    METODO di fase177. E' lo sbaglio S2: un nome preso dalla memoria invece che da un `grep`.

    ⛔ E chiude la FAMIGLIA, non i due esemplari: qualunque chiave nuova intestata a una
    tabella che non esiste diventa rossa lo stesso giorno. La guardia NON legge il sorgente
    -- un commento la soddisferebbe (sbaglio S6) -- ma ACCENDE il sistema e chiede a
    `sqlite_master` quali tabelle esistono davvero.
    """

    def _tabelle_vere(self):
        """{nome tabella: archivi in cui compare}, leggendo gli archivi che il sistema crea
        all'accensione. I campi si scoprono dalla configurazione, non da un elenco scritto a
        mano: un archivio nuovo entra nel conto da solo."""
        import dataclasses
        import glob
        import os
        import sqlite3
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        campi = {f.name: os.path.join(d, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        # ⛔ Il programma inviti di fase109 NON e' una tabella: e' un file JSON, e in
        # produzione si chiama come dice `main_casavip.py` (`data/referral.json`). Una
        # posizione legale puo' essere intestata anche a lui, ma SOLO con il nome del file
        # che la configurazione usa davvero: il nome si prende da li', non dalla memoria.
        cfg = ConfigCasaVIP(abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
                            commissione_bps=1500,
                            file_referral=os.path.join(d, "referral.json"), **campi)
        crea_sistema(cfg)
        tabelle = {os.path.basename(cfg.file_referral): {"(file JSON del programma inviti)"}}
        for p in sorted(glob.glob(os.path.join(d, "*.db"))):
            con = sqlite3.connect(p)
            try:
                for (nome,) in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name NOT LIKE 'sqlite_%'"):
                    tabelle.setdefault(nome, set()).add(os.path.basename(p))
            finally:
                con.close()
        return tabelle

    def test_ogni_chiave_e_una_TABELLA_CHE_ESISTE_davvero(self):
        from fase156_erasure import TRATTENUTI_PER_LEGGE
        tabelle = self._tabelle_vere()
        # PREMESSA (sbaglio S1: il vuoto non e' un valore). Se il sistema non avesse creato
        # nessuna tabella, «tutte le chiavi mancano» sarebbe vero per il motivo sbagliato e
        # il rosso non direbbe niente di questo difetto.
        self.assertGreater(len(tabelle), 10,
                           "misura non valida: il sistema non ha creato le tabelle")
        mancanti = sorted(t for t in TRATTENUTI_PER_LEGGE if t not in tabelle)
        self.assertEqual(
            mancanti, [],
            "queste posizioni legali sono intestate a tabelle che NON ESISTONO: %s. Non "
            "trattengono niente, e la tabella vera finisce fra le «non dichiarate»: l'oblio "
            "esce ok=False e la persona si sente rispondere errore a una richiesta che per "
            "legge deve andare a buon fine. Tabelle esistenti: %s"
            % (mancanti, sorted(tabelle)))

    def test_ogni_posizione_legale_porta_il_suo_PERCHE_scritto(self):
        """L'altra meta', e serve perche' l'anello dell'esame dell'oblio che controlla i
        motivi usa `all()`, che su un insieme vuoto e' vero: una chiave giusta con il motivo
        vuoto passerebbe di la' senza che nessuno se ne accorga."""
        from fase156_erasure import TRATTENUTI_PER_LEGGE
        self.assertTrue(TRATTENUTI_PER_LEGGE, "misura non valida: il dizionario e' vuoto")
        for tabella, motivo in sorted(TRATTENUTI_PER_LEGGE.items()):
            self.assertTrue(str(motivo).strip(),
                            "la tabella `%s` e' trattenuta senza dire perche'" % tabella)


class TestIlCancellamiVEDEancheIlProgrammaInvitiSuFILE(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    Esiste un TERZO programma inviti, `fase109_referral_host`, cablato in
    `fase81_bootstrap_casavip.py:515-517` senza nessun interruttore, che scrive
    `data/referral.json` (`main_casavip.py:130`) con l'host_id IN CHIARO: come chiave di
    chi e' stato invitato e come valore `referrer` di chi lo ha invitato, piu' i crediti.
    Non e' un `.db`: la scansione dell'oblio fa `glob("*.db")` e non lo apre MAI. Quindi
    un host che ha invitato qualcuno riceve «fatto» con il suo identificativo ancora li'
    — il residuo invisibile, per ESTENSIONE del file. Misurato il 2026-09-14 dal
    censimento delle 21 tabelle. Qui si pretende che il rapporto lo NOMINI: dichiarato con
    il suo perche', oppure fra gli sporchi non dichiarati — mai in silenzio.
    """

    def setUp(self):
        import dataclasses
        import os
        self.dir = tempfile.mkdtemp()
        campi = {f.name: os.path.join(self.dir, f.name[3:] + ".db")
                 for f in dataclasses.fields(ConfigCasaVIP) if f.name.startswith("db_")}
        self.file_referral = os.path.join(self.dir, "referral.json")
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
            commissione_bps=1500, file_referral=self.file_referral, **campi))
        self.r = crea_router(self.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.r.gestisci(
            "POST", "/api/host/registrazione", {},
            json.dumps({"email": "h@invita.it", "password": "passw0rd!",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True}), {})
        self.assertEqual(s, 201, c)
        self.hid = c["host_id"]
        self.token = c.get("token")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_l_invito_su_file_non_sopravvive_in_SILENZIO_al_cancellami(self):
        import os
        s, c = self.r.gestisci("GET", "/api/host/invito", {}, None,
                               {"X-Host-Token": self.token})
        self.assertEqual(s, 200, "misura non valida: la rotta dell'invito non risponde: %r" % (c,))
        s, c = self.r.gestisci("POST", "/api/host/invito/registra", {},
                               json.dumps({"codice": c["codice"],
                                           "nuovo_host_id": "h_invitato_di_prova"}), {})
        self.assertEqual(s, 201, "misura non valida: l'invito non e' stato registrato: %r" % (c,))
        self.assertTrue(os.path.exists(self.file_referral),
                        "misura non valida: il file del programma inviti non e' stato scritto")
        with open(self.file_referral, encoding="utf-8") as f:
            self.assertIn(self.hid, f.read(),
                          "misura non valida: l'host_id non e' nel file, la prova non direbbe nulla")

        rep = cancella_attivita_host(self.sis, self.hid, forza=True)

        with open(self.file_referral, encoding="utf-8") as f:
            ancora = self.hid in f.read()
        nominato = ("referral.json" in (rep.get("archivi_sporchi") or {})
                    or "referral.json" in (rep.get("trattenuti_per_legge") or {})
                    or "referral.json" in (rep.get("sporchi_non_dichiarati") or {}))
        if ancora:
            self.assertTrue(
                nominato,
                "l'host_id e' ancora in referral.json e il rapporto NON lo nomina (ok=%r): "
                "e' il residuo invisibile per estensione del file — la scansione apre solo "
                "i `.db`. archivi_sporchi=%r" % (rep.get("ok"), rep.get("archivi_sporchi")))
            if rep.get("ok"):
                self.assertIn("referral.json", rep.get("trattenuti_per_legge") or {},
                              "ok=True con il dato ancora nel file e nessuna posizione legale "
                              "che lo dichiari")
        else:
            self.assertTrue(rep.get("ok"), "il file e' pulito ma l'oblio esce ok=False: %r"
                            % (rep.get("sporchi_non_dichiarati"),))


class TestIlCodiceMascheratoNonFabbricaRigheNelRegistro(unittest.TestCase):
    """CodeQL #233 #234 (py/log-injection, aperti su master dal 24/10) e PR #315 (14/11):
    `_mascherato` tiene in chiaro i primi 3 e gli ultimi 2 caratteri dell'host_id, che qui
    arriva dal CORPO della richiesta di cancellazione: un a-capo li' fabbricava una riga."""

    def test_un_a_capo_resta_visibile_e_non_spezza_la_riga(self):
        from fase156_erasure import _mascherato
        for ingresso in ("a\nb_lungo_quanto_basta\nz", "\r\nh_id_abbastanza_lungo\r\n",
                         "h\rx_id_abbastanza_lungo\r"):
            with self.subTest(ingresso=repr(ingresso)):
                uscita = _mascherato(ingresso)
                self.assertNotIn("\n", uscita)
                self.assertNotIn("\r", uscita)
                self.assertIn("***", uscita)
        self.assertEqual(_mascherato("a\nb_lungo_quanto_basta\nz"), "a\\n***nz")

    def test_un_codice_normale_si_maschera_come_prima(self):
        from fase156_erasure import _mascherato
        self.assertEqual(_mascherato("h_9a0ddbaf6209e3e5"), "h_9***e5")
        self.assertEqual(_mascherato("h_1234"), "***")
        self.assertEqual(_mascherato(None), "***")
        self.assertEqual(_mascherato(""), "***")


if __name__ == "__main__":
    unittest.main()
