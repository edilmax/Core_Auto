"""
PAGA IN STRUTTURA — FASE 2, flusso end-to-end sul router VERO (Stripe FINTO, mai rete).

Prova, dal book al webhook, che il ramo "in struttura" e' DIVERSO dall'online proprio dove
contano i soldi:
  1. il link creato addebita l'ANTICIPO (fase188), non il totale, e salva la carta;
  2. la prenotazione e' marcata `modo_pagamento=in_struttura` con anticipo/saldo coerenti;
  3. NIENTE escrow di garanzia e NIENTE payout maturato (il saldo lo incassa l'host in loco);
  4. il webhook di pagamento conferma SENZA aprire payout/garanzia;
  5. CONTROLLO online (stessa struttura, senza scelta): apre garanzia E paga il payout ->
     prova che il ramo differenzia davvero (non e' un no-op).
Il gate DARK e' acceso qui (PAGA_STRUTTURA_ATTIVO=1) per provare il comportamento reale.
"""
import contextlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest

import fase83_server
import fase85_pagamenti_stripe as _stripe
import fase86_email
import fase188_paga_struttura as PS
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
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


def _oggi():
    """Il giorno a Roma, dove stanno le case di questo file: il programma conta i giorni
    all'arrivo nel fuso della casa. Preso dal computer (la CI e' in UTC), a Roma passata la
    mezzanotte era ancora ieri, e «tre giorni esatti» diventavano due (28/12)."""
    import datetime
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo("Europe/Rome")).date()


WH = "whsec_ps"
_BODIES = []
_FAIL_ANTICIPO = [False]   # se True, il link ANTICIPO (in_struttura) fallisce -> Stripe giu'


def _fake_fetch(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    b = body.decode() if isinstance(body, (bytes, bytearray)) else str(body)
    _BODIES.append(b)
    if _FAIL_ANTICIPO[0] and "in_struttura" in b:
        return {}          # nessun url -> crea_link_anticipo ritorna None (carta/Stripe giu')
    return {"url": "https://checkout.stripe.com/c/" + secrets.token_hex(4),
            "id": "cs_" + secrets.token_hex(4)}


class TestPagaStrutturaE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        del _BODIES[:]
        _FAIL_ANTICIPO[0] = False
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
            commissione_bps=1000, psp_bps=0, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok",
            stripe_cancel_url="https://x/no", credito_viaggio_attivo=True))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@ps.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.tok, self.hid = c["token"], c["host_id"]
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa", "titolo": "Casa", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 30000, "capacita": 4,
                "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 5, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _prenota(self, ci, co, modo=None):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        payload = {"quote_token": q["quote_token"], "email": "cli@ps.it"}
        if modo:
            payload["modo_pagamento"] = modo
        s, b = self.g("POST", "/api/concierge/book", payload)
        self.assertEqual(s, 201, b)
        return q, b

    def _maturato(self):
        return self.sys.payout.riepilogo(self.hid).get("EUR", {}).get("maturato", 0)

    def _in_attesa_payout(self):
        return self.sys.payout.riepilogo(self.hid).get("EUR", {}).get("in_attesa", 0)

    def _webhook(self, rif, cs="cs_testsession"):
        # include l'id sessione (cs_) cosi' il webhook lo salva -> serve alla penale FASE 3
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": cs, "metadata": {"riferimento": rif}}}})
        return self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                               {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    # ── il ramo in struttura ────────────────────────────────────────────────
    def test_book_in_struttura_marca_e_calcola(self):
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        atteso = PS.calcola(q["totale_cents"], q["notti"], q["commissione_cents"])
        self.assertEqual(b["anticipo_online_cents"], atteso["anticipo_online_cents"])
        self.assertEqual(b["saldo_in_loco_cents"], atteso["saldo_in_loco_cents"])
        self.assertTrue(b.get("payment_url"), "manca il link anticipo")

    def test_link_addebita_anticipo_e_salva_carta(self):
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        atteso = PS.calcola(q["totale_cents"], q["notti"], q["commissione_cents"])
        # NB: prenota crea (e poi scarta) anche il link online full-total; _forse_paga_struttura
        # lo SOSTITUISCE con l'anticipo. Isolo il link ANTICIPO (quello che usa l'ospite) dal
        # marcatore in_struttura e verifico su QUELLO che addebita l'anticipo, non il totale.
        ant = [x for x in _BODIES if "in_struttura" in x]
        self.assertEqual(len(ant), 1, "atteso esattamente un link anticipo")
        ant = ant[0]
        self.assertIn(f"unit_amount%5D={atteso['anticipo_online_cents']}", ant)     # anticipo
        self.assertNotIn(f"unit_amount%5D={q['totale_cents']}", ant)                # non il totale
        self.assertIn("setup_future_usage%5D=off_session", ant)                     # carta salvata
        self.assertIn(f"saldo_cents%5D={atteso['saldo_in_loco_cents']}", ant)       # saldo nei metadata

    def _ripeti_book(self, q):
        return self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it",
                       "modo_pagamento": "in_struttura"})

    def test_VA1_doppio_clic_ridà_la_stessa_pagina_dell_anticipo_non_del_totale(self):
        # 2 minuti, difetto B (11/11): la pagina e' UNA per prenotazione, quella salvata col
        # blocco (lo spazzino chiude quella); prima se ne rifaceva una nuova a ogni clic.
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)            # premessa
        anticipi = len([x for x in _BODIES if "in_struttura" in x])
        self.assertEqual(anticipi, 1, "PREMESSA: una pagina dell'anticipo")
        s, b2 = self._ripeti_book(q)
        self.assertEqual(s, 201, b2)
        self.assertEqual(b2.get("payment_url"), b["payment_url"], b2)
        self.assertEqual(len([x for x in _BODIES if "in_struttura" in x]), anticipi,
                         "nessuna pagina dell'anticipo nuova al doppio clic")

    def _togli_pagina_salvata(self, rif):
        """Un blocco salvato PRIMA del difetto B (11/11) non ha la sua pagina."""
        import sqlite3
        corpo = json.loads(self.sys.pagamenti_pendenti.info(rif)["corpo_json"])
        self.assertTrue(corpo.pop("payment_url", None), "PREMESSA: la pagina era salvata")
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()

    def test_VA1_blocco_senza_pagina_salvata_doppio_clic_rifà_l_anticipo(self):
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)            # premessa
        self._togli_pagina_salvata(b["riferimento"])
        chieste = []
        self.sys.stripe.crea_sessione_anticipo = lambda d: (
            chieste.append(d), {"url": "https://anticipo", "id": "cs_anticipo"})[1]
        s, b2 = self._ripeti_book(q)
        self.assertEqual(s, 201, b2)
        self.assertEqual(b2.get("payment_url"), "https://anticipo", b2)
        # F3 (11/11): il numero della pagina e' roba del server, all'ospite non esce mai
        self.assertNotIn("stripe_cs", b2)
        self.assertEqual([d["anticipo_cents"] for d in chieste], [b["anticipo_online_cents"]])
        self.assertEqual(chieste[0]["saldo_cents"], b["saldo_in_loco_cents"])
        self.assertEqual(chieste[0]["riferimento"], b["riferimento"])

    def test_VA1_blocco_senza_pagina_salvata_senza_link_anticipo_non_ridà_il_totale(self):
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        self._togli_pagina_salvata(b["riferimento"])
        self.sys.stripe.crea_sessione_anticipo = lambda d: None
        s, b2 = self._ripeti_book(q)
        self.assertEqual(s, 503, b2)
        self.assertNotIn("payment_url", b2)

    def test_VA1_doppio_clic_online_resta_com_era(self):
        q, b = self._prenota("2026-09-05", "2026-09-08")
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura", b)         # premessa
        def non_deve(d):
            raise AssertionError("link anticipo chiesto per una prenotazione online")
        self.sys.stripe.crea_link_anticipo = non_deve
        self.sys.stripe.crea_sessione_anticipo = non_deve
        s, b2 = self.g("POST", "/api/concierge/book",
                       {"quote_token": q["quote_token"], "email": "cli@ps.it"})
        self.assertEqual(s, 201, b2)
        self.assertTrue(b2.get("payment_url"), b2)

    def test_in_struttura_NON_apre_escrow_ne_payout(self):
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        rif = b["riferimento"]
        # nessun escrow di garanzia aperto (lo stato "aperto" reale e' 'in_garanzia')
        gz = self.sys.garanzia.stato(rif) or {}
        self.assertNotEqual(gz.get("stato"), "in_garanzia",
                            "REGRESSIONE: garanzia aperta su paga-in-struttura")
        # nessun payout (ne' maturato ne' in attesa): il saldo non passa da noi
        self.assertEqual(self._maturato(), 0, "REGRESSIONE: payout maturato su paga-in-struttura")
        self.assertEqual(self._in_attesa_payout(), 0, "REGRESSIONE: payout in attesa su in-struttura")
        # il webhook conferma SENZA aprire nulla
        s, _ = self._webhook(rif)
        self.assertEqual(s, 200)
        self.assertEqual(self._maturato(), 0, "REGRESSIONE: payout maturato dopo webhook in-struttura")
        gz2 = self.sys.garanzia.stato(rif) or {}
        self.assertNotEqual(gz2.get("stato"), "in_garanzia")

    # ── il CONTROLLO online (prova che il ramo differenzia) ──────────────────
    def test_online_apre_escrow_e_paga_payout(self):
        q, b = self._prenota("2026-09-10", "2026-09-13")   # niente modo -> ONLINE
        rif = b["riferimento"]
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura")
        s, _ = self._webhook(rif)
        self.assertEqual(s, 200)
        self.assertGreater(self._maturato(), 0,
                           "l'online DEVE maturare il payout (se no il test non differenzia)")
        self.assertEqual(self.sys.garanzia.stato(rif).get("stato"), "in_garanzia")

    def test_LA_DECISIONE_sui_soldi_si_osserva_DIRETTAMENTE(self):
        """OSSERVABILE FORTE: quale RAMO e' stato preso, non cosa risulta alla fine.

        NATO DA UN MUTANTE SOPRAVVISSUTO IN CI il 2026-07-31 (40 uccisi su 41). Il guasto
        simulato era l'inversione della riga che decide il denaro a valle in
        `fase83_server._finalizza`:

            if corpo.get("modo_pagamento") != "in_struttura":     ->     == "in_struttura"

        cioe': l'online NON apre piu' la cassaforte e NON registra il payout (l'host non
        viene pagato), e il paga-in-struttura trattiene un saldo che non abbiamo incassato.
        Una protezione sui soldi rovesciata.

        PERCHE' NESSUNO LO VEDEVA (misurato, non dedotto): i tre test che qui lo prendono
        guardano lo STATO FINALE — `payout.riepilogo(...)` e `garanzia.stato(...)`. Ma
        quello stato lo possono produrre DUE strade diverse: la finalizzazione della
        prenotazione **e** il webhook di pagamento. Su questo computer la seconda strada non
        arriva in fondo e il buco si vede; sul runner Linux della CI arriva, e **copre** il
        ramo mancante: il mutante e' sopravvissuto a tutti e 3 i giri. Un test verde che
        dice soltanto «non ho visto niente» — e per giunta solo su un sistema operativo.
        E' il modo di rompersi n.8 (ambiente diverso) applicato a una GUARDIA.

        Qui invece si guarda la DECISIONE: si sostituiscono i due passi a valle con due
        spie e si pretende che l'online li chiami ENTRAMBI e che l'in-struttura non ne
        chiami NESSUNO. Nessun archivio, nessun webhook, nessuna rete di mezzo: l'esito non
        puo' piu' essere prodotto (ne' mascherato) da un'altra strada, su nessun sistema.
        """
        classe = type(self.r)
        veri = {n: getattr(classe, n) for n in ("_apri_garanzia", "_registra_payout")}
        chiamate = []

        def _spia(nome, vero):
            def _f(zelf, *a, **k):
                chiamate.append(nome)
                return vero(zelf, *a, **k)
            return _f

        for nome, vero in veri.items():
            setattr(classe, nome, _spia(nome, vero))
            self.addCleanup(setattr, classe, nome, vero)

        del chiamate[:]
        self._prenota("2026-09-10", "2026-09-13")                      # ONLINE (niente modo)
        self.assertEqual(sorted(set(chiamate)), ["_apri_garanzia", "_registra_payout"],
                         "PRENOTAZIONE ONLINE: il denaro a valle non e' stato messo in "
                         "sicurezza. Passi eseguiti: %r. Senza cassaforte l'ospite non e' "
                         "protetto e senza payout l'host non viene MAI pagato." % (chiamate,))

        del chiamate[:]
        self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")  # PAGA IN STRUTTURA
        self.assertEqual([], chiamate,
                         "PAGA IN STRUTTURA: eseguiti passi sul denaro che NON abbiamo "
                         "incassato (%r). Il saldo lo prende l'host di persona: trattenere "
                         "una garanzia o maturare un payout su quei soldi e' un debito "
                         "verso l'host nato dal nulla." % (chiamate,))

    def test_dark_off_ignora_la_scelta(self):
        # con la feature SPENTA, modo=in_struttura viene ignorato -> flusso online
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "0"
        q, b = self._prenota("2026-09-20", "2026-09-23", modo="in_struttura")
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura",
                            "DARK ROTTO: in-struttura attivo con feature spenta")

    # ── NEGATIVE TESTING (scenari avversi, regola Anti-Finti-Verdi del fondatore) ──
    def test_link_anticipo_fallito_ripiega_su_online(self):
        # carta/Stripe giu' sul link anticipo -> NON si perde la prenotazione: ripiega ONLINE
        # (il cliente puo' comunque pagare, protetto). Nessun dato perso.
        _FAIL_ANTICIPO[0] = True
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura",
                            "doveva ripiegare online quando il link anticipo fallisce")
        self.assertTrue(b.get("payment_url"), "ripiego online deve avere un link valido")
        # e il ripiego online apre regolarmente escrow+payout al pagamento
        s, _ = self._webhook(b["riferimento"])
        self.assertEqual(s, 200)
        self.assertGreater(self._maturato(), 0, "il ripiego online deve maturare il payout")

    def test_webhook_DUPLICATO_in_struttura_non_raddoppia(self):
        # Stripe ritenta il webhook: il 2o/3o NON deve registrare NULLA di derivato. Per rendere
        # il bug OSSERVABILE pubblico un annuncio CON tassa di soggiorno: se il duplicato
        # chiamasse _riasserisci_incasso, registrerebbe la tassa (che per l'in-struttura incassa
        # l'HOST in loco) + l'incasso del totale. La guardia deve renderlo un NO-OP.
        self.g("POST", "/api/host/pubblica",
               {"slug": "casatax", "titolo": "CasaTax", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 30000, "capacita": 4, "tassa_pp_notte_cents": 200,
                "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casatax", "da": "2026-09-01", "a": "2026-09-30",
                "unita_totali": 3, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casatax", "check_in": "2026-09-05",
                       "check_out": "2026-09-08", "party": 2})
        self.assertGreater(q.get("tassa_soggiorno_cents", 0), 0, "setup: serve una tassa > 0")
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it",
                       "modo_pagamento": "in_struttura"})
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        rif = b["riferimento"]
        for _ in range(3):                                   # Stripe ritenta 3 volte
            s, _ = self._webhook(rif)
            self.assertEqual(s, 200)
        # NIENTE payout maturato E NIENTE tassa registrata da noi (l'host incassa saldo+tassa)
        self.assertEqual(self._maturato(), 0,
                         "REGRESSIONE: payout maturato su in-struttura")
        self.assertEqual(self.sys.tassa_comunale.totale_riscosso("Roma"), 0,
                         "REGRESSIONE: tassa registrata da noi su in-struttura (la incassa l'host)")

    def test_modo_corrotto_trattato_come_online(self):
        # input manipolato/spazzatura nel modo_pagamento -> trattato come ONLINE (solo la
        # stringa esatta 'in_struttura' attiva il ramo). Nessun crash.
        cattivi = ("xyz", "IN_STRUTTURA", "<script>alert(1)</script>", "in_struttura ",
                   " in_struttura", "online", "0", "true")
        for i, cattivo in enumerate(cattivi):
            ci = "2026-09-%02d" % (2 + i * 2)          # date DISTINTE (ogni book blocca la stanza)
            co = "2026-09-%02d" % (3 + i * 2)
            q, b = self._prenota(ci, co, modo=cattivo)
            self.assertNotEqual(b.get("modo_pagamento"), "in_struttura",
                                "modo '%s' NON deve attivare in-struttura" % cattivo)

    # ── FASE 3: cancellazione (anticipo non rimborsabile, mai il prezzo pieno) ──
    def test_cancellazione_in_struttura_NON_rimborsa_il_prezzo_pieno(self):
        # INVARIANTE P0: cancellando un'in-struttura, non si rimborsa MAI il prezzo pieno (mai
        # versato online: da noi e' passato solo l'anticipo). Rimborsarlo = perdita secca nostra.
        q, b = self._prenota("2026-09-05", "2026-09-08", modo="in_struttura")
        vt = b.get("voucher_token")
        self.assertTrue(vt, "manca il voucher_token per cancellare")
        self._webhook(b["riferimento"])                     # anticipo pagato
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, c)
        # cancellazione immediata + arrivo lontano -> ripensamento 48h: si rende al MASSIMO
        # l'anticipo, MAI il prezzo pieno.
        self.assertLessEqual(c.get("rimborso_cents", 0), b["anticipo_online_cents"],
                             "rimborso oltre l'anticipo: si rende denaro mai incassato online")
        self.assertLess(c.get("rimborso_cents", 0), q["totale_cents"],
                        "REGRESSIONE: rimborsato il prezzo pieno su in-struttura")

    def test_cancellazione_in_struttura_fuori_ripensamento_rimborso_zero(self):
        # arrivo VICINO (< 3 giorni) -> niente ripensamento 48h -> l'anticipo NON e' rimborsabile
        # -> rimborso 0 (l'anticipo, fee di servizio, resta nostro). Date dinamiche da oggi.
        import datetime
        oggi = _oggi()
        d_in = (oggi + datetime.timedelta(days=1)).isoformat()
        d_out = (oggi + datetime.timedelta(days=3)).isoformat()
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": d_in, "a": (oggi + datetime.timedelta(days=5)).isoformat(),
                "unita_totali": 2, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        q, b = self._prenota(d_in, d_out, modo="in_struttura")
        # niente skip (sarebbe una zona cieca): con flag on + annuncio che accetta + instant-book,
        # la prenotazione DEVE diventare in_struttura. Se non lo e', e' un difetto, non un caso da saltare.
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        self._webhook(b["riferimento"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(c.get("rimborso_cents", 0), 0,
                         "fuori ripensamento l'anticipo NON e' rimborsabile: rimborso deve essere 0")

    # ── VA2 e AT8 (8/11): cancellazione dell'ospite interrotta dopo la liberazione delle date ──
    def _online_pagata(self):
        import datetime
        oggi = _oggi()
        d_in = (oggi + datetime.timedelta(days=10)).isoformat()
        d_out = (oggi + datetime.timedelta(days=12)).isoformat()
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": d_in, "a": (oggi + datetime.timedelta(days=14)).isoformat(),
                "unita_totali": 2, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        _, b = self._prenota(d_in, d_out)
        self._webhook(b["riferimento"])
        self.assertEqual(self.sys.pagamenti_pendenti.info(b["riferimento"])["stato"], "pagato")
        return b

    def _cancella_che_muore(self, b):
        class _Morto(BaseException):
            pass

        def muore(*a, **k):
            raise _Morto()

        self.r._chiudi_blocco = muore
        try:
            with self.assertRaises(_Morto):
                self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        finally:
            del self.r._chiudi_blocco
        self.assertEqual(self.sys.garanzia.stato(b["riferimento"])["stato"], "in_garanzia")  # premessa

    def _cancella(self, b):
        return self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})

    def test_VA2_il_nuovo_clic_finisce_la_cancellazione_interrotta(self):
        b = self._online_pagata()
        rif = b["riferimento"]
        self._cancella_che_muore(b)
        s, c = self._cancella(b)
        self.assertEqual(s, 200, c)
        self.assertEqual(c["stato"], "cancellata", c)
        self.assertGreater(c["rimborso_cents"], 0, c)
        self.assertEqual(c["credito_viaggio_cents"], 0, c)
        self.assertNotEqual(self.sys.pagamenti_pendenti.info(rif)["stato"], "pagato")
        self.assertNotEqual(self.sys.garanzia.stato(rif)["stato"], "in_garanzia")
        s, c3 = self._cancella(b)
        self.assertEqual((s, c3["stato"]), (200, "gia_cancellata"), c3)

    def test_VA2_finche_e_a_meta_la_garanzia_non_paga_l_host(self):
        b = self._online_pagata()
        rif = b["riferimento"]
        self._cancella_che_muore(b)
        bonifico = self.sys.payout.stato_di(rif)
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + 10 ** 8)
        # niente all'host, e la garanzia RESTA (voce 351, 26/12): 'annullato' gli toglieva anche la
        # sua parte della penale
        self.assertEqual((self.sys.garanzia.stato(rif)["stato"], self.sys.payout.stato_di(rif)),
                         ("in_garanzia", bonifico))
        self.assertNotIn(bonifico, ("in_transito", "pagato"), "PREMESSA: host non ancora pagato")
        self.assertTrue(any("cancellazione_a_meta" in r for r in reg.output), reg.output)
        s, c = self._cancella(b)                                 # e l'ospite puo' ancora finire
        self.assertEqual((s, c["stato"]), (200, "cancellata"), c)
        self.assertGreater(c["rimborso_cents"], 0, c)

    def test_VA2_senza_cancellazione_la_garanzia_si_rilascia(self):
        b = self._online_pagata()
        self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + 10 ** 8)
        self.assertEqual(self.sys.garanzia.stato(b["riferimento"])["stato"], "rilasciato")

    def _pagata_in_ritardo(self):
        import datetime
        oggi = _oggi()
        d_in = (oggi + datetime.timedelta(days=20)).isoformat()
        d_out = (oggi + datetime.timedelta(days=22)).isoformat()
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa", "da": d_in, "a": (oggi + datetime.timedelta(days=24)).isoformat(),
                "unita_totali": 2, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        _, b = self._prenota(d_in, d_out)
        rif = b["riferimento"]
        pp = self.sys.pagamenti_pendenti
        rec = pp.info(rif)
        self.assertTrue(pp.scadi(rif))
        pp.scadenza_finita(rif)    # FB5: lo sweeper vero finisce i passi nello stesso giro
        self.sys.inventario.rilascia(rec["alloggio_id"], rec["check_in"], rec["check_out"],
                                     idem_key=rec["idem_key"])
        self.r._conferma_pagamento(rif)
        self.assertEqual(pp.info(rif)["stato"], "pagato")                       # premessa
        return b

    # ── VA6 e SF1 (8/11): la riga del bonifico dell'host che non nasce deve vedersi ──
    def _errori_registrati(self, fa):
        import fase83_server as _srv
        with mock.patch.object(_srv.logger, "error") as err:
            fa()
        return " ".join(str(c.args[0]) for c in err.call_args_list if c.args)

    def _rifiuta_riga(self, nome):
        vero = getattr(self.sys.payout, nome)
        self.addCleanup(setattr, self.sys.payout, nome, vero)
        setattr(self.sys.payout, nome, lambda *a, **k: False)

    def test_VA6_riga_in_attesa_non_scritta_si_vede(self):
        self._rifiuta_riga("registra_in_attesa")
        self.assertIn("riga_payout_non_scritta", self._errori_registrati(
            lambda: self._prenota("2026-09-05", "2026-09-08")))

    def test_VA6_riga_del_pagamento_tardivo_non_scritta_si_vede(self):
        self._rifiuta_riga("registra_maturato")
        self.assertIn("riga_payout_non_scritta", self._errori_registrati(self._pagata_in_ritardo))

    def test_VA6_riga_scritta_nessun_allarme(self):
        self.assertNotIn("riga_payout_non_scritta", self._errori_registrati(self._pagata_in_ritardo))

    def test_AT8_pagata_in_ritardo_non_risulta_cancellazione_a_meta(self):
        b = self._pagata_in_ritardo()
        self.assertIs(self.r._cancellazione_ospite_a_meta(b["riferimento"]), False)

    def test_AT8_pagata_in_ritardo_si_cancella_davvero_e_libera_le_date(self):
        b = self._pagata_in_ritardo()
        rif = b["riferimento"]
        s, c = self._cancella(b)
        self.assertEqual((s, c["stato"]), (200, "cancellata"), c)
        self.assertGreater(c["rimborso_cents"], 0, c)
        self.assertEqual(self.sys.inventario.stato_blocco("reblock:" + rif), "rilasciato")

    # ── CAMPAGNA SOLDI 8/11 (CP1 e CP2): guardie scritte PRIMA della riparazione (D20) ──
    def _prenota_con_tassa_vicina(self):
        import datetime
        oggi = _oggi()
        d_in = (oggi + datetime.timedelta(days=1)).isoformat()
        d_out = (oggi + datetime.timedelta(days=3)).isoformat()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casatassa", "titolo": "CasaTassa", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 30000, "capacita": 4, "tassa_pp_notte_cents": 200,
                "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casatassa", "da": d_in,
                "a": (oggi + datetime.timedelta(days=5)).isoformat(),
                "unita_totali": 2, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casatassa", "check_in": d_in, "check_out": d_out,
                       "party": 2})
        self.assertEqual(s, 200, q)
        self.assertGreater(q.get("tassa_soggiorno_cents", 0), 0, "premessa: serve una tassa > 0")
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it",
                       "modo_pagamento": "in_struttura"})
        self.assertEqual(s, 201, b)
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        s, _ = self._webhook(b["riferimento"])
        self.assertEqual(s, 200)
        return q, b

    def _righe_rimborso(self, rif):
        return [m for m in self.sys.finanza.movimenti(rif) if m.get("tipo") == "rimborso"]

    def test_CP1_ospite_cancella_la_tassa_mai_incassata_online_non_si_rimborsa(self):
        # La tassa di un'in-struttura la incassa l'host di persona: da noi non e' mai passata.
        _, b = self._prenota_con_tassa_vicina()
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(c.get("rimborso_cents", 0), 0,
                         "promesso un rimborso di una tassa mai incassata online")
        self.assertEqual(self._righe_rimborso(b["riferimento"]), [],
                         "riga di rimborso per soldi mai incassati online")

    def test_CP2_host_cancella_il_rimborso_dovuto_e_l_anticipo_non_il_totale(self):
        # Stripe ha addebitato solo l'anticipo: la riga da restituire non puo' superarlo.
        q, b = self._prenota_con_tassa_vicina()
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": b["riferimento"]},
                      {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, c)
        righe = self._righe_rimborso(b["riferimento"])
        self.assertEqual([int(r["importo_cents"]) for r in righe], [b["anticipo_online_cents"]],
                         "totale %s, anticipo %s: la riga deve valere l'anticipo"
                         % (q["totale_cents"], b["anticipo_online_cents"]))

    def test_AT1_online_la_tassa_resa_all_ospite_non_va_anche_all_host(self):
        # Soggiorno non rimborsabile pagato online: all'ospite torna la tassa, all'host il soggiorno.
        import datetime
        oggi = _oggi()
        d_in = (oggi + datetime.timedelta(days=1)).isoformat()
        d_out = (oggi + datetime.timedelta(days=3)).isoformat()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casanr", "titolo": "CasaNR", "citta": "Roma",
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "prezzo_notte_cents": 30000, "capacita": 4, "tassa_pp_notte_cents": 200,
                "politica_cancellazione": "non_rimborsabile"}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casanr", "da": d_in,
                "a": (oggi + datetime.timedelta(days=5)).isoformat(),
                "unita_totali": 2, "prezzo_netto_cents": 30000}, {"X-Host-Token": self.tok})
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casanr", "check_in": d_in, "check_out": d_out, "party": 2})
        self.assertEqual(s, 200, q)
        tassa = q.get("tassa_soggiorno_cents", 0)
        self.assertGreater(tassa, 0, "premessa: serve una tassa > 0")
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it"})
        self.assertEqual(s, 201, b)
        rif = b["riferimento"]
        s, _ = self._webhook(rif)
        self.assertEqual(s, 200)
        prima = self.sys.garanzia.stato(rif)
        self.assertEqual(prima.get("stato"), "in_garanzia", prima)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(c.get("rimborso_cents", 0), tassa, c)
        dopo = self.sys.garanzia.stato(rif)
        self.assertEqual(int(dopo["host_riceve_cents"]), int(prima["importo_host_cents"]) - tassa,
                         "la tassa e' tornata all'ospite: non puo' andare anche all'host")

    def test_zero_notti_e_date_impossibili_rifiutate(self):
        # 0 notti / date invertite: il preventivo/prenotazione NON deve confermare nulla,
        # a prescindere dal modo di pagamento.
        for ci, co in (("2026-09-10", "2026-09-10"), ("2026-09-12", "2026-09-10")):
            s, q = self.g("POST", "/api/concierge/quote",
                          {"alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
            # o il preventivo e' rifiutato, o il book lo e': mai una prenotazione a 0/neg notti
            if s == 200 and q.get("quote_token"):
                s2, b2 = self.g("POST", "/api/concierge/book",
                                {"quote_token": q["quote_token"], "email": "x@x.it",
                                 "modo_pagamento": "in_struttura"})
                self.assertNotEqual(s2, 201, "0/neg notti NON deve confermare (%s->%s)" % (ci, co))
            else:
                self.assertNotEqual(s, 200)


import fase183_carta_offsession as _carta_mod

_CARTA_CALLS = []
_CARTA_ADDEBITI = []       # (importo chiesto a Stripe, chiave anti-doppio) di ogni addebito
_CARTA_DECLINE = [False]


def _fake_carta_fetch(metodo, url, body, headers):
    _CARTA_CALLS.append((metodo, url))
    if metodo == "POST" and url.endswith("/payment_intents"):
        from urllib.parse import parse_qs
        _CARTA_ADDEBITI.append((int(parse_qs(body.decode())["amount"][0]),
                                headers.get("Idempotency-Key")))
    if metodo == "GET" and "/checkout/sessions/" in url:
        return {"customer": "cus_test", "payment_intent": "pi_test"}
    if metodo == "GET" and "/payment_intents/" in url:
        return {"payment_method": "pm_test"}
    if metodo == "POST" and url.endswith("/payment_intents"):
        if _CARTA_DECLINE[0]:
            return {"error": {"code": "card_declined"}}
        return {"status": "succeeded", "id": "pi_charge"}
    return {}


class _BancoPenaleStruttura(unittest.TestCase):
    """Il banco delle prenotazioni in struttura: sistema vero su file, Stripe finto."""

    TARIFFA = {"psp_bps": 0}
    STRIPE = staticmethod(_fake_fetch)

    @classmethod
    def setUpClass(cls):
        cls._o1 = _stripe.ProviderStripe._fetch_reale
        cls._o2 = _carta_mod.ProviderCarta._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(cls.STRIPE)
        _carta_mod.ProviderCarta._fetch_reale = staticmethod(_fake_carta_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = staticmethod(cls._o1)
        _carta_mod.ProviderCarta._fetch_reale = staticmethod(cls._o2)

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        del _BODIES[:]
        _FAIL_ANTICIPO[0] = False
        _CARTA_DECLINE[0] = False
        del _CARTA_CALLS[:]
        del _CARTA_ADDEBITI[:]
        self.dir = tempfile.mkdtemp()
        d = self.dir
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db", db_finanza=f"{d}/f.db",
            commissione_bps=1000, stripe_secret_key="sk",
            stripe_webhook_secret=WH, stripe_success_url="https://x/ok",
            stripe_cancel_url="https://x/no", **self.TARIFFA))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.r.gestisci("POST", "/api/host/registrazione", {}, json.dumps(
            {"email": "h@ps.it", "password": "password1", "accetta_termini": True,
             "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
             "versione": CONTRATTO_HOST_VERSIONE}), {})
        self.tok, self.hid = c["token"], c["host_id"]
        self._pubblica("casa", "flessibile", 30000)

    def _pubblica(self, slug, politica, prezzo):
        import datetime
        oggi = _oggi()
        self.g("POST", "/api/host/pubblica",
               {"slug": slug, "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": prezzo,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                "capacita": 4, "politica_cancellazione": politica}, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=40)).isoformat(),
                "unita_totali": 5, "prezzo_netto_cents": prezzo}, {"X-Host-Token": self.tok})

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _prenota_paga(self, ci, co, slug="casa"):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it",
                       "modo_pagamento": "in_struttura"})
        self.assertEqual(s, 201, b)
        return q, b

    def _wh(self, rif):
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_pen", "metadata": {"riferimento": rif}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    def _cancella(self, vt):
        return self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})

    def _dates(self, giorni_da_oggi, notti=1):
        import datetime
        oggi = _oggi()
        ci = oggi + datetime.timedelta(days=giorni_da_oggi)
        return ci.isoformat(), (ci + datetime.timedelta(days=notti)).isoformat()


class TestPenaleStrutturaFase3(_BancoPenaleStruttura):
    """PENALE della cancellazione tardiva: modalita' d'errore (carta assente/rifiutata, flag off)
    -> mai un addebito indebito o un crash. Quanto si addebita e a chi va: classe qui sotto."""

    # ── CONFINE ──
    def test_tardiva_sotto_24h_addebita_prima_notte(self):
        ci, co = self._dates(0, notti=1)          # check-in OGGI -> < 24h
        q, b = self._prenota_paga(ci, co)
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        self._wh(b["riferimento"])
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, c)
        pen = c.get("penale_struttura") or {}
        self.assertTrue(pen.get("applicata"), "penale non applicata a <24h: %s" % pen)
        # voce 316: la penale e' quella della politica dell'host (flessibile, il giorno stesso: meta')
        self.assertEqual(pen.get("importo_cents"), q["prezzo_guest_cents"] // 2)
        # e un addebito e' partito davvero sulla carta
        self.assertTrue(any(m == "POST" and u.endswith("/payment_intents") for m, u in _CARTA_CALLS))

    def test_anticipata_oltre_24h_nessuna_penale(self):
        ci, co = self._dates(10, notti=2)         # check-in lontano -> >= 24h
        q, b = self._prenota_paga(ci, co)
        self._wh(b["riferimento"])
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, c)
        pen = c.get("penale_struttura") or {}
        self.assertFalse(pen.get("applicata"), "penale applicata a >=24h: NON deve")
        self.assertFalse(any(m == "POST" and u.endswith("/payment_intents") for m, u in _CARTA_CALLS),
                         "addebito partito a >=24h")

    # ── MODALITA' D'ERRORE ──
    def test_flag_off_nessun_addebito(self):
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"          # serve per creare la prenotazione
        ci, co = self._dates(0, notti=1)
        q, b = self._prenota_paga(ci, co)
        self._wh(b["riferimento"])
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "0"          # feature SPENTA al momento della penale
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, c)
        self.assertIsNone(c.get("penale_struttura"), "dark: nessuna penale a flag spento")
        self.assertFalse(any(m == "POST" and u.endswith("/payment_intents") for m, u in _CARTA_CALLS))

    def test_carta_rifiutata_non_rompe_la_cancellazione(self):
        _CARTA_DECLINE[0] = True
        ci, co = self._dates(0, notti=1)
        q, b = self._prenota_paga(ci, co)
        self._wh(b["riferimento"])
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, "carta rifiutata NON deve rompere la cancellazione: %s" % c)
        pen = c.get("penale_struttura") or {}
        self.assertFalse(pen.get("applicata"), "carta rifiutata: penale non riuscita")
        self.assertEqual(c.get("date_liberate"), True, "le date vanno liberate comunque")

    def test_senza_cs_salvato_nessun_addebito(self):
        # se il webhook non ha salvato il cs_ (nessuna carta recuperabile) -> niente addebito, no crash
        ci, co = self._dates(0, notti=1)
        q, b = self._prenota_paga(ci, co)
        # NB: NON invio il webhook -> nessun cs_ salvato
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, c)
        pen = c.get("penale_struttura")
        # o non applicabile (non pagato) o carta_non_recuperata: mai un addebito
        if pen:
            self.assertFalse(pen.get("applicata"))
        self.assertFalse(any(m == "POST" and u.endswith("/payment_intents") for m, u in _CARTA_CALLS))


_FEE = {"anticipo": 40, "charge": 175}      # quanto si e' preso Stripe sui due pagamenti


def _stripe_che_legge(url, body, headers):
    """Come `_fake_fetch`, ma sa dire l'addebito e la commissione vera di un pagamento."""
    coda = url.rsplit("/", 1)[-1]
    if not body and "/payment_intents/pi_" in url:
        return {"id": coda, "status": "succeeded", "latest_charge": "ch_" + coda[3:]}
    if not body and "/charges/ch_" in url:
        return {"id": coda, "balance_transaction": "txn_" + coda[3:]}
    if not body and "/balance_transactions/txn_" in url:
        return {"id": coda, "fee": _FEE[coda[4:]], "net": 0, "currency": "eur"}
    if not body and "/refunds?" in url:               # voce 414: nessun rimborso su quel pagamento
        return {"object": "list", "data": []}
    return _fake_fetch(url, body, headers)


class _ConnectFinto:
    def __init__(self):
        self.bonifici = []

    def trasferisci(self, acct, importo, valuta, rif, **legame):
        self.bonifici.append((acct, importo, valuta, rif, legame.get("source_transaction")))
        return "tr_%d" % len(self.bonifici)


class _BancoSoldiStruttura(_BancoPenaleStruttura):
    """Tariffa tecnica vera (5% + 0,25), host collegato a Stripe, una casa «rigida» da 100,00."""

    TARIFFA = {"psp_bps": 500, "psp_fisso_cents": 25}
    STRIPE = staticmethod(_stripe_che_legge)

    def setUp(self):
        super().setUp()
        self.connect = self.sys.connect = _ConnectFinto()
        self.sys.registro_host.imposta_stripe_account(self.hid, "acct_h")
        self._pubblica("cento", "rigida", 10000)

    def _evento(self, tipo, oggetto):
        pl = json.dumps({"type": tipo, "data": {"object": oggetto}})
        return self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                               {"Stripe-Signature": firma_di_test(pl, WH, int(time.time()))})

    def _wh(self, rif):
        return self._evento("checkout.session.completed",
                            {"id": "cs_pen", "payment_intent": "pi_anticipo",
                             "metadata": {"riferimento": rif}})

    def _pagata(self, slug="cento", giorni=5, notti=1):
        q, b = self._prenota_paga(*self._dates(giorni, notti), slug=slug)
        self.assertEqual(b.get("modo_pagamento"), "in_struttura", b)
        self.assertEqual(self._wh(b["riferimento"])[0], 200)
        return q, b

    def _cancellata(self, slug="cento", giorni=5, notti=1, entro_48_ore=False):
        q, b = self._pagata(slug, giorni, notti)
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=entro_48_ore):
            s, c = self._cancella(b["voucher_token"])
        self.assertEqual(s, 200, c)
        return b, c

    def _giro(self, giorni):
        """Il giro orario, `giorni` dopo la cancellazione."""
        self.r._matura_penali_struttura(ora_ts=int(time.time()) + giorni * 86400)
        self.r._ritenta_bonifici_fermi()

    def _righe(self, rif):
        return sorted((m["tipo"], m["importo_cents"]) for m in self.sys.finanza.movimenti(rif))


class TestLaPenaleInStrutturaVaAllHost(_BancoSoldiStruttura):
    """Voce 316 (deciso dal fondatore il 25/12/2026): la penale e' la minore fra la politica
    scelta dall'host e una notte; va all'HOST tolta la tariffa tecnica, dopo l'attesa. Prima si
    addebitava la prima notte intera, solo sotto le 24 ore, e i soldi restavano a noi."""

    def test_rigida_dieci_giorni_prima_paga_una_notte_su_tre(self):
        b, c = self._cancellata(giorni=10, notti=3)          # la politica direbbe 150,00
        self.assertEqual(_CARTA_ADDEBITI, [(10000, "penale_struttura:" + b["riferimento"])])
        self.assertEqual(c["penale_struttura"]["importo_cents"], 10000)

    def test_moderata_sei_giorni_prima_non_paga_niente(self):
        self._pubblica("mode", "moderata", 10000)
        self._cancellata(slug="mode", giorni=6)
        self.assertEqual(_CARTA_ADDEBITI, [])

    def test_entro_48_ore_niente_penale_e_l_anticipo_torna(self):
        b, c = self._cancellata(giorni=10, notti=3, entro_48_ore=True)
        self.assertEqual(_CARTA_ADDEBITI, [])
        self.assertEqual(c["rimborso_cents"], b["anticipo_online_cents"])

    def test_entro_48_ore_ma_a_due_giorni_dall_arrivo_la_penale_c_e(self):
        _b, c = self._cancellata(giorni=2, entro_48_ore=True)
        self.assertEqual((len(_CARTA_ADDEBITI), c["rimborso_cents"]), (1, 0))

    def test_entro_48_ore_a_tre_giorni_esatti_niente_penale_e_l_anticipo_torna(self):
        b, c = self._cancellata(giorni=3, entro_48_ore=True)     # il confine: 3 giorni bastano
        self.assertEqual(_CARTA_ADDEBITI, [])
        self.assertEqual(c["rimborso_cents"], b["anticipo_online_cents"])

    def test_nessuno_paga_piu_di_quanto_ha_letto_nel_preventivo(self):
        for politica in ("flessibile", "moderata", "rigida", "non_rimborsabile"):
            with self.subTest(politica):
                slug = "p-" + politica.replace("_", "-")
                self._pubblica(slug, politica, 10000)
                del _CARTA_ADDEBITI[:]
                q, b = self._pagata(slug, giorni=0, notti=3)
                self.assertEqual(self._cancella(b["voucher_token"])[0], 200)
                self.assertEqual([i for i, _k in _CARTA_ADDEBITI],
                                 [q["paga_in_struttura"]["penale_cents"]])

    def test_373_la_regola_si_legge_una_volta_sola_prima_di_liberare_le_date(self):
        """Un voucher di prima non porta la regola. Riletta una seconda volta, a date gia' libere,
        bastava l'archivio occupato e la penale non la prendeva piu' nessuno: ci perdeva l'host."""
        _q, b = self._pagata()
        dati = self.sys.firma.decodifica(b["voucher_token"])
        self.assertEqual(dati.pop("politica"), "rigida", "PREMESSA")
        vera, letture = self.sys.catalogo.politica_cancellazione_di, []

        def legge(slug):
            letture.append(slug)
            if len(letture) > 1:
                raise sqlite3.OperationalError("database is locked")
            return vera(slug)
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(self.sys.catalogo, "politica_cancellazione_di", legge):
            s, c = self._cancella(self.sys.firma.codifica(dati))
        self.assertEqual((s, letture, _CARTA_ADDEBITI),
                         (200, ["cento"], [(10000, "penale_struttura:" + b["riferimento"])]), c)

    def test_all_host_la_penale_meno_la_tariffa_tecnica_dopo_l_attesa(self):
        b, _c = self._cancellata()                            # 100,00 di penale
        rif = b["riferimento"]
        self._giro(PS.ATTESA_PENALE_GIORNI - 1)
        self.assertEqual(self.connect.bonifici, [], "partito prima dell'attesa")
        self.assertEqual(self.sys.payout.info(rif)["stato"], "in_attesa")
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self._giro(PS.ATTESA_PENALE_GIORNI + 2)               # un secondo giro non lo ripaga
        # 100,00 - 5% - 0,25 = 94,75, legato all'addebito della PENALE, non a quello dell'anticipo
        self.assertEqual(self.connect.bonifici, [("acct_h", 9475, "EUR", rif, "ch_charge")])
        self.assertEqual(self.sys.payout.info(rif)["stato"], "in_transito")

    def test_host_senza_stripe_la_penale_resta_da_pagare_a_mano(self):
        self.sys.registro_host.imposta_stripe_account(self.hid, "")
        self._cancellata()
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self.connect.bonifici, [])
        self.assertEqual(self.sys.payout.da_pagare(self.hid, "EUR"), 9475)

    def test_carta_rifiutata_all_host_non_si_promette_niente(self):
        _CARTA_DECLINE[0] = True
        b, c = self._cancellata()
        rif = b["riferimento"]
        self.assertFalse(c["penale_struttura"]["applicata"])
        self.assertIsNone(self.sys.payout.info(rif))
        self.assertIsNone(self.sys.garanzia.stato(rif))
        self.assertNotIn("penale_struttura", [t for t, _i in self._righe(rif)])

    def test_la_banca_contesta_la_penale_il_bonifico_si_ferma(self):
        b, _c = self._cancellata()
        rif = b["riferimento"]
        with self.assertLogs("core_auto", level="ERROR"):
            self._evento("charge.dispute.created",
                         {"id": "dp_pen", "payment_intent": "pi_charge", "amount": 10000,
                          "currency": "eur", "reason": "fraudulent"})
        self.assertEqual(self.sys.payout.info(rif)["stato"], "trattenuto")
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self.connect.bonifici, [])

    def _contestazione(self, tipo, pagamento, stato="needs_response"):
        with self.assertLogs("core_auto", level="ERROR"):
            self.assertEqual(self._evento("charge.dispute." + tipo, {
                "id": "dp_" + pagamento, "payment_intent": pagamento, "amount": 10000,
                "currency": "eur", "reason": "fraudulent", "status": stato})[0], 200)

    def test_contestato_il_solo_anticipo_la_penale_arriva_lo_stesso_all_host(self):
        b, _c = self._cancellata()
        self._contestazione("created", "pi_anticipo")
        self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], "in_attesa")
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual([x[1] for x in self.connect.bonifici], [9475])

    def test_351_l_avviso_non_ancora_gestito_ferma_la_penale_solo_se_e_sul_suo_pagamento(self):
        """Voce 351 (26/12): l'avviso della banca salvato ma non registrato (503, Stripe lo rimanda).
        Sull'anticipo, che e' nostro, la penale dell'host parte; sulla penale aspetta."""
        for nome, pagati in (("anticipo", [9475]), ("penale", [])):
            with self.subTest(nome):
                del self.connect.bonifici[:]
                b, _c = self._cancellata()
                rif, pi = b["riferimento"], "pi_penale_351_" + nome
                self.assertTrue(self.sys.pagamenti_pendenti.segna_blocco(rif, penale_pi=pi))
                corpo = json.loads(self.sys.pagamenti_pendenti.info(rif)["corpo_json"])
                self.assertTrue(corpo.get("stripe_pi"), "PREMESSA: l'anticipo ha il suo pagamento")
                contestato = corpo["stripe_pi"] if nome == "anticipo" else pi
                self.assertTrue(self.sys.eventi_stripe.salva(
                    "evt_351_" + nome, tipo="charge.dispute.created", oggetto_id="dp_351_" + nome,
                    corpo_json=json.dumps({"data": {"object": {"payment_intent": contestato}}})))
                self._giro(PS.ATTESA_PENALE_GIORNI + 1)
                self.assertEqual([x[1] for x in self.connect.bonifici], pagati)
                self.assertTrue(self.sys.eventi_stripe.segna_elaborato("evt_351_" + nome))

    def test_la_banca_ci_da_ragione_sulla_penale_e_l_host_viene_pagato(self):
        """Fermato dalla contestazione, il bonifico non aveva piu' nessuna strada: «Risolvi» vuole
        una garanzia contestata, e questa e' gia' divisa."""
        for stato, pagati in (("lost", []), ("won", [9475]), ("warning_closed", [9475])):
            with self.subTest(stato):
                del self.connect.bonifici[:]
                b, _c = self._cancellata()
                pi = "pi_" + stato                       # ogni penale ha il suo pagamento
                self.assertTrue(self.sys.pagamenti_pendenti.segna_blocco(b["riferimento"],
                                                                         penale_pi=pi))
                self._contestazione("created", pi)
                self._contestazione("closed", pi, stato)
                self._giro(PS.ATTESA_PENALE_GIORNI + 1)
                self.assertEqual([x[1] for x in self.connect.bonifici], pagati)

    def test_vinta_la_contestazione_di_un_altro_pagamento_la_penale_resta_ferma(self):
        """La penale e' ancora contestata: vincere sull'anticipo, o su un pagamento che non e'
        nostro, non la libera, e a Stripe si risponde che l'avviso e' arrivato."""
        b, _c = self._cancellata()
        self._contestazione("created", "pi_charge")
        for altro in ("pi_anticipo", "pi_di_nessuno"):
            self._contestazione("closed", altro, "won")
            self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], "trattenuto", altro)

    def test_una_contestazione_vinta_non_ripaga_un_bonifico_gia_partito_e_tornato(self):
        """Partito, poi tornato indietro da Stripe: anche li' e' 'trattenuto', ma decide una
        persona (`_bonifico_a_mano`)."""
        b, _c = self._cancellata()
        rif = b["riferimento"]
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        with self.assertLogs("core_auto", level="ERROR"):
            self._evento("transfer.reversed", {
                "id": "tr_1", "amount": 9475, "amount_reversed": 9475, "currency": "eur",
                "reversed": True, "metadata": {"riferimento": rif}})
        self._contestazione("closed", "pi_charge", "won")
        self.assertEqual(self.sys.payout.info(rif)["stato"], "trattenuto")

    def test_senza_il_pagamento_della_penale_salvato_nessun_bonifico(self):
        """Sarebbe partito legato all'anticipo, e una contestazione non lo avrebbe fermato."""
        _q, b = self._pagata()
        vera = self.sys.pagamenti_pendenti.segna_blocco
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(self.sys.pagamenti_pendenti, "segna_blocco",
                                  side_effect=lambda rif, **k: "penale_pi" not in k and vera(rif, **k)), \
                self.assertLogs("core_auto", level="ERROR") as log:
            self._cancella(b["voucher_token"])
        self.assertIn("mancano: penale_pi, garanzia, bonifico |", "\n".join(log.output))
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self.connect.bonifici, [])

    def test_risposta_di_stripe_persa_si_richiede_con_la_stessa_chiave(self):
        """La carta puo' essere gia' stata addebitata: «non riuscita» lasciava l'ospite senza
        saperlo e l'host senza la penale. Con la stessa chiave Stripe non addebita due volte."""
        vera, chiavi = self.sys.carta.addebita, []

        def persa(volte):
            def _addebita(**k):
                chiavi.append(k["idem"])
                return ({"stato": "fallito", "motivo": "eccezione"} if len(chiavi) <= volte
                        else vera(**k))
            return _addebita
        with mock.patch.object(self.sys.carta, "addebita", side_effect=persa(1)):
            b, c = self._cancellata()
        self.assertTrue(c["penale_struttura"]["applicata"], c)
        self.assertEqual(chiavi, ["penale_struttura:" + b["riferimento"]] * 2)
        self.assertEqual(self.sys.payout.info(b["riferimento"])["minori"], 9475)
        del chiavi[:]
        with mock.patch.object(self.sys.carta, "addebita", side_effect=persa(9)), \
                self.assertLogs("core_auto", level="ERROR") as log:
            _b, c = self._cancellata()
        self.assertEqual((len(chiavi), c["penale_struttura"]["applicata"]), (2, False))
        self.assertIn("esito_sconosciuto", "\n".join(log.output))

    def test_una_carta_rifiutata_non_si_ritenta_e_non_e_un_esito_sconosciuto(self):
        _CARTA_DECLINE[0] = True
        with self.assertLogs("core_auto", level="ERROR") as log:
            self._cancellata()
        self.assertEqual(len(_CARTA_ADDEBITI), 1)
        righe = "\n".join(log.output)
        self.assertIn("card_declined", righe)
        self.assertNotIn("esito_sconosciuto", righe)

    def test_le_48_ore_si_guardano_una_volta_sola(self):
        """Scadute fra il rimborso e la penale: anticipo reso e penale addebitata lo stesso."""
        _q, b = self._pagata(giorni=10, notti=3)
        dentro = [True]
        with mock.patch.object(fase83_server, "_entro_ripensamento", side_effect=lambda v: dentro[0]), \
                mock.patch.object(self.r, "_email_cancellazione",
                                  side_effect=lambda *a, **k: dentro.__setitem__(0, False)):
            _s, c = self._cancella(b["voucher_token"])
        self.assertFalse(dentro[0], "premessa: le 48 ore sono scadute a meta'")
        self.assertEqual(c["rimborso_cents"], b["anticipo_online_cents"])
        self.assertEqual(_CARTA_ADDEBITI, [])

    def test_dopo_uno_storno_si_chiede_alla_banca_della_penale_non_dell_anticipo(self):
        """Il bonifico tornato indietro era quello della penale: ripagarlo a mano con la penale
        contestata e' una perdita; con contestato il solo anticipo, che e' nostro, no."""
        for contestato, atteso in (("pi_charge", (409, "contestazione_banca")),
                                   ("pi_anticipo", (200, None))):
            with self.subTest(contestato=contestato):
                b, _c = self._cancellata()
                rif = b["riferimento"]
                self._giro(PS.ATTESA_PENALE_GIORNI + 1)
                self.assertEqual(self.connect.bonifici[-1][1:4], (9475, "EUR", rif), "premessa")
                tid = "tr_%d" % len(self.connect.bonifici)
                with self.assertLogs("core_auto", level="ERROR"):
                    self.assertEqual(self._evento("transfer.reversed", {
                        "id": tid, "amount": 9475, "amount_reversed": 9475, "currency": "eur",
                        "reversed": True, "metadata": {"riferimento": rif}})[0], 200)
                self.assertEqual(self.sys.payout.info(rif)["stato"], "trattenuto", "premessa")
                tornato = {"ok": True, "bonifico": {"id": tid, "importo_cents": 9475,
                                                    "valuta": "eur", "stornato": True,
                                                    "stornato_tutto": True}}
                with mock.patch.object(self.connect, "bonifico_di", create=True,
                                       return_value=tornato), \
                        mock.patch.object(self.sys.stripe, "contestazione_di", side_effect=lambda pi, c=contestato: {
                            "ok": True, "contestato": pi == c, "motivo": "",
                            "addebito": True}):
                    s, c = self.r.gestisci("POST", "/api/admin/payout/pagato_a_mano", {},
                                           json.dumps({"riferimento": rif}), {"X-Admin-Key": "ak"})
                self.assertEqual((s, c.get("errore")), atteso, c)

    def test_414_la_penale_resa_dal_cruscotto_non_la_paghiamo_noi_all_host(self):
        """Il gestore rende la penale all'ospite dal sito di Stripe. Alla prima lettura persa il
        bonifico partiva slegato, dal nostro saldo, e il pulsante diceva di farlo dalla banca. Reso
        il solo anticipo, che e' nostro, la penale resta dell'host: dopo un giorno la paga una
        persona, e nessun giro la ripaga."""
        vera, avanti = time.time, [0]
        for reso_su, atteso in (("pi_charge", (409, "fermato_da_una_guardia")),
                                ("pi_anticipo", (200, None))):
            with self.subTest(reso_su=reso_su):
                del self.connect.bonifici[:]
                avanti[0] = 0
                b, _c = self._cancellata()
                rif = b["riferimento"]
                with mock.patch.object(self.sys.stripe, "addebito_di", return_value=""), \
                        mock.patch.object(self.sys.stripe, "rimborsi_di",
                                          side_effect=lambda pi, r=reso_su: {
                                              "ok": True, "in_corso_cents": 0, "motivo": "",
                                              "rimborsato_cents": 10000 if pi == r else 0}), \
                        mock.patch.object(self.connect, "bonifico_di", create=True,
                                          return_value={"ok": True, "bonifico": None}), \
                        mock.patch("time.time", lambda: vera() + avanti[0]):
                    self._giro(PS.ATTESA_PENALE_GIORNI + 1)
                    self.assertEqual((self.connect.bonifici, self.sys.payout.info(rif)["stato"]),
                                     ([], "maturato"), "PENALE PAGATA COI NOSTRI SOLDI")
                    avanti[0] = 24 * 3600 + 60
                    s, c = self.r.gestisci("POST", "/api/admin/payout/pagato_a_mano", {},
                                           json.dumps({"riferimento": rif}), {"X-Admin-Key": "ak"})
                self.assertEqual((s, c.get("errore")), atteso, c)
                if s == 200:
                    self.r._ritenta_bonifici_fermi()  # Stripe torna a rispondere
                    self.assertNotIn(rif, [x[3] for x in self.connect.bonifici], "pagata due volte")

    def test_414_la_penale_resa_in_parte_si_paga_intera_solo_con_la_conferma(self):
        """Il gestore rende 10 euro dei 100 di penale: all'host ne spettano 94,75 e su Stripe ne
        restano 90. La differenza (4,75) la mettiamo noi, ma solo se una persona la conferma."""
        b, _c = self._cancellata()
        rif = b["riferimento"]
        vera = time.time

        def premi(**altro):
            return self.r.gestisci("POST", "/api/admin/payout/pagato_a_mano", {},
                                   json.dumps(dict({"riferimento": rif}, **altro)),
                                   {"X-Admin-Key": "ak"})
        with mock.patch.object(self.sys.stripe, "addebito_di", return_value=""), \
                mock.patch.object(self.sys.stripe, "rimborsi_di", side_effect=lambda pi: {
                    "ok": True, "in_corso_cents": 0, "motivo": "",
                    "rimborsato_cents": 1000 if pi == "pi_charge" else 0}), \
                mock.patch.object(self.connect, "bonifico_di", create=True,
                                  return_value={"ok": True, "bonifico": None}):
            self._giro(PS.ATTESA_PENALE_GIORNI + 1)
            with mock.patch("time.time", lambda: vera() + 24 * 3600 + 60):
                s, c = premi()
                self.assertEqual((409, "ospite_rimborsato_in_parte", 475, 9000, 9475),
                                 (s, c.get("errore"), c.get("nostri_cents"),
                                  c.get("restano_cents"), c.get("importo_cents")), c)
                self.assertEqual("maturato", self.sys.payout.info(rif)["stato"])
                with self.assertLogs("core_auto", level="WARNING") as log:
                    s, c = premi(confermo_nostri_cents=475)
                self.assertEqual((200, 9475), (s, c.get("importo_cents")), c)
            self.r._ritenta_bonifici_fermi()
        self.assertEqual([], self.connect.bonifici, "pagata due volte")
        self.assertIn("4.75 EUR", [r for r in log.output if "la differenza la mettiamo noi" in r
                                   and rif in r][0])

    def test_chi_cancella_legge_nella_sua_lingua_quanto_gli_e_stato_addebitato(self):
        """La pagina diceva solo «Cancellata. Rimborso 0.00 EUR»: l'addebito della penale lo si
        scopriva dalla banca, che e' il modo in cui nasce una contestazione."""
        for lingua in ("it", "en", "es", "fr", "de", "pt", "ja", "zh"):
            with self.subTest(lingua), \
                    mock.patch.object(self.r, "_lang_da_voucher", return_value=lingua):
                _b, c = self._cancellata()
                testo = c["penale_struttura"]["testo"]
                self.assertIn(self.r._fmt_importo(10000, "EUR"), testo)
                self.assertTrue(testo.startswith(
                    fase83_server.ETICHETTE_UI["v_penale"][lingua].split("{")[0]), testo)
        self.assertEqual(len(set(fase83_server.ETICHETTE_UI["v_penale"].values())), 8)
        _CARTA_DECLINE[0] = True
        _b, c = self._cancellata()
        self.assertNotIn("testo", c["penale_struttura"], "carta rifiutata: niente da dire")

    def test_l_email_di_cancellazione_dice_la_penale_addebitata(self):
        """L'email diceva solo «non è previsto rimborso»: chi non guarda la pagina scopriva la
        penale dalla banca. Carta rifiutata o 48 ore: niente penale, e l'email non la nomina."""
        frase = fase83_server.ETICHETTE_UI["v_penale"]["it"].split("{")[0]
        for rifiutata, entro_48_ore, attesa in ((False, False, 1), (True, False, 0),
                                                (False, True, 0)):
            _CARTA_DECLINE[0] = rifiutata
            with self.subTest(rifiutata=rifiutata, entro_48_ore=entro_48_ore), \
                    mock.patch.object(self.r, "_lang_da_voucher", return_value="it"), \
                    mock.patch.object(self.r, "_email_bg") as posta:
                _b, c = self._cancellata(giorni=10, entro_48_ore=entro_48_ore)
                email = [a.args for a in posta.call_args_list
                         if a.args[1] == fase86_email.oggetto("c_ogg", "it")]
                self.assertEqual(len(email), 1, posta.call_args_list)
                self.assertEqual(email[0][2].count(frase), attesa, email[0][2])
                if attesa:
                    self.assertIn(c["penale_struttura"]["testo"], email[0][2])

    def test_l_email_di_cancellazione_porta_ancora_il_credito_viaggio(self):
        b, _c = self._cancellata()
        with mock.patch.object(self.r, "_email_bg") as posta:
            for credito in (900, None):
                self.r._email_cancellazione(b["riferimento"], 0, "EUR", credito, "PENALE-X",
                                            sbloccato=False)
        con, senza = [a.args[2] for a in posta.call_args_list]
        self.assertEqual([("9.00 EUR" in t, "PENALE-X" in t) for t in (con, senza)],
                         [(True, True), (False, True)])

    def test_un_host_a_cui_dobbiamo_una_penale_non_si_cancella(self):
        """Anche mentre la banca decide: se ci da' ragione, quei soldi partono verso di lui."""
        self._cancellata()
        for passo in ("in_attesa", "trattenuto"):
            with self.subTest(passo):
                s, c = self.g("POST", "/api/admin/cancella_attivita", {"host_id": self.hid},
                              {"X-Admin-Key": "ak"})
                self.assertEqual((s, c.get("obblighi")),
                                 (409, {"payout_dovuto": {"EUR": 9475}}), c)
            self._contestazione("created", "pi_charge")

    def test_una_penale_arrivata_in_banca_all_host_non_e_da_recuperare(self):
        """Il giro orario gridava «da recuperare» su ogni penale pagata: qualcuno avrebbe ripreso
        all'host soldi suoi. Oltre la quota della garanzia grida ancora."""
        for quota, attesi in ((9475, 0), (9474, 1)):
            b, _c = self._cancellata()
            rif = b["riferimento"]
            self._giro(PS.ATTESA_PENALE_GIORNI + 1)
            self.connect.stato_versamento = lambda _a, _r: {"stato": "arrivato"}
            vero = self.sys.garanzia.stato
            with self.subTest(quota), mock.patch.object(
                    self.sys.garanzia, "stato",
                    side_effect=lambda r, vero=vero, quota=quota: dict(
                        vero(r), host_riceve_cents=quota)), \
                    self.assertLogs("core_auto", level="INFO") as log:
                self.assertEqual(self.r._segui_bonifici_in_viaggio(), 1)
            self.assertEqual(self.sys.payout.info(rif)["stato"], "pagato")
            self.assertEqual("\n".join(log.output).count("da recuperare"), attesi, log.output)

    def test_il_costo_non_scritto_non_fa_pagare_l_host_due_volte(self):
        """Il bonifico era gia' pronto e l'ERROR diceva «vanno completati a mano»: pagato a mano,
        e una settimana dopo di nuovo dal giro orario."""
        _q, b = self._pagata()
        vero = self.sys.finanza.esiste_evento

        def esiste(evento):
            if evento.startswith("costo_gateway:penale:"):
                raise RuntimeError("libro occupato")
            return vero(evento)
        with mock.patch.object(self.sys.finanza, "esiste_evento", esiste), \
                mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                self.assertLogs("core_auto", level="ERROR") as log:
            self._cancella(b["voucher_token"])
        self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], "in_attesa")
        testo = "\n".join(log.output)
        self.assertNotIn("PENALE NON CONSEGNATA", testo)
        self.assertIn("COSTO DELLA PENALE NON SCRITTO", testo)
        self.assertIn("RuntimeError: libro occupato", testo)

    def test_venti_cancellazioni_insieme_una_penale_e_un_bonifico(self):
        _q, b = self._pagata()
        rif, via, esiti = b["riferimento"], threading.Barrier(20), []

        def clic():
            via.wait()
            esiti.append(self._cancella(b["voucher_token"])[0])
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False):
            fili = [threading.Thread(target=clic) for _ in range(20)]
            for f in fili:
                f.start()
            for f in fili:
                f.join()
        self.assertEqual(esiti, [200] * 20)
        self.assertEqual(_CARTA_ADDEBITI, [(10000, "penale_struttura:" + rif)])
        via = threading.Barrier(20)

        def giro():
            via.wait()
            self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        fili = [threading.Thread(target=giro) for _ in range(20)]
        for f in fili:
            f.start()
        for f in fili:
            f.join()
        self.assertEqual([x[1] for x in self.connect.bonifici], [9475])
        self.assertEqual([i for t, i in self._righe(rif) if t == "penale_struttura"], [10000])

    def test_il_guardiano_tace_su_una_penale_in_attesa_e_su_una_pagata(self):
        """Un bonifico all'host su una prenotazione cancellata, qui, e' giusto: un allarme ogni
        giorno insegnerebbe a ignorarli tutti."""
        import fase182_riconciliazione as ric
        import fase186_guardiano as guardiano
        b, _c = self._cancellata()
        soldi = {"bonifico_fermo", "payout_orfano", "payout_su_rimborsata", "escrow_su_rimborsata",
                 "escrow_bloccato", "bonifico_a_mano_mai_confermato", "controllo_cieco"}
        for passo in ("in_attesa", "in_transito"):
            with self.subTest(passo), mock.patch.object(ric, "riconcilia", return_value={"ok": True}):
                self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], passo)
                trovate = guardiano.scansiona(self.sys)["anomalie"]
                self.assertEqual(soldi & set(trovate), set(), trovate)
            self._giro(PS.ATTESA_PENALE_GIORNI + 1)

    def test_l_attesa_e_sette_giorni_esatti(self):
        b, _c = self._cancellata()
        ts = [r["ts"] for r in self.sys.payout.tutti(stato="in_attesa")
              if r["prenotazione_id"] == b["riferimento"]][0]
        scade = ts + PS.ATTESA_PENALE_GIORNI * 86400
        self.assertEqual(self.r._matura_penali_struttura(ora_ts=scade - 1), 0)
        self.assertEqual(self.r._matura_penali_struttura(ora_ts=scade), 1)
        self.assertEqual(self.r._matura_penali_struttura(ora_ts=scade), 0)

    def test_matura_solo_la_garanzia_divisa_per_una_penale(self):
        """Servono tutte e due: garanzia chiusa E chiusa per una penale. Con una sola il giro
        renderebbe pagabile all'host un bonifico deciso da altri, o non ancora deciso."""
        b, _c = self._cancellata()
        rif, dopo = b["riferimento"], int(time.time()) + (PS.ATTESA_PENALE_GIORNI + 1) * 86400
        for stato, motivo in (("risolto", "cancellazione:" + rif),
                              ("bloccato", "penale_struttura:" + rif)):
            with self.subTest(stato=stato), mock.patch.object(
                    self.sys.garanzia, "stato", return_value={"stato": stato, "motivo": motivo}):
                self.assertEqual(self.r._matura_penali_struttura(ora_ts=dopo), 0)
                self.assertEqual(self.sys.payout.info(rif)["stato"], "in_attesa")
        self.assertEqual(self.r._matura_penali_struttura(ora_ts=dopo), 1)       # la penale vera si'

    def test_il_giro_non_matura_quello_che_l_ospite_online_non_ha_ancora_pagato(self):
        self._pubblica("online", "rigida", 10000)
        s, q = self.g("POST", "/api/concierge/quote", dict(
            zip(("check_in", "check_out"), self._dates(5)), alloggio_id="online", party=2))
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it"})
        self.assertEqual((s, self.sys.payout.info(b["riferimento"])["stato"]), (201, "in_attesa"), b)
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], "in_attesa")

    def test_una_penale_che_inciampa_non_ferma_le_altre_e_grida(self):
        rifs = [self._cancellata()[0]["riferimento"] for _ in range(2)]
        vero, inciampa = self.sys.garanzia.stato, []

        def stato(rif):
            if not inciampa:
                inciampa.append(rif)
                raise RuntimeError("archivio occupato")
            return vero(rif)
        with mock.patch.object(self.sys.garanzia, "stato", stato), \
                self.assertLogs("core_auto", level="ERROR") as log:
            self.assertEqual(self.r._matura_penali_struttura(
                ora_ts=int(time.time()) + 8 * 86400), 1)
        self.assertIn("PENALE NON MATURATA", "\n".join(log.output))
        self.assertIn("RuntimeError: archivio occupato", "\n".join(log.output))
        self.assertEqual(sorted(self.sys.payout.info(r)["stato"] for r in rifs),
                         ["in_attesa", "maturato"])

    def test_la_tariffa_sulla_penale_segue_la_moneta_dell_annuncio(self):
        """Stripe converte e prende di piu' (7%), e la sua quota fissa e' in euro: 0,25 si scrive
        nella moneta dell'annuncio. Senza il cambio del giorno resta la cifra in euro."""
        self.sys.concierge._psp_bps_estera = 700
        for quota, netto in ((400, 8900), (None, 9275)):
            _q, b = self._pagata()            # il cambio manca solo dopo: senza, non si prenota
            with self.subTest(quota=quota), \
                    mock.patch.object(self.r, "_valuta_estera", return_value=True), \
                    mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                    mock.patch.object(self.sys.concierge, "_fisso_nella_valuta", return_value=quota):
                self._cancella(b["voucher_token"])
                self.assertEqual(self.sys.payout.info(b["riferimento"])["minori"], netto)

    def test_una_penale_mangiata_dalla_tariffa_non_apre_un_bonifico_da_zero(self):
        for penale, netto in ((10, None), (26, None), (27, 1)):
            rif = self._pagata()[1]["riferimento"]
            with self.subTest(penale=penale):
                self.r._penale_all_host(rif, {"alloggio_id": "cento", "valuta": "EUR"}, self.hid,
                                        penale, "pi_charge")
                p = self.sys.payout.info(rif)
                self.assertEqual(p and p["minori"], netto)
                self.assertEqual(self.sys.garanzia.stato(rif) is None, netto is None)
                # la tariffa non prende mai piu' della penale
                self.assertIn(("commissione", penale - (netto or 0)), self._righe(rif))
        rif = self._pagata()[1]["riferimento"]
        with mock.patch.object(self.sys.pagamenti_pendenti, "segna_blocco", return_value=False), \
                self.assertLogs("core_auto", level="ERROR") as log:
            self.r._penale_all_host(rif, {"alloggio_id": "cento", "valuta": "EUR"}, self.hid, 26, "pi")
        self.assertIn("mancano: penale_pi |", "\n".join(log.output), "niente bonifico da rimpiangere")

    def test_una_scrittura_che_manca_grida_col_suo_nome_e_la_cancellazione_risponde(self):
        for archivio, funzione, esito, nome in (
                ("pagamenti_pendenti", "segna_blocco", False, "penale_pi, garanzia, bonifico"),
                ("finanza", "movimento", None, "penale_struttura, commissione"),
                ("garanzia", "chiudi_proporzionale", {"ok": False}, "garanzia"),
                ("payout", "registra_in_attesa", False, "bonifico")):
            _q, b = self._pagata()
            vera = getattr(getattr(self.sys, archivio), funzione)

            def guasta(*a, _vera=vera, _esito=esito, **k):
                # la decisione dell'ospite si scrive prima (voce 351): senza, non si comincia
                return _vera(*a, **k) if "cancellazione_decisa" in k else _esito
            with self.subTest(nome), \
                    mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                    mock.patch.object(getattr(self.sys, archivio), funzione, guasta), \
                    self.assertLogs("core_auto", level="ERROR") as log:
                s, c = self._cancella(b["voucher_token"])
                self.assertEqual((s, c["penale_struttura"]["applicata"]), (200, True), c)
                righe = [r for r in log.output if "scritture_mancanti" in r]
                self.assertEqual(len(righe), 1, log.output)
                self.assertIn("mancano: %s |" % nome, righe[0])

    def test_se_la_consegna_all_host_esplode_l_ospite_legge_lo_stesso_l_addebito(self):
        _q, b = self._pagata()
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(self.r, "_penale_all_host", side_effect=RuntimeError("x")), \
                self.assertLogs("core_auto", level="ERROR") as log:
            s, c = self._cancella(b["voucher_token"])
        self.assertEqual((s, c["penale_struttura"]["applicata"],
                          c["penale_struttura"]["importo_cents"]), (200, True, 10000), c)
        self.assertIn("passo_esploso", "\n".join(log.output))
        self.assertIn("RuntimeError: x", "\n".join(log.output), "senza il punto del guasto non si ripara")

    def test_la_moneta_della_penale_e_quella_dell_annuncio_dappertutto(self):
        _q, b = self._pagata()
        rif = b["riferimento"]
        v = dict(self.sys.firma.decodifica(b["voucher_token"]), valuta="USD")
        c = self.r._forse_penale_struttura(rif, v, 5, False)
        self.assertIn(self.r._fmt_importo(10000, "USD"), c["testo"])
        self.assertEqual(self.sys.payout.info(rif)["valuta"], "USD")
        self.assertEqual({m["valuta"] for m in self.sys.finanza.movimenti(rif)
                          if ":penale:" in m["evento_id"] and m["tipo"] == "commissione"
                          or m["tipo"] == "penale_struttura"}, {"USD"})

    def test_il_costo_della_penale_si_chiede_una_volta_e_nella_moneta_di_stripe(self):
        rif, costo = "REF-COSTO", {"ok": True, "fee_cents": 175, "valuta": "eur", "motivo": ""}
        with mock.patch.object(self.sys.stripe, "commissione_effettiva", return_value=costo) as chiesto:
            for _ in range(2):
                self.r._costo_della_penale(rif, "pi_x", self.hid, "USD")
            self.assertEqual(chiesto.call_count, 1)
            self.assertEqual([(m["tipo"], m["importo_cents"], m["valuta"].upper())
                              for m in self.sys.finanza.movimenti(rif)], [("costo_gateway", 175, "EUR")])
            with mock.patch.object(self.sys, "finanza", None):
                self.r._costo_della_penale("REF-ALTRO", "pi_y", self.hid, "EUR")
            self.assertEqual(chiesto.call_count, 1, "senza libro non c'e' dove scriverlo")

    def test_senza_un_archivio_il_giro_delle_penali_non_esplode(self):
        for archivio in ("payout", "garanzia"):
            with self.subTest(archivio), mock.patch.object(self.sys, archivio, None):
                self.assertEqual(self.r._matura_penali_struttura(), 0)

    def test_il_giro_orario_matura_le_penali_e_poi_paga_anche_se_un_passo_prima_esplode(self):
        """Il collegamento: il giro vive dentro `servi()`, quindi si eseguono i suoi primi passi,
        presi dal sorgente vero, con un router finto. Voce 351 (26/12): in mezzo si finiscono le
        cancellazioni a meta', PRIMA dei bonifici fermi (una garanzia gia' divisa con la riga
        ancora piena pagherebbe l'host per intero). Voce 457: il freno PRIMA di tutti."""
        import ast
        with open(fase83_server.__file__, encoding="utf-8") as f:
            albero = ast.parse(f.read())
        tick = [n for n in ast.walk(albero)
                if isinstance(n, ast.FunctionDef) and n.name == "_tick_garanzia"]
        ciclo = [n for n in tick[0].body if isinstance(n, ast.While)][0]
        # fra < >: la copertura cerca su disco ogni altro nome e si ferma se non lo trova
        passi = compile(ast.Module(body=ciclo.body[:4], type_ignores=[]), "<giro>", "exec")
        ordine = ["_freno_ai_bonifici", "_matura_penali_struttura",
                  "_finisci_cancellazioni_a_meta", "_ritenta_bonifici_fermi"]
        for rotto in (None, ordine[0], ordine[1], ordine[2]):
            router = mock.Mock()
            if rotto:
                getattr(router, rotto).side_effect = RuntimeError("passo fermo")
            with self.assertLogs("core_auto", level="INFO") as log:
                fase83_server.logger.info("premessa")
                exec(passi, {"router": router,  # noqa: S102 -- il sorgente nostro, letto qui sopra
                             "logger": fase83_server.logger})  # nosec B102
            self.assertEqual([c[0] for c in router.method_calls], ordine)
            self.assertEqual("RuntimeError: passo fermo" in "\n".join(log.output), bool(rotto))
            self.assertEqual("ERROR" in [x.levelname for x in log.records], bool(rotto))

    def test_il_registro_dice_quale_pagamento_e_contestato_e_dov_e_il_bonifico(self):
        for pagamento, giorni, detto in (
                ("pi_anticipo", 0, "solo_anticipo_penale_non_toccata"),
                ("pi_charge", 0, "garanzia_fermata"),
                ("pi_charge", PS.ATTESA_PENALE_GIORNI + 1, "bonifico_gia_partito")):
            with self.subTest(detto):
                b, _c = self._cancellata()
                pi = pagamento
                if pagamento == "pi_charge":             # ogni penale ha il suo pagamento
                    pi = "pi_" + detto
                    self.sys.pagamenti_pendenti.segna_blocco(b["riferimento"], penale_pi=pi)
                self._giro(giorni)
                with self.assertLogs("core_auto", level="ERROR") as log:
                    self.r._contestazione_carta({"id": "dp_" + detto, "payment_intent": pi,
                                                 "amount": 1, "currency": "eur"})
                self.assertIn("sottocodice: %s |" % detto, "\n".join(log.output))

    def test_senza_tariffa_tecnica_non_manca_nessuna_scrittura(self):
        _q, b = self._pagata()
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(self.sys.concierge, "_psp_bps", 0), \
                mock.patch.object(self.sys.concierge, "_psp_fisso", 0), \
                mock.patch.object(self.sys.concierge, "_fisso_nella_valuta", return_value=0), \
                self.assertLogs("core_auto", level="WARNING") as log:
            self._cancella(b["voucher_token"])
        self.assertEqual(self.sys.payout.info(b["riferimento"])["minori"], 10000)
        self.assertNotIn("scritture_mancanti", "\n".join(log.output))

    def test_quali_risposte_di_stripe_lasciano_il_dubbio_sull_addebito(self):
        for motivo, volte in (("eccezione", 2), ("risposta_non_valida", 2), ("processing", 2),
                              ("api_error", 2), ("idempotency_key_in_use", 2), ("http_503", 2),
                              # il primo tentativo puo' aver addebitato, poi Stripe e' occupato
                              ("rate_limit", 2), ("lock_timeout", 2),
                              ("http_402", 1), ("expired_card", 1), ("requires_action", 1)):
            with self.subTest(motivo), \
                    mock.patch.object(self.sys.carta, "addebita",
                                      return_value={"stato": "fallito", "motivo": motivo}) as carta, \
                    self.assertLogs("core_auto", level="ERROR") as log:
                self._cancellata()
                self.assertEqual(carta.call_count, volte)
                self.assertEqual("esito_sconosciuto" in "\n".join(log.output), volte == 2)

    def test_una_penale_dovuta_e_non_presa_grida(self):
        """L'host ci perde la penale e nessun giro la riprova: senza un ERROR non lo sa nessuno.
        Quando di penale non ce n'e', silenzio."""
        def errori(prepara, **come):
            _q, b = self._pagata()
            with prepara, mock.patch.object(fase83_server, "_entro_ripensamento", **come), \
                    self.assertLogs("core_auto", level="ERROR") as log:
                fase83_server.logger.error("METRO")      # assertLogs vuole almeno una riga
                s, c = self._cancella(b["voucher_token"])
            self.assertEqual((s, _CARTA_ADDEBITI), (200, []), c)
            return [r for r in log.output if "METRO" not in r]
        for codice, guasto in (
                ("carta_non_recuperata", mock.patch.object(
                    self.sys.carta, "dettagli_pagamento_da_sessione", return_value=None)),
                ("carta_non_attiva", mock.patch.object(self.sys, "carta", None)),
                ("blocco_globale", mock.patch.object(
                    self.r, "_transazioni_bloccate", return_value=True)),
                ("passo_esploso", mock.patch.object(PS, "penale_cents", side_effect=ValueError))):
            with self.subTest(codice):
                righe = errori(guasto, return_value=False)
                self.assertEqual(len(righe), 1, righe)
                self.assertIn("PENALE STRUTTURA non riuscita", righe[0])
                self.assertIn("codice: " + codice, righe[0])
                self.assertEqual("Traceback" in righe[0], codice == "passo_esploso")   # dove
        with mock.patch.object(PS, "penale_cents", return_value=0) as nessuna:
            self.assertEqual(errori(contextlib.nullcontext(), return_value=False), [])
            self.assertEqual(nessuna.call_args[1], {"entro_ripensamento": False})   # e' passata di li'

    def test_penale_vinta_e_registro_fermo_stripe_ritenta(self):
        b, _c = self._cancellata()
        self._contestazione("created", "pi_charge")
        chiusa = {"id": "dp_pi_charge", "payment_intent": "pi_charge", "amount": 10000,
                  "currency": "eur", "status": "won"}
        for guasto in ({"return_value": False}, {"side_effect": RuntimeError("fermo")}):
            with mock.patch.object(self.sys.payout, "riallinea_maturato", **guasto), \
                    self.assertLogs("core_auto", level="WARNING") as log:
                self.assertEqual(self._evento("charge.dispute.closed", chiusa)[0], 503)
            self.assertIn("penale_vinta_ferma", "\n".join(log.output))
            self.assertEqual("RuntimeError: fermo" in "\n".join(log.output), "side_effect" in guasto)
        # la prenotazione non si legge: non e' «nessuna penale», e Stripe non lo ridirebbe piu'
        for stato, atteso in (("won", 503), ("lost", 200)):
            with mock.patch.object(self.sys.pagamenti_pendenti, "per_payment_intent",
                                   side_effect=RuntimeError("occupato")), \
                    self.assertLogs("core_auto", level="ERROR"):
                self.assertEqual(self._evento("charge.dispute.closed",
                                              dict(chiusa, status=stato))[0], atteso, stato)
        # il registro dei bonifici non si legge: `info` direbbe «nessun bonifico»
        occupato = mock.Mock(**{"execute.side_effect": sqlite3.OperationalError("locked")})
        with mock.patch.object(self.sys.payout, "_apri", return_value=occupato), \
                self.assertLogs("core_auto", level="ERROR"):
            self.assertIsNone(self.sys.payout.info(b["riferimento"]))
            self.assertEqual(self._evento("charge.dispute.closed", chiusa)[0], 503)
        with self.assertLogs("core_auto", level="ERROR"):
            self.assertEqual(self._evento("charge.dispute.closed", chiusa)[0], 200)
        self.assertEqual(self.sys.payout.info(b["riferimento"])["stato"], "maturato")

    def test_il_costo_della_penale_non_letto_subito_si_legge_quando_matura(self):
        vero = self.sys.stripe.commissione_effettiva
        no = {"ok": False, "fee_cents": 0, "netto_cents": 0, "valuta": "", "motivo": "presto"}
        _q, b = self._pagata()
        rif, costo = b["riferimento"], ("costo_gateway", _FEE["charge"])
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(self.sys.stripe, "commissione_effettiva", return_value=no):
            self._cancella(b["voucher_token"])
        self.assertNotIn(costo, self._righe(rif))
        letti = []
        with mock.patch.object(self.sys.stripe, "commissione_effettiva",
                               side_effect=lambda pi: letti.append(pi) or vero(pi)):
            self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self._righe(rif).count(costo), 1)
        self.assertEqual(letti, ["pi_charge"], "si legge il pagamento della PENALE")


class _Spenta(BaseException):
    """La spina staccata: nessun `except Exception` la ferma."""


class TestLaPenaleInStrutturaSpentaAMeta(_BancoSoldiStruttura):
    """VOCE 411 (28/12): il segno «rimborsata» si scriveva prima di addebitare la penale. Spento il
    server in mezzo, l'host restava senza la penale, o la carta dell'ospite aveva pagato e all'host
    non arrivava niente, e nessun giro la finiva. ORACOLO: una gemella annullata senza guasti."""

    def _tutto(self, rif):
        gz, p = self.sys.garanzia.stato(rif) or {}, self.sys.payout.info(rif) or {}
        return {"stato": self.sys.pagamenti_pendenti.info(rif)["stato"],
                "garanzia": (gz.get("stato"), gz.get("host_riceve_cents")),
                "bonifico": (p.get("stato"), p.get("minori")), "libro": self._righe(rif)}

    def _spegni(self, b, oggetto, metodo, quando=lambda k: True):
        """L'ospite annulla e la macchina si spegne appena `metodo` ha fatto il suo."""
        vero, spenta = getattr(oggetto, metodo), []

        def fa_e_muore(*a, **k):
            esito = vero(*a, **k)
            if not spenta and quando(k):
                spenta.append(1)
                raise _Spenta(metodo)
            return esito
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=False), \
                mock.patch.object(oggetto, metodo, fa_e_muore), self.assertRaises(_Spenta):
            self._cancella(b["voucher_token"])

    def _invecchia(self, rif, secondi):
        """Come se il primo clic fosse di `secondi` fa."""
        pp = self.sys.pagamenti_pendenti
        d = json.loads(pp.info(rif)["corpo_json"])["cancellazione_decisa"]
        self.assertTrue(pp.segna_blocco(rif, cancellazione_decisa=dict(
            d, ts=int(time.time()) - secondi)))

    def _punti(self):
        s = self.sys
        return (
            ("date liberate", s.inventario, "rilascia", lambda k: True),
            ("carta addebitata", s.carta, "addebita", lambda k: True),
            ("pagamento scritto", s.pagamenti_pendenti, "segna_blocco", lambda k: "penale_pi" in k),
            ("riga penale", s.finanza, "movimento", lambda k: k.get("tipo") == "penale_struttura"),
            ("riga tariffa", s.finanza, "movimento",
             lambda k: str(k.get("evento_id")).startswith("commissione:penale:")),
            ("garanzia aperta", s.garanzia, "apri", lambda k: True),
            ("garanzia divisa", s.garanzia, "chiudi_proporzionale", lambda k: True),
            ("bonifico scritto", s.payout, "registra_in_attesa", lambda k: True),
            ("riga del costo", s.finanza, "movimento",
             lambda k: str(k.get("evento_id")).startswith("costo_gateway:penale:")),
            ("segno finale", s.pagamenti_pendenti, "marca_da_rimborsare", lambda k: True))

    def test_411_spenta_dopo_ogni_passo_il_giro_la_finisce_come_la_gemella(self):
        gemella, _c = self._cancellata()
        atteso = self._tutto(gemella["riferimento"])
        self.assertEqual((atteso["stato"], atteso["garanzia"], atteso["bonifico"]),
                         ("rimborsato", ("risolto", 9475), ("in_attesa", 9475)), "ORACOLO")
        attesi = [("acct_h", 9475, "EUR", gemella["riferimento"], "ch_charge")]
        for nome, oggetto, metodo, quando in self._punti():
            with self.subTest(nome):
                _q, b = self._pagata()
                rif = b["riferimento"]
                del _CARTA_ADDEBITI[:]
                self._spegni(b, oggetto, metodo, quando)
                # le 48 ore qui sono vere e aperte: vale la decisione del primo clic, non oggi
                with self.assertNoLogs_("ERROR"):
                    self.r._finisci_cancellazioni_a_meta()
                self.assertEqual(atteso, self._tutto(rif))
                self.assertEqual({(10000, "penale_struttura:" + rif)}, set(_CARTA_ADDEBITI),
                                 "la carta si chiede sempre con la stessa chiave")
                attesi.append(("acct_h", 9475, "EUR", rif, "ch_charge"))
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self._giro(PS.ATTESA_PENALE_GIORNI + 2)
        self.assertEqual(sorted(attesi), sorted(self.connect.bonifici))

    @contextlib.contextmanager
    def assertNoLogs_(self, livello):
        """`assertNoLogs` c'e' da Python 3.10, il PC ha il 3.9."""
        with self.assertLogs("core_auto", level=livello) as log:
            fase83_server.logger.error("SENTINELLA")
            yield
        self.assertEqual(1, len(log.output), log.output)

    def test_411_a_pagamento_scritto_la_carta_non_si_chiede_piu(self):
        _q, b = self._pagata()
        self._spegni(b, self.sys.pagamenti_pendenti, "segna_blocco", lambda k: "penale_pi" in k)
        self._invecchia(b["riferimento"], 30 * 86400)     # nemmeno un mese dopo c'e' un dubbio
        del _CARTA_ADDEBITI[:]
        self.r._finisci_cancellazioni_a_meta()
        self.assertEqual([], _CARTA_ADDEBITI)
        self.assertEqual(9475, self.sys.payout.info(b["riferimento"])["minori"])

    def test_411_la_chiave_di_stripe_scade_e_la_carta_non_si_addebita_due_volte(self):
        """Stripe ricorda una chiave per 24 ore: dopo, la stessa richiesta e' un addebito nuovo."""
        for secondi, chiesta in ((22 * 3600, True), (24 * 3600, False), (-3600, False)):
            with self.subTest(secondi=secondi):
                _q, b = self._pagata()
                rif = b["riferimento"]
                self._spegni(b, self.sys.carta, "addebita")
                self._invecchia(rif, secondi)
                del _CARTA_ADDEBITI[:]
                with self.assertLogs("core_auto", level="ERROR") as log:
                    fase83_server.logger.error("SENTINELLA")
                    self.r._finisci_cancellazioni_a_meta()
                gridi = [r for r in log.output if "esito_sconosciuto" in r and "ripresa_tardiva" in r]
                self.assertEqual((chiesta, not chiesta), (bool(_CARTA_ADDEBITI), bool(gridi)))
                self.assertEqual("rimborsato", self.sys.pagamenti_pendenti.info(rif)["stato"])
                self.assertEqual(chiesta, self.sys.payout.info(rif) is not None)

    def test_411_una_decisione_senza_l_ora_non_fa_richiedere_la_carta(self):
        _q, b = self._pagata()
        rif, pp = b["riferimento"], self.sys.pagamenti_pendenti
        self._spegni(b, self.sys.carta, "addebita")
        self.assertTrue(pp.segna_blocco(rif, cancellazione_decisa={
            "giorni": 5, "ripensamento": False}))
        del _CARTA_ADDEBITI[:]
        with self.assertLogs("core_auto", level="ERROR") as log:
            s, c = self._cancella(b["voucher_token"])         # ripreme l'ospite, non il giro
        self.assertEqual([], _CARTA_ADDEBITI)
        self.assertIn("ripresa_tardiva", "\n".join(log.output))
        self.assertEqual((200, False), (s, c["penale_struttura"]["applicata"]), c)

    def test_411_alla_ripresa_una_carta_rifiutata_chiude_l_annullo(self):
        """Un «no» sicuro della banca non e' un dubbio: niente penale, e non si riprova per ore."""
        _q, b = self._pagata()
        rif = b["riferimento"]
        self._spegni(b, self.sys.inventario, "rilascia")
        with mock.patch.object(self.sys.carta, "addebita", return_value={
                "stato": "fallito", "motivo": "card_declined"}) as carta, \
                self.assertLogs("core_auto", level="ERROR") as log:
            self.r._finisci_cancellazioni_a_meta()
        self.assertEqual(1, carta.call_count)
        self.assertIn("codice: non_addebitata", "\n".join(log.output))
        self.assertEqual(("rimborsato", None), (
            self.sys.pagamenti_pendenti.info(rif)["stato"], self.sys.payout.info(rif)))

    def test_411_la_ripresa_non_sblocca_un_bonifico_fermato_nel_frattempo(self):
        """L'ospite contesta la penale mentre l'annullo e' a meta': il bonifico fermo resta fermo."""
        _q, b = self._pagata()
        rif = b["riferimento"]
        self._spegni(b, self.sys.payout, "registra_in_attesa")
        self.assertTrue(self.sys.payout.aggiorna_stato(rif, "trattenuto"))
        self.assertEqual(1, self.r._finisci_cancellazioni_a_meta())
        self.assertEqual(("rimborsato", ("trattenuto", 9475)),
                         (self._tutto(rif)["stato"], self._tutto(rif)["bonifico"]))
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual([], self.connect.bonifici)

    def test_411_al_primo_clic_un_passo_che_esplode_non_dice_penale_presa(self):
        with mock.patch.object(self.sys.carta, "dettagli_pagamento_da_sessione",
                               side_effect=RuntimeError("giu'")), \
                self.assertLogs("core_auto", level="ERROR") as log:
            b, c = self._cancellata()
        self.assertIs(False, c["penale_struttura"]["applicata"], c)
        self.assertIn("nessun giro la riprova", "\n".join(log.output))
        self.assertEqual("rimborsato",
                         self.sys.pagamenti_pendenti.info(b["riferimento"])["stato"])

    def test_411_ripresa_senza_risposta_da_stripe_resta_in_sospeso_e_poi_si_finisce(self):
        """Dopo la spina staccata non si sa se la carta ha pagato: dire «nessun addebito» e chiudere
        sarebbe falso. Si lascia aperta e ci riprova il giro dopo."""
        guasti = (("blocco_globale", self.r, "_transazioni_bloccate", True),
                  ("carta_non_recuperata", self.sys.carta, "dettagli_pagamento_da_sessione", None),
                  ("esito_sconosciuto", self.sys.carta, "addebita",
                   {"stato": "fallito", "motivo": "eccezione"}))
        for codice, oggetto, metodo, esito in guasti:
            with self.subTest(codice):
                _q, b = self._pagata()
                rif = b["riferimento"]
                self._spegni(b, self.sys.carta, "addebita")
                with mock.patch.object(oggetto, metodo, return_value=esito), \
                        mock.patch.object(self.r, "_email_cancellazione") as email, \
                        self.assertLogs("core_auto", level="WARNING") as log:
                    self.r._finisci_cancellazioni_a_meta()
                righe = "\n".join(log.output)
                self.assertEqual("pagato", self.sys.pagamenti_pendenti.info(rif)["stato"], righe)
                self.assertIn("in sospeso | rif %s | codice: %s"
                              % (fase83_server._rif_per_registro(rif), codice), righe)
                self.assertNotIn("nessun addebito", righe)
                email.assert_not_called()
                self.assertEqual(1, self.r._finisci_cancellazioni_a_meta())
                self.assertEqual(("rimborsato", 9475), (
                    self.sys.pagamenti_pendenti.info(rif)["stato"],
                    self.sys.payout.info(rif)["minori"]))

    def test_411_una_ripresa_che_esplode_grida_e_non_chiude(self):
        """Un archivio occupato o un errore nel mezzo della ripresa: la carta ha gia' pagato, e
        chiudere adesso farebbe perdere la penale all'host."""
        for quando, metodo in (("prima della carta", "dettagli_pagamento_da_sessione"),
                               ("durante l'addebito", "addebita")):
            with self.subTest(quando):
                _q, b = self._pagata()
                rif = b["riferimento"]
                self._spegni(b, self.sys.carta, "addebita")
                with mock.patch.object(self.sys.carta, metodo, side_effect=RuntimeError("giu'")), \
                        self.assertLogs("core_auto", level="ERROR") as log:
                    self.r._finisci_cancellazioni_a_meta()
                righe = [r for r in log.output if "PENALE STRUTTURA" in r]
                self.assertEqual(1, len(righe), log.output)
                self.assertIn("codice: passo_esploso", righe[0])
                self.assertIn("ci riprova il giro dopo", righe[0])
                self.assertIn("RuntimeError", righe[0])
                self.assertEqual("pagato", self.sys.pagamenti_pendenti.info(rif)["stato"])
                self.assertEqual(1, self.r._finisci_cancellazioni_a_meta())
                self.assertEqual(9475, self.sys.payout.info(rif)["minori"])

    def _admin(self, rif):
        rec = self.sys.pagamenti_pendenti.info(rif)
        return self.g("POST", "/api/admin/rimborso", {
            "alloggio_id": rec["alloggio_id"], "check_in": rec["check_in"],
            "check_out": rec["check_out"], "idem_key": rec["idem_key"]}, {"X-Admin-Key": "ak"})

    def test_411_a_meta_ne_l_admin_ne_l_host_la_chiudono_prima_del_giro(self):
        """La carta ha pagato la penale e nessuno l'ha ancora scritto: chi chiudesse adesso
        lascerebbe quei soldi a noi, ne' all'host ne' all'ospite."""
        _q, b = self._pagata()
        rif = b["riferimento"]
        self._spegni(b, self.sys.carta, "addebita")
        with self.assertLogs("core_auto", level="ERROR") as log:
            s, c = self._admin(rif)
        self.assertEqual((503, "service_unavailable"), (s, c.get("errore")), c)
        self.assertIn("decisione_non_tolta", "\n".join(log.output))
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                      {"X-Host-Token": self.tok})
        self.assertEqual((409, "gia_cancellata"), (s, c.get("errore")), c)
        self.assertEqual("pagato", self.sys.pagamenti_pendenti.info(rif)["stato"])
        self.assertEqual(1, self.r._finisci_cancellazioni_a_meta())
        self.assertEqual(9475, self.sys.payout.info(rif)["minori"])

    def test_411_un_annullo_rifiutato_non_ferma_il_rimborso_dell_admin(self):
        """La decisione e' scritta ma le date sono ancora prese: non e' a meta', l'admin puo'."""
        _q, b = self._pagata()
        rif = b["riferimento"]
        self.assertTrue(self.sys.pagamenti_pendenti.segna_blocco(rif, cancellazione_decisa={
            "giorni": 5, "ripensamento": False, "ts": int(time.time())}))
        s, c = self._admin(rif)
        self.assertEqual((200, "rimborsato"),
                         (s, self.sys.pagamenti_pendenti.info(rif)["stato"]), c)

    def test_411_spenta_la_funzione_non_si_addebita_ma_cio_che_e_preso_va_all_host(self):
        spenta = mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "0"})
        _q, b = self._pagata()
        rif = b["riferimento"]
        self._spegni(b, self.sys.carta, "addebita")
        del _CARTA_ADDEBITI[:]
        with spenta, self.assertLogs("core_auto", level="WARNING") as log:
            self.r._finisci_cancellazioni_a_meta()
        self.assertIn("codice: funzione_spenta", "\n".join(log.output))
        self.assertEqual(([], "pagato"),
                         (_CARTA_ADDEBITI, self.sys.pagamenti_pendenti.info(rif)["stato"]))
        self.assertEqual(1, self.r._finisci_cancellazioni_a_meta(), "riaccesa, si finisce")
        _q, b = self._pagata()
        self._spegni(b, self.sys.pagamenti_pendenti, "segna_blocco", lambda k: "penale_pi" in k)
        with spenta:
            self.r._finisci_cancellazioni_a_meta()
        self.assertEqual(9475, self.sys.payout.info(b["riferimento"])["minori"])

    def test_411_cambiato_il_cambio_del_giorno_la_tariffa_resta_quella_scritta(self):
        """Penale = tariffa + quota dell'host anche se il cambio e' diverso alla ripresa."""
        _q, b = self._pagata()
        rif, c = b["riferimento"], self.sys.concierge
        with mock.patch.object(c, "_fisso_nella_valuta", return_value=400):
            self._spegni(b, self.sys.finanza, "movimento",
                         lambda k: str(k.get("evento_id")).startswith("commissione:penale:"))
        with mock.patch.object(c, "_fisso_nella_valuta", return_value=700):
            self.r._finisci_cancellazioni_a_meta()
        self.assertIn(("commissione", 900), self._righe(rif))
        self.assertEqual((("risolto", 9100), ("in_attesa", 9100)),
                         (self._tutto(rif)["garanzia"], self._tutto(rif)["bonifico"]))

    def test_411_mentre_si_addebita_nessun_altro_gesto_tocca_i_soldi(self):
        """La prenotazione resta «pagata» finche' la penale non e' scritta: un rimborso o un secondo
        clic in mezzo devono aspettare."""
        vera, liberi = self.sys.carta.addebita, []

        def guarda(**k):
            def prova():
                preso = fase83_server._BONIFICI_LOCK.acquire(blocking=False)
                liberi.append(preso)
                if preso:
                    fase83_server._BONIFICI_LOCK.release()
            filo = threading.Thread(target=prova)
            filo.start()
            filo.join()
            return vera(**k)
        with mock.patch.object(self.sys.carta, "addebita", guarda):
            b, _c = self._cancellata()
        self.assertEqual([False], liberi)
        s, c = self._cancella(b["voucher_token"])
        self.assertEqual((200, "gia_cancellata", 1), (s, c["stato"], len(liberi)))


class TestIlBuonoInStrutturaLoPaghiamoNoi(_BancoSoldiStruttura):
    """Voce 334 (misurata il 25/12/2026): in struttura l'anticipo prendeva la commissione PIENA su
    un prezzo gia' scontato, quindi i 5 euro del buono uscivano dal saldo dell'host. Online no."""

    def _soldi(self, slug, buono):
        """(preventivo, prenotazione) scegliendo «in struttura», con o senza il buono."""
        ci, co = self._dates(5)
        corpo = {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2}
        if buono:
            corpo["credito_token"] = self.sys.concierge._firma.codifica({
                "tipo": "credito_fondatore", "email": "cli@ps.it", "citta": "roma",
                "valuta": "EUR", "credito_cents": 500, "nonce": slug + str(time.time()),
                "exp": int(time.time()) + 86400})
        s, q = self.g("POST", "/api/concierge/quote", corpo)
        self.assertEqual(s, 200, q)
        self.assertEqual(q["sconto_credito_cents"], 500 if buono else 0)    # la premessa
        s, b = self.g("POST", "/api/concierge/book", {
            "quote_token": q["quote_token"], "email": "cli@ps.it", "modo_pagamento": "in_struttura"})
        self.assertEqual(s, 201, b)
        self.assertEqual(b["modo_pagamento"], "in_struttura")
        return q, b

    def test_all_host_non_manca_un_centesimo_e_l_ospite_spende_5_euro_in_meno(self):
        for bps in (0, 300, 800, 1000):
            for prezzo in (20000, 30000, 100000):
                with self.subTest(commissione_bps=bps, prezzo=prezzo):
                    slug = "b%d-%d" % (bps, prezzo)
                    self._pubblica(slug, "rigida", prezzo)
                    self.sys.concierge._commissione_all = lambda n, *a, _b=bps: n * _b // 10000
                    _q, senza = self._soldi(slug, False)
                    q, con = self._soldi(slug, True)
                    self.assertGreaterEqual(con["saldo_in_loco_cents"],
                                            senza["saldo_in_loco_cents"])
                    self.assertEqual(con["anticipo_online_cents"] + con["saldo_in_loco_cents"],
                                     prezzo - 500)
                    self.assertGreater(con["anticipo_online_cents"], 0)
                    # quello che si legge nel preventivo e' quello che si addebita
                    vista = q["paga_in_struttura"]
                    self.assertEqual((vista["anticipo_online_cents"], vista["saldo_in_loco_cents"]),
                                     (con["anticipo_online_cents"], con["saldo_in_loco_cents"]))


class TestLAnticipoEntraNeiConti(_BancoSoldiStruttura):
    """Voce 323: l'anticipo e' il nostro guadagno e il giornale non lo vedeva (ZERO righe, misura
    del 25/12/2026): mancava al commercialista, e ogni notte la riconciliazione l'avrebbe preso
    per un avviso di Stripe perso. Mai il totale ne' la tassa: li prende l'host di persona."""

    def _attese(self, b):
        a = b["anticipo_online_cents"]
        return [("commissione", a), ("costo_gateway", _FEE["anticipo"]), ("incasso", a)]

    def test_le_righe_del_solo_anticipo_e_all_host_non_si_deve_niente(self):
        _q, b = self._pagata(notti=3)
        self.assertEqual(self._righe(b["riferimento"]), self._attese(b))
        saldi = self.sys.finanza.saldi()
        self.assertEqual(saldi.get("debiti_vs_host", 0), 0)
        self.assertEqual(saldi["cassa_piattaforma"], b["anticipo_online_cents"] - _FEE["anticipo"])

    def test_venti_avvisi_uguali_insieme_le_righe_restano_una_volta(self):
        _q, b = self._prenota_paga(*self._dates(5), slug="cento")
        via, esiti = threading.Barrier(20), []

        def avviso():
            via.wait()
            esiti.append(self._wh(b["riferimento"])[0])
        fili = [threading.Thread(target=avviso) for _ in range(20)]
        for f in fili:
            f.start()
        for f in fili:
            f.join()
        self.assertEqual(set(esiti), {200})
        self.assertEqual(self._righe(b["riferimento"]), self._attese(b))

    def test_il_libro_non_scrive_stripe_ritenta_e_le_righe_nascono(self):
        _q, b = self._prenota_paga(*self._dates(5), slug="cento")
        with mock.patch.object(self.sys.finanza, "movimento", return_value=None):
            with self.assertLogs("core_auto", level="ERROR"):
                self.assertEqual(self._wh(b["riferimento"])[0], 503)
        self.assertEqual(self._wh(b["riferimento"])[0], 200)
        self.assertEqual(self._righe(b["riferimento"]), self._attese(b))

    def test_col_libro_fermo_l_ospite_riceve_una_sola_conferma(self):
        """Pagamento TARDIVO: ogni ritentativo di Stripe rifa' tutta la conferma, email compresa.
        Pagamento in tempo: il ritentativo scrive solo le righe, e l'email e' gia' partita."""
        pp, inv = self.sys.pagamenti_pendenti, self.sys.inventario
        for tardivo, prima_volta in ((True, 0), (False, 1)):
            with self.subTest(tardivo=tardivo):
                _q, b = self._prenota_paga(*self._dates(10), slug="cento")
                rif = b["riferimento"]
                rec = pp.info(rif)
                if tardivo:
                    self.assertTrue(pp.scadi(rif))
                    pp.scadenza_finita(rif)
                    inv.rilascia(rec["alloggio_id"], rec["check_in"], rec["check_out"],
                                 idem_key=rec["idem_key"])
                with mock.patch.object(self.r, "_email_pagamento_confermato") as email:
                    with mock.patch.object(self.sys.finanza, "movimento", return_value=None), \
                            self.assertLogs("core_auto", level="ERROR"):
                        self.assertEqual([self._wh(rif)[0] for _ in range(3)], [503] * 3)
                    self.assertEqual(email.call_count, prima_volta)
                    self.assertEqual([self._wh(rif)[0] for _ in range(2)], [200] * 2)
                    self.assertEqual(email.call_count, 1)
                self.assertEqual(self._righe(rif), self._attese(b))

    def test_le_righe_dell_anticipo_portano_l_host_e_la_moneta_dell_annuncio(self):
        rec = {"riferimento": "REF-USD", "host_id": self.hid, "corpo_json": json.dumps(
            {"anticipo_online_cents": 1400, "valuta": "USD", "stripe_pi": "pi_anticipo"})}
        with mock.patch.object(self.r, "_costo_gateway_dal_gestore") as costo:
            self.assertTrue(self.r._anticipo_nei_conti(rec, "REF-USD"))
        self.assertEqual(costo.call_args[0][2:], (self.hid, "USD"))
        self.assertEqual({(m["tipo"], m["soggetto"], m["valuta"])
                          for m in self.sys.finanza.movimenti("REF-USD")},
                         {(t, "host:" + self.hid, "USD") for t in ("incasso", "commissione")})
        with mock.patch.object(self.r, "_costo_gateway_dal_gestore", side_effect=RuntimeError("giu'")), \
                self.assertLogs("core_auto", level="WARNING") as log:
            self.assertFalse(self.r._anticipo_nei_conti(rec, "REF-USD"))
        self.assertIn("RuntimeError: giu'", "\n".join(log.output))

    def test_cancellata_prima_che_stripe_ritenti_l_anticipo_non_risulta_da_rendere(self):
        """Libro fermo al primo avviso, l'ospite cancella, Stripe ritenta: la prenotazione era gia'
        confermata, quindi mancano le righe dell'anticipo, non un rimborso (o un secondo)."""
        for entro_48_ore in (False, True):
            with self.subTest(entro_48_ore=entro_48_ore):
                _q, b = self._prenota_paga(*self._dates(10), slug="cento")
                rif, a = b["riferimento"], b["anticipo_online_cents"]
                with mock.patch.object(self.sys.finanza, "movimento", return_value=None):
                    with self.assertLogs("core_auto", level="ERROR"):
                        self.assertEqual(self._wh(rif)[0], 503)
                _CARTA_DECLINE[0] = True                     # qui non si guarda la penale
                with mock.patch.object(fase83_server, "_entro_ripensamento",
                                       return_value=entro_48_ore):
                    self.assertEqual(self._cancella(b["voucher_token"])[0], 200)
                with mock.patch.object(self.sys.finanza, "movimento", return_value=None):
                    with self.assertLogs("core_auto", level="ERROR"):
                        self.assertEqual(self._wh(rif)[0], 503, "libro ancora fermo")
                self.assertEqual(self._wh(rif)[0], 200)
                resi = [("rimborso", a), ("storno_commissione", a)] if entro_48_ore else []
                self.assertEqual(self._righe(rif), sorted(self._attese(b) + resi))

    def test_lo_storno_che_non_si_scrive_fa_ritentare_stripe(self):
        """Le righe dell'anticipo entrano, quella dello storno no: rispondere «fatto» lasciava per
        sempre nel libro un ricavo reso all'ospite, e Stripe quell'avviso non lo ripete."""
        _q, b = self._prenota_paga(*self._dates(10), slug="cento")
        rif, a, fc = b["riferimento"], b["anticipo_online_cents"], self.sys.finanza
        with mock.patch.object(fc, "movimento", return_value=None):
            with self.assertLogs("core_auto", level="ERROR"):
                self.assertEqual(self._wh(rif)[0], 503)
        with mock.patch.object(fase83_server, "_entro_ripensamento", return_value=True):
            self.assertEqual(self._cancella(b["voucher_token"])[0], 200)
        vero = fc.movimento
        with mock.patch.object(fc, "movimento", side_effect=lambda **k: (
                None if k["tipo"] == "storno_commissione" else vero(**k))):
            with self.assertLogs("core_auto", level="ERROR") as log:
                self.assertEqual(self._wh(rif)[0], 503)
        self.assertIn("storno_non_scritto", "\n".join(log.output))
        self.assertEqual(self._wh(rif)[0], 200)
        self.assertEqual(self._righe(rif), sorted(
            self._attese(b) + [("rimborso", a), ("storno_commissione", a)]))

    def test_nelle_48_ore_l_anticipo_reso_non_lascia_un_ricavo(self):
        b, _c = self._cancellata(giorni=10, entro_48_ore=True)
        a = b["anticipo_online_cents"]
        self.assertEqual(self._righe(b["riferimento"]),
                         sorted(self._attese(b) + [("rimborso", a), ("storno_commissione", a)]))
        saldi = self.sys.finanza.saldi()
        for conto in ("ricavi_commissioni", "debiti_vs_host", "debiti_vs_ospite"):
            self.assertEqual(saldi.get(conto, 0), 0, conto)

    def test_la_penale_nel_libro_entra_ed_esce_verso_l_host(self):
        b, _c = self._cancellata()
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        self.assertEqual(self._righe(b["riferimento"]),
                         sorted(self._attese(b) + [("penale_struttura", 10000),
                                                   ("commissione", 525),
                                                   ("costo_gateway", _FEE["charge"]),
                                                   ("payout_host", 9475)]))
        self.assertEqual(self.sys.finanza.saldi().get("debiti_vs_host", 0), 0)

    def _riconcilia(self, b, *addebiti):
        import fase182_riconciliazione as ric

        def stripe(percorso, params, chiave):
            if percorso == "checkout/sessions":
                return {"data": [{"id": "cs_pen", "payment_status": "paid", "currency": "eur",
                                  "amount_total": b["anticipo_online_cents"],
                                  "payment_intent": "pi_anticipo",
                                  "metadata": {"riferimento": b["riferimento"]}}]}
            return {"data": [{"reporting_category": c, "currency": "eur", "amount": i}
                             for c, i in addebiti]}
        return ric.riconcilia(self.sys.finanza, "sk", fetch=stripe)

    def test_la_riconciliazione_notturna_tace_su_un_anticipo_e_su_una_penale(self):
        b, _c = self._cancellata()
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        esito = self._riconcilia(b, ("charge", b["anticipo_online_cents"]), ("charge", 10000),
                                 ("transfer", -9475))
        self.assertEqual((esito["fantasmi"], esito["solo_stripe"]), (0, []))
        self.assertTrue(esito["ok"], esito["confronti"])

    def test_la_riconciliazione_grida_se_una_penale_manca_dal_libro(self):
        _q, b = self._pagata()
        esito = self._riconcilia(b, ("charge", b["anticipo_online_cents"]), ("charge", 10000))
        self.assertFalse(esito["ok"])

    def test_il_dac7_non_scambia_l_anticipo_per_il_guadagno_dell_host(self):
        import datetime
        self._cancellata()
        self._giro(PS.ATTESA_PENALE_GIORNI + 1)
        anno = datetime.datetime.now().year
        self.assertEqual(self.sys.finanza.aggrega_dac7(anno), {})


class TestLHostPrivatoSiPrenotaSoloInStruttura(_BancoPenaleStruttura):
    """Voce 316: l'host di questo banco non ha una partita IVA. Con la regola accesa, come in
    produzione, in struttura si prenota e online no. Il resto sta in test_privati_solo_struttura."""

    TARIFFA = {"psp_bps": 0, "privati_solo_struttura": True}

    def test_in_struttura_si_online_e_su_richiesta_no(self):
        ci, co = self._dates(5, 2)

        def preventivo():
            return self.g("POST", "/api/concierge/quote", {
                "alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})

        def prenota(modo):
            s, c = self.g("POST", "/api/concierge/book", {
                "quote_token": q["quote_token"], "email": "cli@ps.it", "modo_pagamento": modo})
            return s, c.get("errore")

        def modalita(quale):
            s, c = self.g("POST", "/api/host/pubblica", {
                "slug": "casa", "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 30000,
                "paese": "IT", "cin": "IT012034B4ABC1DEFG", "capacita": 4,
                "politica_cancellazione": "flessibile", "modalita_prenotazione": quale},
                {"X-Host-Token": self.tok})
            self.assertIn(s, (200, 201), c)

        s, q = preventivo()
        self.assertEqual((s, q.get("solo_in_struttura")), (200, True), q)
        self.assertEqual(prenota("online"), (409, "solo_in_struttura"))
        modalita("su_richiesta")
        self.assertEqual(prenota("in_struttura"), (409, "solo_in_struttura"))
        self.assertEqual(preventivo(), (409, {"errore": "casa_non_prenotabile"}))
        modalita("immediata")
        self.assertEqual(prenota("in_struttura"), (201, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
