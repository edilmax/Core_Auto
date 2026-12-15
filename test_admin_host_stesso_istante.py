"""Collaudo PERMESSI IN CONTEMPORANEA (punto 2): admin e host nello STESSO istante.

Il Layer-1 Dual-Persona copre gli ANNUNCI (sospendi/pubblica, IDOR, ultima parola).
Qui si colpisce dove non si era ancora sparato: admin e host che agiscono nello
stesso istante sulle stesse PRENOTAZIONI e sugli stessi SOLDI.

Tre scenari, invarianti fisici (non dichiarati):
  A. admin RIMBORSA ∥ host CANCELLA la stessa prenotazione PAGATA (x30, barrier):
     - mai 5xx; per ogni prenotazione ALMENO una delle due decisioni vince;
     - stato finale SOLO 'rimborsato' o 'cancellata_host' (mai 'pagato' residuo);
     - stanze liberate exactly-once: libere == 30 ESATTE (ri-prenotate a mano);
     - SOLDI IN SICUREZZA comunque finisca la gara: ledger tassa citta' == 0
       (stornata una volta sola), payout da_pagare == 0, e l'auto-rilascio escrow
       a +10 giorni NON bonifica NESSUNO (lista vuota = nessun host pagato su
       prenotazioni cancellate);
     - COERENZA PENALE: la penale 15% esiste SOLO se ha vinto l'host
       (stato 'cancellata_host'); una prenotazione chiusa dall'admin
       ('rimborsato') NON deve portare penale all'host.
  B. admin SOSPENDE l'annuncio ∥ 10 ospiti prenotano nello stesso istante:
     - mai 5xx; a bocce ferme prenotare e' IMPOSSIBILE (sospeso = sospeso);
     - alla ripubblicazione le unita' libere sono ESATTAMENTE 10 - (prenotazioni
       entrate durante la gara): nessuna unita' persa, nessuna inventata.
  C. DOPPIO CLICK sulla stessa decisione (2 admin-rimborso ∥ e 2 host-cancella ∥):
     - effetti exactly-once (tassa 0, penale al massimo una volta, stanza una volta);
     - il perdente riceve un esito onesto (409/200), mai un secondo effetto.
"""
import hashlib
import hmac
import json
import shutil
import tempfile
import threading
import time
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router, PENALE_HOST_BPS
from fase98_policy_commissione import commissione_cents

SEG = b"h" * 32
HK = {"X-Host-Key": "hk"}
AK = {"X-Admin-Key": "ak"}
WHSEC = "whsec_test"
def _fra(giorni):
    """Una data scritta come INTENZIONE, non come cifra sul calendario. ⛔ Qui c'era
    `2027-04-10/12`: misurato il 2026-08-13, questi due test sarebbero diventati rossi da
    soli il **2027-04-02**. Riguardano un rimborso e una cancellazione nello stesso istante,
    cioe' i SOLDI: un rosso lassu' sembra un difetto sui rimborsi e manda a cercare per
    ore dove non c'e' niente."""
    import datetime
    return (datetime.date.today() + datetime.timedelta(days=giorni)).isoformat()


CHECK_IN, CHECK_OUT = _fra(30), _fra(32)


class TestAdminHostStessoIstante(unittest.TestCase):
    def _sistema(self, unita):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db", db_domanda=f"{d}/dom.db",
            db_garanzia=f"{d}/g.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/po.db",
            db_tassa_comunale=f"{d}/tc.db", file_referral=f"{d}/ref.json",
            commissione_bps=1500, stripe_webhook_secret=WHSEC))
        self.sis.concierge._link = lambda dati: "https://pay/" + str(dati.get("riferimento", ""))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "hotel",
               "titolo": "H", "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x",
               "prezzo_notte_cents": 10000, "capacita": 2, "servizi": [], "immagini": [],
               "tassa_pp_notte_cents": 200}, HK)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "hotel",
               "da": _fra(1), "a": _fra(60), "unita_totali": unita,
               "prezzo_netto_cents": 10000}, HK)
        self._seq = 0

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    # ── attrezzi ────────────────────────────────────────────────────────────
    def _book(self):
        self._seq += 1
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel",
                      "check_in": CHECK_IN, "check_out": CHECK_OUT, "party": 2})
        if not isinstance(q, dict) or not q.get("quote_token"):
            return None
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"],
                       "email": f"o{self._seq}@collaudo.invalid"})
        if s not in (200, 201) or not isinstance(b, dict):
            return None
        return b.get("riferimento")

    def _paga(self, rif):
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(),
                       hashlib.sha256).hexdigest()
        s, _ = self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})
        return s

    def _prenotazioni_pagate(self, n):
        rifs = []
        for _ in range(n):
            rif = self._book()
            self.assertIsNotNone(rif, "prenotazione iniziale fallita")
            self.assertEqual(self._paga(rif), 200)
            self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "pagato")
            rifs.append(rif)
        return rifs

    def _libere_contate_a_mano(self, tetto):
        conta = 0
        while conta < tetto and self._book():
            conta += 1
        return conta

    def _corpo(self, rif):
        rec = self.sis.pagamenti_pendenti.info(rif) or {}
        try:
            return rec.get("stato", "SPARITO"), json.loads(rec.get("corpo_json") or "{}")
        except Exception:
            return rec.get("stato", "SPARITO"), {}

    def _controlli_soldi_zero(self, msg):
        """Comunque sia finita la gara, NESSUNO deve poter incassare su cancellate:
        tassa citta' a 0, niente da_pagare, e il giro-bonifici a +10 giorni paga NESSUNO."""
        self.assertEqual(self.sis.tassa_comunale.totale_riscosso("Roma"), 0,
                         msg + ": tassa citta' deve tornare a 0 (stornata una volta sola)")
        self.assertEqual(self.sis.payout.da_pagare("demo", "EUR"), 0,
                         msg + ": nessun payout pagabile su prenotazioni cancellate")
        futuro = int(time.time()) + 10 * 24 * 3600
        bonifici = self.sis.garanzia.auto_rilascia(ora_ts=futuro, dettagli=True)
        self.assertEqual(bonifici, [],
                         msg + ": il giro-bonifici NON deve pagare nessuno, invece: %r" % (bonifici,))

    # ── scenario A: admin rimborsa ∥ host cancella (stessa prenotazione) ───
    def test_admin_rimborsa_mentre_host_cancella(self):
        N = 30
        self._sistema(unita=N)
        rifs = self._prenotazioni_pagate(N)
        pp = self.sis.pagamenti_pendenti
        via = threading.Barrier(2 * N)
        esiti, lock, errori = {}, threading.Lock(), []

        def admin(rif, idem):
            try:
                via.wait()
                s, _ = self.g("POST", "/api/admin/rimborso",
                              {"alloggio_id": "hotel", "check_in": CHECK_IN,
                               "check_out": CHECK_OUT, "idem_key": idem}, AK)
                with lock:
                    esiti[("A", rif)] = s
            except Exception as e:
                errori.append(repr(e))

        def host(rif):
            try:
                via.wait()
                s, _ = self.g("POST", "/api/host/cancella",
                              {"riferimento": rif, "host_id": "demo"}, HK)
                with lock:
                    esiti[("H", rif)] = s
            except Exception as e:
                errori.append(repr(e))

        ths = []
        for rif in rifs:
            idem = (pp.info(rif) or {}).get("idem_key") or ""
            ths.append(threading.Thread(target=admin, args=(rif, idem)))
            ths.append(threading.Thread(target=host, args=(rif,)))
        for t in ths:
            t.start()
        for t in ths:
            t.join(timeout=180)
        self.assertEqual(errori, [])
        for rif in rifs:
            sa, sh = esiti.get(("A", rif)), esiti.get(("H", rif))
            self.assertLess(sa, 500, f"{rif}: admin mai 5xx (avuto {sa})")
            self.assertLess(sh, 500, f"{rif}: host mai 5xx (avuto {sh})")
            self.assertTrue(sa == 200 or sh == 200,
                            f"{rif}: almeno UNA decisione deve vincere (admin={sa}, host={sh})")
            stato, corpo = self._corpo(rif)
            self.assertIn(stato, ("rimborsato", "cancellata_host"),
                          f"{rif}: stato finale illegale '{stato}'")
            penale = int(corpo.get("penale_host_cents", 0) or 0)
            if stato == "rimborsato":
                self.assertEqual(penale, 0,
                                 f"{rif}: chiusa dall'ADMIN ma penale host registrata "
                                 f"({penale} cents) = multa ingiusta sotto gara")
            else:
                attesa = commissione_cents(int(corpo.get("totale_cents", 0))
                                           or int(corpo.get("prezzo_guest_cents", 0)),
                                           PENALE_HOST_BPS)
                self.assertEqual(penale, attesa,
                                 f"{rif}: penale registrata {penale} != attesa {attesa}")
        libere = self._libere_contate_a_mano(N + 3)
        self.assertEqual(libere, N,
                         f"stanze liberate exactly-once: attese {N}, trovate {libere}")
        self._controlli_soldi_zero("scenario A")

    # ── scenario B: admin sospende ∥ 10 ospiti prenotano ───────────────────
    def test_admin_sospende_mentre_ospiti_prenotano(self):
        N = 10
        self._sistema(unita=N)
        via = threading.Barrier(N + 1)
        riusciti, lock, errori = [], threading.Lock(), []

        def ospite(i):
            try:
                via.wait()
                rif = self._book_thread(i)
                if rif:
                    with lock:
                        riusciti.append(rif)
            except Exception as e:
                errori.append(repr(e))

        def admin_sospende():
            try:
                via.wait()
                s, _ = self.g("POST", "/api/admin/alloggio_stato",
                              {"slug": "hotel", "stato": "sospeso"}, AK)
                self.assertIn(s, (200, 422))
            except Exception as e:
                errori.append(repr(e))

        ths = [threading.Thread(target=ospite, args=(i,)) for i in range(N)]
        ths.append(threading.Thread(target=admin_sospende))
        for t in ths:
            t.start()
        for t in ths:
            t.join(timeout=120)
        self.assertEqual(errori, [])
        # a bocce ferme: l'annuncio e' sospeso, prenotare DEVE essere impossibile
        self.assertIsNone(self._book_thread(999),
                          "annuncio SOSPESO ancora prenotabile dopo la gara")
        # ripubblico: le unita' libere devono essere ESATTAMENTE N - entrate in gara
        s, _ = self.g("POST", "/api/admin/alloggio_stato",
                      {"slug": "hotel", "stato": "pubblicato"}, AK)
        self.assertEqual(s, 200)
        attese = N - len(riusciti)
        libere = self._libere_contate_a_mano(N + 3)
        self.assertEqual(libere, attese,
                         f"unita' libere dopo ripubblicazione: attese {attese} "
                         f"(10 - {len(riusciti)} entrate in gara), trovate {libere}")

    def _book_thread(self, i):
        """Come _book ma con progressivo esplicito (thread-safe sull'email)."""
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel",
                      "check_in": CHECK_IN, "check_out": CHECK_OUT, "party": 2})
        if not isinstance(q, dict) or not q.get("quote_token"):
            return None
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"],
                       "email": f"t{i}@collaudo.invalid"})
        if s not in (200, 201) or not isinstance(b, dict):
            return None
        return b.get("riferimento")

    # ── scenario C: doppio click sulla stessa decisione ────────────────────
    def test_doppio_click_stessa_decisione(self):
        N = 15
        self._sistema(unita=2 * N)
        rifs_admin = self._prenotazioni_pagate(N)
        rifs_host = self._prenotazioni_pagate(N)
        pp = self.sis.pagamenti_pendenti
        via = threading.Barrier(4 * N)
        errori = []

        def admin(idem):
            try:
                via.wait()
                s, _ = self.g("POST", "/api/admin/rimborso",
                              {"alloggio_id": "hotel", "check_in": CHECK_IN,
                               "check_out": CHECK_OUT, "idem_key": idem}, AK)
                assert s < 500
            except Exception as e:
                errori.append(repr(e))

        def host(rif):
            try:
                via.wait()
                s, _ = self.g("POST", "/api/host/cancella",
                              {"riferimento": rif, "host_id": "demo"}, HK)
                assert s < 500
            except Exception as e:
                errori.append(repr(e))

        ths = []
        for rif in rifs_admin:
            idem = (pp.info(rif) or {}).get("idem_key") or ""
            ths += [threading.Thread(target=admin, args=(idem,)),
                    threading.Thread(target=admin, args=(idem,))]
        for rif in rifs_host:
            ths += [threading.Thread(target=host, args=(rif,)),
                    threading.Thread(target=host, args=(rif,))]
        for t in ths:
            t.start()
        for t in ths:
            t.join(timeout=180)
        self.assertEqual(errori, [])
        for rif in rifs_admin:
            stato, corpo = self._corpo(rif)
            self.assertEqual(stato, "rimborsato", f"{rif}: doppio rimborso admin")
            self.assertEqual(int(corpo.get("penale_host_cents", 0) or 0), 0)
        for rif in rifs_host:
            stato, corpo = self._corpo(rif)
            self.assertEqual(stato, "cancellata_host", f"{rif}: doppio cancella host")
            attesa = commissione_cents(int(corpo.get("totale_cents", 0))
                                       or int(corpo.get("prezzo_guest_cents", 0)),
                                       PENALE_HOST_BPS)
            self.assertEqual(int(corpo.get("penale_host_cents", 0) or 0), attesa,
                             f"{rif}: la penale deve esserci UNA volta esatta")
        libere = self._libere_contate_a_mano(2 * N + 3)
        self.assertEqual(libere, 2 * N,
                         "doppio click: ogni stanza liberata UNA volta sola "
                         f"(attese {2*N}, trovate {libere})")
        self._controlli_soldi_zero("scenario C")


class TestG3v2IlPagamentoNonFiniscePrimaDellaCancellazione(unittest.TestCase):
    """g3-v2 (2/12): il webhook del pagamento contro la cancellazione dell'host e il rimborso
    dell'admin. Il CAS di fase162 mette in fila gli STATI, ma i passi del webhook DOPO il CAS
    (incasso e commissione nel libro, email) giravano senza `_BONIFICI_LOCK`, che le altre due
    strade tengono. Misurato sul codice di 375365b: se l'host o l'admin chiudevano nell'attimo
    fra il CAS e quei passi, lo storno trovava il libro vuoto e non stornava niente, poi il
    webhook scriveva incasso e commissione: il libro teneva come nostra la commissione di una
    prenotazione rimborsata per intero (niente `storno_commissione`, niente `debito_all_ospite`).
    """
    # gli attrezzi della classe sopra, senza rieseguirne le prove
    _sistema = TestAdminHostStessoIstante._sistema
    tearDown = TestAdminHostStessoIstante.tearDown
    g = TestAdminHostStessoIstante.g
    _book = TestAdminHostStessoIstante._book
    _paga = TestAdminHostStessoIstante._paga
    _corpo = TestAdminHostStessoIstante._corpo
    _libere_contate_a_mano = TestAdminHostStessoIstante._libere_contate_a_mano
    _controlli_soldi_zero = TestAdminHostStessoIstante._controlli_soldi_zero

    def _altra(self, chi, rif):
        if chi == "host":
            return self.g("POST", "/api/host/cancella",
                          {"riferimento": rif, "host_id": "demo"}, HK)[0]
        idem = (self.sis.pagamenti_pendenti.info(rif) or {}).get("idem_key") or ""
        return self.g("POST", "/api/admin/rimborso",
                      {"alloggio_id": "hotel", "check_in": CHECK_IN,
                       "check_out": CHECK_OUT, "idem_key": idem}, AK)[0]

    def _libro_chiuso(self, rif, chi):
        """Una prenotazione PAGATA e poi chiusa del tutto: la commissione scritta e' stornata
        per intero e il dovuto all'host passa all'ospite, come quando i due gesti vanno in fila."""
        stato, _ = self._corpo(rif)
        self.assertEqual(stato, "cancellata_host" if chi == "host" else "rimborsato", rif)
        somma = {}
        for m in self.sis.finanza.movimenti(rif):
            somma[m.get("tipo")] = somma.get(m.get("tipo"), 0) + int(m.get("importo_cents") or 0)
        self.assertGreater(somma.get("incasso", 0), 0, f"{rif}: pagamento mai scritto {somma}")
        self.assertEqual(somma.get("rimborso", 0), somma.get("incasso", 0),
                         f"{rif}: l'ospite riprende tutto {somma}")
        self.assertEqual(somma.get("storno_commissione", 0), somma.get("commissione", 0),
                         f"{rif}: commissione tenuta su una prenotazione rimborsata {somma}")
        self.assertEqual(somma.get("debito_all_ospite", 0),
                         somma.get("incasso", 0) - somma.get("commissione", 0),
                         f"{rif}: il dovuto all'host non e' passato all'ospite {somma}")

    def _trappola(self, chi):
        """L'altra mano parte ESATTAMENTE dopo il CAS 'pagato' del webhook."""
        self._sistema(unita=3)
        rif = self._book()
        pp = self.sis.pagamenti_pendenti
        vera, esiti, fili = pp.conferma, {}, []

        def conferma_con_trappola(r):
            rec = vera(r)
            if r == rif and not fili:
                t = threading.Thread(target=lambda: esiti.__setitem__(chi, self._altra(chi, rif)))
                fili.append(t)
                t.start()
                # senza lucchetto l'altra mano finisce qui dentro (misurato: ~0,1 s); col
                # lucchetto aspetta il webhook, e questa attesa scade a vuoto
                t.join(5.0)
            return rec
        pp.conferma = conferma_con_trappola
        try:
            self.assertEqual(self._paga(rif), 200)
        finally:
            pp.conferma = vera
        self.assertEqual(len(fili), 1, "premessa: la trappola dopo il CAS non e' scattata")
        fili[0].join(30)
        self.assertEqual(esiti.get(chi), 200, f"{chi}: {esiti}")
        self._libro_chiuso(rif, chi)
        self._controlli_soldi_zero("g3-v2 trappola " + chi)

    def test_host_cancella_fra_il_cas_e_i_passi_del_pagamento(self):
        self._trappola("host")

    def test_admin_rimborsa_fra_il_cas_e_i_passi_del_pagamento(self):
        self._trappola("admin")

    def test_barriera_pagamento_contro_host_e_admin(self):
        N = 24
        self._sistema(unita=N)
        rifs = [self._book() for _ in range(N)]
        self.assertNotIn(None, rifs)
        via = threading.Barrier(2 * N)
        errori = []

        def paga(rif):
            try:
                via.wait()
                self.assertLess(self._paga(rif), 500)
            except Exception as e:
                errori.append(repr(e))

        def altra(chi, rif):
            try:
                via.wait()
                self.assertLess(self._altra(chi, rif), 500)
            except Exception as e:
                errori.append(repr(e))
        chi_di = {rif: ("host" if i % 2 else "admin") for i, rif in enumerate(rifs)}
        ths = [threading.Thread(target=paga, args=(r,)) for r in rifs]
        ths += [threading.Thread(target=altra, args=(chi_di[r], r)) for r in rifs]
        for t in ths:
            t.start()
        for t in ths:
            t.join(timeout=180)
        self.assertFalse(any(t.is_alive() for t in ths), "un filo e' rimasto appeso")
        self.assertEqual(errori, [])
        for rif in rifs:
            # chi ha chiuso PRIMA del pagamento non ha incasso: il pagamento arrivato dopo non si
            # conferma e nessuna commissione nasce
            tipi = [m.get("tipo") for m in self.sis.finanza.movimenti(rif)]
            if "incasso" in tipi:
                self._libro_chiuso(rif, chi_di[rif])
            else:
                self.assertIn(self._corpo(rif)[0], ("cancellata_host", "rimborsato"), rif)
                self.assertNotIn("commissione", tipi, f"{rif}: commissione senza incasso {tipi}")
                self.assertIn("rimborso", tipi, f"{rif}: pagato dopo la chiusura, rimborso "
                                                f"dovuto non scritto {tipi}")
        self.assertEqual(self._libere_contate_a_mano(N + 3), N)
        self._controlli_soldi_zero("g3-v2 barriera")


class TestCarico1NessunaDomandaAStripeColLucchettoDeiSoldiChiuso(unittest.TestCase):
    """carico-1 (14/12, misurato con Locust: `collaudi/esame_carico.py`): la conferma di un
    pagamento chiede a Stripe la commissione (tre letture: pagamento, addebito, movimento)
    MENTRE tiene `_BONIFICI_LOCK`, il lucchetto unico di tutti i soldi. Ogni altra conferma,
    cancellazione o rimborso della piattaforma aspetta in fila quelle tre letture: con 30
    ospiti le notifiche hanno risposto in 69 s di mediana (Stripe smette di aspettare prima),
    e le pile dei fili erano tutte su quel `with`. I conti tornavano: e' la fila, non i soldi.
    Qui si guarda la cosa sola: mentre si parla con Stripe, il lucchetto e' aperto."""
    _sistema = TestAdminHostStessoIstante._sistema
    tearDown = TestAdminHostStessoIstante.tearDown
    g = TestAdminHostStessoIstante.g
    _book = TestAdminHostStessoIstante._book
    _corpo = TestAdminHostStessoIstante._corpo

    def test_la_commissione_di_stripe_si_chiede_a_lucchetto_aperto(self):
        visti = self._paga_con_stripe_finto(esplode_la_prima=False)
        self.assertEqual([chiuso for _, chiuso in visti], [False] * len(visti),
                         "domanda a Stripe col lucchetto dei soldi chiuso: %r" % (visti,))

    # carico-4 (15/12, «autorizzato» per i lavori del carico): le due prove qui sotto
    # pretendevano la seconda domanda DENTRO il lucchetto ([False, True]). L'esame del carico da
    # GitHub (giro 49506788665, pile ogni 5 s) ha trovato chi teneva il lucchetto dentro
    # `_costo_gateway_dal_gestore` in 24 fotografie su 27: la seconda domanda si fa ancora, ma
    # appena il lucchetto si riapre. Il costo finisce nel libro lo stesso, una volta.
    def test_se_la_lettura_fuori_esplode_la_commissione_si_legge_lo_stesso(self):
        """La rete ha un singhiozzo proprio sulla lettura di fuori: il libro non resta senza
        il costo del gestore, lo si richiede a lucchetto riaperto (mai vuoto, mai in fila)."""
        visti = self._paga_con_stripe_finto(esplode_la_prima=True)
        self.assertEqual([chiuso for _, chiuso in visti], [False, False], visti)

    def test_se_fuori_stripe_dice_non_pronto_si_richiede_a_lucchetto_aperto(self):
        """Fuori dal lucchetto Stripe risponde «non ancora» (movimento non pronto): quella
        risposta non si riusa come definitiva, si chiede di nuovo DOPO la conferma, fuori."""
        visti = self._paga_con_stripe_finto(esplode_la_prima=False, prima_non_pronta=True)
        self.assertEqual([chiuso for _, chiuso in visti], [False, False], visti)

    def test_se_stripe_non_e_pronto_neanche_dopo_il_costo_resta_scoperto_non_inventato(self):
        """Due «non ancora»: nessun costo scritto (il prospetto lo conta fra gli sconosciuti),
        nessuna terza domanda, e il pagamento e' confermato lo stesso."""
        visti = self._paga_con_stripe_finto(esplode_la_prima=False, prima_non_pronta=True,
                                            sempre_non_pronta=True)
        self.assertEqual([chiuso for _, chiuso in visti], [False, False], visti)

    def _paga_con_stripe_finto(self, esplode_la_prima, prima_non_pronta=False,
                               sempre_non_pronta=False):
        import fase83_server
        self._sistema(unita=2)
        rif = self._book()
        self.assertIsNotNone(rif)
        visti = []

        class StripeFinto:
            def stato_sessione(self, sessione):     # la rilettura di produzione: «pagato»
                return "paid"

            def commissione_effettiva(self, pi):
                visti.append((pi, fase83_server._BONIFICI_LOCK._is_owned()))
                if esplode_la_prima and len(visti) == 1:
                    raise OSError("rete giu' proprio adesso")
                if prima_non_pronta and (len(visti) == 1 or sempre_non_pronta):
                    return {"ok": False, "fee_cents": 0, "netto_cents": 0, "valuta": "",
                            "motivo": "movimento non ancora pronto"}
                return {"ok": True, "fee_cents": 27, "netto_cents": 73, "valuta": "eur",
                        "motivo": ""}
        self.sis.stripe = StripeFinto()
        # carico-4 (/code-review): la domanda a Stripe fuori, ma le SCRITTURE del costo dentro il
        # lucchetto, come ogni scrittura di soldi (nessuno storno puo' infilarsi fra le due).
        scritture = []
        _scrivi = self.sis.finanza.costo_gateway

        def costo_gateway(**kw):
            scritture.append(fase83_server._BONIFICI_LOCK._is_owned())
            return _scrivi(**kw)
        self.sis.finanza.costo_gateway = costo_gateway
        payload = json.dumps({"id": "evt_carico1", "type": "checkout.session.completed",
                              "data": {"object": {"id": "cs_carico1", "payment_intent":
                                                  "pi_carico1", "payment_status": "paid",
                                                  "metadata": {"riferimento": rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
        with self.assertLogs(fase83_server.logger.name, level="WARNING") as registro:
            fase83_server.logger.warning("(segnaposto: assertLogs vuole almeno una riga)")
            s, corpo = self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                                       {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})
        self.assertEqual(s, 200, corpo)
        self.assertEqual(self._corpo(rif)[0], "pagato")
        self.assertTrue(visti, "premessa: la commissione non e' stata chiesta a Stripe")
        self.assertEqual(scritture, [True] * len(scritture),
                         "il costo del gestore scritto col lucchetto dei soldi aperto")
        non_letto = [r for r in registro.output if "costo gateway NON LETTO" in r]
        self.assertEqual(len(non_letto), 1 if sempre_non_pronta else 0,
                         "il costo che manca si dichiara nel registro, una volta: %r"
                         % (registro.output,))
        costi = [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "costo_gateway"]
        atteso = None if sempre_non_pronta else 27
        self.assertEqual([int(m.get("importo_cents") or 0) for m in costi],
                         [atteso] if atteso else [],
                         "la commissione letta deve finire nel libro, una volta: %r" % (costi,))
        self.assertEqual(self._corpo(rif)[1].get("costo_stripe_reale_cents"), atteso,
                         "e nel record, dalla stessa lettura")
        return visti


if __name__ == "__main__":
    unittest.main()
