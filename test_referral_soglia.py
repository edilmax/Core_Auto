"""Il premio a chi invita un host (voce 317) e il credito che non sparisce in silenzio.

Il premio arriva quando l'invitato ha fatto i giorni di soggiorno EFFETTIVI scritti nella
configurazione: li conta un giro a orario sui soggiorni pagati e finiti. Prima lo decideva ogni
pagamento, contando le prenotazioni: il soggiorno finisce giorni dopo, e nessun pagamento passava
di li' quando l'ultimo giorno era compiuto. Il «una volta sola» resta dell'archivio
(`fase76.qualifica_referee`: BEGIN IMMEDIATE e «gia_qualificato»).
"""
import calendar
import datetime
import json
import logging
import os
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import fase83_server
from fase76_viral_loop import crea_viral_loop
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase160_escrow_garanzia import crea_escrow_garanzia
from fase162_pagamenti_pendenti import crea_pagamenti_pendenti
from fase204_eventi_stripe import crea_archivio_eventi
from test_gatekeeper import server_a_riposo


class _Cfg:
    referral_soglia_giorni = 40
    referral_premio_cents = 4000


class _SysFinto:
    def __init__(self, viral, pendenti=None, garanzia=None, eventi_stripe=None):
        self.viral = viral
        self.pagamenti_pendenti = pendenti
        self.garanzia = garanzia
        self.eventi_stripe = eventi_stripe
        self.config = _Cfg()


def _mezzogiorno(giorno):
    return calendar.timegm(giorno.timetuple()) + 43200


class TestIlPremioArrivaAiGiorniDiSoggiorno(unittest.TestCase):
    INIZIO = datetime.date(2027, 3, 1)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.t = {"v": _mezzogiorno(self.INIZIO)}
        self.viral = crea_viral_loop(os.path.join(self.dir, "v.db"), b"S" * 32,
                                     credito_referente_cents=0, orologio=lambda: self.t["v"])
        self.pendenti = crea_pagamenti_pendenti(os.path.join(self.dir, "p.db"),
                                                orologio=lambda: self.t["v"])
        self.pendenti.inizializza_schema()
        self.garanzia = crea_escrow_garanzia(os.path.join(self.dir, "g.db"),
                                             orologio=lambda: self.t["v"])
        self.garanzia.inizializza_schema()
        self.eventi = crea_archivio_eventi(os.path.join(self.dir, "e.db"),
                                           orologio=lambda: self.t["v"])
        self.eventi.inizializza_schema()
        self.sis = _SysFinto(self.viral, self.pendenti, self.garanzia, self.eventi)
        for chi_invita, invitato in (("referente1", "invitato1"), ("referente2", "invitato2")):
            codice = self.viral.genera_codice(chi_invita)
            self.assertTrue(self.viral.registra_referee(codice, invitato).ok)

    def _soggiorno(self, rif, host, dopo, notti, *, arrivo=0, garanzia=True, **corpo):
        """Un soggiorno pagato che comincia `dopo` giorni dall'inizio e dura `notti`. Come nel
        server, chi paga online ha la garanzia, che si chiude un giorno dopo l'arrivo (alle 12
        piu' `arrivo` ore); chi paga in struttura non ce l'ha."""
        entra = self.INIZIO + datetime.timedelta(days=dopo)
        esce = entra + datetime.timedelta(days=notti)
        self.assertTrue(self.pendenti.registra(
            rif, alloggio_id="casa-" + rif, check_in=entra.isoformat(), check_out=esce.isoformat(),
            idem_key="k" + rif, scadenza_ts=self.t["v"] + 3600, host_id=host,
            corpo_json=json.dumps(dict({"stripe_pi": "pi_" + rif}, **corpo))))
        self.assertIsNotNone(self.pendenti.conferma(rif))
        if garanzia and corpo.get("modo_pagamento") != "in_struttura":
            self.assertTrue(self.garanzia.apri(
                rif, 30000, ora_checkin_ts=_mezzogiorno(entra) + arrivo * 3600))

    def _banca(self, rif, *avvisi, dp=None):
        """Gli avvisi di Stripe su una contestazione del pagamento `rif`: «aperta», o lo stato
        con cui la banca l'ha chiusa."""
        dp = dp or "dp_" + rif
        for n, avviso in enumerate(avvisi):
            tipo = "charge.dispute." + ("created" if avviso == "aperta" else "closed")
            corpo = {"type": tipo, "data": {"object": {
                "id": dp, "payment_intent": "pi_" + rif,
                "status": "needs_response" if avviso == "aperta" else avviso}}}
            self.assertTrue(self.eventi.salva("evt_%s_%d_%s" % (dp, n, avviso), tipo=tipo,
                                              corpo_json=json.dumps(corpo), oggetto_id=dp))

    def _giro(self, giorni):
        """Le due passate a orario del server: prima si chiudono le garanzie scadute, poi i premi."""
        self.t["v"] = _mezzogiorno(self.INIZIO + datetime.timedelta(days=giorni))
        self.garanzia.auto_rilascia(ora_ts=self.t["v"])
        return fase83_server.premi_invito_una_passata(self.sis, ora_ts=self.t["v"])

    def _premi(self):
        return tuple(self.viral.credito_disponibile(c) for c in ("referente1", "referente2"))

    def test_scatta_quando_e_finito_il_quarantesimo_giorno_e_una_volta_sola(self):
        self._soggiorno("R1", "invitato1", 0, 30)
        self._soggiorno("R2", "invitato1", 0, 9)          # altra casa, stesse notti: contano
        self.assertEqual((self._giro(200), self._premi()), ({"premiati": 0}, (0, 0)), "trentanove")
        self._soggiorno("R3", "invitato1", 300, 1)
        self.assertEqual((self._giro(300), self._premi()), ({"premiati": 0}, (0, 0)),
                         "pagato e non ancora finito: non e' un giorno di soggiorno")
        self.assertEqual((self._giro(301), self._premi()), ({"premiati": 1}, (4000, 0)))
        self._soggiorno("R4", "invitato1", 310, 60)
        self.assertEqual((self._giro(400), self._premi()), ({"premiati": 0}, (4000, 0)), "doppio")

    def test_molte_prenotazioni_brevi_non_bastano(self):
        """Il guasto di prima: tre prenotazioni di una notte, e il premio partiva."""
        for i in range(5):
            self._soggiorno("B%d" % i, "invitato1", i, 1)
        self.assertEqual((self._giro(60), self._premi()), ({"premiati": 0}, (0, 0)))

    def test_un_annullo_non_fa_giorni(self):
        self._soggiorno("R1", "invitato1", 0, 39)
        self._soggiorno("R2", "invitato1", 50, 5)
        self.assertTrue(self.pendenti.marca_da_rimborsare("R2"))
        self.assertEqual((self._giro(100), self._premi()), ({"premiati": 0}, (0, 0)))

    def test_i_soldi_resi_o_ancora_contesi_non_fanno_giorni(self):
        """L'ospite e' stato risarcito, o si sta ancora decidendo: l'host non ha incassato, e su
        quel soggiorno a noi non resta la commissione con cui paghiamo il premio."""
        self._soggiorno("R0", "invitato1", 0, 39)
        self._soggiorno("RESO", "invitato1", 50, 1)
        self.assertTrue(self.garanzia.contesta("RESO", motivo="sporca")["ok"])
        self.assertEqual((self._giro(60), self._premi()), ({"premiati": 0}, (0, 0)), "contestato")
        self.assertTrue(self.garanzia.risolvi("RESO", rimborso_ospite_cents=30000)["ok"])
        self.assertEqual((self._giro(61), self._premi()), ({"premiati": 0}, (0, 0)), "reso tutto")
        self._soggiorno("PERSO", "invitato1", 70, 1)
        self.assertTrue(self.garanzia.contesta("PERSO", motivo="chargeback:dp_PERSO")["ok"])
        self.assertTrue(self.garanzia.chiudi_contestazione_persa("PERSO", motivo="persa")["ok"])
        self.assertEqual((self._giro(80), self._premi()), ({"premiati": 0}, (0, 0)), "banca")
        self._soggiorno("DIVISO", "invitato1", 90, 1)
        self.assertTrue(self.garanzia.contesta("DIVISO", motivo="rumore")["ok"])
        self.assertTrue(self.garanzia.risolvi("DIVISO", rimborso_ospite_cents=29999)["ok"])
        self.assertEqual((self._giro(100), self._premi()), ({"premiati": 1}, (4000, 0)),
                         "l'host ha incassato la sua parte: il soggiorno c'e' stato")

    def test_si_aspetta_che_la_garanzia_dell_ultimo_soggiorno_sia_chiusa(self):
        """Una notte sola, arrivo di sera: il giorno dopo e' finita, ma l'ospite puo' ancora
        segnalare."""
        self._soggiorno("R0", "invitato1", 0, 39)
        self._soggiorno("R1", "invitato1", 39, 1, arrivo=8)
        self.assertEqual((self._giro(40), self._premi()), ({"premiati": 0}, (0, 0)))
        self.assertEqual((self._giro(41), self._premi()), ({"premiati": 1}, (4000, 0)))

    def test_in_struttura_non_c_e_garanzia_e_i_giorni_contano(self):
        self._soggiorno("R1", "invitato1", 0, 40, modo_pagamento="in_struttura")
        self.assertIsNone(self.garanzia.stato("R1"), "premessa")
        self.assertEqual((self._giro(41), self._premi()), ({"premiati": 1}, (4000, 0)))

    def test_pagato_online_e_garanzia_mai_aperta_non_conta(self):
        """Non si sa se quei soldi sono dell'host: il guasto lo grida chi apre la garanzia."""
        self._soggiorno("R1", "invitato1", 0, 40, garanzia=False)
        self.assertEqual((self._giro(41), self._premi()), ({"premiati": 0}, (0, 0)))

    def test_una_contestazione_della_banca_dopo_la_garanzia_chiusa(self):
        """La banca puo' togliere i soldi settimane dopo che la garanzia e' chiusa, e in struttura
        ci toglie l'anticipo, che e' la nostra parte: la garanzia non lo sa, lo dicono gli avvisi
        di Stripe. Contano di nuovo solo se la banca ci ha dato ragione."""
        no, si = ({"premiati": 0}, (0, 0)), ({"premiati": 1}, (4000, 0))
        for avvisi, atteso in ((["aperta"], no), (["aperta", "lost"], no), (["lost"], no),
                               (["aperta", "won", "lost"], no), (["aperta", "boh"], no),
                               (["aperta", "won"], si), (["aperta", "warning_closed"], si),
                               (["won"], si)):
            for modo in ("online", "in_struttura"):
                with self.subTest(avvisi=avvisi, modo=modo):
                    self.setUp()
                    self._soggiorno("R1", "invitato1", 0, 40, modo_pagamento=modo)
                    self._giro(39)                  # la garanzia si e' gia' chiusa: tutto all'host
                    self._banca("R1", *avvisi)
                    self.assertEqual((self._giro(60), self._premi()), atteso)

    def test_ogni_pagamento_di_quel_soggiorno_e_solo_di_quello(self):
        """Il pagamento contestato puo' essere quello del blocco sulla carta o la penale; la
        contestazione di un altro ospite non toglie niente."""
        self._soggiorno("R1", "invitato1", 0, 40)
        self._soggiorno("ALTRO", "invitato2", 0, 40)
        self._banca("ALTRO", "aperta", "lost")
        self._banca("R1", "aperta", "won")
        self.assertEqual((self._giro(41), self._premi()), ({"premiati": 1}, (4000, 0)))
        for campo in ("blocco_pi", "penale_pi"):
            with self.subTest(campo=campo):
                self.setUp()
                self._soggiorno("R1", "invitato1", 0, 40, blocco_incassato_ts=1,
                                **{"stripe_pi": "pi_vecchio", campo: "pi_R1"})
                self._banca("R1", "aperta", "won")
                self._banca("R1", "aperta", dp="dp_seconda")
                self.assertEqual((self._giro(41), self._premi()), ({"premiati": 0}, (0, 0)))

    def test_gli_avvisi_della_banca_illeggibili_fermano_i_premi_e_si_dice(self):
        self._soggiorno("R1", "invitato1", 0, 40)
        self.assertTrue(self.eventi.salva("evt_rotto", tipo="charge.dispute.created",
                                          corpo_json="{tagliato", oggetto_id="dp_x"))
        with self.assertLogs("core_auto", level="ERROR") as reg:
            self.assertEqual(self._giro(41), {"saltata": "elenco_illeggibile"})
        self.assertIn("PREMIO REFERRAL", " ".join(reg.output))
        self.assertIsInstance(reg.records[0].exc_info, tuple, "manca la riga che si e' rotta")
        self.assertEqual(self._premi(), (0, 0))

    def test_una_garanzia_illeggibile_non_da_il_premio_lo_dice_e_si_ritenta(self):
        self._soggiorno("R1", "invitato1", 0, 40)
        self._giro(39)
        vero = self.garanzia.stato

        def rotto(_rif):
            raise sqlite3.OperationalError("archivio occupato")
        self.garanzia.stato = rotto
        with self.assertLogs("core_auto", level="ERROR") as reg:
            self.assertEqual((self._giro(41), self._premi()), ({"premiati": 0}, (0, 0)))
        self.assertIn("invitato1", " ".join(reg.output))
        self.garanzia.stato = vero
        self.assertEqual((self._giro(42), self._premi()), ({"premiati": 1}, (4000, 0)))

    def test_un_invitato_guasto_non_ferma_gli_altri_e_si_ritenta(self):
        self._soggiorno("R1", "invitato1", 0, 40)
        self._soggiorno("R2", "invitato2", 0, 40)
        vero = self.pendenti.notti_concluse

        def rotto_per_il_primo(host_id, *resto):
            if host_id == "invitato1":
                raise sqlite3.OperationalError("archivio occupato")
            return vero(host_id, *resto)
        self.pendenti.notti_concluse = rotto_per_il_primo
        with self.assertLogs("core_auto", level="ERROR") as reg:
            self.assertEqual(self._giro(41), {"premiati": 1})
        self.assertEqual(self._premi(), (0, 4000))
        testo = " ".join(reg.output)
        for pezzo in ("PREMIO REFERRAL", "codice: ", "messaggio: ", "invitato1"):
            self.assertIn(pezzo, testo)
        self.assertNotIn("invitato2", testo)
        self.assertIsInstance(reg.records[0].exc_info, tuple, "manca la riga che si e' rotta")
        self.pendenti.notti_concluse = vero
        self.assertEqual((self._giro(42), self._premi()), ({"premiati": 1}, (4000, 4000)))

    def test_l_elenco_degli_invitati_illeggibile_si_dice(self):
        self._soggiorno("R1", "invitato1", 0, 40)

        def rotto():
            raise sqlite3.DatabaseError("archivio dei crediti rotto")
        self.viral.invitati_senza_premio = rotto
        with self.assertLogs("core_auto", level="ERROR") as reg:
            self.assertEqual(self._giro(41), {"saltata": "elenco_illeggibile"})
        self.assertIn("PREMIO REFERRAL", " ".join(reg.output))
        self.assertIsInstance(reg.records[0].exc_info, tuple, "manca la riga che si e' rotta")
        self.assertEqual(self._premi(), (0, 0))

    def test_un_premio_rifiutato_dall_archivio_si_dice(self):
        """`qualifica_referee` che risponde «no» per un motivo diverso da «gia' premiato» lascia chi
        ha invitato senza il suo premio: si scrive, e l'ora dopo si ritenta."""
        self._soggiorno("R1", "invitato1", 0, 40)
        self.viral.qualifica_referee = lambda *_a, **_k: {"ok": False, "motivo": "errore"}
        with self.assertLogs("core_auto", level="ERROR") as reg:
            self.assertEqual(self._giro(41), {"premiati": 0})
        self.assertIn("errore", " ".join(reg.output))
        self.assertIn("invitato1", " ".join(reg.output))

    def test_un_premio_arrivato_da_un_altro_giro_non_grida(self):
        self._soggiorno("R1", "invitato1", 0, 40)
        self.viral.qualifica_referee = lambda *_a, **_k: {"ok": False, "motivo": "gia_qualificato"}
        with _SenzaErrori(self):
            self.assertEqual(self._giro(41), {"premiati": 0})

    def test_senza_uno_degli_archivi_il_giro_lo_dice_e_non_esplode(self):
        self._soggiorno("R1", "invitato1", 0, 40)
        self._giro(39)
        for manca in ("viral", "pagamenti_pendenti", "garanzia", "eventi_stripe"):
            with self.subTest(manca=manca):
                self.sis = _SysFinto(self.viral, self.pendenti, self.garanzia, self.eventi)
                setattr(self.sis, manca, None)
                self.assertEqual((self._giro(41), self._premi()),
                                 ({"saltata": "senza_archivi"}, (0, 0)))

    def test_nomi_ripuliti_nel_registro(self):
        """Un identificativo con un a capo dentro non deve poter scrivere una riga finta."""
        self.viral.invitati_senza_premio = lambda: ["h_3\nRIGA FINTA"]
        self.viral.qualifica_referee = lambda *_a, **_k: {"ok": True, "referente_id": "h_1\nFINTA"}
        self.pendenti.notti_concluse = lambda *_a: 40
        with self.assertLogs("core_auto", level="INFO") as reg:
            self.assertEqual(self._giro(41), {"premiati": 1})
        self.pendenti.notti_concluse = lambda *_a: 1 // 0
        with self.assertLogs("core_auto", level="ERROR") as reg_rosso:
            self.assertEqual(self._giro(41), {"premiati": 0})
        for riga in [r.getMessage() for r in reg.records + reg_rosso.records]:
            self.assertNotIn("\n", riga)

    def test_la_macchina_parte_coi_quaranta_giorni_e_quaranta_euro(self):
        """I numeri della casella, letti dalla configurazione vera e non da questa prova."""
        cfg = ConfigCasaVIP.__dataclass_fields__
        self.assertEqual((cfg["referral_soglia_giorni"].default, cfg["referral_premio_cents"].default,
                          cfg["referral_benvenuto_cents"].default), (40, 4000, 1000))
        self.assertNotIn("referral_soglia_prenotazioni", cfg, "la regola vecchia e' ancora li'")


class TestIlGiroDeiPremiParteColServer(unittest.TestCase):
    """COSTRUITO non basta: il giro deve partire quando parte il server, e restare vivo quando
    una passata solleva."""

    def test_il_filo_parte_chiama_il_giro_e_sopravvive_a_un_errore(self):
        cartella = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cartella, True)
        ambiente = mock.patch.dict(os.environ, {
            "MARCA_TEMPORALE": "0", "UPLOAD_DIR": os.path.join(cartella, "uploads"),
            "OUTREACH_OPTOUT_FILE": os.path.join(cartella, "optout.json")})
        ambiente.start()
        self.addCleanup(ambiente.stop)
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"T" * 32,
            db_catalogo=os.path.join(cartella, "c.db"),
            db_inventario=os.path.join(cartella, "i.db")))
        self.addCleanup(server_a_riposo, sis)
        with socket.socket() as presa:
            presa.bind(("127.0.0.1", 0))
            porta = presa.getsockname()[1]
        nome = "premi-invito"
        prima = [t for t in threading.enumerate() if t.name == nome]

        def _fallito(visti):
            return [r for r in visti.records if "giro dei premi fallito" in r.getMessage()]
        with mock.patch.object(fase83_server, "premi_invito_una_passata",
                               side_effect=RuntimeError("giro rotto apposta")) as giro:
            with self.assertLogs("core_auto.server", level="ERROR") as visti:
                threading.Thread(target=fase83_server.servi, daemon=True, kwargs=dict(
                    sistema=sis, host="127.0.0.1", porta=porta, cartella_statica=cartella,
                    host_key="hk", admin_key="ak")).start()
                fine = time.time() + 15
                while time.time() < fine and not _fallito(visti):
                    time.sleep(0.05)
        nuovi = [t for t in threading.enumerate() if t.name == nome and t not in prima]
        self.assertEqual(len(nuovi), 1, "il giro dei premi non e' partito col server")
        self.assertTrue(_fallito(visti), "il filo non ha chiamato il giro")
        self.assertIs(giro.call_args.args[0], sis)
        self.assertIsInstance(_fallito(visti)[0].exc_info, tuple, "manca il perche' nel registro")


class _SenzaErrori(logging.Handler):
    """`assertNoLogs` esiste solo dalla 3.10: qui gira anche la 3.9."""

    def __init__(self, prova):
        super().__init__(level=logging.ERROR)
        self.prova, self.visti = prova, []

    def emit(self, record):
        self.visti.append(record.getMessage())

    def __enter__(self):
        logging.getLogger("core_auto").addHandler(self)
        return self

    def __exit__(self, tipo, _valore, _traccia):
        logging.getLogger("core_auto").removeHandler(self)
        if tipo is None:
            self.prova.assertEqual(self.visti, [])


class TestCreditoReferralPersoInSilenzio(unittest.TestCase):
    """IL CREDITO DELL'HOST NON PUO' SPARIRE SENZA CHE NESSUNO LO SAPPIA.

    `_applica_credito_host` fa DUE passi che non sono atomici:
      1. `viral.usa_credito()` -> il credito e' scalato e **COMMITTATO** nel database;
      2. `payout.aumenta_payout()` -> l'host incassa di piu'.
    Se il passo 2 esplode, il passo 1 e' gia' scritto: il credito e' BRUCIATO e l'host non
    ha ricevuto NULLA. Paga la commissione piena E ha perso i 40 euro che si era guadagnato
    portando un altro host. Con un semplice `logger.warning`.

    E' il difetto piu' grave della giornata perche' e' l'unico in cui a perderci non siamo
    noi ma L'HOST -- ed e' la promessa su cui si regge il passaparola.

    Perche' NON si inverte l'ordine: se prima si aumenta il payout e poi fallisce il
    consumo, l'host tiene sia lo sconto sia il credito -> ci perdiamo noi. Nessun ordine e'
    sicuro senza un'azione di compensazione che RESTITUISCA il credito -- codice nuovo in un
    modulo che muove denaro, registrato come candidato. Il rimedio proporzionato e' rendere
    il guasto UDIBILE e RIPARABILE A MANO: serve sapere QUALE host e QUANTI centesimi.

    VISTO ROSSO: col vecchio warning non esce nessun ERROR.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.viral = crea_viral_loop(self.dir + r"\v.db", b"S" * 32)
        cod = self.viral.genera_codice("referente1")
        self.viral.registra_referee(cod, "invitato1")     # accredita il benvenuto

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _router(self, payout):
        from fase83_server import RouterHTTP
        r = RouterHTTP.__new__(RouterHTTP)
        sis = _SysFinto(self.viral)
        sis.payout = payout
        r._sys = sis
        return r

    def test_credito_bruciato_e_sconto_non_applicato_e_un_ERRORE(self):
        class _PayoutRotto:
            def aumenta_payout(self, *a, **k):
                raise RuntimeError("payout non scrivibile")
        prima = self.viral.credito_disponibile("referente1")
        self.assertGreater(prima, 0, "setup: il referente deve avere credito")
        r = self._router(_PayoutRotto())
        with self.assertLogs("core_auto", level="ERROR") as reg:
            r._applica_credito_host("rif-1", "referente1", 100000)
        dopo = self.viral.credito_disponibile("referente1")
        self.assertLess(dopo, prima, "setup: il credito DEVE essere stato bruciato")
        unito = " ".join(reg.output)
        self.assertIn("referente1", unito,
                      "l'errore non dice QUALE host ha perso il credito: %r" % (reg.output,))
        self.assertIn(str(prima - dopo), unito,
                      "l'errore non dice QUANTI centesimi sono spariti (%d): %r"
                      % (prima - dopo, reg.output))

    def test_applicazione_RIUSCITA_non_scrive_errori(self):
        """Prova di rimozione: percorso sano -> nessun ERROR, o diventa rumore quotidiano."""
        visti = []

        class _Spia(logging.Handler):
            def emit(self, rec):
                if rec.levelno >= logging.ERROR:
                    visti.append(rec.getMessage())

        class _PayoutOk:
            def aumenta_payout(self, *a, **k):
                return True
        lg = logging.getLogger("core_auto")
        h = _Spia(); lg.addHandler(h); self.addCleanup(lambda: lg.removeHandler(h))
        usato = self._router(_PayoutOk())._applica_credito_host("rif-2", "referente1", 100000)
        self.assertGreater(usato, 0, "setup: il credito doveva essere applicato")
        self.assertEqual(visti, [], "grida su un'applicazione riuscita: %r" % (visti,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
