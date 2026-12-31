"""
Collaudo BUG "pagamento su prenotazione cancellata" (denaro — trovato al collaudo finale).

Prima del fix:
  (1) `_conferma_pagamento` confermava QUALSIASI stato non-pagato/non-scaduto: un pagamento
      tardivo su prenotazione CANCELLATA (dal cliente o dall'host) diventava 'pagato' ->
      soldi senza stanza + payout indebito all'host + tassa registrata.
  (2) `_cancella_prenotazione` non guardava se il cliente avesse DAVVERO pagato: dichiarava
      "rimborso €X" (e regalava Credito Viaggio) su soldi MAI incassati, e non invalidava il
      record -> il link di pagamento (vivo fino a 24h) poteva "resuscitare" la prenotazione.

Il fix: whitelist in _conferma_pagamento (solo 'in_attesa'/'scaduto' confermabili; il resto
-> log RIMBORSARE, nessuna conferma); cancellazione consapevole del pagamento (non pagata ->
rimborso 0, tassa 0, niente credito, "nessun addebito") + record invalidato ('rimborsato');
ritenzione pendenti 26h (> vita massima del link Stripe).
"""
import json
import shutil
import sqlite3
import tempfile
import time
import unittest

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import doc_sha256, CONTRATTO_HOST_VERSIONE
from test_credito_host_e_soldi_divisi import _ConIlBanco
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (lotto D, 2026-10-10): il passato non si vende piu',
# e le date fisse di questo file si quotano con l'orologio del preventivo fermo al 1 gennaio 2026,
# prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()

WHSEC = "whsec_cm"


def _fake_fetch(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    return {"url": "https://checkout.stripe.test/" + secrets.token_hex(6),
            "id": "cs_test_" + secrets.token_hex(6)}


class TestCancellazioneMoney(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_accettazioni=f"{d}/acc.db",
            db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db", db_garanzia=f"{d}/g.db",
            db_tassa_comunale=f"{d}/t.db",
            commissione_bps=1000, psp_bps=300,
            credito_viaggio_attivo=True,     # spento, gli zeri misurati qui sotto non direbbero niente
            stripe_secret_key="sk_test_cm", stripe_webhook_secret=WHSEC,
            stripe_success_url="https://bookinvip.com/grazie.html",
            stripe_cancel_url="https://bookinvip.com/annullato.html"))
        self.r = crea_router(self.sys, host_key="hk", base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@cm.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        self.hid, self.tok = c["host_id"], c["token"]
        s, _ = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa-cm", "titolo": "Casa CM", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 10000, "capacita": 2,
                       "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 201)
        s, _ = self.g("POST", "/api/host/disponibilita_range",
                      {"alloggio_id": "casa-cm", "da": "2026-09-01", "a": "2026-12-31",
                       "unita_totali": 1, "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, metodo, path, body=None, headers=None, query=None):
        return self.r.gestisci(metodo, path, query or {},
                               json.dumps(body) if body is not None else None, headers or {})

    def _prenota(self, ci, co):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-cm", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@cm.it"})
        self.assertEqual(s, 201, b)
        return b

    def _webhook(self, rif):
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"id": "cs_" + rif, "metadata": {"riferimento": rif}}}})
        sig = firma_di_test(payload, WHSEC, int(time.time()))
        return self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": sig})

    def _maturato(self):
        return self.sys.payout.riepilogo(self.hid).get("EUR", {}).get("maturato", 0)

    # ── (2) cancellazione consapevole del pagamento ───────────────────────────
    def test_cancella_non_pagata_rimborso_zero(self):
        b = self._prenota("2026-09-05", "2026-09-07")
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, canc)
        self.assertEqual(canc["rimborso_cents"], 0, "rimborso su soldi MAI incassati")
        self.assertEqual(canc["credito_viaggio_cents"], 0, "credito regalato senza pagamento")
        self.assertTrue(canc["pagamento_mai_effettuato"])
        self.assertIn("nessun addebito", canc["nota"])
        # il record è invalidato: un pagamento tardivo NON conferma
        self.assertEqual(self.sys.pagamenti_pendenti.info(b["riferimento"])["stato"], "rimborsato")

    def test_cancella_pagata_rimborso_reale_invariato(self):
        b = self._prenota("2026-09-10", "2026-09-12")
        self._webhook(b["riferimento"])              # il cliente HA pagato
        s, canc = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, canc)
        self.assertFalse(canc["pagamento_mai_effettuato"])
        self.assertGreater(canc["rimborso_cents"], 0)      # politica flessibile: rimborso vero

    # ── (1) whitelist in _conferma_pagamento ──────────────────────────────────
    def test_pagamento_dopo_cancellazione_cliente_non_conferma(self):
        b = self._prenota("2026-09-15", "2026-09-17")
        rif = b["riferimento"]
        self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        prima = self._maturato()
        s, _ = self._webhook(rif)                    # link ancora vivo: il cliente paga DOPO
        self.assertEqual(s, 200)                     # webhook accettato (200 a Stripe)...
        rec = self.sys.pagamenti_pendenti.info(rif)
        self.assertNotEqual(rec["stato"], "pagato",  # ...ma NIENTE conferma
                            "REGRESSIONE: pagamento su prenotazione cancellata CONFERMATO")
        self.assertEqual(self._maturato(), prima, "payout indebito all'host")
        # le date sono rimaste libere (nessuna resurrezione)
        s, q2 = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa-cm", "check_in": "2026-09-15",
                        "check_out": "2026-09-17", "party": 2})
        self.assertTrue(q2.get("quote_token"))

    def test_pagamento_dopo_cancellazione_host_non_conferma(self):
        b = self._prenota("2026-09-20", "2026-09-22")
        rif = b["riferimento"]
        self._webhook(rif)                           # pagata
        s, canc = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                         {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, canc)
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif)["stato"], "cancellata_host")
        s, _ = self._webhook(rif)                    # webhook duplicato/tardivo
        self.assertEqual(s, 200)
        self.assertEqual(self.sys.pagamenti_pendenti.info(rif)["stato"], "cancellata_host",
                         "REGRESSIONE: la cancellazione host è stata sovrascritta da 'pagato'")

    def test_pagamento_su_richiesta_non_approvata_non_conferma(self):
        # difesa in profondità: un pagamento mentre lo stato è in_attesa_host NON conferma
        pp = self.sys.pagamenti_pendenti
        pp.registra("REF_NA", alloggio_id="casa-cm", check_in="2026-10-01",
                    check_out="2026-10-03", stato="in_attesa_host",
                    scadenza_ts=int(time.time()) + 86400)
        s, _ = self._webhook("REF_NA")
        self.assertEqual(s, 200)
        self.assertEqual(pp.info("REF_NA")["stato"], "in_attesa_host",
                         "pagamento senza approvazione dell'host CONFERMATO")

    # ── ritenzione: il record vive più del link Stripe ────────────────────────
    def test_ritenzione_26h(self):
        """Un record 'scaduto' vive piu' del link Stripe (max 24h): a +25h c'e' ancora, a
        +27h l'housekeeping puo' portarlo via.

        ⛔ E il record di chi deve ancora RICEVERE dei soldi non si tocca mai, per quanto
        vecchio sia (2026-08-17): con lui se ne andrebbe lo `stripe_pi`, cioe' l'unico modo
        di eseguire il rimborso dal pannello. La soglia si misura su `creato_ts`, che si
        scrive alla PRENOTAZIONE e non si aggiorna mai: chi cancellava giorni dopo aver
        prenotato era GIA' oltre la soglia, e perdeva il pulsante alla PRIMA pulizia."""
        pp = self.sys.pagamenti_pendenti
        ora = int(time.time())
        pp.registra("REF_OLD", alloggio_id="casa-cm", check_in="2026-10-05",
                    check_out="2026-10-06", stato="in_attesa")
        pp.scadi("REF_OLD")
        # a +25h (link Stripe max 24h APPENA morto) il record c'è ancora
        pp.pulisci_vecchi(ora_ts=ora + 25 * 3600)
        self.assertIsNotNone(pp.info("REF_OLD"))
        # a +27h è housekeeping legittimo
        pp.pulisci_vecchi(ora_ts=ora + 27 * 3600)
        self.assertIsNone(pp.info("REF_OLD"))
        # ── e chi aspetta un rimborso resta, per quanto vecchio sia ──
        pp.registra("REF_DOV", alloggio_id="casa-cm", check_in="2026-10-07",
                    check_out="2026-10-08", stato="in_attesa")
        pp.marca_da_rimborsare("REF_DOV")
        pp.pulisci_vecchi(ora_ts=ora + 200 * 3600)
        self.assertIsNotNone(pp.info("REF_DOV"),
                             "la pulizia ha portato via il record di chi aspetta un rimborso: "
                             "con lui se ne va lo `stripe_pi` e il pulsante sparisce")


    # ── (3) REPLAY della cancellazione NON conia crediti extra (bug al collaudo) ──
    def test_replay_cancellazione_non_conia_crediti(self):
        """BUG PROVATO: la cancellazione self-service NON era idempotente sul Credito Viaggio.
        La guardia `pagato_davvero` azzerava il rimborso sul replay SOLO finche' il record
        pendente esisteva; appena l'housekeeping lo purgava (`_rec is None`) falliva-aperta e
        OGNI replay coniava un nuovo credito (fino a 5000 cents) all'infinito -> perdita
        illimitata. Fix: se `rilascia` torna idempotente (replay), si esce senza riconiare."""
        import datetime
        # alloggio con politica RIGIDA + arrivo a 2 giorni: fuori dal ripensamento 48h
        # (che vuole arrivo >=3gg) e sotto la soglia 7gg della rigida -> penale piena ->
        # trattenuto>0 -> il Credito Viaggio viene coniato (condizione per esporre il bug).
        s, _ = self.g("POST", "/api/host/pubblica",
                      {"slug": "casa-rig", "titolo": "Casa Rig", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 10000, "capacita": 2,
                       "politica_cancellazione": "rigida"}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 201)
        ci = (datetime.date.today() + datetime.timedelta(days=2)).isoformat()
        co = (datetime.date.today() + datetime.timedelta(days=4)).isoformat()
        s, _ = self.g("POST", "/api/host/disponibilita_range",
                      {"alloggio_id": "casa-rig", "da": ci, "a": co,
                       "unita_totali": 1, "prezzo_netto_cents": 10000},
                      {"X-Host-Token": self.tok})
        self.assertEqual(s, 200)
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-rig", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@rig.it"})
        self.assertEqual(s, 201, b)
        rif, vt = b["riferimento"], b["voucher_token"]
        self._webhook(rif)                                   # pagata
        s, c1 = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, c1)
        self.assertGreater(c1["credito_viaggio_cents"], 0, "1a cancellazione: credito atteso")
        # il pendente sparisce: da qui `_rec is None` e la vecchia guardia non protegge piu'.
        # ⚠️ Prima lo faceva sparire l'housekeeping; dal 2026-08-17 la pulizia non tocca piu'
        # 'rimborsato' (portava via lo `stripe_pi` di chi aspetta un rimborso), quindi lo
        # stato che espone il difetto si costruisce con una rimozione diretta.
        self.assertTrue(self.sys.pagamenti_pendenti.rimuovi(rif))
        self.assertIsNone(self.sys.pagamenti_pendenti.info(rif))
        # REPLAY x2: nessun nuovo credito (prima del fix: 5000 cents ad ogni replay)
        for _ in range(2):
            s, cN = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
            self.assertEqual(s, 200, cN)
            self.assertEqual(cN["credito_viaggio_cents"], 0,
                             "REGRESSIONE: replay cancellazione conia credito extra")
            self.assertEqual(cN.get("stato"), "gia_cancellata")


class TestCancellazioneGuastiSilenziosi(TestCancellazioneMoney):
    """I PASSI DI SICUREZZA DELLA CANCELLAZIONE NON POSSONO FALLIRE IN SUSSURRO.

    Cancellare non e' solo "liberare le date": e' mettere in sicurezza i soldi. Due passi
    fallivano con un semplice `logger.warning`, e il flusso proseguiva:

    · CHIUSURA DELLA CASSAFORTE (fase83:6049). Se `gz.annulla()` esplode, l'escrow resta
      APERTO su una prenotazione cancellata e puo' auto-rilasciarsi all'host: rimborsiamo
      l'ospite E paghiamo l'host = PERDITA PIENA.
    · INVALIDAZIONE DEL PENDENTE (fase83:6103). Il commento accanto dice gia' cosa protegge:
      «se NON pagata = il link morto non potra' mai piu' confermarla». Se fallisce, il link
      di pagamento resta VIVO e un pagamento tardivo puo' confermare una prenotazione GIA'
      CANCELLATA -- soldi incassati per una stanza che abbiamo liberato.

    Perche' ERROR e non warning: dal 2026-07-30 il Guardiano legge gli ERROR del registro
    ogni giorno e li manda per email (mai i warning, 131 e spesso innocui). E' quella
    differenza che rende il guasto visibile entro 24h invece che mai.

    NB: la chiusura della cassaforte ha gia' una rete a valle -- il Guardiano cerca gli
    escrow su prenotazione rimborsata -- ma solo SE l'altro passo (la marcatura) e' andato a
    buon fine: se falliscono entrambi, la prenotazione non risulta rimborsata e la
    correlazione non scatta. Per questo servono udibili tutti e due.

    VISTO ROSSO: col vecchio `logger.warning` nessuna delle due guardie passa.
    """

    class _Rotto:
        def __getattr__(self, nome):
            def _boom(*a, **k):
                raise RuntimeError("archivio guasto: %s" % nome)
            return _boom

    def _cancella_con(self, componente, rotto):
        b = self._prenota("2026-10-05", "2026-10-07")
        self._webhook(b["riferimento"])                     # pagata: e' il caso che costa
        setattr(self.sys, componente, rotto)
        return self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})

    def test_cassaforte_non_chiusa_e_un_ERRORE_udibile(self):
        with self.assertLogs("core_auto", level="ERROR") as reg:
            s, _ = self._cancella_con("garanzia", self._Rotto())
        unito = " ".join(reg.output).lower()
        self.assertTrue("garanzia" in unito or "cassaforte" in unito,
                        "il guasto della cassaforte non e' udibile: %r" % (reg.output,))

    def test_pendente_non_invalidato_e_un_ERRORE_udibile(self):
        """INIEZIONE CHIRURGICA: si rompe SOLO `marca_da_rimborsare`, non tutto l'archivio.
        Distruggendo l'intero componente falliva prima `info()`, il record restava vuoto e
        quel passo non partiva nemmeno: la prova non toccava la riga da provare. Un test che
        non arriva dove crede e' un finto rosso quanto un finto verde."""
        vero = self.sys.pagamenti_pendenti

        class _SoloQuelPasso:
            def __getattr__(self, nome):
                if nome == "marca_da_rimborsare":
                    def _boom(*a, **k):
                        raise RuntimeError("archivio guasto: marca_da_rimborsare")
                    return _boom
                return getattr(vero, nome)

        with self.assertLogs("core_auto", level="ERROR") as reg:
            s, _ = self._cancella_con("pagamenti_pendenti", _SoloQuelPasso())
        unito = " ".join(reg.output).lower()
        self.assertTrue("pendente" in unito or "link" in unito,
                        "il link di pagamento resta vivo e nessuno lo dice: %r" % (reg.output,))

    def test_una_cancellazione_RIUSCITA_non_scrive_errori(self):
        """Prova di rimozione: sul percorso sano zero ERROR, o l'email del Guardiano
        diventerebbe rumore quotidiano (regola 10)."""
        import logging
        catturati = []

        class _Spia(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    catturati.append(record.getMessage())
        reg = logging.getLogger("core_auto")
        h = _Spia(); reg.addHandler(h); self.addCleanup(lambda: reg.removeHandler(h))
        b = self._prenota("2026-10-15", "2026-10-17")
        self._webhook(b["riferimento"])
        s, _ = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200)
        self.assertEqual(catturati, [], "grida su una cancellazione riuscita: %r" % (catturati,))


class TestLaCancellazioneLasciaTracciaNeiConti(TestCancellazioneMoney):
    """⛔ L'email promette i soldi indietro; i conti non sanno che sono dovuti.

    MISURATO IL 2026-08-08 su banco di prova fedele, 15 prenotazioni vere con Stripe in
    modalita' prova: 13 pagate, 6 cancellate. Per tutte e 6:
        pendente 'rimborsato'  ·  payout 'trattenuto'  ·  tassa 'stornata'  ·  giornale:
        DUE righe (l'incasso e la commissione di quando fu pagata) e NESSUNA riga di
        rimborso. 6 su 6.
    Cioe': la stanza torna libera, l'ospite riceve l'email che gli promette 10 EUR, e
    nella contabilita' non risulta che quei 10 EUR siano dovuti.

    LE DUE STRADE NON SI COMPORTANO ALLO STESSO MODO, ed e' li' il difetto. Quando
    rimborsa l'ADMIN (`fase83._admin_rimborso`) una riga nel giornale viene scritta. Quando
    cancella l'OSPITE col voucher, no. Due cammini verso lo stesso stato, uno dei due muto:
    non e' una scelta di progetto, e' un CABLAGGIO MANCANTE (modo di rompersi n.2).

    PERCHE' LO STESSO `tipo="rimborso"` DELLE ALTRE DUE STRADE, e non un attrezzo piu'
    raffinato. La prima stesura di questa riparazione usava una NOTA DI CREDITO, che in
    astratto e' piu' corretta: alla cancellazione il denaro non e' ancora uscito (il
    rimborso e' manuale), e nel modello dei conti `rimborso` significa «uscito».
    ⛔ Ma `fase177.aggrega_dac7` aggrega per host SOLO i tipi che conosce, e `rimborso` e'
    uno di quelli; `nota_credito` no. Con la nota, la STESSA cancellazione sarebbe finita
    nel report fiscale dell'host se la faceva l'HOST, e NON se la faceva l'OSPITE: due
    report diversi per lo stesso fatto. **Un'imprecisione uniforme e' meglio di una
    correttezza a macchie**, e allineare le tre strade e' la riparazione, non il contrario.
    La lezione: prima di scegliere l'attrezzo «migliore», si guarda CHI LEGGE il registro.
    """

    def _rimborsi(self, rif):
        return [m for m in self.sys.finanza.movimenti(rif) if m.get("tipo") == "rimborso"]

    def test_UNA_CANCELLAZIONE_PAGATA_LASCIA_LA_RIGA_NEL_GIORNALE(self):
        b = self._prenota("2026-11-05", "2026-11-07")
        rif = b["riferimento"]
        self._webhook(rif)                                   # il cliente HA pagato
        s, canc = self.g("POST", "/api/concierge/cancella",
                         {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, canc)
        promesso = canc["rimborso_cents"]
        self.assertGreater(promesso, 0,
                           "senza rimborso promesso questo test non proverebbe niente")
        righe = self._rimborsi(rif)
        self.assertEqual(
            1, len(righe),
            "cancellazione pagata con %d cents promessi all'ospite e %d righe di rimborso "
            "nel giornale: l'email promette i soldi e la contabilita' non lo sa. Se il "
            "cliente chiede «dov'e' il mio rimborso» non c'e' una lista dove guardare."
            % (promesso, len(righe)))
        self.assertEqual(
            promesso, righe[0]["importo_cents"],
            "la riga non porta la cifra PROMESSA all'ospite: una cifra sbagliata nei "
            "conti e' peggio di nessuna cifra, perche' qualcuno ci si fida")
        self.assertIn(rif, righe[0]["soggetto"],
                      "la riga non dice DI CHI e' il rimborso")

    def test_LE_DUE_CANCELLAZIONI_LASCIANO_LO_STESSO_TIPO_DI_TRACCIA(self):
        """L'invariante che giustifica la scelta dell'attrezzo, e che impedisce a una
        «migliorìa» futura di far divergere di nuovo le due strade.

        Se cancella l'HOST (`fase83` scrive gia' la sua «SCATOLA NERA del RIMBORSO») e se
        cancella l'OSPITE, il fatto e' lo stesso -- soldi dovuti indietro -- e il registro
        che li conta (`aggrega_dac7`) e' lo stesso. Devono quindi lasciare lo STESSO tipo.
        """
        import io
        import os as _os
        percorso = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                 "fase83_server.py")
        with io.open(percorso, encoding="utf-8") as f:
            righe = f.read().splitlines()
        # ⛔ SOLO LE RIGHE ESEGUIBILI. La prima stesura contava anche i commenti, e il
        # commento che spiega questa scelta ne contiene uno: con 3 chiamate vere + 1
        # commento, cancellarne una lasciava il conto a 3 e la guardia taceva. Un
        # controllo che un commento puo' soddisfare non controlla niente.
        vere = [r for r in righe
                if 'tipo="rimborso"' in r and not r.lstrip().startswith("#")]
        self.assertGreaterEqual(
            len(vere), 3,
            "le strade che devono lasciare la riga di rimborso sono TRE (rimborso admin, "
            "cancellazione host, cancellazione ospite) ma le chiamate VERE con "
            "`tipo=\"rimborso\"` sono %d: una di esse e' muta, oppure usa un attrezzo "
            "diverso e finira' in un report fiscale diverso.\n%s"
            % (len(vere), "\n".join("   " + r.strip()[:90] for r in vere)))

    def test_NON_SI_INVENTA_UN_DEBITO_MAI_PROMESSO(self):
        """Prova di rimozione. Una cancellazione su prenotazione MAI pagata non promette
        niente: se scrivesse comunque una nota, ci creeremmo da soli un debito verso
        qualcuno che non ci ha mai dato un euro."""
        b = self._prenota("2026-11-15", "2026-11-17")
        rif = b["riferimento"]
        s, canc = self.g("POST", "/api/concierge/cancella",
                         {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, canc)
        self.assertEqual(0, canc["rimborso_cents"])
        self.assertEqual(
            [], self._rimborsi(rif),
            "riga di rimborso su soldi MAI incassati: un debito inventato dal nulla")

    def test_SE_I_CONTI_SONO_IRRAGGIUNGIBILI_IL_GUARDIANO_LO_SENTE(self):
        """L'ALTRA direzione dell'allarme (regola ferrea 10) e la prova che D19 pretende:
        una difesa si mette alla prova adesso, non il giorno del disastro. Qui il libro dei
        conti viene rotto a mano e si esige DUE cose insieme:
          · la cancellazione RIESCE lo stesso -- i conti sono la scatola nera, non devono
            mai rompere un movimento di denaro gia' avvenuto;
          · il registro GRIDA con un ERROR che NOMINA la prenotazione, perche' fase186:263
            legge solo gli ERROR: un warning qui sarebbe un `pass` scritto piu' lungo.
        """
        import logging
        catturati = []

        class _Spia(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    catturati.append(record.getMessage())

        reg = logging.getLogger("core_auto")
        h = _Spia()
        reg.addHandler(h)
        self.addCleanup(lambda: reg.removeHandler(h))

        def _esplode(**kw):
            raise RuntimeError("libro dei conti irraggiungibile")

        originale = self.sys.finanza.movimento
        self.sys.finanza.movimento = _esplode
        self.addCleanup(setattr, self.sys.finanza, "movimento", originale)

        b = self._prenota("2026-11-25", "2026-11-27")
        rif = b["riferimento"]
        self._webhook(rif)
        s, canc = self.g("POST", "/api/concierge/cancella",
                         {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, "un guasto dei CONTI ha rotto la cancellazione: %r" % (canc,))
        self.assertGreater(canc["rimborso_cents"], 0)
        gridati = [m for m in catturati if "RIMBORSO DOVUTO NON REGISTRATO" in m]
        self.assertEqual(
            1, len(gridati),
            "i conti erano irraggiungibili e nessuno ha gridato: l'ospite ha in mano una "
            "promessa scritta e noi non abbiamo l'obbligazione da nessuna parte. "
            "ERROR catturati: %r" % (catturati,))
        self.assertIn(rif, gridati[0],
                      "l'allarme non nomina la prenotazione: chi lo legge domani non sa "
                      "su quale rimborso intervenire")

    def test_UN_REPLAY_NON_SCRIVE_DUE_RIGHE(self):
        """Stesso principio di `test_replay_cancellazione_non_conia_crediti`: il doppio
        click, o il tentativo ripetuto, non deve raddoppiare un'obbligazione di denaro.
        Qui l'idempotenza viene dall'`evento_id` 'rimborso:<rif>' di `fase177.movimento`."""
        b = self._prenota("2026-11-20", "2026-11-22")
        rif = b["riferimento"]
        self._webhook(rif)
        self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        righe = self._rimborsi(rif)
        self.assertEqual(1, len(righe),
                         "due cancellazioni hanno prodotto %d righe di rimborso: il "
                         "debito verso l'ospite e' raddoppiato" % len(righe))


class TestLaPenaleGiaPresaDallaRiga(_ConIlBanco):
    """Voce 463: l'host aveva una penale di 60,00 (ha cancellato un'altra prenotazione) e se l'è
    presa la riga del bonifico di questa. Poi l'ospite di questa cancella. Il conto a mano sta in
    testa a `test_credito_host_e_soldi_divisi`."""

    def test_uguale_o_piu_grande_della_quota(self):
        """A metà all'host tocca 189,00 col credito. Penale di 189,00: non parte niente e i conti sono
        pari. Penale di 240,00: niente bonifico e 51,00 di penale restano scoperti, e si dice."""
        for prezzo_dell_altra, mancano in ((31500, None), (40000, "51,00")):
            with self.subTest(mancano=mancano):
                h, rif, voucher = self.con_penale(5000, "moderata", prezzo_dell_altra)
                with self.ascolta("PENALE COMPENSATA OLTRE") as dette:
                    self.cancella(voucher)
                    self.giro()
                self.assertEqual(([], None, 2500), (self.partiti(rif), self.riga(rif), self.credito(h)))
                self.assertEqual(0 if mancano is None else 1, len(dette), dette)
                if mancano:
                    self.assertIn(mancano, dette[0].replace(".", ","))
                    # voce 466: e se la penale era gia' annullata, che cosa si corregge
                    self.assertIn("togliere questa cifra dalla riga «stornoND-", dette[0])

    def test_cancella_gratis_e_la_penale_scoperta_si_dice(self):
        """All'ospite torna tutto, anche i 60,00 con cui la penale risultava pagata."""
        h, rif, voucher = self.con_penale(5000, "flessibile")
        with self.ascolta("PENALE COMPENSATA") as dette:
            self.cancella(voucher)
        self.assertEqual((None, 5000, 1), (self.riga(rif), self.credito(h), len(dette)), dette)
        self.assertRegex(dette[0], r"mancano \D{0,4}60[.,]00")
        self.assertIn("togliere questa cifra dalla riga «stornoND-", dette[0])

    def test_chi_cancella_gratis_non_si_ferma_se_il_giornale_non_si_legge(self):
        """All'host non va niente, quindi non c'è niente da calcolare: l'ospite non aspetta per un
        conto che non lo riguarda."""
        for lettura in ("movimenti", "compensato_su_payout"):
            with self.subTest(lettura=lettura):
                _h, rif, voucher = self.dal_pagamento("cancella flessibile", 5000)
                with mock.patch.object(self.sis.finanza, lettura,
                                       side_effect=sqlite3.OperationalError("chiuso")):
                    self.cancella(voucher)
                self.giro()
                self.assertEqual((None, []), (self.riga(rif), self.partiti(rif)))
                self.assertEqual("rimborsato", self.sis.pagamenti_pendenti.info(rif)["stato"])
                self.assertEqual(40000, self.somme(rif).get("rimborso"))

    def test_il_giornale_illeggibile_ferma_la_cancellazione_e_poi_si_finisce(self):
        """Voce 463 c: senza giornale non si sa se una penale ha già usato la riga del bonifico. A
        scriverla piena la penale tornava all'host per sempre, anche col giornale riaperto un attimo
        dopo. Ci si ferma prima dei soldi; la finisce l'ospite che ripreme, o il giro orario, con la
        stessa cifra e una sola email all'ospite, che non parte finché ci si ferma."""
        lettere, vera = [], self.router._email_cancellazione

        def email(rif, reso, *a, **k):
            lettere.append(reso)
            return vera(rif, reso, *a, **k)
        self.router._email_cancellazione = email
        for politica, giusto, torna, reso in (("moderata", 12900, 2500, 20000), ("rigida", 31800, 0, 0)):
            for lettura, riprende in (("movimenti", "ospite"), ("compensato_su_payout", "giro")):
                with self.subTest(politica=politica, lettura=lettura):
                    h, rif, voucher = self.con_penale(5000, politica)
                    prima = self.riga(rif)
                    lettere.clear()
                    with mock.patch.object(self.sis.finanza, lettura,
                                           side_effect=sqlite3.OperationalError("chiuso")):
                        with self.ascolta("CANCELLAZIONE A META'") as dette:
                            s, c = self.b.g("POST", "/api/concierge/cancella", {"voucher_token": voucher})
                        self.giro()
                    self.assertEqual((503, prima, [], []), (s, self.riga(rif), self.partiti(rif), lettere), c)
                    self.assertEqual(1, len(dette), "ci si ferma e nessuno lo dice")
                    self.assertIn("OperationalError: chiuso", dette[0], "si dice che ci si ferma, non perché")
                    if riprende == "ospite":
                        self.cancella(voucher)
                    else:
                        with mock.patch("time.time", return_value=time.time() + 3 * 3600):
                            self.giro()
                    self.giro()
                    self.cancella(voucher)              # e chi preme ancora non cambia più niente
                    self.assertEqual(([giusto], torna, [reso]),
                                     (self.partiti(rif), self.credito(h), lettere))


if __name__ == "__main__":
    unittest.main(verbosity=2)
