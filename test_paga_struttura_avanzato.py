"""
PAGA IN STRUTTURA — test AVANZATI (angoli DIVERSI, high-signal, carta bianca del fondatore).

Non ripetono l'happy-path gia' coperto (e2e/p0/cablaggio): colpiscono angoli nuovi dove
si nascondono i bug veri:
  1. MULTI-VALUTA: l'intero flusso in yen (JPY, 0 decimali) -> gli importi restano coerenti,
     non si perde mai, la penale resta in yen.
  2. ANTI-FRODE: un voucher MANOMESSO (anticipo/saldo gonfiati) viene RIFIUTATO (la firma
     protegge gli importi) -> niente rimborso/penale su numeri falsi.
  3. IDEMPOTENZA: doppia cancellazione della stessa prenotazione -> penale UNA volta sola.
  4. CONFINE PENALE MULTI-NOTTE (voce 316): la penale della politica dell'host, col tetto di UNA
     notte esatta (non il totale, non la media arrotondata male) su 3 e 7 notti; con una notte
     sola vale la politica (flessibile il giorno stesso: meta').
  5. CONSERVAZIONE END-TO-END (oracolo): book -> paga -> cancella -> penale; ogni centesimo e'
     contabilizzato (l'ospite paga X, noi teniamo Y, l'host prende Z, niente sparisce o nasce).
"""
import json
import os
import shutil
import tempfile
import time
import unittest

import fase85_pagamenti_stripe as _stripe
import fase183_carta_offsession as _carta_mod
import fase188_paga_struttura as PS
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256

WH = "whsec_adv"
_BODIES = []
_DECLINE = [False]
_CARTA_MODE = ["ok"]          # 'ok'|'declined'|'sca'|'timeout'|'scaduta'
_CHARGE_COUNT = [0]
import threading as _thr
_CHARGE_LOCK = _thr.Lock()


def _fake_stripe(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    _BODIES.append(body.decode() if isinstance(body, (bytes, bytearray)) else str(body))
    return {"url": "https://checkout.stripe.com/c/" + secrets.token_hex(4),
            "id": "cs_" + secrets.token_hex(4)}


def _fake_carta(metodo, url, body, headers):
    if metodo == "GET" and "/checkout/sessions/" in url:
        return {"customer": "cus_x", "payment_intent": "pi_x"}
    if metodo == "GET" and "/payment_intents/" in url:
        return {"payment_method": "pm_x"}
    if metodo == "POST" and url.endswith("/payment_intents"):
        with _CHARGE_LOCK:
            _CHARGE_COUNT[0] += 1
        m = _CARTA_MODE[0]
        if m == "timeout":
            raise RuntimeError("stripe timeout")                      # rete giu' a meta'
        if m == "declined" or _DECLINE[0]:
            return {"error": {"code": "card_declined"}}
        if m == "scaduta":
            return {"error": {"code": "expired_card"}}
        if m == "sca":
            return {"error": {"code": "authentication_required",
                              "payment_intent": {"id": "pi_sca"}}}
        return {"status": "succeeded", "id": "pi_c"}
    return {}


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._o1 = _stripe.ProviderStripe._fetch_reale
        cls._o2 = _carta_mod.ProviderCarta._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_stripe)
        _carta_mod.ProviderCarta._fetch_reale = staticmethod(_fake_carta)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._o1
        _carta_mod.ProviderCarta._fetch_reale = cls._o2

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        del _BODIES[:]
        _DECLINE[0] = False
        _CARTA_MODE[0] = "ok"
        _CHARGE_COUNT[0] = 0
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
            commissione_bps=1000, psp_bps=0, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok", stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")
        _, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@a.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.tok = c["token"]

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    @staticmethod
    def oggi(fuso="Europe/Rome"):
        # t1 (23/10/2026): «oggi» nel fuso dell'ALLOGGIO (citta' «Roma» -> Europe/Rome), non
        # della macchina: fra le 22:00 e le 24:00 UTC il giorno d'arrivo a Roma e' gia' finito
        # (fase59._fine_giorno_arrivo) e un arrivo «oggi» preso in UTC tornava date_passate.
        import datetime
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(fuso)).date()

    def pubblica(self, slug, valuta="EUR", prezzo=30000, giorni_da_oggi=0, giorni_range=40, fuso=""):
        import datetime
        oggi = self.oggi(fuso or "Europe/Rome")
        corpo = {"slug": slug, "titolo": slug, "citta": "Roma", "prezzo_notte_cents": prezzo,
                 "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                 "capacita": 4, "valuta": valuta, "politica_cancellazione": "flessibile"}
        if fuso:
            corpo["fuso"] = fuso
        self.g("POST", "/api/host/pubblica", corpo, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": (oggi + datetime.timedelta(days=giorni_da_oggi)).isoformat(),
                "a": (oggi + datetime.timedelta(days=giorni_range)).isoformat(),
                "unita_totali": 5, "prezzo_netto_cents": prezzo}, {"X-Host-Token": self.tok})

    def prenota(self, slug, ci, co):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@a.it", "modo_pagamento": "in_struttura"})
        self.assertEqual(s, 201, b)
        return q, b

    def webhook(self, rif, cs="cs_adv"):
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": cs, "metadata": {"riferimento": rif}}}})
        return self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                               {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    def dd(self, giorni, notti=1, fuso="Europe/Rome"):
        import datetime
        ci = self.oggi(fuso) + datetime.timedelta(days=giorni)
        return ci.isoformat(), (ci + datetime.timedelta(days=notti)).isoformat()


class TestMultiValuta(_Base):
    def test_flusso_in_yen_coerente_e_non_si_perde(self):
        # JPY: 0 decimali, importi grandi. prezzo 30000 = ¥30.000/notte.
        self.pubblica("casa-jpy", valuta="JPY", prezzo=30000, giorni_da_oggi=5)
        ci, co = self.dd(5, notti=3)
        q, b = self.prenota("casa-jpy", ci, co)
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        self.assertEqual((q.get("valuta") or "").upper(), "JPY")
        # gli importi tornano con fase188 sugli stessi numeri (yen interi).
        # ⛔ `valuta_estera=True` NON e' un dettaglio del test: l'annuncio e' in yen e noi
        # incassiamo in euro, quindi Stripe deve CONVERTIRE e aggiunge il 2% (misurato il
        # 2026-08-10 sull'API vera: la commissione torna in due voci separate). Prima del
        # 2026-08-10 `calcola` non aveva nemmeno un modo per saperlo, e la copertura carta
        # restava sotto costo. Qui si chiede l'atteso ESATTAMENTE come lo chiede la
        # produzione: se le due strade divergessero, questa riga diventerebbe rossa.
        atteso = PS.calcola(q["totale_cents"], q["notti"], q["commissione_cents"],
                            base_servizio_cents=q["prezzo_guest_cents"], valuta_estera=True)
        self.assertEqual(b["anticipo_online_cents"], atteso["anticipo_online_cents"])
        self.assertEqual(b["saldo_in_loco_cents"], atteso["saldo_in_loco_cents"])
        # INVARIANTE soldi anche in yen: anticipo + saldo == totale, quanto online
        self.assertEqual(b["anticipo_online_cents"] + b["saldo_in_loco_cents"],
                         q["totale_cents"])
        # il link addebita l'anticipo in valuta jpy
        ant = [x for x in _BODIES if "in_struttura" in x][-1]
        self.assertIn("currency%5D=jpy", ant)
        # non si perde: l'anticipo copre Stripe peggiore anche in yen, CONVERSIONE COMPRESA
        # (3,25% carta + 2% cambio + fisso). ⚠️ Limite dichiarato: lo yen ha 0 decimali, e
        # la quota fissa di Stripe non e' 25 unita' in JPY -- qui e' una stima prudente per
        # eccesso, non una fattura.
        self.assertGreater(
            b["anticipo_online_cents"] - (25 + b["anticipo_online_cents"] * 525 // 10000), 0,
            "in yen l'anticipo non copre Stripe con la conversione")

    def test_penale_in_yen_e_una_notte(self):
        self.pubblica("casa-jpy2", valuta="JPY", prezzo=30000, giorni_da_oggi=0)
        ci, co = self.dd(0, notti=3)                # il giorno stesso: meta' del totale, tetto una notte
        q, b = self.prenota("casa-jpy2", ci, co)
        self.webhook(b["riferimento"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        pen = c.get("penale_struttura") or {}
        self.assertTrue(pen.get("applicata"), pen)
        self.assertEqual(pen.get("importo_cents"), q["prezzo_guest_cents"] // 3, "penale != una notte (yen)")


class TestAntiFrode(_Base):
    def test_voucher_manomesso_rifiutato(self):
        # gonfiare l'anticipo nel voucher per farsi rimborsare di piu' -> la FIRMA lo rifiuta
        self.pubblica("casa-fr", giorni_da_oggi=5)
        ci, co = self.dd(5, notti=2)
        q, b = self.prenota("casa-fr", ci, co)
        vt = b["voucher_token"]
        # manomissione: cambio un carattere nel token firmato
        rotto = vt[:-3] + ("aaa" if vt[-3:] != "aaa" else "bbb")
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": rotto})
        self.assertNotEqual(s, 200, "un voucher manomesso NON deve cancellare/rimborsare: %s" % (c,))

    def test_doppia_cancellazione_penale_una_volta_sola(self):
        # idempotenza: due cancellazioni della stessa prenotazione -> UN solo addebito penale
        self.pubblica("casa-idem", giorni_da_oggi=0)
        ci, co = self.dd(0, notti=1)               # il giorno stesso -> penale
        q, b = self.prenota("casa-idem", ci, co)
        self.webhook(b["riferimento"])
        s1, c1 = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        s2, c2 = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s1, 200); self.assertEqual(s2, 200)
        # la 2a cancellazione e' un replay ('gia_cancellata'): NON riaddebita la penale
        applicate = [x for x in (c1, c2) if (x.get("penale_struttura") or {}).get("applicata")]
        self.assertEqual(len(applicate), 1, "una penale sola su doppia cancellazione: %s %s" % (c1, c2))
        self.assertEqual(_CHARGE_COUNT[0], 1, "la carta si addebita una volta sola")
        self.assertIn(c2.get("stato"), ("gia_cancellata", "cancellata"))


class TestPenaleMultiNotte(_Base):
    def _penale(self, notti):
        slug = "casa-mn%d" % notti
        self.pubblica(slug, giorni_da_oggi=0)
        ci, co = self.dd(0, notti=notti)           # il giorno stesso
        q, b = self.prenota(slug, ci, co)
        self.webhook(b["riferimento"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        pen = c.get("penale_struttura") or {}
        self.assertTrue(pen.get("applicata"), pen)
        self.assertLess(pen["importo_cents"], q["prezzo_guest_cents"],
                        "penale >= totale su %d notti: sbagliato" % notti)
        return pen["importo_cents"], q["prezzo_guest_cents"]

    def test_mai_piu_di_una_notte_su_3_notti(self):
        penale, prezzo = self._penale(3)
        self.assertEqual(penale, prezzo // 3)

    def test_mai_piu_di_una_notte_su_7_notti(self):
        penale, prezzo = self._penale(7)
        self.assertEqual(penale, prezzo // 7)

    def test_una_notte_sola_paga_quello_che_dice_la_politica(self):
        # flessibile, il giorno stesso: si trattiene meta', che e' meno della notte
        penale, prezzo = self._penale(1)
        self.assertEqual(penale, prezzo // 2)


class TestConservazioneE2E(_Base):
    def test_ogni_centesimo_contabilizzato(self):
        # ORACOLO: dopo book->paga (in struttura), i conti tornano al centesimo.
        self.pubblica("casa-cons", giorni_da_oggi=5)
        ci, co = self.dd(5, notti=4)
        q, b = self.prenota("casa-cons", ci, co)
        r = PS.calcola(q["totale_cents"], q["notti"], q["commissione_cents"],
                       base_servizio_cents=q["prezzo_guest_cents"])
        # 1) quello che l'ospite paga in tutto = totale soggiorno, quanto online
        self.assertEqual(r["ospite_paga_totale_cents"], q["totale_cents"])
        # 2) anticipo (online, nostro) + saldo (in loco, host) = tutto quello che paga l'ospite
        self.assertEqual(b["anticipo_online_cents"] + b["saldo_in_loco_cents"],
                         r["ospite_paga_totale_cents"])
        # 3) l'host prende ESATTAMENTE il saldo (niente giro storto)
        self.assertEqual(r["host_incassa_cents"], b["saldo_in_loco_cents"])
        # 4) noi teniamo commissione + servizio; il gateway copre (e supera) il costo Stripe -> mai in perdita
        self.assertEqual(r["noi_incassiamo_cents"], r["commissione_cents"] + r["fee_cents"])
        stripe_peggiore = 25 + b["anticipo_online_cents"] * 325 // 10000
        self.assertGreater(b["anticipo_online_cents"] - stripe_peggiore, 0, "in perdita end-to-end")
        # 5) niente e' negativo, niente sparisce
        self.assertGreaterEqual(r["host_incassa_cents"], 0)
        self.assertGreaterEqual(b["saldo_in_loco_cents"], 0)


class TestFusoOrario(_Base):
    """Fusi opposti a cavallo del giorno: la penale conta i giorni all'arrivo nel fuso
    dell'ALLOGGIO, non del server. Politica flessibile: il giorno prima non si paga niente, il
    giorno stesso si'. Atteso calcolato indipendentemente con zoneinfo."""

    def _prova_fuso(self, fuso, giorni):
        import datetime
        slug = "casa-tz-%s-%d" % (fuso.split("/")[-1].lower(), giorni)
        self.pubblica(slug, giorni_da_oggi=0, fuso=fuso)
        # GML compito 21 (c): range e arrivo dallo stesso «oggi», quello dell'alloggio
        ci, co = self.dd(giorni, notti=1, fuso=fuso)
        arrivo = datetime.date.fromisoformat(ci)
        # zoneinfo e' stdlib (3.9+): deve esserci. Niente skip (sarebbe una zona cieca): se
        # manca e' un difetto d'ambiente vero, e vogliamo vederlo, non nasconderlo.
        giorni_prima = (arrivo - self.oggi(fuso)).days     # limite ALTO: `now` PRIMA del flusso
        q, b = self.prenota(slug, ci, co)
        if b.get("modo_pagamento") != "in_struttura":
            self.fail("prenotazione non in_struttura: setup rotto")
        self.webhook(b["riferimento"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        giorni_dopo = (arrivo - self.oggi(fuso)).days      # limite BASSO: `now` DOPO il flusso
        applicata = bool((c.get("penale_struttura") or {}).get("applicata"))
        # Il motore conta i giorni a un istante FRA questi due. Se la mezzanotte dell'alloggio
        # passa in mezzo, i due differiscono e valgono tutt'e due le decisioni: non e' un salto
        # (vietato da test_suite_senza_zone_cieche), si pretende che la decisione sia
        # GIUSTIFICATA da un giorno della finestra. Un difetto di FUSO sposta di un giorno intero
        # e resta ROSSO. Il confine esatto e' in TestConfineDelGiornoEsatto.
        self.assertIn(applicata, {giorni_prima == 0, giorni_dopo == 0},
                      "fuso %s ci=%s: penale applicata=%s con %d-%d giorni all'arrivo -> il motore "
                      "sbaglia il fuso" % (fuso, ci, applicata, giorni_dopo, giorni_prima))

    def test_estremo_est_domani(self):
        self._prova_fuso("Pacific/Kiritimati", 1)     # UTC+14

    def test_estremo_ovest_domani(self):
        self._prova_fuso("Pacific/Honolulu", 1)       # UTC-10

    def test_estremo_est_oggi(self):
        self._prova_fuso("Pacific/Kiritimati", 0)

    def test_estremo_ovest_oggi(self):
        self._prova_fuso("Pacific/Honolulu", 0)

    def test_istante_checkin_e_fuso_aware(self):
        # unit: la stessa data in due fusi opposti da istanti diversi (~24h di scarto)
        from fase83_server import _istante_checkin
        a = _istante_checkin("2026-09-10", "Pacific/Kiritimati")
        b = _istante_checkin("2026-09-10", "Pacific/Honolulu")
        self.assertIsNotNone(a); self.assertIsNotNone(b)
        self.assertGreater(abs(a - b) / 3600.0, 20, "i due fusi opposti dovrebbero distare ~24h")


class TestArrotondamenti(_Base):
    def test_penale_di_una_notte_arrotonda_per_difetto(self):
        # prezzo NON divisibile per le notti: il tetto (prezzo//notti) arrotonda per DIFETTO
        # e non supera mai una notte piena; penale*notti <= prezzo (mai addebito gonfiato).
        for prezzo, notti in ((10000, 3), (99999, 7), (10001, 2), (12345, 5)):
            slug = "casa-rnd-%d-%d" % (prezzo, notti)
            self.pubblica(slug, prezzo=prezzo, giorni_da_oggi=0)
            ci, co = self.dd(0, notti=notti)
            q, b = self.prenota(slug, ci, co)
            self.webhook(b["riferimento"])
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
            self.assertEqual(s, 200, c)
            pen = c.get("penale_struttura") or {}
            self.assertTrue(pen.get("applicata"), pen)
            atteso = q["prezzo_guest_cents"] // notti
            self.assertEqual(pen["importo_cents"], atteso, "arrotondamento penale sbagliato")
            self.assertLessEqual(pen["importo_cents"] * notti, q["prezzo_guest_cents"],
                                 "penale*notti > prezzo: addebito gonfiato dall'arrotondamento")

    def test_valuta_zero_decimali_penale_intera(self):
        # JPY: la penale e' un intero di yen, mai frazione
        self.pubblica("casa-jpy-rnd", valuta="JPY", prezzo=10000, giorni_da_oggi=0)
        ci, co = self.dd(0, notti=3)
        q, b = self.prenota("casa-jpy-rnd", ci, co)
        self.webhook(b["riferimento"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        pen = c.get("penale_struttura") or {}
        self.assertTrue(pen.get("applicata"), pen)
        self.assertEqual(pen["importo_cents"], q["prezzo_guest_cents"] // 3)
        self.assertIsInstance(pen["importo_cents"], int)


class TestRaceConcorrente(_Base):
    def test_cancellazioni_concorrenti_penale_una_sola(self):
        # 8 thread cancellano LA STESSA prenotazione insieme: 1 sola cancellazione vera,
        # 1 sola penale addebitata, zero crash, zero doppio addebito.
        self.pubblica("casa-race", giorni_da_oggi=0)
        ci, co = self.dd(0, notti=1)
        q, b = self.prenota("casa-race", ci, co)
        self.webhook(b["riferimento"])
        vt = b["voucher_token"]
        esiti = []
        lock = _thr.Lock()

        def worker():
            try:
                s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
                with lock:
                    esiti.append((s, c.get("stato"), bool((c.get("penale_struttura") or {}).get("applicata"))))
            except Exception as e:
                with lock:
                    esiti.append(("EXC", str(e), False))

        ths = [_thr.Thread(target=worker) for _ in range(8)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(len(esiti), 8)
        self.assertFalse(any(s == "EXC" for s, _, _ in esiti), "crash in concorrenza: %s" % esiti)
        penali = sum(1 for _, _, p in esiti if p)
        self.assertLessEqual(penali, 1, "penale applicata piu' di una volta in concorrenza")
        self.assertLessEqual(_CHARGE_COUNT[0], 1, "carta addebitata piu' di una volta in concorrenza")


class TestResilienzaCarta(_Base):
    def _cancella_tardiva(self):
        self.pubblica("casa-res", giorni_da_oggi=0)
        ci, co = self.dd(0, notti=1)
        q, b = self.prenota("casa-res", ci, co)
        self.webhook(b["riferimento"])
        return self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})

    def test_carta_scaduta(self):
        _CARTA_MODE[0] = "scaduta"
        s, c = self._cancella_tardiva()
        self.assertEqual(s, 200, "carta scaduta non deve rompere la cancellazione")
        self.assertFalse((c.get("penale_struttura") or {}).get("applicata"))
        self.assertEqual(c.get("date_liberate"), True)

    def test_carta_richiede_autenticazione_sca(self):
        _CARTA_MODE[0] = "sca"
        s, c = self._cancella_tardiva()
        self.assertEqual(s, 200)
        self.assertFalse((c.get("penale_struttura") or {}).get("applicata"),
                         "SCA (richiede_azione) NON e' un incasso riuscito")

    def test_timeout_stripe_durante_addebito(self):
        _CARTA_MODE[0] = "timeout"                 # il fetch SOLLEVA a meta'
        s, c = self._cancella_tardiva()
        self.assertEqual(s, 200, "un timeout Stripe NON deve rompere la cancellazione")
        pen = c.get("penale_struttura") or {}
        self.assertFalse(pen.get("applicata"))


class TestManipolazione(_Base):
    def test_data_passata_non_prenota(self):
        self.pubblica("casa-past", giorni_da_oggi=0)
        ci, co = self.dd(-5, notti=2)              # check-in nel PASSATO
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-past", "check_in": ci, "check_out": co, "party": 2})
        if s == 200 and q.get("quote_token"):
            s2, b2 = self.g("POST", "/api/concierge/book",
                            {"quote_token": q["quote_token"], "email": "x@x.it",
                             "modo_pagamento": "in_struttura"})
            self.assertNotEqual(s2, 201, "una data passata NON deve confermare")
        else:
            self.assertNotEqual(s, 200)

    def test_payload_corrotti_su_cancella_non_crashano(self):
        for bad in (None, {}, {"voucher_token": ""}, {"voucher_token": "xxx.yyy"},
                    {"voucher_token": 12345}, {"voucher_token": "a" * 5000}):
            s, c = self.g("POST", "/api/concierge/cancella", bad)
            self.assertIn(s, (400, 422), "payload corrotto deve dare errore pulito, non 500/crash: %s" % (bad,))

    def test_json_non_valido_su_book(self):
        s, c = self.r.gestisci("POST", "/api/concierge/book", {}, "{non-json!!", {})
        self.assertIn(s, (400, 422))


class TestConfineDelGiornoEsatto(unittest.TestCase):
    """L'OFF-BY-ONE al confine ESATTO della penale (voce 316: non piu' le 24 ore ma la politica
    dell'host e le 48 ore di ripensamento). Sul confine la carta di chi ha disdetto in tempo NON si
    tocca; un passo oltre si entra nel ramo penale, che qui si ferma solo perche' la carta e'
    assente ('carta_non_attiva')."""

    NOW = 1_789_000_000

    def _decisione(self, giorni, **voucher):
        from unittest import mock
        import fase83_server as srv
        router = srv.RouterHTTP.__new__(srv.RouterHTTP)       # istanza minima, senza __init__
        router._sys = object()                               # niente carta/pagamenti_pendenti
        v = dict({"alloggio_id": "x", "check_in": "2026-09-10", "check_out": "2026-09-11",
                  "prezzo_guest_cents": 12000, "valuta": "EUR"}, **voucher)
        with mock.patch("time.time", lambda: float(self.NOW)):
            return srv.RouterHTTP._forse_penale_struttura(
                router, "REF-CONFINE", v, giorni, srv._entro_ripensamento(v) and giorni >= 3)

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"             # feature accesa (dark altrimenti)

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag

    def test_il_giorno_esatto_della_politica_non_paga_e_il_giorno_dopo_si(self):
        for politica, gratis in (("flessibile", 1), ("moderata", 5), ("rigida", 30)):
            with self.subTest(politica):
                self.assertEqual(self._decisione(gratis, politica=politica),
                                 {"applicata": False, "motivo": "nessuna_penale"})
                self.assertEqual(self._decisione(gratis - 1, politica=politica),
                                 {"applicata": False, "motivo": "carta_non_attiva",
                                  "importo_cents": 6000})

    def test_il_ripensamento_vale_fino_a_tre_giorni_esatti_e_quarantott_ore_esatte(self):
        for giorni, eta, motivo in ((3, 48 * 3600, "nessuna_penale"),
                                    (3, 48 * 3600 + 1, "carta_non_attiva"),
                                    (2, 0, "carta_non_attiva")):
            with self.subTest(giorni=giorni, eta=eta):
                self.assertEqual(self._decisione(giorni, politica="non_rimborsabile",
                                                 prenotato_ts=self.NOW - eta)["motivo"], motivo)

    def test_senza_un_prezzo_vero_la_carta_non_si_tocca(self):
        for prezzo in (None, 0, -1, True, "12000"):
            with self.subTest(prezzo=prezzo):
                self.assertEqual(self._decisione(0, prezzo_guest_cents=prezzo)["motivo"],
                                 "prezzo_assente")


if __name__ == "__main__":
    unittest.main(verbosity=2)
