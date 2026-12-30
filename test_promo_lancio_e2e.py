"""RAMPA DI LANCIO end-to-end (BUG 2026-07-20: la promo 0% non e' MAI stata applicata).

Cosa era rotto (provato con una prenotazione vera, non a lettura):
  `fase81._comm_alloggio` chiedeva il proprietario a `catalogo.dettaglio(slug)["host_id"]`,
  ma il dettaglio PUBBLICO non espone l'host (dato privato, by design) -> `hid` era SEMPRE
  None -> il ramo della rampa non veniva mai eseguito -> si ripiegava sul 10% a regime.
  Quindi: host registrato OGGI, promo ACCESA -> pagava 10% invece di 0%.

Perche' nessuna guardia lo prendeva:
  - `test_promo_lancio` prova la FORMULA da sola (commissione_bps_lancio(0)==0): verde.
  - `test_trasparenza_coerenza` prova la PAGINA trasparenza, che risolve l'host dal TOKEN
    (strada diversa): verde. Risultato: la piattaforma MOSTRAVA 0% e ADDEBITAVA 10%.
  Mancava la prova sul percorso vero: quote -> commissione applicata.

Guardie di questo compartimento (ROSSE sul codice vecchio):
  - MACRO: prenotazione reale a piu' eta' dell'host -> 0% / 8% / 10% agli scaglioni esatti.
  - CONTRADDIZIONE: cio' che la trasparenza MOSTRA == cio' che il preventivo ADDEBITA.
  - CANALE DIRETTO: 5% a qualunque eta' (la rampa non lo tocca).
  - INVARIANTE SOLDI: ospite == host + commissione + tariffa tecnica, a ogni eta'.
  - FAIL-SAFE: promo spenta o proprietario ignoto -> 10% a regime (mai 0% per errore).
"""
import datetime
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import unittest

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256

def _dal_motore(chiave):
    """La tariffa tecnica VERA, letta dai default di `main_casavip.py`.

    Qui c'era `PSP_BPS = 300  # come in produzione`. Il 2026-08-10 la produzione e'
    passata a 5%% + 0,25 EUR e questa riga e' rimasta indietro: il commento diceva il
    falso, ma soprattutto questo E2E continuava a collaudare un listino che non esiste
    piu' -- e proprio nel periodo di PROMO, dove la commissione e' 0%% e la tariffa
    tecnica e' l'UNICA cosa che paga Stripe. Ora la cifra non e' scritta qui.
    """
    import io as _io
    import re as _re
    _qui = os.path.dirname(os.path.abspath(__file__))
    with _io.open(os.path.join(_qui, "main_casavip.py"), encoding="utf-8") as f:
        _src = f.read()
    _m = _re.search(chiave + r'["\']\s*,\s*["\'](\d+)["\']', _src)
    assert _m, "main_casavip.py non dichiara piu' il default %s" % chiave
    return int(_m.group(1))


PSP_BPS = _dal_motore("PAGAMENTO_BPS")        # tariffa tecnica, presa dal motore
PSP_FISSO = _dal_motore("PAGAMENTO_FISSO_CENTS")   # la quota fissa che Stripe prende
PREZZO = 10000         # 100.00 EUR / notte


def _tecnica(importo):
    """Quanto costa la tariffa tecnica su `importo`: percentuale PIU' quota fissa."""
    return (importo * PSP_BPS) // 10000 + PSP_FISSO


def _fake_fetch(url, body, headers):
    import secrets
    return {"url": "https://x/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class BasePromo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def _sistema(self, promo=True, bps=1000, regione="Lombardia"):
        """`regione`: quella aperta dal fondatore ('' = nessuna). Lo zero vale solo li'."""
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        os.environ["UPLOAD_DIR"] = f"{d}/uploads"
        self.db_reg = f"{d}/r.db"
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=self.db_reg,
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db", db_messaggi=f"{d}/m.db",
            db_garanzia=f"{d}/g.db", db_recensioni=f"{d}/rec.db",
            commissione_bps=bps, psp_bps=PSP_BPS, psp_fisso_cents=PSP_FISSO,
            promo_lancio_attiva=promo,
            stripe_secret_key="sk", stripe_webhook_secret="whsec_x",
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/no"))
        r = crea_router(sis, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")
        if regione:
            self.assertTrue(sis.registro_host.apri_regione(regione))
        return sis, r

    def _g(self, r, m, p, b=None, h=None):
        return r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _host_con_alloggio(self, r, email="h@promo.local", slug="casa"):
        s, c = self._g(r, "POST", "/api/host/registrazione",
                       {"email": email, "password": "password1", "accetta_termini": True,
                        "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                        "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        tk = {"X-Host-Token": c["token"]}
        oggi = datetime.date.today()
        s, o = self._g(r, "POST", "/api/host/pubblica",
                       {"slug": slug, "titolo": "Casa promo", "citta": "Roma",
                        "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                        "prezzo_notte_cents": PREZZO, "capacita": 4}, tk)
        self.assertEqual(s, 201, o)
        self._g(r, "POST", "/api/host/disponibilita_range",
                {"alloggio_id": slug, "da": oggi.isoformat(),
                 "a": (oggi + datetime.timedelta(days=20)).isoformat(),
                 "unita_totali": 5, "prezzo_netto_cents": PREZZO}, tk)
        return c["host_id"], tk

    def _invecchia(self, host_id, giorni):
        """Sposta indietro iscrizione e prima casa online: simula un host di N giorni."""
        import time
        quando = int(time.time()) - giorni * 86400 - 60
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("UPDATE host SET creato_ts=? WHERE host_id=?", (quando, str(host_id)))
            # la data sta anche nelle impronte lasciate quando la casa e' andata online
            con.execute("UPDATE host_impronte SET inizio_ts=? WHERE (inizio_ts, regione, posto)="
                        "(SELECT inizio_ts, regione, posto FROM lancio_host WHERE host_id=?)",
                        (quando, str(host_id)))
            con.execute("UPDATE lancio_host SET inizio_ts=? WHERE host_id=?",
                        (quando, str(host_id)))
            con.commit()
        finally:
            con.close()

    def _quote(self, r, fonte="marketplace", slug="casa", giorni_avanti=3):
        oggi = datetime.date.today()
        ci = (oggi + datetime.timedelta(days=giorni_avanti)).isoformat()
        co = (oggi + datetime.timedelta(days=giorni_avanti + 1)).isoformat()
        s, q = self._g(r, "POST", "/api/concierge/quote",
                       {"alloggio_id": slug, "check_in": ci, "check_out": co,
                        "party": 2, "fonte": fonte})
        self.assertEqual(s, 200, q)
        return q


class TestRampaSuPrenotazioneVera(BasePromo):
    """MACRO: la commissione DAVVERO applicata a una prenotazione, per eta' dell'host."""

    def test_scaglioni_esatti_end_to_end(self):
        sis, r = self._sistema(promo=True)
        hid, _tk = self._host_con_alloggio(r)
        attesi = [(0, 0), (1, 0), (45, 0), (89, 0),          # primi 90 giorni -> 0%
                  (90, 800), (200, 800), (364, 800),          # fino a 1 anno -> 8%
                  (365, 1000), (500, 1000), (2000, 1000)]     # oltre -> 10% a regime
        for giorni, bps in attesi:
            self._invecchia(hid, giorni)
            q = self._quote(r)
            atteso_cents = PREZZO * bps // 10000
            self.assertEqual(q["commissione_cents"], atteso_cents,
                             "host di %d giorni: attesa commissione %d bps (%d cent), "
                             "ottenuti %d cent" % (giorni, bps, atteso_cents,
                                                   q["commissione_cents"]))

    def test_promo_giorno_zero_azzera_davvero_la_commissione(self):
        """Il caso che era ROTTO: host di oggi -> 0 di commissione, resta la sola
        tariffa tecnica (ed e' l'unica cosa che paga Stripe in tutta la promo)."""
        sis, r = self._sistema(promo=True)
        hid, _tk = self._host_con_alloggio(r)
        self._invecchia(hid, 0)
        q = self._quote(r)
        self.assertEqual(q["commissione_cents"], 0, "la promo 0% non e' stata applicata!")
        self.assertEqual(q["costo_pagamento_cents"], _tecnica(PREZZO))
        # l'host tiene tutto MENO la sola tariffa tecnica (percentuale + quota fissa)
        self.assertEqual(q["netto_host_cents"], PREZZO - _tecnica(PREZZO))

    def test_invariante_soldi_a_ogni_eta(self):
        """ospite == host + commissione + tariffa tecnica, sempre, a ogni scaglione."""
        sis, r = self._sistema(promo=True)
        hid, _tk = self._host_con_alloggio(r)
        for giorni in (0, 89, 90, 364, 365, 900):
            self._invecchia(hid, giorni)
            for fonte in ("marketplace", "diretto"):
                q = self._quote(r, fonte=fonte)
                self.assertEqual(
                    q["prezzo_guest_cents"],
                    q["netto_host_cents"] + q["commissione_cents"] + q["costo_pagamento_cents"],
                    "identita' rotta a %d giorni sul canale %s" % (giorni, fonte))
                self.assertGreaterEqual(q["netto_host_cents"], 0)
                self.assertGreater(q["costo_pagamento_cents"], 0,
                                   "tariffa tecnica sparita a %d giorni (%s)" % (giorni, fonte))


class TestCanaleDiretto(BasePromo):
    def test_diretto_sempre_5_percento_piu_3(self):
        """Il canale diretto non e' toccato dalla rampa: 5% + 3% = 8% a qualunque eta'."""
        sis, r = self._sistema(promo=True)
        hid, _tk = self._host_con_alloggio(r)
        for giorni in (0, 89, 90, 365, 1000):
            self._invecchia(hid, giorni)
            q = self._quote(r, fonte="diretto")
            self.assertEqual(q["commissione_cents"], PREZZO * 500 // 10000,
                             "diretto a %d giorni: dovrebbe essere 5%%" % giorni)
            self.assertEqual(q["costo_pagamento_cents"], _tecnica(PREZZO))
            # il «5 + 5» del fondatore: commissione diretta 5% + tariffa tecnica 5%
            # (piu' la quota fissa) = 10% tutto compreso, e all'host resta il resto.
            self.assertEqual(q["netto_host_cents"],
                             PREZZO - (PREZZO * 500 // 10000) - _tecnica(PREZZO))


class TestNienteContraddizione(BasePromo):
    """La piattaforma MOSTRAVA 0% e ADDEBITAVA 10%: le due strade devono coincidere."""

    def test_trasparenza_mostrata_uguale_a_quella_addebitata(self):
        sis, r = self._sistema(promo=True)
        hid, tk = self._host_con_alloggio(r)
        for giorni in (0, 45, 90, 365):
            self._invecchia(hid, giorni)
            s, c = r.gestisci("GET", "/api/trasparenza",
                              {"prezzo_cents": str(PREZZO), "ota": "booking"}, None, tk)
            self.assertEqual(s, 200, c)
            mostrata = c["scenario_nostro"]["commissione_cents"]
            addebitata = self._quote(r)["commissione_cents"]
            self.assertEqual(mostrata, addebitata,
                             "a %d giorni la trasparenza mostra %d ma il preventivo addebita "
                             "%d: la piattaforma promette una cosa e ne fa un'altra"
                             % (giorni, mostrata, addebitata))


class TestFailSafe(BasePromo):
    def test_promo_spenta_sempre_regime(self):
        sis, r = self._sistema(promo=False)
        hid, _tk = self._host_con_alloggio(r)
        for giorni in (0, 45, 400):
            self._invecchia(hid, giorni)
            self.assertEqual(self._quote(r)["commissione_cents"], PREZZO * 1000 // 10000,
                             "promo SPENTA: deve restare il 10% a regime")

    def test_commissione_configurata_diversa_rispettata(self):
        """Con promo spenta e COMMISSIONE_BPS=15%, si applica il 15% (nessun 10% fisso)."""
        sis, r = self._sistema(promo=False, bps=1500)
        self._host_con_alloggio(r)
        self.assertEqual(self._quote(r)["commissione_cents"], PREZZO * 1500 // 10000)

    def test_rampa_finisce_sulla_commissione_configurata(self):
        """2° FIX 2026-07-20: la rampa terminava su un 10% FISSO ignorando COMMISSIONE_BPS.
        Con promo ON e config 15%, un host oltre l'anno pagava 10% -> impostazione ignorata
        in silenzio (ricavo perso). Ora la rampa finisce sul regime CONFIGURATO e la fase
        intermedia non lo supera mai (monotonia garantita)."""
        sis, r = self._sistema(promo=True, bps=1500)
        hid, _tk = self._host_con_alloggio(r)
        for giorni, bps in ((0, 0), (89, 0), (90, 800), (364, 800), (365, 1500), (900, 1500)):
            self._invecchia(hid, giorni)
            self.assertEqual(self._quote(r)["commissione_cents"], PREZZO * bps // 10000,
                             "promo+config 15%%: a %d giorni attesi %d bps" % (giorni, bps))
        # regime PIU' BASSO della fase intermedia: la rampa non deve mai superare il regime
        sis2, r2 = self._sistema(promo=True, bps=500)
        hid2, _tk2 = self._host_con_alloggio(r2, email="basso@promo.local", slug="casa2")
        for giorni in (90, 364, 365, 900):
            self._invecchia(hid2, giorni)
            self.assertLessEqual(self._quote(r2, slug="casa2")["commissione_cents"],
                                 PREZZO * 500 // 10000,
                                 "a %d giorni la rampa supera il regime configurato" % giorni)

    def test_host_ignoto_non_regala_lo_zero(self):
        """Se il proprietario non e' risolvibile, si ripiega sul regime: mai 0% per errore."""
        sis, r = self._sistema(promo=True)
        hid, tk = self._host_con_alloggio(r)
        self._invecchia(hid, 0)
        # rimuovo l'host dal registro: l'anzianita' diventa ignota
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("DELETE FROM host WHERE host_id=?", (hid,))
            con.commit()
        finally:
            con.close()
        q = self._quote(r)
        self.assertEqual(q["commissione_cents"], PREZZO * 1000 // 10000,
                         "host ignoto: deve valere il regime 10%, non lo 0% della promo")


class TestIlRipiegoDellaCommissioneNonPuoEssereMUTO(BasePromo):
    """Il ripiego che fa pagare il 10% a chi deve pagare 0% non lascia TRACCIA.

    `fase81._comm_alloggio` avvolge le letture del registro host in un unico
    `try / except Exception: pass` e ripiega sulla commissione di regime.
    Il ripiego in se' e' GIUSTO -- rifiutare una prenotazione perche' un archivio
    ha singhiozzato sarebbe peggio del male. Il difetto e' che e' MUTO:

      `catalogo.host_di_alloggio` (fase57:645) apre il database con `try/finally`
      e NESSUN `except`: un "database is locked" esce dal metodo, arriva al `pass`
      di `fase81:258` e la rampa di lancio sparisce senza che venga scritta
      una sola riga da nessuna parte.

    Chi ci rimette e' l'host nei primi 90 giorni -- esattamente quello a cui la
    campagna di reclutamento promette "0% per tre mesi". Paga il 10% e nessuno
    dei due lo sa.

    Perche' nessuna guardia esistente lo prende: le otto prove di questo file
    coprono gli scaglioni, il canale diretto, la contraddizione con la
    trasparenza e i casi fail-safe -- ma NESSUNA fa inciampare il registro.
    E' D19: un ramo difensivo che nessuno esercita e' indistinguibile da codice
    morto, e il giorno che serve e' il giorno in cui e' troppo tardi per scoprirlo.

    ⚠️ Esiste una SECONDA strada verso lo stesso danno, che merita una guardia
    sua e non e' coperta qui (un difetto per prova): `fase88.lancio_di` cattura da
    sola, e il Guardiano (`fase186._guasti_isolati`) legge dichiaratamente SOLO gli
    ERROR, mai i warning. La sorveglia la prova qui sotto.

    Questa guardia NON pretende che il ripiego smetta di ripiegare: pretende
    che GRIDI, a un livello che il Guardiano legge davvero.
    """

    def test_se_il_registro_inciampa_il_ripiego_deve_GRIDARE(self):
        import logging

        sis, r = self._sistema(promo=True, bps=1000)
        self._host_con_alloggio(r)

        # PREMESSA: senza guasti, un host registrato oggi paga 0%. Se questa cade,
        # il resto della prova non significa niente e va sistemata prima lei.
        sano = self._quote(r)["commissione_cents"]
        self.assertEqual(sano, 0,
                         "premessa rotta: un host registrato oggi deve pagare 0%")

        raccolti = []

        class _Raccogli(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    raccolti.append(record.getMessage())

        def _archivio_rotto(_slug):
            raise sqlite3.OperationalError("database is locked")

        orecchio = _Raccogli()
        logging.getLogger().addHandler(orecchio)
        originale = sis.catalogo.host_di_alloggio
        sis.catalogo.host_di_alloggio = _archivio_rotto
        try:
            rotto = self._quote(r, giorni_avanti=5)["commissione_cents"]
        finally:
            sis.catalogo.host_di_alloggio = originale
            logging.getLogger().removeHandler(orecchio)

        # (a) L'EFFETTO: il danno esiste davvero, non e' teorico.
        self.assertGreater(
            rotto, sano,
            "col registro rotto l'host paga PIU' del dovuto (%d invece di %d centesimi): "
            "e' il danno che questa guardia sorveglia" % (rotto, sano))

        # (b) L'ESITO: e qualcuno deve poterlo sapere. Il Guardiano legge gli ERROR:
        #     un warning, o il silenzio, non arrivano a nessuno.
        pertinenti = [m for m in raccolti
                      if any(p in m.lower() for p in ("commission", "rampa", "scaglione"))]
        self.assertTrue(
            pertinenti,
            "la rampa di lancio e' sparita e l'host ha pagato %d centesimi invece di %d, "
            "ma NESSUN messaggio di livello ERROR lo dice: il ripiego di "
            "`fase81._comm_alloggio` e' muto (`except Exception: pass`) e il Guardiano "
            "(`fase186._guasti_isolati`) legge solo gli ERROR. "
            "Messaggi ERROR raccolti durante il preventivo: %r" % (rotto, sano, raccolti))

    def test_anche_la_SECONDA_strada_deve_arrivare_a_qualcuno(self):
        """L'ALTRA porta verso lo stesso danno, e non passa dal `pass` di fase81.

        `fase88.lancio_di` (prima della voce 322 si chiamava `giorni_da_registrazione`)
        cattura da sola e ripiega su "non si sa" = nessuno sconto di lancio. Quando e'
        nata questa prova scriveva un `logger.warning` -- e `fase186._guasti_isolati`
        dichiara di leggere SOLO gli ERROR, mai i warning (scelta motivata: i warning
        sono ~131 e molti innocui). Risultato: l'host col posto a zero pagava il regime
        pieno e il messaggio finiva dove nessuno lo legge. Un messaggio che nessuno
        legge non e' un messaggio: e' il `pass` di prima, scritto piu' lungo.

        Quel metodo esiste SOLO per la rampa della commissione (lo dice la sua stessa
        descrizione): un suo fallimento e' SEMPRE un fatto di soldi, mai rumore.
        Percio' il livello giusto e' ERROR, ed e' la` una parola sola -- non si insegna
        al Guardiano a leggere i warning, che significherebbe farne gridare 131 e
        allenare tutti a ignorarli (regola ferrea 10: un falso allarme e' un difetto
        quanto un allarme mancato).

        ⚠️ `numero_host` fallisce nello stesso modo e resta un warning A RAGIONE:
        verificato che `commissione_bps_fonte` passa lo stesso valore a `bps_fondatori`
        e `bps_dopo`, quindi l'ordinale NON tocca la commissione. Si alza solo cio'
        che e' giustificato.
        """
        import logging

        sis, r = self._sistema(promo=True, bps=1000)
        self._host_con_alloggio(r)
        sano = self._quote(r)["commissione_cents"]
        self.assertEqual(sano, 0,
                         "premessa rotta: un host registrato oggi deve pagare 0%")

        raccolti = []

        class _Raccogli(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    raccolti.append(record.getMessage())

        class _ConnessioneRotta:
            """Archivio che risponde ma non serve: e' cosi' che si rompe davvero."""
            def execute(self, *_a, **_k):
                raise sqlite3.OperationalError("database is locked")

            def close(self):
                pass

        orecchio = _Raccogli()
        logging.getLogger().addHandler(orecchio)
        originale = sis.registro_host._apri
        sis.registro_host._apri = lambda: _ConnessioneRotta()
        try:
            rotto = self._quote(r, giorni_avanti=7)["commissione_cents"]
        finally:
            sis.registro_host._apri = originale
            logging.getLogger().removeHandler(orecchio)

        # (a) L'EFFETTO: l'anzianita' non si legge -> "host vecchissimo" -> niente rampa.
        self.assertGreater(
            rotto, sano,
            "col registro degli host irraggiungibile l'anzianita' non si legge e la rampa "
            "sparisce: l'host paga %d invece di %d centesimi" % (rotto, sano))

        # (b) L'ESITO: e deve arrivare a chi guarda, cioe' al livello ERROR.
        pertinenti = [m for m in raccolti
                      if any(p in m.lower()
                             for p in ("anzianit", "rampa", "commission", "scaglione"))]
        self.assertTrue(
            pertinenti,
            "l'host ha pagato %d centesimi invece di %d perche' non si e' potuto leggere "
            "da quando ha una casa online, e nessun ERROR lo dice: un `logger.warning` "
            "il Guardiano NON lo legge (`fase186._guasti_isolati` guarda solo gli ERROR). "
            "Messaggi ERROR raccolti durante il preventivo: %r" % (rotto, sano, raccolti))


class TestRiIscrizioneSullaStessaStruttura(BasePromo):
    """IL BUCO DEL CIN — misurato il 2026-08-09 su 120 host (scenario B3).

    Cosa era rotto (provato con prenotazioni vere, non a lettura): l'impronta del CIN
    VIENE depositata alla cancellazione — `fase156` la legge dagli annunci e la passa a
    `deposita_impronte`, e un collaudo lo sorvegliava gia' — ma alla registrazione si
    confrontano SOLO email e telefono (`fase88:334`), cioe' le due cose che chiunque
    cambia in cinque minuti. Chi si cancellava e tornava con contatti nuovi sulla STESSA
    struttura si riprendeva 90 giorni a commissione zero.

    Perche' nessuna guardia lo prendeva: era sorvegliato il DEPOSITO dell'impronta, mai
    il PRELIEVO. Meta' meccanismo provato, meta' no — la stessa forma del guasto del
    2026-07-20.

    L'osservabile e' FORTE di proposito: non la data nel database, ma la COMMISSIONE
    DAVVERO ADDEBITATA su un preventivo. La data e' il meccanismo; la commissione e' il
    danno, ed e' l'unica cosa che l'host vede sul suo bonifico.
    """
    CIN_A = "IT058091C2X5V0ABCD"
    CIN_B = "IT058091C2X5V0WXYZ"
    OTTO_PER_CENTO = PREZZO * 800 // 10000

    def _host_con_cin(self, r, email, slug, cin, telefono):
        s, c = self._g(r, "POST", "/api/host/registrazione",
                       {"email": email, "password": "password1", "telefono": telefono,
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True, "doc_sha256": doc_sha256(),
                        "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        tk = {"X-Host-Token": c["token"]}
        oggi = datetime.date.today()
        s, o = self._g(r, "POST", "/api/host/pubblica",
                       {"slug": slug, "titolo": "Casa", "citta": "Roma", "paese": "IT",
                        "cin": cin, "prezzo_notte_cents": PREZZO, "capacita": 4}, tk)
        self.assertEqual(s, 201, o)
        self._g(r, "POST", "/api/host/disponibilita_range",
                {"alloggio_id": slug, "da": oggi.isoformat(),
                 "a": (oggi + datetime.timedelta(days=20)).isoformat(),
                 "unita_totali": 5, "prezzo_netto_cents": PREZZO}, tk)
        return c["host_id"], tk

    def test_stessa_struttura_contatti_nuovi_NON_ricicla_la_promozione(self):
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lazio")
        hid, _tk = self._host_con_cin(r, "primo@x.it", "casa-a", self.CIN_A, "+39 333 0000001")
        self._invecchia(hid, 200)                        # host di 200 giorni -> 8%
        self.assertEqual(self._quote(r, slug="casa-a")["commissione_cents"],
                         self.OTTO_PER_CENTO,
                         "PREMESSA FALLITA: un host di 200 giorni deve gia' pagare l'8%")

        rep = cancella_attivita_host(sis, hid, forza=True)
        self.assertGreater(rep.get("impronte_depositate", 0), 0,
                           "le impronte non sono state depositate: la prova non vale nulla")

        # torna: email NUOVA, telefono NUOVO, ma la stessa casa (stesso CIN)
        self._host_con_cin(r, "secondo@x.it", "casa-b", self.CIN_A, "+39 333 0000002")
        addebitata = self._quote(r, slug="casa-b")["commissione_cents"]
        self.assertEqual(
            addebitata, self.OTTO_PER_CENTO,
            "PROMOZIONE RICICLATA: sulla stessa struttura (CIN %s) si addebitano %d "
            "centesimi invece di %d. L'impronta del CIN e' in cassaforte ma nessuno la "
            "rilegge, quindi bastano un'email e un telefono nuovi per riprendersi 90 "
            "giorni a commissione zero." % (self.CIN_A, addebitata, self.OTTO_PER_CENTO))

    def test_una_struttura_DIVERSA_conserva_i_suoi_90_giorni(self):
        """Prova di rimozione: guai a riconoscere chi non c'entra — gli ruberemmo la promozione."""
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lazio")
        hid, _tk = self._host_con_cin(r, "tizio@x.it", "casa-a", self.CIN_A, "+39 333 1111111")
        self._invecchia(hid, 200)
        cancella_attivita_host(sis, hid, forza=True)

        # host davvero nuovo, altra casa, altro CIN: la promozione gli SPETTA
        self._host_con_cin(r, "caio@x.it", "casa-c", self.CIN_B, "+39 333 2222222")
        self.assertEqual(self._quote(r, slug="casa-c")["commissione_cents"], 0,
                         "a un host NUOVO, su una struttura MAI vista, abbiamo rubato i "
                         "90 giorni di promozione")


class TestPrimiVentiDellaRegioneAperta(BasePromo):
    """Voce 322 (casella «0% solo ai primi venti»): lo zero e' per i primi venti host della
    regione aperta, contati da quando mettono online la PRIMA casa; gli altri pagano la tariffa
    d'avvio per gli stessi giorni, poi la rampa e' uguale per tutti.

    Si guarda la COMMISSIONE DAVVERO ADDEBITATA su un preventivo, non la data nell'archivio."""

    LOMBARDIA = "IT015146B4ABC1DEF%d"
    LAZIO = "IT058091C2X5V0ABC%d"
    AVVIO = PREZZO * 300 // 10000
    FASE1 = PREZZO * 800 // 10000
    REGIME = PREZZO * 1000 // 10000

    def _iscrivi(self, r, nome):
        s, c = self._g(r, "POST", "/api/host/registrazione",
                       {"email": nome + "@venti.local", "password": "password1",
                        "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                        "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        return c["host_id"], {"X-Host-Token": c["token"]}

    def _pubblica(self, r, tk, slug, cin, **altro):
        oggi = datetime.date.today()
        s, o = self._g(r, "POST", "/api/host/pubblica",
                       dict({"slug": slug, "titolo": "Casa " + slug, "citta": "Milano",
                             "paese": "IT", "cin": cin, "prezzo_notte_cents": PREZZO,
                             "capacita": 4}, **altro), tk)
        self.assertEqual(s, 201, o)
        s, o = self._g(r, "POST", "/api/host/disponibilita_range",
                       {"alloggio_id": slug, "da": oggi.isoformat(),
                        "a": (oggi + datetime.timedelta(days=20)).isoformat(),
                        "unita_totali": 5, "prezzo_netto_cents": PREZZO}, tk)
        self.assertEqual(s, 200, o)

    def _paga(self, r, slug):
        return self._quote(r, slug=slug)["commissione_cents"]

    def _iscritto_da(self, host_id, giorni):
        """Solo la data di ISCRIZIONE: quella della prima casa non si tocca."""
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("UPDATE host SET creato_ts=creato_ts-? WHERE host_id=?",
                        (giorni * 86400, host_id))
            con.commit()
        finally:
            con.close()

    def test_nessuna_regione_aperta_nessuno_zero(self):
        sis, r = self._sistema(regione="")
        _hid, tk = self._iscrivi(r, "a")
        self._pubblica(r, tk, "a", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r, "a"), self.AVVIO,
                         "nessuna regione aperta: lo zero non spetta a nessuno")

    def test_i_giorni_partono_dalla_prima_casa_non_dall_iscrizione(self):
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "tardi")
        self._iscritto_da(hid, 100)                  # iscritto da cento giorni, nessuna casa
        self._pubblica(r, tk, "tardi", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r, "tardi"), 0,
                         "i giorni si contano da quando la casa e' online, non dall'iscrizione")
        sis2, r2 = self._sistema(regione="")
        hid2, tk2 = self._iscrivi(r2, "tardi")
        self._iscritto_da(hid2, 400)
        self._pubblica(r2, tk2, "tardi", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r2, "tardi"), self.AVVIO)

    def test_il_ventesimo_paga_zero_il_ventunesimo_no(self):
        sis, r = self._sistema(regione="Lombardia")
        for n in range(19):                          # diciannove posti presi dal registro
            e = sis.registro_host.registra("p%d@venti.local" % n, "password1",
                                           accetta_termini=True)
            self.assertEqual(sis.registro_host.prima_casa_online(
                e.host_id, "IT015146B4ABC2DE%02d" % n)["posto"], n + 1)
        _h20, tk20 = self._iscrivi(r, "venti")
        self._pubblica(r, tk20, "venti", self.LOMBARDIA % 1)
        _h21, tk21 = self._iscrivi(r, "ventuno")
        self._pubblica(r, tk21, "ventuno", self.LOMBARDIA % 2)
        self.assertEqual(self._paga(r, "venti"), 0, "il ventesimo ha diritto allo zero")
        self.assertEqual(self._paga(r, "ventuno"), self.AVVIO,
                         "il ventunesimo NON ha diritto allo zero")
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 20)

    def test_una_casa_fuori_dalla_regione_aperta_non_ha_lo_zero(self):
        sis, r = self._sistema(regione="Lombardia")
        _hid, tk = self._iscrivi(r, "roma")
        self._pubblica(r, tk, "roma", self.LAZIO % 1)
        self.assertEqual(self._paga(r, "roma"), self.AVVIO)
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 0)

    def test_dopo_i_novanta_giorni_la_rampa_e_uguale_per_tutti(self):
        for regione, primi in (("Lombardia", 0), ("", self.AVVIO)):
            sis, r = self._sistema(regione=regione)
            hid, tk = self._iscrivi(r, "rampa")
            self._pubblica(r, tk, "rampa", self.LOMBARDIA % 1)
            for giorni, atteso in ((0, primi), (89, primi), (90, self.FASE1), (364, self.FASE1),
                                   (365, self.REGIME), (900, self.REGIME)):
                self._invecchia(hid, giorni)
                q = self._quote(r, slug="rampa")
                self.assertEqual(q["commissione_cents"], atteso,
                                 "regione aperta %r, casa online da %d giorni" % (regione, giorni))
                self.assertEqual(q["prezzo_guest_cents"],
                                 q["netto_host_cents"] + q["commissione_cents"]
                                 + q["costo_pagamento_cents"])

    def test_la_bozza_non_prende_il_posto_e_Pubblica_lo_prende(self):
        sis, r = self._sistema(regione="Lombardia")
        _hid, tk = self._iscrivi(r, "bozza")
        self._pubblica(r, tk, "bozza", self.LOMBARDIA % 1, stato="bozza")
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 0,
                         "una bozza non e' una casa online")
        s, o = self._g(r, "POST", "/api/host/stato",
                       {"slug": "bozza", "stato": "pubblicato"}, tk)
        self.assertEqual(s, 200, o)
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1)
        self.assertEqual(self._paga(r, "bozza"), 0)

    def test_anche_il_ripubblica_dell_admin_conta_come_messa_online(self):
        sis, r = self._sistema(regione="Lombardia")
        _hid, tk = self._iscrivi(r, "admin")
        self._pubblica(r, tk, "admin", self.LOMBARDIA % 1, stato="bozza")
        s, o = self._g(r, "POST", "/api/admin/alloggio_stato",
                       {"slug": "admin", "stato": "pubblicato"}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, o)
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1)

    def test_la_seconda_casa_non_riparte_e_non_prende_un_altro_posto(self):
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "due")
        self._pubblica(r, tk, "una", self.LOMBARDIA % 1)
        self._invecchia(hid, 200)
        self._pubblica(r, tk, "due", self.LOMBARDIA % 2)
        self.assertEqual(self._paga(r, "due"), self.FASE1, "la seconda casa ha riavviato i giorni")
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1)

    def test_chi_ha_il_posto_lo_tiene_quando_si_apre_un_altra_regione(self):
        sis, r = self._sistema(regione="Lombardia")
        _h1, tk1 = self._iscrivi(r, "prima")
        self._pubblica(r, tk1, "prima", self.LOMBARDIA % 1)
        self.assertTrue(sis.registro_host.apri_regione("Lazio"))
        _h2, tk2 = self._iscrivi(r, "dopo")
        self._pubblica(r, tk2, "dopo", self.LOMBARDIA % 2)
        _h3, tk3 = self._iscrivi(r, "lazio")
        self._pubblica(r, tk3, "lazio", self.LAZIO % 1)
        self.assertEqual((self._paga(r, "prima"), self._paga(r, "dopo"), self._paga(r, "lazio")),
                         (0, self.AVVIO, 0))

    def test_la_trasparenza_mostra_quello_che_si_addebita(self):
        for regione in ("Lombardia", ""):
            sis, r = self._sistema(regione=regione)
            hid, tk = self._iscrivi(r, "vista")
            self._pubblica(r, tk, "vista", self.LOMBARDIA % 1)
            for giorni in (0, 89, 90, 365):
                self._invecchia(hid, giorni)
                s, c = r.gestisci("GET", "/api/trasparenza",
                                  {"prezzo_cents": str(PREZZO), "ota": "booking"}, None, tk)
                self.assertEqual(s, 200, c)
                self.assertEqual(c["scenario_nostro"]["commissione_cents"], self._paga(r, "vista"),
                                 "regione aperta %r, a %d giorni" % (regione, giorni))

    def test_chi_torna_ritrova_il_suo_posto_e_i_suoi_giorni(self):
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "parte")
        self._pubblica(r, tk, "parte", self.LOMBARDIA % 1)
        self._invecchia(hid, 30)
        cancella_attivita_host(sis, hid, forza=True)
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1,
                         "cancellarsi non libera il posto: se no i venti diventano di piu'")
        nuovo, tk2 = self._iscrivi(r, "torna")
        self._pubblica(r, tk2, "torna", self.LOMBARDIA % 1)
        dopo = sis.registro_host.lancio_di(nuovo)
        self.assertEqual((dopo["giorni"], dopo["posto"], dopo["regione"]), (30, 1, "Lombardia"))
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1)
        self.assertEqual(self._paga(r, "torna"), 0)

    # ── voce 452: un posto e' di un host solo, e nessuno lo perde per la casa di un altro ──
    def test_la_casa_di_un_ex_host_non_alza_la_commissione_di_chi_la_prende_in_gestione(self):
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lombardia")
        ex, tk = self._iscrivi(r, "ex")
        self._pubblica(r, tk, "ex", self.LOMBARDIA % 1)
        self._invecchia(ex, 200)
        cancella_attivita_host(sis, ex, forza=True)
        _io, tk2 = self._iscrivi(r, "io")
        self._pubblica(r, tk2, "mia", self.LOMBARDIA % 2)
        self.assertEqual(self._paga(r, "mia"), 0, "premessa rotta")
        self._pubblica(r, tk2, "seconda", self.LOMBARDIA % 1)
        self.assertEqual((self._paga(r, "mia"), self._paga(r, "seconda")), (0, 0),
                         "la seconda casa, che era di un ex host, ha tolto lo zero a chi l'aveva")
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 2)

    def test_un_secondo_account_sulla_stessa_casa_non_ha_un_altro_zero(self):
        sis, r = self._sistema(regione="Lombardia")
        primo, tk = self._iscrivi(r, "primo")
        self._pubblica(r, tk, "primo", self.LOMBARDIA % 1)
        for giorni, atteso in ((0, self.AVVIO), (100, self.FASE1), (400, self.REGIME)):
            self._invecchia(primo, giorni)
            nome = "secondo%d" % giorni
            _h, tk2 = self._iscrivi(r, nome)
            self._pubblica(r, tk2, nome, self.LOMBARDIA % 1)
            self.assertEqual(self._paga(r, nome), atteso, "primo account di %d giorni" % giorni)
        self.assertEqual(sis.registro_host.regione_aperta()["presi"], 1)

    def test_sospendere_la_casa_prima_di_cancellarsi_non_fa_ripartire_i_giorni(self):
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "parte")
        self._pubblica(r, tk, "parte", self.LOMBARDIA % 1)
        self._invecchia(hid, 200)
        s, o = self._g(r, "POST", "/api/host/stato", {"slug": "parte", "stato": "sospeso"}, tk)
        self.assertEqual(s, 200, o)
        cancella_attivita_host(sis, hid, forza=True)
        _nuovo, tk2 = self._iscrivi(r, "torna")
        self._pubblica(r, tk2, "torna", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r, "torna"), self.FASE1)

    def test_chi_torna_senza_posto_non_lo_guadagna_tornando(self):
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="")
        hid, tk = self._iscrivi(r, "parte")
        self._pubblica(r, tk, "parte", self.LOMBARDIA % 1)
        self._invecchia(hid, 30)
        cancella_attivita_host(sis, hid, forza=True)
        self.assertTrue(sis.registro_host.apri_regione("Lombardia"))
        _nuovo, tk2 = self._iscrivi(r, "torna")
        self._pubblica(r, tk2, "torna", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r, "torna"), self.AVVIO)

    def test_chi_si_e_cancellato_senza_mai_pubblicare_torna_da_nuovo(self):
        """Nessuna casa online = nessun giorno consumato: negargli lo zero sarebbe rubare."""
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lombardia")
        hid, _tk = self._iscrivi(r, "mai")
        self._iscritto_da(hid, 500)
        cancella_attivita_host(sis, hid, forza=True)
        _nuovo, tk2 = self._iscrivi(r, "mai")
        self._pubblica(r, tk2, "mai", self.LOMBARDIA % 1)
        self.assertEqual(self._paga(r, "mai"), 0)

    def test_una_casa_rimasta_in_bozza_non_porta_i_giorni_di_chi_l_ha_scritta(self):
        """Il contratto parla della casa «gia' pubblicata da un altro account»: una bozza col CIN
        di un altro, cancellata con l'account, non deve costare niente al proprietario."""
        from fase156_erasure import cancella_attivita_host
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "gestore")
        self._pubblica(r, tk, "online", self.LOMBARDIA % 1)
        self._pubblica(r, tk, "bozza", self.LOMBARDIA % 2, stato="bozza")
        self._invecchia(hid, 400)
        cancella_attivita_host(sis, hid, forza=True)
        for nome, n, atteso in (("mia", 2, 0), ("sua", 1, self.REGIME)):
            _h, tk2 = self._iscrivi(r, nome)
            self._pubblica(r, tk2, nome, self.LOMBARDIA % n)
            self.assertEqual(self._paga(r, nome), atteso, nome)

    def test_se_la_messa_online_non_si_e_scritta_il_preventivo_la_scrive(self):
        """Senza la riga i giorni non partirebbero MAI: tariffa d'avvio per sempre."""
        sis, r = self._sistema(regione="Lombardia")
        hid, tk = self._iscrivi(r, "persa")
        self._pubblica(r, tk, "persa", self.LOMBARDIA % 1)
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("DELETE FROM lancio_host WHERE host_id=?", (hid,))
            con.commit()
        finally:
            con.close()
        self.assertIsNone(sis.registro_host.lancio_di(hid)["inizio_ts"], "premessa rotta")
        chiamate = self._conta(sis.registro_host, "prima_casa_online")
        self.assertEqual(self._paga(r, "persa"), 0)
        self.assertEqual(sis.registro_host.lancio_di(hid)["posto"], 1)
        # una volta scritta, i preventivi dopo non la riscrivono: ogni scrittura mette in fila
        self.assertEqual(len(chiamate), 1)
        self.assertEqual(self._paga(r, "persa"), 0)
        self.assertEqual(len(chiamate), 1)
        # e se i giorni non si LEGGONO non si sa se manca: niente zero, e niente scritture
        sis.registro_host.lancio_di = lambda host_id, **kw: {
            "giorni": None, "posto": 0, "regione": "", "inizio_ts": None}
        self.assertEqual(self._paga(r, "persa"), self.REGIME)
        self.assertEqual(len(chiamate), 1)

    # ── quando la prima casa NON e' da segnare, o segnarla non riesce ─────────────────────
    def _conta(self, oggetto, nome):
        """Le chiamate a `oggetto.nome` da adesso in poi; la funzione vera continua a lavorare."""
        vera, chiamate = getattr(oggetto, nome), []

        def contata(*a, **kw):
            chiamate.append(a)
            return vera(*a, **kw)
        setattr(oggetto, nome, contata)
        return chiamate

    def _errori(self, fai):
        """Quello che il server scrive come ERRORE mentre gira `fai` (anche niente)."""
        presi = []
        orecchio = logging.Handler(level=logging.ERROR)
        orecchio.emit = presi.append
        registro = logging.getLogger("core_auto.server")
        registro.addHandler(orecchio)
        try:
            fai()
        finally:
            registro.removeHandler(orecchio)
        return presi

    def test_senza_una_casa_online_il_suo_host_e_il_registro_non_si_segna_niente(self):
        """Non sono guasti: non si chiama il registro e non si grida."""
        sis, r = self._sistema(regione="Lombardia")
        _hid, tk = self._iscrivi(r, "zitto")
        self._pubblica(r, tk, "spenta", self.LOMBARDIA % 1, stato="bozza")
        self._pubblica(r, tk, "accesa", self.LOMBARDIA % 1)
        reg, catalogo = sis.registro_host, sis.catalogo
        chiamate = self._conta(reg, "prima_casa_online")
        self.assertEqual(self._errori(lambda: r._prima_casa_online("accesa")), [])
        self.assertEqual(len(chiamate), 1, "premessa rotta: il conto non vede le chiamate")
        self.assertEqual(self._errori(lambda: r._prima_casa_online("spenta")), [])
        self.assertEqual(self._errori(lambda: r._prima_casa_online("che-non-esiste")), [])
        vera, catalogo.host_di_alloggio = catalogo.host_di_alloggio, lambda slug: None
        self.assertEqual(self._errori(lambda: r._prima_casa_online("accesa")), [])
        catalogo.host_di_alloggio = vera
        self.assertEqual(len(chiamate), 1)
        sis.registro_host = None
        self.assertEqual(self._errori(lambda: r._prima_casa_online("accesa")), [])

    def test_se_il_registro_si_rompe_la_casa_va_online_e_si_grida_col_motivo(self):
        for nome, frase in (("prima_casa_online", "PRIMA CASA ONLINE non registrata"),
                            ("riconosci_ritorno", "ANTI-RICICLO: rilettura impronte FALLITA")):
            with self.subTest(nome):
                sis, r = self._sistema(regione="Lombardia")
                _hid, tk = self._iscrivi(r, "guasto")

                def esplode(*a, **kw):
                    raise sqlite3.OperationalError("database is locked")
                setattr(sis.registro_host, nome, esplode)
                gridati = self._errori(
                    lambda r=r, tk=tk: self._pubblica(r, tk, "guasto", self.LOMBARDIA % 1))
                self.assertEqual([frase in e.getMessage() for e in gridati], [True])
                self.assertIs(gridati[0].exc_info[0], sqlite3.OperationalError)

    def test_la_trasparenza_senza_un_host_entrato_non_interroga_il_registro(self):
        sis, r = self._sistema(regione="Lombardia")
        _hid, tk = self._iscrivi(r, "vista")
        self._pubblica(r, tk, "vista", self.LOMBARDIA % 1)
        chiamate = self._conta(sis.registro_host, "lancio_di")

        def mostrata(chi):
            s, c = r.gestisci("GET", "/api/trasparenza",
                              {"prezzo_cents": str(PREZZO), "ota": "booking"}, None, chi)
            self.assertEqual(s, 200, c)
            return c["scenario_nostro"]["commissione_cents"]
        self.assertEqual(mostrata(tk), 0)
        self.assertEqual(len(chiamate), 1, "premessa rotta: il conto non vede le chiamate")
        for chi in ({}, {"X-Host-Token": "falso"}):
            self.assertEqual(mostrata(chi), self.REGIME)
        self.assertEqual(len(chiamate), 1)


if __name__ == "__main__":
    unittest.main()
