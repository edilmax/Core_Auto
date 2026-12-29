"""
RATE PARITY (fase190) — store segnalazioni + segnale visibilita', regola Anti-Finti-Verdi.

Copre: rilevamento violazione (nostro > OTA oltre tolleranza), stato iniziale della segnalazione
(fondata->aperto / infondata->respinto), Badge VIP vs penalita', punteggio di visibilita' puro,
negative testing (numeri assurdi, valute, slug vuoto). Osservabili FORTI (lo stato reale nel DB
+ il numero di ranking).
"""
import datetime
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import tempfile
import time
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import fase190_rate_parity as RP
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase156_erasure import cancella_attivita_host
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256


def letto(pagina):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", pagina),
              encoding="utf-8") as f:
        return f.read()


def _mem():
    con = sqlite3.connect(":memory:")
    return RP.GestoreRateParity(lambda: RP._ConnCondivisa(con))


class TestViolazionePura(unittest.TestCase):
    def test_nostro_piu_alto_e_violazione(self):
        # noi 120, OTA 100, tolleranza 2% -> soglia 102 -> 120 > 102 -> violazione
        self.assertTrue(RP.e_violazione(12000, 10000))

    def test_uguale_o_meno_non_e_violazione(self):
        self.assertFalse(RP.e_violazione(10000, 10000))   # uguale: ok
        self.assertFalse(RP.e_violazione(9000, 10000))    # meno: ok (e' quello che vogliamo)

    def test_dentro_tolleranza_non_e_violazione(self):
        # noi 101, OTA 100, soglia 102 -> non e' violazione (rumore/valute)
        self.assertFalse(RP.e_violazione(10100, 10000))

    def test_confine_esatto_tolleranza_off_by_one(self):
        # OTA 100.00, tolleranza 2% -> soglia ESATTA 102.00. Confine < vs <=:
        # a 102.00 NON e' violazione (siamo alla soglia), a 102.01 SI'.
        self.assertFalse(RP.e_violazione(10200, 10000), "alla soglia esatta non e' violazione")
        self.assertTrue(RP.e_violazione(10201, 10000), "un cent oltre la soglia E' violazione")

    def test_input_assurdi_non_sollevano(self):
        for n, o in ((None, None), ("x", 100), (100, 0), (-5, 100), (100, -1)):
            try:
                RP.e_violazione(n, o)
            except Exception as ex:
                self.fail("ha sollevato su (%r,%r): %s" % (n, o, ex))


class TestVisibilita(unittest.TestCase):
    def test_badge_vip_spinge_su(self):
        self.assertEqual(RP.punteggio_visibilita(100, {"badge_vip": True}), 115)

    def test_violazione_verificata_penalizza(self):
        self.assertEqual(RP.punteggio_visibilita(100, {"violazioni_verificate": 1}), 60)

    def test_mai_sotto_zero(self):
        self.assertEqual(RP.punteggio_visibilita(10, {"violazioni_verificate": 3}), 0)

    def test_stato_non_dict_non_solleva(self):
        self.assertEqual(RP.punteggio_visibilita(50, None), 50)


class TestStore(unittest.TestCase):
    def setUp(self):
        self.g = _mem()

    def test_segnalazione_fondata_nasce_aperta(self):
        rid = self.g.segnala(alloggio_slug="casa", ota_nome="Booking",
                             nostro_prezzo_cents=12000, ota_prezzo_cents=10000)
        self.assertTrue(rid)
        st = self.g.stato_parita("casa")
        self.assertEqual(st["violazioni_aperte"], 1)
        self.assertFalse(st["badge_vip"])

    def test_segnalazione_infondata_respinta_subito(self):
        # da noi costa MENO: la segnalazione e' infondata -> 'respinto', nessuna violazione aperta
        rid = self.g.segnala(alloggio_slug="casa", ota_nome="Booking",
                             nostro_prezzo_cents=9000, ota_prezzo_cents=10000)
        self.assertTrue(rid)
        st = self.g.stato_parita("casa")
        self.assertEqual(st["violazioni_aperte"], 0)
        self.assertTrue(st["badge_vip"], "senza violazioni l'annuncio merita il Badge VIP")

    def test_verifica_toglie_il_badge_e_penalizza(self):
        rid = self.g.segnala(alloggio_slug="casa", ota_nome="Booking",
                             nostro_prezzo_cents=12000, ota_prezzo_cents=10000)
        self.g.risolvi(rid, "verificato")
        st = self.g.stato_parita("casa")
        self.assertEqual(st["violazioni_verificate"], 1)
        self.assertTrue(st["penalita"])
        self.assertLess(RP.punteggio_visibilita(100, st), 100, "una violazione verificata DEVE penalizzare")

    def test_annuncio_pulito_ha_badge(self):
        st = self.g.stato_parita("mai-segnalato")
        self.assertTrue(st["badge_vip"])
        self.assertEqual(RP.punteggio_visibilita(100, st), 115)

    def test_slug_vuoto_o_ota_zero_rifiutati(self):
        self.assertIsNone(self.g.segnala(alloggio_slug="", ota_nome="B",
                                         nostro_prezzo_cents=100, ota_prezzo_cents=100))
        self.assertIsNone(self.g.segnala(alloggio_slug="casa", ota_nome="B",
                                         nostro_prezzo_cents=100, ota_prezzo_cents=0))

    def test_risolvi_esito_non_valido(self):
        rid = self.g.segnala(alloggio_slug="casa", ota_nome="B",
                             nostro_prezzo_cents=12000, ota_prezzo_cents=10000)
        self.assertFalse(self.g.risolvi(rid, "boh"))
        self.assertTrue(self.g.risolvi(rid, "respinto"))

    def test_il_link_e_la_valuta_dell_altro_sito_si_rileggono(self):
        self.g.segnala(alloggio_slug="casa", ota_nome="B", ota_url="https://altro.example/casa",
                       nostro_prezzo_cents=12000, ota_prezzo_cents=10000, valuta="gbp")
        letta = self.g.segnalazioni()[0]
        self.assertEqual(("https://altro.example/casa", "GBP"), (letta["ota_url"], letta["valuta"]))

    def test_l_archivio_in_memoria_serve_anche_un_altro_thread(self):
        # il server risponde da piu' thread: quello che scrive non e' quello che ha aperto
        g = RP.crea_gestore_rate_parity(":memory:")
        with ThreadPoolExecutor(1) as altro:
            self.assertTrue(altro.submit(lambda: g.segnala(
                alloggio_slug="casa", ota_nome="B", nostro_prezzo_cents=12000,
                ota_prezzo_cents=10000)).result())
        self.assertEqual(1, len(g.segnalazioni()))


GIORNO = 86400


class TestLEsitoDiUnaCasa(unittest.TestCase):
    """Voce 314: «mai per a posto un annuncio non controllato». L'esito lo decide l'ULTIMO
    confronto fatto su OGNI sito, e un confronto vecchio non vale piu'."""

    def setUp(self):
        self.ora = [1_800_000_000]
        self.g = RP.crea_gestore_rate_parity(":memory:", orologio=lambda: self.ora[0])

    def visto(self, ota, nostro, loro, num=7, **altro):
        rid = self.g.segnala(alloggio_slug="casa", alloggio_num=num, ota_nome=ota,
                             nostro_prezzo_cents=nostro, ota_prezzo_cents=loro, **altro)
        self.assertTrue(rid)
        self.ora[0] += 60

    def esito(self, num=7):
        return self.g.esito(num, self.g.controlli())

    def test_mai_guardata_e_da_controllare(self):
        self.assertEqual("da_controllare", self.esito()["esito"])

    def test_uguale_o_meno_e_a_posto_e_scade(self):
        self.visto("booking", 10000, 10000)
        self.assertEqual("a_posto", self.esito()["esito"])
        self.ora[0] += RP.GIORNI_VALIDITA * GIORNO - 60
        self.assertEqual("a_posto", self.esito()["esito"], "scaduta un attimo prima del termine")
        self.ora[0] += 1
        self.assertEqual("da_controllare", self.esito()["esito"], "un confronto vecchio vale ancora")

    def test_un_sito_a_posto_non_copre_quello_dove_costa_meno(self):
        self.visto("airbnb", 12000, 10000)
        self.visto("booking", 12000, 12000)
        self.assertEqual("costa_di_piu", self.esito()["esito"])
        self.assertEqual(["airbnb"], [c["ota_nome"] for c in self.esito()["piu_bassi"]])

    def test_costa_di_piu_non_scade_finche_non_si_riguarda_quel_sito(self):
        self.visto("airbnb", 12000, 10000)
        self.ora[0] += 10 * RP.GIORNI_VALIDITA * GIORNO
        self.assertEqual("costa_di_piu", self.esito()["esito"])
        self.visto("airbnb", 10000, 10000)
        self.assertEqual("a_posto", self.esito()["esito"])

    def test_verificata_da_una_persona_costa_ancora_di_piu(self):
        self.visto("airbnb", 12000, 10000)
        self.assertTrue(self.g.risolvi(self.g.segnalazioni()[0]["id"], esito="verificato"))
        self.assertEqual("costa_di_piu", self.esito()["esito"])

    def test_cancellata_sparisce_anche_dai_byte_del_file(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        nome = os.path.join(d, "p.db")
        g = RP.crea_gestore_rate_parity(nome)
        g.segnala(alloggio_slug="villa-zanzibar", alloggio_num=1, ota_nome="booking",
                  nostro_prezzo_cents=1, ota_prezzo_cents=1)

        def byte():
            con = sqlite3.connect(nome)
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.close()
            with open(nome, "rb") as f:
                return f.read()
        self.assertIn(b"villa-zanzibar", byte(), "PREMESSA")
        self.assertEqual(1, g.cancella_alloggio("villa-zanzibar"))
        self.assertNotIn(b"villa-zanzibar", byte())

    def test_una_casa_che_non_sta_su_quel_sito_non_e_a_posto(self):
        self.visto("booking", 10000, 0, assente=True)
        self.assertEqual("assente", self.esito()["esito"])
        self.visto("airbnb", 10000, 10000)
        self.assertEqual("a_posto", self.esito()["esito"])

    def test_assente_copre_il_prezzo_di_prima_su_quel_sito(self):
        self.visto("airbnb", 12000, 10000)
        self.visto("airbnb", 12000, 0, assente=True)
        self.assertEqual("assente", self.esito()["esito"])

    def test_una_casa_nuova_con_lo_stesso_indirizzo_non_eredita_niente(self):
        # cancellata una casa, il suo indirizzo torna libero e lo puo' prendere un altro host
        self.visto("booking", 10000, 10000, num=7)
        self.assertEqual("da_controllare", self.esito(num=8)["esito"])

    def test_si_cancella_tutto_di_una_casa_e_solo_di_quella(self):
        # il catalogo distingue le maiuscole: «Casa» e «casa» sono due case, anche di due host
        self.visto("booking", 10000, 10000)
        self.assertTrue(self.g.segnala(alloggio_slug="Casa", alloggio_num=8, ota_nome="booking",
                                       nostro_prezzo_cents=12000, ota_prezzo_cents=10000))
        self.assertEqual((0, 1), tuple(self.g.stato_parita(s)["violazioni_aperte"]
                                       for s in ("casa", "Casa")))
        self.assertEqual(1, self.g.cancella_alloggio("casa"))
        self.assertEqual(["Casa"], [r["alloggio_slug"] for r in self.g.segnalazioni()])
        self.assertEqual(0, self.g.cancella_alloggio(""))
        # e anche chi cancella cerca il nome com'e' scritto, se no «Casa» terrebbe i suoi
        self.assertEqual(1, self.g.cancella_alloggio("Casa"))
        self.assertEqual([], self.g.segnalazioni())


class TestLeNottiDaConfrontare(unittest.TestCase):
    def righe(self, giorni, minimo=1, **cambi):
        riga = {"unita_totali": 1, "unita_occupate": 0, "chiuso": 0, "min_notti": minimo,
                "prezzo_netto_cents": 9000}
        return {"2027-03-%02d" % g: {**riga, **cambi.get("g%d" % g, {})} for g in giorni}

    def test_sono_sempre_libere_e_di_fila(self):
        righe = self.righe(range(1, 21), g5={"unita_occupate": 1}, g9={"chiuso": 1},
                           g13={"prezzo_netto_cents": 0})
        visti = {RP.scegli_notti(righe, "casa%d" % n) for n in range(200)}
        self.assertGreater(len(visti), 5, "sempre le stesse notti: l'host le puo' indovinare")
        for arrivo, partenza in visti:
            a, p = int(arrivo[-2:]), int(partenza[-2:])
            self.assertEqual(2, p - a)
            self.assertFalse({5, 9, 13} & set(range(a, p)), (arrivo, partenza))
            self.assertLessEqual(p, 21)

    def test_rispetta_il_minimo_di_notti(self):
        self.assertEqual(("2027-03-01", "2027-03-06"),
                         RP.scegli_notti(self.righe(range(1, 6), minimo=5), "x"))

    def test_una_notte_sola_se_non_ce_ne_sono_due(self):
        self.assertEqual(("2027-03-04", "2027-03-05"), RP.scegli_notti(self.righe([4]), "x"))

    def test_niente_di_libero_e_none(self):
        self.assertIsNone(RP.scegli_notti({}, "x"))
        self.assertIsNone(RP.scegli_notti(self.righe([4, 6, 8], minimo=3), "x"))


class TestILink(unittest.TestCase):
    def test_portano_citta_date_e_ospiti(self):
        link = RP.link_di_ricerca("Casa Mare & Sole", "Forlì", "2027-03-01", "2027-03-03", 2, "EUR")
        self.assertEqual(set(RP.OTA), set(link))
        for sito, url in link.items():
            u = urllib.parse.urlsplit(url)
            self.assertEqual("https", u.scheme)
            self.assertIn("Casa Mare & Sole", urllib.parse.unquote_plus(url), sito)
            self.assertIn("Forlì", urllib.parse.unquote_plus(url), sito)
            # un sito, un nome: «altri siti» insieme si coprono i prezzi l'uno con l'altro
            self.assertIn(sito + ".com", urllib.parse.unquote_plus(url))
            self.assertNotIn(" ", url)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(link["booking"]).query)
        self.assertEqual((["2027-03-01"], ["2027-03-03"], ["2"]),
                         (q["checkin"], q["checkout"], q["group_adults"]))
        self.assertEqual("www.booking.com", urllib.parse.urlsplit(link["booking"]).hostname)
        # la pagina dell'altro sito si apre nella valuta della casa: il numero letto li' si scrive qui
        for valuta in ("EUR", "JPY"):
            url = RP.link_di_ricerca("Casa", "Kyoto", "2027-03-01", "2027-03-03", 2, valuta)["booking"]
            self.assertEqual([valuta], urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["selected_currency"])


class TestIlControlloACampione(unittest.TestCase):
    """Dalle rotte vere del pannello: il server sceglie case e notti e calcola il nostro prezzo;
    il prezzo dell'altro sito lo scrive una persona; se da noi costa di piu' il fondatore lo sa."""

    ADMIN = {"X-Admin-Key": "ak"}
    PRIVATI = False

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        amb = mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0", "PAGA_STRUTTURA_ATTIVO": "1"})
        amb.start()
        self.addCleanup(amb.stop)
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo=self.d + "/c.db",
            db_inventario=self.d + "/i.db", db_registro_host=self.d + "/r.db",
            db_accettazioni=self.d + "/a.db", db_parita=self.d + "/parita.db",
            email_alert="capo@example.com", privati_solo_struttura=self.PRIVATI))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        self.sis.email_provider = object()
        self.posta = []
        p = mock.patch("fase83_server._spedisci_email",
                       lambda _p, a, o, c, t="", r="": self.posta.append((a, o, c, t)))
        p.start()
        self.addCleanup(p.stop)
        s, o = self.g("POST", "/api/host/registrazione", {
            "email": "host@example.com", "password": "password123", "accetta_termini": True,
            "accetta_clausole": True, "accetta_privacy": True, "lang": "fr",
            "versione": CONTRATTO_HOST_VERSIONE, "doc_sha256": doc_sha256()})
        self.assertEqual(201, s, o)
        self.host, self.hid = {"X-Host-Token": o["token"]}, o["host_id"]
        self.pubblica("casa-mare", "Casa Mare")
        self.posta.clear()

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def pubblica(self, slug, titolo, notti=20, prezzo=9000, **altro):
        s, o = self.g("POST", "/api/host/pubblica", {
            "slug": slug, "titolo": titolo, "citta": "Lyon", "paese": "FR",
            "prezzo_notte_cents": prezzo, "capacita": 2, "paga_in_struttura": True, **altro}, self.host)
        self.assertIn(s, (200, 201), o)
        oggi = datetime.date.today()
        if notti:
            s, o = self.g("POST", "/api/host/disponibilita_range", {
                "alloggio_id": slug, "da": (oggi + datetime.timedelta(5)).isoformat(),
                "a": (oggi + datetime.timedelta(5 + notti)).isoformat(),
                "unita_totali": 1, "prezzo_netto_cents": prezzo}, self.host)
            self.assertEqual(200, s, o)

    def campione(self):
        s, o = self.g("GET", "/api/admin/parita", None, self.ADMIN)
        self.assertEqual(200, s, o)
        return o

    def campione_di(self, slug):
        """La scheda di UNA casa, anche se oggi non e' fra quelle estratte."""
        casa = next(c for c in self.r._case_online().values() if c["slug"] == slug)
        return self.r._casa_da_confrontare(casa, datetime.date.today())

    def scrivi(self, casa, ota="booking", **altro):
        corpo = {"slug": casa["slug"], "ota": ota, "check_in": casa["check_in"],
                 "check_out": casa["check_out"], "ospiti": casa["ospiti"], "alla_pari": True,
                 "valuta": casa["valuta"], "ota_prezzo_cents": casa["nostro_prezzo_cents"], **altro}
        return self.g("POST", "/api/admin/parita", corpo, self.ADMIN)

    def premo_salva(self, casa, prezzo, sito="booking", risposta=None, assente=False):
        """(corpo mandato, scritta mostrata): node esegue i pezzi VERI di `admin.html` e `app.js`.
        Con `assente` il pulsante premuto e' «non c'e'» invece di «salva»."""
        pagina, comune = letto("admin.html"), letto("app.js")
        pezzi = [re.findall(regola, pagina) for regola in (
            r"(?m)^const PZ_SITI = .*$", r"(?ms)^async function salvaPrezzo\(.*?^\}")]
        self.assertEqual([1, 1], [len(p) for p in pezzi], "PREMESSA: il pezzo non si trova")
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: il pezzo della pagina non si puo' eseguire qui")
        prova = """const detto = [], API = '', LANG = 'it', key = () => '', T = k => k, PZ = [%s];
const campi = {pzs_0: {value: %s}, pzp_0: {value: %s}, pza_0: {checked: true},
  pzr_0: {style: {}, set textContent(t) { detto.push(t); }}};
const document = {getElementById: id => campi[id]}, money = (c, v) => c + ' ' + v;
const fraseErrore = c => c, codRete = e => '' + e, window = {};
%s
const BV = window.BV;
let corpo = null; const RISPOSTA = %s;
const fetchTempo = async (u, o) => { corpo = JSON.parse(o.body);
  return {status: RISPOSTA[0], json: async () => RISPOSTA[1]}; };
%s
%s
salvaPrezzo(0, %s).then(() => console.log(JSON.stringify([corpo, detto[0], Object.keys(PZ_SITI)])));
""" % (json.dumps(casa), json.dumps(sito), json.dumps(prezzo), comune,
       json.dumps(risposta or (0, None)), pezzi[0][0], pezzi[1][0], json.dumps(assente))
        # non sulla riga di comando: con dentro app.js e' troppo lunga per Windows
        e = subprocess.run([node, "-"], input=prova, capture_output=True,  # nosec B603  # noqa: S603
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, e.returncode, e.stderr[-600:])
        corpo, detto, siti = json.loads(e.stdout)
        self.assertEqual(sorted(RP.OTA), sorted(siti), "la pagina e il server non hanno gli stessi siti")
        return corpo, detto

    def dalla_pagina(self, casa, prezzo, sito="booking"):
        """Quello che parte dalla pagina arriva al server vero, e la risposta torna alla pagina."""
        risposta = self.g("POST", "/api/admin/parita", self.premo_salva(casa, prezzo, sito)[0], self.ADMIN)
        return risposta, self.premo_salva(casa, prezzo, sito, risposta)[1]

    def test_il_giro_intero(self):
        o = self.campione()
        self.assertEqual({"costa_di_piu": 0, "a_posto": 0, "assente": 0, "da_controllare": 1},
                         o["conta"])
        casa = o["campione"][0]
        s, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa-mare", "check_in": casa["check_in"],
            "check_out": casa["check_out"], "party": casa["ospiti"]})
        self.assertEqual((200, q["totale_cents"], "EUR"),
                         (s, casa["nostro_prezzo_cents"], casa["valuta"]))
        self.assertIn(casa["check_in"], casa["link"]["booking"])
        # da noi costa di piu': il fondatore lo sa e la casa va fra quelle da chiamare
        s, e = self.scrivi(casa, "airbnb", ota_prezzo_cents=casa["nostro_prezzo_cents"] - 3000)
        self.assertEqual((201, True, "costa_di_piu", 3000, True),
                         (s, e["ok"], e["esito"], e["differenza_cents"], e["avvisato"]), e)
        (a, ogg, corpo, _t), = self.posta
        self.assertEqual("capo@example.com", a)
        self.assertIn("casa-mare", ogg + corpo)
        o = self.campione()
        self.assertEqual((1, 0), (o["conta"]["costa_di_piu"], o["conta"]["a_posto"]))
        self.assertEqual(["casa-mare"], [c["slug"] for c in o["da_chiamare"]])
        self.assertEqual("airbnb", o["da_chiamare"][0]["piu_bassi"][0]["ota_nome"])
        # un altro sito a posto non la toglie da li'; lo stesso sito si'
        self.assertEqual("costa_di_piu", self.scrivi(casa, "booking")[1]["esito"])
        self.assertEqual("a_posto", self.scrivi(casa, "airbnb")[1]["esito"])
        o = self.campione()
        self.assertEqual((0, 1), (o["conta"]["costa_di_piu"], o["conta"]["a_posto"]))
        self.assertEqual(1, len(self.posta), "un prezzo a posto non manda email")

    def test_si_confronta_quello_che_l_ospite_spende_tassa_compresa(self):
        """Il conto rifatto a mano: le notti piu' la tassa. Chi paga in struttura spende lo stesso
        (il servizio lo paga l'host), e l'acconto da solo non e' il prezzo."""
        self.pubblica("con-tassa", "Con Tassa", tassa_pp_notte_cents=150)
        casa = self.campione_di("con-tassa")
        notti = (datetime.date.fromisoformat(casa["check_out"])
                 - datetime.date.fromisoformat(casa["check_in"])).days
        self.assertEqual((notti * 2 * 150, notti * (9000 + 2 * 150)),
                         (casa["tassa_soggiorno_cents"], casa["nostro_prezzo_cents"]))

    def test_si_vedono_tutte_quelle_da_chiamare_e_l_email_non_esegue_il_titolo(self):
        self.pubblica("casa-lago", "Casa <b>Lago</b> & Figli")
        for slug in ("casa-mare", "casa-lago"):
            self.assertEqual("costa_di_piu", self.scrivi(self.campione_di(slug),
                                                         ota_prezzo_cents=100)[1]["esito"])
        self.assertEqual({"casa-mare", "casa-lago"}, {c["slug"] for c in self.campione()["da_chiamare"]})
        titolo = self.campione_di("casa-lago")["titolo"]
        self.assertIn("&", titolo, "PREMESSA: il titolo arriva com'e' scritto")
        self.assertIn(html.escape(titolo), self.posta[1][2])
        self.assertNotIn(titolo, self.posta[1][2])

    def test_chi_costa_di_piu_da_noi_non_perde_visibilita(self):
        # Reg. UE 2022/720 art. 5: niente parita' imposta, ne' per contratto ne' con la vetrina
        self.pubblica("casa-lago", "Casa Lago")
        prima = self.g("GET", "/api/catalogo")
        casa = [c for c in self.campione()["campione"] if c["slug"] == "casa-lago"][0]
        self.scrivi(casa, ota_prezzo_cents=100)
        self.assertEqual(prima, self.g("GET", "/api/catalogo"))

    def test_senza_un_confronto_vero_non_si_scrive_niente(self):
        casa = self.campione()["campione"][0]
        frasi = letto("app.js")
        for cambio, atteso in (
                ({"alla_pari": False}, (422, "confronto_non_alla_pari")),
                ({"alla_pari": "si"}, (422, "confronto_non_alla_pari")),
                ({"ota_prezzo_cents": 0}, (422, "prezzo_non_valido")),
                ({"ota_prezzo_cents": True}, (422, "prezzo_non_valido")),
                ({"ota_prezzo_cents": "100"}, (422, "prezzo_non_valido")),
                ({"ota_prezzo_cents": 10 ** 12}, (422, "prezzo_non_valido")),
                ({"ota": "sconosciuta"}, (422, "sito_non_valido")),
                ({"ota": "altra"}, (422, "sito_non_valido")),
                ({"valuta": "JPY"}, (409, "valuta_cambiata")),
                ({"valuta": None}, (409, "valuta_cambiata")),
                ({"slug": "mai-vista"}, (404, "alloggio_non_trovato")),
                ({"check_in": "ieri"}, (409, "notti_non_prenotabili")),
                ({"ospiti": 9}, (409, "notti_non_prenotabili"))):
            s, o = self.scrivi(casa, **cambio)
            self.assertEqual(atteso, (s, o.get("errore")), cambio)
            self.assertEqual(8, len(re.findall(r"[{,]%s:'[^']{12,}'" % o["errore"], frasi)),
                             "%s: chi legge il pannello non ha la frase in tutte le lingue" % o["errore"])
        self.assertEqual((400, {"errore": "json_non_valido"}),
                         self.r.gestisci("POST", "/api/admin/parita", {}, "[1]", self.ADMIN))
        self.assertEqual([], self.sis.parita.segnalazioni())
        self.assertEqual([], self.posta)

    def test_non_trovata_su_quel_sito(self):
        casa = self.campione()["campione"][0]
        s, o = self.scrivi(casa, assente=True, ota_prezzo_cents=None, alla_pari=False)
        self.assertEqual((201, "assente"), (s, o["esito"]), o)
        self.assertEqual({"costa_di_piu": 0, "a_posto": 0, "assente": 1, "da_controllare": 0},
                         self.campione()["conta"])

    def test_solo_le_case_online_e_prima_quelle_mai_guardate(self):
        for n in range(6):
            self.pubblica("casa-%d" % n, "Casa %d" % n)
        self.pubblica("senza-notti", "Senza Notti", notti=0)
        self.assertEqual(200, self.g("POST", "/api/host/stato",
                                     {"slug": "casa-5", "stato": "sospeso"}, self.host)[0])
        o = self.campione()
        self.assertEqual(7, o["conta"]["da_controllare"], "le case non online non si contano")
        self.assertEqual(5, len(o["campione"]))
        self.assertNotIn("casa-5", [c["slug"] for c in o["campione"]])
        for casa in o["campione"]:
            self.assertEqual("a_posto", self.scrivi(casa)[1]["esito"])
        o = self.campione()
        self.assertEqual((5, 2), (o["conta"]["a_posto"], o["conta"]["da_controllare"]))
        self.assertEqual(1, len(o["campione"]), "si rilegge chi e' a posto")
        self.assertEqual(1, o["senza_prezzo"], "una casa senza notti libere va detta")

    def test_se_l_host_cambia_valuta_il_prezzo_scritto_prima_non_vale(self):
        """Voce 434 (a): scritto guardando un prezzo in euro, salvato quando la casa e' in yen."""
        casa = self.campione()["campione"][0]
        visto = "%.2f" % (casa["nostro_prezzo_cents"] / 100 - 30)
        self.pubblica("casa-mare", "Casa Mare", notti=0, valuta="JPY")
        adesso = self.campione()["campione"][0]
        self.assertEqual(("EUR", "JPY"), (casa["valuta"], adesso["valuta"]), "PREMESSA")
        risposta, detto = self.dalla_pagina(casa, visto)
        self.assertEqual((409, {"errore": "valuta_cambiata"}), risposta)
        self.assertIn("valuta_cambiata", detto)
        self.assertEqual([], self.sis.parita.segnalazioni())
        self.assertEqual(201, self.scrivi(adesso)[0])
        self.assertEqual(["JPY"], [r["valuta"] for r in self.sis.parita.segnalazioni()])

    def test_dalla_pagina_al_server(self):
        casa = self.campione()["campione"][0]
        (s, o), detto = self.dalla_pagina(casa, "%.2f" % (casa["nostro_prezzo_cents"] / 100), "agoda")
        self.assertEqual((201, "a_posto"), (s, o["esito"]), o)
        self.assertIn("pz_ok", detto)
        self.assertNotIn("pz_resta", detto)
        self.assertEqual("agoda", self.sis.parita.segnalazioni()[0]["ota_nome"])
        # a posto su un sito, ma su un altro da noi costa di piu': la pagina dice che l'host va chiamato
        (s, o), detto = self.dalla_pagina(casa, "1", "booking")
        self.assertEqual((201, True), (s, o["piu_alto"]), o)
        (s, o), detto = self.dalla_pagina(casa, "%.2f" % (casa["nostro_prezzo_cents"] / 100), "agoda")
        self.assertEqual((201, "costa_di_piu"), (s, o["esito"]), o)
        self.assertIn("pz_ok", detto)
        self.assertIn("pz_resta", detto)

    def test_il_punto_delle_migliaia_non_e_una_virgola(self):
        """Voce 435: «1.200» e' milleduecento, non un euro e venti. Lo legge `BV.toCents`, la stessa
        funzione con cui l'host mette il prezzo della sua casa."""
        casa = self.campione()["campione"][0]
        for scritto, valuta, cent in (
                ("1.200", "EUR", 120000), ("12.345", "EUR", 1234500), ("1.200", "JPY", 1200),
                ("1.20", "EUR", 120), ("1200.5", "EUR", 120050), ("89.99", "EUR", 8999),
                ("1.200,50", "EUR", 120050), ("1200", "JPY", 1200)):
            with self.subTest(scritto=scritto, valuta=valuta):
                corpo, _detto = self.premo_salva(dict(casa, valuta=valuta), scritto)
                self.assertEqual(cent, corpo["ota_prezzo_cents"])
        for scritto in ("1.20050", "0.125"):    # si legge in due modi: falso «da noi costa di piu'»
            with self.subTest(scritto=scritto):
                corpo, detto = self.premo_salva(casa, scritto)
                self.assertIsNone(corpo)
                self.assertIn("cifra_non_chiara", detto)
                # «non c'e'» non ha un prezzo: una cifra rimasta nella casella non lo deve fermare
                corpo, _detto = self.premo_salva(casa, scritto, assente=True)
                self.assertIsNotNone(corpo, "«non c'e'» fermato da una cifra che non serve")
                self.assertEqual((True, 0), (corpo["assente"], corpo["ota_prezzo_cents"]))
        self.assertIn("const toCents = BV.toCents;", letto("host.html"), "l'host legge in un altro modo")

    def test_una_casa_gia_guardata_torna_anche_se_ce_ne_sono_di_mai_viste(self):
        """Voce 434 (c): con la precedenza a quelle mai viste, un confronto scaduto non torna piu'
        finche' ce ne sono altre. L'ordine e' a sorte ogni giorno: in pochi giorni tocca a tutte."""
        for n in range(7):
            self.pubblica("casa-%d" % n, "Casa %d" % n)
        self.assertEqual(201, self.scrivi(self.campione_di("casa-mare"))[0])
        self.sis.parita._ora = lambda: int(time.time()) + (RP.GIORNI_VALIDITA + 1) * GIORNO
        self.assertEqual(8, self.campione()["conta"]["da_controllare"], "PREMESSA: e' scaduta")
        viste = set()
        for dopo in range(15):
            class Giorno(datetime.date):
                @classmethod
                def today(cls, piu=dopo):
                    return cls.fromordinal(datetime.datetime.now().toordinal() + piu)
            with mock.patch("datetime.date", Giorno):
                viste |= {c["slug"] for c in self.campione()["campione"]}
        self.assertEqual({"casa-mare"} | {"casa-%d" % n for n in range(7)}, viste)

    def test_tolta_la_casa_se_ne_vanno_i_suoi_confronti(self):
        """Voce 434 (d): restavano, e cancellato poi l'host non li trovava piu' nessuno."""
        self.pubblica("casa-lago", "Casa Lago")
        for casa in self.campione()["campione"]:
            self.assertEqual(201, self.scrivi(casa)[0])
        with mock.patch.object(self.sis.parita, "cancella_alloggio",
                               side_effect=sqlite3.OperationalError("x")), \
                self.assertLogs("core_auto", "ERROR"):
            s, o = self.g("POST", "/api/host/alloggio_elimina", {"slug": "casa-mare"}, self.host)
        self.assertEqual((503, "service_unavailable"), (s, o["errore"]))
        self.assertTrue(self.sis.catalogo.dettaglio("casa-mare"), "la casa c'e' ancora: si riprova")
        s, o = self.g("POST", "/api/host/alloggio_elimina", {"slug": "casa-mare"}, self.host)
        self.assertEqual(200, s, o)
        self.assertEqual(["casa-lago"], [r["alloggio_slug"] for r in self.sis.parita.segnalazioni()])

    def test_solo_un_amministratore(self):
        for m, corpo in (("GET", None), ("POST", {"slug": "casa-mare"})):
            for h in ({}, self.host, {"X-Admin-Key": "sbagliata"}):
                self.assertEqual((401, {"errore": "unauthorized"}),
                                 self.g(m, "/api/admin/parita", corpo, h))

    def test_archivio_rotto_e_riprova_mai_a_posto(self):
        casa = self.campione()["campione"][0]
        with mock.patch.object(self.sis.parita, "_cf", side_effect=sqlite3.OperationalError("x")), \
                self.assertLogs("core_auto", "ERROR") as reg:
            for esito in (self.g("GET", "/api/admin/parita", None, self.ADMIN), self.scrivi(casa)):
                self.assertEqual((503, {"errore": "service_unavailable"}), esito)
        self.assertIn("PREZZI ALTROVE", "".join(reg.output))
        self.assertTrue(all(r.exc_info for r in reg.records), "nel registro manca il perche'")
        self.assertEqual([], self.posta)

    def test_si_contano_anche_le_case_oltre_la_prima_pagina(self):
        # il catalogo ne da' cento alla volta: con cento giuste la pagina dopo si legge lo stesso
        ora = [time.time()]
        with mock.patch.object(self.r._tetto_pubblica, "_now", lambda: ora[0]):
            for n in range(100):
                ora[0] += 61            # il tetto al minuto resta acceso: passa il tempo
                self.pubblica("tante-%d" % n, "Tante %d" % n, notti=0)
        o = self.campione()
        self.assertEqual(101, o["conta"]["da_controllare"])
        # e quelle senza notti libere, per quante siano, non nascondono l'unica che si puo' guardare
        self.assertEqual((["casa-mare"], 100), ([c["slug"] for c in o["campione"]], o["senza_prezzo"]))
        # e quelle da chiamare si vedono tutte: di una tagliata dall'elenco non si saprebbe mai
        case = self.r._case_online().values()
        for casa in case:
            self.assertTrue(self.sis.parita.segnala(
                alloggio_slug=casa["slug"], ota_nome="booking", ota_prezzo_cents=100,
                nostro_prezzo_cents=9000, alloggio_num=casa["id"]))
        o = self.campione()
        self.assertEqual((101, {c["slug"] for c in case}),
                         (o["conta"]["costa_di_piu"], {c["slug"] for c in o["da_chiamare"]}))

    def test_email_spenta_si_dice(self):
        casa = self.campione()["campione"][0]
        self.sis.email_provider = None
        with self.assertLogs("core_auto", "ERROR") as reg:
            s, o = self.scrivi(casa, ota_prezzo_cents=100)
        self.assertEqual((201, "costa_di_piu", False), (s, o["esito"], o["avvisato"]))
        self.assertIn("email_spenta", "".join(reg.output))

    def test_resta_scritto_chi_ha_confrontato(self):
        casa = self.campione()["campione"][0]
        with self.assertLogs("core_auto", "INFO") as reg:
            self.r.gestisci("POST", "/api/admin/parita", {}, json.dumps({
                "slug": casa["slug"], "ota": "vrbo", "assente": True, "check_in": casa["check_in"],
                "check_out": casa["check_out"], "ospiti": casa["ospiti"]}),
                dict(self.ADMIN, **{"X-Forwarded-For": "203.0.113.9"}))
        righe = [r for r in reg.output if "ADMIN_ACTION" in r]
        self.assertEqual(1, len(righe), reg.output)
        for cosa in ("casa-mare", "vrbo", "203.0.113.9"):
            self.assertIn(cosa, righe[0])
        # CodeQL sulla PR #461 (py/log-injection): se un giorno il controllo del sito cede, un a-capo
        # non deve fabbricare nel giornale una riga finta. Il cedimento si costruisce a mano (D19).
        with mock.patch.object(RP, "OTA", (*RP.OTA, "vrbo\nFINTA")), \
                self.assertLogs("core_auto", "INFO") as reg:
            self.assertEqual(201, self.scrivi(casa, ota="vrbo\nFINTA", ota_prezzo_cents=100)[0])
        righe = [m for m in (r.getMessage() for r in reg.records) if "FINTA" in m]
        self.assertEqual((2, []), (len(righe), [m for m in righe if "\n" in m]), righe)

    def test_cancellato_l_host_non_resta_niente(self):
        self.scrivi(self.campione()["campione"][0])
        self.assertEqual(1, len(self.sis.parita.segnalazioni()))
        rep = cancella_attivita_host(self.sis, self.hid)
        self.assertEqual((True, 1), (rep["ok"], rep["cancellati"].get("parita")), rep)
        self.assertEqual([], self.sis.parita.segnalazioni())

    def test_se_i_confronti_non_si_cancellano_non_si_dice_fatto(self):
        """Voce 434 (d): la casa porta il nome, il confronto porta la casa. Se quello non si
        cancella non si cancella altro: dopo, senza la casa, non lo troverebbe piu' nessuno."""
        self.scrivi(self.campione()["campione"][0])
        with mock.patch.object(self.sis.parita, "cancella_alloggio",
                               side_effect=sqlite3.OperationalError("x")), \
                self.assertRaises(sqlite3.OperationalError):
            cancella_attivita_host(self.sis, self.hid)
        self.assertEqual(1, self.campione()["conta"]["a_posto"], "la casa c'e' ancora: si riprova")
        self.assertTrue(cancella_attivita_host(self.sis, self.hid)["ok"])
        self.assertEqual([], self.sis.parita.segnalazioni())


class TestLaCasaDiUnPrivato(TestIlControlloACampione):
    """Voce 316: la casa di un privato si paga solo in struttura. Si confronta il prezzo che
    l'ospite spende davvero li', non quello online che nessuno gli puo' chiedere."""

    PRIVATI = True

    def test_il_giro_intero(self):
        casa = self.campione()["campione"][0]
        q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa-mare", "check_in": casa["check_in"],
            "check_out": casa["check_out"], "party": casa["ospiti"]})[1]
        self.assertTrue(q["solo_in_struttura"])
        self.assertEqual(q["paga_in_struttura"]["ospite_paga_totale_cents"],
                         casa["nostro_prezzo_cents"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
