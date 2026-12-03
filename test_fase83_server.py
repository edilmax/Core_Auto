"""
Test Fase 83 - Server HTTP (RouterHTTP puro).

Copre: health/lingue/i18n, catalogo (vuoto/popolato/traduzione servizi per lingua),
dettaglio/404, flusso concierge quote->book via HTTP, MCP JSON-RPC, host pubblica +
disponibilita' (auth X-Host-Key), errori (json invalido/rotta ignota/sistema spento),
mai solleva. Usa un SistemaCasaVIP reale (fase81).
"""
import contextlib
import datetime
import http.client
import io
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, quote, urlencode, urlparse

import fase83_server
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
from test_blocco_carta import AK as _AK_BLOCCO, HK as _HK_BLOCCO, StripeColBlocco, _vero
from test_blocco_carta import _Base as _BancoDelBlocco, _ConLeSpie as _SpieDelBlocco
from test_fase203_ical_orologio import _PostoInterno
from test_rimborso_torna_da_ogni_strada import _BancoDelleStrade
from test_fase160_escrow_garanzia import nella_finestra
from test_movimenti_giornale import _BancoDeiBonifici, _StripeDeiBonifici
from test_ritenuta import _Base as _BancoDellaRitenuta
from test_financial_controller import _BancoOffset, HK as _HK_FC, CI as _CI_FC, CO as _CO_FC
import test_race_hold_conferma as _thc
# PR #314: i banchi delle prove del pezzo 2, montati qui (solo il modulo: le loro classi non
# entrano in questo file e non si eseguono due volte)
import test_admin_rimborso_money as _tarm
import test_bunker_scaglioni_prove as _tbs
import test_debt_status as _tds
import test_paga_struttura_e2e as _tps
import test_regali_non_superano_la_commissione as _trg
# PR #315: il banco delle prove del pezzo 3 sul blocco della carta (solo il modulo, come sopra)
import test_blocco_carta as _tbc
from decimal import Decimal
from fase58_channel_manager import EsitoPrenotazione
from fase83_server import (
    RouterHTTP, crea_router, percorso_statico_sicuro,
    jsonld_alloggio, pagina_alloggio_html, sitemap_xml, robots_txt, _importo,
    _testo_per_registro,
)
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

SEG = b"0123456789abcdef0123456789abcdef"


def _sistema():
    return crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=SEG))


def _fra(giorni):
    """Una data NEL FUTURO scritta come INTENZIONE, non come cifra sul calendario.

    ⛔ Serve dove il test ha bisogno che il soggiorno debba ANCORA ARRIVARE. Le date
    cablate del resto di questo file vanno benissimo dove l'esito non dipende da «e'
    futuro o passato?»; qui invece dipende, e una cifra sul calendario prima o poi passa.
    Misurato il 2026-08-13: `TestRecensioni.test_flusso_completo` sarebbe diventato rosso
    DA SOLO il **2026-09-02**, il giorno in cui il suo check-out ha smesso di essere futuro.
    L'intenzione non scade; una cifra sul calendario si'."""
    import datetime
    return (datetime.date.today() + datetime.timedelta(days=giorni)).isoformat()


def _popola(sys):
    from fase57_vetrina import SchedaAlloggio
    sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="casa", titolo="Casa",
                                         citta="Roma", prezzo_notte_cents=10000,
                                         capacita=4, servizi=("wifi", "piscina")))
    for g in ("2026-09-01", "2026-09-02"):
        sys.inventario.imposta_disponibilita("casa", g, unita_totali=1,
                                             prezzo_netto_cents=10000)


class TestBase(unittest.TestCase):
    def setUp(self):
        self.r = crea_router(_sistema())

    def test_health(self):
        s, c = self.r.gestisci("GET", "/api/health")
        self.assertEqual(s, 200)
        self.assertEqual(c["status"], "ok")

    def test_lingue(self):
        s, c = self.r.gestisci("GET", "/api/lingue")
        self.assertIn("it", c["lingue"])
        self.assertIn("en", c["lingue"])

    def test_i18n(self):
        s, c = self.r.gestisci("GET", "/api/i18n", {"lang": "en"})
        self.assertEqual(c["lingua"], "en")
        self.assertEqual(c["ui"]["cerca"], "Search")
        self.assertEqual(c["servizi"]["piscina"], "Pool")

    def test_rotta_ignota(self):
        s, _ = self.r.gestisci("GET", "/api/boh")
        self.assertEqual(s, 404)

    def test_sistema_spento(self):
        r = crea_router(crea_sistema(ConfigCasaVIP(abilitato=False)))
        s, _ = r.gestisci("GET", "/api/health")
        self.assertEqual(s, 503)


class TestIlPulsanteDellaControversia(_BancoDelleStrade):
    """⛔ LE GUARDIE DEL FRENO «ARBITRATO» STANNO QUI, NEL TEST DEDICATO DEL SERVER, perche' e'
    il primo occhio che il Giudice della mutazione accende su `fase83_server.py`: il giro
    `--diff HEAD` del 2026-09-04 ha lasciato 10 mutanti vivi su 16 nelle righe nuove di
    `_rimborso_dovuto_scheda` non perche' fossero scoperte, ma perche' le guardie della catena
    (`test_rimborso_torna_da_ogni_strada`) stanno in fondo all'alfabeto e fuori dagli 8 occhi.
    Una guardia per sopravvissuto, nel file che il Giudice guarda per primo (metodo della
    casella 5). Il banco e' quello delle catene (importato): un solo banco, non due copie.

    Riga per riga (numeri del giro del 4 settembre, invecchiano): `gz is not None`/`stato ==
    "risolto"`/`ospite_rimborso == dovuto`/`arbitrato is None` nel freno delle date/`arbitrato
    is not None` nella riga -> `test_..._HA_il_pulsante`; `and`/`or` nel riconoscimento ->
    `..._cifra_diversa`; `or 0` sulla quota host -> `..._quota_host`; `<=` -> `..._al_centesimo`.
    """

    def _controversia_risolta(self, giorno, email, pi, frazione=3, resto=7):
        ci, co = self.date(giorno)
        b, totale = self.prenota(ci, co, email)
        rif = b["riferimento"]
        self.paga(rif, pi)
        s, _c = self.segnala(b)
        self.assertEqual(s, 200, "PREMESSA NON VALIDA: la contestazione non riesce: %r" % (_c,))
        in_garanzia = int((self.sis.garanzia.stato(rif) or {}).get("importo_host_cents") or 0)
        self.assertGreater(in_garanzia, 0, "PREMESSA NON VALIDA: niente in garanzia")
        deciso = in_garanzia // frazione + resto
        s, out = self.g("POST", "/api/admin/controversia/risolvi",
                        {"riferimento": rif, "rimborso_ospite_cents": deciso},
                        {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "PREMESSA NON VALIDA: l'arbitrato non riesce: %r" % (out,))
        return rif, pi, deciso, totale, in_garanzia

    def test_la_riga_della_controversia_risolta_HA_il_pulsante_e_manda_la_cifra_esatta(self):
        rif, pi, deciso, _t, _g = self._controversia_risolta(30, "c1@fase83.it", "pi_c1")
        riga = self.riga(rif)
        self.assertIsNotNone(riga)
        self.assertTrue(riga.get("arbitrato"), "la riga non dice di nascere da un arbitrato: %r" % (riga,))
        self.assertTrue(riga.get("bottone"), "manca il pulsante (manca: %r)" % (riga.get("manca"),))
        self.assertNotIn("date_liberate", riga.get("manca") or [])
        s, o = self.premi(rif)
        self.assertEqual((s, o.get("stato"), o.get("importo_cents")), (200, "rimborsato", deciso), o)
        self.assertEqual([(c["payment_intent"], c["importo_cents"]) for c in self.stripe.creazioni],
                         [(pi, deciso)], "il gateway non ha ricevuto ESATTAMENTE la cifra dell'arbitro")

    def test_senza_pulsante_se_la_garanzia_dice_una_cifra_diversa(self):
        rif, _pi, _d, _t, _g = self._controversia_risolta(32, "c2@fase83.it", "pi_c2")
        vero = self.sis.garanzia.stato

        def diversa(pid):
            st = vero(pid)
            return dict(st, ospite_rimborso_cents=int(st["ospite_rimborso_cents"]) + 1) \
                if (st and pid == rif) else st
        self.sis.garanzia.stato = diversa
        try:
            riga = self.riga(rif)
            self.assertFalse(riga.get("arbitrato"))
            self.assertFalse(riga.get("bottone"), "pulsante con una cifra diversa in garanzia: %r" % (riga,))
            self.assertIn("date_liberate", riga.get("manca") or [])
            self.assertEqual(self.premi(rif)[0], 409)
            self.assertEqual(self.stripe.creazioni, [])
        finally:
            self.sis.garanzia.stato = vero

    def test_senza_pulsante_se_quota_host_piu_rimborso_superano_il_pagato(self):
        rif, _pi, _d, _t, _g = self._controversia_risolta(34, "c3@fase83.it", "pi_c3")
        vero = self.sis.garanzia.stato

        def gonfiata(pid):
            st = vero(pid)
            return dict(st, host_riceve_cents=10 ** 9) if (st and pid == rif) else st
        self.sis.garanzia.stato = gonfiata
        try:
            riga = self.riga(rif)
            self.assertTrue(riga.get("arbitrato"))
            self.assertFalse(riga.get("bottone"), "pulsante oltre il pagato: %r" % (riga,))
            self.assertIn("arbitrato_supera_il_pagato", riga.get("manca") or [])
            self.assertEqual(self.premi(rif)[0], 409)
            self.assertEqual(self.stripe.creazioni, [])
        finally:
            self.sis.garanzia.stato = vero

    def test_al_centesimo_quota_host_piu_rimborso_UGUALE_al_pagato_NON_e_una_perdita(self):
        """D16 al confine: uguale al pagato non e' «di piu'». Un `<` al posto di `<=` toglierebbe
        il pulsante proprio al rimborso pieno con host a zero."""
        rif, pi, deciso, _t, _g = self._controversia_risolta(36, "c4@fase83.it", "pi_c4")
        vero = self.sis.garanzia.stato
        riga0 = self.riga(rif)
        pagato = int(riga0.get("pagato_cents") or 0)
        self.assertGreater(pagato, deciso, "PREMESSA NON VALIDA: il pagato deve superare il deciso")

        def al_confine(pid):
            st = vero(pid)
            return dict(st, host_riceve_cents=pagato - deciso) if (st and pid == rif) else st
        self.sis.garanzia.stato = al_confine
        try:
            riga = self.riga(rif)
            self.assertTrue(riga.get("bottone"),
                            "quota host + rimborso == pagato e il pulsante manca: il confine e' "
                            "stato escluso (manca: %r)" % (riga.get("manca"),))
            s, o = self.premi(rif)
            self.assertEqual((s, o.get("importo_cents")), (200, deciso), o)
            self.assertEqual([(c["payment_intent"], c["importo_cents"]) for c in self.stripe.creazioni],
                             [(pi, deciso)])
        finally:
            self.sis.garanzia.stato = vero

    def test_l_elenco_delle_controversie_dice_la_moneta_della_somma_in_garanzia(self):
        """⛔ VOCE 254 (4/11, PERDE SOLDI). L'archivio della garanzia non ha la moneta: senza, la
        pagina dell'admin scriveva «€» e divideva per 100 anche lo yen, e l'arbitro decideva il
        rimborso su una scala sbagliata. La moneta e' quella del BONIFICO della prenotazione, e
        se il bonifico non c'e' quella dell'ANNUNCIO. Sta qui e non solo in `test_happy_admin`
        perche' questo e' il primo occhio del Giudice su `fase83_server.py`."""
        ci, co = self.date(38)
        b, _tot = self.prenota(ci, co, "c5@fase83.it")
        rif = b["riferimento"]
        self.paga(rif, "pi_c5")
        s, _c = self.segnala(b)
        self.assertEqual(s, 200, "PREMESSA NON VALIDA: la contestazione non riesce: %r" % (_c,))

        def monete():
            s, el = self.g("GET", "/api/admin/controversie", None, {"X-Admin-Key": "ak"})
            self.assertEqual(s, 200, el)
            return [c.get("valuta") for c in el["controversie"] if c.get("prenotazione_id") == rif]

        self.assertEqual(monete(), ["EUR"])
        vero_pay, vero_det = self.sis.payout.info, self.sis.catalogo.dettaglio
        try:
            # il bonifico e' in yen (scritto minuscolo): la riga dice JPY, non una costante
            self.sis.payout.info = lambda r: dict(vero_pay(r) or {}, valuta="jpy") if r == rif else vero_pay(r)
            self.assertEqual(monete(), ["JPY"])
            # nessun bonifico: vale la moneta dell'annuncio
            self.sis.payout.info = lambda r: None if r == rif else vero_pay(r)
            self.sis.catalogo.dettaglio = lambda a: dict(vero_det(a) or {}, valuta="KRW")
            self.assertEqual(monete(), ["KRW"])
        finally:
            self.sis.payout.info, self.sis.catalogo.dettaglio = vero_pay, vero_det


class TestLeCifreFisseDelPagaInStrutturaSonoInEuro(unittest.TestCase):
    """⛔ VOCE 255 (4/11, PERDE SOLDI). La copertura carta del «paga in struttura» (`fase188`)
    ha due cifre FISSE, la quota (0,55) e il minimo (0,50), che coprono un costo che Stripe
    prende in EURO. Venivano sommate cosi' com'erano alle unita' minori di QUALUNQUE moneta:
    su un annuncio in yen 55 yen invece di 0,55 EUR, cioe' una copertura sotto costo. Si
    convertono col cambio del giorno e si arrotondano in su; con i cambi attivi ma senza il
    tasso il «paga in struttura» non si offre (resta l'online, che non perde niente). La fee
    per notte NON si converte: e' un guadagno, deciso nella moneta dell'annuncio."""

    class _Tassi:
        def __init__(self, t):
            self.t, self.chiesti = t, []

        def tasso(self, da, a):
            self.chiesti.append((da, a))
            return self.t

        def stato(self):
            return {"eta_ore": 1.0}

    def setUp(self):
        from decimal import Decimal
        self.sys = _sistema()
        self.r = crea_router(self.sys)
        self.yen = self._Tassi(Decimal("170.25"))        # 1 EUR = 170,25 JPY

    def test_in_yen_quota_e_minimo_si_convertono_e_si_arrotondano_in_su(self):
        self.sys.tassi = self.yen
        # 0,55 EUR x 170,25 = 93,64 -> 94 yen; 0,50 EUR x 170,25 = 85,13 -> 86 yen
        self.assertEqual(self.r._soglie_struttura({"valuta": "JPY"}),
                         {"gateway_fisso_cents": 94, "gateway_minimo_cents": 86})
        self.assertIn(("EUR", "JPY"), self.yen.chiesti)

    def test_in_euro_o_senza_cambi_restano_le_cifre_di_fase188(self):
        self.sys.tassi = self.yen
        self.assertEqual(self.r._soglie_struttura({"valuta": "EUR"}), {})
        self.sys.tassi = None
        self.assertEqual(self.r._soglie_struttura({"valuta": "JPY"}), {})
        for vuoto in (None, 0):
            self.sys.tassi = self._Tassi(vuoto)
            self.assertIsNone(self.r._soglie_struttura({"valuta": "JPY"}),
                              "cambi attivi ma nessun tasso valido (%r): nessuna cifra" % (vuoto,))

    def test_il_cambio_si_chiede_dalla_moneta_in_cui_incassa_la_piattaforma(self):
        """Dalla moneta della CONFIGURAZIONE, non da un «EUR» scritto a mano: con una
        piattaforma che incassa in dollari il cambio si chiede USD -> JPY."""
        from decimal import Decimal
        from fase81_bootstrap_casavip import ConfigCasaVIP as _Cfg
        sys_usd = crea_sistema(_Cfg(abilitato=True, segreto_hmac=SEG, valuta="USD"))
        sys_usd.tassi = t = self._Tassi(Decimal("150"))
        # 0,55 USD x 150 = 82,5 -> 83 yen; 0,50 x 150 = 75 yen
        self.assertEqual(crea_router(sys_usd)._soglie_struttura({"valuta": "JPY"}),
                         {"gateway_fisso_cents": 83, "gateway_minimo_cents": 75})
        self.assertEqual(t.chiesti, [("USD", "JPY")])

    def _annuncio_yen(self):
        from fase57_vetrina import SchedaAlloggio
        self.sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="casa-yen", titolo="Casa",
                                                  citta="Tokyo", prezzo_notte_cents=30000,
                                                  capacita=4, valuta="JPY"))

    def test_l_anticipo_che_si_addebita_usa_le_cifre_convertite(self):
        """Il punto che crea l'addebito vero (`_forse_paga_struttura`): a fase188 arrivano le
        cifre in yen; senza tasso nessun anticipo, si resta sull'online."""
        import fase188_paga_struttura as ps
        from unittest import mock
        self._annuncio_yen()
        link = []
        self.sys.stripe = type("S", (), {"crea_link_anticipo": lambda s, d: link.append(d) or "https://x/cs_1"})()
        vera, visti = ps.calcola, []

        def spia(*a, **k):
            visti.append(k)
            return vera(*a, **k)
        corpo = {"alloggio_id": "casa-yen", "totale_cents": 60000, "commissione_cents": 0,
                 "check_in": "2026-09-01", "check_out": "2026-09-03", "valuta": "JPY",
                 "riferimento": "r-yen"}
        with mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "1"}), \
                mock.patch.object(ps, "calcola", spia):
            self.sys.tassi = self.yen
            self.assertTrue(self.r._forse_paga_struttura(dict(corpo), {"modo_pagamento": "in_struttura"}))
            self.assertEqual((visti[-1].get("gateway_fisso_cents"), visti[-1].get("gateway_minimo_cents")),
                             (94, 86), visti[-1])
            self.sys.tassi = self._Tassi(None)
            n = len(link)
            self.assertFalse(self.r._forse_paga_struttura(dict(corpo), {"modo_pagamento": "in_struttura"}))
            self.assertEqual(len(link), n, "senza tasso non deve partire nessun addebito d'anticipo")

    def test_l_anteprima_dell_ospite_usa_le_stesse_cifre_convertite(self):
        """L'anteprima del preventivo (`_concierge_quote`) deve dire all'ospite gli STESSI numeri
        che poi si addebitano: stesse cifre convertite, e niente offerta senza tasso."""
        import fase188_paga_struttura as ps
        from unittest import mock
        self._annuncio_yen()
        for g in ("2026-09-01", "2026-09-02"):
            self.sys.inventario.imposta_disponibilita("casa-yen", g, unita_totali=1,
                                                     prezzo_netto_cents=30000)
        vera, visti = ps.calcola, []

        def spia(*a, **k):
            visti.append(k)
            return vera(*a, **k)
        richiesta = json.dumps({"alloggio_id": "casa-yen", "check_in": "2026-09-01",
                                "check_out": "2026-09-03"})
        with mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "1"}), \
                mock.patch.object(ps, "calcola", spia):
            self.sys.tassi = self.yen
            s, c = self.r.gestisci("POST", "/api/concierge/quote", {}, richiesta, {})
            self.assertEqual(s, 200, c)
            self.assertTrue(c["paga_in_struttura"]["accettato"], c.get("paga_in_struttura"))
            self.assertEqual((visti[-1].get("gateway_fisso_cents"), visti[-1].get("gateway_minimo_cents")),
                             (94, 86), visti[-1])
            self.sys.tassi = self._Tassi(None)
            s, c = self.r.gestisci("POST", "/api/concierge/quote", {}, richiesta, {})
            self.assertEqual(s, 200, c)
            self.assertFalse(c["paga_in_struttura"]["accettato"],
                             "senza tasso l'anteprima non deve offrire il «paga in struttura»")


class TestCatalogo(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        self.r = crea_router(self.sys)

    def test_vuoto(self):
        s, c = self.r.gestisci("GET", "/api/catalogo", {"citta": "Roma"})
        self.assertEqual(s, 200)
        self.assertEqual(c["totale"], 0)

    def test_popolato_e_traduzione(self):
        _popola(self.sys)
        s, c = self.r.gestisci("GET", "/api/catalogo",
                               {"citta": "Roma", "lang": "en"})
        self.assertEqual(c["totale"], 1)
        card = c["risultati"][0]
        self.assertEqual(card["slug"], "casa")
        self.assertIn("Pool", card["servizi_label"])    # servizi tradotti in EN

    def test_disponibilita_reale(self):
        _popola(self.sys)
        s, c = self.r.gestisci("GET", "/api/catalogo",
                               {"citta": "Roma", "check_in": "2026-09-01",
                                "check_out": "2026-09-02"})
        self.assertTrue(c["risultati"][0]["disponibile"])

    def test_dettaglio(self):
        _popola(self.sys)
        s, c = self.r.gestisci("GET", "/api/catalogo/casa", {"lang": "it"})
        self.assertEqual(s, 200)
        self.assertEqual(c["slug"], "casa")
        self.assertIn("Wi-Fi", c["servizi_label"])

    def test_dettaglio_404(self):
        s, _ = self.r.gestisci("GET", "/api/catalogo/mai-vista")
        self.assertEqual(s, 404)


def _popola_geo(sys):
    """3 alloggi a Roma: uno vicino (~0.7km), uno lontano (~33km), uno senza coordinate."""
    from fase57_vetrina import SchedaAlloggio
    sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="vicino", titolo="Vicino",
        citta="Roma", prezzo_notte_cents=10000, capacita=2,
        lat_micro=41905000, lon_micro=12505000))
    sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="lontano", titolo="Lontano",
        citta="Roma", prezzo_notte_cents=10000, capacita=2,
        lat_micro=42200000, lon_micro=12500000))
    sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="senzageo", titolo="SenzaGeo",
        citta="Roma", prezzo_notte_cents=10000, capacita=2))


class TestGeoVicino(unittest.TestCase):
    """'Vicino a me': centro ~Piazza (41.90, 12.50), ordina per distanza, taglia al raggio."""
    def setUp(self):
        self.sys = _sistema()
        _popola_geo(self.sys)
        self.r = crea_router(self.sys)

    def _q(self, **kw):
        base = {"lat_micro": "41900000", "lon_micro": "12500000"}
        base.update({k: str(v) for k, v in kw.items()})
        return self.r.gestisci("GET", "/api/catalogo", base)

    def test_vicino_entro_raggio(self):
        s, c = self._q(raggio_km="5")
        self.assertEqual(s, 200)
        self.assertEqual(c["ordine"], "vicinanza")
        self.assertEqual([x["slug"] for x in c["risultati"]], ["vicino"])
        self.assertGreater(c["risultati"][0]["distanza_m"], 0)

    def test_raggio_ampio_ordina_per_distanza(self):
        s, c = self._q(raggio_km="60")
        slugs = [x["slug"] for x in c["risultati"]]
        self.assertEqual(slugs[0], "vicino")             # il piu' vicino in cima
        self.assertIn("lontano", slugs)
        self.assertNotIn("senzageo", slugs)              # senza coordinate -> escluso
        d = [x["distanza_m"] for x in c["risultati"]]
        self.assertEqual(d, sorted(d))                   # distanze crescenti
        self.assertEqual(c["totale"], 2)

    def test_senza_geo_ricerca_normale(self):
        s, c = self.r.gestisci("GET", "/api/catalogo", {"citta": "Roma"})
        self.assertEqual(c["totale"], 3)
        self.assertEqual(c.get("ordine"), "consigliati")   # default: i migliori in cima
        for x in c["risultati"]:
            self.assertNotIn("distanza_m", x)

    def test_coord_invalide_ignorate(self):
        s, c = self.r.gestisci("GET", "/api/catalogo",
                               {"lat_micro": "999999999", "lon_micro": "12500000"})
        self.assertEqual(s, 200)
        self.assertEqual(c["totale"], 3)                 # geo fuori Terra -> ricerca normale
        for x in c["risultati"]:
            self.assertNotIn("distanza_m", x)


class TestPayout(unittest.TestCase):
    """Dashboard payout host (fase131 cablato): un book registra il maturato per l'host."""
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        # FAIL-CLOSED (ordine del fondatore 2026-09-18): il router senza HOST_KEY non apre
        # piu' l'API host. Questi test guardano la LOGICA del payout, non l'accesso:
        # entrano con la chiave condivisa dell'operatore.
        self.r = crea_router(self.sys, host_key="hk")

    def _book(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        s2, c2 = self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": c["quote_token"], "email": "g@x.it"}))
        self.assertEqual(s2, 201)

    def test_payout_dopo_book(self):
        self._book()
        s, c = self.r.gestisci("GET", "/api/host/payout", {"host_id": "h"},
                               headers={"X-Host-Key": "hk"})
        self.assertEqual(s, 200)
        self.assertIn("EUR", c["payout"])
        self.assertGreater(c["payout"]["EUR"].get("maturato", 0), 0)   # netto host atteso

    def test_payout_host_id_mancante(self):
        s, c = self.r.gestisci("GET", "/api/host/payout", {},
                               headers={"X-Host-Key": "hk"})
        self.assertEqual(s, 422)


class TestUnaDataScrittaInAltroModoNonEntra(unittest.TestCase):
    """19/11 sera, sharp-edges (Trail of Bits) sui moduli dei soldi: dal Python 3.11 -- quello
    della produzione -- `date.fromisoformat` accetta anche «20270905» e «2027-W36-1». Il
    preventivo le prendeva per buone, ma il calcolo dell'ora d'arrivo (`_istante_checkin`) le
    scarta: la garanzia dell'ospite partiva allora DAL PAGAMENTO e l'host veniva pagato prima
    che l'ospite arrivasse, senza che potesse piu' contestare. Una data entra solo scritta
    AAAA-MM-GG. (Su Python 3.9 quelle forme erano gia' rifiutate: la guardia morde sul 3.11.)"""

    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        self.r = crea_router(self.sys, host_key="hk")

    def test_il_preventivo_rifiuta_le_date_non_scritte_aaaa_mm_gg(self):
        # gli stessi giorni della prova buona qui sotto (la casa di prova e' libera), scritti
        # nelle due forme che il 3.11 accetta: compatta e settimana ISO (2026-W36-2 = 1/9)
        for ci, co in (("20260901", "20260902"), ("2026-W36-2", "2026-W36-3")):
            s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
                {"alloggio_id": "casa", "check_in": ci, "check_out": co}))
            self.assertEqual(422, s, (ci, c))

    def test_calendario_e_metriche_dell_host_rifiutano_le_stesse_forme(self):
        # variant-analysis (Trail of Bits) 19/11 sera: lo stesso difetto in `_errore_range_notti`,
        # il contratto delle date del calendario e delle metriche dell'host -- «20270905»
        # passava, poi il calendario rispondeva 200 VUOTO invece di dire che la data e' sbagliata
        from fase83_server import RouterHTTP
        # anche UNA sola data sbagliata basta (mutazione della CI 19/11: `or` -> `and`
        # sopravviveva perche' qui erano sbagliate sempre tutte e due)
        for da, a in (("20260901", "20260902"), ("2026-W36-2", "2026-W36-3"),
                      ("2026-09-01", "non-una-data"), ("non-una-data", "2026-09-02")):
            self.assertEqual("date_non_valide", RouterHTTP._errore_range_notti(da, a), (da, a))
        self.assertIsNone(RouterHTTP._errore_range_notti("2026-09-01", "2026-09-02"))

    def test_una_conferma_contesa_fa_ritentare_stripe(self):
        # sharp-edges M1 (19/11 sera), lato server: la riga «contesa» non e' un pagamento
        # confermato -- si risponde False (503) e lo si scrive nel registro
        pp = self.sys.pagamenti_pendenti
        finta = {"riferimento": "R-contesa", "stato": "in_attesa", "contesa": True}
        with mock.patch.object(pp, "conferma", return_value=finta):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                esito = self.r._conferma_pagamento("R-contesa")
        self.assertIs(False, esito)
        self.assertTrue(any("conferma_contesa" in x for x in reg.output), reg.output)

    def test_la_data_buona_resta_buona(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.assertEqual(200, s, c)


class TestSplitPreview(unittest.TestCase):
    """Dividi tra amici (fase133): quote uguali a conservazione esatta."""
    def setUp(self):
        self.r = crea_router(_sistema())

    def test_split_conservazione(self):
        s, c = self.r.gestisci("POST", "/api/split/preview",
                               body=json.dumps({"totale_cents": 10000, "n": 3}))
        self.assertEqual(s, 200)
        self.assertEqual(sum(c["quote"]), 10000)        # conservazione esatta
        self.assertEqual(c["quote"], [3334, 3333, 3333])

    def test_split_invalido(self):
        s, c = self.r.gestisci("POST", "/api/split/preview",
                               body=json.dumps({"totale_cents": 100, "n": 0}))
        self.assertEqual(s, 400)


class TestContratto(unittest.TestCase):
    """Contratto PDF (fase145) precompilato dal voucher firmato."""
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        self.r = crea_router(self.sys)

    def test_contratto_da_voucher(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        s2, c2 = self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": c["quote_token"], "email": "g@x.it"}))
        self.assertEqual(s2, 201)
        vt = c2.get("voucher_token")
        self.assertTrue(vt)
        s3, c3 = self.r.gestisci("POST", "/api/contratto", body=json.dumps({"voucher_token": vt}))
        self.assertEqual(s3, 200)
        self.assertTrue(c3["pdf_base64"].startswith("JVBER"))   # '%PDF' in base64
        self.assertTrue(any("BookinVIP" in r for r in c3["righe"]))

    def test_contratto_voucher_invalido(self):
        s, c = self.r.gestisci("POST", "/api/contratto",
                               body=json.dumps({"voucher_token": "x.y"}))
        self.assertEqual(s, 400)


class TestDomandaWaitlist(unittest.TestCase):
    """Cold-start: una email valida si registra SEMPRE; città vuota non blocca; errore onesto."""
    def setUp(self):
        self.r = crea_router(_sistema())

    def test_email_valida_citta_vuota_ok(self):       # regressione del bug live
        s, c = self.r.gestisci("POST", "/api/domanda",
                               body=json.dumps({"email": "roxincubo@gmail.com", "citta": ""}))
        self.assertEqual(s, 201)
        self.assertTrue(c["ok"])

    def test_email_valida_con_citta_ok(self):
        s, c = self.r.gestisci("POST", "/api/domanda",
                               body=json.dumps({"email": "a@b.com", "citta": "Torino"}))
        self.assertEqual(s, 201)

    def test_email_invalida_422(self):
        s, c = self.r.gestisci("POST", "/api/domanda",
                               body=json.dumps({"email": "nonvalida", "citta": "Torino"}))
        self.assertEqual(s, 422)
        self.assertEqual(c["errore"], "email_non_valida")


class TestConcierge(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        self.r = crea_router(self.sys)

    def test_quote_e_book(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.assertEqual(s, 200)
        token = c["quote_token"]
        s2, c2 = self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": token, "email": "g@x.it"}))
        self.assertEqual(s2, 201)
        self.assertEqual(c2["stato"], "confermata")

    def test_quote_confronto_ota(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.assertEqual(s, 200)
        co = c.get("confronto_ota")
        self.assertIsNotNone(co)                                  # confronto presente
        self.assertEqual(co["nostro_totale_cents"], c["prezzo_guest_cents"])
        self.assertGreater(co["ota_totale_cents"], co["nostro_totale_cents"])
        self.assertGreater(co["risparmio_guest_cents"], 0)

    def test_json_invalido(self):
        s, c = self.r.gestisci("POST", "/api/concierge/quote", body="{rotto")
        self.assertEqual(s, 400)


class TestMarketing(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        self.r = crea_router(self.sys, admin_key="adm")

    def test_campagna_admin(self):
        # senza canali env -> genera ma salta (niente rete); con stub -> pubblica
        from fase90_marketing import CanaleStub
        self.sys.marketing._canali = {"telegram": CanaleStub(), "instagram": CanaleStub()}
        s, c = self.r.gestisci("POST", "/api/marketing/campagna",
                               headers={"X-Admin-Key": "adm"},
                               body=json.dumps({"lingue": ["it", "en"]}))
        self.assertEqual(s, 200)
        self.assertEqual(c["post_generati"], 6)        # 3 temi x 2 lingue
        self.assertEqual(c["pubblicati"], 6)

    def test_campagna_auth(self):
        s, _ = self.r.gestisci("POST", "/api/marketing/campagna", body="{}")
        self.assertEqual(s, 401)


class TestMotori(unittest.TestCase):
    def setUp(self):
        # il sistema si TIENE: serve `firma` per coniare il voucher che le rotte dello
        # split ora pretendono (vedi la nota sopra i due collaudi dello split)
        self.sis = _sistema()
        self.r = crea_router(self.sis)

    def test_tassa_zero_default(self):
        s, c = self.r.gestisci("GET", "/api/tassa",
                               {"citta": "roma", "notti": "3", "ospiti": "2"})
        self.assertEqual(s, 200)
        self.assertEqual(c["tassa_cents"], 0)          # nessuna regola env -> 0
        self.assertEqual(c["money_unit"], "cents_integer")

    # ⛔ AGGIORNATI IL 2026-08-20 PERCHE' E' CAMBIATO IL REQUISITO, NON PERCHE' ERANO SBAGLIATI.
    # `/api/split/crea` e `/api/split/paga` erano rotte pubbliche che SCRIVEVANO senza chiedere
    # chi fosse chi chiama (pezzo B del piano). Ora vogliono il voucher firmato, e la
    # prenotazione la prendono DA LI'. Questi collaudi provano il motore attraverso le rotte:
    # quello che cambia e' che ora si presentano con l'identita', come fara' l'ospite vero.
    # La serratura in se' la sorveglia `TestLoSPLITNONSIMUOVESENZAIDENTITA`, in fondo al file.
    def _voucher(self, rif="p1", allog="casa"):
        return self.sis.firma.codifica({"tipo": "voucher", "riferimento": rif,
                                        "alloggio_id": allog})

    def test_split_crea_paga_completa(self):
        # conto da 9000 diviso fra 3 -> 3000 ciascuno
        tk = self._voucher()
        s, c = self.r.gestisci("POST", "/api/split/crea", body=json.dumps(
            {"voucher_token": tk, "totale_cents": 9000,
             "partecipanti": ["a", "b", "c"]}))
        self.assertEqual(s, 201)
        cid = c["conto_id"]
        # a e b pagano
        for p in ("a", "b"):
            sp, cp = self.r.gestisci("POST", "/api/split/paga", body=json.dumps(
                {"conto_id": cid, "partecipante_id": p, "voucher_token": tk}))
            self.assertEqual(sp, 200)
            self.assertFalse(cp["completato"])
        # c paga -> completato
        sp, cp = self.r.gestisci("POST", "/api/split/paga", body=json.dumps(
            {"conto_id": cid, "partecipante_id": "c", "voucher_token": tk}))
        self.assertTrue(cp["completato"])
        # replay idempotente
        sp2, cp2 = self.r.gestisci("POST", "/api/split/paga", body=json.dumps(
            {"conto_id": cid, "partecipante_id": "c", "voucher_token": tk}))
        self.assertTrue(cp2["idempotente"])
        # stato
        ss, st = self.r.gestisci("GET", "/api/split/stato", {"conto_id": cid})
        self.assertEqual(st["totale_cents"], 9000)

    def test_split_conto_invalido(self):
        """Con l'identita' AL POSTO GIUSTO: il 422 deve arrivare per il conto senza
        partecipanti, non per il voucher mancante — altrimenti questo collaudo direbbe verde
        per il motivo sbagliato."""
        s, _ = self.r.gestisci("POST", "/api/split/crea", body=json.dumps(
            {"voucher_token": self._voucher(), "totale_cents": 1000,
             "partecipanti": []}))
        self.assertEqual(s, 422)


class TestWebhookStripe(unittest.TestCase):
    def test_webhook_valido(self):
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        from fase87_stripe_webhook import firma_di_test
        sys = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=SEG,
                                         stripe_webhook_secret="whsec_x"))
        r = crea_router(sys)
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": "R1"}}}})
        import time
        h = {"Stripe-Signature": firma_di_test(payload, "whsec_x", int(time.time()))}
        s, c = r.gestisci("POST", "/api/payments/webhook", body=payload, headers=h)
        self.assertEqual(s, 200)
        self.assertEqual(c["tipo"], "checkout.session.completed")

    def test_webhook_firma_invalida(self):
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        sys = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=SEG,
                                         stripe_webhook_secret="whsec_x"))
        r = crea_router(sys)
        s, _ = r.gestisci("POST", "/api/payments/webhook", body="{}",
                          headers={"Stripe-Signature": "t=1,v1=falso"})
        self.assertEqual(s, 400)

    def test_webhook_non_configurato(self):
        r = crea_router(_sistema())     # nessun webhook secret
        s, _ = r.gestisci("POST", "/api/payments/webhook", body="{}")
        self.assertEqual(s, 503)


class TestMCP(unittest.TestCase):
    def test_jsonrpc(self):
        r = crea_router(_sistema())
        s, c = r.gestisci("POST", "/api/mcp", body=json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        self.assertEqual(s, 200)
        self.assertEqual(len(c["result"]["tools"]), 6)


class TestTrasparenza(unittest.TestCase):
    def test_confronto(self):
        r = crea_router(_sistema())
        s, c = r.gestisci("GET", "/api/trasparenza",
                          {"prezzo_cents": "10000", "ota": "booking"})
        self.assertEqual(s, 200)
        self.assertEqual(c["money_unit"], "cents_integer")
        # con Booking l'host netta meno che con noi -> guadagno extra positivo
        self.assertGreater(c["guadagno_extra_host_cents"], 0)

    def test_prezzo_invalido(self):
        r = crea_router(_sistema())
        s, c = r.gestisci("GET", "/api/trasparenza", {"prezzo_cents": "abc"})
        self.assertEqual(s, 200)
        self.assertEqual(c["guadagno_extra_host_cents"], 0)


class TestHost(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        self.r = crea_router(self.sys, host_key="segreto-host")

    def test_pubblica_e_disponibilita(self):
        h = {"X-Host-Key": "segreto-host"}
        s, c = self.r.gestisci("POST", "/api/host/pubblica", body=json.dumps(
            {"host_id": "h1", "slug": "nuovo", "titolo": "Nuovo", "citta": "Milano",
             "paese": "IT", "cin": "IT012034B4ABC1DEFG",
             "prezzo_notte_cents": 12000, "capacita": 2}), headers=h)
        self.assertEqual(s, 201)
        s2, c2 = self.r.gestisci("POST", "/api/host/disponibilita", body=json.dumps(
            {"alloggio_id": "nuovo", "giorno": "2026-10-01", "unita_totali": 1,
             "prezzo_netto_cents": 12000}), headers=h)
        self.assertEqual(s2, 200)
        self.assertTrue(self.sys.inventario.disponibile("nuovo", "2026-10-01",
                                                        "2026-10-02"))

    def test_auth_mancante(self):
        s, _ = self.r.gestisci("POST", "/api/host/disponibilita",
                               body=json.dumps({"alloggio_id": "x", "giorno": "2026-10-01",
                                                "unita_totali": 1,
                                                "prezzo_netto_cents": 100}))
        self.assertEqual(s, 401)

    def test_scheda_invalida(self):
        h = {"X-Host-Key": "segreto-host"}
        s, c = self.r.gestisci("POST", "/api/host/pubblica",
                               body=json.dumps({"slug": "x"}), headers=h)
        self.assertEqual(s, 422)


class TestDashboardHost(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        self.r = crea_router(self.sys, host_key="hk")
        self.h = {"X-Host-Key": "hk"}

    def test_metriche(self):
        # prenota 1 notte
        q = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        s, c = self.r.gestisci("GET", "/api/host/metriche", {"alloggio": "casa"},
                               headers=self.h)
        self.assertEqual(s, 200)
        self.assertEqual(c["revenue_cents"], 10000)        # 1 notte x 10000
        self.assertEqual(c["prenotazioni_attive"], 1)
        self.assertEqual(c["money_unit"], "cents_integer")
        self.assertGreater(c["occupazione_bps"], 0)

    def test_auth(self):
        s, _ = self.r.gestisci("GET", "/api/host/metriche")
        self.assertEqual(s, 401)

    def test_calendario(self):
        q = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        s, c = self.r.gestisci("GET", "/api/host/calendario",
                               {"alloggio": "casa", "da": "2026-09-01", "a": "2026-09-03"},
                               headers=self.h)
        self.assertEqual(s, 200)
        stati = {g["giorno"]: g["stato"] for g in c["giorni"]}
        self.assertEqual(stati["2026-09-01"], "pieno")        # prenotato
        self.assertEqual(stati["2026-09-02"], "libero")       # caricato da _popola

    def test_calendario_campi(self):
        s, _ = self.r.gestisci("GET", "/api/host/calendario", {"alloggio": "casa"},
                               headers=self.h)
        self.assertEqual(s, 422)

    def test_export_csv(self):
        q = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        s, c = self.r.gestisci("GET", "/api/host/export", {"alloggio": "casa"},
                               headers=self.h)
        self.assertEqual(s, 200)
        csv = c["csv"]
        self.assertIn("alloggio,check_in,check_out,notti", csv)   # header
        self.assertIn("casa,2026-09-01,2026-09-02,1", csv)        # riga
        self.assertIn("100.00", csv)                              # revenue (1 notte x 10000)
        self.assertIn("attiva", csv)

    def test_export_auth(self):
        s, _ = self.r.gestisci("GET", "/api/host/export")
        self.assertEqual(s, 401)

    def test_alloggi_host_e_stato(self):
        # _popola pubblica slug 'casa' con host_id 'h'
        s, c = self.r.gestisci("GET", "/api/host/alloggi", {"host_id": "h"},
                               headers=self.h)
        self.assertEqual(s, 200)
        self.assertEqual({a["slug"] for a in c["alloggi"]}, {"casa"})
        self.assertEqual(c["alloggi"][0]["stato"], "pubblicato")
        # sospendi
        s2, _ = self.r.gestisci("POST", "/api/host/stato", headers=self.h,
                                body=json.dumps({"slug": "casa", "stato": "sospeso"}))
        self.assertEqual(s2, 200)
        # ora non e' piu' in vetrina
        cat = self.r.gestisci("GET", "/api/catalogo", {"citta": "Roma"})
        self.assertEqual(cat[1]["totale"], 0)
        # ma resta tra i miei alloggi
        _, c3 = self.r.gestisci("GET", "/api/host/alloggi", {"host_id": "h"},
                                headers=self.h)
        self.assertEqual(c3["alloggi"][0]["stato"], "sospeso")

    def test_stato_invalido(self):
        s, _ = self.r.gestisci("POST", "/api/host/stato", headers=self.h,
                               body=json.dumps({"slug": "casa", "stato": "online"}))
        self.assertEqual(s, 422)


class TestSelfServiceHost(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        self.r = crea_router(self.sys, host_key="operatore")

    def test_registra_login_pubblica_solo_miei(self):
        s, c = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "mario@bnb.it", "password": "passwordlunga",
             "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True, "ragione_sociale": "B&B Mario"}))
        self.assertEqual(s, 201)
        token, hid = c["token"], c["host_id"]
        h = {"X-Host-Token": token}
        # col token pubblica: host_id forzato al suo anche se ne passa un altro
        s2, _ = self.r.gestisci("POST", "/api/host/pubblica", headers=h, body=json.dumps(
            {"host_id": "IMPOSTORE", "slug": "casa-mario", "titolo": "Casa Mario",
             "citta": "Bari", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
             "prezzo_notte_cents": 8000, "capacita": 2}))
        self.assertEqual(s2, 201)
        _, miei = self.r.gestisci("GET", "/api/host/alloggi", {"host_id": hid}, headers=h)
        self.assertEqual({a["slug"] for a in miei["alloggi"]}, {"casa-mario"})
        # col token il parametro host_id è IGNORATO (il token vince): non puoi vedere gli
        # alloggi di un ALTRO host passando il suo id -> vedi sempre e solo i TUOI.
        _, imp = self.r.gestisci("GET", "/api/host/alloggi", {"host_id": "IMPOSTORE"},
                                 headers=h)
        self.assertEqual({a["slug"] for a in imp["alloggi"]}, {"casa-mario"})

    def test_token_invalido_bloccato(self):
        s, _ = self.r.gestisci("POST", "/api/host/pubblica",
                               headers={"X-Host-Token": "falso.token"},
                               body=json.dumps({"slug": "x", "titolo": "x", "citta": "x",
                                                "prezzo_notte_cents": 1000, "capacita": 1,
                                                "host_id": "h"}))
        self.assertEqual(s, 401)

    def test_login(self):
        self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "l@b.it", "password": "passwordlunga", "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True}))
        s, c = self.r.gestisci("POST", "/api/host/login", body=json.dumps(
            {"email": "l@b.it", "password": "passwordlunga"}))
        self.assertEqual(s, 200)
        self.assertTrue(c["token"])
        s2, _ = self.r.gestisci("POST", "/api/host/login", body=json.dumps(
            {"email": "l@b.it", "password": "sbagliata"}))
        self.assertEqual(s2, 401)

    def test_viral_referral(self):
        # host A si registra e prende il suo link
        a = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "a@b.it", "password": "passwordlunga", "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True}))[1]
        ha = {"X-Host-Token": a["token"]}
        s, ref = self.r.gestisci("GET", "/api/host/referral", headers=ha)
        self.assertEqual(s, 200)
        self.assertIn("ref=", ref["link"])
        self.assertEqual(ref["credito_cents"], 0)
        codice = ref["codice"]
        # host B si registra COL codice di A -> entrambi accreditati
        b = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "b@b.it", "password": "passwordlunga", "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
             "codice_referral": codice}))[1]
        self.assertTrue(b["referral"]["ok"])
        self.assertGreater(b["referral"]["credito_cents"], 0)   # B: credito di benvenuto al signup
        # A NON prende credito al signup di B: lo riceve solo quando B si QUALIFICA (3 prenotazioni).
        # Mai in perdita: prima l'invitato produce, poi il referente viene premiato.
        _, ref2 = self.r.gestisci("GET", "/api/host/referral", headers=ha)
        self.assertEqual(ref2["credito_cents"], 0)

    def test_registrazione_termini(self):
        """Da 2026-07-20 il rifiuto avviene A MONTE sui 3 consensi obbligatori (contratto,
        clausole vessatorie ex artt. 1341-1342 c.c., privacy GDPR): l'errore ora e'
        `consensi_mancanti` e dice QUALI mancano."""
        s, c = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "x@b.it", "password": "passwordlunga", "accetta_termini": False}))
        self.assertEqual(s, 422)
        self.assertEqual(c["errore"], "consensi_mancanti")
        self.assertIn("accetta_termini", c["mancanti"])

    def test_un_consenso_NEGATO_come_stringa_non_e_un_consenso(self):
        """Trovato dalla chat A il 2026-09-07 (`collaudi/esame_legale.py`): le spunte erano
        giudicate con `bool(v)`, e per Python `bool("false")` e `bool("0")` sono VERI. Un
        client che manda `"accetta_clausole": "false"` otteneva 201, l'account nasceva e la
        prova firmata archiviava `vessatorie: True`: un consenso NEGATO registrato come dato.
        Il browser nostro manda booleani veri: la porta la apriva solo chi chiama l'API a mano,
        ma la prova firmata e' quella che si porta davanti a un giudice. Vale solo `True`."""
        for falso in ("false", "0", "no", 1, "true"):
            s, c = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
                {"email": "falso@b.it", "password": "passwordlunga", "accetta_termini": True,
                 "accetta_clausole": falso, "accetta_privacy": True}))
            self.assertEqual(s, 422, "accetta_clausole=%r ha risposto %s %s" % (falso, s, c))
            self.assertEqual(c["errore"], "consensi_mancanti")
            self.assertIn("accetta_clausole", c["mancanti"])
        # e nessun account e' nato da quei tentativi
        s, c = self.r.gestisci("POST", "/api/host/login", body=json.dumps(
            {"email": "falso@b.it", "password": "passwordlunga"}))
        self.assertNotEqual(s, 200, c)
        # stessa regola alla ri-accettazione
        s, c = self.r.gestisci("POST", "/api/host/registrazione", body=json.dumps(
            {"email": "vero@b.it", "password": "passwordlunga", "accetta_termini": True,
             "accetta_clausole": True, "accetta_privacy": True}))
        self.assertEqual(s, 201, c)
        h = {"X-Host-Token": c["token"]}
        s, c = self.r.gestisci("POST", "/api/host/riaccetta", headers=h, body=json.dumps(
            {"accetta_termini": True, "accetta_clausole": "false", "accetta_privacy": True}))
        self.assertEqual(s, 422, c)
        self.assertIn("accetta_clausole", c.get("mancanti", []))


class TestOnboarding(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        self.r = crea_router(self.sys, host_key="hk")
        self.h = {"X-Host-Key": "hk"}
        # ⛔ 2026-09-15: l'annuncio ORA deve ESISTERE prima che gli si apra il calendario.
        # Fino a quel giorno queste prove scrivevano giorni sotto un nome mai pubblicato —
        # cioe' proprio il difetto che il fondatore ha trovato dal pannello: il sistema
        # rispondeva «✅» e i giorni finivano sotto un nome che nessuno possiede
        # (`fase83_server._alloggio_in_catalogo`). Con l'annuncio pubblicato,
        # `test_range_invalido` torna a misurare il RANGE, non l'assenza dell'annuncio.
        # ⛔ L'host_id va nel CORPO: con la sola chiave da operatore non c'e' un token da cui
        # ricavarlo (`_host_pubblica`: `hid = self._host_id_da_token(headers)`, e senza token
        # resta quello del corpo). Misurato il 2026-09-16: senza, la rotta risponde
        # `422 scheda_non_valida / host_id_non_valido` e l'annuncio non nasce.
        st, _c = self.r.gestisci("POST", "/api/host/pubblica", headers=self.h, body=json.dumps(
            {"slug": "casa", "titolo": "Casa", "citta": "Roma", "host_id": "h_onboarding0001",
             "paese": "IT", "cin": "IT012034B4ABC1DEFG",
             "prezzo_notte_cents": 9000, "capacita": 2}))
        self.assertIn(st, (200, 201), _c)   # premessa del banco: senza annuncio non si misura

    def test_apri_periodo(self):
        s, c = self.r.gestisci("POST", "/api/host/disponibilita_range", headers=self.h,
                               body=json.dumps({"alloggio_id": "casa", "da": "2026-09-01",
                                                "a": "2026-09-05", "unita_totali": 1,
                                                "prezzo_netto_cents": 9000}))
        self.assertEqual(s, 200)
        self.assertEqual(c["giorni_impostati"], 4)        # 01..04 (05 escluso)
        self.assertTrue(self.sys.inventario.disponibile("casa", "2026-09-01",
                                                        "2026-09-03"))

    def test_range_invalido(self):
        s, _ = self.r.gestisci("POST", "/api/host/disponibilita_range", headers=self.h,
                               body=json.dumps({"alloggio_id": "casa", "da": "2026-09-05",
                                                "a": "2026-09-01", "unita_totali": 1,
                                                "prezzo_netto_cents": 9000}))
        self.assertEqual(s, 422)

    def test_ical_blocca_dopo_apertura(self):
        # 1) apri il periodo
        self.r.gestisci("POST", "/api/host/disponibilita_range", headers=self.h,
                        body=json.dumps({"alloggio_id": "casa", "da": "2026-09-01",
                                         "a": "2026-09-05", "unita_totali": 1,
                                         "prezzo_netto_cents": 9000}))
        # 2) importa iCal: il 02-03 e' occupato su Airbnb
        ics = ("BEGIN:VEVENT\nDTSTART;VALUE=DATE:20260902\nDTEND;VALUE=DATE:20260903\n"
               "END:VEVENT")
        s, c = self.r.gestisci("POST", "/api/host/ical", headers=self.h,
                               body=json.dumps({"alloggio_id": "casa", "ical": ics}))
        self.assertEqual(s, 200)
        self.assertEqual(c["giorni_bloccati"], 1)
        # il 02 ora NON e' disponibile; il 01 si'
        self.assertFalse(self.sys.inventario.disponibile("casa", "2026-09-02", "2026-09-03"))
        self.assertTrue(self.sys.inventario.disponibile("casa", "2026-09-01", "2026-09-02"))

    def test_ical_auth(self):
        s, _ = self.r.gestisci("POST", "/api/host/ical",
                               body=json.dumps({"alloggio_id": "casa", "ical": "x"}))
        self.assertEqual(s, 401)


class TestPathStatico(unittest.TestCase):
    def test_normali(self):
        import os
        for p, atteso in (("/", "index.html"), ("", "index.html"),
                          ("/host.html", "host.html"), ("/sw.js", "sw.js"),
                          ("/manifest.json", "manifest.json")):
            r = percorso_statico_sicuro(p, "deploy")
            self.assertIsNotNone(r)
            self.assertEqual(os.path.basename(r), atteso)

    def test_traversal_neutralizzato(self):
        import os
        # qualunque '../' o path assoluto -> resta DENTRO la cartella (mai /etc/passwd)
        for bad in ("/../../etc/passwd", "/../../../secret", "/..\\..\\windows"):
            r = percorso_statico_sicuro(bad, "deploy")
            if r is not None:
                self.assertTrue(os.path.realpath(r).startswith(
                    os.path.realpath("deploy")))
                self.assertNotIn("etc", os.path.dirname(r))

    def test_dotfile_e_nul_negati(self):
        import os
        # un basename che inizia con '.' (dotfile) e' negato
        self.assertIsNone(percorso_statico_sicuro("/.env", "deploy"))
        self.assertIsNone(percorso_statico_sicuro("/.htaccess", "deploy"))
        self.assertIsNone(percorso_statico_sicuro("/x\x00.html", "deploy"))
        self.assertIsNone(percorso_statico_sicuro(123, "deploy"))
        # '/.git/config' -> basename 'config' (benigno): resta DENTRO deploy/ (poi 404)
        r = percorso_statico_sicuro("/.git/config", "deploy")
        self.assertTrue(os.path.realpath(r).startswith(os.path.realpath("deploy")))

    # ------------------------------------------------------------------------------
    # IL BOMBARDAMENTO, e perche' e' diventato una guardia permanente
    # ------------------------------------------------------------------------------
    ATTACCHI = (
        "../fase83_server.py", "../../etc/passwd", "....//....//etc/passwd",
        "..\\..\\windows\\win.ini", "/etc/passwd", "C:\\Windows\\win.ini",
        "%2e%2e%2f%2e%2e%2fetc%2fpasswd", "..%2f..%2fetc%2fpasswd",
        "deploy/../../.env", "index.html/../../../.env.casavip", ".env",
        "\x00../../.env", "sub/../../../.env", "..%00/../.env",
        "/proc/self/environ", "..;/..;/etc/passwd", "./../.env",
        "uploads/../../../../../../etc/shadow",
    )

    def test_DICIOTTO_ATTACCHI_E_NESSUNO_ESCE_DALLA_CARTELLA(self):
        """⛔ NASCE DA SEI ALLARMI GRAVI, il 2026-08-18.

        CodeQL segnalava **6 `py/path-injection` gravi** nei due punti che servono i file.
        Prima di dichiararli falsi ho bombardato la funzione con i modi noti di uscire da una
        cartella: nessuno esce. Ma una prova fatta **a mano una volta** non protegge niente --
        domani qualcuno «semplifica» questa funzione e la prova non c'e' piu'. Quindi il
        bombardamento diventa una guardia che gira a ogni commit.

        💡 E c'e' un motivo in piu' per cui deve stare qui: la via facile per far tacere
        quell'allarme sarebbe **sostituire `commonpath` con `startswith`**, che CodeQL
        riconosce ma e' PIU' DEBOLE (`/base` e `/basement` cominciano uguali). Sarebbe
        appagare l'analizzatore peggiorando la difesa. Questa guardia rende quella scorciatoia
        impossibile da prendere in silenzio.
        """
        import os
        base = os.path.realpath("deploy")
        fughe = []
        for attacco in self.ATTACCHI:
            esito = percorso_statico_sicuro(attacco, "deploy")
            if esito is None:
                continue                      # rifiutato: va benissimo
            reale = os.path.realpath(esito)
            if not (reale == base or reale.startswith(base + os.sep)):
                fughe.append((attacco, reale))
        self.assertEqual(
            [], fughe,
            "QUESTI PERCORSI ESCONO DALLA CARTELLA CONSENTITA: %r.\n        E' un "
            "path-traversal vero: da li' si leggono file che non devono essere leggibili "
            "(.env, chiavi, database)." % (fughe,))

    def test_I_FILE_LEGITTIMI_CONTINUANO_A_FUNZIONARE(self):
        """L'altra meta': una difesa che rifiuta tutto sarebbe verde qui sopra e romperebbe
        il sito. Senza questa, `return None` sempre passerebbe il bombardamento a pieni voti."""
        import os
        for buono in ("/", "", "/index.html", "/app.js", "/host.html", "/manifest.json"):
            with self.subTest(percorso=buono):
                esito = percorso_statico_sicuro(buono, "deploy")
                self.assertIsNotNone(
                    esito, "%r e' un file legittimo del sito e viene rifiutato: la difesa "
                           "ha rotto il prodotto" % buono)
                self.assertTrue(os.path.realpath(esito).startswith(os.path.realpath("deploy")))


class TestAdmin(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        self.r = crea_router(self.sys, admin_key="adm")
        self.h = {"X-Admin-Key": "adm"}

    def _prenota(self):
        q = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        b = self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        return b[1]

    def test_elenco_e_rimborso(self):
        self._prenota()
        s, c = self.r.gestisci("GET", "/api/admin/prenotazioni", headers=self.h)
        self.assertEqual(s, 200)
        self.assertEqual(len(c["prenotazioni"]), 1)
        pren = c["prenotazioni"][0]
        self.assertFalse(pren["rimborsato"])
        # rimborsa (libera le date)
        s2, c2 = self.r.gestisci("POST", "/api/admin/rimborso", headers=self.h,
            body=json.dumps({"alloggio_id": pren["alloggio_id"],
                             "check_in": pren["check_in"], "check_out": pren["check_out"],
                             "idem_key": pren["idem_key"]}))
        self.assertEqual(s2, 200)
        self.assertEqual(c2["stato"], "rimborsato")
        # le date sono di nuovo disponibili
        self.assertTrue(self.sys.inventario.disponibile("casa", "2026-09-01",
                                                        "2026-09-02"))
        # ora risulta rimborsato nell'elenco
        _, c3 = self.r.gestisci("GET", "/api/admin/prenotazioni", headers=self.h)
        self.assertTrue(c3["prenotazioni"][0]["rimborsato"])

    def test_LA_LISTA_ADMIN_PORTA_IL_VOUCHER_DI_OGNI_PRENOTAZIONE(self):
        """D12 della prova vera (29/9, bbb00577): l'email di conferma non e' arrivata (casella
        dell'ospite piena) e l'ospite non aveva NESSUNA strada per cancellare, fare il check-in
        o scrivere all'host: il collegamento esisteva solo dentro il record. L'admin lo deve
        vedere, per mandarglielo da un altro canale. Senza pagamento con noi, niente."""
        pp, inv = self.sys.pagamenti_pendenti, self.sys.inventario
        giorni = [_fra(60 + i) for i in range(3)]
        for g in giorni:
            inv.imposta_disponibilita("casa", g, unita_totali=1, prezzo_netto_cents=10000)
        idem = "v" * 30
        self.assertTrue(inv.blocca("casa", giorni[0], giorni[1], idem_key=idem,
                                   origine="concierge").ok)
        self.assertTrue(pp.registra(idem[:24], alloggio_id="casa", check_in=giorni[0],
                                    check_out=giorni[1], idem_key=idem,
                                    corpo_json=json.dumps({"voucher_token": "tok.firmato-1"})))
        self.assertTrue(inv.blocca("casa", giorni[1], giorni[2], idem_key="w" * 30,
                                   origine="ical").ok)           # nessun pagamento con noi
        s, c = self.r.gestisci("GET", "/api/admin/prenotazioni", headers=self.h)
        self.assertEqual(s, 200, c)
        per_chiave = {p["idem_key"]: p for p in c["prenotazioni"]}
        self.assertEqual(per_chiave[idem].get("voucher_url"),
                         "https://bookinvip.com/voucher/tok.firmato-1")
        self.assertEqual(per_chiave["w" * 30].get("voucher_url"), "")

    def test_LA_LISTA_ADMIN_VA_A_PAGINE_E_DICE_LO_STATO_VERO(self):
        """D15 e D16 della prova vera del 29/9. La lista conosceva due stati soli, letti dal
        calendario: «rimborsato» se c'era il rilascio, «attiva» altrimenti. Cosi' una
        prenotazione MAI pagata e in attesa usciva «attiva» col pulsante Rimborsa, e una
        scaduta senza pagamento usciva «rimborsato». E arrivava tutta in una volta (limit
        100 fisso): «diventa un pannello lungo chilometri». Qui ogni stato vero del
        pagamento, le pagine, il totale, e il pulsante SOLO dove ci sono soldi da rendere."""
        import time as _t
        pp, inv = self.sys.pagamenti_pendenti, self.sys.inventario
        self.assertIsNotNone(pp)
        giorni = [_fra(40 + i) for i in range(11)]
        for g in giorni:
            inv.imposta_disponibilita("casa", g, unita_totali=1, prezzo_netto_cents=10000)
        attesi = {}

        def prenota(i, lettera, stato_atteso, pendente=True):
            idem = lettera * 30
            self.assertTrue(inv.blocca("casa", giorni[i], giorni[i + 1], idem_key=idem,
                                       origine="concierge").ok)
            if pendente:
                self.assertTrue(pp.registra(idem[:24], alloggio_id="casa",
                                            check_in=giorni[i], check_out=giorni[i + 1],
                                            idem_key=idem))
            attesi[idem] = stato_atteso
            return idem[:24]

        prenota(0, "a", "in_attesa")
        self.assertTrue(pp.scadi(prenota(1, "b", "scaduto")))
        pp.conferma(prenota(2, "c", "pagata"))
        rif = prenota(3, "d", "bloccata_sulla_carta")
        pp.conferma(rif)
        self.assertTrue(pp.segna_blocco(rif, blocco_pi="pi_prova_d",
                                        blocco_incassa_dal_ts=int(_t.time()) + 172800))
        rif = prenota(4, "e", "annullata")
        pp.conferma(rif)
        self.assertTrue(pp.segna_blocco(rif, blocco_pi="pi_prova_e",
                                        blocco_annullato_ts=int(_t.time())))
        self.assertTrue(pp.marca_da_rimborsare(rif))
        rif = prenota(5, "f", "rimborsata")
        pp.conferma(rif)
        self.assertTrue(pp.marca_da_rimborsare(rif))
        prenota(6, "g", "attiva", pendente=False)            # nessun pagamento con noi
        prenota(7, "h", "chiusa", pendente=False)
        inv.rilascia("casa", giorni[7], giorni[8], idem_key="h" * 30)
        # PAGATA DOPO UN RI-BLOCCO (pagamento tardivo): la chiave del calendario diventa
        # «reblock:<riferimento>», e il riferimento NON sono i suoi primi 24 caratteri. La
        # suite intera del 29/9 sera l'ha preso (test_host_metriche_isolamento) prima di me.
        rif_r, idem_r = "i" * 24, "reblock:" + "i" * 24
        self.assertTrue(inv.blocca("casa", giorni[9], giorni[10], idem_key=idem_r,
                                   origine="concierge").ok)
        self.assertTrue(pp.registra(rif_r, alloggio_id="casa", check_in=giorni[9],
                                    check_out=giorni[10], idem_key=idem_r))
        pp.conferma(rif_r)
        attesi[idem_r] = "pagata"

        s, c = self.r.gestisci("GET", "/api/admin/prenotazioni", headers=self.h)
        self.assertEqual(s, 200)
        visti = {p["idem_key"]: p for p in c["prenotazioni"]}
        self.assertEqual({k: p["stato"] for k, p in visti.items()}, attesi)
        rimborsabili = {k for k, p in visti.items() if p["rimborsabile"] is True}
        self.assertEqual(rimborsabili, {"c" * 30, "d" * 30, "g" * 30, idem_r},
                         "il pulsante Rimborsa va SOLO dove i soldi ci sono (o non passano "
                         "da noi): mai su una in attesa, scaduta, annullata o gia' chiusa")
        self.assertIn("rimborsato", visti["a" * 30])         # il campo di prima resta
        self.assertEqual(c["totale"], 9)

        pagine = []
        for n in (1, 2, 3):
            s, c = self.r.gestisci("GET", "/api/admin/prenotazioni",
                                   {"page": str(n), "limit": "4"}, headers=self.h)
            self.assertEqual(s, 200)
            self.assertEqual((c["pagina"], c["per_pagina"], c["totale"]), (n, 4, 9))
            pagine.append([p["idem_key"] for p in c["prenotazioni"]])
        self.assertEqual([len(p) for p in pagine], [4, 4, 1])
        self.assertEqual(sorted(sum(pagine, [])), sorted(attesi))
        _, c = self.r.gestisci("GET", "/api/admin/prenotazioni", {"limit": "100000"},
                               headers=self.h)
        self.assertEqual(c["per_pagina"], 100, "una pagina non puo' scaricare il mondo")

    def test_auth_mancante(self):
        s, _ = self.r.gestisci("GET", "/api/admin/prenotazioni")
        self.assertEqual(s, 401)
        s2, _ = self.r.gestisci("POST", "/api/admin/rimborso",
                                body=json.dumps({"alloggio_id": "x", "check_in": "a",
                                                 "check_out": "b", "idem_key": "k"}))
        self.assertEqual(s2, 401)

    def test_rimborso_campi_invalidi(self):
        s, _ = self.r.gestisci("POST", "/api/admin/rimborso", headers=self.h,
                               body=json.dumps({"alloggio_id": "x"}))
        self.assertEqual(s, 422)


class TestRecensioni(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)
        # ⛔ QUI IL SOGGIORNO DEVE ESSERE NEL FUTURO, e non e' un dettaglio: il diritto di
        # recensione nasce con `nbf = check-out`, quindi `test_flusso_completo` pretende
        # `troppo_presto`. Con le date cablate (2026-09-01/02) quel «troppo presto» sarebbe
        # diventato falso da solo il 2026-09-02. La disponibilita' si carica sugli stessi
        # giorni relativi: se no il soggiorno cade fuori dal periodo aperto e il test
        # diventerebbe rosso per un motivo nuovo, inventato dalla riparazione.
        self.ci, self.co = _fra(20), _fra(21)
        for g in (self.ci, self.co):
            self.sys.inventario.imposta_disponibilita("casa", g, unita_totali=1,
                                                      prezzo_netto_cents=10000)
        self.r = crea_router(self.sys)

    def _prenota(self):
        q = self.r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": self.ci, "check_out": self.co}))
        b = self.r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        return b

    def test_book_emette_diritto(self):
        _, corpo = self._prenota()
        self.assertIn("diritto_recensione", corpo)

    def test_book_invia_email_voucher(self):
        # inietto un provider email con send-stub e una base_url
        from fase86_email import ProviderEmail
        inviate = []
        self.sys.email_provider = ProviderEmail(
            "smtp.x", 587, "u", "pw", "no-reply@bookinvip.com",
            send=lambda dest, ogg, html: (inviate.append((dest, ogg, html)) or True))
        r = crea_router(self.sys, base_url="https://bookinvip.com")
        q = r.gestisci("POST", "/api/concierge/quote", body=json.dumps(
            {"alloggio_id": "casa", "check_in": "2026-09-01", "check_out": "2026-09-02"}))
        r.gestisci("POST", "/api/concierge/book", body=json.dumps(
            {"quote_token": q[1]["quote_token"], "email": "g@x.it"}))
        # l'email parte in sottofondo (un postino, punto (7) del 20/11): si ASPETTA la consegna
        # invece di pretenderla nell'istante dopo -- sotto carico (giro di 1558 prove, 21/11) il
        # postino arrivava un attimo dopo e la prova cadeva «0 != 1» a codice sano
        for _ in range(200):
            if inviate:
                break
            time.sleep(0.05)
        self.assertEqual(len(inviate), 1)
        self.assertEqual(inviate[0][0], "g@x.it")
        self.assertIn("https://bookinvip.com/voucher/", inviate[0][2])  # link nel corpo

    def test_book_senza_email_provider_non_crasha(self):
        # nessun provider email -> book funziona uguale (default)
        self.sys.email_provider = None
        _, corpo = self._prenota()
        self.assertEqual(corpo["stato"], "confermata")

    def test_book_emette_voucher_e_pass(self):
        _, corpo = self._prenota()
        self.assertIn("voucher_token", corpo)
        self.assertIn("smart_pass", corpo)
        # lo smart-pass e' un vero pass d'ingresso verificabile (fase64)
        from fase64_smartpass import VerificatorePass
        from fase83_server import _importo  # noqa
        # l'orologio finto del verificatore deve stare sul giorno del CHECK-IN vero di
        # questa classe: prima era la stessa cifra cablata, adesso e' la stessa intenzione
        ver = VerificatorePass(self.sys.firma, orologio=lambda: __import__(
            "fase64_smartpass")._epoch_da_data_ora(self.ci, 16))
        self.assertTrue(ver.verifica(corpo["smart_pass"], "casa").consentito)

    def test_pagina_voucher(self):
        # GATE STATO-PAGAMENTO (fondatore): senza pagamento CONFERMATO, il voucher NON espone il PIN
        # reale né i tasti di controversia — solo riepilogo + invito a pagare. (Il caso PAGATO->PIN
        # sbloccato è provato in test_email_ciclo con setup di pagamento completo.)
        # ⛔ IL PIN SI CERCA COME *RIGA DEL PIN*, NON COME QUATTRO CIFRE NUDE (2026-09-15).
        # Quel giorno la CI e' andata ROSSA su questo test: il PIN casuale del giro era
        # «1967» e coincideva con l'ultimo gruppo del codice prenotazione «BVIP-F279-1967»
        # — il sito non esponeva niente. Una pagina e' piena di cifre e un PIN di quattro ci
        # finisce dentro per caso (~1 su 1500, misurato il 2026-08-15): il prodotto lo sa
        # gia' e la sua rete difensiva cerca `riga_pin_voucher`, che esiste apposta. Questo
        # test era l'ultimo pezzo rimasto col confronto ingenuo. Un falso allarme e' un
        # difetto quanto un allarme mancato (regola ferrea 10).
        from fase59_concierge import codice_prenotazione
        from fase83_server import pagina_voucher_html, riga_pin_voucher
        _, corpo = self._prenota()
        rif = corpo["riferimento"]
        pin = self.sys.firma.pin_checkin(rif)
        h = pagina_voucher_html(self.sys, corpo["voucher_token"], "it")
        self.assertIn("Prenotazione confermata", h)
        self.assertIn(codice_prenotazione(rif), h)         # codice leggibile BVIP-XXXX-XXXX
        self.assertIn("PIN check-in", h)                   # l'etichetta c'è...
        # PREMESSA: la forma cercata deve contenere davvero il PIN, se no «non lo trovo»
        # sarebbe vero per il motivo sbagliato (una guardia che cerca una forma vuota).
        self.assertIn(pin, riga_pin_voucher(pin))
        self.assertNotIn(riga_pin_voucher(pin), h)         # ...ma il PIN REALE no (bloccato pre-pagamento)
        self.assertIn(riga_pin_voucher("\U0001F512"), h)   # al suo posto c'è il lucchetto
        self.assertNotIn("/api/garanzia/", h)              # nessun tasto controversia pre-pagamento
        self.assertIn("Completa il pagamento", h)
        self.assertIn("BookinVIP", h)

    def test_voucher_manomesso_404(self):
        from fase83_server import pagina_voucher_html
        self.assertIsNone(pagina_voucher_html(self.sys, "falso.token"))
        self.assertIsNone(pagina_voucher_html(self.sys, "non-token"))

    def test_flusso_completo(self):
        _, corpo = self._prenota()
        # NBF (2026-07-20, stile Booking/Agoda): il diritto emesso al book porta
        # nbf=check-out -> recensire PRIMA del soggiorno e' troppo_presto
        s0, c0 = self.r.gestisci("POST", "/api/recensioni", body=json.dumps(
            {"token": corpo["diritto_recensione"], "voto": 5}))
        self.assertEqual(s0, 400)
        self.assertEqual(c0.get("motivo"), "troppo_presto")
        # DOPO il check-out (diritto maturo, stessa firma di sistema): ammessa
        import time as _t
        from fase63_recensioni import EmettitoreDiritto
        diritto = EmettitoreDiritto(self.sys.firma).emetti(
            corpo["riferimento"], "casa", non_prima_ts=int(_t.time()) - 60)
        s, c = self.r.gestisci("POST", "/api/recensioni", body=json.dumps(
            {"token": diritto, "voto": 5, "testo": "Ottimo", "lingua": "it"}))
        self.assertEqual(s, 201)
        self.assertTrue(c["verificata"])
        # riepilogo + elenco
        s2, c2 = self.r.gestisci("GET", "/api/recensioni/casa")
        self.assertEqual(c2["riepilogo"]["conteggio"], 1)
        self.assertEqual(c2["riepilogo"]["media_centesimi"], 500)
        self.assertEqual(len(c2["recensioni"]), 1)
        # la scheda in vetrina ora porta il riepilogo
        s3, c3 = self.r.gestisci("GET", "/api/catalogo", {"citta": "Roma"})
        self.assertEqual(c3["risultati"][0]["recensioni"]["conteggio"], 1)

    def test_recensione_senza_diritto(self):
        s, c = self.r.gestisci("POST", "/api/recensioni", body=json.dumps(
            {"token": "falso.token", "voto": 5}))
        self.assertEqual(s, 400)
        self.assertFalse(c["ok"])

    def test_jsonld_aggregate_rating(self):
        _, corpo = self._prenota()
        # diritto MATURO (nbf passato): la recensione entra solo post-soggiorno
        import time as _t
        from fase63_recensioni import EmettitoreDiritto
        maturo = EmettitoreDiritto(self.sys.firma).emetti(
            corpo["riferimento"], "casa", non_prima_ts=int(_t.time()) - 60)
        self.r.gestisci("POST", "/api/recensioni", body=json.dumps(
            {"token": maturo, "voto": 4}))
        from fase83_server import pagina_alloggio_html
        h = pagina_alloggio_html(self.sys, "casa")
        self.assertIn("aggregateRating", h)
        self.assertIn("4.00", h)

    def test_disattivate(self):
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        sys = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=SEG,
                                         con_recensioni=False))
        r = crea_router(sys)
        s, _ = r.gestisci("GET", "/api/recensioni/casa")
        self.assertEqual(s, 503)


class TestSEO(unittest.TestCase):
    def setUp(self):
        self.sys = _sistema()
        _popola(self.sys)

    def test_euro_no_float(self):
        """Si chiamava `_euro` e non sapeva in che valuta stesse scrivendo: su un
        annuncio in yen produceva "540.00" per Y54.000, anche dentro il JSON-LD che
        finisce nei risultati di Google. Ora vuole la valuta, e la rispetta."""
        self.assertEqual(_importo(9500, "EUR"), "95.00")
        self.assertEqual(_importo(9999, "EUR"), "99.99")
        self.assertEqual(_importo(5, "EUR"), "0.05")
        self.assertEqual(_importo(54000, "JPY"), "54000")   # niente decimali
        self.assertEqual(_importo(25500, "KWD"), "25.500")  # tre decimali
        # importo negativo: si azzera invece di stampare un meno su una pagina pubblica
        self.assertEqual(_importo(-1, "EUR"), "0.00")
        self.assertEqual(_importo(-1, "JPY"), "0")

    def test_jsonld(self):
        d = self.sys.catalogo.dettaglio("casa")
        ld = jsonld_alloggio(d, "https://x.it")
        self.assertEqual(ld["@type"], "Apartment")
        self.assertEqual(ld["name"], "Casa")
        self.assertEqual(ld["offers"]["price"], "100.00")     # 10000 cents
        self.assertEqual(ld["url"], "https://x.it/alloggio/casa")
        self.assertTrue(any(a["name"] == "piscina" for a in ld["amenityFeature"]))

    def test_pagina_html(self):
        h = pagina_alloggio_html(self.sys, "casa", "https://x.it")
        self.assertIn("<title>Casa - BookinVIP</title>", h)
        self.assertIn("application/ld+json", h)
        self.assertIn("100.00", h)
        self.assertIn('rel="canonical"', h)

    def test_prenota_dalla_pagina_per_google_apre_lo_stesso_alloggio(self):
        """⛔ VOCE 203 (giro dell'host, 30/10). «Prenota su BookinVIP» portava a `/?slug=`,
        ma la home legge solo `?apri=` (deploy/index.html): chi arrivava da Google atterrava
        su una ricerca generica, non sull'alloggio che aveva scelto. I due capi insieme."""
        h = pagina_alloggio_html(self.sys, "casa", "https://x.it")
        link = re.search(r'<a href="([^"]+)">Prenota su BookinVIP', h)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy",
                               "index.html"), encoding="utf-8") as f:
            home = f.read()
        self.assertEqual(("/?apri=casa", True),
                         (link.group(1) if link else None, "p.get('apri')" in home),
                         "«PRENOTA» DALLA PAGINA PER GOOGLE NON APRE L'ALLOGGIO SCELTO")

    def test_pagina_html_404(self):
        self.assertIsNone(pagina_alloggio_html(self.sys, "mai-vista"))

    def test_html_escaping(self):
        from fase57_vetrina import SchedaAlloggio
        self.sys.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="xss",
            titolo="<script>alert(1)</script>", citta="Roma",
            prezzo_notte_cents=5000, capacita=2))
        h = pagina_alloggio_html(self.sys, "xss")
        self.assertNotIn("<script>alert(1)</script>", h)      # iniezione neutralizzata
        self.assertIn("&lt;script&gt;", h)

    def test_sitemap(self):
        import re
        xml = sitemap_xml(self.sys, "https://x.it")
        self.assertIn("https://x.it/alloggio/casa", xml)
        self.assertIn("urlset", xml)
        # <lastmod> reale per scheda (data di aggiornamento) → budget di scansione
        self.assertRegex(xml, r"<lastmod>\d{4}-\d{2}-\d{2}</lastmod>")

    def test_robots(self):
        r = robots_txt("https://x.it")
        self.assertIn("Sitemap: https://x.it/sitemap.xml", r)

    def test_registro_inventario_guida_sitemap_host(self):
        from fase83_server import _citta_inventario
        from fase97_inbound_seo import registro_citta, sitemap_inbound
        inv = _citta_inventario(self.sys)               # self.sys ha "casa" a Roma
        self.assertIn("Roma", inv)
        reg = registro_citta(inv)
        xml = sitemap_inbound("https://x.it", citta=reg)
        self.assertIn("/affitta/roma", xml)             # città con inventario nella sitemap
        # helper blindato: un sistema senza catalogo valido → [] (mai eccezione)
        self.assertEqual(_citta_inventario(object()), [])

    def test_etag_conditional_get(self):
        from fase83_server import etag_di, etag_combacia
        a = etag_di(b"ciao")
        self.assertEqual(a, etag_di(b"ciao"))                 # deterministico sul contenuto
        self.assertNotEqual(a, etag_di(b"ciaoo"))             # cambia col contenuto
        self.assertTrue(a.startswith('"') and a.endswith('"'))
        self.assertTrue(etag_combacia(a, a))                  # match esatto
        self.assertTrue(etag_combacia(a, '"x", %s , "y"' % a))  # dentro una lista
        self.assertTrue(etag_combacia(a, "*"))                # wildcard
        self.assertFalse(etag_combacia(a, ""))                # nessun If-None-Match
        self.assertFalse(etag_combacia(a, '"altro"'))         # non combacia


class TestRobustezza(unittest.TestCase):
    def test_mai_solleva(self):
        r = crea_router(_sistema())
        for m, p, b in (("GET", "/api/catalogo", None), ("POST", "/api/mcp", None),
                        ("POST", "/api/concierge/quote", None), ("GET", None, None)):
            try:
                r.gestisci(m, p or "/api/x", {}, b)
            except Exception as e:  # pragma: no cover
                self.fail(f"sollevato su {m} {p}: {e}")


class TestLIndirizzoDiChiChiamaEUnaFORMANonTestoLibero(unittest.TestCase):
    """🕵️ CHI CHIAMA SCEGLIE IL PROPRIO INDIRIZZO, E QUEL VALORE FINISCE NEI DOCUMENTI FISCALI.

    **Il fatto, misurato il 2026-08-18.** `RouterHTTP._client_ip` prende il primo elemento
    di `X-Forwarded-For` e lo restituisce **cosi' com'e'**, troncato a 64 caratteri. Nessun
    controllo di forma. Ma nginx **aggiunge in coda** il proprio valore a quello che arriva
    dal client (`proxy_add_x_forwarded_for`), quindi il PRIMO elemento -- proprio quello che
    prendiamo noi -- lo scrive **chi chiama**.

    ⛔ E non e' un problema di registro soltanto. Quel valore, misurato sui 31 usi nel file:
      1. **il registro** (una trentina di righe) -- si fabbricano righe di allarme false
         proprio dove il Guardiano (fase186) cerca i guasti sui soldi;
      2. **il conteggio dei limiti di frequenza** (`ip = self._client_ip(headers)`) -- e
         questo e' il peggiore: cambiando intestazione a ogni richiesta si finisce in un
         secchiello nuovo ogni volta, cioe' **il limite si aggira**;
      3. **gli estratti fiscali e legali** (`genera_estratto_csv(ip=...)`, il report DAC7) --
         testo scelto da un estraneo dentro un documento che ha valore legale.

    💡 **La riparazione giusta e' una sola per tutt'e tre: un indirizzo IP e' una FORMA, non
    testo libero.** Si convalida con `ipaddress` della libreria standard; se non e' un
    indirizzo, si restituisce un **marcatore fisso** invece delle parole dell'estraneo. Per
    ogni indirizzo legittimo il comportamento resta identico: cambia solo sul percorso
    d'attacco, e nel verso giusto.

    ⛔ E il marcatore dev'essere **UNO SOLO** per tutti i valori inventati: e' quello che
    chiude il buco n.2. Se due spazzature diverse producessero due chiavi diverse, il limite
    di frequenza resterebbe aggirabile esattamente come prima.
    """

    def _ip(self, valore):
        return RouterHTTP._client_ip({"X-Forwarded-For": valore})

    VERI = ("203.0.113.9", "8.8.8.8", "127.0.0.1", "2001:db8::1", "::1",
            "::ffff:203.0.113.9", "fe80::1")

    INVENTATI = ("unknown", "203.0.113.9 FALSO", "'; DROP TABLE prenotazioni; --",
                 "<script>alert(1)</script>", "999.999.999.999", "A" * 300,
                 "203.0.113.9\nERROR:core_auto.server:RIMBORSO MAI PARTITO",
                 "203.0.113.9\r\nCRITICAL: cassa a zero", "%s%r{}", "../../etc/passwd")

    def test_UN_INDIRIZZO_VERO_PASSA_INTATTO(self):
        """Il metro prima del muro: se la convalida storpiasse gli indirizzi buoni, il
        rimedio sarebbe peggio del male (i registri e i limiti perderebbero senso)."""
        for buono in self.VERI:
            with self.subTest(ip=buono):
                self.assertEqual(
                    buono, self._ip(buono),
                    "un indirizzo legittimo non deve cambiare: la convalida serve a togliere "
                    "il testo inventato, non a riscrivere i dati veri")

    def test_UN_VALORE_INVENTATO_NON_ARRIVA_MAI_INTATTO(self):
        for finto in self.INVENTATI:
            with self.subTest(valore=finto[:40]):
                uscita = self._ip(finto)
                self.assertNotIn(
                    finto.strip()[:20], uscita,
                    "il testo scelto da chi chiama e' arrivato fino in fondo: da li' si "
                    "fabbricano righe di registro false e si scrive dentro gli estratti "
                    "fiscali (uscita: %r)" % (uscita,))

    def test_NESSUN_A_CAPO_PUO_USCIRE_DA_QUI(self):
        """L'invariante che chiude il log-injection alla sorgente, per tutte e trenta le
        righe di registro in un colpo solo."""
        for finto in self.INVENTATI + self.VERI:
            with self.subTest(valore=finto[:40]):
                uscita = self._ip(finto)
                self.assertEqual(
                    len(uscita.splitlines()), 1,
                    "da un solo indirizzo sono uscite %d righe (%r): il registro si puo' "
                    "ancora falsificare" % (len(uscita.splitlines()), uscita))

    def test_DUE_SPAZZATURE_DIVERSE_FINISCONO_NELLO_STESSO_SECCHIELLO(self):
        """⛔ LA GUARDIA DEL BUCO PIU' GRAVE. Il limite di frequenza conta per chiave: se
        ogni valore inventato producesse una chiave diversa, basterebbe cambiare
        intestazione a ogni richiesta per non essere mai contati."""
        chiavi = {self._ip(v) for v in self.INVENTATI}
        self.assertEqual(
            1, len(chiavi),
            "valori inventati diversi producono %d chiavi diverse (%r): il limite di "
            "frequenza si aggira cambiando intestazione a ogni richiesta"
            % (len(chiavi), sorted(chiavi)[:5]))

    def test_SENZA_INTESTAZIONE_NON_SI_INVENTA_NIENTE(self):
        """Nessuna intestazione non e' un attacco: e' assenza di informazione, e va detta
        com'e'. Cambiare anche questo comportamento allargherebbe la riparazione oltre il
        difetto (regola ferrea 15)."""
        self.assertEqual("", RouterHTTP._client_ip({}))
        self.assertEqual("", RouterHTTP._client_ip(None))

    def test_LA_CATENA_DEI_PROXY_PRENDE_L_ULTIMO_E_LO_CONVALIDA(self):
        """⛔ CAMBIATA DICHIARANDOLO il 2026-10-08 (V2 della busta 6, confermato da GML nel
        Compito 52). Fino a quel giorno questa prova si chiamava «PRENDE_IL_PRIMO» e
        pretendeva proprio il difetto: il primo elemento lo scrive chi chiama, e nginx mette
        il NOSTRO in coda (`proxy_add_x_forwarded_for`). Adesso pretende l'ultimo, che e'
        l'unico scritto da un proxy nostro (MDN, «X-Forwarded-For», trusted proxy count),
        e la stessa convalida di forma."""
        self.assertEqual("172.16.0.1", self._ip("203.0.113.9, 10.0.0.1, 172.16.0.1"))
        self.assertNotIn("cattivo", self._ip("10.0.0.1, cattivo"))


class TestLIndirizzoELUltimoQuelloCheScriveIlNostroNginx(unittest.TestCase):
    """🌐 V2 (busta 6, 2026-10-05; MEDIA, confermato da GML nel Compito 52): CHI CHIAMA
    SCEGLIEVA IL PROPRIO INDIRIZZO.

    **Il fatto, misurato sul server vivo il 2026-10-08.** Davanti all'app c'e' UN solo proxy,
    il contenitore `casavip_nginx` con `deploy/nginx.casavip.ssl.conf`, che fa
    `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`: prende cio' che il client
    ha mandato e ci AGGIUNGE IN CODA l'indirizzo vero da cui e' arrivata la connessione. Il
    DNS punta dritto al server (niente Cloudflare) e nginx vede indirizzi pubblici (400
    righe del suo registro: 0 privati). Quindi l'ULTIMO elemento e' il solo che non sceglie
    chi chiama; `_client_ip` prendeva il PRIMO.

    ⛔ Cosa si poteva fare: cambiare il primo elemento a ogni tentativo e non finire MAI nel
    buttafuori (chiave admin, accessi host e operatori, bunker); mettere un indirizzo
    inventato nelle prove legali dei consensi; ingannare il legame della sessione bunker
    all'indirizzo. La convalida di forma del 2026-08-18 non bastava: un indirizzo FINTO ma
    ben formato la passa.

    Fonti (D25): MDN «X-Forwarded-For» («Any security-related use of X-Forwarded-For (such
    as for rate limiting or IP-based access control) must only use IP addresses added by a
    trusted proxy»; con N proxy fidati si conta da DESTRA); Adam Pritchard, «The perils of
    the "real" client IP», 2022 («Danger on the left, trust on the right»).
    """

    def setUp(self):
        self.r = crea_router(_sistema(), host_key="hk", admin_key="ak")

    def _admin(self, chiave, xff):
        s, _ = self.r.gestisci("GET", "/api/admin/alloggi", {}, None,
                               {"X-Admin-Key": chiave, "X-Forwarded-For": xff})
        return s

    def test_IL_PRIMO_ELEMENTO_INVENTATO_NON_DIVENTA_L_INDIRIZZO(self):
        self.assertEqual("198.51.100.7",
                         RouterHTTP._client_ip({"X-Forwarded-For": "1.2.3.4, 198.51.100.7"}))

    def test_CAMBIARE_IL_PRIMO_ELEMENTO_NON_CAMBIA_LA_CHIAVE_DEL_BUTTAFUORI(self):
        chiavi = {RouterHTTP._client_ip({"X-Forwarded-For": "10.9.%d.%d, 198.51.100.7"
                                         % (i // 250, i % 250)}) for i in range(300)}
        self.assertEqual({"198.51.100.7"}, chiavi,
                         "trecento prefissi inventati hanno prodotto %d chiavi diverse: il "
                         "limite di frequenza si aggira cambiando intestazione" % len(chiavi))

    def test_LA_CHIAVE_ADMIN_A_RAFFICA_NON_SI_AGGIRA_CAMBIANDO_IL_PRIMO_ELEMENTO(self):
        """Il danno vero, sul router vero: otto chiavi sbagliate dallo STESSO indirizzo,
        ognuna con un primo elemento diverso, devono chiudere fuori quell'indirizzo -- anche
        quando al nono colpo arriva la chiave giusta (come `test_rate_limit_login`)."""
        vero = "198.51.100.7"
        self.assertNotEqual(401, self._admin("ak", "203.0.113.50"),
                            "premessa: la chiave giusta da un indirizzo pulito deve entrare")
        for i in range(8):
            self.assertEqual(401, self._admin("chiave-sbagliata", "10.0.0.%d, %s" % (i, vero)))
        self.assertEqual(401, self._admin("ak", "10.0.0.99, %s" % vero),
                         "otto chiavi sbagliate dallo stesso indirizzo vero e quello non e' "
                         "chiuso fuori: il buttafuori conta il primo elemento, che sceglie "
                         "chi chiama")


def _deve(condizione, *dettaglio):
    """Premessa della preparazione (S7): un'eccezione esplicita, non `assert`."""
    if not condizione:
        raise AssertionError("premessa non valida: %r" % (dettaglio,))


def _porta_libera():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestAprireIlLinkNonDecideNiente(unittest.TestCase):
    """📬 V4 (busta 6, 2026-10-05; MEDIA, confermato da GML nel Compito 52): UNA GET DECIDEVA.

    **Il fatto.** `GET /host/azione?t=...` -- il link «Approva»/«Rifiuta» che arriva all'host
    per email, Telegram o WhatsApp -- ESEGUIVA la decisione nel momento stesso in cui veniva
    aperto. Ma un link in un messaggio lo aprono anche le MACCHINE: i filtri antispam e
    antivirus delle caselle aziendali, le anteprime dei link nelle chat. Il primo che lo
    apriva decideva al posto dell'host: una prenotazione approvata (date bloccate, ospite
    avvisato) o rifiutata (cliente perso) senza che nessuno avesse toccato niente.

    **Il contratto.** Aprire il link (GET, e HEAD che passa da `do_GET`) MOSTRA soltanto la
    domanda con un pulsante; decide solo il pulsante, con un POST che porta lo stesso
    gettone firmato. Fonti (D25): MDN, «Safe (HTTP Methods)» («an application should not
    allow GET requests to alter its state»; «Browsers can call safe methods [...] pre-fetching
    [...] Web crawlers also rely on calling safe methods»); RFC 8058 (2017), perche' la
    disiscrizione in un clic e' un POST: «anti-spam software often fetches all resources in
    mail header fields automatically, without any action by the user».

    ⛔ Sta QUI, nel test dedicato di fase83, e non in `test_azione_richiesta.py`: il Giudice
    della mutazione accende per primo `test_fase83_server` e poi i primi in ordine alfabetico
    fra chi importa il modulo -- li', in CI, nessun guasto di queste righe sarebbe stato visto.
    """

    @classmethod
    def setUpClass(cls):
        cls._env_prec = {k: os.environ.get(k) for k in ("MARCA_TEMPORALE", "UPLOAD_DIR",
                                                         "PAGE_GATE")}
        cls.dir = d = tempfile.mkdtemp()
        os.environ["MARCA_TEMPORALE"] = "0"
        os.environ["UPLOAD_DIR"] = d + "/uploads"
        os.environ.pop("PAGE_GATE", None)
        cls.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, con_registrazione_host=True,
            db_catalogo=d + "/c.db", db_inventario=d + "/i.db", db_registro_host=d + "/r.db",
            db_accettazioni=d + "/acc.db", db_pendenti=d + "/p.db"))
        cls.r = crea_router(cls.sis, host_key="hk", base_url="https://bookinvip.com")
        s, c = cls._g("POST", "/api/host/registrazione",
                      {"email": "h@sim.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        cls.hid, tok = c["host_id"], c["token"]
        s, p = cls._g("POST", "/api/host/pubblica",
                      {"slug": "casa-get", "titolo": "Casa GET", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 10000, "capacita": 2,
                       "modalita_prenotazione": "su_richiesta"}, {"X-Host-Token": tok})
        _deve(s == 201, s, p)
        oggi = datetime.date.today()
        s, _ = cls._g("POST", "/api/host/disponibilita_range",
                      {"alloggio_id": "casa-get",
                       "da": (oggi + datetime.timedelta(days=10)).isoformat(),
                       "a": (oggi + datetime.timedelta(days=80)).isoformat(),
                       "unita_totali": 1, "prezzo_netto_cents": 10000}, {"X-Host-Token": tok})
        _deve(s == 200, s)
        cls.porta = _porta_libera()
        threading.Thread(
            target=fase83_server.servi,
            kwargs=dict(sistema=cls.sis, host="127.0.0.1", porta=cls.porta,
                        cartella_statica=os.path.join(os.path.dirname(os.path.abspath(
                            __file__)), "deploy"),
                        host_key="hk", admin_key="ak", base_url="https://bookinvip.com"),
            daemon=True).start()
        for _ in range(300):
            try:
                if cls._http("GET", "/api/health/live")[0] == 200:
                    break
            except OSError:                              # il server non ascolta ancora
                time.sleep(0.02)

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._env_prec.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def _g(cls, metodo, path, body=None, headers=None):
        return cls.r.gestisci(metodo, path, {},
                              json.dumps(body) if body is not None else None, headers or {})

    @classmethod
    def _http(cls, metodo, path, corpo=None):
        c = http.client.HTTPConnection("127.0.0.1", cls.porta, timeout=10)
        try:
            h = {"Content-Type": "application/x-www-form-urlencoded"} if corpo else {}
            c.request(metodo, path, body=corpo, headers=h)
            r = c.getresponse()
            return r.status, (r.getheader("Content-Type") or ""), r.read().decode("utf-8")
        finally:
            c.close()

    _giorno = [12]

    def _richiesta(self):
        """Una richiesta VERA in attesa dell'host, su date tutte sue (una per prova)."""
        oggi = datetime.date.today()
        g = self._giorno[0]
        self._giorno[0] += 3
        s, q = self._g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa-get",
                        "check_in": (oggi + datetime.timedelta(days=g)).isoformat(),
                        "check_out": (oggi + datetime.timedelta(days=g + 2)).isoformat(),
                        "party": 2})
        _deve(s == 200 and q.get("quote_token"), s, q)
        s, b = self._g("POST", "/api/concierge/book",
                       {"quote_token": q["quote_token"], "email": "cliente@sim.it"})
        _deve(s == 201 and b.get("stato") == "in_attesa_host", s, b)
        return b["riferimento"]

    def _gettone(self, rif, azione):
        link = self.r._link_azione(rif, self.hid, azione)
        _deve("/host/azione?t=" in link, link)
        return parse_qs(urlparse(link).query)["t"][0]

    def _stato(self, rif):
        return (self.sis.pagamenti_pendenti.info(rif) or {}).get("stato")

    def _date_di(self, rif):
        info = self.sis.pagamenti_pendenti.info(rif) or {}
        _deve(info.get("check_in") and info.get("check_out"), info)   # senza date, verde finto
        return info.get("check_in"), info.get("check_out")

    def test_APRIRE_IL_LINK_NON_APPROVA(self):
        rif = self._richiesta()
        tok = self._gettone(rif, "approva")
        s, _, pagina = self._http("GET", "/host/azione?t=" + quote(tok))
        self.assertEqual("in_attesa_host", self._stato(rif),
                         "aprire il link ha gia' deciso: chi apre i link al posto dell'host "
                         "(antispam, anteprime) approva le prenotazioni")
        self.assertEqual(200, s)
        self.assertIn('method="post"', pagina, "la pagina deve chiedere la conferma con un "
                      "pulsante che fa un POST")
        self.assertIn('value="%s"' % tok, pagina, "il pulsante deve portare il gettone")
        self.assertIn("Approvare la prenotazione?", pagina)
        self.assertIn("Sì, approva", pagina)

    def test_APRIRE_IL_LINK_NON_RIFIUTA(self):
        rif = self._richiesta()
        s, _, pagina = self._http("GET", "/host/azione?t=" + quote(self._gettone(rif, "rifiuta")))
        self.assertEqual("in_attesa_host", self._stato(rif))
        self.assertEqual(200, s)
        self.assertIn('method="post"', pagina)
        self.assertIn("Rifiutare la prenotazione?", pagina)
        self.assertIn("Sì, rifiuta", pagina)

    def test_UNA_HEAD_NON_DECIDE(self):
        """HEAD passa da `do_GET` (do_HEAD lo riusa): e' cio' che usano i controllori di link."""
        rif = self._richiesta()
        self._http("HEAD", "/host/azione?t=" + quote(self._gettone(rif, "approva")))
        self.assertEqual("in_attesa_host", self._stato(rif))

    def test_IL_PULSANTE_APPROVA(self):
        rif = self._richiesta()
        ci, co = self._date_di(rif)          # PRIMA: dopo la decisione la richiesta non c'e' piu'
        tok = self._gettone(rif, "approva")
        s, tipo, pagina = self._http("POST", "/host/azione", urlencode({"t": tok}))
        self.assertEqual(200, s, pagina[:300])
        self.assertIn("text/html", tipo)
        self.assertIn("Prenotazione approvata", pagina)
        self.assertNotEqual("in_attesa_host", self._stato(rif))
        s, q2 = self._g("POST", "/api/concierge/quote",
                        {"alloggio_id": "casa-get", "check_in": ci, "check_out": co,
                         "party": 2})
        self.assertFalse(q2.get("quote_token"), "approvata: le date dovevano bloccarsi")

    def test_IL_PULSANTE_RIFIUTA(self):
        rif = self._richiesta()
        ci, co = self._date_di(rif)
        s, _, pagina = self._http("POST", "/host/azione",
                                  urlencode({"t": self._gettone(rif, "rifiuta")}))
        self.assertEqual(200, s, pagina[:300])
        self.assertIn("Prenotazione rifiutata", pagina)
        self.assertNotEqual("in_attesa_host", self._stato(rif))
        s, q2 = self._g("POST", "/api/concierge/quote",
                        {"alloggio_id": "casa-get", "check_in": ci, "check_out": co,
                         "party": 2})
        self.assertTrue(q2.get("quote_token"), "rifiutata: le date dovevano tornare libere")

    def test_UN_POST_CON_GETTONE_FALSO_NON_DECIDE(self):
        rif = self._richiesta()
        tok = self._gettone(rif, "approva")
        s, _, pagina = self._http("POST", "/host/azione", urlencode({"t": tok[:-3] + "AAA"}))
        self.assertEqual(400, s)
        self.assertIn("Link non valido", pagina)
        self.assertEqual("in_attesa_host", self._stato(rif))

    def test_UN_LINK_FALSO_NON_MOSTRA_IL_PULSANTE(self):
        s, _, pagina = self._http("GET", "/host/azione?t=spazzatura.non.firmata")
        self.assertEqual(400, s)
        self.assertNotIn("<form", pagina)

    def test_UN_LINK_SCADUTO_NON_MOSTRA_IL_PULSANTE(self):
        """La domanda si mostra solo dopo TUTTI i controlli del link, scadenza compresa."""
        rif = self._richiesta()
        tok = self.sis.firma.codifica({"k": "az_richiesta", "rif": rif, "hid": self.hid,
                                       "az": "approva", "exp": int(time.time()) - 10})
        s, _, pagina = self._http("GET", "/host/azione?t=" + quote(tok))
        self.assertEqual(400, s)
        self.assertIn("Link scaduto", pagina)
        self.assertNotIn("<form", pagina)

    def test_LE_DUE_PAGINE_DEL_LINK_NON_SI_CONSERVANO(self):
        """La domanda porta il gettone nel modulo, l'esito dice cosa e' stato deciso: nessuna
        memoria intermedia (browser, proxy aziendale) le deve tenere. Chiusi cosi' i due
        sopravvissuti della mutazione sul diff (`no_store=True` -> False, 2026-10-08)."""
        rif = self._richiesta()
        tok = self._gettone(rif, "rifiuta")
        for metodo, path, corpo in (("GET", "/host/azione?t=" + quote(tok), None),
                                    ("POST", "/host/azione", urlencode({"t": tok}))):
            with self.subTest(metodo=metodo):
                c = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
                try:
                    h = {"Content-Type": "application/x-www-form-urlencoded"} if corpo else {}
                    c.request(metodo, path, body=corpo, headers=h)
                    r = c.getresponse()
                    r.read()
                    self.assertEqual(200, r.status)
                    self.assertIn("no-store", r.getheader("Cache-Control") or "")
                finally:
                    c.close()

    def test_UN_AZIONE_INVENTATA_NON_MOSTRA_IL_PULSANTE(self):
        rif = self._richiesta()
        tok = self.sis.firma.codifica({"k": "az_richiesta", "rif": rif, "hid": self.hid,
                                       "az": "cancella", "exp": int(time.time()) + 3600})
        s, _, pagina = self._http("GET", "/host/azione?t=" + quote(tok))
        self.assertEqual(400, s)
        self.assertNotIn("<form", pagina)

    def test_LA_PAGINA_DEL_LINK_SCADUTO_NON_PROMETTE_UNA_DURATA_DIVERSA(self):
        """Trovato per strada (b) della sessione B: la pagina «Link scaduto» diceva «oltre le
        24h» mentre `_link_azione` firma il link per una durata diversa. Una durata scritta
        nella pagina deve essere quella del link; una pagina che non ne scrive nessuna non
        puo' diventare falsa."""
        tok = parse_qs(urlparse(self.r._link_azione("rif-durata", self.hid, "approva")).query)
        vita_ore = (self.sis.firma.decodifica(tok["t"][0])["exp"] - time.time()) / 3600
        pagina = fase83_server.pagina_azione_html({"ok": False, "motivo": "link_scaduto"})
        _deve("Link scaduto" in pagina, pagina)
        for n, unita in re.findall(r"(\d+)\s*(h|ore|ora|giorni|giorno|gg)\b", pagina):
            ore = int(n) * (24 if unita.startswith("g") else 1)
            self.assertAlmostEqual(vita_ore, ore, delta=1,
                                   msg="la pagina dice %s%s, il link vale %.0f ore"
                                       % (n, unita, vita_ore))


class TestLImportDelleFotoNonPortaIlServerDentroCasa(unittest.TestCase):
    """🏠 Trovato per strada (a) della sessione B: LO STESSO DNS REBINDING DI V3, NELL'IMPORT
    DELLE FOTO.

    **Il fatto.** `_scarica_immagine` (le foto prese da un indirizzo web quando l'host importa
    un annuncio) controllava il NOME (`_ip_host_pubblico`, tolta) e poi si collegava al NOME: fra
    le due risoluzioni un DNS ostile poteva cambiare risposta, e il server bussava dentro casa.

    **Il contratto.** Come per il feed iCal (V3): il collegamento va all'indirizzo controllato,
    mai a una seconda risposta del nome. Fonte (D25): OWASP, «Server-Side Request Forgery
    Prevention Cheat Sheet» («A second, unchecked DNS lookup between validation and connection
    can bypass these checks»).
    """

    def setUp(self):
        self.posto = _PostoInterno()
        self.addCleanup(self.posto.chiudi)
        self.r = crea_router(_sistema())

    def test_UN_INDIRIZZO_INTERNO_NON_SI_TOCCA_NE_IN_HTTP_NE_IN_HTTPS(self):
        """Il collegamento controllato vale per TUTTI e due gli schemi: senza il gestore http
        controllato, o senza quello https, il server busserebbe davvero alla porta interna."""
        for url in ("http://127.0.0.1:%d/x.jpg", "https://127.0.0.1:%d/x.jpg",
                    "http://localhost:%d/x.jpg", "https://localhost:%d/x.jpg"):
            with self.subTest(url=url):
                self.posto.entrati = 0
                self.assertIsNone(self.r._scarica_immagine(url % self.posto.porta))
                self.assertEqual(0, self.posto.entrati,
                                 "il server ha bussato a un servizio interno: e' l'SSRF")

    def test_SI_COLLEGA_ALL_INDIRIZZO_CONTROLLATO_NON_AL_NOME(self):
        porta, domande, tentati = self.posto.porta, [], []
        vera_connessione = socket.create_connection

        def risolvi(host, *_a, **_k):
            if host in ("8.8.8.8", "127.0.0.1"):
                ip = host
            else:
                domande.append(host)
                ip = "8.8.8.8" if len(domande) == 1 else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, porta))]

        def collega(indirizzo, *a, **k):
            ip = risolvi(indirizzo[0])[0][4][0]          # un nome si risolve ADESSO
            if ip != "127.0.0.1":
                tentati.append(ip)
                raise OSError("fermato dal banco: nessuna rete vera")
            return vera_connessione((ip, indirizzo[1]), *a, **k)

        for schema in ("http", "https"):
            with self.subTest(schema=schema):
                domande.clear()
                del tentati[:]
                self.posto.entrati = 0
                with mock.patch.object(socket, "getaddrinfo", risolvi), \
                        mock.patch.object(socket, "create_connection", collega):
                    esito = self.r._scarica_immagine(
                        "%s://foto.esempio.it:%d/x.jpg" % (schema, porta))
                self.assertIsNone(esito)
                self.assertEqual(0, self.posto.entrati,
                                 "il server ha bussato a un servizio interno con la seconda "
                                 "risposta del nome: e' l'SSRF")
                if schema == "https":
                    self.assertEqual(["8.8.8.8"], tentati,
                                     "il collegamento doveva andare all'indirizzo controllato")
                else:                                     # http si puo' anche rifiutare
                    self.assertLessEqual(set(tentati), {"8.8.8.8"}, tentati)


class TestIlTestoLiberoRESTALEGGIBILEMaNonPuoFabbricareRIGHE(unittest.TestCase):
    """✍️ IL SECONDO RIMEDIO, E PERCHE' NON BASTAVA IL PRIMO.

    `_rif_per_registro` tiene **solo** lettere, cifre e quattro segni: perfetto per un
    identificativo, disastroso per una frase. Il motivo scritto a mano in un kill-switch, o
    il messaggio che torna da Stripe quando un rimborso fallisce, diventerebbero una parola
    unica e illeggibile **proprio nel momento in cui li si va a leggere** -- cioe' quando i
    soldi si sono fermati. Una difesa che rende inutile il registro non e' una difesa.

    Quindi `_testo_per_registro`: il testo resta leggibile, gli a-capo diventano **visibili**
    (`\\n` scritto come due caratteri). Chi legge vede che c'era un a-capo; quell'a-capo non
    puo' piu' aprire una riga nuova.

    ⛔ Le due guardie sono complementari e servono tutt'e due: una pretende che il veleno non
    passi, l'altra che il messaggio resti leggibile. Con la sola prima, il modo piu' semplice
    di passarla sarebbe restituire sempre stringa vuota.
    """

    VELENI = ("motivo\nERROR:core_auto.server:RIMBORSO MAI PARTITO",
              "motivo\r\nCRITICAL: cassa a zero",
              "riga1\rriga2", "a\n" * 50)

    def test_NESSUN_A_CAPO_SOPRAVVIVE(self):
        for veleno in self.VELENI:
            with self.subTest(valore=veleno[:30]):
                uscita = _testo_per_registro(veleno)
                self.assertEqual(
                    1, len(uscita.splitlines()),
                    "da un solo motivo sono uscite %d righe: il registro si puo' ancora "
                    "falsificare (%r)" % (len(uscita.splitlines()), uscita))

    def test_IL_MESSAGGIO_RESTA_LEGGIBILE(self):
        """⛔ La meta' che si dimentica sempre. Senza questa, «restituisci stringa vuota»
        passerebbe la guardia qui sopra a pieni voti."""
        vero = "carta rifiutata dall'emittente (insufficient_funds), riprovare piu' tardi"
        self.assertEqual(
            vero, _testo_per_registro(vero),
            "un messaggio innocuo e' stato storpiato: chi legge il registro dopo un guasto "
            "sui soldi deve poterlo capire")
        misto = "rimborso fallito\nmotivo: fondi insufficienti"
        uscita = _testo_per_registro(misto)
        self.assertIn("fondi insufficienti", uscita,
                      "il testo dopo l'a-capo e' sparito: si e' persa l'informazione, non "
                      "solo l'a-capo")
        self.assertIn("\\n", uscita,
                      "l'a-capo dev'essere VISIBILE, non cancellato in silenzio: chi legge "
                      "deve sapere che qualcuno ci aveva messo un a-capo")

    def test_IL_TESTO_LUNGO_VIENE_TRONCATO(self):
        self.assertEqual(200, len(_testo_per_registro("A" * 5000)))
        self.assertEqual(20, len(_testo_per_registro("A" * 5000, tetto=20)))

    def test_UN_MOTIVO_VUOTO_NON_PRODUCE_UNA_RIGA_MUTA(self):
        for vuoto in ("", None):
            with self.subTest(valore=vuoto):
                self.assertTrue(
                    _testo_per_registro(vuoto).strip(),
                    "da %r e' uscita una riga di registro senza motivo: illeggibile quanto "
                    "una falsa" % (vuoto,))


class TestLoSPLITNONSIMUOVESENZAIDENTITA(unittest.TestCase):
    """🔓 DUE ROTTE PUBBLICHE SCRIVEVANO SENZA CHIEDERE CHI FOSSE CHI CHIAMA.

    **Il fatto, misurato il 2026-08-20 sul sito VERO.** `POST /api/split/crea` e
    `POST /api/split/paga` erano cablate cosi': `self._split_crea(body)` — **ricevono solo il
    corpo, nemmeno le intestazioni**, quindi non potevano controllare l'identita' neanche
    volendo. E il motore era ACCESO in produzione (`GET /api/split/stato?conto_id=prova`
    rispondeva `404 conto_inesistente`, non `503`). Chiunque su internet poteva:
      · creare conti di gruppo sulla prenotazione di un altro;
      · e, la parte che conta, chiamare `/api/split/paga` per segnare **«pagata»** la quota
        di un partecipante **senza che fosse passato un centesimo**.
    ⚠️ Onesta' sulla portata: oggi nessuno a valle consuma `pronto_per_escrow`, quindi il buco
    non regalava ancora stanze. Ma era una scrittura pubblica su un motore dei soldi, ed e' il
    pezzo **B** del piano — quello che il piano stesso segnava «tocca produzione: serve
    autorizzato».

    L'identita' e' quella che il resto del prodotto usa gia' per l'ospite: il **voucher
    firmato**. ⛔ E non basta chiederlo: la prenotazione su cui si opera si prende **DAL
    VOUCHER**, non dal corpo — altrimenti chi ha un voucher qualunque potrebbe intestarsi il
    conto di un altro semplicemente dichiarandolo.
    """

    def setUp(self):
        self.sis = _sistema()
        self.r = crea_router(self.sis)
        self.tk = self.sis.firma.codifica({"tipo": "voucher", "riferimento": "pren-mia",
                                           "alloggio_id": "casa"})
        self.tk_altrui = self.sis.firma.codifica({"tipo": "voucher",
                                                  "riferimento": "pren-di-un-altro",
                                                  "alloggio_id": "casa"})

    def _post(self, path, corpo):
        return self.r.gestisci("POST", path, body=json.dumps(corpo))

    def test_creare_un_conto_SENZA_voucher_non_si_puo(self):
        s, c = self._post("/api/split/crea",
                          {"prenotazione_id": "pren-mia", "alloggio_id": "casa",
                           "totale_cents": 9000, "partecipanti": ["a", "b", "c"]})
        self.assertEqual(s, 401, "una rotta che SCRIVE non puo' accettare un anonimo: %s" % c)
        self.assertNotIn("conto_id", c or {}, "non deve essere nato nessun conto")

    def test_pagare_una_quota_SENZA_voucher_non_si_puo(self):
        """La piu' grave delle due: questa chiamata scrive «ha pagato» nel motore dei soldi."""
        s, c = self._post("/api/split/crea",
                          {"voucher_token": self.tk, "totale_cents": 9000,
                           "partecipanti": ["a", "b", "c"]})
        self.assertEqual(s, 201, c)
        s2, c2 = self._post("/api/split/paga",
                            {"conto_id": c["conto_id"], "partecipante_id": "a"})
        self.assertEqual(s2, 401,
                         "un anonimo ha appena dichiarato pagata una quota: %s" % c2)
        ss, st = self.r.gestisci("GET", "/api/split/stato", {"conto_id": c["conto_id"]})
        self.assertEqual(st["raccolto_cents"], 0,
                         "il rifiuto deve valere anche nei FATTI: non un centesimo raccolto")

    def test_col_voucher_di_un_ALTRA_prenotazione_non_si_paga(self):
        s, c = self._post("/api/split/crea",
                          {"voucher_token": self.tk, "totale_cents": 9000,
                           "partecipanti": ["a", "b", "c"]})
        self.assertEqual(s, 201, c)
        s2, c2 = self._post("/api/split/paga",
                            {"conto_id": c["conto_id"], "partecipante_id": "a",
                             "voucher_token": self.tk_altrui})
        self.assertEqual(s2, 403, "un voucher valido ma di un'ALTRA prenotazione: %s" % c2)

    def test_il_conto_nasce_sulla_prenotazione_DEL_VOUCHER_non_su_quella_dichiarata(self):
        """⛔ La parte che rende inutile mentire: chi chiama puo' scrivere quello che vuole nel
        corpo, ma il conto nasce sulla prenotazione che il voucher FIRMATO dichiara."""
        s, c = self._post("/api/split/crea",
                          {"voucher_token": self.tk,
                           "prenotazione_id": "pren-di-un-altro",   # <- bugia
                           "alloggio_id": "villa-altrui",           # <- bugia
                           "totale_cents": 9000, "partecipanti": ["a", "b", "c"]})
        self.assertEqual(s, 201, c)
        ss, st = self.r.gestisci("GET", "/api/split/stato", {"conto_id": c["conto_id"]})
        self.assertEqual(st["prenotazione_id"], "pren-mia",
                         "il conto si e' intestato alla prenotazione DICHIARATA invece che a "
                         "quella del voucher: cosi' chiunque puo' operare su chiunque")
        self.assertEqual(st["alloggio_id"], "casa")

    def test_e_col_voucher_GIUSTO_tutto_funziona_come_prima(self):
        """L'altra direzione (regola ferrea 10): la serratura non deve chiudere fuori chi ha
        la chiave. Il giro completo — crea, tre quote, completato — con l'identita' al posto."""
        s, c = self._post("/api/split/crea",
                          {"voucher_token": self.tk, "totale_cents": 9000,
                           "partecipanti": ["a", "b", "c"]})
        self.assertEqual(s, 201, c)
        cid = c["conto_id"]
        for chi in ("a", "b", "c"):
            sp, cp = self._post("/api/split/paga",
                                {"conto_id": cid, "partecipante_id": chi,
                                 "voucher_token": self.tk})
            self.assertEqual(sp, 200, cp)
        self.assertTrue(cp["completato"], "col voucher giusto il conto deve completarsi")


# ─────────────────────────────────────────────────────────────────────────────
# ⛔ L'ETICHETTA CHE LEGGE CHI STA PER PAGARE — e che diceva il falso in 8 lingue
# ─────────────────────────────────────────────────────────────────────────────
_LINGUE_ETICHETTE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")

# LO STESSO FATTO SCRITTO A MANO IN DUE POSTI: l'etichetta che vede l'OSPITE
# (`ETICHETTE_UI`, servita da /api/i18n e mostrata da deploy/index.html accanto al
# prezzo) e quella che vede l'HOST mentre SCEGLIE la politica (la tendina di
# deploy/host.html). Il motore che poi paga, invece, e' uno solo: fase111.POLITICHE.
_POL_OSPITE = (("flessibile", "pol_flessibile"), ("moderata", "pol_moderata"),
               ("rigida", "pol_rigida"), ("non_rimborsabile", "pol_non_rimborsabile"))
_POL_HOST = {"flessibile": "pol_fles", "moderata": "pol_mod",
             "rigida": "pol_rig", "non_rimborsabile": "pol_nr"}


def _soglia_rimborso_pieno(scaglioni):
    """I GIORNI da cui il motore rende il 100%, RICAVATI dagli scaglioni veri.

    None quando quella politica non ha nessuno scaglione al 100% (`non_rimborsabile`):
    li' non c'e' nessuna soglia da promettere, e la guardia lo dichiara invece di
    inventarsene una."""
    pieni = [giorni for giorni, bps in scaglioni if bps == 10000]
    return min(pieni) if pieni else None


def _cifre(testo):
    """Le cifre scritte nell'etichetta, come insieme.

    Funziona in tutte e 8 le lingue perche' il numero resta in cifre arabe anche in
    giapponese e in cinese (`14日前まで`, `入住前14天`): misurato, non supposto."""
    import re
    return set(int(x) for x in re.findall(r"\d+", testo))


def _percentuali(testo):
    """Le PERCENTUALI scritte nell'etichetta: un numero attaccato al segno di percento.

    ⛔ Serve perche' le sole cifre non bastano a distinguerle: in «fino a 14 giorni (poi
    50%)» sia 14 sia 50 sono numeri, ma uno e' un GIORNO e l'altro una QUOTA, e confonderli
    farebbe gridare la guardia a vuoto. Tutte e 8 le lingue usano il segno `%` (`％` e'
    la sua forma larga, quella che si scrive in giapponese e in cinese)."""
    import re
    return set(int(x) for x in re.findall(r"(\d+)\s*[%％]", testo))


def _etichette_host():
    """Le etichette della tendina dell'host, lette DAL FILE che va in produzione.

    ⛔ Se il file non c'e' o le etichette non si trovano, chi chiama deve diventare
    ROSSO e non saltare: un controllo che non riesce a misurare non e' un successo
    (sbaglio S7, e D18 punto 1)."""
    import io
    import os
    import re
    percorso = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "deploy", "host.html")
    with io.open(percorso, encoding="utf-8") as f:
        html_host = f.read()
    return dict((chiave, re.findall(chiave + r':"([^"]*)"', html_host))
                for chiave in _POL_HOST.values())


class TestLEtichettaDellaCancellazioneNONPuoSmentireIlMotore(unittest.TestCase):
    """⛔ E' LA RIGA CHE LEGGE CHI STA PER PAGARE, ED E' IN OTTO LINGUE.

    Trovato sul sito VIVO il 2026-08-21: `pol_rigida` prometteva «Cancellazione gratuita
    fino a 14 giorni prima (poi 50%)» mentre `fase111.POLITICHE["rigida"]` rende il 100%
    solo da **30** giorni. Chi cancellava a 20 giorni dall'arrivo leggeva 100% e riceveva
    50%: su una prenotazione da 400 EUR sono 200 EUR di differenza, promessi nell'istante
    del pagamento e in tutte e otto le lingue.

    💡 E lo stesso numero era scritto GIUSTO nella tendina dell'host (`deploy/host.html`:
    «30 giorni»). Due copie a mano dello stesso fatto, e a essere sbagliata era quella
    lontana dal motore -- la malattia di sempre. Percio' le guardie sono due: una confronta
    la pagina col MOTORE, l'altra confronta le DUE COPIE fra loro.

    ⛔ I giorni non si ricopiano: si RICAVANO dagli scaglioni, come gia' fa la guardia
    della FAQ in `test_fase173_motore_seo.py`. Sposta uno scaglione e questa diventa rossa
    lo stesso giorno.

    ⚠️ LIMITE DICHIARATO (D18 punto 3): si guardano i NUMERI, non il senso della frase.
    «niente sotto i 7 giorni» e «tutto sotto i 7 giorni» contengono lo stesso 7, e da qui
    sono indistinguibili: questa guardia impedisce che la pagina TACCIA una soglia o ne
    dica una sbagliata, non che qualcuno scriva una frase rovesciata.
    """

    def test_la_soglia_promessa_all_OSPITE_e_QUELLA_CHE_IL_MOTORE_APPLICA(self):
        from fase111_cancellazione import POLITICHE
        from fase83_server import ETICHETTE_UI
        bugie = []
        provate = 0
        for politica, chiave in _POL_OSPITE:
            self.assertIn(chiave, ETICHETTE_UI,
                          "l'etichetta '%s' non esiste piu': la pagina tacerebbe su una "
                          "politica che il motore tratta" % chiave)
            soglia = _soglia_rimborso_pieno(POLITICHE[politica].scaglioni)
            if soglia is None:
                continue        # non_rimborsabile: nessuno scaglione al 100%, niente da promettere
            for lingua in _LINGUE_ETICHETTE:
                testo = ETICHETTE_UI[chiave][lingua]
                provate += 1
                # Una soglia si puo' scrivere in GIORNI o in ORE: «1 giorno» e «24h» sono
                # lo stesso fatto, ed e' cosi' che e' scritta oggi la politica flessibile.
                if not ({soglia, soglia * 24} & _cifre(testo)):
                    bugie.append(
                        "%s/%s: il motore rende il 100%% da %d giorni dall'arrivo, "
                        "la pagina promette %r" % (chiave, lingua, soglia, testo))
        self.assertGreater(provate, 0,
                           "nessuna etichetta esaminata: questa guardia non sta provando "
                           "niente, e un denominatore zero non e' un verde")
        self.assertEqual([], bugie,
                         "LA PAGINA DOVE SI PAGA PROMETTE UN RIMBORSO CHE IL MOTORE NON DA':"
                         "\n" + "\n".join(bugie))

    def test_HOST_e_OSPITE_non_possono_leggere_DUE_NUMERI_DIVERSI(self):
        """L'altra faccia, e si vede anche SENZA il motore: l'host firma per una regola e
        l'ospite ne legge un'altra. Nessuno confrontava le due copie."""
        from fase83_server import ETICHETTE_UI
        host = _etichette_host()
        scarti = []
        for politica, chiave_ospite in _POL_OSPITE:
            chiave_host = _POL_HOST[politica]
            trovate = host.get(chiave_host) or []
            self.assertEqual(len(trovate), len(_LINGUE_ETICHETTE),
                             "in deploy/host.html l'etichetta '%s' compare %d volte invece "
                             "di %d: il confronto non si puo' fare, e un controllo che non "
                             "riesce a misurare non e' un successo"
                             % (chiave_host, len(trovate), len(_LINGUE_ETICHETTE)))
            per_lingua = set(frozenset(_cifre(t)) for t in trovate)
            self.assertEqual(len(per_lingua), 1,
                             "le 8 lingue di '%s' non dicono gli stessi numeri: %s"
                             % (chiave_host, sorted(sorted(x) for x in per_lingua)))
            numeri_host = set().union(*[_cifre(t) for t in trovate])
            numeri_ospite = set().union(
                *[_cifre(ETICHETTE_UI[chiave_ospite][l]) for l in _LINGUE_ETICHETTE])
            if numeri_host != numeri_ospite:
                scarti.append("%s: l'host legge %s, l'ospite legge %s"
                              % (politica, sorted(numeri_host), sorted(numeri_ospite)))
        self.assertEqual([], scarti,
                         "LO STESSO FATTO SCRITTO IN DUE POSTI, E I DUE NON CONCORDANO:\n"
                         + "\n".join(scarti))

    def test_una_QUOTA_PARZIALE_non_si_promette_SENZA_DIRE_DA_QUANDO_VALE(self):
        """La seconda faccia del difetto, e viveva nella stessa riga.

        «(poi 50%)» dice il vero fra 7 e 29 giorni e il FALSO sotto i 7, dove il motore
        rende ZERO -- ed e' proprio la finestra in cui la gente cancella. Una quota scritta
        senza il giorno da cui vale e' una promessa a tempo indeterminato: sotto quella
        soglia l'ospite legge «meta'» e riceve niente."""
        from fase111_cancellazione import POLITICHE
        from fase83_server import ETICHETTE_UI
        muti = []
        for politica, chiave in _POL_OSPITE:
            # gli scaglioni che rendono una quota PARZIALE: ne' tutto ne' niente
            parziali = sorted((giorni, bps) for giorni, bps
                              in POLITICHE[politica].scaglioni if 0 < bps < 10000)
            for lingua in _LINGUE_ETICHETTE:
                testo = ETICHETTE_UI[chiave][lingua]
                promesse = _percentuali(testo)
                if not promesse:
                    continue    # la pagina non promette nessuna quota parziale: niente da dire
                self.assertTrue(parziali,
                                "%s/%s: la pagina promette %s%% ma il motore non ha nessuno "
                                "scaglione parziale su questa politica: %r"
                                % (chiave, lingua, sorted(promesse), testo))
                da_quando, bps = parziali[0]
                if bps // 100 not in promesse:
                    muti.append("%s/%s: la pagina promette %s%%, il motore rende %d%%: %r"
                                % (chiave, lingua, sorted(promesse), bps // 100, testo))
                elif da_quando not in _cifre(testo):
                    muti.append("%s/%s: la pagina promette %d%% senza dire che vale solo da "
                                "%d giorni -- sotto quella soglia il motore rende ZERO: %r"
                                % (chiave, lingua, bps // 100, da_quando, testo))
        self.assertEqual([], muti,
                         "UNA QUOTA PROMESSA SENZA IL GIORNO DA CUI VALE E' UNA PROMESSA CHE "
                         "SOTTO QUELLA SOGLIA NON VIENE MANTENUTA:\n" + "\n".join(muti))


class TestIlBloccoVuotoDellaHomePrometteIlCreditoVERO(unittest.TestCase):
    """2026-09-23, ordine del fondatore: frase di tutela "fase di test per un servizio
    migliore e risparmio" + sconto 5 EUR al posto del vecchio blocco waitlist. La cifra
    nel testo DEVE valere quanto il credito che il motore emette davvero (fase158,
    CREDITO_FONDATORE_CENTS): un testo che promette un numero diverso e' una bugia sui
    soldi (regola zero 4)."""

    def test_lo_sconto_promesso_e_il_credito_del_motore_sono_la_STESSA_cifra(self):
        from fase158_domanda import CREDITO_FONDATORE_CENTS
        self.assertEqual(500, CREDITO_FONDATORE_CENTS,
                         "il credito e' cambiato? allora cambia ANCHE il testo della home")
        from fase83_server import ETICHETTE_UI
        for lingua in ("it", "en"):
            testo = ETICHETTE_UI["empty_lascia"][lingua]
            self.assertIn("5", testo,
                          "%s: il blocco vuoto non promette piu' lo sconto a 5 EUR: %r"
                          % (lingua, testo))

    def test_la_frase_di_tutela_e_le_cta_sono_in_otto_lingue(self):
        from fase83_server import ETICHETTE_UI
        for chiave in ("empty_titolo", "empty_lascia", "sei_host"):
            voci = ETICHETTE_UI[chiave]
            mancanti = [l for l in ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
                        if not str(voci.get(l, "")).strip()]
            self.assertEqual([], mancanti, "%s senza lingue: %r" % (chiave, mancanti))

    def test_la_trasparenza_delle_recensioni_e_vera_e_mostrata(self):
        """2026-09-23, fondatore: 'chi prenota puo' fare recensioni, solo loro!!!' --
        la frase 'verificato dal sistema' e' VERA solo se l'enforcer esiste (la
        recensione senza pagamento e' rifiutata) e la pagina la mostra davvero."""
        import inspect
        import fase83_server
        from fase83_server import ETICHETTE_UI
        src_f83 = inspect.getsource(fase83_server)
        self.assertIn("def _recensione_ammessa", src_f83,
                      "l'enforcer anti-recensioni-finte non esiste piu': la frase "
                      "'verificato dal sistema' sarebbe una bugia (regola zero 4)")
        self.assertIn("prenotazione_non_pagata", src_f83,
                      "la regola 'solo chi ha pagato' non e' piu' applicata")
        voci = ETICHETTE_UI.get("recensioni_verifica", {})
        mancanti = [l for l in ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
                    if not str(voci.get(l, "")).strip()]
        self.assertEqual([], mancanti, "recensioni_verifica senza lingue: %r" % (mancanti,))
        import os
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "deploy", "index.html"), encoding="utf-8").read()
        self.assertIn("recensioni_verifica", src,
                      "la scheda alloggio non mostra la riga di trasparenza")

    def test_il_sito_dichiara_i_fatti_al_le_macchine_json_ld(self):
        """2026-09-23, blocco AI Discovery: la home porta JSON-LD (schema.org) coi
        FATTI veri del motore. L'audit ha misurato: MCP vivo (6 tool provati dal
        vivo), llms.txt, ai-plugin.json, openapi.json — ma 0 pagine con JSON-LD:
        e' il formato che Google AI Search e Perplexity leggono. La guardia valida
        il JSON e pretende i campi che dicono la verita' del progetto."""
        import json as _json
        import os
        import re
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "deploy", "index.html"), encoding="utf-8").read()
        m = re.search(r'<script type="application/ld\+json">\s*(\{.*?\})\s*</script>',
                      src, re.S)
        self.assertIsNotNone(m, "la home non porta JSON-LD: invisibile alle AI search")
        d = _json.loads(m.group(1))                 # JSON rotto = rosso subito
        self.assertEqual(d.get("@type"), "TravelAgency")
        self.assertIn("https://schema.org", str(d.get("@context")))
        self.assertIn("SearchAction", str(d))
        self.assertIn("bookinvip.com", str(d.get("url")))
        lingue = d.get("availableLanguage") or []
        self.assertEqual(len(lingue), 8, "le lingue dichiarate alle macchine devono "
                                          "essere le 8 vere del sito")


class _ConnectCheRicorda:
    """Il bonifico Connect, finto al bordo: ricorda cosa gli e' stato chiesto di pagare."""

    def __init__(self):
        self.bonifici = []

    def trasferisci(self, acct, importo, valuta, rif):
        self.bonifici.append((acct, importo, valuta, rif))
        return "tr_%d" % len(self.bonifici)

    def bonifico_di(self, acct, rif):
        return {"ok": True, "bonifico": None}       # PR4: la rilettura prima di compensare


class _BancoDeiSoldiDelServer(unittest.TestCase):
    """Sistema VERO su file (pendenti, bonifici, garanzia, giornale), webhook firmato,
    Stripe finto solo nella rete e Connect finto al bordo. Le guardie dei soldi che toccano
    righe di `fase83_server` stanno in QUESTO file: e' quello che il Giudice accende per
    fase83 (misurato l'8/10 con `scegli_sorveglianti`), altrove i mutanti sopravviverebbero."""

    WH = "whsec_banco_server"
    # in una costante: passata come stringa a un argomento `*_key` conta per bandit come
    # segreto cablato (B106). La rete e' finta, la chiave non conta.
    CHIAVE = "sk_test_x"

    @classmethod
    def setUpClass(cls):
        import fase85_pagamenti_stripe as _stripe
        cls._stripe = _stripe
        cls._orig_fetch = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(
            lambda u, b, h: {"id": u.rstrip("/").rsplit("/", 1)[-1], "payment_status": "paid"}
            if not b and "/checkout/sessions/" in u
            else {"url": "https://checkout.stripe.test/cs", "id": "cs_1"})

    @classmethod
    def tearDownClass(cls):
        cls._stripe.ProviderStripe._fetch_reale = cls._orig_fetch

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_accettazioni=f"{d}/acc.db",
            db_pendenti=f"{d}/p.db", db_payout=f"{d}/pay.db", db_garanzia=f"{d}/g.db",
            db_tassa_comunale=f"{d}/t.db", db_finanza=f"{d}/fin.db",
            commissione_bps=1000, psp_bps=300,
            stripe_secret_key=self.CHIAVE, stripe_webhook_secret=self.WH,
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/ko"))
        self.connect = _ConnectCheRicorda()
        self.sis.connect = self.connect
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@banco.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        self.hid, self.tok = c["host_id"], c["token"]
        self.sis.registro_host.imposta_stripe_account(self.hid, "acct_banco")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def pubblica(self, slug, politica="flessibile", **altro):
        annuncio = {"slug": slug, "titolo": "Casa", "citta": "Roma", "prezzo_notte_cents": 10000,
                    "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                    "capacita": 2, "politica_cancellazione": politica}
        annuncio.update(altro)
        self.g("POST", "/api/host/pubblica", annuncio, {"X-Host-Token": self.tok})
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": _fra(0), "a": _fra(60), "unita_totali": 1,
                "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})

    def prenota(self, slug, giorni_all_arrivo):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": _fra(giorni_all_arrivo),
                       "check_out": _fra(giorni_all_arrivo + 2), "party": 2})
        _deve(s == 200, s, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@banco.it"})
        _deve(s == 201, s, b)
        return b

    def evento(self, tipo, oggetto, evt_id=None):
        corpo = {"type": tipo, "data": {"object": oggetto}}
        if evt_id:
            corpo["id"] = evt_id
        payload = json.dumps(corpo)
        from fase87_stripe_webhook import firma_di_test
        return self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": firma_di_test(payload, self.WH,
                                                                  int(time.time()))})

    def paga(self, rif, pi):
        # Stripe manda SEMPRE il numero vero della pagina, anche senza `payment_intent`: con
        # `pi=""` qui nasceva «cs_» da solo, che dal gruppo H (_e_una_pagina) non e' una pagina
        return self.evento("checkout.session.completed",
                           {"id": "cs_" + (pi or "nopi_" + rif), "payment_intent": pi,
                            "metadata": {"riferimento": rif}})

    def contestazione(self, pi, dp="dp_banco1", importo=20000):
        return self.evento("charge.dispute.created",
                           {"id": dp, "object": "dispute", "payment_intent": pi,
                            "charge": "ch_banco", "amount": importo, "currency": "eur",
                            "reason": "fraudulent", "status": "needs_response"},
                           evt_id="evt_" + dp)

    def incassi(self, rif):
        return [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "incasso"]

    def ascolta(self):
        """Raccoglie TUTTO cio' che il server scrive nel registro, senza pretendere niente:
        cosi' la prova guarda prima i soldi e poi l'allarme, e il rosso dice il motivo vero
        (con `assertLogs` un allarme mancante nasconderebbe il bonifico sbagliato)."""
        import contextlib
        import logging

        @contextlib.contextmanager
        def _ascolto():
            righe = []

            class _Orecchio(logging.Handler):
                def emit(self, rec):
                    # anche la traccia: «c'e' LA COSA, del tipo giusto?», non «non e' nulla»
                    tipo = (rec.exc_info[0].__name__ if isinstance(rec.exc_info, tuple)
                            and rec.exc_info[0] is not None else "-")
                    righe.append("%s:%s |exc_info:%s" % (rec.levelname, rec.getMessage(), tipo))
            orecchio = _Orecchio(level=logging.DEBUG)
            lg = logging.getLogger("core_auto.server")
            prima = lg.level
            lg.addHandler(orecchio)
            lg.setLevel(logging.DEBUG)
            try:
                yield righe
            finally:
                lg.removeHandler(orecchio)
                lg.setLevel(prima)
        return _ascolto()

    @staticmethod
    def errori_con(righe, *parole):
        return [r for r in righe if r.startswith("ERROR:") and all(p in r for p in parole)]

    @staticmethod
    def avvisi_con(righe, *parole):
        return [r for r in righe if r.startswith("WARNING:") and all(p in r for p in parole)]


class TestIlNumeroDellaPaginaStripeSiSalvaQuandoNasce(_BancoDeiSoldiDelServer):
    """PIANO DEI 2 MINUTI, pezzo 1 (11/11): a blocco scaduto lo spazzino deve chiudere la pagina
    di Stripe PRIMA di liberare la stanza, e per chiuderla serve il suo numero. Prima arrivava
    solo col webhook (`salva_stripe_session`), cioe' a pagamento gia' fatto: quando non serve."""

    def test_la_prenotazione_salva_il_numero_della_sua_pagina(self):
        self.pubblica("casa-cs")
        b = self.prenota("casa-cs", 10)
        rec = self.sis.pagamenti_pendenti.info(b["riferimento"])
        self.assertIsNotNone(rec, "PREMESSA: il pagamento in attesa c'e'")
        self.assertEqual(json.loads(rec["corpo_json"] or "{}").get("stripe_cs"), "cs_1",
                         "il numero della pagina Stripe (cs_1, dal finto Stripe) deve stare nel "
                         "pagamento in attesa dal momento della prenotazione")


class TestLaStanzaSiLiberaSoloAPaginaChiusa(_BancoDeiSoldiDelServer):
    """PIANO DEI 2 MINUTI, pezzo 3 (11/11): a blocco scaduto lo spazzino chiude la pagina di
    Stripe PRIMA di liberare la stanza. Chiusa -> si libera; gia' pagata -> NON si libera (arriva
    il webhook); Stripe muto -> si tiene e si riprova, finche' la pagina non puo' piu' essere
    viva (una sessione Stripe dura al massimo un giorno)."""

    def setUp(self):
        super().setUp()
        self.pubblica("casa-2m")
        self.rif = self.prenota("casa-2m", 10)["riferimento"]
        self.chiusure = []
        self.risposta = {"id": "cs_1", "status": "expired"}
        self.riletta = {"id": "cs_1", "status": "complete"}     # dopo un rifiuto certo
        self.stato_pi = "succeeded"      # F1: il pagamento dietro una pagina completa

        def fetch(url, body, headers):
            if not body and "/payment_intents/" in url:
                if isinstance(self.stato_pi, BaseException):
                    raise self.stato_pi
                return {"id": url.rsplit("/", 1)[-1], "status": self.stato_pi}
            if url.endswith("/cs_1/expire"):
                # lo stato del pagamento in attesa NEL MOMENTO in cui si chiude la pagina
                self.chiusure.append(self.sis.pagamenti_pendenti.info(self.rif)["stato"])
                if isinstance(self.risposta, BaseException):
                    raise self.risposta
                return self.risposta
            if not body and url.endswith("/cs_1"):
                return self.riletta
            return {"url": "https://checkout.stripe.test/cs", "id": "cs_1"}
        self.sis.stripe._fetch = fetch

    class _Rifiuto400(Exception):
        """Il rifiuto certo di Stripe a chiudere una pagina che non e' piu' aperta."""
        code = 400

    def _spazza(self, dopo_secondi):
        from fase83_server import sweep_hold_una_passata
        with mock.patch("time.time", return_value=time.time() + dopo_secondi):
            sweep_hold_una_passata(self.sis, self.r)

    def _stato(self):
        return self.sis.pagamenti_pendenti.info(self.rif)["stato"]

    def _stanza_libera(self, giorni=10):
        s, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa-2m",
                                                       "check_in": _fra(giorni),
                                                       "check_out": _fra(giorni + 2),
                                                       "party": 2})
        if s != 200:
            return False
        s, _b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                       "email": "altro@banco.it"})
        return s == 201

    def test_la_pagina_si_chiude_prima_poi_la_stanza_si_libera(self):
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, ["in_attesa"],
                         "la pagina si chiude PRIMA, quando la stanza e' ancora tenuta")
        self.assertEqual(self._stato(), "scaduto")
        self.assertTrue(self._stanza_libera(), "a pagina chiusa la stanza torna in vendita")

    def test_se_l_ospite_ha_gia_pagato_la_stanza_non_si_libera(self):
        class _Rifiuto400(Exception):
            code = 400
        self.risposta = _Rifiuto400("Only Checkout Sessions with a status in [open] can be expired")
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, ["in_attesa"])
        self.assertEqual(self._stato(), "in_attesa", "ha pagato: il blocco non si scade")
        self.assertFalse(self._stanza_libera(), "la stanza di chi ha pagato non si rivende")

    def test_stripe_muto_la_stanza_resta_tenuta_e_si_riprova(self):
        self.risposta = TimeoutError("Stripe non risponde")
        self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "in_attesa")
        self.assertFalse(self._stanza_libera(), "nel dubbio la stanza resta tenuta")
        self.risposta = {"id": "cs_1", "status": "expired"}
        self._spazza(1800 + 120)
        self.assertEqual(self.chiusure, ["in_attesa", "in_attesa"])
        self.assertEqual(self._stato(), "scaduto")
        self.assertTrue(self._stanza_libera())

    def test_dopo_un_giorno_senza_risposta_la_pagina_non_puo_essere_viva(self):
        self.risposta = TimeoutError("Stripe non risponde")
        with self.assertLogs("core_auto.server", level="ERROR") as log:
            self._spazza(1800 + 86400 + 60)
        self.assertTrue(any("pagina_non_chiusa" in r.getMessage() for r in log.records),
                        log.output)
        self.assertEqual(self._stato(), "scaduto")

    def _completa(self, stato_pi):
        """Stripe rifiuta di chiudere (la pagina e' gia' completa) e dietro c'e' un pagamento."""
        self.risposta = self._Rifiuto400("Only Checkout Sessions with a status in [open] can "
                                         "be expired")
        self.riletta = {"id": "cs_1", "status": "complete", "payment_intent": "pi_1"}
        self.stato_pi = stato_pi

    def test_gia_pagata_resta_tenuta_e_dopo_un_giorno_grida_senza_liberare(self):
        """Prova mancante 1 (pr-test-analyzer) e rilievo D (11/11): 'complete' si guarda PRIMA
        del confine del giorno, quindi la stanza di chi ha pagato non si rivende MAI; ma se il
        webhook non arriva in un giorno qualcosa e' rotto: ERROR. Prima di un giorno tace."""
        self._completa("succeeded")
        with self.ascolta() as righe:
            self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "in_attesa", "ha pagato: il blocco non si scade")
        self.assertEqual(self.errori_con(righe, "SPAZZINO"), [], "prima di un giorno tace")
        self.assertTrue(self.avvisi_con(righe, "pagina_gia_pagata"), righe)
        with self.ascolta() as righe:
            self._spazza(1800 + 86400 + 60)
        self.assertEqual(self._stato(), "in_attesa", "ha pagato: il blocco non si scade mai")
        self.assertTrue(self.errori_con(righe, "pagina_gia_pagata", "un_giorno_senza_conferma"),
                        righe)
        self.assertFalse(self._stanza_libera())

    def test_F1_completa_ma_il_pagamento_differito_e_fallito_la_stanza_si_libera(self):
        """F1 (11/11, 5 revisori su 6): con un metodo differito (Pix, acceso sul conto) la
        pagina diventa 'complete' e il pagamento puo' FALLIRE dopo (un Pix scaduto non si paga
        piu', docs.stripe.com/payments/pix). La pagina resta 'complete' per sempre: tenere la
        stanza per 'complete' la bloccava per sempre; prima del pezzo 3 si liberava."""
        for giorni, stato in ((20, "requires_payment_method"), (30, "canceled")):
            with self.subTest(stato=stato):
                self._completa(stato)
                rif = self.prenota("casa-2m", giorni)["riferimento"]
                self.rif = rif
                with self.ascolta() as righe:
                    self._spazza(1800 + 60)
                self.assertEqual(self._stato(), "scaduto", "pagamento fallito: la stanza si libera")
                self.assertTrue(self.avvisi_con(righe, "pagamento_fallito"), righe)

    def test_F1_completa_e_soldi_presi_bloccati_o_in_arrivo_resta_tenuta(self):
        # una prenotazione per stato (nota di Proton, 11/11): su un blocco gia' scaduto dal
        # sotto-caso prima i rossi dopo verrebbero a cascata e non direbbero niente da soli
        primo = self.rif
        for giorni, stato in ((20, "succeeded"), (30, "requires_capture"), (40, "processing"),
                              (50, "requires_action")):
            with self.subTest(stato=stato):
                self._completa(stato)
                self.rif = self.prenota("casa-2m", giorni)["riferimento"]
                self._spazza(1800 + 60)
                self.assertEqual(self._stato(), "in_attesa", stato)
        self.assertEqual(self.sis.pagamenti_pendenti.info(primo)["stato"], "in_attesa",
                         "il blocco del setUp, guardato in ogni sotto-caso, resta tenuto")
        # NON LO SO su una prenotazione SUA (Proton, compito 4, 11/11): sul blocco del setUp un
        # sotto-caso sbagliato prima lo libererebbe, e questo rosso verrebbe a cascata
        self.rif = self.prenota("casa-2m", 15)["riferimento"]
        self._completa(TimeoutError("Stripe non risponde"))      # NON LO SO: si tiene
        self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "in_attesa")
        # lo stesso controllo diretto di prima, sulle date di QUESTA prenotazione (i revisori,
        # 11/11: `!= 201` passava anche con un 503 o un preventivo rifiutato per altro)
        self.assertFalse(self._stanza_libera(15), "nel dubbio la stanza resta tenuta")
        # D18: la stessa misura, su date libere, dice «libera» (sa rispondere anche si')
        self.assertTrue(self._stanza_libera(25), "PREMESSA: su date libere la misura dice libera")

    def test_F5_un_gateway_senza_chiusura_della_pagina_fa_come_prima(self):
        """F5 (11/11): un gateway che non sa chiudere la pagina non deve tenere la stanza per
        sempre (eccezione a ogni giro, senza tetto ne' ERROR): si fa come prima del pezzo 3."""
        vero = self.sis.stripe

        class _SenzaChiusura:
            def __getattr__(self, nome):
                if nome == "chiudi_sessione":
                    raise AttributeError(nome)
                return getattr(vero, nome)
        self.sis.stripe = _SenzaChiusura()
        self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "scaduto")
        self.assertTrue(self._stanza_libera())

    def test_il_confine_del_giorno(self):
        """Prova mancante 3: Stripe muto, la pagina si da' per morta solo DOPO un giorno intero
        dalla fine del blocco (una sessione di Checkout vive al massimo un giorno)."""
        from fase83_server import _pagina_stripe_chiusa
        rec = dict(self.sis.pagamenti_pendenti.info(self.rif))
        self.risposta = TimeoutError("Stripe non risponde")
        scadenza = int(rec["scadenza_ts"])
        with mock.patch("time.time", return_value=scadenza + 86400):
            self.assertFalse(_pagina_stripe_chiusa(self.sis, rec), "al confine si tiene")
        with mock.patch("time.time", return_value=scadenza + 86401):
            self.assertTrue(_pagina_stripe_chiusa(self.sis, rec), "un secondo dopo si libera")
        self.assertEqual(len(self.chiusure), 2, "PREMESSA: Stripe chiamato tutte e due le volte")

    def test_un_blocco_gia_scaduto_da_finire_non_richiama_stripe(self):
        """Prova mancante 4: uno spazzino morto DOPO il CAS (V-e) lascia un blocco 'scaduto' da
        finire. La sua pagina e' gia' stata chiusa prima del CAS: il giro dopo finisce i passi
        senza richiamare Stripe; con Stripe muto, richiamarlo terrebbe la stanza per un giorno."""
        _deve(self.sis.pagamenti_pendenti.scadi(self.rif),
              "PREMESSA: lo spazzino di prima e' morto dopo il CAS")
        self.risposta = TimeoutError("Stripe non risponde")
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, [], "la pagina di un blocco gia' scaduto non si richiude")
        self.assertEqual(self.sis.pagamenti_pendenti.scaduti_da_finire(), [],
                         "i passi del blocco scaduto si finiscono")
        self.assertTrue(self._stanza_libera())

    def test_senza_stripe_nel_sistema_si_libera_come_prima(self):
        """Prova mancante 5: un sistema senza Stripe (sviluppo, prove) non ha pagine da chiudere."""
        self.sis.stripe = None
        self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "scaduto")
        self.assertTrue(self._stanza_libera())

    def test_stripe_dice_aperta_la_stanza_resta_tenuta(self):
        """Prova mancante 6a: qualunque stato che non sia 'expired' o 'complete' = NON LO SO."""
        self.risposta = {"id": "cs_1", "status": "open"}
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, ["in_attesa"], "PREMESSA: Stripe e' stato chiamato")
        self.assertEqual(self._stato(), "in_attesa")
        self.assertFalse(self._stanza_libera())

    def test_rifiuto_certo_poi_riletta_chiusa_si_libera(self):
        """Prova mancante 6b: Stripe rifiuta di chiudere (gia' scaduta da sola) e la rilettura
        dice 'expired': la pagina e' chiusa, la stanza torna in vendita."""
        self.risposta = self._Rifiuto400("Only Checkout Sessions with a status in [open] can "
                                         "be expired")
        self.riletta = {"id": "cs_1", "status": "expired"}
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, ["in_attesa"])
        self.assertEqual(self._stato(), "scaduto")
        self.assertTrue(self._stanza_libera())

    def test_numero_vuoto_o_corpo_illeggibile_come_prima_senza_chiamare_stripe(self):
        """Prove mancanti 1 e 6 (pr-test-analyzer, 11/11): numero '' (gateway che da' solo
        l'indirizzo), corpo che non si legge o che non e' un oggetto: niente pagina da chiudere
        -> Stripe non si chiama. Numero vuoto: come prima del pezzo 3, la stanza si libera.
        Corpo rotto (I9, decisione A, 12/11): la stanza si TIENE fino a che la pagina non puo'
        piu' essere viva (la regola intera sta in `test_F7_il_corpo_illeggibile_si_dice...`)."""
        import sqlite3
        for i, testo in enumerate(('{"stripe_cs": ""}', "{non json", "[1]")):
            with self.subTest(corpo=testo):
                if i:
                    self.rif = self.prenota("casa-2m", 10 + 10 * i)["riferimento"]
                con = sqlite3.connect(os.path.join(self.dir, "p.db"))
                with con:
                    con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                                (testo, self.rif))
                con.close()
                del self.chiusure[:]
                self._spazza(1800 + 60)
                self.assertEqual((self.chiusure, self._stato()),
                                 ([], "scaduto" if i == 0 else "in_attesa"))

    def test_senza_numero_della_pagina_si_fa_come_prima(self):
        import sqlite3
        corpo = json.loads(self.sis.pagamenti_pendenti.info(self.rif)["corpo_json"])
        self.assertEqual(corpo.get("stripe_cs"), "cs_1", "PREMESSA (prova mancante 8): il "
                         "numero c'era, e la prova lo toglie davvero")
        corpo.pop("stripe_cs")
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), self.rif))
        con.close()
        self._spazza(1800 + 60)
        self.assertEqual(self.chiusure, [], "senza numero non si chiama Stripe")
        self.assertEqual(self._stato(), "scaduto")

    def test_F7_il_corpo_illeggibile_si_dice_nel_registro(self):
        """F7 (11/11, python-reviewer e pr-test-analyzer): un corpo che non si legge, o che non
        e' un oggetto, NON in silenzio: e' un dato rotto dentro un pagamento in attesa (regola
        ferrea 9). Un numero vuoto invece e' normale (gateway che da' solo l'indirizzo) e tace
        (regola ferrea 10). I9 (decisione A, 12/11, revisore Stripe R2): la stanza di chi forse
        sta pagando NON si libera piu' subito -- non si sa quale pagina chiudere -- si tiene e
        si riprova; dopo un giorno la pagina non puo' piu' essere viva: si libera, con ERROR."""
        import sqlite3
        for i, (testo, rotto) in enumerate((("{non json", True), ("[1]", True),
                                            ('{"stripe_cs": ""}', False))):
            with self.subTest(corpo=testo):
                if i:
                    self.rif = self.prenota("casa-2m", 10 + 10 * i)["riferimento"]
                con = sqlite3.connect(os.path.join(self.dir, "p.db"))
                with con:
                    con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                                (testo, self.rif))
                con.close()
                with self.ascolta() as righe:
                    self._spazza(1800 + 60)
                if not rotto:
                    self.assertEqual(self._stato(), "scaduto")
                    self.assertEqual(self.avvisi_con(righe, "corpo_illeggibile")
                                     + self.errori_con(righe, "corpo_illeggibile"), [], righe)
                    continue
                self.assertEqual(self._stato(), "in_attesa", "stanza liberata su un corpo rotto")
                # F3c di PROTON (12/11): «corpo_illeggibile» da solo lo dice anche l'ERROR del
                # CREDITO dopo la liberazione: si pretende la riga dello SPAZZINO
                self.assertTrue(self.avvisi_con(righe, "SPAZZINO", "corpo_illeggibile"), righe)
                self.assertEqual(self.errori_con(righe, "corpo_illeggibile"), [], righe)
                with self.ascolta() as righe:
                    self._spazza(1800 + 86400 + 600)
                self.assertEqual(self._stato(), "scaduto", "dopo un giorno la stanza si libera")
                self.assertTrue(self.errori_con(righe, "SPAZZINO", "corpo_illeggibile"), righe)

    def test_prova7_un_esito_che_non_e_ok_non_libera_mai(self):
        """Prova mancante 7 (pr-test-analyzer, 11/11): 'expired' o 'complete' valgono SOLO con
        ok=True. Con ok=False lo stato non e' una risposta di Stripe: NON LO SO, la stanza resta
        tenuta -- anche se il pagamento dietro sembra fallito."""
        from fase83_server import _pagina_stripe_chiusa

        class _Finto:
            def __init__(self, esito):
                self.esito = esito

            def chiudi_sessione(self, cs):
                return self.esito

            def pagamento_della_sessione(self, cs):
                return {"ok": True, "stato": "requires_payment_method"}
        rec = dict(self.sis.pagamenti_pendenti.info(self.rif))
        for stato in ("expired", "complete"):
            with self.subTest(stato=stato):
                self.sis.stripe = _Finto({"ok": False, "stato": stato, "motivo": "x"})
                with mock.patch("time.time", return_value=int(rec["scadenza_ts"]) + 60):
                    self.assertFalse(_pagina_stripe_chiusa(self.sis, rec))

    def test_F10_un_giro_lento_rinvia_il_resto_al_giro_dopo(self):
        """F10 = rilievo E (11/11, skill differential-review): lo spazzino chiama Stripe una pagina
        alla volta e ogni chiamata puo' aspettare fino al suo timeout. Con Stripe lento un giro
        lunghissimo ferma anche le penali e le stanze fantasma, che stanno nello stesso giro. Un
        tetto di tempo per giro: chi non ci sta resta tenuto e passa al giro dopo (grida
        «giro_lungo» solo quando rinvia: a Stripe veloce tace)."""
        rifs = [self.rif] + [self.prenota("casa-2m", g)["riferimento"] for g in (20, 30)]
        orologio = [1000.0]
        vero = self.sis.stripe._fetch

        def lento(url, body, headers):
            if url.endswith("/expire"):
                orologio[0] += 40              # Stripe lento: 40 secondi per pagina
            return vero(url, body, headers)
        self.sis.stripe._fetch = lento
        with mock.patch("time.monotonic", side_effect=lambda: orologio[0]):
            with self.ascolta() as righe:
                self._spazza(1800 + 60)
            stati = [self.sis.pagamenti_pendenti.info(r)["stato"] for r in rifs]
            self.assertEqual(sorted(stati), ["in_attesa", "scaduto", "scaduto"], stati)
            self.assertTrue(self.avvisi_con(righe, "giro_lungo"), righe)
            with self.ascolta() as righe:
                self._spazza(1800 + 120)
        self.assertEqual([self.sis.pagamenti_pendenti.info(r)["stato"] for r in rifs],
                         ["scaduto"] * 3, "il blocco rinviato si libera al giro dopo")
        self.assertEqual(self.avvisi_con(righe, "giro_lungo"), [], "a giro corto tace")

    def test_F11_una_richiesta_scaduta_si_libera_senza_chiudere_pagine(self):
        """F11 (11/11, skill differential-review): la pagina creata alla RICHIESTA non e' mai data
        all'ospite (paga con quella nuova, dopo l'approvazione). Se l'host non risponde in 24 ore
        la stanza si libera come prima del pezzo 3: con Stripe giu' non si tiene un giorno in
        piu' per chiudere una pagina che nessuno ha."""
        self.pubblica("casa-rich", modalita_prenotazione="su_richiesta")
        b = self.prenota("casa-rich", 15)
        _deve(b.get("stato") == "in_attesa_host", "PREMESSA: e' una richiesta", b)
        rif = b["riferimento"]
        self.risposta = TimeoutError("Stripe non risponde")
        self._spazza(86400 + 60)
        self.assertEqual(self.sis.pagamenti_pendenti.info(rif)["stato"], "scaduto")

    def test_F14_doppio_clic_mentre_la_pagina_si_chiude(self):
        """F14 (11/11, code-reviewer), CHIUSO CON LA MISURA: fra la chiusura della pagina e il
        CAS c'e' un istante in cui un doppio clic riceve ancora la pagina salvata. Ma e' la
        pagina GIA' CHIUSA (non si puo' pagare) e la stanza resta tenuta fino al CAS: nessun
        soldo e nessuna doppia prenotazione possibili. Finito il giro lo stesso clic non la
        riceve piu'."""
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": "casa-2m", "check_in": _fra(40), "check_out": _fra(42),
                       "party": 2})
        _deve(s == 200, s, q)
        clic = {"quote_token": q["quote_token"], "email": "cli@banco.it"}
        s, b = self.g("POST", "/api/concierge/book", clic)
        _deve(s == 201 and b.get("payment_url"), "PREMESSA: prenotazione con pagina", s, b)
        # il blocco del setUp esce di scena: nel giro l'unica pagina da chiudere e' questa
        _deve(self.sis.pagamenti_pendenti.scadi(self.rif), "PREMESSA: blocco del setUp tolto")
        self.rif = b["riferimento"]
        vero = self.sis.stripe._fetch
        nel_mezzo = []

        def fetch(url, body, headers):
            r = vero(url, body, headers)
            if url.endswith("/expire") and not nel_mezzo:
                nel_mezzo.append((self._stato(), self.g("POST", "/api/concierge/book", clic)))
            return r
        self.sis.stripe._fetch = fetch
        self._spazza(1800 + 60)
        stato_allora, (s1, b1) = nel_mezzo[0]
        self.assertEqual(stato_allora, "in_attesa", "PREMESSA: il clic e' prima del CAS")
        self.assertEqual((s1, b1.get("payment_url")), (201, b["payment_url"]),
                         "nell'istante del giro il clic riceve la pagina salvata (gia' chiusa)")
        self.assertEqual(self._stato(), "scaduto")
        # Proton, compito 4 (11/11): la pagina data nell'istante e' QUELLA che lo spazzino ha
        # chiuso. Il pagamento su una pagina chiusa lo rifiuta Stripe; quello a pagina ancora
        # aperta per un attimo lo raccoglie il ramo 'complete' (stanza tenuta, arriva il webhook)
        self.assertEqual(self.chiusure, ["in_attesa"], "chiusa UNA pagina, a stanza ancora tenuta")
        self.assertEqual(json.loads(self.sis.pagamenti_pendenti.info(self.rif)["corpo_json"])
                         .get("stripe_cs"), "cs_1",
                         "la pagina salvata col blocco del clic e' quella che si e' chiusa")
        s2, b2 = self.g("POST", "/api/concierge/book", clic)
        # e non «non la stessa pagina», che passa anche con un 503 senza pagina
        self.assertEqual((s2, b2.get("errore"), b2.get("payment_url")),
                         (409, "preventivo_scaduto", None),
                         "a giro finito il clic dice che il tempo e' scaduto e non da' pagine")

    # ---- GRUPPO H (11/11): i sopravvissuti di Cosmic Ray su `_pagina_stripe_chiusa` e sullo
    # spazzino (039497e, analisi di Proton col metodo mutation-testing). Nessuno e' equivalente
    # (B6): ognuno ha l'ingresso che lo distingue, e qui c'e' la prova con quell'ingresso.

    @staticmethod
    def _da_json(x):
        """Come arriva in produzione: fase85 legge la risposta di Stripe da JSON, e le stringhe
        lette NON sono gli stessi oggetti del codice (`is` fallisce, `==` no; misurato da Proton
        l'11/11). Uno Stripe finto che torna dizionari scritti a mano lascia passare `is`."""
        return json.loads(json.dumps(x))

    def test_S24_S27_gli_stati_letti_da_json_si_riconoscono(self):
        """S24 (`stato is "expired"`) e S27 (`is "complete"`): in produzione nessuna pagina si
        darebbe piu' per chiusa, e dopo un giorno si libererebbe la stanza di CHI HA PAGATO.
        (Ruff F632 nella CI blocca gia' `is` con una stringa: la prova resta, B6.)"""
        self.risposta = self._da_json({"id": "cs_1", "status": "expired"})
        self._spazza(1800 + 60)
        self.assertEqual(self._stato(), "scaduto", "'expired' arrivato da JSON: pagina chiusa")
        self.rif = self.prenota("casa-2m", 20)["riferimento"]
        self._completa("succeeded")
        self.riletta = self._da_json(self.riletta)
        with self.ascolta() as righe:
            self._spazza(1800 + 86400 + 60)
        self.assertEqual(self._stato(), "in_attesa",
                         "'complete' arrivato da JSON: ha pagato, la stanza non si libera MAI")
        self.assertTrue(self.errori_con(righe, "pagina_gia_pagata"), righe)
        # S42 (Mutatest, `return False` -> `return None` nel ramo 'complete'): il contratto
        # scritto e' `-> bool`, e chi chiama lo vede; per il solo chiamante di oggi sarebbe
        # uguale, ma B6 non ammette «uguale per chi c'e' adesso»
        from fase83_server import _pagina_stripe_chiusa
        rec = dict(self.sis.pagamenti_pendenti.info(self.rif))
        self.assertIs(_pagina_stripe_chiusa(self.sis, rec), False)

    def test_S25_S26_S28_S30_ne_chiusa_ne_pagata_dopo_un_giorno_si_libera(self):
        """'open' (vero) e uno stato sconosciuto con ok=True non sono 'complete': dopo un giorno
        la pagina non puo' piu' essere viva e la stanza si libera, con l'ERROR che dice lo stato
        (S30: senza motivo il registro scrive lo stato, non «-»). `ok or ...` (S25), `>=`
        (S26: "open" e' maggiore di "complete") e `<=` (S28: "canceled" e' minore) li
        prenderebbero per pagati e terrebbero la stanza per sempre. Stato sconosciuto con
        ok=True = NON LO SO: e' il comportamento di oggi, qui fissato (D12, 11/11)."""
        for i, stato in enumerate(("open", "canceled")):
            with self.subTest(stato=stato):
                if i:
                    self.rif = self.prenota("casa-2m", 10 + 10 * i)["riferimento"]
                self.risposta = self._da_json({"id": "cs_1", "status": stato})
                with self.ascolta() as righe:
                    self._spazza(1800 + 86400 + 60)
                self.assertEqual(self._stato(), "scaduto", stato)
                self.assertTrue(self.errori_con(righe, "pagina_non_chiusa", stato), righe)

    def test_S29_il_registro_dice_perche_stripe_non_ha_risposto(self):
        """S29 (`motivo and stato or "-"`): col NON LO SO il motivo c'e' e lo stato e' vuoto; il
        registro deve dire il motivo (regola ferrea 9), non «-», prima e dopo il giorno."""
        self.risposta = TimeoutError("Stripe non risponde")
        with self.ascolta() as righe:
            self._spazza(1800 + 60)
        self.assertTrue(self.avvisi_con(righe, "pagina_non_chiusa", "Stripe non risponde"), righe)
        with self.ascolta() as righe:
            self._spazza(1800 + 86400 + 60)
        self.assertTrue(self.errori_con(righe, "pagina_non_chiusa", "Stripe non risponde"), righe)

    def test_S31_S32_senza_scadenza_salvata_il_giorno_si_conta_da_zero(self):
        """S31/S32 (`scadenza_ts or 0` -> `or -1` / `or 1`): un blocco senza scadenza salvata
        conta dall'istante zero. Stripe muto: al confine del giorno si tiene, un secondo dopo si
        libera; i mutanti spostano il confine di un secondo. Un orologio azzerato e' uno stato
        reale (D19)."""
        from fase83_server import _pagina_stripe_chiusa
        rec = dict(self.sis.pagamenti_pendenti.info(self.rif))
        rec.pop("scadenza_ts", None)
        self.risposta = TimeoutError("Stripe non risponde")
        # assertIs e non assertFalse: S43 (Mutatest, l'ultimo `return False` -> `None`)
        with mock.patch("time.time", return_value=86400):
            self.assertIs(_pagina_stripe_chiusa(self.sis, rec), False, "al confine si tiene")
        with mock.patch("time.time", return_value=86401):
            self.assertIs(_pagina_stripe_chiusa(self.sis, rec), True, "un secondo dopo si libera")
        self.assertEqual(len(self.chiusure), 2, "PREMESSA: Stripe chiamato tutte e due le volte")

    def test_S33_un_blocco_muto_non_ferma_il_giro_per_gli_altri(self):
        """S33 (`continue` -> `break`): due blocchi scaduti, Stripe non risponde per il primo e
        chiude il secondo: il secondo si libera nello stesso giro. Le prove di massa hanno molti
        blocchi ma senza numero di pagina, e li' questo ramo non scattava mai."""
        secondo = self.prenota("casa-2m", 20)["riferimento"]
        risposte = [TimeoutError("Stripe non risponde"), {"id": "cs_1", "status": "expired"}]
        vero = self.sis.stripe._fetch

        def fetch(url, body, headers):
            if url.endswith("/cs_1/expire"):
                r = risposte.pop(0)
                if isinstance(r, BaseException):
                    raise r
                return r
            return vero(url, body, headers)
        self.sis.stripe._fetch = fetch
        self._spazza(1800 + 60)
        self.assertEqual(risposte, [], "Stripe deve essere chiamato per tutti e due i blocchi")
        stati = sorted(self.sis.pagamenti_pendenti.info(r)["stato"] for r in (self.rif, secondo))
        self.assertEqual(stati, ["in_attesa", "scaduto"], "il secondo si libera nello stesso giro")

    def test_PR320_al_confine_esatto_del_tetto_il_blocco_si_guarda_ancora(self):
        """Pezzo 6 (PR #320), sopravvissuto del giudice a fase83:14373 (`>` -> `>=`): il tetto
        del giro rinvia solo chi lo SUPERA. Tre blocchi, Stripe a 30 secondi per pagina: il
        terzo si guarda a 60 secondi esatti, cioe' al tetto e non oltre, e si chiude nello
        stesso giro (la prova F10 qui sopra salta da 40 a 80 e il confine non lo tocca)."""
        from fase83_server import _TETTO_GIRO_STRIPE_S
        _deve(_TETTO_GIRO_STRIPE_S == 60, "PREMESSA: tetto di 60 secondi", _TETTO_GIRO_STRIPE_S)
        rifs = [self.rif] + [self.prenota("casa-2m", g)["riferimento"] for g in (20, 30)]
        orologio = [1000.0]
        vero = self.sis.stripe._fetch

        def lento(url, body, headers):
            if url.endswith("/expire"):
                orologio[0] += 30
            return vero(url, body, headers)
        self.sis.stripe._fetch = lento
        with mock.patch("time.monotonic", side_effect=lambda: orologio[0]):
            with self.ascolta() as righe:
                self._spazza(1800 + 60)
        self.assertEqual(orologio[0], 1090.0, "PREMESSA: Stripe chiamato per tutti e tre")
        self.assertEqual([self.sis.pagamenti_pendenti.info(r)["stato"] for r in rifs],
                         ["scaduto"] * 3, "al tetto esatto nessuno e' rinviato")
        self.assertEqual(self.avvisi_con(righe, "giro_lungo"), [], "nessun rinvio, nessun grido")

    def test_PR320_la_pagina_gia_pagata_dice_nel_registro_cosa_ha_letto(self):
        """Pezzo 6 (PR #320), sopravvissuti del giudice a fase83:14333 (i due `or` -> `and`):
        la riga «pagina_gia_pagata» scrive lo STATO del pagamento dietro la pagina; senza
        stato, il MOTIVO per cui non si e' letto; senza niente, un trattino. Chi legge il
        registro deve sapere se l'ospite ha pagato o se Stripe non ha risposto."""
        self.risposta = self._Rifiuto400("Only Checkout Sessions with a status in [open] can "
                                         "be expired")
        self.riletta = {"id": "cs_1", "status": "complete", "payment_intent": "pi_1"}
        for pag, atteso in (({"ok": True, "stato": "processing"}, "(processing)"),
                            ({"ok": False, "stato": "", "motivo": "rete_giu"}, "(rete_giu)"),
                            # r1 (revisore, 15/11): il «non lo so» nella forma VERA di fase85,
                            # che porta sempre le chiavi, vuote
                            ({"ok": False, "stato": "", "motivo": ""}, "(-)"),
                            ({"ok": False}, "(-)")):
            with self.subTest(pag=pag):
                self.sis.stripe.pagamento_della_sessione = lambda cs, pag=pag: dict(pag)
                with self.ascolta() as righe:
                    self._spazza(1800 + 60)
                self.assertEqual(self._stato(), "in_attesa", "nel dubbio la stanza resta tenuta")
                trovate = self.avvisi_con(righe, "pagina_gia_pagata")
                self.assertEqual(len(trovate), 1, righe)
                self.assertIn(atteso, trovate[0])

    def test_PR321_col_corpo_rotto_al_secondo_esatto_del_giorno_la_stanza_resta(self):
        """Pezzo 7 (PR #321), sopravvissuto del giudice a fase83:14401 (`>` -> `>=`): col corpo
        rotto la stanza di chi e' 'in_attesa' si tiene finche' la pagina puo' essere viva. Al
        secondo esatto di scadenza + un giorno si tiene ancora (WARNING); un secondo dopo si
        libera (ERROR). La prova F7 qui sopra salta a 600 secondi oltre e il confine non lo
        tocca."""
        from fase83_server import _pagina_stripe_chiusa, _VITA_MASSIMA_PAGINA_STRIPE_S
        rec = dict(self.sis.pagamenti_pendenti.info(self.rif))
        _deve(rec.get("stato") == "in_attesa", "PREMESSA: blocco in attesa", rec)
        rec["corpo_json"] = "{rotto"
        confine = int(rec["scadenza_ts"]) + _VITA_MASSIMA_PAGINA_STRIPE_S
        for ora, liberata, livello in ((confine, False, "WARNING:"), (confine + 1, True, "ERROR:")):
            with self.subTest(ora=ora - confine):
                with mock.patch("time.time", return_value=ora), self.ascolta() as righe:
                    esito = _pagina_stripe_chiusa(self.sis, rec)
                self.assertIs(esito, liberata)
                self.assertEqual(len([r for r in righe if r.startswith(livello)
                                      and "SPAZZINO" in r and "corpo_illeggibile" in r]), 1,
                                 righe)
        self.assertEqual(self.chiusure, [], "senza numero di pagina Stripe non si chiama")


class TestLoSpazzinoChiudeLaPaginaCheLOspiteHaInMano(_BancoDeiSoldiDelServer):
    """PIANO DEI 2 MINUTI, pezzo 3, difetti A e B (11/11: trovati da silent-failure-hunter e
    pr-test-analyzer, verificati sul codice). Il numero salvato col blocco deve essere quello
    della pagina che l'ospite ha in mano: altrimenti lo spazzino chiude una pagina che nessuno
    usa e libera la stanza mentre quella vera resta pagabile.
    A) paga in struttura: la pagina dell'ANTICIPO prende il posto di quella del totale;
    B) doppio clic: al secondo clic l'ospite riceve la STESSA pagina, non una nuova."""

    SLUG = "casa-pagina-giusta"

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        super().setUp()
        self.pubblica(self.SLUG)
        self.nate = []           # le pagine create da Stripe, in ordine
        self.chiuse = []         # le pagine che lo spazzino ha chiuso
        self.stripe_giu = False  # F2: Stripe non crea pagine

        def fetch(url, body, headers):
            if url.endswith("/expire"):
                cs = url.rsplit("/", 2)[-2]
                self.chiuse.append(cs)
                return {"id": cs, "status": "expired"}
            if not body:
                return {"id": url.rsplit("/", 1)[-1], "status": "open"}
            if self.stripe_giu:
                return {}
            tipo = "anticipo" if b"anticipo_paga_struttura" in body else "totale"
            cs = "cs_%s_%d" % (tipo, len(self.nate) + 1)
            self.nate.append(cs)
            return {"url": "https://checkout.stripe.test/" + cs, "id": cs}
        self.sis.stripe._fetch = fetch

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        super().tearDown()

    def _preventivo(self):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(10), "check_out": _fra(13),
                       "party": 2})
        _deve(s == 200, s, q)
        return q

    def _book(self, q, **altro):
        s, b = self.g("POST", "/api/concierge/book",
                      dict({"quote_token": q["quote_token"], "email": "cli@banco.it"}, **altro))
        _deve(s == 201 and b.get("payment_url"), "PREMESSA: prenotazione con pagina", s, b)
        return b

    def _spazza(self):
        from fase83_server import sweep_hold_una_passata
        with mock.patch("time.time", return_value=time.time() + 1800 + 60):
            sweep_hold_una_passata(self.sis, self.r)

    @staticmethod
    def _pagine(*risposte):
        return sorted({r["payment_url"].rsplit("/", 1)[-1] for r in risposte})

    def test_S19_S22_doppio_clic_su_un_blocco_senza_pagina_salvata(self):
        """GRUPPO H (11/11), sopravvissuti S19-S22 di Cosmic Ray. Un blocco di PRIMA del difetto B
        non ha la pagina salvata (chiave assente o vuota). Al doppio clic di una prenotazione
        online l'ospite riceve la pagina che fase59 ha appena fatto -- mai un indirizzo vuoto
        (S19, `or` al posto di `and`) -- e non nasce una pagina dell'anticipo, che e' solo del
        paga in struttura (S20-S22: `is not`, `>=` e `<=` su un `modo_pagamento` che online
        manca: 503, o un TypeError)."""
        import sqlite3
        for i, pagina in enumerate((None, "")):
            with self.subTest(pagina_salvata=pagina):
                s, q = self.g("POST", "/api/concierge/quote",
                              {"alloggio_id": self.SLUG, "check_in": _fra(20 + 5 * i),
                               "check_out": _fra(22 + 5 * i), "party": 2})
                _deve(s == 200, s, q)
                b1 = self._book(q)
                corpo = json.loads(self.sis.pagamenti_pendenti.info(b1["riferimento"])
                                   ["corpo_json"])
                _deve(corpo.get("payment_url") and not corpo.get("modo_pagamento"),
                      "PREMESSA: blocco online con la pagina salvata", corpo)
                if pagina is None:
                    corpo.pop("payment_url")
                else:
                    corpo["payment_url"] = pagina
                con = sqlite3.connect(os.path.join(self.dir, "p.db"))
                with con:
                    con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                                (json.dumps(corpo), b1["riferimento"]))
                con.close()
                del self.nate[:]
                s2, b2 = self.g("POST", "/api/concierge/book",
                                {"quote_token": q["quote_token"], "email": "cli@banco.it"})
                # 24/11 (soldi, gruppo 1): senza la pagina salvata il doppio clic NON da' piu' la
                # pagina appena rifatta da fase59: sarebbe la SECONDA pagabile, con la prima ancora
                # aperta nella scheda dell'ospite. I blocchi di prima dell'11/11 non esistono piu'
                # (un hold online dura minuti): qui si arriva solo con un corpo rotto. Restano i
                # controlli di S19-S22: mai un indirizzo vuoto, mai una pagina dell'anticipo online.
                self.assertEqual((503, "pagamento_non_disponibile"), (s2, b2.get("errore")), b2)
                self.assertNotIn("payment_url", b2,
                                 "nessun indirizzo all'ospite, vuoto o nuovo: %r" % (b2,))
                self.assertEqual([p for p in self.nate if p.startswith("cs_anticipo")], [],
                                 "online non nasce una pagina dell'anticipo")

    def test_A_paga_in_struttura_si_chiude_la_pagina_dell_anticipo(self):
        b = self._book(self._preventivo(), modo_pagamento="in_struttura")
        _deve(b.get("modo_pagamento") == "in_struttura", "PREMESSA: in struttura", b)
        _deve(self._pagine(b)[0].startswith("cs_anticipo"),
              "PREMESSA: l'ospite ha la pagina dell'anticipo", self.nate, b)
        # gruppo A (1/12): il TOTALE, che l'ospite non ha, e' gia' chiuso al clic; da qui lo spazzino
        totale = [p for p in self.nate if p.startswith("cs_totale")]
        _deve(self.chiuse == totale, "PREMESSA: chiuso al clic solo il totale", self.chiuse)
        del self.chiuse[:]
        self._spazza()
        self.assertEqual(self.chiuse, self._pagine(b),
                         "lo spazzino deve chiudere la pagina dell'ANTICIPO, l'unica che l'ospite "
                         "puo' pagare (pagine nate: %s)" % self.nate)

    def test_B_doppio_clic_ogni_pagina_data_all_ospite_si_chiude(self):
        q = self._preventivo()
        b1 = self._book(q)
        nate_al_primo = list(self.nate)
        b2 = self._book(q)
        _deve(b2.get("idempotente") and b2["riferimento"] == b1["riferimento"],
              "PREMESSA: il secondo clic e' un doppio clic", b1, b2)
        # g10 (30/11): il doppio clic non chiede pagine a Stripe (prima: fase59 la rifaceva e g7 la
        # chiudeva subito); da qui si giudica lo spazzino da solo
        self.assertEqual((nate_al_primo, []), (self.nate, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic che non le usa")
        self._spazza()
        self.assertEqual(self.chiuse, self._pagine(b1, b2),
                         "ogni pagina data all'ospite (una scheda per clic) deve chiudersi prima "
                         "che la stanza si liberi (pagine nate: %s)" % self.nate)

    def test_B_doppio_clic_in_struttura_ogni_pagina_data_all_ospite_si_chiude(self):
        q = self._preventivo()
        b1 = self._book(q, modo_pagamento="in_struttura")
        nate_al_primo = list(self.nate)
        b2 = self._book(q, modo_pagamento="in_struttura")
        _deve(b2.get("idempotente") and b2["riferimento"] == b1["riferimento"],
              "PREMESSA: il secondo clic e' un doppio clic", b1, b2)
        _deve(all(p.startswith("cs_anticipo") for p in self._pagine(b1, b2)),
              "PREMESSA: solo pagine dell'anticipo all'ospite (VA1)", self.nate, b1, b2)
        # g10 (30/11): al doppio clic non nasce piu' il TOTALE rifatto da fase59 (g7 lo chiudeva).
        # Gruppo A (1/12): il totale del PRIMO clic, che l'ospite non ha, si chiude gia' al primo clic
        totale = [p for p in nate_al_primo if p.startswith("cs_totale")]
        self.assertEqual((nate_al_primo, totale), (self.nate, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic che non le usa")
        self._spazza()
        self.assertEqual(self.chiuse, totale + self._pagine(b1, b2),
                         "ogni pagina data all'ospite deve chiudersi prima che la stanza si "
                         "liberi (pagine nate: %s)" % self.nate)

    def test_F2_doppio_clic_con_stripe_giu_la_stanza_resta_della_prima(self):
        """F2 (11/11) sul sistema vero: al doppio clic Stripe non risponde, ma la stanza resta della
        prima prenotazione, che e' ancora in attesa con la sua pagina pagabile. g10 (30/11): il
        doppio clic non chiama piu' Stripe, quindi niente 503: l'ospite riceve la pagina salvata."""
        q = self._preventivo()
        b1 = self._book(q)
        self.stripe_giu = True
        s, b2 = self.g("POST", "/api/concierge/book",
                       {"quote_token": q["quote_token"], "email": "cli@banco.it"})
        self.stripe_giu = False
        self.assertEqual((201, b1.get("payment_url")), (s, b2.get("payment_url")), b2)
        self.assertEqual(self.sis.pagamenti_pendenti.info(b1["riferimento"])["stato"],
                         "in_attesa", "PREMESSA: la prima prenotazione aspetta ancora il pagamento")
        s, q2 = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": self.SLUG, "check_in": _fra(10), "check_out": _fra(13),
                        "party": 2})
        s2, b3 = self.g("POST", "/api/concierge/book",
                        {"quote_token": q2.get("quote_token", ""), "email": "altro@banco.it"}) \
            if s == 200 else (s, q2)
        self.assertNotEqual(s2, 201, "un altro ospite ha preso la stanza della prima "
                                     "prenotazione ancora pagabile: doppia prenotazione %s" % b3)

    def test_A_gateway_dell_anticipo_che_da_solo_l_indirizzo(self):
        """Prova mancante 3 (pr-test-analyzer, 11/11): un gateway dell'anticipo senza
        `crea_sessione_anticipo` da' solo l'indirizzo: il numero resta '' (mai quello della
        pagina del TOTALE, che l'ospite non ha) e lo spazzino non chiude nessuna pagina."""
        vero = self.sis.stripe

        class _SoloIndirizzo:
            def __getattr__(self, nome):
                if nome == "crea_sessione_anticipo":
                    raise AttributeError(nome)
                return getattr(vero, nome)
        self.sis.stripe = _SoloIndirizzo()
        b = self._book(self._preventivo(), modo_pagamento="in_struttura")
        _deve(b.get("modo_pagamento") == "in_struttura", "PREMESSA: in struttura", b)
        salvato = json.loads(self.sis.pagamenti_pendenti.info(b["riferimento"])["corpo_json"])
        self.assertEqual(salvato.get("stripe_cs"), "", "pagine nate: %s" % self.nate)
        self._spazza()
        # gruppo A (1/12): si chiude solo la pagina del TOTALE, che l'ospite non ha (subito, al clic);
        # lo spazzino, senza numero, non chiude nient'altro
        self.assertEqual(self.chiuse, [p for p in self.nate if p.startswith("cs_totale")],
                         "nessuna pagina sbagliata chiusa")

    def test_F13_variante_l_anticipo_senza_un_indirizzo_vero_resta_online(self):
        """F13, variante (11/11, variant-analysis): lo stesso controllo per tipo vale per la
        pagina dell'ANTICIPO, creata alla prenotazione e rifatta al doppio clic. Un gateway che
        non da' un indirizzo vero non diventa un `payment_url`: si resta online, col totale."""
        self.sis.stripe.crea_sessione_anticipo = lambda d: {"url": ["https://x"], "id": "cs_a"}
        b = self._book(self._preventivo(), modo_pagamento="in_struttura")
        self.assertIsInstance(b["payment_url"], str, b)
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura", b)

    def test_prova10_A_e_B_una_chiusura_che_non_riesce_tiene_la_stanza(self):
        """Prova mancante 10 (pr-test-analyzer, 11/11): nei casi A (anticipo del paga in
        struttura) e B (doppio clic) un /expire che non riesce lascia la stanza tenuta e si
        riprova al giro dopo: la pagina in mano all'ospite potrebbe essere ancora pagabile."""
        q = self._preventivo()
        b1, b2 = self._book(q), self._book(q)
        _deve(b2.get("idempotente"), "PREMESSA: il secondo clic e' un doppio clic", b2)
        ba = self._book(self._preventivo2(), modo_pagamento="in_struttura")
        _deve(ba.get("modo_pagamento") == "in_struttura", "PREMESSA: in struttura", ba)
        del self.chiuse[:]           # g7: la pagina rifatta al doppio clic e' gia' chiusa, a parte
        vero = self.sis.stripe._fetch

        def fetch(url, body, headers):
            if url.endswith("/expire"):
                self.chiuse.append(url.rsplit("/", 2)[-2])
                raise TimeoutError("Stripe non risponde")
            return vero(url, body, headers)
        self.sis.stripe._fetch = fetch
        self._spazza()
        self.assertEqual(len(self.chiuse), 2, "PREMESSA: Stripe chiamato per tutte e due")
        self.assertEqual([self.sis.pagamenti_pendenti.info(x["riferimento"])["stato"]
                          for x in (b1, ba)], ["in_attesa", "in_attesa"])

    def _prenota_mcp(self, q):
        s, risp = self.g("POST", "/api/mcp", {
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "prenota", "arguments": {"quote_token": q["quote_token"],
                                                         "email": "agente@banco.it"}}})
        _deve(s == 200 and isinstance(risp.get("result"), dict), "PREMESSA: risposta MCP", s, risp)
        return risp["result"]["structuredContent"]

    def test_F15_l_agente_IA_che_prenota_passa_dal_server(self):
        """F15 (11/11, sonda sul sistema vero): «prenota» via /api/mcp andava dritto a fase59 e
        saltava il server: stanza bloccata, risposta «confermata», NESSUN pagamento in attesa;
        se l'agente pagava, il webhook trovava un riferimento sconosciuto = soldi senza
        prenotazione. Deve fare quello che fa il sito: blocco salvato e pagina da pagare."""
        corpo = self._prenota_mcp(self._preventivo())
        rif = corpo.get("riferimento")
        _deve(rif, "PREMESSA: l'agente ha prenotato", corpo)
        self.assertEqual(
            (corpo.get("stato"), (self.sis.pagamenti_pendenti.info(rif) or {}).get("stato")),
            ("in_attesa_pagamento", "in_attesa"),
            "una prenotazione dell'agente deve avere il suo pagamento in attesa, come dal sito")

    def test_F3_il_numero_della_pagina_non_esce_nelle_risposte(self):
        """F3 (11/11, skill differential-review): il numero della pagina (`cs_...`) e' roba del
        server: dove l'indirizzo e' tolto apposta (gia' pagata, in attesa dell'host) il numero
        basta a raggiungere la pagina e pagare due volte. Non esce MAI: prima prenotazione,
        doppio clic, paga in struttura, agente IA."""
        q = self._preventivo()
        risposte = [self._book(q), self._book(q),
                    self._book(self._preventivo2(), modo_pagamento="in_struttura"),
                    self._prenota_mcp(self._preventivo3())]
        self.assertEqual([("stripe_cs" in r) for r in risposte], [False] * 4,
                         [sorted(r) for r in risposte])

    def _preventivo2(self):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(20), "check_out": _fra(22),
                       "party": 2})
        _deve(s == 200, s, q)
        return q

    def _preventivo3(self):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(30), "check_out": _fra(32),
                       "party": 2})
        _deve(s == 200, s, q)
        return q


class TestLApprovazioneConfermaSoloConUnaPaginaVera(_BancoDeiSoldiDelServer):
    """F13 e prova mancante 9 (11/11, silent-failure-hunter e pr-test-analyzer): all'approvazione
    di una richiesta il server crea la pagina da pagare. Se il gateway non da' un indirizzo vero
    -- un oggetto che non e' un testo, o il numero senza l'indirizzo -- non si conferma niente:
    503 e la richiesta RESTA all'host, che puo' ricliccare, come quando il gateway non risponde."""

    def setUp(self):
        super().setUp()
        self.pubblica("casa-appr", modalita_prenotazione="su_richiesta")
        b = self.prenota("casa-appr", 15)
        _deve(b.get("stato") == "in_attesa_host", "PREMESSA: e' una richiesta", b)
        self.rif = b["riferimento"]

    def _approva_con(self, risposta):
        self.sis.stripe.crea_sessione = lambda dati: risposta
        return self.g("POST", "/api/host/richieste/approva", {"riferimento": self.rif},
                      {"X-Host-Token": self.tok})

    def test_F13_un_indirizzo_che_non_e_un_testo_non_conferma(self):
        s, esito = self._approva_con(["https://checkout.stripe.test/cs"])
        self.assertEqual((s, self.sis.pagamenti_pendenti.info(self.rif)["stato"]),
                         (503, "in_attesa_host"), esito)

    def test_prova9_il_numero_senza_indirizzo_non_conferma(self):
        s, esito = self._approva_con({"url": None, "id": "cs_x"})
        self.assertEqual((s, self.sis.pagamenti_pendenti.info(self.rif)["stato"]),
                         (503, "in_attesa_host"), esito)


class TestGruppoANessunaPaginaDiStripeRestaApertaSenzaPadrone(_BancoDeiSoldiDelServer):
    """GRUPPO A dei soldi (1/12 sera, «autorizzato»; voci g7-v1..v4 e g10-v1, g10-v2 di RIPRENDI).
    Una pagina di pagamento creata su Stripe e poi NON data all'ospite restava aperta: nessuno la
    chiudeva. MISURATO prima di riparare (lettura del codice): l'indirizzo di queste pagine non arriva
    all'ospite (sostituito o tolto dalla risposta, mai in una mail), quindi nessuno la paga e scade da
    sola (30 minuti; quella dell'approvazione fino a ~24 ore): non si perdono soldi, ma resta una
    pagina pagabile senza prenotazione. Qui ogni pagina nata e non consegnata si chiude SUBITO."""

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        super().setUp()
        self.nate, self.chiuse = [], []

        def fetch(url, body, headers):
            if url.endswith("/expire"):
                cs = url.rsplit("/", 2)[-2]
                self.chiuse.append(cs)
                return {"id": cs, "status": "expired"}
            if not body:
                return {"id": url.rsplit("/", 1)[-1], "status": "open"}
            tipo = "anticipo" if b"anticipo_paga_struttura" in body else "totale"
            cs = "cs_%s_%d" % (tipo, len(self.nate) + 1)
            self.nate.append(cs)
            return {"url": "https://checkout.stripe.test/" + cs, "id": cs}
        self.sis.stripe._fetch = fetch

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        super().tearDown()

    def _book(self, slug, giorni, **altro):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug, "check_in": _fra(giorni), "check_out": _fra(giorni + 2),
                       "party": 2})
        _deve(s == 200, s, q)
        return self.g("POST", "/api/concierge/book",
                      dict({"quote_token": q["quote_token"], "email": "cli@banco.it"}, **altro))

    def test_gA_paga_in_struttura_la_pagina_del_totale_si_chiude(self):
        """g7-v1 / g10-v2: la pagina del TOTALE fatta da fase59 viene sostituita da quella dell'anticipo."""
        self.pubblica("casa-ga1")
        s, b = self._book("casa-ga1", 10, modo_pagamento="in_struttura")
        _deve(s == 201 and b.get("modo_pagamento") == "in_struttura", "PREMESSA: in struttura", s, b)
        totale = [p for p in self.nate if p.startswith("cs_totale")]
        anticipo = b["payment_url"].rsplit("/", 1)[-1]
        _deve(len(totale) == 1 and anticipo.startswith("cs_anticipo"),
              "PREMESSA: nate la pagina del totale e quella dell'anticipo", self.nate, b)
        self.assertEqual(self.chiuse, totale,
                         "la pagina del totale, che l'ospite non ha, deve chiudersi subito; l'anticipo no")

    def test_gA_su_richiesta_la_pagina_della_richiesta_si_chiude(self):
        """g7-v2 / g10-v1: su richiesta l'ospite non riceve la pagina (la paghera' dopo l'approvazione)."""
        self.pubblica("casa-ga2", modalita_prenotazione="su_richiesta")
        s, b = self._book("casa-ga2", 12)
        _deve(s == 201 and b.get("stato") == "in_attesa_host" and "payment_url" not in b,
              "PREMESSA: richiesta senza pagina per l'ospite", s, b)
        _deve(len(self.nate) == 1, "PREMESSA: fase59 ha creato una pagina", self.nate)
        self.assertEqual(self.chiuse, self.nate, "la pagina della richiesta deve chiudersi subito")
        self.assertNotIn("stripe_cs", b, "il numero di una pagina chiusa non va all'ospite")

    def test_gA_in_struttura_se_il_cambio_cade_a_meta_la_pagina_del_totale_resta(self):
        """code-review del gruppo A: se il passaggio all'anticipo cade dopo aver creato la pagina (qui un
        calcolo senza `fee_cents`), il ramo dice «resta ONLINE» e l'ospite paga il TOTALE: quella pagina
        non si deve chiudere."""
        import fase188_paga_struttura as _ps
        vero = _ps.calcola

        def senza_fee(*a, **k):
            r = dict(vero(*a, **k))
            r.pop("fee_cents", None)
            return r
        self.pubblica("casa-ga5")
        with mock.patch.object(_ps, "calcola", senza_fee):
            s, b = self._book("casa-ga5", 18, modo_pagamento="in_struttura")
        _deve(s == 201 and b.get("payment_url"), "PREMESSA: prenotazione con pagina", s, b)
        pagata = b["payment_url"].rsplit("/", 1)[-1]
        # tutto o niente: resta ONLINE davvero (pagina del totale, aperta), nessuna pagina dell'anticipo
        # nata per niente, e il corpo non resta a meta' fra i due modi
        self.assertEqual((pagata[:10], b.get("modo_pagamento") == "in_struttura"), ("cs_totale_", False), b)
        self.assertNotIn(pagata, self.chiuse, "chiusa la pagina che l'ospite ha in mano: %r" % self.chiuse)
        self.assertEqual([p for p in self.nate if p.startswith("cs_anticipo")], [], self.nate)

    def test_gA_in_struttura_lo_stesso_numero_non_si_chiude(self):
        """Un gateway che rida' per l'anticipo il numero della pagina del totale: chiuderla sarebbe chiudere
        la pagina che l'ospite deve pagare."""
        self.pubblica("casa-ga6")
        fetch = self.sis.stripe._fetch

        def stesso_numero(url, body, headers):
            r = fetch(url, body, headers)
            if body and b"anticipo_paga_struttura" in body:
                r = dict(r, id=self.nate[0], url="https://checkout.stripe.test/" + self.nate[0])
            return r
        self.sis.stripe._fetch = stesso_numero
        s, b = self._book("casa-ga6", 20, modo_pagamento="in_struttura")
        _deve(s == 201 and b.get("modo_pagamento") == "in_struttura", "PREMESSA: in struttura", s, b)
        self.assertEqual(self.chiuse, [], "chiusa la pagina che l'ospite deve pagare")

    def test_gA_l_esito_della_chiusura_si_legge(self):
        """code-review del gruppo A: `chiudi_sessione` dice ok=False senza eccezione (rete, risposta
        strana) o 'complete' (qualcuno l'ha pagata): prima non lo leggeva nessuno. Due direzioni:
        chiusa davvero -> silenzio; non chiusa -> WARNING con codice; pagata -> ERROR."""
        casi = (({"ok": True, "stato": "expired", "motivo": ""}, None, None),
                # motivi senza spazi: `_rif_per_registro` li toglie, la prova cerca il motivo cosi' com'e'
                ({"ok": False, "stato": "", "motivo": "risposta_inattesa:x"}, "WARNING", "pagina_non_chiusa"),
                # silent-failure-hunter: la chiusura rifiutata (429, 403) e la rilettura «open» danno ok=True
                ({"ok": True, "stato": "open", "motivo": "HTTP429"}, "WARNING", "pagina_non_chiusa"),
                ({"ok": True, "stato": "complete", "motivo": ""}, "ERROR", "pagata_senza_prenotazione"))
        for esito, livello, codice in casi:
            with self.subTest(esito=esito):
                with mock.patch.object(self.sis.stripe, "chiudi_sessione", return_value=esito):
                    with self.assertLogs("core_auto.server", level="INFO") as registro:
                        logger_srv = logging.getLogger("core_auto.server")
                        logger_srv.info("inizio")
                        self.r._chiudi_pagina_in_piu("cs_prova_1")
                righe = [r for r in registro.output if "inizio" not in r]
                if livello is None:
                    self.assertEqual([r for r in righe if r.startswith(("WARNING", "ERROR"))], [], righe)
                else:
                    # il motivo di Stripe nella riga (giudice della PR #372: `or` -> `and` lo perdeva)
                    self.assertTrue(any(r.startswith(livello) and codice in r
                                        and (esito["motivo"] or "cs_prova_1") in r for r in righe), righe)

    def test_gA_chi_perde_la_gara_dell_approvazione_chiude_la_sua_pagina(self):
        """g7-v3: due approvazioni insieme; chi perde il CAS ha gia' creato la sua pagina."""
        self.pubblica("casa-ga3", modalita_prenotazione="su_richiesta")
        s, b = self._book("casa-ga3", 14)
        _deve(s == 201 and b.get("stato") == "in_attesa_host", "PREMESSA: richiesta", s, b)
        del self.nate[:], self.chiuse[:]
        with mock.patch.object(self.sis.pagamenti_pendenti, "rimuovi_se_stato", return_value=False):
            s, esito = self.g("POST", "/api/host/richieste/approva", {"riferimento": b["riferimento"]},
                              {"X-Host-Token": self.tok})
        _deve(s == 404 and len(self.nate) == 1, "PREMESSA: gara persa dopo aver creato la pagina",
              s, esito, self.nate)
        self.assertEqual(self.chiuse, self.nate, "la pagina di chi ha perso la gara deve chiudersi")

    def test_gA_prenotazione_rifiutata_per_il_credito_chiude_la_sua_pagina(self):
        """g7-v4: il credito gia' usato rifiuta la prenotazione e libera la stanza; la pagina restava aperta."""
        self.pubblica("casa-ga4")
        with mock.patch.object(self.r, "_consuma_credito", return_value="diverso"):
            s, b = self._book("casa-ga4", 16)
        _deve(s == 409 and b.get("errore") == "credito_gia_usato" and len(self.nate) == 1,
              "PREMESSA: rifiutata per il credito dopo la pagina", s, b, self.nate)
        self.assertNotIn("payment_url", b)
        self.assertEqual(self.chiuse, self.nate, "la pagina della prenotazione rifiutata deve chiudersi")


class TestLaPenaleNonDiventaUnBonificoPieno(_BancoDeiSoldiDelServer):
    """C53-B1-9 (busta 8): nella cancellazione con penale il registro dei bonifici si
    riallinea alla quota dell'host (`imposta_importo`) e poi parte il bonifico, che per
    regola paga l'importo SCRITTO NEL REGISTRO. Il ritorno del riallineo non si guardava: se
    la scrittura falliva (archivio bloccato) il registro restava all'importo PIENO e partiva
    quello -- l'ospite riceveva indietro la sua parte E l'host riceveva tutto."""

    def _cancella_con_penale(self, **annuncio):
        self.pubblica("casa-pen", "moderata", **annuncio)
        b = self.prenota("casa-pen", 2)                 # moderata a 2 giorni: meta' e meta'
        rif = b["riferimento"]
        s, c = self.paga(rif, "pi_pen")
        _deve(s == 200, s, c)
        pieno = self.sis.payout.info(rif)["minori"]
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(200, s, c)
        quota = self.sis.garanzia.stato(rif)["host_riceve_cents"]
        _deve(0 < quota < pieno, "PREMESSA: serve una penale PARZIALE", quota, pieno, c)
        return rif, quota, pieno

    def test_se_il_registro_NON_si_riallinea_il_bonifico_pieno_NON_parte(self):
        self.sis.payout.imposta_importo = lambda *a, **k: False
        with self.ascolta() as righe:
            rif, quota, pieno = self._cancella_con_penale()
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PIENO SU UNA PENALE: la quota dell'host era %d, il registro "
                         "non si e' riallineato e sono partiti %r (pieno %d)"
                         % (quota, self.connect.bonifici, pieno))
        self.assertTrue(self.errori_con(righe, "importo_non_riallineato",
                                        "SOTTOCODICE: trattenuto |"),
                        "nessun ERROR col codice e col bonifico trattenuto: %r" % (righe,))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))

    def test_se_ANCHE_il_trattenere_esplode_il_registro_lo_dice(self):
        import sqlite3

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.payout.imposta_importo = lambda *a, **k: False
        vero = self.sis.payout.aggiorna_stato
        self.sis.payout.aggiorna_stato = (
            lambda pid, nuovo: esplode() if nuovo == "trattenuto" else vero(pid, nuovo))
        with self.ascolta() as righe:
            rif, quota, pieno = self._cancella_con_penale()
        self.assertEqual([], self.connect.bonifici, "%r" % (self.connect.bonifici,))
        self.assertTrue(self.errori_con(righe, "importo_non_riallineato",
                                        "SOTTOCODICE: TRATTENUTA_FALLITA"), "%r" % (righe,))
        self.assertTrue(self.avvisi_con(righe, "payout trattenuto su penale esploso",
                                        "|exc_info:OperationalError"), "%r" % (righe,))

    def test_con_DUE_archivi_fermi_il_bonifico_pieno_non_parte_nemmeno_dopo(self):
        # D19, lo stato si costruisce a mano: insieme al registro dei bonifici non risponde
        # nemmeno quello dei pagamenti, quindi il pagamento resta 'pagato'. La garanzia e' gia'
        # 'risolto': il giro che ritenta i bonifici fermi quando l'host completa i dati
        # fiscali pagherebbe il registro PIENO. A fermarlo resta solo il 'trattenuto'.
        import sqlite3

        def bloccato(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.payout.imposta_importo = lambda *a, **k: False
        self.sis.pagamenti_pendenti.marca_da_rimborsare = bloccato
        rif, quota, pieno = self._cancella_con_penale()
        _deve(self.sis.pagamenti_pendenti.info(rif)["stato"] == "pagato",
              "PREMESSA: il pagamento doveva restare 'pagato'",
              self.sis.pagamenti_pendenti.info(rif))
        s, c = self.g("POST", "/api/host/dati_fiscali",
                      {"codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1",
                       "paese": "IT", "iban": "IT60X0542811101000000123456",
                       "tipo_soggetto": "individuo"}, {"X-Host-Token": self.tok})
        self.assertEqual(200, s, c)
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PIENO DAL GIRO DEI BONIFICI FERMI: quota %d, partiti %r"
                         % (quota, self.connect.bonifici))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))

    def test_se_il_riallineo_ESPLODE_il_bonifico_pieno_NON_parte(self):
        import sqlite3

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.payout.imposta_importo = esplode
        with self.ascolta() as righe:
            rif, quota, pieno = self._cancella_con_penale()
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PIENO SU UNA PENALE (riallineo esploso): quota %d, partiti %r"
                         % (quota, self.connect.bonifici))
        self.assertTrue(self.errori_con(righe, "importo_non_riallineato"), "%r" % (righe,))
        self.assertTrue(self.avvisi_con(righe, "riallineo payout su penale esploso",
                                        "|exc_info:OperationalError"), "%r" % (righe,))

    def test_col_registro_sano_parte_ESATTAMENTE_la_quota_dell_host(self):
        rif, quota, pieno = self._cancella_con_penale()
        self.assertEqual([("acct_banco", quota, "EUR", rif)], self.connect.bonifici)
        self.assertEqual(quota, self.sis.payout.info(rif)["minori"])

    def test_la_penale_arriva_INTERA_anche_con_la_ritenuta_accesa(self):
        # `penale=True` dal percorso VERO: una penale non e' canone e la ritenuta non si opera
        # (la guida AdE esclude le penali). C'e' gia' in test_ritenuta, ma il Giudice per
        # fase83 accende QUESTO file: la' il guasto sulla riga del bonifico non lo vedrebbe.
        _deve(self.sis.ritenuta.imposta(True, motivo="collaudo", chi="test"),
              "PREMESSA: la ritenuta non si accende")
        rif, quota, pieno = self._cancella_con_penale(paese="IT", cin="IT058091C2ABCDEF12")
        self.assertEqual([("acct_banco", quota, "EUR", rif)], self.connect.bonifici,
                         "la penale e' stata trattata come un canone")
        self.assertEqual([], [m for m in self.sis.finanza.movimenti(rif)
                              if m.get("tipo") == "ritenuta"])


class TestDopoUnaPenaleLaParteDellOspiteSiRimborsaAncora(_BancoDeiSoldiDelServer):
    """REGRESSIONE del pacco 1 (#279, gia' in produzione), trovata da PROTON il 26/10 rileggendo il
    freno 3 dei rimborsi dovuti (Kimi K12): 'in_transito' ferma il pulsante perche' «l'host e'
    gia' stato pagato». Ma nella cancellazione dell'ospite con PENALE l'host riceve SUBITO la sua
    quota (bonifico Connect riuscito -> 'in_transito') e all'ospite spetta il resto: quel bonifico
    e' legittimo, non un doppio. Il ramo dell'arbitro non scattava perche' la garanzia ragiona su
    netto + tassa e la riga del rimborso su prezzo + tassa: le due cifre non coincidono."""

    def test_la_quota_dell_host_pagata_non_blocca_il_rimborso_della_parte_dell_ospite(self):
        self.pubblica("casa-pq", "moderata")
        b = self.prenota("casa-pq", 2)                 # moderata a 2 giorni: meta' e meta'
        rif = b["riferimento"]
        s, c = self.paga(rif, "pi_pq")
        _deve(s == 200, s, c)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        _deve(s == 200, s, c)
        _deve(int(c.get("rimborso_cents", 0)) > 0, "PREMESSA: all'ospite spetta una parte", c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve([("acct_banco", quota, "EUR", rif)] == self.connect.bonifici,
              "PREMESSA: la quota-penale dell'host e' partita", self.connect.bonifici)
        _deve(self.sis.payout.stato_di(rif) == "in_transito", self.sis.payout.stato_di(rif))
        s, lista = self.g("GET", "/api/admin/rimborsi_dovuti", None, {"X-Admin-Key": "ak"})
        _deve(s == 200, s, lista)
        riga = next((r for r in lista.get("rimborsi", []) if r.get("riferimento") == rif), None)
        _deve(riga is not None, "PREMESSA: la parte dell'ospite e' fra i rimborsi dovuti", lista)
        self.assertNotIn("payout_gia_pagato", riga.get("manca") or [],
                         "IL RIMBORSO DELL'OSPITE E' BLOCCATO dalla quota-penale dell'host, che era "
                         "sua: all'ospite spettano %d e il pulsante non c'e' (%r)"
                         % (int(riga.get("dovuto_cents", 0)), riga.get("manca")))
        self.assertNotIn("arbitrato_supera_il_pagato", riga.get("manca") or [],
                         "quota dell'host + parte dell'ospite superano il pagato: %r" % (riga,))
        # PROTON sul diff finale (26/10): il pulsante qui e' spento anche per un altro motivo (lo
        # Stripe finto del banco non risponde a `rimborsi_di`/`contestazione_di`), quindi guardare
        # solo due motivi non basta: l'uscita del freno 3 si legge per intero.
        self.assertIs(True, riga.get("passi_sicurezza_ok"),
                      "il freno 3 ferma la parte dell'ospite: %r" % (riga,))


class TestLaCancellazioneDellHostArrivaSempreInFondo(_BancoOffset):
    """VOCE 137 (piano di GML 35, busta di Claude, Kimi K14, PROTON P1-SEXIES): dopo il CAS
    'cancellata_host' la rotta tornava 503 se la nota di debito non si scriveva, PRIMA di liberare
    le date, togliere il bonifico all'host e scrivere il rimborso dell'ospite; e lo sweeper rifaceva
    SOLO la nota, e solo se la riga `penale:<rif>` mancava. G1-G7 viste ROSSE su e6ed3c2 (D20).
    Stanno QUI, nel test DEDICATO di fase83: il Giudice accende per primo questo file, e in
    test_financial_controller.py 47 righe nuove su 60 passavano senza occhi (giro del 26/10).
    G8-G13 e la classe sotto sono nate da quel giro: una per ogni gruppo di righe non viste."""

    def _sweep(self):
        fase83_server.sweep_hold_una_passata(self.sis, self.r)

    def _cancella(self, rif, **altro):
        corpo = {"riferimento": rif, "host_id": "demo"}
        corpo.update(altro)
        return self.g("POST", "/api/host/cancella", corpo, _HK_FC)

    def _solo_il_cas(self, rif):
        # il CAS di `_host_cancella` e niente altro: il processo e' morto alla riga dopo
        from fase98_policy_commissione import commissione_cents
        dj = json.loads(self.sis.pagamenti_pendenti.info(rif).get("corpo_json") or "{}")
        guest = int(dj.get("totale_cents", 0)) or int(dj.get("prezzo_guest_cents", 0))
        self.assertTrue(self.sis.pagamenti_pendenti.marca_cancellata_host(
            rif, commissione_cents(guest, fase83_server.PENALE_HOST_BPS)))
        return guest

    def _corpo(self, rif, **campi):
        # D19: lo stato che il flusso di oggi non produce si scrive a mano nel corpo del pendente
        pp = self.sis.pagamenti_pendenti
        dj = json.loads(pp.info(rif).get("corpo_json") or "{}")
        for k, v in campi.items():
            if v is None:
                dj.pop(k, None)
            else:
                dj[k] = v
        con = pp._apri()
        try:
            with con:
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (json.dumps(dj), rif))
        finally:
            con.close()

    def _rimborsi(self, rif):
        return [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "rimborso"]

    def _con_gli_errori(self, fai):
        # gli ERROR «nota_debito_rinviata» scritti mentre gira `fai`
        with mock.patch.object(fase83_server.logger, "error",
                               wraps=fase83_server.logger.error) as err:
            esito = fai()
        return esito, [c for c in err.call_args_list if "nota_debito_rinviata" in str(c)]

    def test_137_G1_la_cancellazione_arriva_in_fondo_anche_se_la_penale_non_si_scrive(self):
        rif = self._prenota_paga()
        self.assertEqual("maturato", self.sis.payout.stato_di(rif),
                         "PREMESSA: il bonifico all'host e' maturato")
        with mock.patch.object(self.sis.finanza, "processa_penale", return_value=None):
            (s, c), rinviate = self._con_gli_errori(lambda: self._cancella(rif))
        # (1) l'host sa che la cancellazione e' FATTA (prima: 503 e «Riprova», con il CAS gia' vinto)
        self.assertEqual(200, s, c)
        self.assertEqual("cancellata_host", c.get("stato"), c)
        self.assertIs(True, c.get("nota_debito_in_attesa"), c)
        self.assertNotIn("nota_debito", c, c)
        self.assertEqual(1, len(rinviate), "la nota rinviata non grida col suo codice")
        # (2) i soldi sono a posto SUBITO: niente bonifico all'host, rimborso dell'ospite a giornale
        self.assertIsNone(self.sis.payout.info(rif), "l'host resta pagabile su una cancellata")
        self.assertEqual([int(c["rimborso_cliente_cents"])],
                         [int(m["importo_cents"]) for m in self._rimborsi(rif)],
                         "l'ospite non ha la riga del rimborso")
        # (3) la nota di debito la scrive lo sweeper, UNA volta sola
        self._sweep()
        self._sweep()
        self.assertEqual(1, len(self._note_debito(rif)), self._note_debito(rif))
        # (4) ripetere dice la verita': la cancellazione c'e' gia'
        s2, c2 = self._cancella(rif)
        self.assertEqual((409, "gia_cancellata"), (s2, c2.get("errore")), c2)

    def test_137_G2_col_giornale_giu_lo_sweeper_scrive_poi_rimborso_e_nota_una_volta(self):
        rif = self._prenota_paga()
        self.assertEqual("maturato", self.sis.payout.stato_di(rif), "PREMESSA: bonifico maturato")
        self.assertIn("incasso", self._tipi(rif), "PREMESSA: l'incasso e' nel giornale")
        with mock.patch.object(self.sis.finanza, "registra", return_value=None):
            s, c = self._cancella(rif)
        self.assertEqual(200, s, c)
        self.assertIsNone(self.sis.payout.info(rif), "host ancora pagabile su una cancellata")
        self.assertNotIn("rimborso", self._tipi(rif), "PREMESSA: col giornale giu' la riga manca")
        self._sweep()
        self._sweep()
        self.assertEqual(1, self._tipi(rif).count("rimborso"),
                         "l'ospite resta senza riga di rimborso: %r" % self._tipi(rif))
        self.assertEqual(1, len(self._note_debito(rif)), self._note_debito(rif))
        self.assertTrue(self.sis.finanza.verifica_catena()["ok"])

    def test_137_G3_il_processo_muore_dopo_il_CAS_e_lo_sweeper_finisce_il_lavoro(self):
        rif = self._prenota_paga()
        guest = self._solo_il_cas(rif)
        inv = self.sis.inventario
        with mock.patch.object(inv, "rilascia", wraps=inv.rilascia) as ril:
            self._sweep()
        self.assertGreaterEqual(ril.call_count, 1, "le date della cancellata restano bloccate")
        self.assertIsNone(self.sis.payout.info(rif), "host ancora pagabile su una cancellata")
        st = (self.sis.garanzia.stato(rif) or {}).get("stato")
        self.assertNotEqual("in_garanzia", st, "garanzia ancora aperta: %r" % st)
        self.assertEqual([(guest, "EUR")], [(int(m["importo_cents"]), m.get("valuta"))
                                            for m in self._rimborsi(rif)],
                         "l'ospite resta senza la riga del rimborso intero")
        note = self._note_debito(rif)
        self.assertEqual(["host:demo"], [n.get("soggetto") for n in note], note)
        tipi = self._tipi(rif)
        with mock.patch.object(inv, "rilascia", wraps=inv.rilascia) as ril2:
            self._sweep()
        self.assertEqual(0, ril2.call_count, "lo sweeper riapre il lucchetto dell'inventario a ogni giro")
        self.assertEqual(tipi, self._tipi(rif), "il secondo giro ha scritto ancora nel giornale")

    def test_137_G4_una_cancellazione_riuscita_lo_sweeper_non_la_ritocca(self):
        # il silenzio a macchina sana (ferrea 10): verde anche PRIMA della riparazione, e deve restarlo
        rif = self._prenota_paga()
        (s, c), rinviate = self._con_gli_errori(lambda: self._cancella(rif))
        self.assertEqual(200, s, c)
        self.assertTrue(str(c.get("nota_debito") or "").startswith("ND-"), c)
        self.assertNotIn("nota_debito_in_attesa", c, c)
        self.assertEqual([], rinviate, "una nota scritta grida «rinviata»")
        prima = self._tipi(rif)
        inv, pd = self.sis.inventario, self.sis.payout
        with mock.patch.object(inv, "rilascia", wraps=inv.rilascia) as ril, \
                mock.patch.object(pd, "rimuovi", wraps=pd.rimuovi) as rim, \
                mock.patch.object(self.sis.finanza, "processa_penale",
                                  wraps=self.sis.finanza.processa_penale) as pen:
            self._sweep()
        self.assertEqual((0, 0, 0), (ril.call_count, rim.call_count, pen.call_count),
                         "lo sweeper ritocca una cancellazione gia' finita")
        self.assertEqual(prima, self._tipi(rif))

    def test_137_G5_la_penale_scritta_solo_nel_giornale_lo_sweeper_la_finisce(self):
        # Kimi K14: `emetti_nota` scrive PRIMA la riga `penale:<rif>` del giornale e POI la nota;
        # se la nota non entra nella sua tabella, `esiste_evento("penale:")` dice «iniziata» e lo
        # sweeper non ci tornava piu'. D19: il guasto vero, l'INSERT della nota che fallisce.
        rif = self._prenota_paga()
        fc = self.sis.finanza
        with mock.patch.object(fc, "_prossimo_nota_id", side_effect=RuntimeError("nota giu'")):
            self._cancella(rif)
        self.assertTrue(fc.esiste_evento("penale:" + rif), "PREMESSA: la riga del giornale c'e'")
        self.assertEqual([], self._note_debito(rif), "PREMESSA: la nota NON e' nella sua tabella")
        self._sweep()
        self._sweep()
        note = self._note_debito(rif)
        self.assertEqual(1, len(note), "la nota della penale non nasce piu': %r" % note)
        deb = [d for d in fc.debiti_host("demo") if d.get("debito_id") == note[0]["nota_id"]]
        self.assertEqual(1, len(deb), "il debito della penale non e' scritto: %r" % deb)
        self.assertEqual(1, self._tipi(rif).count("nota_debito"), self._tipi(rif))

    def test_137_G6_la_penale_si_scrive_sotto_il_lucchetto_dei_bonifici(self):
        # Proton P1-SEXIES (a): due `processa_penale` in gara sullo stesso riferimento (la rotta e
        # lo sweeper che la riprende) fanno DUE note per una riga di giornale (nessun UNIQUE su
        # note.giornale_seq) e riscuotono la penale due volte (lo storico degli offset si legge una
        # volta sola). Una alla volta, sotto la stessa chiave dei bonifici che la penale consuma.
        fc = self.sis.finanza
        vera = fc.processa_penale
        sotto = []

        def _spia(**kw):
            sotto.append(fase83_server._BONIFICI_LOCK._is_owned())
            return vera(**kw)
        rif = self._prenota_paga()
        with mock.patch.object(fc, "processa_penale", side_effect=_spia):
            s, c = self._cancella(rif)
        self.assertEqual(200, s, c)
        rif2 = self._prenota_paga()
        self.assertTrue(self.sis.pagamenti_pendenti.marca_cancellata_host(rif2, 3000))
        with mock.patch.object(fc, "processa_penale", side_effect=_spia):
            self._sweep()
        self.assertEqual([True, True], sotto,
                         "la penale si scrive FUORI dal lucchetto (rotta, sweeper): %r" % sotto)

    def test_137_G7_la_ripresa_vede_una_prenotazione_vecchia_cancellata_adesso(self):
        # PROTON P1-SEXIES (b): `cancellate_host` prendeva le 50 piu' recenti per data di
        # PRENOTAZIONE, e 'cancellata_host' non si purga mai: dopo 50 cancellazioni dell'host una
        # prenotazione di un mese fa cancellata OGGI, col processo morto dopo il CAS, restava fuori
        # dall'elenco per sempre (ospite senza rimborso, host pagabile, in silenzio).
        pp = self.sis.pagamenti_pendenti
        rif = self._prenota_paga()
        con = pp._apri()
        try:
            with con:
                con.execute("UPDATE pendenti SET creato_ts = creato_ts - 2592000 WHERE riferimento=?",
                            (rif,))
        finally:
            con.close()
        ora = int(time.time())
        with mock.patch.object(pp, "_now", return_value=ora - 3600):
            for i in range(51):
                self.assertTrue(pp.registra("ALTRA%02d" % i, alloggio_id="hotel", check_in=_CI_FC,
                                            check_out=_CO_FC, host_id="demo"))
                self.assertTrue(pp.marca_cancellata_host("ALTRA%02d" % i, 0))
        self._solo_il_cas(rif)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif), "PREMESSA: bonifico ancora li'")
        self._sweep()
        self.assertIsNone(self.sis.payout.info(rif),
                          "la cancellazione di una prenotazione vecchia non viene ripresa: host "
                          "ancora pagabile")
        self.assertEqual(1, self._tipi(rif).count("rimborso"), self._tipi(rif))

    def test_137_G8_una_prenotazione_NON_pagata_si_cancella_senza_penale_ne_rimborso(self):
        _s, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel", "check_in": _CI_FC,
                       "check_out": _CO_FC, "party": 2})
        _s, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                       "email": "np@collaudo.invalid"})
        rif = b["riferimento"]
        self.assertEqual("in_attesa", self.sis.pagamenti_pendenti.info(rif)["stato"],
                         "PREMESSA: non pagata")
        (s, c), rinviate = self._con_gli_errori(lambda: self._cancella(rif))
        self.assertEqual(200, s, c)
        self.assertEqual((0, 0), (c.get("penale_host_cents"), c.get("rimborso_cliente_cents")), c)
        self.assertNotIn("nota_debito_in_attesa", c, c)
        self.assertEqual([], rinviate, "una cancellazione senza penale grida «nota rinviata»")
        self.assertEqual([], self._rimborsi(rif), "rimborso per soldi mai entrati")
        fc = self.sis.finanza
        with mock.patch.object(fc, "processa_penale", wraps=fc.processa_penale) as pen:
            self._sweep()
        self.assertEqual(0, pen.call_count, "lo sweeper cerca una penale che non c'e'")
        self.assertEqual([], self._rimborsi(rif), "lo sweeper rimborsa soldi mai entrati")
        self.assertEqual([], self._note_debito(rif))

    def test_137_G9_senza_giornale_la_cancellazione_va_in_fondo_e_lo_sweeper_non_si_ferma(self):
        # D19: il componente del giornale ASSENTE (un avvio senza db_finanza)
        rif = self._prenota_paga()
        meta = [self._prenota_paga(), self._prenota_paga()]
        for r in meta:
            self._solo_il_cas(r)
        self.sis.finanza = None
        s, c = self._cancella(rif)
        self.assertEqual(200, s, c)
        self.assertEqual(set(), {"nota_debito", "nota_debito_in_attesa"} & set(c), c)
        self.assertIsNone(self.sis.payout.info(rif), "host ancora pagabile su una cancellata")
        self._sweep()
        self.assertEqual([None, None], [self.sis.payout.info(r) for r in meta],
                         "senza giornale la ripresa si ferma alla prima cancellazione")

    def test_137_G10_senza_host_nel_corpo_la_penale_va_all_host_della_prenotazione(self):
        rif = self._prenota_paga()
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif}, _HK_FC)
        self.assertEqual(200, s, c)
        self.assertTrue(str(c.get("nota_debito") or "").startswith("ND-"), c)
        self.assertEqual(["host:demo"], [n.get("soggetto") for n in self._note_debito(rif)])

    def test_137_G11_il_blocco_sulla_carta_lo_annulla_la_rotta_non_lo_sweeper(self):
        pp = self.sis.pagamenti_pendenti
        rif, rif2 = self._prenota_paga(), self._prenota_paga()
        dopo = int(time.time()) + 86400
        # D19: due pagamenti BLOCCATI sulla carta (soldi autorizzati, non incassati)
        self.assertTrue(pp.segna_blocco(rif, blocco_pi="pi_g11", blocco_incassa_dal_ts=dopo))
        self.assertTrue(pp.segna_blocco(rif2, blocco_pi="pi_g11b", blocco_incassa_dal_ts=dopo))
        self._solo_il_cas(rif2)
        stripe = mock.Mock()
        stripe.annulla.return_value = {"ok": True, "id": "pi_g11"}
        self.sis.stripe = stripe
        self._sweep()
        self.assertEqual([], stripe.annulla.call_args_list, "lo sweeper ha chiamato Stripe")
        self.assertIsNone(self.sis.payout.info(rif2), "PREMESSA: la ripresa e' passata")
        self.assertEqual([], self._rimborsi(rif2), "blocco aperto: soldi mai entrati, niente riga")
        s, c = self._cancella(rif)
        self.assertEqual(200, s, c)
        self.assertEqual([mock.call("pi_g11", "annullo:%s:pi_g11" % rif)],
                         stripe.annulla.call_args_list,
                         "la rotta non annulla il blocco sulla carta")
        self.assertEqual([], self._rimborsi(rif), "blocco annullato: niente riga di rimborso")

    def test_137_G12_lo_sweeper_scrive_il_rimborso_del_TOTALE_nella_sua_valuta(self):
        rif, rif2 = self._prenota_paga(), self._prenota_paga()
        g1, g2 = self._solo_il_cas(rif), self._solo_il_cas(rif2)
        # D19: un totale diverso dal prezzo (tassa, costi), una valuta che non e' l'euro, e una
        # riga vecchia senza `totale_cents`
        self._corpo(rif, prezzo_guest_cents=g1 - 1000, valuta="USD")
        self._corpo(rif2, totale_cents=None)
        self._sweep()
        self.assertEqual([(g1, "USD")], [(int(m["importo_cents"]), m.get("valuta"))
                                         for m in self._rimborsi(rif)])
        self.assertEqual([g2], [int(m["importo_cents"]) for m in self._rimborsi(rif2)])

    def test_137_G13_una_ripresa_che_esplode_lascia_la_traccia_e_non_ferma_le_altre(self):
        rif, rif2 = self._prenota_paga(), self._prenota_paga()
        self._solo_il_cas(rif)
        self._solo_il_cas(rif2)
        vera = self.r._completa_cancellazione_host

        def _esplode_su_rif(ref, *a, **k):
            if ref == rif:
                raise RuntimeError("archivio giu'")
            return vera(ref, *a, **k)
        with mock.patch.object(self.r, "_completa_cancellazione_host", side_effect=_esplode_su_rif), \
                self.assertLogs("core_auto.server", level="WARNING") as registro:
            self._sweep()
        tracce = [r for r in registro.records if "ripresa cancellazione host fallita" in r.getMessage()]
        self.assertEqual(1, len(tracce), [r.getMessage() for r in registro.records])
        # Giudice del 26/10 (contenitore): con `exc_info=False` la prova restava verde, perche'
        # False «non e' None». La traccia e' la tupla dell'eccezione vera.
        ei = tracce[0].exc_info
        self.assertTrue(isinstance(ei, tuple) and ei[0] is RuntimeError,
                        "il guasto della ripresa non lascia la sua traccia: %r" % (ei,))
        self.assertIsNone(self.sis.payout.info(rif2), "un guasto su una ferma le altre")
        self.assertEqual(1, len(self._note_debito(rif)), "la penale non si riprende dopo il guasto")

    def test_137_G14_lo_sweeper_non_rimborsa_un_blocco_gia_ANNULLATO(self):
        # PROTON sul diff finale (26/10): con `("aperto",)` al posto di `("aperto", "annullato")`
        # nel ramo dello sweeper nessuna prova diventava rossa. La strada vera: il processo muore
        # dopo il CAS col blocco aperto, il giro orario lo annulla, lo sweeper riprende. D19: il
        # blocco annullato si scrive a mano, come in G11.
        pp = self.sis.pagamenti_pendenti
        rif = self._prenota_paga()
        dopo = int(time.time()) + 86400
        self.assertTrue(pp.segna_blocco(rif, blocco_pi="pi_g14", blocco_incassa_dal_ts=dopo))
        self._solo_il_cas(rif)
        self.assertTrue(pp.segna_blocco(rif, blocco_annullato_ts=int(time.time())))
        self.assertEqual("annullato", fase83_server._blocco(pp.info(rif))["stato"], "PREMESSA")
        self._sweep()
        self.assertIsNone(self.sis.payout.info(rif), "PREMESSA: la ripresa e' passata")
        self.assertEqual([], self._rimborsi(rif),
                         "blocco annullato = soldi mai entrati, e lo sweeper scrive la riga del "
                         "rimborso: finisce nella lista dei rimborsi dovuti")

    def test_137_G15_lo_sweeper_non_dice_fatto_quello_che_non_ha_fatto(self):
        # PROTON sul diff finale (26/10), misurato: col giornale giu' anche durante lo sweeper il
        # registro diceva «passi ripresi» e «ND emessa» (WARNING, a ogni giro) senza una nota ne'
        # una riga di rimborso. Il Guardiano legge gli ERROR: si grida, col suo codice.
        rif = self._prenota_paga()
        self._solo_il_cas(rif)
        with mock.patch.object(self.sis.finanza, "registra", return_value=None), \
                self.assertLogs("core_auto.server", level="WARNING") as registro:
            self._sweep()
        msg = [r.getMessage() for r in registro.records]
        self.assertEqual([], self._rimborsi(rif), "PREMESSA: col giornale giu' la riga non c'e'")
        self.assertEqual([], self._note_debito(rif), "PREMESSA: col giornale giu' la nota non c'e'")
        self.assertEqual([], [m for m in msg if "ND emessa" in m or "passi ripresi" in m],
                         "il registro dice fatto quello che non e' stato fatto")
        errori = [r.getMessage() for r in registro.records if r.levelname == "ERROR"]
        self.assertEqual(1, len([m for m in errori if "codice: ripresa_incompleta" in m]), msg)
        self.assertEqual(1, len([m for m in errori if "codice: nota_debito_rinviata" in m]), msg)

    def test_137_G16_col_totale_a_zero_non_si_chiede_una_riga_di_rimborso(self):
        # PROTON sul diff finale (26/10): il `guest > 0` tolto in `_completa_cancellazione_host`
        # faceva chiedere una riga di rimborso da zero euro, e test_blocco_carta lo vieta gia' (D19:
        # la prima difesa e' chi chiama, `_giornale` e' la seconda). Quel file il Giudice non lo
        # accende: la stessa regola sta anche qui.
        rif = self._prenota_paga()
        self._corpo(rif, totale_cents=0, prezzo_guest_cents=0)
        with mock.patch.object(self.r, "_giornale", wraps=self.r._giornale) as gio:
            s, c = self._cancella(rif)
        self.assertEqual(200, s, c)
        self.assertEqual([], [k for k in gio.call_args_list if k.kwargs.get("tipo") == "rimborso"],
                         "chiesta una riga di rimborso da zero euro")

    def test_137_G17_una_ripresa_riuscita_non_grida(self):
        # PROTON (26/10, N9 e N10): G15 pretende l'ERROR col giornale giu', ma nessuna prova
        # pretendeva il SILENZIO quando la ripresa riesce. Un allarme che grida sempre passava, e
        # un allarme che grida sempre si spegne (ferrea 10).
        rif = self._prenota_paga()
        self._solo_il_cas(rif)
        with self.assertLogs("core_auto.server", level="WARNING") as registro:
            self._sweep()
        msg = [r.getMessage() for r in registro.records]
        self.assertEqual(1, len(self._note_debito(rif)), "PREMESSA: la ripresa e' riuscita")
        self.assertEqual([], [r.getMessage() for r in registro.records if r.levelname == "ERROR"
                              and "codice: " in r.getMessage()],
                         "una ripresa riuscita grida come una fallita: %r" % msg)
        self.assertEqual(1, len([m for m in msg if "passi ripresi" in m]), msg)
        self.assertEqual(1, len([m for m in msg if "ND emessa" in m]), msg)

    def test_137_G18_la_penale_che_ESPLODE_non_ferma_la_cancellazione(self):
        # Kimi K18 punto 4 (26/10): `processa_penale` puo' anche SOLLEVARE (l'UPDATE della nota e
        # il debito, fase177, non hanno try: database bloccato), non solo tornare None. Dopo il
        # CAS la rotta non lo prendeva: l'host vedeva un errore con la cancellazione gia' fatta.
        # PROTON (26/10): il guasto e' quello VERO di SQLite, `OperationalError`, che non e' un
        # RuntimeError: un `except RuntimeError` restava verde con una prova che esplodeva cosi'.
        rif = self._prenota_paga()
        with mock.patch.object(self.sis.finanza, "processa_penale",
                               side_effect=sqlite3.OperationalError("database is locked")):
            (s, c), rinviate = self._con_gli_errori(lambda: self._cancella(rif))
        self.assertEqual(200, s, c)
        self.assertEqual("cancellata_host", c.get("stato"), c)
        self.assertIs(True, c.get("nota_debito_in_attesa"), c)
        self.assertEqual(1, len(rinviate), "la penale esplosa non grida col suo codice")
        self.assertIs(True, rinviate[0].kwargs.get("exc_info"), "il guasto non lascia la traccia")
        self.assertIn(fase83_server._rif_per_registro(rif), rinviate[0].args,
                      "l'allarme non dice QUALE prenotazione (ferrea 9)")
        self.assertIsNone(self.sis.payout.info(rif), "host ancora pagabile su una cancellata")
        self.assertEqual(1, len(self._rimborsi(rif)), "l'ospite resta senza la riga del rimborso")
        self._sweep()
        self.assertEqual(1, len(self._note_debito(rif)), "la nota non la riprende lo sweeper")

    def test_137_G19_una_penale_che_esplode_nello_sweeper_non_ferma_le_altre(self):
        # Kimi K18 su G13 (26/10): `_riprendi_cancellazione_host` proteggeva solo i passi; un guasto
        # nella penale (`_penale_finita`, `processa_penale`) usciva dal giro, e le cancellazioni
        # dietro restavano a meta'. Esplode la PRIMA ripresa, qualunque sia l'ordine.
        rif, rif2 = self._prenota_paga(), self._prenota_paga()
        self._solo_il_cas(rif)
        self._solo_il_cas(rif2)
        fc = self.sis.finanza
        vera, chiamate = fc.processa_penale, []

        def _la_prima_esplode(**kw):
            chiamate.append(kw.get("riferimento"))
            if len(chiamate) == 1:
                raise sqlite3.OperationalError("database is locked")    # il guasto vero (G18)
            return vera(**kw)
        with mock.patch.object(fc, "processa_penale", side_effect=_la_prima_esplode), \
                self.assertLogs("core_auto.server", level="WARNING") as registro:
            self._sweep()
        self.assertEqual(2, len(chiamate), "il guasto della prima ferma la ripresa delle altre")
        self.assertEqual({rif, rif2}, set(chiamate))
        self.assertEqual(1, len(self._note_debito(chiamate[1])), "la seconda nota non e' nata")
        tracce = [r for r in registro.records
                  if r.levelname == "ERROR" and "codice: ripresa_fallita" in r.getMessage()]
        self.assertEqual(1, len(tracce), [r.getMessage() for r in registro.records])
        ei = tracce[0].exc_info
        self.assertTrue(isinstance(ei, tuple) and ei[0] is sqlite3.OperationalError,
                        "il guasto della ripresa non lascia la sua traccia: %r" % (ei,))
        self.assertIn(fase83_server._rif_per_registro(chiamate[0]), tracce[0].getMessage(),
                      "l'allarme non dice QUALE prenotazione e' rimasta indietro (ferrea 9)")


class TestLeLettureDellaRipresaDellaCancellazione(unittest.TestCase):
    """VOCE 137: le due letture con cui lo sweeper decide se toccare una 'cancellata_host', ogni
    ramo da solo, con componenti finti -- anche gli stati che il flusso non produce (D19)."""

    class _Giornale:
        def __init__(self, note=(), debiti=None, eventi=()):
            self._note, self._debiti, self._eventi = list(note), dict(debiti or {}), set(eventi)
            self.chiesti = []

        def note_per_riferimento(self, rif):
            return list(self._note)

        def debiti_host(self, host):
            self.chiesti.append(host)
            return list(self._debiti.get(host, []))

        def esiste_evento(self, ev):
            return ev in self._eventi

    def test_la_penale_e_finita_solo_con_la_riga_del_debito_della_sua_nota(self):
        G, finita = self._Giornale, fase83_server._penale_finita
        nd = {"tipo": "debito", "nota_id": "ND-1", "soggetto": "host:demo", "storno_di": None}
        g = G([nd], {"demo": [{"debito_id": "ND-1"}]})
        self.assertIs(True, finita(g, "R"))
        self.assertEqual(["demo"], g.chiesti, "il debito si cerca fra quelli dell'host della nota")
        self.assertIs(False, finita(G([nd], {"demo": [{"debito_id": "ND-9"}]}), "R"))
        self.assertIs(False, finita(G([], {"demo": [{"debito_id": "ND-1"}]}), "R"))
        nc = {"tipo": "credito", "nota_id": "NC-1", "soggetto": "host:demo", "storno_di": None}
        self.assertIs(False, finita(G([nc], {"demo": [{"debito_id": "NC-1"}]}), "R"))
        storno = dict(nd, storno_di="NC-0")
        self.assertIs(False, finita(G([storno], {"demo": [{"debito_id": "ND-1"}]}), "R"))

    def test_una_cancellazione_e_a_meta_solo_se_si_vede_un_effetto_mancante(self):
        import types
        a_meta = fase83_server._cancellazione_host_a_meta

        def sis(payout, garanzia, finanza):
            return types.SimpleNamespace(payout=payout, garanzia=garanzia, finanza=finanza)

        def componente(metodo, valore):
            m = mock.Mock()
            getattr(m, metodo).return_value = valore
            return m
        pd_c, pd_v = componente("info", {"stato": "maturato"}), componente("info", None)
        gz_a = componente("stato", {"stato": "in_garanzia"})
        gz_c = componente("stato", {"stato": "annullato"})
        gz_n = componente("stato", None)
        g_si, g_no = self._Giornale(eventi={"rimborso:R"}), self._Giornale()
        nessuno = {"corpo_json": "{}"}
        aperto = {"corpo_json": json.dumps({"blocco_pi": "pi_x"})}
        incassato = {"corpo_json": json.dumps({"blocco_pi": "pi_x", "blocco_incassato_ts": 5})}
        casi = [
            ("tutto finito", sis(pd_v, gz_c, g_si), nessuno, True, 100, False),
            ("bonifico ancora li'", sis(pd_c, gz_c, g_si), nessuno, True, 100, True),
            ("garanzia aperta", sis(pd_v, gz_a, g_si), nessuno, True, 100, True),
            ("soldi entrati senza riga", sis(pd_v, gz_c, g_no), nessuno, True, 100, True),
            ("non pagata", sis(pd_v, gz_c, g_no), nessuno, False, 100, False),
            ("pagata a zero", sis(pd_v, gz_c, g_no), nessuno, True, 0, False),
            ("senza giornale", sis(pd_v, gz_c, None), nessuno, True, 100, False),
            ("blocco aperto", sis(pd_v, gz_c, g_no), aperto, True, 100, False),
            ("blocco incassato", sis(pd_v, gz_c, g_no), incassato, True, 100, True),
            ("componenti assenti", sis(None, None, g_si), nessuno, True, 100, False),
            ("garanzia illeggibile", sis(pd_v, gz_n, g_si), nessuno, True, 100, False),
        ]
        for nome, s, rec, pagata, guest, atteso in casi:
            with self.subTest(nome):
                self.assertIs(atteso, a_meta(s, rec, "R", pagata=pagata, guest=guest))


class _ConnectCheRifiutaLaPrima(_ConnectCheRicorda):
    """Come Stripe col saldo insufficiente: il PRIMO bonifico e' rifiutato con certezza (None), il
    payout resta 'maturato' e lo ritentano i giri. I successivi partono."""

    def __init__(self):
        super().__init__()
        self.rifiutati = []

    def trasferisci(self, acct, importo, valuta, rif):
        if not self.rifiutati:
            self.rifiutati.append((acct, importo, valuta, rif))
            return None
        return super().trasferisci(acct, importo, valuta, rif)


class TestUnBonificoTrattenutoNonPartePiu(_BancoDeiSoldiDelServer):
    """Voce 138 (a) (Kimi K12, rivista da PROTON il 25/10): dopo il rilascio della garanzia un
    chargeback della banca lascia la garanzia 'rilasciato' (`contesta` risponde stato_non_valido)
    e scrive 'trattenuto' SOLO sul payout. Il bonifico guardava solo 'in_transito'/'pagato': chi
    arrivava dopo con un elenco (il giro dei bonifici fermi, la verifica, i dati fiscali) pagava
    l'host coi soldi che la banca si riprende. Busta A1 di Claude (27/10): 'trattenuto' non paga
    MAI in automatico, nemmeno con la garanzia 'risolto' (la rotta dell'arbitro riscrive il
    bonifico 'maturato' prima di pagare; un 'trattenuto' con 'risolto' e' la riga vecchia della
    voce 144 o un chargeback arrivato dopo la divisione). I gemelli che devono restare verdi
    (l'arbitro paga la sua quota) sono `test_138a_gemello_MATURATO_con_la_garanzia_RISOLTA_paga_e_tace`
    e `TestUnaControversiaApertaFermaISoldi.test_F1_segnala_cancella_arbitro_e_l_host_collegato_RICEVE_la_sua_quota`."""

    def setUp(self):
        super().setUp()
        self.connect = _ConnectCheRifiutaLaPrima()
        self.sis.connect = self.connect

    def _rilasciata_e_ferma(self, slug, pi):
        self.pubblica(slug)
        b = self.prenota(slug, 10)
        rif = b["riferimento"]
        s, c = self.paga(rif, pi)
        _deve(s == 200, s, c)
        for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                 dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])
        _deve(self.connect.rifiutati and not self.connect.bonifici,
              "PREMESSA: il primo bonifico doveva essere RIFIUTATO", self.connect.rifiutati,
              self.connect.bonifici)
        _deve(self.sis.garanzia.stato(rif)["stato"] == "rilasciato", self.sis.garanzia.stato(rif))
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        return rif

    def test_138a_dopo_il_chargeback_un_bonifico_TRATTENUTO_non_parte_piu(self):
        rif = self._rilasciata_e_ferma("casa-t1", "pi_t1")
        s, c = self.contestazione("pi_t1", dp="dp_t1")
        _deve(s == 200, s, c)
        _deve(self.sis.payout.stato_di(rif) == "trattenuto",
              "PREMESSA: il chargeback doveva trattenere il bonifico", self.sis.payout.stato_di(rif))
        with self.ascolta() as righe:
            self.r._trasferisci_all_host(rif, int(self.sis.payout.info(rif)["minori"]))
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PARTITO SOTTO CHARGEBACK: payout 'trattenuto', garanzia "
                         "'rilasciato', partiti %r: la banca si riprende i soldi dell'ospite e "
                         "l'host li ha gia' avuti" % (self.connect.bonifici,))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))
        # ...e lo dice (Kimi K17, 138 a (c)): un bonifico fermo in silenzio non lo guarda nessuno
        self.assertTrue(self.errori_con(righe, "BONIFICO FERMATO", "codice: payout_trattenuto"),
                        "IL BONIFICO FERMATO NON LO DICE NESSUNO: manca l'allarme "
                        "payout_trattenuto %r" % (righe,))

    def test_138a_TRATTENUTO_con_la_garanzia_RISOLTA_la_riga_vecchia_NON_paga_e_grida(self):
        # Busta A1 di Claude (27/10), colpo 1 (i): la rotta dell'arbitro riscrive il bonifico
        # 'maturato' con la quota decisa prima di pagare, quindi un 'trattenuto' con la garanzia
        # 'risolto' nasce solo se quella riscrittura non e' avvenuta (voce 144: `pd.rimuovi` col
        # ritorno ignorato) e la riga e' quella VECCHIA, piena. Lo stato si costruisce a mano
        # (D19): il bonifico comanda l'importo del registro, quindi pagare qui pagherebbe il pieno.
        self.connect = _ConnectCheRicorda()
        self.sis.connect = self.connect
        self.pubblica("casa-t5")
        rif = self.prenota("casa-t5", 10)["riferimento"]
        s, c = self.paga(rif, "pi_t5")
        _deve(s == 200, s, c)
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia doveva poter diventare contestata")
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto") is True,
              "PREMESSA: il bonifico doveva fermarsi")
        pieno = int(self.sis.payout.info(rif)["minori"])
        _deve(self.sis.garanzia.risolvi(rif, rimborso_ospite_cents=pieno // 2).get("ok"),
              "PREMESSA: l'arbitro doveva dividere", self.sis.garanzia.stato(rif))
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(0 < quota < pieno, "PREMESSA: la quota dell'host e' meno della riga vecchia",
              quota, pieno)
        with self.ascolta() as righe:
            self.r._trasferisci_all_host(rif, quota)
        self.assertEqual([], self.connect.bonifici,
                         "LA RIGA VECCHIA 'trattenuto' E' PARTITA con la garanzia divisa: "
                         "decisi %d all'host, partiti %r" % (quota, self.connect.bonifici))
        self.assertTrue(self.errori_con(righe, "BONIFICO FERMATO", "codice: payout_trattenuto"),
                        "IL BONIFICO FERMATO NON LO DICE NESSUNO: manca l'allarme "
                        "payout_trattenuto %r" % (righe,))

    def test_138a_CHARGEBACK_DOPO_LA_DIVISIONE_DELL_ARBITRO_il_bonifico_non_parte(self):
        # Busta A1 di Claude (27/10), colpo 1 (ii): l'arbitro divide (garanzia 'risolto') e il
        # bonifico della quota e' rifiutato, resta 'maturato'. Poi la banca apre un chargeback:
        # `contesta` vale solo da 'in_garanzia' (risponde stato_non_valido) e il payout diventa
        # 'trattenuto'. Chi arriva dopo con l'elenco (giro dei bonifici fermi, verifica, dati
        # fiscali) non deve pagarlo: la banca puo' riprendersi i soldi dell'ospite.
        self.pubblica("casa-t6")
        rif = self.prenota("casa-t6", 10)["riferimento"]
        s, c = self.paga(rif, "pi_t6")
        _deve(s == 200, s, c)
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia doveva poter diventare contestata")
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto") is True,
              "PREMESSA: il bonifico doveva fermarsi")
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 50}, {"X-Admin-Key": "ak"})
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        _deve(self.connect.rifiutati and not self.connect.bonifici,
              "PREMESSA: il bonifico della quota doveva essere RIFIUTATO", self.connect.rifiutati,
              self.connect.bonifici)
        _deve(self.sis.garanzia.stato(rif)["stato"] == "risolto", self.sis.garanzia.stato(rif))
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        s, c = self.contestazione("pi_t6", dp="dp_t6")
        _deve(s == 200, s, c)
        _deve(self.sis.payout.stato_di(rif) == "trattenuto",
              "PREMESSA: il chargeback doveva trattenere il bonifico", self.sis.payout.stato_di(rif))
        with self.ascolta() as righe:
            self.r._trasferisci_all_host(rif, int(self.sis.payout.info(rif)["minori"]))
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PARTITO SOTTO CHARGEBACK dopo la divisione dell'arbitro: "
                         "payout 'trattenuto', garanzia 'risolto', partiti %r"
                         % (self.connect.bonifici,))
        self.assertTrue(self.errori_con(righe, "BONIFICO FERMATO", "codice: payout_trattenuto"),
                        "IL BONIFICO FERMATO NON LO DICE NESSUNO: manca l'allarme "
                        "payout_trattenuto %r" % (righe,))

    def test_138a_gemello_MATURATO_con_la_garanzia_RISOLTA_paga_e_tace(self):
        # ferrea 10: l'allarme qui sopra tace quando il bonifico parte davvero. La strada vera
        # dell'arbitro: riscrive il bonifico 'maturato' con la quota e lo paga.
        self.connect = _ConnectCheRicorda()
        self.sis.connect = self.connect
        self.pubblica("casa-t7")
        rif = self.prenota("casa-t7", 10)["riferimento"]
        s, c = self.paga(rif, "pi_t7")
        _deve(s == 200, s, c)
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia doveva poter diventare contestata")
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto") is True,
              "PREMESSA: il bonifico doveva fermarsi")
        with self.ascolta() as righe:
            s, c = self.g("POST", "/api/admin/controversia/risolvi",
                          {"riferimento": rif, "percentuale_ospite": 50}, {"X-Admin-Key": "ak"})
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        self.assertEqual([("acct_banco", quota, "EUR", rif)], self.connect.bonifici,
                         "la quota decisa dall'arbitro non e' partita")
        self.assertEqual([], self.errori_con(righe, "payout_trattenuto"),
                         "FALSO ALLARME: il bonifico e' partito e il registro dice fermato")

    def test_138a_il_giro_dei_bonifici_fermi_con_l_elenco_VECCHIO_non_paga(self):
        rif = self._rilasciata_e_ferma("casa-t2", "pi_t2")
        vero_tutti = self.sis.payout.tutti

        def tutti_poi_chargeback(*a, **k):
            elenco = vero_tutti(*a, **k)
            _deve(any(r["prenotazione_id"] == rif for r in elenco),
                  "PREMESSA: il bonifico fermo doveva essere nell'elenco del giro", elenco)
            s, c = self.contestazione("pi_t2", dp="dp_t2")      # arriva MENTRE il giro lavora
            _deve(s == 200, s, c)
            return elenco
        self.sis.payout.tutti = tutti_poi_chargeback
        with self.ascolta() as righe:
            self.r._ritenta_bonifici_fermi()
        self.assertEqual([], self.connect.bonifici,
                         "IL GIRO ORARIO HA PAGATO UN BONIFICO SOTTO CHARGEBACK con l'elenco preso "
                         "prima: %r" % (self.connect.bonifici,))
        self.assertTrue(self.errori_con(righe, "BONIFICO FERMATO", "codice: payout_trattenuto"),
                        "IL GIRO HA SALTATO IL BONIFICO FERMATO IN SILENZIO: manca l'allarme "
                        "payout_trattenuto %r" % (righe,))

    def _a_mano(self, rif):
        return self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif},
                      {"X-Admin-Key": "ak"})

    def test_138a_LO_PAGO_IO_A_MANO_su_un_trattenuto_non_prende_in_carico(self):
        # GML compito 40: «il pulsante paga SEMPRE un 'trattenuto'». Il pulsante pretende un
        # bonifico 'maturato' PRIMA di chiamare il bonifico (`_admin_pagato_a_mano`, sotto
        # `_BONIFICI_LOCK`): questa prova lo tiene fermo li'.
        self.connect.bonifico_di = lambda acct, rif: {"ok": True, "bonifico": None}
        rif = self._rilasciata_e_ferma("casa-t3", "pi_t3")
        s, c = self.contestazione("pi_t3", dp="dp_t3")
        _deve(s == 200, s, c)
        _deve(self.sis.payout.stato_di(rif) == "trattenuto",
              "PREMESSA: il chargeback doveva trattenere il bonifico", self.sis.payout.stato_di(rif))
        s, c = self._a_mano(rif)
        self.assertEqual((409, "non_da_pagare", "trattenuto"),
                         (s, (c or {}).get("errore"), (c or {}).get("stato")),
                         "«LO PAGO IO A MANO» HA PRESO IN CARICO UN BONIFICO TRATTENUTO PER "
                         "CONTESTAZIONE: %s %r" % (s, c))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))
        self.assertEqual([], [m for m in self.sis.finanza.movimenti(rif)
                              if m.get("tipo") == "payout_host"])

    def test_138a_gemello_LO_PAGO_IO_A_MANO_su_un_maturato_rifiutato_prende_in_carico(self):
        # senza contestazione lo stesso banco si prende in carico: il 409 qui sopra non viene
        # da un banco che non sa pagare a mano
        self.connect.bonifico_di = lambda acct, rif: {"ok": True, "bonifico": None}
        rif = self._rilasciata_e_ferma("casa-t4", "pi_t4")
        s, c = self._a_mano(rif)
        self.assertEqual((200, "preso_in_carico"), (s, (c or {}).get("stato")), c)
        self.assertEqual("in_transito", self.sis.payout.stato_di(rif))


class TestIlChargebackDuranteIlBonificoNonMente(_BancoDeiSoldiDelServer):
    """Voce 138 (b): `_contestazione_carta` scriveva 'trattenuto' FUORI da `_BONIFICI_LOCK`, mentre
    il bonifico aveva gia' letto stato e importo: il registro diceva «garanzia_fermata» e il
    bonifico partiva subito dopo. Aggancio deterministico, niente fortuna dei thread: il chargeback
    parte da un ALTRO thread nel punto in cui il bonifico ha letto tutto e sta per chiedere a
    Stripe. Col lucchetto il chargeback aspetta, trova 'in_transito' e lo dice."""

    def test_138b_il_chargeback_in_mezzo_al_bonifico_dice_bonifico_gia_partito(self):
        self.pubblica("casa-g138b")
        b = self.prenota("casa-g138b", 10)
        rif = b["riferimento"]
        s, c = self.paga(rif, "pi_g138b")
        _deve(s == 200, s, c)
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        fili = []

        def addebito_col_chargeback_in_mezzo(rec):
            f = threading.Thread(target=lambda: self.contestazione("pi_g138b", dp="dp_g138b"))
            fili.append(f)
            f.start()
            f.join(2)            # col lucchetto il chargeback resta fermo: si prosegue dopo 2 s
            return ""
        self.r._addebito_del_pagamento = addebito_col_chargeback_in_mezzo
        with self.ascolta() as righe:
            for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                     dettagli=True) or []:
                self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])
            for f in fili:
                f.join(10)
        _deve(fili and not any(f.is_alive() for f in fili), "PREMESSA: il chargeback doveva finire")
        _deve(len(self.connect.bonifici) == 1, "PREMESSA: il bonifico aveva gia' deciso, deve partire",
              self.connect.bonifici)
        self.assertEqual([], self.errori_con(righe, "garanzia_fermata", "dp_g138b"),
                         "IL REGISTRO MENTE: dice la garanzia fermata e il bonifico e' partito %r"
                         % (self.connect.bonifici,))
        self.assertTrue(self.errori_con(righe, "codice: chargeback", "sottocodice: "
                                        "bonifico_gia_partito", "dp_g138b", "bonifico: in_transito"),
                        "il chargeback su un bonifico partito non lo dice: %r" % (righe,))
        # Kimi K17, 138 b (a): anche lo stato FINALE. Il bonifico e' partito: il registro resta
        # 'in_transito', non torna 'trattenuto' come se i soldi fossero ancora qui
        self.assertEqual("in_transito", self.sis.payout.stato_di(rif),
                         "IL REGISTRO DEI BONIFICI MENTE: il bonifico e' partito %r e il chargeback "
                         "l'ha riscritto" % (self.connect.bonifici,))


class TestIlRimborsoAdminNonCorreColBonifico(_BancoDeiSoldiDelServer):
    """Voce 142 (PROTON, 25/10): `_admin_rimborso` non prendeva `_BONIFICI_LOCK`. Il freno della
    garanzia gia' divisa guardava PRIMA dei passi lenti; se il giro orario rilasciava la garanzia e
    leggeva l'importo nel mezzo, il rimborso toglieva il payout, `gz.annulla` falliva in silenzio
    e i soldi partivano a tutti e due. Aggancio deterministico: il giro parte da un altro thread
    subito DOPO il freno (al rilascio delle date) e il rimborso aspetta che il bonifico abbia letto."""

    def test_142_rimborso_admin_e_bonifico_insieme_MAI_tutti_e_due(self):
        slug = "casa-g142"
        self.pubblica(slug)
        b = self.prenota(slug, 10)
        rif = b["riferimento"]
        s, c = self.paga(rif, "pi_g142")
        _deve(s == 200, s, c)
        _deve(self.sis.garanzia.stato(rif)["stato"] == "in_garanzia", self.sis.garanzia.stato(rif))
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        _deve(self.connect.bonifici == [], self.connect.bonifici)
        incassato = sum(int(m["importo_cents"]) for m in self.incassi(rif))
        _deve(incassato > 0, "PREMESSA: l'incasso doveva essere nel giornale", self.incassi(rif))
        chiesti = []

        def rimborsa(pi, importo, chiave):
            chiesti.append((pi, importo, chiave))
            return {"ok": True, "id": "re_g142", "motivo": "succeeded"}
        self.sis.stripe.rimborsa = rimborsa
        letto, fatto = threading.Event(), threading.Event()

        def rimborsata(r):
            return (self.sis.pagamenti_pendenti.info(r) or {}).get("stato") in ("rimborsato",
                                                                               "cancellata_host")

        def giro_orario():       # la stessa forma del giro della garanzia del server
            for x in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                     dettagli=True, salta_se=rimborsata) or []:
                self.r._trasferisci_all_host(x["prenotazione_id"], x["host_riceve_cents"])
        filo = threading.Thread(target=giro_orario)
        vero_rilascia = self.sis.inventario.rilascia

        def rilascia_col_giro_in_mezzo(*a, **k):      # subito DOPO il freno della garanzia
            if filo.ident is None:
                filo.start()
                letto.wait(2)    # col lucchetto il bonifico non arriva a leggere: si prosegue dopo 2 s
            return vero_rilascia(*a, **k)
        self.sis.inventario.rilascia = rilascia_col_giro_in_mezzo

        def addebito(rec):       # il bonifico ha GIA' letto stato e importo
            letto.set()
            fatto.wait(2)
            return ""
        self.r._addebito_del_pagamento = addebito
        idem = self.sis.firma.decodifica(b["voucher_token"]).get("idem_key", "")
        s, c = self.g("POST", "/api/admin/rimborso",
                      {"alloggio_id": slug, "check_in": _fra(10), "check_out": _fra(12),
                       "idem_key": idem}, {"X-Admin-Key": "ak"})
        fatto.set()
        filo.join(10)
        _deve(filo.ident is not None and not filo.is_alive(),
              "PREMESSA: il giro orario doveva girare e finire")
        self.assertFalse(chiesti and self.connect.bonifici,
                         "OSPITE RIMBORSATO E HOST PAGATO: rimborso chiesto a Stripe %r e bonifico %r "
                         "sulla stessa prenotazione (risposta dell'admin %s %r): perdiamo l'intero "
                         "bonifico" % (chiesti, self.connect.bonifici, s, c))
        # Kimi K17, 142 (a): «non tutti e due» passa anche con NESSUN rimborso e l'host pagato
        # (date liberate, prenotazione che resta in piedi). Qui il rimborso tiene il lucchetto
        # prima che il giro parta, quindi il bonifico non puo' vincere: si pretende l'unico esito.
        self.assertEqual((200, "rimborsato", True, [("pi_g142", incassato, "rimborso:" + rif)], []),
                         (s, (c or {}).get("stato"),
                          str((c or {}).get("rimborso_stripe") or "").startswith("eseguito"),
                          chiesti, self.connect.bonifici),
                         "IL RIMBORSO DELL'ADMIN NON E' ANDATO IN FONDO: risposta %s %r, rimborsi "
                         "chiesti %r, bonifici %r" % (s, c, chiesti, self.connect.bonifici))


class TestLaPenaleNonSiPrendeDaUnBonificoGiaPartito(_BancoDeiSoldiDelServer):
    """Voce 139 (Kimi K12 + D-B1-7, PROTON 25-26/10): `processa_penale` legge i payout 'maturato'
    dell'host e poi li riduce o li toglie. Due strade per prendere la penale da soldi che non ci
    sono piu':
    (a) il bonifico di B ha gia' letto l'importo pieno e sta parlando con Stripe: nel registro B
        e' ancora 'maturato' ('in_transito' arriva solo dopo la risposta). La chiude il lucchetto
        dei bonifici intorno alla penale (voce 137);
    (b) B cambia FUORI dal lucchetto mentre la penale gira (l'ospite di B apre una contestazione,
        `_garanzia_contesta`): `imposta_importo`/`rimuovi` lo riducevano senza guardare se era
        ancora 'maturato'. L'aggancio di (b) sta su `imposta_importo`/`rimuovi` (il momento esatto
        della compensazione), non su `elenca`, che altre letture chiamano prima."""

    def _il_debito_e_la_penale_INTERA(self, rif_a):
        # Kimi K17, 139 (a): «c'e' un debito» non basta, il residuo dev'essere la penale intera e
        # la compensazione netta su TUTTI i bonifici zero (in queste gare nessun soldo dell'host
        # era davvero compensabile)
        nd = [n for n in self.sis.finanza.note_per_riferimento(rif_a) if n.get("tipo") == "debito"]
        _deve(len(nd) == 1, "PREMESSA: serve UNA nota di debito della penale", nd)
        mov = self.sis.finanza.movimenti(rif_a)
        netto = (sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "penale_offset")
                 - sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "storno"
                       and str(m["evento_id"]).startswith("storno-offset:")))
        debiti = [(d["riferimento"], int(d["residuo_cents"]), d["stato"])
                  for d in self.sis.finanza.debiti_host(self.hid)]
        self.assertEqual((0, [(rif_a, int(nd[0]["importo_cents"]), "aperto")]), (netto, debiti),
                         "IL DEBITO DELLA PENALE NON E' INTERO: penale %d, compensato %d, debiti %r"
                         % (int(nd[0]["importo_cents"]), netto, debiti))

    def _penale_con_B_fermato_nel_mezzo(self, sigla, minori_b=None):
        """(b): l'host cancella A mentre la compensazione sta per toccare B, che l'ospite di B
        ferma proprio in quel momento. Ritorna (rif_a, rif_b, importo di B quando e' stato
        fermato). `minori_b` rimpicciolisce B prima (D19): la compensazione lo toglie tutto."""
        self.pubblica("casa-b" + sigla)
        self.pubblica("casa-a" + sigla)
        rif_b = self.prenota("casa-b" + sigla, 10)["riferimento"]
        s, c = self.paga(rif_b, "pi_b" + sigla)
        _deve(s == 200, s, c)
        rif_a = self.prenota("casa-a" + sigla, 10)["riferimento"]
        s, c = self.paga(rif_a, "pi_a" + sigla)
        _deve(s == 200, s, c)
        _deve(self.sis.payout.stato_di(rif_b) == "maturato", self.sis.payout.stato_di(rif_b))
        if minori_b is not None:
            _deve(self.sis.payout.imposta_importo(rif_b, minori_b) is True,
                  "PREMESSA: B doveva rimpicciolire")
        fermati = []

        def fermato_prima(vero):
            def f(pid, *a, **k):
                if pid == rif_b and not fermati:   # l'ospite di B apre una contestazione proprio ora
                    fermati.append(int(self.sis.payout.info(rif_b)["minori"]))
                    _deve(self.sis.payout.aggiorna_stato(rif_b, "trattenuto") is True,
                          "PREMESSA: B doveva poter essere fermato")
                return vero(pid, *a, **k)
            return f
        self.sis.payout.imposta_importo = fermato_prima(self.sis.payout.imposta_importo)
        self.sis.payout.rimuovi = fermato_prima(self.sis.payout.rimuovi)
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif_a},
                      {"X-Host-Token": self.tok})
        _deve(s == 200, "PREMESSA: l'host doveva poter cancellare", s, c)
        _deve(self.sis.finanza.note_per_riferimento(rif_a),
              "PREMESSA: serve la nota di debito della penale")
        _deve(fermati, "PREMESSA: la compensazione doveva toccare B")
        return rif_a, rif_b, fermati[0]

    def _B_non_compensato(self, rif_a, rif_b, fermato):
        mov = self.sis.finanza.movimenti(rif_a)
        off = sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "penale_offset"
                  and str(m["evento_id"]).endswith(":" + rif_b))
        sto = sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "storno"
                  and str(m["evento_id"]).startswith("storno-offset:")
                  and str(m["evento_id"]).endswith(":" + rif_b))
        self.assertEqual(0, off - sto,
                         "PENALE PRESA DA UN BONIFICO FERMATO PER CONTESTAZIONE: B era trattenuto "
                         "con %d e il giornale dice compensati %d" % (fermato, off - sto))
        self.assertEqual(("trattenuto", fermato),
                         (self.sis.payout.stato_di(rif_b), int(self.sis.payout.info(rif_b)["minori"])),
                         "IL BONIFICO FERMATO DI B E' STATO RIDOTTO DALLA PENALE")

    def test_139_la_compensazione_su_un_payout_FERMATO_nel_frattempo_non_conta(self):
        rif_a, rif_b, fermato = self._penale_con_B_fermato_nel_mezzo("139")
        self._B_non_compensato(rif_a, rif_b, fermato)
        self._il_debito_e_la_penale_INTERA(rif_a)

    def test_139_b_bis_B_PIU_PICCOLO_della_penale_fermato_il_debito_resta_INTERO(self):
        # B copre solo una parte della penale: la compensazione lo toglie (`rimuovi`) e il resto
        # va in debito. Qui un residuo ridotto per un compenso mai avvenuto resta 'aperto', e
        # «c'e' un debito» non lo vede (Kimi K17, 139 (a))
        rif_a, rif_b, fermato = self._penale_con_B_fermato_nel_mezzo("139p", minori_b=100)
        _deve(fermato == 100, "PREMESSA: B doveva valere 100 quando e' stato fermato", fermato)
        self._B_non_compensato(rif_a, rif_b, fermato)
        self._il_debito_e_la_penale_INTERA(rif_a)

    def test_139_la_penale_aspetta_il_bonifico_che_sta_partendo(self):
        # (a): A arriva fra 50 giorni, cosi' il rilascio a +40 giorni sblocca solo B (`pubblica`
        # apre il calendario fino a 60)
        self.pubblica("casa-b139l")
        self.pubblica("casa-a139l")
        rif_b = self.prenota("casa-b139l", 10)["riferimento"]
        s, c = self.paga(rif_b, "pi_b139l")
        _deve(s == 200, s, c)
        rif_a = self.prenota("casa-a139l", 50)["riferimento"]
        s, c = self.paga(rif_a, "pi_a139l")
        _deve(s == 200, s, c)
        pieno = int(self.sis.payout.info(rif_b)["minori"])
        fili, esiti = [], []

        def addebito_con_la_cancellazione_in_mezzo(rec):     # B ha GIA' letto l'importo pieno
            f = threading.Thread(target=lambda: esiti.append(self.g(
                "POST", "/api/host/cancella", {"riferimento": rif_a}, {"X-Host-Token": self.tok})))
            fili.append(f)
            f.start()
            f.join(2)            # col lucchetto la penale aspetta: si prosegue dopo 2 s
            return ""
        self.r._addebito_del_pagamento = addebito_con_la_cancellazione_in_mezzo
        for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                 dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])
        for f in fili:
            f.join(10)
        _deve(fili and not any(f.is_alive() for f in fili), "PREMESSA: la cancellazione doveva finire")
        _deve(esiti and esiti[0][0] == 200, "PREMESSA: l'host doveva poter cancellare", esiti)
        _deve([x[1] for x in self.connect.bonifici if x[3] == rif_b] == [pieno],
              "PREMESSA: il bonifico di B doveva partire pieno", self.connect.bonifici)
        mov = self.sis.finanza.movimenti(rif_a)
        off = sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "penale_offset"
                  and str(m["evento_id"]).endswith(":" + rif_b))
        sto = sum(int(m["importo_cents"]) for m in mov if m["tipo"] == "storno"
                  and str(m["evento_id"]).startswith("storno-offset:")
                  and str(m["evento_id"]).endswith(":" + rif_b))
        self.assertEqual(0, off - sto,
                         "PENALE PRESA DA UN BONIFICO CHE STAVA PARTENDO: Stripe ha mandato %d e il "
                         "giornale dice compensati %d" % (pieno, off - sto))
        self._il_debito_e_la_penale_INTERA(rif_a)


class TestLaCancellazioneDellOspiteNonCorreColBonifico(_BancoDeiSoldiDelServer):
    """Voce 174 (Claude e PROTON 26/10, gemella della 142). Il GIORNO D'ARRIVO, dalle 15:00 locali
    a mezzanotte, l'ospite puo' sia premere «tutto ok» (`_garanzia_conferma`: rilascia la garanzia
    e fa partire il bonifico, FUORI da `_BONIFICI_LOCK`) sia cancellare (`_cancella_prenotazione`:
    il freno della garanzia si guarda UNA volta, all'inizio e fuori dal lucchetto). Premuti
    insieme (doppio clic, due schede, o ospite e host d'accordo):
    · il «tutto ok» arriva fra la rilettura della garanzia e `chiudi_proporzionale`: il passaggio
      di stato fallisce, il rimborso resta al 50% e `_payout_trattieni` toglie il payout mentre il
      bonifico, che ha gia' letto l'importo pieno, parla con Stripe: soldi a tutti e due;
    · il «tutto ok» arriva prima della rilettura: il tetto di cassa taglia il rimborso, ma il
      registro dei bonifici perde la riga di un bonifico partito;
    · la cancellazione dell'HOST (nessun freno sull'ora, solo quello della garanzia) col «tutto
      ok» in mezzo: ospite al 100% e host pagato per intero.
    Lo sblocco automatico NON e' il compagno dell'ospite: arriva 24 ore dopo l'arrivo, quando
    l'ospite non cancella piu' (la prima prova del 26/10 lo usava: un'ora che non capita).
    L'ora delle prove e' l'arrivo letto dalla garanzia piu' 3 ore; le premesse dicono che a
    quell'ora valgono sia il «tutto ok» sia la cancellazione, non chi vince."""

    def _arrivato_oggi(self, slug, pi):
        """Prenotata per oggi e pagata, flessibile (nel giorno d'arrivo all'ospite torna il 50%).
        Ritorna il voucher, il bonifico pieno, quanto ha pagato l'ospite e l'ora delle prove."""
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        self.pubblica(slug, "flessibile")
        b = self.prenota(slug, 0)
        rif = b["riferimento"]
        s, c = self.paga(rif, pi)
        _deve(s == 200, s, c)
        _deve((self.sis.payout.stato_di(rif), self.sis.garanzia.stato(rif)["stato"])
              == ("maturato", "in_garanzia"), "PREMESSA: bonifico pronto e garanzia aperta",
              self.sis.payout.stato_di(rif), self.sis.garanzia.stato(rif))
        v = self.sis.firma.decodifica(b["voucher_token"])
        ora = (int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"])
               - FINESTRA_ORE_DEFAULT * 3600 + 3 * 3600)
        with mock.patch("time.time", return_value=float(ora)):
            _deve(self.r._fuori_dalla_finestra(self.sis.garanzia, rif,
                                               {"voucher_token": b["voucher_token"]}) == "",
                  "PREMESSA: a quell'ora il «tutto ok» vale")
        _deve(ora < self.sis.concierge._fine_giorno_arrivo(v["alloggio_id"], v["check_in"]),
              "PREMESSA: a quell'ora l'ospite puo' ancora cancellare")
        return b, int(self.sis.payout.info(rif)["minori"]), int(v["prezzo_guest_cents"]), ora

    def _prima_di(self, oggetto, nome, premi):
        vero = getattr(oggetto, nome)

        def f(*a, **k):
            premi()
            return vero(*a, **k)
        setattr(oggetto, nome, f)

    def _insieme(self, b, ora, aggancia, cancella):
        """La cancellazione (`cancella`) a quell'ora; dentro, `aggancia` fa partire il «tutto ok» in
        un filo e aspetta che il bonifico abbia letto l'importo; il bonifico aspetta che la
        cancellazione finisca. `date.today()` non si ferma: i giorni all'arrivo restano 0 anche a
        cavallo della mezzanotte, perche' sotto zero contano zero."""
        letto, fatto = threading.Event(), threading.Event()
        fili, tutto_ok = [], []

        def premi_tutto_ok():
            if not fili:
                f = threading.Thread(target=lambda: tutto_ok.append(self.g(
                    "POST", "/api/garanzia/conferma", {"voucher_token": b["voucher_token"]})))
                fili.append(f)
                f.start()
                letto.wait(2)    # col lucchetto il «tutto ok» resta fermo: si prosegue dopo 2 s

        def addebito(rec):       # il bonifico ha GIA' letto stato e importo
            letto.set()
            fatto.wait(2)
            return ""
        self.r._addebito_del_pagamento = addebito
        aggancia(premi_tutto_ok)
        with mock.patch.object(fase59_concierge, "time", time), \
                mock.patch("time.time", return_value=float(ora)):
            s, c = cancella()
            fatto.set()
            for f in fili:
                f.join(10)
        _deve(fili and not any(f.is_alive() for f in fili),
              "PREMESSA: il «tutto ok» doveva partire durante la cancellazione e finire")
        _deve(tutto_ok and (tutto_ok[0][1] or {}).get("errore") not in ("non_ancora_arrivato",
                                                                           "finestra_chiusa"),
              "PREMESSA: il «tutto ok» doveva cadere nella sua finestra", tutto_ok)
        return (s, c), tutto_ok[0]

    def _soldi_usciti(self, rif):
        rimborsi = [int(m["importo_cents"]) for m in self.sis.finanza.movimenti(rif)
                    if m.get("tipo") == "rimborso"]
        return rimborsi, [x[1] for x in self.connect.bonifici if x[3] == rif]

    def _cancella_ospite(self, b):
        return lambda: self.g("POST", "/api/concierge/cancella",
                              {"voucher_token": b["voucher_token"]})

    def test_174_tutto_ok_e_cancella_insieme_il_giorno_d_arrivo_MAI_soldi_a_tutti_e_due(self):
        b, pieno, pagato, ora = self._arrivato_oggi("casa-g174", "pi_g174")
        (s, c), ok = self._insieme(
            b, ora, lambda premi: self._prima_di(self.sis.garanzia, "chiudi_proporzionale", premi),
            self._cancella_ospite(b))
        rimborsi, pagati = self._soldi_usciti(b["riferimento"])
        self.assertLessEqual(sum(rimborsi) + sum(pagati), pagato,
                             "PERDITA %d: l'ospite ha pagato %d, gli si devono %r e all'host sono "
                             "partiti %r (pieno %d), payout ora %r; cancellazione %s %r, «tutto ok» %r"
                             % (sum(rimborsi) + sum(pagati) - pagato, pagato, rimborsi, pagati,
                                pieno, self.sis.payout.info(b["riferimento"]), s, c, ok))
        # ...e l'host non perde la sua parte: se vince la cancellazione al 50%, la quota della penale
        # e' sua e parte (senza il «tutto ok» sotto il lucchetto il rilascio rubava la divisione)
        self.assertTrue(s != 200 or sum(pagati) > 0,
                        "L'HOST PERDE LA SUA QUOTA DELLA PENALE: cancellazione %s (rimborso %r) e "
                        "all'host non e' partito niente (%r); garanzia %r, «tutto ok» %r"
                        % (s, rimborsi, pagati, self.sis.garanzia.stato(b["riferimento"]), ok))

    def test_174_gemella_tutto_ok_prima_della_rilettura_il_registro_non_perde_il_bonifico(self):
        b, pieno, pagato, ora = self._arrivato_oggi("casa-w174", "pi_w174")
        (s, c), ok = self._insieme(
            b, ora, lambda premi: self._prima_di(self.sis.inventario, "rilascia", premi),
            self._cancella_ospite(b))
        rif = b["riferimento"]
        uscite = [int(m["importo_cents"]) for m in self.sis.finanza.movimenti(rif)
                  if m.get("tipo") == "payout_host"]
        _deve(uscite, "PREMESSA: un bonifico all'host doveva partire", s, c, ok)
        riga = self.sis.payout.info(rif) or {}
        self.assertEqual((sum(uscite), True),
                         (int(riga.get("minori") or 0), riga.get("stato") in ("in_transito", "pagato")),
                         "IL REGISTRO DEI BONIFICI HA PERSO UN BONIFICO PARTITO: il giornale dice "
                         "partiti %r, il registro ha %r; cancellazione %s %r, «tutto ok» %r"
                         % (uscite, self.sis.payout.info(rif), s, c, ok))

    def test_174_host_cancella_col_tutto_ok_in_mezzo_MAI_soldi_a_tutti_e_due(self):
        b, pieno, pagato, ora = self._arrivato_oggi("casa-h174", "pi_h174")
        (s, c), ok = self._insieme(
            b, ora,
            lambda premi: self._prima_di(self.sis.pagamenti_pendenti, "marca_cancellata_host", premi),
            lambda: self.g("POST", "/api/host/cancella", {"riferimento": b["riferimento"]},
                           {"X-Host-Token": self.tok}))
        rimborsi, pagati = self._soldi_usciti(b["riferimento"])
        self.assertLessEqual(sum(rimborsi) + sum(pagati), pagato,
                             "PERDITA %d (cancellazione dell'HOST): l'ospite ha pagato %d, gli si "
                             "devono %r e all'host sono partiti %r (pieno %d), payout ora %r; "
                             "cancellazione %s %r, «tutto ok» %r"
                             % (sum(rimborsi) + sum(pagati) - pagato, pagato, rimborsi, pagati,
                                pieno, self.sis.payout.info(b["riferimento"]), s, c, ok))

    def test_174_host_cancella_mentre_il_giro_orario_sblocca_MAI_soldi_a_tutti_e_due(self):
        # il secondo compagno dell'host: nessun freno sull'ora, quindi l'host cancella anche DOPO lo
        # sblocco, proprio mentre il giro orario della garanzia rilascia e fa partire il bonifico
        b, pieno, pagato, _ora = self._arrivato_oggi("casa-hs174", "pi_hs174")
        rif = b["riferimento"]
        ora = int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"]) + 60
        letto, fatto = threading.Event(), threading.Event()
        fili = []

        def rimborsata(r):       # lo stesso `salta_se` del giro della garanzia del server
            return (self.sis.pagamenti_pendenti.info(r) or {}).get("stato") in ("rimborsato",
                                                                               "cancellata_host")

        def giro_orario():
            for x in self.sis.garanzia.auto_rilascia(ora_ts=ora, dettagli=True,
                                                     salta_se=rimborsata) or []:
                self.r._trasferisci_all_host(x["prenotazione_id"], x["host_riceve_cents"])

        def premi_giro():
            if not fili:
                f = threading.Thread(target=giro_orario)
                fili.append(f)
                f.start()
                letto.wait(2)    # col lucchetto il giro resta fermo: si prosegue dopo 2 s
        self._prima_di(self.sis.pagamenti_pendenti, "marca_cancellata_host", premi_giro)

        def addebito(rec):       # il bonifico ha GIA' letto stato e importo
            letto.set()
            fatto.wait(2)
            return ""
        self.r._addebito_del_pagamento = addebito
        with mock.patch("time.time", return_value=float(ora)):
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                          {"X-Host-Token": self.tok})
            fatto.set()
            for f in fili:
                f.join(10)
        _deve(fili and not any(f.is_alive() for f in fili),
              "PREMESSA: il giro orario doveva partire durante la cancellazione e finire")
        rimborsi, pagati = self._soldi_usciti(rif)
        self.assertLessEqual(sum(rimborsi) + sum(pagati), pagato,
                             "PERDITA %d (l'HOST cancella mentre il giro orario sblocca): l'ospite ha "
                             "pagato %d, gli si devono %r e all'host sono partiti %r (pieno %d), "
                             "payout ora %r, garanzia %r; cancellazione %s %r"
                             % (sum(rimborsi) + sum(pagati) - pagato, pagato, rimborsi, pagati, pieno,
                                self.sis.payout.info(rif), self.sis.garanzia.stato(rif).get("stato"),
                                s, c))

    def test_177_host_cancella_mentre_il_giro_sblocca_la_garanzia_non_resta_RILASCIATA(self):
        # VOCE 177 (PROTON 26/10), SOLO PROVA: la stessa gara qui sopra. I soldi sono a posto, ma
        # la garanzia rilasciata dal giro nel mezzo resta 'rilasciato' (all'host il pieno) su una
        # prenotazione 'cancellata_host' a cui l'host non ha avuto niente: il registro mente
        b, pieno, pagato, _ora = self._arrivato_oggi("casa-g177", "pi_g177")
        rif = b["riferimento"]
        ora = int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"]) + 60
        letto, fatto = threading.Event(), threading.Event()
        fili = []

        def giro_orario():       # il giro VERO della garanzia, quello che chiama il tick
            self.r._sblocca_garanzie_scadute(ora_ts=ora)

        def premi_giro():
            if not fili:
                f = threading.Thread(target=giro_orario)
                fili.append(f)
                f.start()
                letto.wait(2)    # col lucchetto il giro resta fermo: si prosegue dopo 2 s
        self._prima_di(self.sis.pagamenti_pendenti, "marca_cancellata_host", premi_giro)

        def addebito(rec):
            letto.set()
            fatto.wait(2)
            return ""
        self.r._addebito_del_pagamento = addebito
        with mock.patch("time.time", return_value=float(ora)):
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                          {"X-Host-Token": self.tok})
            fatto.set()
            for f in fili:
                f.join(10)
        _deve(fili and not any(f.is_alive() for f in fili),
              "PREMESSA: il giro orario doveva partire durante la cancellazione e finire")
        _deve(s == 200, "PREMESSA: l'host doveva poter cancellare", s, c)
        rimborsi, pagati = self._soldi_usciti(rif)
        _deve(pagati == [], "PREMESSA: all'host non doveva partire niente", pagati)
        st = self.sis.garanzia.stato(rif)
        self.assertNotEqual("rilasciato", st.get("stato"),
                            "IL REGISTRO DELLA GARANZIA MENTE: dice rilasciata all'host (%r) su una "
                            "prenotazione cancellata dall'host, bonifici %r, rimborsi %r, pendente %r"
                            % (st, pagati, rimborsi,
                               (self.sis.pagamenti_pendenti.info(rif) or {}).get("stato")))


class TestIlGiroVeroDellaGaranzia(_BancoDeiSoldiDelServer):
    """Voce 177 (PROTON 27/10): il giro orario della garanzia e' `_sblocca_garanzie_scadute`, che il
    tick di `avvia_server` chiama. La prova 177 lo esegue solo in gara con la cancellazione
    dell'host, dove trova la garanzia gia' annullata e non rilascia niente: queste lo fanno
    lavorare davvero. Nate dai mutanti del Giudice letti PRIMA del giro (`_sblocca_garanzie_scadute`
    e `_rimborsata`)."""

    DOPO = 40 * 86400       # oltre la finestra della garanzia di una prenotazione a 10 giorni

    def _pagata(self, slug, pi):
        self.pubblica(slug)
        rif = self.prenota(slug, 10)["riferimento"]
        s, c = self.paga(rif, pi)
        _deve(s == 200, s, c)
        _deve((self.sis.garanzia.stato(rif)["stato"], self.sis.payout.stato_di(rif))
              == ("in_garanzia", "maturato"), "PREMESSA: garanzia aperta e bonifico pronto",
              self.sis.garanzia.stato(rif), self.sis.payout.stato_di(rif))
        return rif

    def test_177a_dopo_la_finestra_il_giro_rilascia_e_paga_l_host_una_volta(self):
        rif = self._pagata("casa-gv-a", "pi_gv_a")
        pieno = int(self.sis.payout.info(rif)["minori"])
        self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + self.DOPO)
        self.assertEqual(("rilasciato", [("acct_banco", pieno, "EUR", rif)]),
                         (self.sis.garanzia.stato(rif)["stato"], self.connect.bonifici),
                         "IL GIRO DELLA GARANZIA NON RILASCIA O NON PAGA L'HOST: dopo la finestra "
                         "garanzia %r, bonifici %r" % (self.sis.garanzia.stato(rif),
                                                       self.connect.bonifici))

    def test_177b_una_RIMBORSATA_con_la_garanzia_ancora_aperta_non_paga_l_host(self):
        # D19: il rimborso doveva chiudere la garanzia e quel passo e' saltato (isolato). Lo stato
        # si costruisce a mano: pendente 'rimborsato', garanzia ancora 'in_garanzia'
        rif = self._pagata("casa-gv-b", "pi_gv_b")
        _deve(self.sis.pagamenti_pendenti.marca_da_rimborsare(rif) is True,
              "PREMESSA: la prenotazione doveva diventare 'rimborsato'")
        self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + self.DOPO)
        self.assertEqual(("annullato", []),
                         (self.sis.garanzia.stato(rif)["stato"], self.connect.bonifici),
                         "GARANZIA RILASCIATA ALL'HOST SU UNA PRENOTAZIONE RIMBORSATA: garanzia %r, "
                         "bonifici %r" % (self.sis.garanzia.stato(rif), self.connect.bonifici))

    def test_177c_se_i_pendenti_non_si_leggono_il_giro_rilascia_lo_stesso(self):
        # IL VERSO E' VOLUTO, non va «corretto»: la prevenzione e' FAIL-SAFE VERSO L'HOST (docstring
        # di `auto_rilascia` e di `_sblocca_garanzie_scadute`). In dubbio si rilascia: con
        # l'archivio dei pendenti giu' un host legittimo non resta senza soldi, e la rete a valle
        # e' il guardiano fase186. Saltare qui fermerebbe la garanzia di TUTTI gli host.
        rif = self._pagata("casa-gv-c", "pi_gv_c")

        def esplode(_rif):
            raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(self.sis.pagamenti_pendenti, "info", esplode):
            self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + self.DOPO)
        self.assertEqual("rilasciato", self.sis.garanzia.stato(rif)["stato"],
                         "UNA LETTURA FALLITA HA FERMATO LA GARANZIA DI UN HOST LEGITTIMO: %r"
                         % (self.sis.garanzia.stato(rif),))

    def test_177d_un_bonifico_che_esplode_nel_giro_lo_dice_con_la_traccia(self):
        self._pagata("casa-gv-d", "pi_gv_d")

        def esplode(_rif, _importo):
            raise RuntimeError("Connect giu'")
        self.r._trasferisci_all_host = esplode
        with self.ascolta() as righe:
            self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + self.DOPO)
        self.assertEqual(["WARNING:transfer su auto-rilascio fallito (ignorato) |exc_info:RuntimeError"],
                         self.avvisi_con(righe, "transfer su auto-rilascio fallito"),
                         "IL BONIFICO FALLITO NEL GIRO NON LO DICE (o senza la traccia): %r" % (righe,))

    def test_177e_una_garanzia_senza_auto_rilascia_esce_senza_errore(self):
        self.sis.garanzia = object()        # un sistema senza il registro della garanzia giusto
        self.assertIsNone(self.r._sblocca_garanzie_scadute(ora_ts=int(time.time()) + self.DOPO))
        self.assertEqual([], self.connect.bonifici)


class _OraVeraPerIlPreventivo:
    """Le prove del blocco sulla carta SPOSTATE qui da test_blocco_carta (27/10, PROTON): in questo
    file `setUpModule` ferma l'orologio di fase59 al 1 gennaio 2026, e la cancellazione dell'ospite
    lo usa per le 48 ore. Per tutta la prova fase59 rivede l'ora vera, come in test_blocco_carta:
    stesse prove, stesso mondo. (Nessun `test_` qui: non si raccoglie da sola.)"""

    def setUp(self):
        orologio = mock.patch.object(fase59_concierge, "time", time)
        orologio.start()
        self.addCleanup(orologio.stop)
        super().setUp()


class _StripeColBloccoCheRicordaIRimborsi(StripeColBlocco):
    """Il blocco sulla carta (`test_blocco_carta`), piu' la memoria dei rimborsi: cio' che il
    pulsante manda a Stripe, Stripe lo ridice a `rimborsi_di` (uno per chiave, come
    l'Idempotency-Key vera). Senza memoria la riga non potrebbe mai uscire «perche' lo dice
    Stripe». `rimborsi` resta l'elenco di cio' che il gateway HA RICEVUTO."""

    def __init__(self):
        super().__init__()
        self.fatti = {}

    def rimborsa(self, pi, importo, chiave):
        esito = super().rimborsa(pi, importo, chiave)
        if esito.get("ok"):              # solo un rimborso riuscito resta nella memoria di Stripe
            self.fatti.setdefault(chiave, (pi, int(importo)))
        return esito

    def rimborsi_di(self, pi):
        fatti = sum(i for p, i in self.fatti.values() if p == pi)
        return {"ok": True, "rimborsi": [], "rimborsato_cents": fatti, "motivo": ""}


class TestIlBloccoIncassatoSuUnaCancellazioneDellOspiteSiRestituisce(_OraVeraPerIlPreventivo,
                                                                     _BancoDelBlocco):
    """Voce 143, meta' 'rimborsato' (Claude; Kimi K13 4.2; PROTON P1-QUINQUIES, P2-BIS e il pacco
    del 26/10). L'ospite cancella, la riga del rimborso dovuto non nasce perche' i soldi sembrano
    solo AUTORIZZATI, e poi su Stripe risultano INCASSATI: nessuno la scriveva piu' e l'ospite non
    riaveva i suoi soldi. Due strade: (i) con la penale l'incasso riesce e poi la scrittura del
    blocco esplode; (ii) senza penale l'annullo non riesce, e poi il pagamento risulta incassato.
    SPOSTATE qui da test_blocco_carta (27/10): le righe che guardano stanno in fase83, e il Giudice
    per fase83 accende questo file, non quello (fuori dai suoi 8 occhi)."""

    def _giro(self, ora):
        from fase83_server import sweep_hold_una_passata
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            self.r._incassa_blocchi(ora_ts=int(ora))
            sweep_hold_una_passata(self.sis, self.r)
        return [r.getMessage() for r in reg.records if r.levelname == "ERROR"]

    def test_143_rimborsato_penale_incassata_poi_errore_la_riga_nasce(self):
        from unittest import mock
        rif, vt, tot = self.prenota("2027-04-10", "2027-04-12")
        _s, _c, pi = self.paga_bloccato(rif, tot)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: confermata col blocco")
        vero_segna = self.sis.pagamenti_pendenti.segna_blocco

        def segna(rif_, **campi):       # l'archivio dei pendenti non si apre (fase162 `_apri`)
            if "blocco_incassato_ts" in campi:
                raise RuntimeError("archivio dei pendenti bloccato")
            return vero_segna(rif_, **campi)
        self.sis.pagamenti_pendenti.segna_blocco = segna
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        with mock.patch("time.time", return_value=dopo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual(self.stripe.pagamenti[pi], "succeeded", "PREMESSA: Stripe ha INCASSATO")
        dovuto = int(c.get("rimborso_cents", 0))
        self.assertGreater(dovuto, 0, "PREMESSA: la tassa torna all'ospite: %r" % (c,))
        self.assertEqual([dovuto], [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")],
                         "Stripe dice INCASSATO e la riga non nasce subito: l'ospite aspetta il giro")
        self.sis.pagamenti_pendenti.segna_blocco = vero_segna
        errori = self._giro(dopo + 3600)
        righe = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        self.assertEqual([dovuto], righe,
                         "BLOCCO INCASSATO E NESSUN RIMBORSO DOVUTO: Stripe ha preso %d, all'ospite "
                         "spettano %d (%r)" % (tot, dovuto, righe))
        self.assertEqual([], [e for e in errori if "importo_dovuto_sconosciuto" in e],
                         "FALSO ALLARME: la riga c'e' gia' e il giro grida l'importo sconosciuto")

    def test_143_rimborsato_annullo_fallito_poi_incassato_la_riga_nasce_per_intero(self):
        rif, vt, tot = self.prenota("2027-04-14", "2027-04-16")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=2)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)                       # nemmeno la rilettura risponde
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual(self.movimenti(rif, "rimborso"), [],
                         "PREMESSA: annullo non riuscito, nessuna riga (non si sa ancora)")
        dovuto = int(c.get("rimborso_cents", 0))
        self.assertGreater(dovuto, 0, "PREMESSA: alle 48 ore spetta tutto: %r" % (c,))
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"             # su Stripe risulta incassato
        self._giro(time.time() + 3600)
        righe = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        self.assertEqual([dovuto], righe,
                         "L'OSPITE HA CANCELLATO, STRIPE HA INCASSATO E NESSUNO RESTITUISCE: dovuti %d, "
                         "righe %r" % (dovuto, righe))

    def test_143_un_blocco_senza_l_importo_dovuto_grida_e_non_inventa_la_riga(self):
        # D19: un blocco scritto prima del campo (o col campo perso) si costruisce a mano
        import sqlite3
        rif, vt, tot = self.prenota("2027-04-18", "2027-04-20")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=3)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        corpo = self.corpo(rif)
        corpo.pop("blocco_rimborso_dovuto_cents", None)
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"
        errori = self._giro(time.time() + 3600)
        self.assertEqual([], self.movimenti(rif, "rimborso"),
                         "RIGA INVENTATA: l'importo dovuto non era scritto da nessuna parte")
        self.assertTrue([e for e in errori if "importo_dovuto_sconosciuto" in e and rif[:8] in e],
                        "BLOCCO INCASSATO SU UNA CANCELLATA E NESSUNO LO DICE: %r" % (errori,))

    def test_143_annullo_riuscito_poi_errore_nessuna_riga(self):
        # il gemello di (i): l'annullo RIESCE su Stripe e poi la scrittura esplode. Stripe dice
        # 'canceled': i soldi non sono mai entrati, nessuna riga, ne' adesso ne' dopo il giro
        rif, vt, tot = self.prenota("2027-04-22", "2027-04-24")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=4)
        vero_segna = self.sis.pagamenti_pendenti.segna_blocco

        def segna(rif_, **campi):
            if "blocco_annullato_ts" in campi:
                raise RuntimeError("archivio dei pendenti bloccato")
            return vero_segna(rif_, **campi)
        self.sis.pagamenti_pendenti.segna_blocco = segna
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.sis.pagamenti_pendenti.segna_blocco = vero_segna
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual("canceled", self.stripe.pagamenti[pi], "PREMESSA: Stripe ha ANNULLATO")
        self._giro(time.time() + 3600)
        self.assertEqual([], self.movimenti(rif, "rimborso"),
                         "RIMBORSO DOVUTO SU SOLDI MAI ENTRATI (annullo riuscito)")

    def test_143_esploso_e_stripe_muto_su_soldi_mai_entrati_nessuna_riga(self):
        # con la penale l'incasso esplode e Stripe non risponde: non si sa. La riga non nasce
        # subito; il giro trova il blocco ancora solo autorizzato e lo annulla: nessuna riga
        from unittest import mock
        rif, vt, tot = self.prenota("2027-04-26", "2027-04-28")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=5)

        def esplode(rif_, pi_):
            raise RuntimeError("rete caduta a meta' dell'incasso")
        self.r._incassa_blocco = esplode
        self.stripe.pagamenti.pop(pi)                       # e la rilettura non risponde
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        with mock.patch("time.time", return_value=dopo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        del self.r._incassa_blocco
        self.stripe.pagamenti[pi] = "requires_capture"      # su Stripe: mai incassato
        self._giro(dopo + 3600)
        self.assertEqual("canceled", self.stripe.pagamenti[pi], "PREMESSA: il giro annulla")
        self.assertEqual([], self.movimenti(rif, "rimborso"),
                         "RIMBORSO DOVUTO SU SOLDI MAI ENTRATI (Stripe muto al momento dell'errore)")

    def _cancellata_col_blocco_incassato_dopo(self, ci, co, n, **corpo_a_mano):
        # strada (ii): l'annullo non riesce, poi su Stripe i soldi risultano INCASSATI; il corpo
        # del blocco si corregge a mano prima del giro (D19)
        rif, vt, tot = self.prenota(ci, co)
        _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        corpo = dict(self.corpo(rif), **corpo_a_mano)
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"
        return rif

    def test_143_la_riga_del_giro_porta_la_valuta_del_blocco(self):
        # mutanti della CI della #282 su fase83 :10388 (`or` -> `and`): con la valuta scritta la
        # riga la porta, non l'euro di ripiego
        rif = self._cancellata_col_blocco_incassato_dopo("2027-05-02", "2027-05-04", 6,
                                                         valuta="USD")
        self._giro(time.time() + 3600)
        self.assertEqual(["USD"], [m["valuta"] for m in self.movimenti(rif, "rimborso")],
                         "LA RIGA DEL RIMBORSO HA CAMBIATO VALUTA: %r" % (self.movimenti(rif, "rimborso"),))

    def _riga_in_lista(self, rif):
        s, corpo = self.g("GET", "/api/admin/rimborsi_dovuti", None, _AK_BLOCCO)
        self.assertEqual(s, 200, "la lista dei rimborsi dovuti non risponde: %r" % (corpo,))
        return next((r for r in corpo.get("rimborsi") or [] if r.get("riferimento") == rif), None)

    def test_143_la_strada_intera_dalla_lista_al_pulsante_a_stripe(self):
        # casella 2 del blocco 1 (`collaudi/esame_rimborsi.py`, 1/11): questa strada scriveva il
        # dovuto e nessun collaudo la seguiva oltre. Da capo a fondo: la lista la mostra col
        # pulsante -> il pulsante manda a Stripe QUELLA cifra su QUEL pagamento -> la riga esce
        # perche' Stripe la conosce -> ripremere non restituisce due volte
        self.stripe = self.sis.stripe = _StripeColBloccoCheRicordaIRimborsi()
        rif = self._cancellata_col_blocco_incassato_dopo("2027-05-14", "2027-05-16", 9)
        pi = "pi_blocco9"                   # il pagamento che `paga_bloccato(n=9)` ha bloccato
        pagato = self.stripe.importi[pi]    # cio' che Stripe ha sulla carta, non una cifra del server
        dovuto = int(self.corpo(rif).get("blocco_rimborso_dovuto_cents") or 0)
        self.assertEqual(dovuto, pagato, "dentro le 48 ore all'ospite spetta tutto il pagato (%d): "
                                         "segnati %d" % (pagato, dovuto))
        self._giro(time.time() + 3600)
        self.assertEqual([dovuto], [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")],
                         "PREMESSA: il giro ha scritto la riga del rimborso dovuto")
        riga = self._riga_in_lista(rif)
        self.assertIsNotNone(riga, "BLOCCO INCASSATO E LA RIGA NON ARRIVA IN LISTA: nessuno sa "
                                   "che all'ospite spettano %d" % dovuto)
        self.assertEqual((riga.get("dovuto_cents"), riga.get("payment_intent")), (dovuto, pi),
                         "IN LISTA L'IMPORTO O IL PAGAMENTO SBAGLIATO: %r" % (riga,))
        self.assertTrue(riga.get("bottone"), "LA RIGA C'E' MA NON SI PUO' PREMERE (manca: %r)"
                        % (riga.get("manca"),))
        self.assertEqual([], self.stripe.rimborsi, "PREMESSA: niente al gateway prima del pulsante")
        s, o = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif}, _AK_BLOCCO)
        self.assertEqual((s, o.get("stato"), o.get("importo_cents")), (200, "rimborsato", dovuto),
                         "il pulsante non ha restituito il dovuto: %r" % (o,))
        # la chiave stabile e' quella di `_admin_rimborso`: fra le due rotte Stripe restituisce una volta
        self.assertEqual([(pi, dovuto, "rimborso:" + rif)], self.stripe.rimborsi,
                         "IL GATEWAY HA RICEVUTO ALTRO DAL DOVUTO SUL PAGAMENTO BLOCCATO: %r"
                         % (self.stripe.rimborsi,))
        self.assertIsNone(self._riga_in_lista(rif),
                          "STRIPE HA IL RIMBORSO E LA RIGA E' ANCORA IN LISTA: si premerebbe di nuovo")
        s2, o2 = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif}, _AK_BLOCCO)
        self.assertEqual((s2, o2.get("stato"), len(self.stripe.rimborsi)), (200, "gia_rimborsato", 1),
                         "PREMUTO DUE VOLTE: %r %r" % (o2, self.stripe.rimborsi))

    def test_35_il_pulsante_lascia_la_riga_chi_cosa_quanto_su_cosa(self):
        # voce 35 di RIPRENDI, trovata percorrendo la catena 4 di `collaudi/esame_catene_admin.py`
        # (anello [traccia], 6/11): il pulsante restituisce denaro e il registro diceva cosa e su
        # cosa, mai CHI. La riga e' quella degli altri gesti dell'admin che muovono denaro («Lo pago
        # io a mano»): `ADMIN_ACTION | OGGETTO | AZIONE | ... | IP`. L'indirizzo e' l'ULTIMO di
        # X-Forwarded-For (quello che aggiunge il nostro nginx), e l'importo atteso lo calcola la
        # prova dai centesimi, non la funzione del server che scrive la riga.
        from fase83_server import _rif_per_registro
        self.stripe = self.sis.stripe = _StripeColBloccoCheRicordaIRimborsi()
        rif = self._cancellata_col_blocco_incassato_dopo("2027-05-14", "2027-05-16", 9)
        self._giro(time.time() + 3600)
        riga = self._riga_in_lista(rif)
        self.assertTrue(riga and riga.get("bottone") and riga.get("valuta") == "EUR",
                        "PREMESSA: la riga in euro col pulsante: %r" % (riga,))
        dovuto = int(riga["dovuto_cents"])
        chi = dict(_AK_BLOCCO, **{"X-Forwarded-For": "203.0.113.9, 198.51.100.7"})
        with self.assertLogs("core_auto.server", level="WARNING") as registro:
            s, o = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif}, chi)
        self.assertEqual((s, o.get("stato")), (200, "rimborsato"), "PREMESSA: il pulsante: %r" % (o,))
        scritte = [r.getMessage() for r in registro.records]
        righe = [m for m in scritte if "ADMIN_ACTION" in m and _rif_per_registro(rif) in m]
        self.assertEqual(len(righe), 1, "IL RIMBORSO NON DICE CHI L'HA FATTO: %r" % (scritte,))
        self.assertIn("AZIONE: Rimborso dovuto", righe[0])
        self.assertIn("IMPORTO: %d.%02d EUR" % divmod(dovuto, 100), righe[0])
        self.assertIn("IP: 198.51.100.7", righe[0], "l'indirizzo dev'essere l'ultimo (quello di nginx)")

    def test_143_un_importo_dovuto_di_zero_non_chiede_una_riga(self):
        # mutante della CI della #282 su fase83 :10386 (`>` -> `>=`): come in
        # test_blocco_carta.test_un_totale_a_zero_non_chiede_una_riga_di_rimborso, il chiamante
        # non chiede una riga da zero euro (che `_giornale` la scarti e' la seconda difesa)
        self._cancellata_col_blocco_incassato_dopo("2027-05-06", "2027-05-08", 7,
                                                   blocco_rimborso_dovuto_cents=0)
        chieste, vero = [], self.r._giornale
        self.r._giornale = lambda *a, **k: (chieste.append(k), vero(*a, **k))[1]
        self._giro(time.time() + 3600)
        self.assertEqual([], [k for k in chieste if k.get("tipo") == "rimborso"],
                         "CHIESTA UNA RIGA DI RIMBORSO DA ZERO EURO: %r" % (chieste,))

    def test_143_senza_niente_da_restituire_non_segna_un_importo_dovuto(self):
        # il gemello della 179 sulla cancellazione dell'ospite (mutanti della CI della #282 su
        # fase83 :8542): non rimborsabile, dopo le 48 ore e senza tassa di soggiorno all'ospite
        # non spetta niente, e nel blocco non si segna un importo dovuto di zero
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa0", "titolo": "C0",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "politica_cancellazione": "non_rimborsabile"},
               _HK_BLOCCO)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa0",
               "da": _vero("2027-04-01"), "a": _vero("2027-05-31"), "unita_totali": 1,
               "prezzo_netto_cents": 10000}, _HK_BLOCCO)
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa0",
                      "check_in": _vero("2027-05-10"), "check_out": _vero("2027-05-12"),
                      "party": 2})
        self.assertEqual(q.get("tassa_soggiorno_cents"), 0, "PREMESSA: annuncio senza tassa: %r" % (q,))
        _, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                      "email": "o@x.it"})
        rif, vt = b["riferimento"], b.get("voucher_token", "")
        self.paga_bloccato(rif, int(q["totale_cents"]), n=8)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: confermata col blocco")
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        with mock.patch("time.time", return_value=dopo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual((s, c.get("rimborso_cents")), (200, 0), "PREMESSA: niente rimborso: %r" % (c,))
        self.assertNotIn("blocco_rimborso_dovuto_cents", self.corpo(rif),
                         "IMPORTO DOVUTO DI ZERO SEGNATO NEL BLOCCO: %r" % (self.corpo(rif),))


class TestFB2CancellazioneConPenaleMortaDopoLaGaranzia(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """FB2 (revisione Fable, 10/11): l'ospite cancella fuori dalle 48 ore (penale: politica
    `non_rimborsabile`, all'ospite torna la tassa), la garanzia viene divisa
    (`chiudi_proporzionale` -> 'risolto') e il processo muore nel bonifico all'host. Il pendente
    restava 'pagato', la riga 'rimborso' non nasceva, e ogni nuovo clic rispondeva 409
    escrow_gia_liquidato: l'ospite non compariva mai in «Rimborsi dovuti». ORACOLO: una seconda
    prenotazione identica cancellata senza morte; la ripresa deve finire con gli STESSI conti."""

    def _paga(self, rif, n):
        cs, pi = "cs_fb2_%d" % n, "pi_fb2_%d" % n
        self.stripe.sessioni[cs] = ("paid", pi)
        self.stripe.pagamenti[pi] = "succeeded"
        s, c = self.evento("evt_fb2_%d" % n, "checkout.session.completed", rif, cs, pi)
        self.assertEqual(s, 200, "PREMESSA: %r" % (c,))
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: pagata")

    def _conti(self, rif):
        gz = self.sis.garanzia.stato(rif) or {}
        po = self.sis.payout.info(rif) or {}
        return {"pendente": self.stato(rif), "garanzia": gz.get("stato"),
                "host_riceve": gz.get("host_riceve_cents"),
                "ospite_dalla_garanzia": gz.get("ospite_rimborso_cents"),
                "bonifico": po.get("stato"), "bonifico_importo": po.get("minori"),
                "rimborsi": [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]}

    def test_FB2_morta_dopo_chiudi_proporzionale_il_secondo_clic_finisce_la_cancellazione(self):
        class _Morte(BaseException):          # come test_race_hold_conferma: il processo muore
            pass

        rif, vt, _tot = self.prenota("2027-04-10", "2027-04-12")
        rif_o, vt_o, _tot_o = self.prenota("2027-05-10", "2027-05-12")
        self._paga(rif, 1)
        self._paga(rif_o, 2)
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600   # fuori dalle 48 ore

        with mock.patch("time.time", return_value=dopo):                 # l'oracolo: senza morte
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt_o})
        self.assertEqual(s, 200, "ORACOLO: la cancellazione normale riesce: %r" % (c,))
        atteso = self._conti(rif_o)
        self.assertGreater(atteso["host_riceve"] or 0, 0, "ORACOLO: c'e' una penale per l'host")
        self.assertEqual(len(atteso["rimborsi"]), 1, "ORACOLO: una riga di rimborso (la tassa)")

        vero = self.r._trasferisci_all_host

        def muore(*a, **k):
            raise _Morte()
        self.r._trasferisci_all_host = muore
        try:
            with mock.patch("time.time", return_value=dopo):
                with self.assertRaises(_Morte):               # premessa: e' arrivata al bonifico
                    self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            self.r._trasferisci_all_host = vero
        self.assertEqual((self.sis.garanzia.stato(rif) or {}).get("stato"), "risolto",
                         "PREMESSA: la garanzia e' gia' stata divisa dalla penale")
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: il pendente non e' stato marcato")
        self.assertEqual(self.movimenti(rif, "rimborso"), [], "PREMESSA: nessuna riga di rimborso")

        with mock.patch("time.time", return_value=dopo + 60):           # il secondo clic
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200,
                         "CANCELLAZIONE MORTA A META' E MAI FINITA: il secondo clic dell'ospite "
                         "risponde %r" % (c,))
        self.assertEqual(self._conti(rif), atteso,
                         "la cancellazione ripresa deve finire coi conti di una cancellazione "
                         "normale (rimborso all'ospite, quota e bonifico dell'host)")
        with mock.patch("time.time", return_value=dopo + 120):          # un terzo clic: niente
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(self._conti(rif), atteso, "un terzo clic non cambia piu' niente: %r" % (c,))

    def test_FB2_la_garanzia_divisa_per_UN_ALTRA_prenotazione_resta_chiusa(self):
        """pr-test-analyzer (11/11): il motivo deve essere di QUESTA prenotazione. Con un
        `startswith("cancellazione:")` qualunque garanzia divisa da una cancellazione riaprirebbe
        la porta, e il clic rimborserebbe di nuovo."""
        rif, vt, _tot = self.prenota("2027-04-10", "2027-04-12")
        self._paga(rif, 3)
        quota = int((self.sis.garanzia.stato(rif) or {}).get("importo_host_cents") or 0) // 2
        esito = self.sis.garanzia.chiudi_proporzionale(
            rif, quota, motivo="cancellazione:ALTRA|rimborso=1|trattenuto=1")
        self.assertTrue(esito.get("ok"), "PREMESSA: garanzia divisa: %r" % (esito,))
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        with mock.patch("time.time", return_value=dopo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual((s, c.get("errore")), (409, "escrow_gia_liquidato"), c)
        self.assertEqual(self.movimenti(rif, "rimborso"), [], "nessun rimborso scritto")


class TestFB2bLaRipresaTieneLaDecisioneDelPrimoClic(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """FB2b (silent-failure-hunter, 11/11): la cancellazione ripresa ricalcolava il rimborso con
    i giorni del SECONDO clic, ma teneva la quota dell'host decisa al PRIMO. Politica «moderata»:
    a 2 giorni dall'arrivo il 50% torna all'ospite, il giorno dell'arrivo niente. Morta a 2 giorni,
    ripresa il giorno dell'arrivo: l'ospite riceveva solo la tassa e la differenza restava a noi
    (vista ROSSA: rimborsi [800] invece di [10800]). ORACOLO: una gemella sullo stesso alloggio e
    le stesse date, cancellata al primo clic senza morte."""

    def _ts(self, giorno):
        return datetime.datetime(giorno.year, giorno.month, giorno.day, 11, 0,
                                 tzinfo=datetime.timezone.utc).timestamp()

    def _il_giorno(self, giorno):
        """Sposta orologio E calendario: `_cancella_prenotazione` conta i giorni all'arrivo con
        `date.today()` / `datetime.now(fuso)` del modulo `datetime`, che `time.time` non muove."""
        import contextlib
        import sys as _sys
        import types

        class _D(datetime.date):
            @classmethod
            def today(cls):
                return cls(giorno.year, giorno.month, giorno.day)

        class _DT(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                t = cls(giorno.year, giorno.month, giorno.day, 11, 0, tzinfo=datetime.timezone.utc)
                return t.astimezone(tz) if tz is not None else t.replace(tzinfo=None)

        finto = types.ModuleType("datetime")
        finto.__dict__.update(datetime.__dict__)
        finto.date, finto.datetime = _D, _DT
        pila = contextlib.ExitStack()
        pila.enter_context(mock.patch.dict(_sys.modules, {"datetime": finto}))
        pila.enter_context(mock.patch("time.time", return_value=self._ts(giorno)))
        return pila

    def _prenota_m(self, ci, co, email):
        s, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casam", "check_in": ci,
                                                       "check_out": co, "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                      "email": email})
        self.assertIn(s, (200, 201), b)
        return b["riferimento"], b.get("voucher_token", "")

    def _paga(self, rif, n):
        cs, pi = "cs_fb2b_%d" % n, "pi_fb2b_%d" % n
        self.stripe.sessioni[cs] = ("paid", pi)
        self.stripe.pagamenti[pi] = "succeeded"
        s, c = self.evento("evt_fb2b_%d" % n, "checkout.session.completed", rif, cs, pi)
        self.assertEqual(s, 200, "PREMESSA: %r" % (c,))

    def _conti(self, rif):
        gz = self.sis.garanzia.stato(rif) or {}
        po = self.sis.payout.info(rif) or {}
        return {"pendente": self.stato(rif), "garanzia": gz.get("stato"),
                "host_riceve": gz.get("host_riceve_cents"),
                "bonifico": po.get("stato"), "bonifico_importo": po.get("minori"),
                "rimborsi": [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]}

    def test_FB2b_ripresa_il_giorno_dell_arrivo_rende_quanto_deciso_due_giorni_prima(self):
        class _Morte(BaseException):
            pass

        oggi = datetime.date.today()
        arrivo = oggi + datetime.timedelta(days=6)
        ci, co = arrivo.isoformat(), (arrivo + datetime.timedelta(days=2)).isoformat()
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casam", "titolo": "M",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "tassa_pp_notte_cents": 200,
               "politica_cancellazione": "moderata"}, _HK_BLOCCO)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casam",
               "da": oggi.isoformat(), "a": (oggi + datetime.timedelta(days=40)).isoformat(),
               "unita_totali": 2, "prezzo_netto_cents": 10000}, _HK_BLOCCO)
        rif, vt = self._prenota_m(ci, co, "a@x.it")
        rif_o, vt_o = self._prenota_m(ci, co, "b@x.it")
        self._paga(rif, 1)
        self._paga(rif_o, 2)
        primo = arrivo - datetime.timedelta(days=2)               # 2 giorni prima: 50%

        with self._il_giorno(primo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt_o})
        self.assertEqual(s, 200, "ORACOLO: %r" % (c,))
        atteso = self._conti(rif_o)
        self.assertGreater(atteso["host_riceve"] or 0, 0, "ORACOLO: c'e' una penale per l'host")

        vero = self.r._trasferisci_all_host

        def muore(*a, **k):
            raise _Morte()
        self.r._trasferisci_all_host = muore
        try:
            with self._il_giorno(primo):
                with self.assertRaises(_Morte):
                    self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            self.r._trasferisci_all_host = vero
        self.assertEqual((self.sis.garanzia.stato(rif) or {}).get("stato"), "risolto",
                         "PREMESSA: garanzia divisa al primo clic")

        with self._il_giorno(arrivo):                             # il giorno dell'arrivo: 0%
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "il clic del giorno dell'arrivo finisce la cancellazione: %r" % (c,))
        self.assertEqual(self._conti(rif), atteso,
                         "FB2b: ripresa il giorno dell'arrivo, l'ospite deve riavere quanto deciso "
                         "al primo clic (2 giorni prima), non il rimborso di oggi")


class TestIlRimborsoDellAdminColBloccoIncassatoDopo(_OraVeraPerIlPreventivo, _SpieDelBlocco):
    """Limite 8a della voce 143 (voce 179, PROTON 26/10), SPOSTATA qui da test_blocco_carta
    `TestIlRimborsoDellAdminColBlocco` (27/10): la riga che guarda sta in fase83
    `_admin_rimborso_sotto_chiave`, e il Giudice per fase83 accende questo file."""

    def test_8a_rimborso_admin_annullo_fallito_poi_incassato_la_riga_nasce(self):
        # Limite 8a della voce 143 (PROTON 26/10), SOLO PROVA: l'admin rimborsa, l'annullo del
        # blocco non riesce, poi su Stripe i soldi risultano INCASSATI. Il giro trova 'incassato' su
        # un 'rimborsato', ma l'importo non e' scritto: l'ospite resta senza riga di rimborso
        from fase83_server import sweep_hold_una_passata
        rif, _vt, tot = self.prenota("2027-04-10", "2027-04-12")
        _s, _c, pi = self.paga_bloccato(rif, tot)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)                       # e nemmeno la rilettura risponde
        s, c = self.rimborsa(rif, "2027-04-10", "2027-04-12")
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual((self.stato(rif), self.movimenti(rif, "rimborso")), ("rimborsato", []),
                         "PREMESSA: rimborsata, annullo non riuscito, nessuna riga (non si sa ancora)")
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"             # su Stripe risulta incassato
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            self.r._incassa_blocchi(ora_ts=int(time.time()) + 3600)
            sweep_hold_una_passata(self.sis, self.r)
        self.assertTrue(self.movimenti(rif, "incasso"), "PREMESSA: il giro ha visto l'incasso")
        righe = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        self.assertEqual([tot], righe,
                         "L'ADMIN HA RIMBORSATO, STRIPE HA INCASSATO E L'OSPITE RESTA SENZA: pagati %d, "
                         "righe %r; il registro dice %r" % (
                             tot, righe, [r.getMessage()[:120] for r in reg.records
                                          if r.levelname == "ERROR"]))

    def test_179_con_il_totale_a_zero_non_segna_un_importo_dovuto(self):
        # il gemello della 8a (PROTON 27/10, dai mutanti del Giudice letti prima del giro): con
        # l'ospite pagato e niente da restituire la riga della 179 non scrive niente nel blocco.
        # Un importo dovuto di ZERO li' farebbe gridare al giro «importo sconosciuto» per niente
        rif, _tot = self._pagata("2027-04-22", "2027-04-24", "cs_zero179", "pi_zero179")
        self._azzera_il_totale(rif)
        s, c = self.rimborsa(rif, "2027-04-22", "2027-04-24")
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertNotIn("blocco_rimborso_dovuto_cents", self.corpo(rif),
                         "IMPORTO DOVUTO DI ZERO SEGNATO NEL BLOCCO: %r" % (self.corpo(rif),))


class TestLAutorizzazioneScadutaNonFaDividereSoldiMaiEntrati(_OraVeraPerIlPreventivo, _SpieDelBlocco):
    """IL SOSPETTO DEL 23/11 (consegne della PR #343, RIPRENDI «AGGIORNAMENTO 23/11 pomeriggio»):
    `_admin_controversia_risolvi` e `_rimborso_dovuto_scheda` non guardano il blocco sulla carta.
    Con l'autorizzazione SCADUTA (Stripe `canceled`, blocco 'annullato', prenotazione ancora
    'pagato', l'ERROR `autorizzazione_scaduta` gia' scritto) i soldi dell'ospite non sono mai
    entrati: non c'e' niente da dividere. L'arbitro non scrive un rimborso nel giornale e non
    divide la garanzia; una riga di rimborso arrivata da qualunque strada (D19: costruita a mano)
    non accende il pulsante; il pulsante non chiede a Stripe di restituire soldi mai presi;
    all'host non parte niente. La riga d'arrivo e' quella di `_chiudi_blocco`: soldi mai entrati,
    NIENTE riga di rimborso."""

    def setUp(self):
        super().setUp()
        self.connect = _tbc.ConnectFinto()
        self.sis.connect = self.connect
        self.sis.registro_host.info_host = lambda h: {"stripe_account_id": "acct_finto"}

    def _scaduta_e_contestata(self, ci, co, n):
        rif, _vt, tot = self.prenota(ci, co)
        _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: il blocco ha confermato")
        self.stripe.pagamenti[pi] = "canceled"      # Stripe ha lasciato scadere l'autorizzazione
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.r._incassa_blocchi(ora_ts=int(time.time()) + fase83_server.SECONDI_RIPENSAMENTO
                                    + 60)
        self.assertTrue(any("autorizzazione_scaduta" in t for t in reg.output),
                        "PREMESSA: l'autorizzazione scaduta doveva gridare %r" % (reg.output,))
        self.assertTrue(self.corpo(rif).get("blocco_annullato_ts"), "PREMESSA: blocco annullato")
        self.assertEqual((self.stato(rif), self.movimenti(rif, "incasso")), ("pagato", []),
                         "PREMESSA: prenotazione ancora 'pagato' e nessun incasso nel giornale")
        self.assertTrue(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
                        "PREMESSA: la garanzia doveva poter diventare contestata")
        return rif, tot, pi

    def test_l_arbitro_non_divide_soldi_mai_entrati(self):
        for n, (ci, co, pct) in enumerate((("2027-04-10", "2027-04-12", 0),
                                           ("2027-04-14", "2027-04-16", 50),
                                           ("2027-04-18", "2027-04-20", 100)), start=1):
            with self.subTest(percentuale_ospite=pct):
                rif, tot, _pi = self._scaduta_e_contestata(ci, co, n)
                with self.assertLogs("core_auto.server", level="INFO") as reg:
                    s, c = self.g("POST", "/api/admin/controversia/risolvi",
                                  {"riferimento": rif, "percentuale_ospite": pct}, _AK_BLOCCO)
                rimborsi = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
                self.assertEqual(rimborsi, [],
                                 "RIMBORSO NEL GIORNALE PER SOLDI MAI ENTRATI (p=%d): pagati sulla "
                                 "carta 0 di %d, righe %r, risposta %r %r" % (pct, tot, rimborsi,
                                                                             s, c))
                self.assertEqual(self.connect.bonifici, [],
                                 "BONIFICO ALL'HOST SU SOLDI MAI ENTRATI (p=%d): %r"
                                 % (pct, self.connect.bonifici))
                self.assertEqual((s, c.get("errore")), (409, "pagamento_non_incassato"),
                                 "l'arbitro deve rifiutare e dirlo (p=%d): %r %r" % (pct, s, c))
                self.assertEqual(self.sis.garanzia.stato(rif)["stato"], "contestato",
                                 "la garanzia e' stata chiusa su soldi mai entrati (p=%d)" % pct)
                self.assertTrue(any(r.levelname == "ERROR" and "pagamento_non_incassato"
                                    in r.getMessage() for r in reg.records),
                                "il rifiuto non lo grida nessuno (p=%d): %r"
                                % (pct, [r.getMessage()[:120] for r in reg.records]))

    def test_una_riga_di_rimborso_su_soldi_mai_entrati_non_accende_il_pulsante(self):
        # D19: lo stato si costruisce a mano, da qualunque strada arrivi (oggi: l'arbitro qui
        # sopra). La garanzia divisa e la riga con la STESSA cifra sono cio' che l'arbitro
        # scrive: senza, il freno «date liberate» spegne il pulsante e la prova non vede niente.
        # Due Stripe. VERO, misurato su Stripe di prova il 23/11 (scratchpad daf527f0,
        # misura_rimborso_su_annullato.py): annullando un pagamento bloccato Stripe crea da se' un
        # rimborso INTERO con balance_transaction None sul charge mai incassato -- lo sblocco, zero
        # soldi -- e `rimborsi_di` lo conta come restituito. MUTO: Stripe non vede niente.
        for n, (ci, co, sblocco) in enumerate((("2027-04-22", "2027-04-24", True),
                                               ("2027-04-26", "2027-04-28", False)), start=4):
            with self.subTest(stripe_vede_lo_sblocco=sblocco):
                rif, tot, _pi = self._scaduta_e_contestata(ci, co, n)
                out = self.sis.garanzia.risolvi(rif, rimborso_ospite_cents=tot // 2)
                self.assertTrue(out.get("ok"), "PREMESSA: la garanzia doveva dividersi: %r" % (out,))
                self.r._giornale(tipo="rimborso", riferimento=rif, soggetto="ospite:" + rif,
                                 importo_cents=int(out["ospite_rimborso_cents"]), valuta="EUR",
                                 evento_id="rimborso_controversia:" + rif,
                                 causale="riga costruita a mano dalla prova")
                self.assertEqual(len(self.movimenti(rif, "rimborso")), 1, "PREMESSA: la riga c'e'")
                visto = tot if sblocco else 0
                self.stripe.rimborsi_di = lambda pi, v=visto: {
                    "ok": True, "rimborsi": [], "rimborsato_cents": v, "in_corso_cents": 0,
                    "motivo": ""}
                riga, stripe_ok = self.r._rimborso_dovuto_scheda(rif)
                self.assertTrue(stripe_ok, "PREMESSA: Stripe risponde")
                self.assertFalse(riga["bottone"], "PULSANTE ACCESO SU SOLDI MAI ENTRATI: %r" % (riga,))
                self.assertFalse(riga["gia_rimborsato"],
                                 "«GIA' RIMBORSATO» SU SOLDI MAI PRESI: lo sblocco della carta "
                                 "contato come rimborso %r" % (riga,))
                self.assertIn("pagamento_non_incassato", riga["manca"], "%r" % (riga,))
                rimborsi_prima = list(self.stripe.rimborsi)
                s, c = self.g("POST", "/api/admin/rimborsa_dovuto", {"riferimento": rif},
                              _AK_BLOCCO)
                self.assertEqual(self.stripe.rimborsi, rimborsi_prima,
                                 "IL PULSANTE HA CHIESTO A STRIPE DI RESTITUIRE SOLDI MAI PRESI: "
                                 "%r %r %r" % (self.stripe.rimborsi, s, c))
                self.assertEqual((s, c.get("stato")), (409, "rifiutato"),
                                 "il pulsante deve rifiutare e dire perche': %r %r" % (s, c))

    def _allarmi_della_lista(self, visto):
        self.stripe.rimborsi_di = lambda pi, v=visto: {
            "ok": True, "rimborsi": [], "rimborsato_cents": v, "in_corso_cents": 0, "motivo": ""}
        with _tbc._Registro() as reg:       # come assertLogs, ma il silenzio e' un esito valido
            s, c = self.g("GET", "/api/admin/rimborsi_dovuti", None, _AK_BLOCCO)
        self.assertEqual((s, c.get("controllabile")), (200, True), "PREMESSA: %r %r" % (s, c))
        return c["allarmi"], [r.getMessage() for r in reg.records if r.levelname == "ERROR"]

    def test_V1_lo_sblocco_della_carta_non_e_una_divergenza_dei_conti(self):
        # Variante 1 del sospetto (variant-analysis, 23/11): la lista grida «Stripe ha restituito
        # dei soldi su una prenotazione PAGATA» se Stripe mostra un rimborso che il giornale non
        # ha. Con l'autorizzazione scaduta Stripe mostra lo SBLOCCO (rimborso intero, zero soldi:
        # misurato su Stripe di prova il 23/11) e la prenotazione resta 'pagato': falso allarme a
        # ogni apertura della lista (ferrea 10).
        rif, tot, _pi = self._scaduta_e_contestata("2027-05-02", "2027-05-04", 6)
        allarmi, errori = self._allarmi_della_lista(tot)
        self.assertEqual([a for a in allarmi if a.get("riferimento") == rif], [],
                         "FALSO ALLARME: lo sblocco della carta contato come rimborso su una "
                         "prenotazione mai incassata %r" % (allarmi,))
        self.assertEqual([e for e in errori if "DIVERGENZA CONTI" in e], [], "%r" % (errori,))

    def test_un_ALTRO_pagamento_sulla_stessa_prenotazione_non_e_lo_sblocco(self):
        # silent-failure-hunter (23/11): un secondo pagamento riscrive `stripe_pi` (fase162
        # `salva_stripe_session`) e lascia il blocco vecchio 'annullato'. Le tre guardie valgono
        # SOLO sul pagamento annullato: sull'altro si divide, la scheda non dice «mai entrati» e
        # un rimborso che il giornale non conosce resta una divergenza.
        import sqlite3
        rif, _tot, _pi = self._scaduta_e_contestata("2027-05-10", "2027-05-12", 7)
        corpo = dict(self.corpo(rif), stripe_pi="pi_altro_incassato")
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 50}, _AK_BLOCCO)
        self.assertEqual(s, 200, "l'arbitro rifiuta su un pagamento che NON e' quello annullato: "
                                 "%r %r" % (s, c))
        riga, _ok = self.r._rimborso_dovuto_scheda(rif)
        self.assertNotIn("pagamento_non_incassato", (riga or {}).get("manca", []), "%r" % (riga,))
        allarmi, _err = self._allarmi_della_lista(99999)
        self.assertEqual([a.get("riferimento") for a in allarmi if a.get("riferimento") == rif],
                         [rif], "UN RIMBORSO SU UN ALTRO PAGAMENTO NASCOSTO DALLA GUARDIA: %r"
                         % (allarmi,))

    def test_gemello_con_la_carta_solo_AUTORIZZATA_l_arbitro_divide(self):
        # ferrea 10, l'altra direzione: blocco 'aperto' (autorizzato, non scaduto) = i soldi
        # entreranno all'incasso; l'arbitro divide come sempre e la riga del rimborso nasce.
        rif, _vt, tot = self.prenota("2027-05-14", "2027-05-16")
        _s, _c, _pi = self.paga_bloccato(rif, tot, n=8)
        self.assertTrue(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"), "PREMESSA")
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 50}, _AK_BLOCCO)
        self.assertEqual((s, c.get("stato")), (200, "risolta"), "%r %r" % (s, c))
        self.assertEqual([int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")],
                         [int(c["rimborso_cliente_cents"])], "la riga del rimborso deciso non c'e'")

    def test_V1_gemello_un_rimborso_vero_non_deciso_da_noi_grida_ancora(self):
        # ferrea 10, l'altra direzione: su una prenotazione INCASSATA e viva un rimborso che il
        # giornale non conosce resta una divergenza, e si grida.
        rif, _tot = self._pagata("2027-05-06", "2027-05-08", "cs_v1", "pi_v1")
        allarmi, errori = self._allarmi_della_lista(5000)
        self.assertEqual([a.get("rimborsato_su_stripe_cents") for a in allarmi
                          if a.get("riferimento") == rif], [5000], "%r" % (allarmi,))
        self.assertTrue([e for e in errori if "DIVERGENZA CONTI" in e], "%r" % (errori,))

    # ── code-review del 23/11 sera sulla riparazione (5 rilievi, ognuno visto ROSSO prima) ──
    def _riga_di_rimborso_a_mano(self, rif, tot):
        out = self.sis.garanzia.risolvi(rif, rimborso_ospite_cents=tot // 2)
        self.assertTrue(out.get("ok"), "PREMESSA: la garanzia doveva dividersi: %r" % (out,))
        self.r._giornale(tipo="rimborso", riferimento=rif, soggetto="ospite:" + rif,
                         importo_cents=int(out["ospite_rimborso_cents"]), valuta="EUR",
                         evento_id="rimborso_controversia:" + rif,
                         causale="riga costruita a mano dalla prova")

    def _riscrivi_stripe_pi(self, rif, pi):
        import sqlite3
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(dict(self.corpo(rif), stripe_pi=pi)), rif))
        con.close()

    def test_CR1_nessuno_aspetta_soldi_mai_presi_ma_la_riga_resta_in_vista(self):
        # Rilievo 1: la riga di rimborso su soldi mai entrati (arbitro con la carta ancora
        # autorizzata, poi l'autorizzazione scade) si contava fra chi aspetta i suoi soldi
        # (`in_attesa`): un falso conteggio (ferrea 10). Ma la riga NON sparisce: il pannello
        # legge `rimborsi` e la mostra senza pulsante, col motivo (silent-failure-hunter 23/11);
        # la lista la nomina anche in `soldi_mai_entrati` (D18 punto 3).
        rif, tot, _pi = self._scaduta_e_contestata("2027-05-18", "2027-05-20", 9)
        self._riga_di_rimborso_a_mano(rif, tot)
        self.stripe.rimborsi_di = lambda pi: {"ok": True, "rimborsi": [], "rimborsato_cents": tot,
                                              "in_corso_cents": 0, "motivo": ""}
        s, c = self.g("GET", "/api/admin/rimborsi_dovuti", None, _AK_BLOCCO)
        self.assertEqual((s, c.get("controllabile")), (200, True), "PREMESSA: %r %r" % (s, c))
        mie = [r for r in c["rimborsi"] if r["riferimento"] == rif]
        self.assertEqual(len(mie), 1, "LA RIGA E' SPARITA DAL PANNELLO: %r" % (c,))
        self.assertFalse(mie[0]["bottone"], "%r" % (mie[0],))
        self.assertIn("pagamento_non_incassato", mie[0]["manca"], "%r" % (mie[0],))
        self.assertEqual(c["in_attesa"], len(c["rimborsi"]) - 1,
                         "FRA CHI ASPETTA I SUOI SOLDI SI CONTA CHI NON HA MAI PAGATO: %r" % (c,))
        self.assertEqual(c.get("soldi_mai_entrati"), [rif], "%r" % (c,))
        # e il pulsante, chiesto direttamente, rifiuta ancora (la scheda non cambia)
        riga, _ok = self.r._rimborso_dovuto_scheda(rif)
        self.assertIn("pagamento_non_incassato", riga["manca"], "%r" % (riga,))

    def test_CR2_senza_stripe_pi_salvato_il_blocco_e_l_unico_pagamento(self):
        # Rilievo 2: il webhook segna il blocco anche quando `salva_stripe_session` fallisce
        # (esito_perso -> 503, Stripe ritenta): fino al ritentativo `stripe_pi` e' vuoto. Con
        # l'autorizzazione scaduta l'arbitro confrontava il blocco con «» e divideva soldi mai entrati.
        rif, _tot, _pi = self._scaduta_e_contestata("2027-05-18", "2027-05-20", 10)
        self._riscrivi_stripe_pi(rif, "")
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 50}, _AK_BLOCCO)
        self.assertEqual([int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")], [],
                         "RIMBORSO NEL GIORNALE PER SOLDI MAI ENTRATI (stripe_pi vuoto): %r %r"
                         % (s, c))
        self.assertEqual((s, c.get("errore")), (409, "pagamento_non_incassato"), "%r %r" % (s, c))
        self.assertEqual(self.sis.garanzia.stato(rif)["stato"], "contestato")
        riga, _ok = self.r._rimborso_dovuto_scheda(rif)
        self.assertIsNone(riga, "nessuna riga: niente si e' scritto nel giornale %r" % (riga,))

    def test_CR4_un_pendente_che_non_si_rilegge_sotto_il_lucchetto_ferma_l_arbitro(self):
        # Rilievo 4 (D19, lo stato impossibile costruito a mano): la rilettura del pagamento
        # sotto il lucchetto che esplode finiva in un 500 senza codice; ora 503 col suo nome,
        # niente diviso, niente scritto (ferrea 9). (Il rilievo 3, `_chiudi_blocco` col blocco
        # annullato di un ALTRO pagamento, c'era gia' prima e ha varianti in altri quattro punti:
        # lavoro a se', in RIPRENDI_QUI.md col suo posto.)
        rif, _tot, _pi = self._scaduta_e_contestata("2027-05-18", "2027-05-20", 11)
        with mock.patch.object(fase83_server, "_blocco",
                               side_effect=RuntimeError("archivio bloccato")), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            s, c = self.g("POST", "/api/admin/controversia/risolvi",
                          {"riferimento": rif, "percentuale_ospite": 50}, _AK_BLOCCO)
        self.assertEqual((s, c.get("errore")), (503, "service_unavailable"), "%r %r" % (s, c))
        gridi = [r for r in reg.records if "pendente_illeggibile" in r.getMessage()]
        self.assertTrue(gridi, "%r" % ([r.getMessage()[:120] for r in reg.records],))
        # il grido porta la causa VERA (non «non e' nullo»: il tipo dell'eccezione iniettata)
        self.assertIs((gridi[0].exc_info or (None,))[0], RuntimeError,
                      "il grido non dice perche': %r" % (gridi[0].exc_info,))
        self.assertEqual(self.movimenti(rif, "rimborso"), [])
        self.assertEqual(self.sis.garanzia.stato(rif)["stato"], "contestato")

    def test_CR4_un_corpo_che_non_si_rilegge_vale_mai_entrati(self):
        # D19: `_blocco` ha appena letto il corpo, quindi rileggerlo non fallisce; se fallisse,
        # nel dubbio vale «mai entrati» (niente si divide, nessun pulsante si accende).
        rec = {"corpo_json": json.dumps({"blocco_pi": "pi_a", "blocco_annullato_ts": 5,
                                         "stripe_pi": "pi_altro"})}
        self.assertIs(fase83_server._blocco_mai_incassato(rec), False,
                      "PREMESSA: con il corpo leggibile e un altro pagamento non e' «mai entrati»")
        with mock.patch.object(fase83_server, "_leggi_corpo", side_effect=ValueError("rotto")):
            self.assertIs(fase83_server._blocco_mai_incassato(rec), True,
                          "un corpo che non si rilegge deve valere «mai entrati»")

    def test_CR1_gemello_una_riga_gia_rimborsata_resta_fuori_dalla_lista(self):
        # ferrea 10, l'altra direzione di CR1: una riga che Stripe dice gia' restituita per
        # intero non entra ne' fra chi aspetta ne' fra i soldi mai entrati.
        rif, tot = self._pagata("2027-05-18", "2027-05-20", "cs_g1", "pi_g1")
        self.r._giornale(tipo="rimborso", riferimento=rif, soggetto="ospite:" + rif,
                         importo_cents=tot, valuta="EUR", evento_id="rimborso_prova:" + rif,
                         causale="riga costruita a mano dalla prova")
        self.stripe.rimborsi_di = lambda pi: {"ok": True, "rimborsi": [], "rimborsato_cents": tot,
                                              "in_corso_cents": 0, "motivo": ""}
        riga, _ok = self.r._rimborso_dovuto_scheda(rif)
        self.assertTrue(riga["gia_rimborsato"], "PREMESSA: Stripe dice restituito: %r" % (riga,))
        s, c = self.g("GET", "/api/admin/rimborsi_dovuti", None, _AK_BLOCCO)
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual([r["riferimento"] for r in c["rimborsi"] if r["riferimento"] == rif], [],
                         "UNA RIGA GIA' RIMBORSATA E' TORNATA FRA CHI ASPETTA: %r" % (c,))
        self.assertNotIn(rif, c.get("soldi_mai_entrati", []), "%r" % (c,))

    def _venti_arbitri_insieme(self, rif):
        # GARA (cassetta degli attrezzi): 20 «Risolvi» nello STESSO istante, e la finestra fra
        # la domanda sul blocco e la divisione allargata a mano (20 ms): una gara non forzata e'
        # verde anche sul codice rotto.
        vera = fase83_server._blocco_mai_incassato

        def lenta(rec):
            esito = vera(rec)
            time.sleep(0.02)
            return esito

        cancello, esiti = threading.Barrier(20), []

        def uno():
            try:
                cancello.wait(5)
                s, c = self.g("POST", "/api/admin/controversia/risolvi",
                              {"riferimento": rif, "percentuale_ospite": 50}, _AK_BLOCCO)
                esiti.append((s, c.get("errore") or c.get("stato")))
            except Exception as e:                  # un guasto nel filo si scrive nell'esito
                esiti.append(("eccezione", repr(e)))

        with mock.patch.object(fase83_server, "_blocco_mai_incassato", side_effect=lenta):
            fili = [threading.Thread(target=uno) for _ in range(20)]
            for f in fili:
                f.start()
            for f in fili:
                f.join(30)
        self.assertEqual(len(esiti), 20, "PREMESSA: 20 esiti %r" % (esiti,))
        return esiti

    def test_GARA_venti_arbitri_insieme_su_soldi_mai_entrati_nessuno_divide(self):
        rif, _tot, _pi = self._scaduta_e_contestata("2027-05-18", "2027-05-20", 13)
        with self.assertLogs("core_auto.server", level="ERROR"):
            esiti = self._venti_arbitri_insieme(rif)
        self.assertEqual(sorted(set(esiti)), [(409, "pagamento_non_incassato")],
                         "VENTI ARBITRI INSIEME SU SOLDI MAI ENTRATI: %r" % (esiti,))
        self.assertEqual(self.movimenti(rif, "rimborso"), [])
        self.assertEqual(self.connect.bonifici, [])
        self.assertEqual(self.sis.garanzia.stato(rif)["stato"], "contestato")

    def test_GARA_gemello_venti_arbitri_con_la_carta_autorizzata_uno_solo_divide(self):
        # l'altra direzione: con la carta solo autorizzata si divide, ma UNA volta sola
        rif, _vt, tot = self.prenota("2027-05-18", "2027-05-20")
        self.paga_bloccato(rif, tot, n=14)
        self.assertTrue(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"), "PREMESSA")
        esiti = self._venti_arbitri_insieme(rif)
        self.assertEqual([e for e in esiti if e[0] == 200], [(200, "risolta")],
                         "VENTI ARBITRI INSIEME: le divisioni non sono UNA %r" % (esiti,))
        self.assertEqual(len(self.movimenti(rif, "rimborso")), 1,
                         "righe di rimborso: %r" % (self.movimenti(rif, "rimborso"),))

    def test_CR5_il_conto_dei_saltati_ha_un_nome_che_non_mente(self):
        # Rilievo 5: si salta ogni pagamento col blocco annullato (scaduto O annullato da una
        # cancellazione rimasta 'pagato'), non solo «autorizzazione scaduta». Il numero si dichiara.
        rif, tot, _pi = self._scaduta_e_contestata("2027-05-18", "2027-05-20", 12)
        self.stripe.rimborsi_di = lambda pi: {"ok": True, "rimborsi": [], "rimborsato_cents": tot,
                                              "in_corso_cents": 0, "motivo": ""}
        s, c = self.g("GET", "/api/admin/rimborsi_dovuti", None, _AK_BLOCCO)
        self.assertEqual((s, c.get("saltati_blocco_annullato")), (200, 1), "%r %r" % (s, c))
        self.assertNotIn("saltati_autorizzazione_scaduta", c)


class TestUnPagamentoConfermatoNonLasciaIlBonificoFermo(_BancoDeiSoldiDelServer):
    """C53-B1-5 (busta 8): dopo la conferma il bonifico dell'host passa da 'in_attesa' a
    'maturato'. Se quel passo falliva (archivio bloccato: `aggiorna_stato` risponde False) il
    ritorno non si guardava, il webhook rispondeva 200 e Stripe non ritentava MAI: il
    bonifico restava 'in_attesa' per sempre, l'host non veniva pagato, e nessun allarme
    (il Guardiano cerca i bonifici fermi solo fra i 'maturato')."""

    def test_se_il_bonifico_non_matura_Stripe_deve_RITENTARE_e_il_ritentativo_sana(self):
        self.pubblica("casa-mat")
        b = self.prenota("casa-mat", 10)
        rif = b["riferimento"]
        _deve(self.sis.payout.stato_di(rif) == "in_attesa", self.sis.payout.stato_di(rif))
        vero = self.sis.payout.aggiorna_stato

        def bloccato(prenotazione_id, nuovo):
            return False if nuovo == "maturato" else vero(prenotazione_id, nuovo)
        self.sis.payout.aggiorna_stato = bloccato
        s, c = self.paga(rif, "pi_mat")
        self.assertEqual(503, s, "IL BONIFICO E' RIMASTO FERMO E STRIPE NON RITENTERA': il "
                                 "webhook ha risposto %s %r" % (s, c))
        self.assertEqual("in_attesa", self.sis.payout.stato_di(rif))
        self.assertEqual("pagato", self.sis.pagamenti_pendenti.info(rif)["stato"])
        self.sis.payout.aggiorna_stato = vero            # l'archivio torna libero
        s, c = self.paga(rif, "pi_mat")                  # Stripe ritenta
        self.assertEqual(200, s, c)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif),
                         "il ritentativo non ha sanato il bonifico fermo")
        s, c = self.paga(rif, "pi_mat")                  # e una riconsegna in piu' non e' un 503
        self.assertEqual(200, s, "un bonifico GIA' maturato fa ritentare Stripe all'infinito: "
                                 "%r" % (c,))
        self.assertEqual(1, len(self.incassi(rif)), "%r" % (self.incassi(rif),))

    def test_finche_il_bonifico_resta_fermo_ANCHE_il_ritentativo_risponde_503(self):
        # il ritentativo passa da un'altra strada (il pagamento e' gia' 'pagato'): anche li'
        # un bonifico fermo non puo' diventare «gestito»
        self.pubblica("casa-mat2")
        b = self.prenota("casa-mat2", 10)
        rif = b["riferimento"]
        vero = self.sis.payout.aggiorna_stato
        self.sis.payout.aggiorna_stato = (
            lambda pid, nuovo: False if nuovo == "maturato" else vero(pid, nuovo))
        s1, c1 = self.paga(rif, "pi_mat2")
        _deve(s1 == 503, "PREMESSA: la prima consegna deve fallire", s1, c1)
        s2, c2 = self.paga(rif, "pi_mat2")               # ritenta con l'archivio ancora bloccato
        self.assertEqual(503, s2, "il ritentativo ha detto «gestito» con il bonifico ancora "
                                  "fermo: %r" % (c2,))
        self.assertEqual("in_attesa", self.sis.payout.stato_di(rif))


class TestUnaContestazioneDiCartaFermaIlBonifico(_BancoDeiSoldiDelServer):
    """C53-B1-4 (busta 8): nessuno gestiva `charge.dispute.created`. L'ospite contesta
    l'addebito con la sua banca, Stripe toglie importo e commissione dal NOSTRO saldo, e il
    bonifico all'host partiva lo stesso allo scadere della garanzia; nel registro niente.
    Stripe: «Non puoi emettere un rimborso al di fuori della procedura di contestazione quando
    ce n'e' una» -- decide una persona, quindi la garanzia si ferma come per un reclamo
    dell'ospite e lo dice un ERROR (che il Guardiano manda per email)."""

    def _pagata(self, slug, pi):
        self.pubblica(slug)
        b = self.prenota(slug, 10)
        rif = b["riferimento"]
        s, c = self.paga(rif, pi)
        _deve(s == 200, s, c)
        _deve(self.sis.garanzia.stato(rif)["stato"] == "in_garanzia",
              self.sis.garanzia.stato(rif))
        _deve(self.sis.payout.stato_di(rif) == "maturato", self.sis.payout.stato_di(rif))
        return rif

    def test_la_contestazione_FERMA_la_garanzia_e_il_bonifico_e_grida(self):
        rif = self._pagata("casa-dsp", "pi_dsp")
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp")
        self.assertEqual(200, s, c)
        self.assertEqual("contestato", self.sis.garanzia.stato(rif)["stato"],
                         "UNA CONTESTAZIONE DI CARTA NON FERMA LA GARANZIA: allo scadere il "
                         "bonifico all'host parte con i soldi che Stripe ci ha gia' tolto")
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))
        self.assertTrue(self.errori_con(righe, "chargeback", "dp_banco1"),
                        "nessun ERROR che dica la contestazione: %r" % (righe,))
        # il giro orario di produzione: rilascio delle garanzie scadute + bonifico
        for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                 dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])
        self.assertEqual([], self.connect.bonifici,
                         "dopo la contestazione il bonifico all'host e' partito: %r"
                         % (self.connect.bonifici,))

    def test_la_contestazione_su_un_bonifico_GIA_PARTITO_lo_dice(self):
        rif = self._pagata("casa-dsp2", "pi_dsp2")
        for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                 dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])
        _deve(self.sis.payout.stato_di(rif) == "in_transito", self.sis.payout.stato_di(rif))
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp2", dp="dp_banco2")
        self.assertEqual(200, s, c)
        self.assertTrue(self.errori_con(righe, "bonifico_gia_partito", "dp_banco2"),
                        "una contestazione su un bonifico gia' partito non grida: %r" % (righe,))

    def test_la_contestazione_su_un_pagamento_SCONOSCIUTO_grida_e_non_fa_ritentare(self):
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_mai_visto", dp="dp_banco3")
        self.assertEqual(200, s, c)
        self.assertTrue(self.errori_con(righe, "pagamento_sconosciuto", "dp_banco3"),
                        "una contestazione che non sappiamo a chi appartiene tace: %r" % (righe,))

    def test_se_la_garanzia_non_si_ferma_Stripe_deve_RITENTARE(self):
        self._pagata("casa-dsp4", "pi_dsp4")
        self.sis.garanzia.contesta = lambda *a, **k: {"ok": False, "motivo": "archivio"}
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp4", dp="dp_banco4")
        self.assertEqual(503, s, "la garanzia non si e' fermata e il webhook dice «gestito»: "
                                 "%r" % (c,))
        self.assertTrue(self.errori_con(righe, "dp_banco4"), "%r" % (righe,))

    def test_se_il_bonifico_non_si_trattiene_Stripe_deve_RITENTARE(self):
        rif = self._pagata("casa-dsp5", "pi_dsp5")
        self.sis.payout.aggiorna_stato = lambda *a, **k: False
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp5", dp="dp_banco5")
        self.assertEqual(503, s, "il bonifico e' rimasto pagabile e il webhook dice «gestito»: "
                                 "%r" % (c,))
        self.assertEqual("maturato", self.sis.payout.stato_di(rif))
        self.assertTrue(self.errori_con(righe, "bonifico_non_trattenuto", "dp_banco5"),
                        "%r" % (righe,))

    def test_una_garanzia_MAI_APERTA_non_fa_ritentare_ma_il_bonifico_si_ferma(self):
        # senza garanzia il bonifico e' l'UNICA protezione: i giri dei bonifici fermi pagano
        # chi non ha una garanzia aperta
        rif = self._pagata("casa-dsp6", "pi_dsp6")
        self.sis.garanzia.contesta = lambda *a, **k: {"ok": False, "motivo": "non_trovata"}
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp6", dp="dp_banco6")
        self.assertEqual(200, s, "ritentare non fa nascere una garanzia: %r" % (c,))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif))
        self.assertTrue(self.errori_con(righe, "chargeback", "dp_banco6"), "%r" % (righe,))

    def test_se_la_ricerca_ESPLODE_Stripe_ritenta_e_il_registro_lo_dice(self):
        # D19: l'archivio illeggibile si costruisce a mano
        import sqlite3

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.pagamenti_pendenti.per_payment_intent = esplode
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_dsp7", dp="dp_banco7")
        self.assertEqual(503, s, "%r" % (c,))
        self.assertTrue(self.errori_con(righe, "contestazione_esplosa", "dp_banco7",
                                        "|exc_info:OperationalError"), "%r" % (righe,))


class TestUnSoggiornoGiaIniziatoNonSiCancellaDalVoucher(_BancoDeiSoldiDelServer):
    """(m) in RIPRENDI_QUI, misurato l'11/10 sul prodotto (banco vero, Stripe e Connect finti
    al bordo). Delle tre strade verso un rimborso, la cancellazione dell'ospite dal voucher era
    l'unica senza il freno delle altre due (host: `escrow_gia_liquidato`; admin:
    `_garanzia_gia_divisa`). Due danni:
    (1) un soggiorno GIA' FINITO si cancellava: 200, meta' dei soldi indietro con la politica
        flessibile e il Credito Viaggio coniato, perche' «giorno d'arrivo passato» contava come
        «giorno d'arrivo» (la politica promette i rimborsi PRIMA dell'arrivo);
    (2) con la garanzia gia' chiusa a favore dell'host la riga del suo bonifico veniva TOLTA:
        un host senza Stripe collegato (bonifico a mano) non veniva pagato MAI, e i suoi soldi
        restavano a noi. Misurato su quattro politiche su quattro."""

    def _casa(self, slug, politica="flessibile"):
        self.pubblica(slug, politica)
        s, c = self.g("POST", "/api/host/disponibilita_range",
                      {"alloggio_id": slug, "da": _fra(-8), "a": _fra(0), "unita_totali": 1,
                       "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)

    def _pagata(self, slug, giorni_all_arrivo, pi):
        b = self.prenota(slug, giorni_all_arrivo)
        s, c = self.paga(b["riferimento"], pi)
        _deve(s == 200, s, c)
        return b

    def _giro_orario(self):
        # il giro di produzione (avvia_server): rilascio delle garanzie scadute + bonifico
        for r in self.sis.garanzia.auto_rilascia(dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])

    def _cancella(self, b):
        # «adesso» e' l'ora VERA anche per il preventivo: la prenotazione e' stata fatta prima
        # (orologio del preventivo fermo, come in tutto il file), la cancellazione arriva oggi
        with mock.patch.object(fase59_concierge, "time", time):
            return self.g("POST", "/api/concierge/cancella",
                          {"voucher_token": b["voucher_token"]})

    def _rimborsi_nel_giornale(self, rif):
        return [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "rimborso"]

    def test_un_soggiorno_GIA_FINITO_non_si_cancella_dal_voucher(self):
        self._casa("casa-fin")
        b = self._pagata("casa-fin", -4, "pi_fin")       # arrivato 4 giorni fa, partito 2 giorni fa
        rif = b["riferimento"]
        pieno = self.sis.payout.info(rif)["minori"]
        _deve(self.sis.garanzia.stato(rif)["stato"] == "in_garanzia",
              "PREMESSA: il giro orario non e' ancora passato", self.sis.garanzia.stato(rif))
        s, c = self._cancella(b)
        self.assertEqual((409, "soggiorno_iniziato"), (s, (c or {}).get("errore")),
                         "UN SOGGIORNO FINITO SI E' CANCELLATO DAL VOUCHER: %s %r" % (s, c))
        # e NIENTE effetti: pagamento, garanzia, bonifico e giornale come prima
        self.assertEqual("pagato", self.sis.pagamenti_pendenti.info(rif)["stato"])
        self.assertEqual("in_garanzia", self.sis.garanzia.stato(rif)["stato"])
        self.assertEqual(("maturato", pieno), (self.sis.payout.stato_di(rif),
                                               self.sis.payout.info(rif)["minori"]))
        self.assertEqual([], self.connect.bonifici)
        self.assertEqual([], self._rimborsi_nel_giornale(rif))

    def test_dopo_che_la_garanzia_ha_pagato_l_host_il_suo_bonifico_a_mano_RESTA(self):
        _deve(self.sis.registro_host.imposta_stripe_account(self.hid, ""),
              "PREMESSA: l'host deve restare senza Stripe (bonifico a mano)")
        self._casa("casa-man")
        b = self._pagata("casa-man", -4, "pi_man")
        rif = b["riferimento"]
        self._giro_orario()
        st = self.sis.garanzia.stato(rif)
        _deve(st["stato"] == "rilasciato" and self.sis.payout.stato_di(rif) == "maturato"
              and self.connect.bonifici == [],
              "PREMESSA: garanzia rilasciata, bonifico a mano ancora da fare", st,
              self.sis.payout.stato_di(rif), self.connect.bonifici)
        dovuto = int(st["host_riceve_cents"])
        s, c = self._cancella(b)
        self.assertEqual(409, s, "cancellato un soggiorno gia' pagato all'host: %r" % (c,))
        self.assertEqual(("maturato", dovuto),
                         (self.sis.payout.stato_di(rif),
                          (self.sis.payout.info(rif) or {}).get("minori")),
                         "L'HOST HA OSPITATO E NON SARA' MAI PAGATO: la riga del suo bonifico "
                         "a mano e' sparita")
        self.assertEqual(dovuto, self.sis.payout.da_pagare(self.hid, "EUR"))

    def test_con_la_garanzia_chiusa_PRIMA_dell_arrivo_la_cancellazione_non_tocca_i_soldi(self):
        # la garanzia e' gia' dell'host prima dell'arrivo, e la strada e' quella delle altre
        # due -- l'assistenza. Fino al 14/10 ci si arrivava premendo «tutto ok» in anticipo;
        # dalla riparazione (ad) la rotta lo rifiuta (`non_ancora_arrivato`, guardia
        # `test_ad_PRIMA_dell_arrivo_i_due_pulsanti_non_valgono`). Il freno della cancellazione
        # resta la seconda difesa (D19): lo stato si costruisce a mano, con la stessa scrittura
        # della rotta (host senza Stripe: nessun bonifico da far partire).
        _deve(self.sis.registro_host.imposta_stripe_account(self.hid, ""),
              "PREMESSA: l'host deve restare senza Stripe (bonifico a mano)")
        self._casa("casa-ok")
        b = self._pagata("casa-ok", 20, "pi_ok")
        rif = b["riferimento"]
        c = self.sis.garanzia.conferma_ospite(rif)
        _deve(c.get("ok"), "PREMESSA: la garanzia doveva passare all'host", c)
        dovuto = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        s, c = self._cancella(b)
        self.assertEqual((409, "escrow_gia_liquidato"), (s, (c or {}).get("errore")),
                         "la cancellazione e' passata con la garanzia gia' dell'host: %s %r"
                         % (s, c))
        self.assertEqual("pagato", self.sis.pagamenti_pendenti.info(rif)["stato"])
        self.assertEqual(("maturato", dovuto),
                         (self.sis.payout.stato_di(rif),
                          (self.sis.payout.info(rif) or {}).get("minori")))
        self.assertEqual([], self._rimborsi_nel_giornale(rif))

    def test_il_GIORNO_D_ARRIVO_si_cancella_ancora_con_la_politica(self):
        # l'altra direzione (ferrea 10): il freno e' sul giorno DOPO l'arrivo, non sul giorno
        # stesso, dove la flessibile promette la meta'. «Oggi» si conta come il server, nel
        # fuso dell'alloggio: a cavallo della mezzanotte puo' essere ieri o domani per il PC.
        self._casa("casa-oggi")
        fuso = self.r._fuso_alloggio("casa-oggi")
        oggi = datetime.date.today()
        if fuso:
            from zoneinfo import ZoneInfo
            oggi = datetime.datetime.now(ZoneInfo(fuso)).date()
        b = self._pagata("casa-oggi", (oggi - datetime.date.today()).days, "pi_oggi")
        s, c = self._cancella(b)
        self.assertEqual(200, s, "il giorno d'arrivo non si cancella piu': %r" % (c,))
        self.assertEqual(int(b["prezzo_guest_cents"]) // 2, int(c["rimborso_cents"]), c)

    def test_ripetere_la_cancellazione_risponde_ancora_gia_cancellata(self):
        # i freni guardano SOLO una prenotazione pagata e viva: un replay (il pagamento e' gia'
        # 'rimborsato') resta quello di sempre, anche con la garanzia chiusa dalla penale
        self._casa("casa-rip", "moderata")
        b = self._pagata("casa-rip", 2, "pi_rip")          # moderata a 2 giorni: meta' e meta'
        rif = b["riferimento"]
        s, c = self._cancella(b)
        _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "risolto",
              "PREMESSA: prima cancellazione con penale", s, c, self.sis.garanzia.stato(rif))
        s, c = self._cancella(b)
        self.assertEqual((200, "gia_cancellata"), (s, (c or {}).get("stato")),
                         "il replay di una cancellazione non risponde piu' «gia' cancellata»: %r"
                         % (c,))
        self.assertEqual(0, c["credito_viaggio_cents"])

    def test_il_freno_scatta_ALLA_MEZZANOTTE_che_chiude_il_giorno_d_arrivo(self):
        # lo stesso confine del preventivo (fase59: `self._now() >= fine`): alla mezzanotte che
        # chiude il giorno d'arrivo il soggiorno e' iniziato; un secondo prima no
        self._casa("casa-mez")
        b1 = self._pagata("casa-mez", -4, "pi_mez1")
        b2 = self._pagata("casa-mez", -7, "pi_mez2")
        conc = self.sis.concierge
        fine1 = conc._fine_giorno_arrivo("casa-mez", _fra(-4))
        fine2 = conc._fine_giorno_arrivo("casa-mez", _fra(-7))
        with mock.patch.object(fase59_concierge, "time", mock.Mock(time=lambda: fine1)):
            s, c = self.g("POST", "/api/concierge/cancella",
                          {"voucher_token": b1["voucher_token"]})
        self.assertEqual((409, "soggiorno_iniziato"), (s, (c or {}).get("errore")),
                         "alla mezzanotte il giorno d'arrivo e' finito: %s %r" % (s, c))
        with mock.patch.object(fase59_concierge, "time", mock.Mock(time=lambda: fine2 - 1)):
            s, c = self.g("POST", "/api/concierge/cancella",
                          {"voucher_token": b2["voucher_token"]})
        self.assertEqual(200, s, "un secondo prima della mezzanotte e' ancora il giorno "
                                 "d'arrivo: %r" % (c,))


class TestUnaControversiaApertaFermaISoldi(_BancoDeiSoldiDelServer):
    """F1, F2 e (ad) in RIPRENDI_QUI. F1 e F2 li ha trovati la macchina delle combinazioni il
    13/10 (campione da 3 a 6 gesti); (ad) e' uscito il 14/10 rileggendo il libro col fondatore.

    F1: «segnala un problema» -> l'ospite cancella -> l'arbitro divide. La cancellazione
        toglieva la riga del bonifico e lasciava la controversia aperta; poi l'arbitro decideva
        la quota dell'host, ma senza quella riga il bonifico usciva muto: l'host collegato non
        era pagato MAI e i suoi soldi restavano alla piattaforma.
    F2: con la contestazione della BANCA aperta, cancellare e arbitrare scrivevano numeri su
        soldi che la banca aveva gia' ripreso, e il pulsante del rimborso rispondeva 502.
        Stripe: «Non puoi emettere un rimborso al di fuori della procedura di contestazione
        quando ce n'e' una» (docs.stripe.com/disputes/how-disputes-work, letto il 13/10).
    (ad): la regola del fondatore (D-10 nel libro) e' «da quando arriva [...] 24 ore per dire
        se va bene o se ci sono problemi. Dopo le 24 ore non puo' fare piu' niente». Il codice
        accettava i due pulsanti in qualunque momento dopo il pagamento.

    Il comportamento che queste prove pretendono (progetto del 13/10, una regola sola come i
    freni dell'11/10): finche' una controversia e' aperta, cancellare (ospite e host) non
    muove soldi -> 409 `controversia_aperta`; con la contestazione della banca anche l'arbitro
    -> 409 `decide_la_banca`. I due pulsanti valgono solo fra l'arrivo e lo sblocco della
    garanzia: prima `non_ancora_arrivato`, dopo `finestra_chiusa`.

    ⚠️ COSA NON GUARDANO (D18 punto 3): i rimborsi dell'admin dal pannello durante una
    controversia; la cancellazione dell'host DOPO l'arrivo; il giro orario che rilascia."""

    def _pagata(self, slug, giorni_all_arrivo, pi, politica="moderata"):
        self.pubblica(slug, politica)
        b = self.prenota(slug, giorni_all_arrivo)
        s, c = self.paga(b["riferimento"], pi)
        _deve(s == 200, s, c)
        return b

    def _segnalata(self, rif):
        """La controversia dell'ospite costruita A MANO con gli stessi due effetti della rotta
        (garanzia contestata, bonifico trattenuto): cosi' la prova di F1 non dipende dalla
        regola dell'arrivo, che e' un'altra riparazione (D19: lo stato si costruisce)."""
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia doveva poter diventare contestata")
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto") is True,
              "PREMESSA: il bonifico doveva fermarsi")

    def _fotografia(self, rif):
        return {"pagamento": self.sis.pagamenti_pendenti.info(rif)["stato"],
                "garanzia": (self.sis.garanzia.stato(rif) or {}).get("stato"),
                "bonifico": self.sis.payout.stato_di(rif),
                "quota": (self.sis.payout.info(rif) or {}).get("minori"),
                "rimborsi": [m.get("importo_cents") for m in self.sis.finanza.movimenti(rif)
                             if m.get("tipo") == "rimborso"],
                "bonificati": list(self.connect.bonifici)}

    def _cancella_ospite(self, b):
        with mock.patch.object(fase59_concierge, "time", time):
            return self.g("POST", "/api/concierge/cancella",
                          {"voucher_token": b["voucher_token"]})

    def _cancella_host(self, rif):
        return self.g("POST", "/api/host/cancella", {"riferimento": rif},
                      {"X-Host-Token": self.tok})

    def _arbitro(self, rif, percentuale_ospite):
        return self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": percentuale_ospite},
                      {"X-Admin-Key": "ak"})

    def test_F1_con_la_controversia_aperta_l_ospite_NON_cancella(self):
        b = self._pagata("casa-f1a", 2, "pi_f1a")
        rif = b["riferimento"]
        self._segnalata(rif)
        prima = self._fotografia(rif)
        s, c = self._cancella_ospite(b)
        self.assertEqual((409, "controversia_aperta"), (s, (c or {}).get("errore")),
                         "CANCELLATA CON LA CONTROVERSIA APERTA: %s %r" % (s, c))
        self.assertEqual(prima, self._fotografia(rif), "la cancellazione rifiutata ha mosso soldi")

    def test_F1_con_la_controversia_aperta_l_host_NON_cancella(self):
        b = self._pagata("casa-f1b", 2, "pi_f1b")
        rif = b["riferimento"]
        self._segnalata(rif)
        prima = self._fotografia(rif)
        s, c = self._cancella_host(rif)
        self.assertEqual((409, "controversia_aperta"), (s, (c or {}).get("errore")),
                         "L'HOST HA CANCELLATO CON LA CONTROVERSIA APERTA: %s %r" % (s, c))
        self.assertEqual(prima, self._fotografia(rif), "la cancellazione rifiutata ha mosso soldi")

    def test_F1_segnala_cancella_arbitro_e_l_host_collegato_RICEVE_la_sua_quota(self):
        """Il danno vero di F1, guardato alla fine e non a meta': chi tenta di cancellare in
        mezzo non deve far sparire il bonifico che l'arbitro poi decide."""
        b = self._pagata("casa-f1c", 2, "pi_f1c")
        rif = b["riferimento"]
        self._segnalata(rif)
        self._cancella_ospite(b)                 # qualunque cosa risponda, non deve rompere
        s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        st = self.sis.garanzia.stato(rif)
        quota = int(st["host_riceve_cents"])
        _deve(quota > 0, "PREMESSA: meta' all'host", st)
        self.assertEqual([("acct_banco", quota, "EUR", rif)], self.connect.bonifici,
                         "L'HOST COLLEGATO NON E' STATO PAGATO: garanzia %r, bonifici %r"
                         % (st, self.connect.bonifici))

    def test_F2_con_la_contestazione_della_BANCA_niente_cancellazioni_e_niente_arbitro(self):
        b = self._pagata("casa-f2", 2, "pi_f2")
        rif = b["riferimento"]
        s, c = self.contestazione("pi_f2")
        _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "contestato",
              "PREMESSA: la contestazione della banca doveva fermare la garanzia", s, c,
              self.sis.garanzia.stato(rif))
        prima = self._fotografia(rif)
        esiti = {"ospite": self._cancella_ospite(b), "host": self._cancella_host(rif),
                 "arbitro": self._arbitro(rif, 50)}
        visti = {k: (s, (c or {}).get("errore")) for k, (s, c) in esiti.items()}
        self.assertEqual({"ospite": (409, "controversia_aperta"),
                          "host": (409, "controversia_aperta"),
                          "arbitro": (409, "decide_la_banca")}, visti,
                         "CON LA BANCA CHE CONTESTA QUALCUNO HA MOSSO I SOLDI: %r" % (esiti,))
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_F2_quando_la_banca_ha_DECISO_l_arbitro_puo_chiudere(self):
        # l'altro verso (D18 punto 2): il freno non deve lasciare i soldi fermi per sempre
        b = self._pagata("casa-f2-chiusa", 2, "pi_f2c")
        rif = b["riferimento"]
        s, c = self.contestazione("pi_f2c", dp="dp_banco_chiusa")
        _deve(s == 200, "PREMESSA: contestazione della banca registrata", s, c)
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 100, "la_banca_ha_deciso": True,
                       "esito_banca": "vinta"},
                      {"X-Admin-Key": "ak"})
        self.assertEqual(200, s, "con la banca che ha deciso l'arbitro deve poter chiudere: %r"
                         % (c,))
        self.assertEqual("risolto", self.sis.garanzia.stato(rif)["stato"])

    # ── ST3/CP5 (campagna 8/11): il pulsante «Risolvi» del pannello non manda mai
    #    `la_banca_ha_deciso`, e nessuno ascoltava `charge.dispute.closed`: soldi fermi per sempre
    def _chiusura(self, pi, dp, esito):
        return self.evento("charge.dispute.closed",
                           {"id": dp, "object": "dispute", "payment_intent": pi,
                            "charge": "ch_banco", "amount": 20000, "currency": "eur",
                            "status": esito}, evt_id="evt_chiusa_" + dp)

    def test_ST3_chiusa_dalla_banca_l_arbitro_decide_senza_spunta_e_lo_si_dice(self):
        b = self._pagata("casa-st3", 2, "pi_st3")
        rif = b["riferimento"]
        s, c = self.contestazione("pi_st3", dp="dp_st3")
        _deve(s == 200, "PREMESSA: contestazione della banca registrata", s, c)
        # «won» (22/11): con «lost» questa prova pretendeva proprio il buco trovato da TLA+
        # (l'arbitro che rimborsa l'ospite gia' rimborsato dalla banca); la persa ha le sue
        # prove qui sotto, `test_PERSA_*`
        with self.ascolta() as righe:
            s, c = self._chiusura("pi_st3", "dp_st3", "won")
        self.assertEqual(200, s, c)
        self.assertTrue(self.errori_con(righe, "chargeback_chiuso", "dp_st3", "won"),
                        "la banca ha chiuso la contestazione e nessuno lo sa: %r" % (righe,))
        s, c = self._arbitro(rif, 100)
        self.assertEqual(200, s, "la banca ha deciso e l'arbitro resta bloccato: %r" % (c,))
        self.assertEqual("risolto", self.sis.garanzia.stato(rif)["stato"])

    def test_ST3_la_chiusura_di_UN_ALTRA_contestazione_non_sblocca(self):
        b = self._pagata("casa-st3b", 2, "pi_st3b")
        rif = b["riferimento"]
        self.contestazione("pi_st3b", dp="dp_st3b")
        self._chiusura("pi_altro", "dp_altra", "won")
        s, c = self._arbitro(rif, 50)
        self.assertEqual((409, "decide_la_banca"), (s, (c or {}).get("errore")), c)

    # ── TLA+ (22/11, strumenti_verifica\tla\Garanzia.tla, NUOVE=TRUE, invariante «Soldi»):
    #    BancaApre -> BancaDecide «persa» (100 tornati all'ospite DALLA BANCA) -> Arbitro: la
    #    rotta guardava solo che la banca avesse CHIUSO, non COME. Con p=0 all'host 90, con
    #    p=100 un altro rimborso all'ospite: fino a 190 usciti su 100 incassati. Decisione
    #    (fondatore 22/11, «tu conosci la macchina e devi tutelarmi»): contestazione PERSA =
    #    niente rimborso, niente bonifico da questa prenotazione, il bonifico gia' partito si
    #    recupera dall'host (Stripe: «If you lose, reverse the transfer», connect/disputes).
    def _persa(self, slug, pi, dp):
        b = self._pagata(slug, 2, pi)
        rif = b["riferimento"]
        s, c = self.contestazione(pi, dp=dp)
        _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "contestato",
              "PREMESSA: contestazione della banca registrata", s, c)
        s, c = self._chiusura(pi, dp, "lost")
        _deve(s == 200, "PREMESSA: la banca chiude la contestazione PERSA", s, c)
        return rif

    def _nessun_soldo_mosso_dopo_la_persa(self, rif, s, c, quale):
        fot = self._fotografia(rif)
        self.assertEqual([], fot["rimborsi"], "%s: RIMBORSO ALL'OSPITE DOPO UNA CONTESTAZIONE "
                         "PERSA (la banca gli ha gia' ridato i soldi): %r %r" % (quale, fot, c))
        self.assertEqual([], fot["bonificati"], "%s: BONIFICO ALL'HOST DOPO UNA CONTESTAZIONE "
                         "PERSA (i soldi li ha la banca): %r %r" % (quale, fot, c))
        self.assertNotIn(fot["bonifico"], ("in_attesa", "maturato", "in_transito", "pagato"),
                         "%s: la riga del bonifico resta PAGABILE dal giro orario: %r" % (quale, fot))
        st = self.sis.garanzia.stato(rif) or {}
        self.assertEqual((0, 0), (int(st.get("host_riceve_cents") or 0),
                                  int(st.get("ospite_rimborso_cents") or 0)),
                         "%s: la garanzia scrive soldi dovuti dopo la persa: %r" % (quale, st))
        self.assertNotEqual("contestato", st.get("stato"),
                            "%s: la pratica resta aperta per sempre: %r" % (quale, st))
        self.assertEqual((200, 0, 0), (s, (c or {}).get("rimborso_cliente_cents"),
                                       (c or {}).get("va_all_host_cents")),
                         "%s: la risposta non dice «niente a nessuno»: %s %r" % (quale, s, c))

    def test_PERSA_l_arbitro_non_rimborsa_l_ospite_e_non_paga_l_host(self):
        for p in (0, 50, 100):
            with self.subTest(percentuale_ospite=p):
                rif = self._persa("casa-persa%d" % p, "pi_persa%d" % p, "dp_persa%d" % p)
                s, c = self._arbitro(rif, p)
                self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "arbitro %d%%" % p)

    def test_PERSA_il_bonifico_gia_partito_si_dice_da_recuperare_dall_host(self):
        b = self._pagata("casa-persa-partito", 2, "pi_persa_partito")
        rif = b["riferimento"]
        pd = self.sis.payout
        if pd.stato_di(rif) == "in_attesa":
            _deve(pd.aggiorna_stato(rif, "maturato") is True, "PREMESSA: riga maturata")
        _deve(pd.aggiorna_stato(rif, "in_transito") is True,
              "PREMESSA: il bonifico parte PRIMA della contestazione", pd.info(rif))
        self.contestazione("pi_persa_partito", dp="dp_persa_partito")
        s, c = self._chiusura("pi_persa_partito", "dp_persa_partito", "lost")
        _deve(s == 200, "PREMESSA: la banca chiude PERSA", s, c)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 0)
        self.assertEqual([], self._fotografia(rif)["bonificati"], "UN SECONDO BONIFICO ALL'HOST")
        self.assertEqual([], self._fotografia(rif)["rimborsi"], "UN RIMBORSO ALL'OSPITE")
        self.assertTrue(self.errori_con(righe, "PERSA", "recuperat", rif),
                        "il bonifico gia' partito dopo una contestazione persa non si dice da "
                        "recuperare dall'host: %r" % (righe,))

    def test_PERSA_la_spunta_senza_l_esito_della_banca_non_muove_soldi(self):
        """`la_banca_ha_deciso` serve quando l'avviso di Stripe non e' arrivato: allora la
        macchina non sa COME ha deciso la banca, e deve dirlo chi arbitra (`esito_banca`)."""
        b = self._pagata("casa-spunta", 2, "pi_spunta")
        rif = b["riferimento"]
        self.contestazione("pi_spunta", dp="dp_spunta")
        prima = self._fotografia(rif)
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 0, "la_banca_ha_deciso": True},
                      {"X-Admin-Key": "ak"})
        self.assertEqual((422, "esito_banca_mancante"), (s, (c or {}).get("errore")),
                         "SPUNTA SENZA ESITO: l'arbitro ha mosso soldi alla cieca: %s %r" % (s, c))
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 0, "la_banca_ha_deciso": True,
                       "esito_banca": "persa"}, {"X-Admin-Key": "ak"})
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "spunta con esito persa")

    # ── COME ha chiuso la banca: l'esito si legge dall'avviso di Stripe, e quando non dice dove
    #    sono i soldi (o non si legge) lo dice chi arbitra, mai la macchina a caso
    def _chiusa_con(self, slug, pi, dp, esito):
        b = self._pagata(slug, 2, pi)
        rif = b["riferimento"]
        s, c = self.contestazione(pi, dp=dp)
        _deve(s == 200, "PREMESSA: contestazione della banca registrata", s, c)
        s, c = self._chiusura(pi, dp, esito)
        _deve(s == 200, "PREMESSA: la banca chiude", esito, s, c)
        return rif

    def _arbitro_con(self, rif, **campi):
        corpo = {"riferimento": rif, "percentuale_ospite": 50}
        corpo.update(campi)
        return self.g("POST", "/api/admin/controversia/risolvi", corpo, {"X-Admin-Key": "ak"})

    def test_ESITO_warning_closed_l_arbitro_divide_come_con_la_vinta(self):
        rif = self._chiusa_con("casa-esito-wc", "pi_esito_wc", "dp_esito_wc", "warning_closed")
        s, c = self._arbitro(rif, 50)
        self.assertEqual((200, 8700, 8700), (s, (c or {}).get("rimborso_cliente_cents"),
                                             (c or {}).get("va_all_host_cents")), c)

    def test_ESITO_prevented_non_muove_soldi_finche_chi_arbitra_non_lo_dice(self):
        b = self._pagata("casa-esito-prev", 2, "pi_esito_prev")
        rif = b["riferimento"]
        self.contestazione("pi_esito_prev", dp="dp_esito_prev")
        with self.ascolta() as righe:
            s, c = self._chiusura("pi_esito_prev", "dp_esito_prev", "prevented")
        self.assertTrue(self.errori_con(righe, "chargeback_chiuso", "dp_esito_prev",
                                        "Stripe non spiega"), righe)
        self.assertFalse(self.errori_con(righe, "chargeback_chiuso", "Vinta o chiusa"), righe)
        prima = self._fotografia(rif)
        s, c = self._arbitro(rif, 50)
        self.assertEqual((422, "esito_banca_mancante", "prevented"),
                         (s, (c or {}).get("errore"), (c or {}).get("esito_stripe")), c)
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        s, c = self._arbitro_con(rif, esito_banca="persa")
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "prevented detta persa")

    def test_ESITO_chi_arbitra_non_smentisce_stripe(self):
        for esito_stripe, detto in (("lost", "vinta"), ("won", "persa")):
            with self.subTest(stripe=esito_stripe, detto=detto):
                rif = self._chiusa_con("casa-smentita-" + esito_stripe, "pi_sm_" + esito_stripe,
                                       "dp_sm_" + esito_stripe, esito_stripe)
                prima = self._fotografia(rif)
                s, c = self._arbitro_con(rif, esito_banca=detto)
                self.assertEqual((409, "esito_banca_diverso_da_stripe", esito_stripe),
                                 (s, (c or {}).get("errore"), (c or {}).get("esito_stripe")), c)
                self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        rif = self._chiusa_con("casa-confermata", "pi_confermata", "dp_confermata", "lost")
        s, c = self._arbitro_con(rif, esito_banca="persa")
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "persa detta persa")

    def test_ESITO_scritto_male_si_rifiuta(self):
        rif = self._chiusa_con("casa-esito-male", "pi_esito_male", "dp_esito_male", "won")
        prima = self._fotografia(rif)
        for detto in ("PERSA", "lost", "", 1, True):
            with self.subTest(detto=detto):
                s, c = self._arbitro_con(rif, esito_banca=detto)
                self.assertEqual((422, "esito_banca_non_valido"), (s, (c or {}).get("errore")), c)
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ESITO_due_avvisi_che_non_dicono_la_stessa_cosa_lo_dice_chi_arbitra(self):
        rif = self._chiusa_con("casa-due-avvisi", "pi_due_avvisi", "dp_due_avvisi", "lost")
        s, c = self.evento("charge.dispute.closed",
                           {"id": "dp_due_avvisi", "object": "dispute",
                            "payment_intent": "pi_due_avvisi", "charge": "ch_banco",
                            "amount": 20000, "currency": "eur", "status": "won"},
                           evt_id="evt_seconda_chiusa")
        _deve(s == 200, "PREMESSA: il secondo avviso arriva", s, c)
        prima = self._fotografia(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        self.assertEqual((422, "esito_banca_mancante", "discordanti"),
                         (s, (c or {}).get("errore"), (c or {}).get("esito_stripe")), c)
        self.assertTrue(self.errori_con(righe, "DISCORDANTI", "dp_due_avvisi", "lost,won"), righe)
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ESITO_avviso_illeggibile_lo_dice_chi_arbitra(self):
        rif = self._chiusa_con("casa-avviso-rotto", "pi_avviso_rotto", "dp_avviso_rotto", "lost")
        prima = self._fotografia(rif)
        casi = {"corpo_non_json": (["{non e' json"], "illeggibile"),
                "senza_status": (['{"data": {"object": {"id": "dp"}}}'], "illeggibile"),
                "status_vuoto": (['{"data": {"object": {"status": ""}}}'], "illeggibile"),
                "status_non_testo": (['{"data": {"object": {"status": 3}}}'], "illeggibile"),
                "oggetto_non_dizionario": (['{"data": {"object": [1]}}'], "illeggibile"),
                "una_persa_e_una_rotta": (['{"data": {"object": {"status": "lost"}}}', "{"],
                                          "illeggibile"),
                "senza_avvisi": ([], "")}
        for nome, (corpi, atteso) in casi.items():
            with self.subTest(caso=nome):
                with mock.patch.object(self.sis.eventi_stripe, "corpi_del_fatto",
                                       return_value=corpi), self.ascolta() as righe:
                    s, c = self._arbitro(rif, 50)
                self.assertEqual((422, "esito_banca_mancante", atteso),
                                 (s, (c or {}).get("errore"), (c or {}).get("esito_stripe")), c)
                self.assertEqual(bool(atteso), bool(self.errori_con(
                    righe, "AVVISO DI STRIPE ILLEGGIBILE", "dp_avviso_rotto")), righe)
                self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ESITO_archivio_che_non_risponde_non_decide_nemmeno_sulla_parola(self):
        # silent-failure-hunter (23/11): era «nessun avviso», e chi arbitra decideva a vuoto
        # proprio quando Stripe non poteva smentirlo
        rif = self._chiusa_con("casa-arch-giu", "pi_arch_giu", "dp_arch_giu", "lost")
        prima = self._fotografia(rif)
        for corpo in ({}, {"la_banca_ha_deciso": True, "esito_banca": "vinta"}):
            with self.subTest(corpo=corpo):
                with mock.patch.object(self.sis.eventi_stripe, "corpi_del_fatto",
                                       side_effect=RuntimeError("archivio giu'")), \
                        self.ascolta() as righe:
                    s, c = self._arbitro_con(rif, **corpo)
                self.assertEqual((503, "archivio_illeggibile"), (s, (c or {}).get("errore")), c)
                self.assertTrue(self.errori_con(righe, "ARCHIVIO DEI WEBHOOK ILLEGGIBILE",
                                                "dp_arch_giu", "|exc_info:RuntimeError"), righe)
                self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ESITO_senza_archivio_dei_webhook_lo_dice_chi_arbitra(self):
        # mutazione mirata (23/11): un sistema senza archivio non e' un archivio rotto (503):
        # non c'e' avviso, e con la spunta l'esito lo dice chi arbitra
        b = self._pagata("casa-senza-archivio", 2, "pi_senza_archivio")
        rif = b["riferimento"]
        self.contestazione("pi_senza_archivio", dp="dp_senza_archivio")
        with mock.patch.object(self.sis, "eventi_stripe", None):
            s, c = self._arbitro(rif, 50)
            self.assertEqual((409, "decide_la_banca"), (s, (c or {}).get("errore")), c)
            s, c = self._arbitro_con(rif, la_banca_ha_deciso=True)
            self.assertEqual((422, "esito_banca_mancante", ""),
                             (s, (c or {}).get("errore"), (c or {}).get("esito_stripe")), c)
            s, c = self._arbitro_con(rif, la_banca_ha_deciso=True, esito_banca="persa")
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "senza archivio, detta persa")

    def test_la_percentuale_fuori_misura_si_rifiuta_e_non_muove_soldi(self):
        # mutazione mirata (23/11): la riga e' solo andata a capo, ma e' nel diff e nessuna
        # prova di queste ne guardava i confini
        b = self._pagata("casa-pct-fuori", 2, "pi_pct_fuori")
        rif = b["riferimento"]
        self._segnalata(rif)
        prima = self._fotografia(rif)
        for pct in (150, 100.5, -1, True, "50", None):
            with self.subTest(percentuale_ospite=pct):
                s, c = self._arbitro(rif, pct)
                self.assertEqual((422, "percentuale_o_importo_mancante"),
                                 (s, (c or {}).get("errore")), c)
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        s, c = self._arbitro(rif, 100)
        self.assertEqual((200, 17400, 0), (s, (c or {}).get("rimborso_cliente_cents"),
                                           (c or {}).get("va_all_host_cents")), c)

    def test_GARA_la_garanzia_illeggibile_sotto_il_lucchetto_ferma_tutto(self):
        b = self._pagata("casa-rilettura-rotta", 2, "pi_rilettura_rotta")
        rif = b["riferimento"]
        self._segnalata(rif)
        prima = self._fotografia(rif)
        vero, chiamate = self.sis.garanzia.stato, []

        def la_seconda_esplode(r):
            chiamate.append(r)
            if len(chiamate) == 2:
                raise RuntimeError("archivio della garanzia giu'")
            return vero(r)
        with mock.patch.object(self.sis.garanzia, "stato", side_effect=la_seconda_esplode), \
                self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        self.assertEqual((503, "service_unavailable"), (s, (c or {}).get("errore")), c)
        self.assertTrue(self.errori_con(righe, "sotto il lucchetto", "|exc_info:RuntimeError"),
                        righe)
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        self.assertEqual("contestato", vero(rif)["stato"])

    def test_ESITO_la_traccia_dell_admin_dice_chi_ha_detto_l_esito(self):
        rif = self._chiusa_con("casa-traccia", "pi_traccia", "dp_traccia", "lost")
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 30)
        _deve(s == 200, "PREMESSA: persa chiusa", s, c)
        self.assertTrue([r for r in righe if "ADMIN_ACTION" in r and "RIMBORSO_CENTS: 0" in r
                         and "ESITO_BANCA: persa (stripe: lost)" in r], righe)
        # e la perdita da scrivere a mano la dice un ERROR, non solo la risposta (code-review)
        self.assertTrue(self.errori_con(righe, "CONTESTAZIONE PERSA CHIUSA", rif, "dp_traccia",
                                        "a mano"), righe)
        self.assertIn("la divisione scelta non conta", (c or {}).get("nota", ""))

    def test_ESITO_detto_su_una_controversia_che_la_macchina_crede_dell_ospite(self):
        # silent-failure-hunter (23/11): `esito_banca` qui era ignorato e «persa» diventava una
        # divisione. L'avviso d'apertura della banca puo' non essere mai arrivato.
        b = self._pagata("casa-detta-persa", 2, "pi_detta_persa")
        rif = b["riferimento"]
        self._segnalata(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro_con(rif, esito_banca="persa")
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "persa detta dall'arbitro")
        self.assertTrue([r for r in righe if "ADMIN_ACTION" in r and "nessun avviso" in r], righe)
        self.assertEqual("chargeback_persa:detta_dall_arbitro",
                         self.sis.garanzia.stato(rif)["motivo"])
        b = self._pagata("casa-detta-vinta", 2, "pi_detta_vinta")
        rif = b["riferimento"]
        self._segnalata(rif)
        s, c = self._arbitro_con(rif, esito_banca="vinta")
        self.assertEqual((200, 8700, 8700), (s, (c or {}).get("rimborso_cliente_cents"),
                                             (c or {}).get("va_all_host_cents")), c)

    # ── variant-analysis (Trail of Bits, 23/11) sulla stessa radice: la rotta dell'arbitro sa
    #    della banca SOLO dal motivo della garanzia, e il motivo poteva mentire nei due versi
    def test_VARIANTE_la_banca_che_contesta_DOPO_la_segnalazione_dell_ospite_ferma_l_arbitro(self):
        """Segnalazione dell'ospite (garanzia 'contestato', motivo suo) e POI la contestazione
        della banca: `contesta` non riparte da 'contestato', il motivo restava quello
        dell'ospite e l'arbitro, che della banca non sapeva niente, pagava l'host con la
        contestazione aperta (e, persa, i soldi erano gia' tornati all'ospite dalla banca)."""
        b = self._pagata("casa-seg-banca", 2, "pi_seg_banca")
        rif = b["riferimento"]
        self._segnalata(rif)
        s, c = self.contestazione("pi_seg_banca", dp="dp_seg_banca")
        _deve(s == 200, "PREMESSA: contestazione della banca registrata", s, c)
        prima = self._fotografia(rif)
        s, c = self._arbitro(rif, 50)
        self.assertEqual((409, "decide_la_banca"), (s, (c or {}).get("errore")),
                         "LA BANCA CONTESTA E L'ARBITRO DIVIDE LO STESSO: %s %r %r"
                         % (s, c, self._fotografia(rif)))
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
        s, c = self._chiusura("pi_seg_banca", "dp_seg_banca", "lost")
        _deve(s == 200, "PREMESSA: la banca chiude PERSA", s, c)
        s, c = self._arbitro(rif, 50)
        self._nessun_soldo_mosso_dopo_la_persa(rif, s, c, "segnalata e poi persa in banca")

    def test_GARA_la_banca_che_contesta_mentre_l_arbitro_decide_lo_ferma(self):
        """code-review (23/11): la rotta legge il motivo della garanzia FUORI dal lucchetto dei
        bonifici, e `risolvi` guarda solo lo stato. La contestazione della banca che arriva fra
        quella lettura e il lucchetto cambia il motivo (resta 'contestato') e l'arbitro divide
        lo stesso, con la banca che contesta. Qui la banca arriva DENTRO la lettura: l'arbitro
        ha in mano la fotografia di prima."""
        b = self._pagata("casa-gara-banca", 2, "pi_gara_banca")
        rif = b["riferimento"]
        self._segnalata(rif)
        vero, fatto = self.sis.garanzia.stato, []

        def stato_poi_la_banca(r):
            st = vero(r)
            if not fatto:
                fatto.append(1)
                _deve(self.contestazione("pi_gara_banca", dp="dp_gara_banca")[0] == 200,
                      "PREMESSA: la banca contesta in mezzo")
            return st
        with mock.patch.object(self.sis.garanzia, "stato", side_effect=stato_poi_la_banca):
            s, c = self._arbitro(rif, 50)
        _deve(fatto, "PREMESSA: la banca doveva arrivare durante la decisione")
        self.assertEqual(("contestato", "chargeback:dp_gara_banca"),
                         (vero(rif)["stato"], vero(rif)["motivo"].split("|")[0]),
                         "L'ARBITRO HA DECISO CON LA BANCA CHE CONTESTA: %s %r %r"
                         % (s, c, self._fotografia(rif)))
        self.assertEqual((409, "controversia_cambiata"), (s, (c or {}).get("errore")), c)
        self.assertEqual([], self._fotografia(rif)["bonificati"])
        self.assertEqual([], self._fotografia(rif)["rimborsi"])

    def test_VARIANTE_la_banca_sopra_la_segnalazione_tiene_il_testo_dell_ospite(self):
        # code-review (23/11): il motivo dell'ospite spariva dalla lista delle controversie, e
        # con la banca VINTA l'arbitro decide proprio quella segnalazione
        b = self._pagata("casa-testo-ospite", 2, "pi_testo_ospite")
        rif = b["riferimento"]
        self._segnalata(rif)
        self.contestazione("pi_testo_ospite", dp="dp_testo_ospite")
        self.assertEqual("chargeback:dp_testo_ospite|ospite:non corrisponde",
                         self.sis.garanzia.stato(rif)["motivo"])
        s, c = self._chiusura("pi_testo_ospite", "dp_testo_ospite", "won")
        s, c = self._arbitro(rif, 50)
        self.assertEqual((200, 8700, 8700), (s, (c or {}).get("rimborso_cliente_cents"),
                                             (c or {}).get("va_all_host_cents")), c)

    def test_VARIANTE_una_seconda_contestazione_non_cancella_la_prima(self):
        b = self._pagata("casa-due-banche", 2, "pi_due_banche")
        rif = b["riferimento"]
        self.contestazione("pi_due_banche", dp="dp_prima")
        with self.ascolta() as righe:
            s, c = self.contestazione("pi_due_banche", dp="dp_seconda")
        self.assertEqual(200, s, "una seconda contestazione non si ritenta: ritentare non la cambia")
        self.assertEqual("chargeback:dp_prima", self.sis.garanzia.stato(rif)["motivo"])
        self.assertTrue(self.errori_con(righe, "seconda_contestazione", "dp_seconda", rif), righe)

    def test_VARIANTE_la_banca_non_segnata_sopra_la_segnalazione_si_ritenta(self):
        b = self._pagata("casa-segno-fallito", 2, "pi_segno_fallito")
        rif = b["riferimento"]
        self._segnalata(rif)
        with mock.patch.object(self.sis.garanzia, "segna_contestazione_banca",
                               return_value={"ok": False, "motivo": "stato_non_valido",
                                             "stato": "risolto"}):
            s, c = self.contestazione("pi_segno_fallito", dp="dp_segno_fallito")
        self.assertEqual((503, "garanzia_non_fermata"), (s, (c or {}).get("sottocodice")), c)

    def test_VARIANTE_il_motivo_scritto_dall_ospite_non_si_traveste_da_banca(self):
        """Il motivo della segnalazione e' testo libero dell'ospite, e la rotta dell'arbitro
        riconosce la banca da `chargeback:` in testa al motivo: un ospite che lo scrive ferma
        l'arbitro («decide la banca») su una banca che non c'e'."""
        b = self._pagata("casa-travestita", 2, "pi_travestita")
        rif = b["riferimento"]
        sblocco = int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"])
        with mock.patch("time.time", return_value=float(sblocco - 3600)):
            s, c = self.g("POST", "/api/garanzia/contesta",
                          {"voucher_token": b["voucher_token"], "motivo": "chargeback:dp_finta"})
        _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "contestato",
              "PREMESSA: segnalazione dell'ospite registrata", s, c)
        self.assertFalse(str(self.sis.garanzia.stato(rif).get("motivo")).startswith("chargeback:"),
                         "il motivo dell'ospite e' scritto come quello della banca: %r"
                         % (self.sis.garanzia.stato(rif),))
        s, c = self._arbitro(rif, 50)
        self.assertEqual(200, s, "l'arbitro e' fermato da una banca che non c'e': %r" % (c,))
        self.assertEqual("risolto", self.sis.garanzia.stato(rif)["stato"])

    def _all_istante(self, b, secondi_dallo_sblocco, rotta):
        rif = b["riferimento"]
        sblocco = int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"])
        with mock.patch("time.time", return_value=float(sblocco + secondi_dallo_sblocco)):
            return self.g("POST", rotta, {"voucher_token": b["voucher_token"],
                                          "motivo": "non corrisponde"})

    def test_ad_PRIMA_dell_arrivo_i_due_pulsanti_non_valgono(self):
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        prima_dell_arrivo = -(FINESTRA_ORE_DEFAULT + 1) * 3600
        for rotta in ("/api/garanzia/contesta", "/api/garanzia/conferma"):
            with self.subTest(rotta=rotta):
                b = self._pagata("casa-ad" + rotta[-4:], 2, "pi_ad" + rotta[-4:])
                rif = b["riferimento"]
                prima = self._fotografia(rif)
                s, c = self._all_istante(b, prima_dell_arrivo, rotta)
                self.assertEqual((409, "non_ancora_arrivato"), (s, (c or {}).get("errore")),
                                 "%s ACCETTATO PRIMA DELL'ARRIVO: %s %r" % (rotta, s, c))
                self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ad_DOPO_le_24_ore_l_ospite_non_blocca_piu_i_soldi(self):
        # un minuto dopo lo sblocco, prima che passi il giro orario: la garanzia e' ancora
        # «in_garanzia» nel registro, ma la finestra dell'ospite e' chiusa
        b = self._pagata("casa-ad-dopo", 2, "pi_ad_dopo")
        rif = b["riferimento"]
        prima = self._fotografia(rif)
        s, c = self._all_istante(b, 60, "/api/garanzia/contesta")
        self.assertEqual((409, "finestra_chiusa"), (s, (c or {}).get("errore")),
                         "SEGNALAZIONE ACCETTATA DOPO LE 24 ORE: %s %r" % (s, c))
        self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")

    def test_ad_SENZA_FUSO_la_segnalazione_vale_dall_arrivo_VERO(self):
        """Trovato il 14/10 rendendo realistiche le prove. Un alloggio senza fuso (citta' e paese
        fuori tabella: Cebu, nelle Filippine) ha la garanzia ancorata all'ULTIMO arrivo possibile
        al mondo (`_istante_checkin_prudente`, le 15:00 a UTC-12): giusto per la chiusura, che
        cosi' non arriva mai prima del giusto. Ma l'arrivo vero a Cebu (UTC+8, nessuna ora legale)
        cade 20 ore prima, e la regola dell'arrivo non deve togliere all'ospite quelle ore. Le
        due direzioni: prima del PRIMO arrivo possibile al mondo (le 15:00 a UTC+14) no; un'ora
        dopo il check-in vero di Cebu si'."""
        self.pubblica("casa-cebu", "moderata", citta="Cebu", paese="PH")
        _deve(self.r._fuso_alloggio("casa-cebu") == "", "PREMESSA: l'alloggio non deve avere un "
              "fuso", self.r._fuso_alloggio("casa-cebu"))
        b = self.prenota("casa-cebu", 2)
        s, c = self.paga(b["riferimento"], "pi_cebu")
        _deve(s == 200, s, c)
        giorno = datetime.date.fromisoformat(_fra(2))

        def alle_15(ore_utc):
            fuso = datetime.timezone(datetime.timedelta(hours=ore_utc))
            return datetime.datetime(giorno.year, giorno.month, giorno.day, 15,
                                     tzinfo=fuso).timestamp()

        def segnala(istante):
            with mock.patch("time.time", return_value=float(istante)):
                return self.g("POST", "/api/garanzia/contesta",
                              {"voucher_token": b["voucher_token"], "motivo": "non corrisponde"})
        s, c = segnala(alle_15(14) - 3600)
        self.assertEqual((409, "non_ancora_arrivato"), (s, (c or {}).get("errore")),
                         "PRIMA del primo arrivo possibile al mondo: %s %r" % (s, c))
        s, c = segnala(alle_15(8) + 3600)
        self.assertEqual(200, s, "UN'ORA DOPO IL CHECK-IN VERO DI CEBU L'OSPITE NON PUO' "
                                 "SEGNALARE: %r" % (c,))

    def test_ad_DENTRO_le_24_ore_la_segnalazione_vale(self):
        # l'altro verso (D18 punto 2): la regola nuova non deve togliere il diritto vero
        b = self._pagata("casa-ad-dentro", 2, "pi_ad_dentro")
        rif = b["riferimento"]
        s, c = self._all_istante(b, -3600, "/api/garanzia/contesta")
        self.assertEqual(200, s, "un'ora prima dello sblocco l'ospite deve poter segnalare: %r"
                         % (c,))
        self.assertEqual("contestato", self.sis.garanzia.stato(rif)["stato"])

    # ⛔ LE QUATTRO PROVE QUI SOTTO LE HA CHIESTE LA MUTAZIONE SUL DIFF DELLA CI (commit a8a2e28,
    # job `caselle`, 14/10): quattro punti di `_controversia_aperta` e `_fuori_dalla_finestra`
    # si potevano rompere senza che nessuna prova se ne accorgesse.

    def test_ad_al_SECONDO_dell_arrivo_si_puo_gia_premere(self):
        """Il confine dell'arrivo (`<` -> `<=` sopravvissuto). Le due direzioni: un secondo
        prima no, al secondo dell'arrivo si'. Cosi' la prova fissa il confine DOVE sta, non
        solo da che parte."""
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        arrivo = -FINESTRA_ORE_DEFAULT * 3600
        for rotta in ("/api/garanzia/contesta", "/api/garanzia/conferma"):
            with self.subTest(rotta=rotta):
                b = self._pagata("casa-arr" + rotta[-4:], 2, "pi_arr" + rotta[-4:])
                s, c = self._all_istante(b, arrivo - 1, rotta)
                self.assertEqual((409, "non_ancora_arrivato"), (s, (c or {}).get("errore")),
                                 "%s UN SECONDO PRIMA DELL'ARRIVO: %s %r" % (rotta, s, c))
                s, c = self._all_istante(b, arrivo, rotta)
                self.assertEqual(200, s, "%s AL SECONDO DELL'ARRIVO L'OSPITE NON PUO' PREMERE: %r"
                                 % (rotta, c))

    def test_ad_al_SECONDO_dello_sblocco_la_finestra_e_gia_chiusa(self):
        """Il confine dello sblocco (`>=` -> `>` sopravvissuto): allo sblocco i soldi sono
        dell'host e l'ospite non li ferma piu'; un secondo prima si'. Il rifiuto viene PRIMA,
        cosi' la garanzia e' ancora aperta quando si prova il secondo prima."""
        for rotta in ("/api/garanzia/contesta", "/api/garanzia/conferma"):
            with self.subTest(rotta=rotta):
                b = self._pagata("casa-sbl" + rotta[-4:], 2, "pi_sbl" + rotta[-4:])
                rif = b["riferimento"]
                prima = self._fotografia(rif)
                s, c = self._all_istante(b, 0, rotta)
                self.assertEqual((409, "finestra_chiusa"), (s, (c or {}).get("errore")),
                                 "%s ACCETTATO AL SECONDO DELLO SBLOCCO: %s %r" % (rotta, s, c))
                self.assertEqual(prima, self._fotografia(rif), "un rifiuto ha mosso soldi")
                s, c = self._all_istante(b, -1, rotta)
                self.assertEqual(200, s, "%s UN SECONDO PRIMA DELLO SBLOCCO L'OSPITE NON PUO' "
                                         "PREMERE: %r" % (rotta, c))

    def _garanzia_illeggibile(self):
        import sqlite3

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.garanzia.stato = esplode

    def test_garanzia_ILLEGGIBILE_la_cancellazione_dell_host_PROSEGUE(self):
        """Il freno di F1 legge la garanzia; se non si legge (un guasto nostro) la cancellazione
        va avanti, come gli altri freni: mai bloccare una cancellazione legittima per un guasto
        nostro (`return False` -> `True` sopravvissuto). Dall'HOST perche' la cancellazione
        dell'ospite legge la garanzia gia' prima (`_garanzia_gia_divisa`, che su un guasto
        solleva apposta) e non arriverebbe mai a questo freno."""
        b = self._pagata("casa-gz-rotta", 2, "pi_gz_rotta")
        self._garanzia_illeggibile()
        s, c = self._cancella_host(b["riferimento"])
        self.assertEqual((200, "cancellata_host"), (s, (c or {}).get("stato")),
                         "UNA GARANZIA ILLEGGIBILE HA FERMATO LA CANCELLAZIONE: %s %r" % (s, c))

    def test_garanzia_ILLEGGIBILE_il_registro_porta_l_ERRORE_vero(self):
        """L'altra meta' dello stesso guasto (`exc_info=True` -> `False` sopravvissuto): chi
        legge il registro deve trovare l'errore vero, del tipo giusto, non solo la frase."""
        b = self._pagata("casa-gz-registro", 2, "pi_gz_registro")
        self._garanzia_illeggibile()
        with self.ascolta() as righe:
            self._cancella_host(b["riferimento"])
        self.assertTrue(self.errori_con(righe, "CONTROVERSIA NON LETTA",
                                        "|exc_info:OperationalError"), "%r" % (righe,))

    # --- L'ARBITRO (pacco 4, voci 144-147: Kimi K13 2.1-2.4; prove rosse di PROTON P1-QUINQUIES,
    # 25/10 23:07, nel suo canale) ---

    def test_k13_2_1_split_con_rimuovi_fallito_NON_paga_il_registro_pieno(self):
        """Voce 144: lo split dell'arbitro riscrive il bonifico togliendo la riga 'trattenuto' e
        registrandone una 'maturato' con la quota. Se `rimuovi` non toglie niente, la registrazione
        e' INSERT OR IGNORE e resta la riga vecchia, PIENA: il bonifico paga il registro.
        Dalla busta A2 (28/10) la riga si riscrive in UNA scrittura: il guasto si mette su tutte
        e due le strade, cosi' la prova resta rossa sul codice di prima e vale su quello nuovo."""
        b = self._pagata("casa-k21", 2, "pi_k21")
        rif = b["riferimento"]
        self._segnalata(rif)
        pieno = int(self.sis.payout.info(rif)["minori"])
        self.sis.payout.rimuovi = lambda *a, **k: False       # l'archivio non toglie la riga
        self.sis.payout.riallinea_maturato = lambda *a, **k: False   # ne' la riscrive
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        st = self.sis.garanzia.stato(rif)
        quota = int(st["host_riceve_cents"])
        _deve(0 < quota < pieno, "PREMESSA: meta' all'host", quota, pieno)
        pagati = [imp for (_a, imp, _v, r) in self.connect.bonifici if r == rif]
        self.assertTrue(all(imp <= quota for imp in pagati),
                        "SPLIT DELL'ARBITRO PAGATO PIENO: l'arbitro ha dato %d all'host e %d "
                        "all'ospite, partiti %r (registro pieno %d)"
                        % (quota, int(st["ospite_rimborso_cents"]), pagati, pieno))
        self.assertTrue(self.errori_con(righe, "BONIFICO DELL'HOST NON RIALLINEATO"),
                        "IL BONIFICO NON RIALLINEATO NON LO DICE NESSUNO: %r" % (righe,))
        self.assertNotIn("parte da sola", (c or {}).get("nota", ""),
                         "LA RISPOSTA PROMETTE CHE LA QUOTA PARTE DA SOLA: %r" % (c,))

    def test_k13_2_2_bonifico_dell_host_ILLEGGIBILE_nell_arbitro_lo_dice(self):
        """Voce 145: `pd.info` che non legge (fase131 `info` torna None anche su un errore)
        durante l'arbitro: niente riga da riscrivere, la quota non parte, e la risposta diceva
        «la quota dell'host parte da sola»."""
        b = self._pagata("casa-k22", 2, "pi_k22")
        rif = b["riferimento"]
        self._segnalata(rif)
        self.sis.payout.info = lambda *a, **k: None            # l'archivio non risponde
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        self.assertEqual([], [b_ for b_ in self.connect.bonifici if b_[3] == rif],
                         "un bonifico e' partito senza il registro")
        self.assertTrue(self.errori_con(righe, "BONIFICO DELL'HOST NON RIALLINEATO"),
                        "LA QUOTA DELL'HOST E' FERMA E NESSUNO LO DICE: %r" % (righe,))
        self.assertNotIn("parte da sola", (c or {}).get("nota", ""),
                         "LA RISPOSTA PROMETTE CHE LA QUOTA PARTE DA SOLA: %r" % (c,))

    def test_k13_2_2_gemello_lo_split_vero_dice_che_parte_e_tace(self):
        # ferrea 10: con il registro sano l'allarme tace e la risposta dice che la quota parte.
        b = self._pagata("casa-k22g", 2, "pi_k22g")
        rif = b["riferimento"]
        self._segnalata(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        self.assertEqual([], self.errori_con(righe, "NON RIALLINEATO"),
                         "FALSO ALLARME sul bonifico riallineato: %r" % (righe,))
        self.assertIn("parte da sola", (c or {}).get("nota", ""), "%r" % (c,))

    def test_k13_2_3_arbitro_interrotto_dopo_il_CAS_la_riga_di_rimborso_c_e(self):
        """Voce 146: il CAS dell'arbitro passa, poi il processo si interrompe prima del giornale:
        nessuna riga di rimborso, e ripetere risponde 409 (la garanzia e' gia' 'risolto')."""
        b = self._pagata("casa-k23", 2, "pi_k23")
        rif = b["riferimento"]
        self._segnalata(rif)
        vero = self.r._trasferisci_all_host

        def esplode(*a, **k):
            raise RuntimeError("processo interrotto a meta' dell'arbitrato")
        self.r._trasferisci_all_host = esplode
        s1, c1 = self._arbitro(rif, 50)
        self.r._trasferisci_all_host = vero
        st = self.sis.garanzia.stato(rif)
        _deve(st["stato"] == "risolto", "PREMESSA: il CAS dell'arbitro e' passato", st, s1, c1)
        dovuto = int(st["ospite_rimborso_cents"])
        _deve(dovuto > 0, "PREMESSA: all'ospite spetta qualcosa", st)
        s2, c2 = self._arbitro(rif, 50)                       # l'admin ripete lo stesso gesto
        righe = [int(m["importo_cents"]) for m in self.sis.finanza.movimenti(rif)
                 if m.get("tipo") == "rimborso"]
        self.assertEqual([dovuto], righe,
                         "DECISIONE DELL'ARBITRO SENZA RIGA DI RIMBORSO: l'ospite aspetta %d e la "
                         "lista dei rimborsi non lo sa (primo gesto %s %r, secondo %s %r)"
                         % (dovuto, s1, c1, s2, c2))

    def test_k13_2_4_arbitro_col_giornale_che_non_scrive_GRIDA(self):
        """Voce 147: il giornale «accetta» e non scrive, e la rotta risponde 200 «decisione
        registrata» senza la verifica che la cancellazione dell'ospite fa."""
        b = self._pagata("casa-k24", 2, "pi_k24")
        rif = b["riferimento"]
        self._segnalata(rif)
        self.sis.finanza.movimento = lambda **k: None          # il giornale «accetta» e non scrive
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: la decisione passa", s, c)
        self.assertTrue(self.errori_con(righe, "RIMBORSO DOVUTO NON REGISTRATO"),
                        "DECISIONE REGISTRATA SOLO A PAROLE: risposta %r, nel giornale niente e nel "
                        "registro nessun ERROR: %r" % (c, righe))

    def test_k13_2_4_gemello_col_giornale_sano_TACE(self):
        # ferrea 10: la riga atterra, nessun allarme.
        b = self._pagata("casa-k24g", 2, "pi_k24g")
        rif = b["riferimento"]
        self._segnalata(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: la decisione passa", s, c)
        self.assertEqual([], self.errori_con(righe, "RIMBORSO DOVUTO NON REGISTRATO"),
                         "FALSO ALLARME: la riga del rimborso c'e' %r" % (righe,))

    # --- ATTACCO A2 DI PROTON al pacco 4 (busta A2 del 27/10, prove rosse del 28/10) ---

    def test_A2_1_split_con_registra_maturato_fallito_la_riga_del_bonifico_NON_sparisce(self):
        """Colpo 1: lo split toglie la riga 'trattenuto' (`rimuovi` riesce) e poi
        `registra_maturato` fallisce (fase131: sull'errore WARNING e False). La riga sparisce: il
        giro orario legge solo i 'maturato', «Lo pago io a mano» legge il registro, il pannello
        dell'host non mostra niente. La quota decisa resta solo nella garanzia 'risolto'."""
        b = self._pagata("casa-a21", 2, "pi_a21")
        rif = b["riferimento"]
        self._segnalata(rif)
        self.sis.payout.registra_maturato = lambda *a, **k: False   # l'archivio non scrive
        s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(quota > 0, "PREMESSA: meta' all'host", quota)
        self.assertIsNotNone(self.sis.payout.info(rif),
                             "LA RIGA DEL BONIFICO E' SPARITA: l'arbitro ha deciso %d per l'host e "
                             "nel registro dei bonifici non c'e' piu' niente da pagare (%r)"
                             % (quota, c))

    def test_A2_1_gemello_la_scrittura_sola_che_fallisce_lascia_la_riga_ferma_e_grida(self):
        """Colpo 1 dal lato della riparazione: la quota si scrive in UNA scrittura; se fallisce
        la riga resta quella fermata dalla disputa ('trattenuto', piena), non parte niente e un
        ERROR lo dice. Rossa se qualcuno rimette un `rimuovi` prima della scrittura."""
        b = self._pagata("casa-a21g", 2, "pi_a21g")
        rif = b["riferimento"]
        self._segnalata(rif)
        prima = self.sis.payout.info(rif) or {}
        _deve(prima.get("stato") == "trattenuto", "PREMESSA: la disputa ferma la riga", prima)
        self.sis.payout.riallinea_maturato = lambda *a, **k: False   # l'archivio non scrive
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        dopo = self.sis.payout.info(rif) or {}
        self.assertEqual((prima.get("stato"), prima.get("minori")),
                         (dopo.get("stato"), dopo.get("minori")),
                         "LA RIGA DEL BONIFICO E' CAMBIATA SENZA LA SCRITTURA DELLA QUOTA: %r -> %r"
                         % (prima, dopo))
        self.assertEqual([], [b_ for b_ in self.connect.bonifici if b_[3] == rif],
                         "un bonifico e' partito senza la quota scritta")
        self.assertTrue(self.errori_con(righe, "BONIFICO DELL'HOST NON RIALLINEATO"),
                        "LA QUOTA DELL'HOST E' FERMA E NESSUNO LO DICE: %r" % (righe,))

    def test_A2_2_split_riuscito_con_la_verifica_che_non_legge_la_nota_NON_dice_che_non_parte(self):
        """Colpo 2: lo split riscrive la riga 'maturato' con la quota, poi la lettura di verifica
        fallisce una volta (fase131 `info` sull'errore torna None). La risposta dice «la quota
        dell'host NON parte: la paga una persona», ma la riga e' giusta e la garanzia e'
        'risolto': il giro orario la paga da solo. Chi crede alla nota e paga dalla banca paga
        l'host due volte."""
        b = self._pagata("casa-a22", 2, "pi_a22")
        rif = b["riferimento"]
        self._segnalata(rif)
        pd = self.sis.payout
        # la scrittura della quota: la coppia vecchia (`registra_maturato`) o quella sola nuova
        # (`riallinea_maturato`); la prova guarda le due, cosi' e' rossa sul codice di prima
        scritture = [n for n in ("registra_maturato", "riallinea_maturato") if hasattr(pd, n)]
        veri = {n: getattr(pd, n) for n in scritture}
        vero_info = pd.info
        dopo_la_scrittura = []

        def scrive(nome):
            def _f(*a, **k):
                esito = veri[nome](*a, **k)
                dopo_la_scrittura.append(True)
                return esito
            return _f

        def info(*a, **k):
            if len(dopo_la_scrittura) == 1:              # la prima lettura dopo la scrittura
                dopo_la_scrittura.append(False)
                return None                              # fase131 `info` su un errore
            return vero_info(*a, **k)
        for n in scritture:
            setattr(pd, n, scrive(n))
        pd.info = info
        s, c = self._arbitro(rif, 50)
        for n in scritture:
            setattr(pd, n, veri[n])
        pd.info = vero_info
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        _deve(dopo_la_scrittura[:1] == [True], "PREMESSA: la quota doveva essere scritta",
              dopo_la_scrittura)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        riga = pd.info(rif) or {}
        _deve((riga.get("stato"), int(riga.get("minori") or 0)) == ("maturato", quota),
              "PREMESSA: la riga doveva essere riscritta con la quota", riga, quota)
        self.r._ritenta_bonifici_fermi()
        _deve([b_[1] for b_ in self.connect.bonifici if b_[3] == rif] == [quota],
              "PREMESSA: il giro orario doveva pagare la quota da solo", self.connect.bonifici)
        self.assertNotIn("NON parte", (c or {}).get("nota", ""),
                         "LA RISPOSTA DICE CHE LA QUOTA NON PARTE E CHE LA PAGA UNA PERSONA, e il "
                         "giro orario ha appena pagato %d all'host: chi la paga dalla banca la paga "
                         "due volte (%r)" % (quota, c))

    def test_A3_1_riga_ancora_in_attesa_all_arbitro_l_incasso_dopo_NON_paga_l_host_pieno(self):
        """Busta A3, colpo 1: la riga del bonifico e' ancora 'in_attesa' quando l'arbitro decide
        (l'incasso non e' ancora scritto: blocco sulla carta incassato tardi, o il primo passo del
        pagamento morto a meta' e sanato dal webhook ripetuto; e il passo della contestazione che
        la ferma, `aggiorna_stato(..., 'trattenuto')`, ha detto False senza che nessuno guardi).
        Con `rimuovi` + `registra_maturato` la riga diventava 'maturato' con la quota; con la
        scrittura sola resta 'in_attesa' PIENA, e l'incasso che arriva dopo la porta a 'maturato'
        piena: la garanzia e' 'risolto' e il bonifico paga il registro, cioe' anche la parte che
        l'arbitro ha deciso di restituire all'ospite."""
        b = self._pagata("casa-a31", 2, "pi_a31")
        rif = b["riferimento"]
        pd = self.sis.payout
        riga = pd.info(rif) or {}
        _deve(riga.get("stato") == "maturato", "PREMESSA: prenotazione pagata", riga)
        _deve(pd.rimuovi(rif) and pd.registra_in_attesa(rif, riga["host_id"], riga["minori"],
                                                         riga["valuta"]),
              "PREMESSA: la riga torna 'in_attesa' (incasso non ancora scritto)")
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(0 < quota < int(riga["minori"]), "PREMESSA: meta' all'host", quota, riga)
        self.r._riasserisci_incasso(self.sis.pagamenti_pendenti.info(rif), rif)   # l'incasso
        self.r._ritenta_bonifici_fermi()                                          # il giro orario
        pagati = [imp for (_a, imp, _v, r) in self.connect.bonifici if r == rif]
        self.assertTrue(all(imp <= quota for imp in pagati),
                        "L'HOST E' STATO PAGATO PIENO DOPO LA DIVISIONE: l'arbitro gli ha dato %d, "
                        "partiti %r (registro %r, risposta %r)"
                        % (quota, pagati, pd.info(rif), c))

    def test_A4_1_la_penale_compensata_sulla_riga_in_controversia_NON_torna_all_host(self):
        """Busta A3, colpo 3 (a): la riga del bonifico e' ancora 'maturato' durante la
        controversia (il 'trattenuto' della contestazione non e' stato scritto), e la
        compensazione di una penale dello stesso host la riduce (fase177 legge i 'maturato' e
        scrive `imposta_importo(..., solo_se_stato='maturato')`). Poi l'arbitro scrive la quota
        come importo ASSOLUTO: la parte gia' usata per la penale torna all'host, e la penale
        risulta compensata senza esserlo. All'host spetta la quota MENO quello che la riga ha
        gia' pagato; se l'arbitro non sa riscriverla, si ferma, ma non paga di piu'."""
        b = self._pagata("casa-a41", 2, "pi_a41")
        rif = b["riferimento"]
        pd = self.sis.payout
        pieno = int((pd.info(rif) or {}).get("minori") or 0)
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        _deve(pd.stato_di(rif) == "maturato", "PREMESSA: la riga resta 'maturato'", pd.info(rif))
        compensato = 3000
        _deve(pd.imposta_importo(rif, pieno - compensato, solo_se_stato="maturato") is True,
              "PREMESSA: la compensazione della penale toglie %d dalla riga" % compensato)
        s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(compensato < quota < pieno, "PREMESSA: meta' all'host", quota, pieno)
        self.r._ritenta_bonifici_fermi()
        pagati = [imp for (_a, imp, _v, r) in self.connect.bonifici if r == rif]
        riga = pd.info(rif) or {}
        ancora = int(riga.get("minori") or 0) if riga.get("stato") == "maturato" else 0
        self.assertLessEqual(sum(pagati) + ancora, quota - compensato,
                             "LA PENALE COMPENSATA E' TORNATA ALL'HOST: quota %d, gia' usati %d per "
                             "la penale, partiti %r e ancora da pagare %d (registro %r, risposta %r)"
                             % (quota, compensato, pagati, ancora, riga, c))

    def test_A4_2_il_trattenuto_NON_scritto_alla_contestazione_si_dice(self):
        """Busta A3, colpo 1 (b): `_garanzia_contesta` chiama `aggiorna_stato(rif,
        'trattenuto')` e non guarda il ritorno (fase131 sull'errore del database fa WARNING e
        torna False, non solleva). Il bonifico resta pagabile durante la controversia e il
        registro scrive lo stesso «il bonifico all'host e' trattenuto». La prova confronta la
        stessa contestazione sana e col 'trattenuto' che fallisce: gli ERROR devono essere
        diversi (qualunque sia la frase scelta per dirlo)."""
        def errori_della_contestazione(slug, pi, trattenuto_ok):
            b = self._pagata(slug, 2, pi)
            rif = b["riferimento"]
            vero = self.sis.payout.aggiorna_stato
            if not trattenuto_ok:
                self.sis.payout.aggiorna_stato = lambda *a, **k: False   # l'archivio non scrive
            try:
                with self.ascolta() as righe:
                    s, c = self._all_istante(b, -3600, "/api/garanzia/contesta")
            finally:
                self.sis.payout.aggiorna_stato = vero
            _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "contestato",
                  "PREMESSA: la contestazione doveva passare", s, c)
            atteso = "trattenuto" if trattenuto_ok else "maturato"
            _deve(self.sis.payout.stato_di(rif) == atteso,
                  "PREMESSA: il bonifico doveva essere '%s'" % atteso, self.sis.payout.info(rif))
            return sorted(r.replace(rif, "<RIF>") for r in self.errori_con(righe))
        sana = errori_della_contestazione("casa-a42s", "pi_a42s", True)
        _deve(sana, "PREMESSA: la contestazione sana scrive il suo ERROR", sana)
        guasta = errori_della_contestazione("casa-a42g", "pi_a42g", False)
        self.assertNotEqual(sana, guasta,
                            "IL BONIFICO NON E' STATO FERMATO E NESSUNO LO DICE: col 'trattenuto' non "
                            "scritto il registro scrive gli stessi ERROR della contestazione sana "
                            "(che dicono pure che il bonifico e' trattenuto): %r" % (guasta,))

    # --- Le gemelle della A4_1 (28/10): la stessa causa (l'arbitro scrive la quota sopra una riga
    # che una penale ha gia' ridotto) da altre tre strade, piu' il ramo di difesa da solo (D19) ---

    def _compensa(self, rif, togli):
        # l'effetto della compensazione di una penale sulla riga, come lo scrive fase177
        # (`imposta_importo` solo se e' ancora 'maturato'): la prova costruisce lo stato (D19)
        pd = self.sis.payout
        resta = int(pd.info(rif)["minori"]) - togli
        _deve(pd.imposta_importo(rif, resta, solo_se_stato="maturato") is True,
              "PREMESSA: la compensazione della penale toglie %d dalla riga" % togli)

    def _pagati_e_ancora(self, rif):
        self.r._ritenta_bonifici_fermi()                                          # il giro orario
        pagati = [imp for (_a, imp, _v, r) in self.connect.bonifici if r == rif]
        riga = self.sis.payout.info(rif) or {}
        ancora = int(riga.get("minori") or 0) if riga.get("stato") == "maturato" else 0
        return pagati, ancora, riga

    def test_A4_1b_la_penale_compensata_PRIMA_della_contestazione_NON_torna_all_host(self):
        """La strada di tutti i giorni della A4_1: durante la garanzia la riga e' 'maturato' e la
        compensazione di una penale dello stesso host la riduce (fase177 legge i 'maturato'
        dell'host, anche quelli ancora in garanzia); poi l'ospite contesta (la riga diventa
        'trattenuto') e l'arbitro divide. All'host va la quota MENO la penale, al centesimo."""
        b = self._pagata("casa-a41b", 2, "pi_a41b")
        rif = b["riferimento"]
        compensato = 3000
        self._compensa(rif, compensato)
        self._segnalata(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(compensato < quota, "PREMESSA: la penale sta dentro la quota", quota)
        pagati, ancora, riga = self._pagati_e_ancora(rif)
        self.assertEqual(quota - compensato, sum(pagati) + ancora,
                         "ALL'HOST NON E' ANDATA LA QUOTA MENO LA PENALE GIA' USATA: quota %d, penale "
                         "%d, partiti %r e ancora da pagare %d (registro %r, risposta %r)"
                         % (quota, compensato, pagati, ancora, riga, c))
        self.assertEqual([], self.errori_con(righe, "NON RIALLINEATO"),
                         "FALSO ALLARME: la riga e' stata riscritta %r" % (righe,))

    def test_A4_1c_la_penale_compensata_OLTRE_la_quota_non_paga_niente_e_lo_dice(self):
        """La penale ha gia' usato piu' della quota che l'arbitro da' all'host (riga ancora
        'maturato' durante la controversia, come nella A4_1). All'host non spetta altro: non
        parte niente, nemmeno dal giro orario, e un ERROR dice che la penale e' scoperta."""
        b = self._pagata("casa-a41c", 2, "pi_a41c")
        rif = b["riferimento"]
        pieno = int(self.sis.payout.info(rif)["minori"])
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        compensato = pieno - pieno // 4                  # tre quarti alla penale, meta' all'host
        self._compensa(rif, compensato)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(0 < quota < compensato, "PREMESSA: la penale supera la quota", quota, compensato)
        pagati, ancora, riga = self._pagati_e_ancora(rif)
        self.assertEqual(([], 0), (pagati, ancora),
                         "LA PENALE HA GIA' PRESO PIU' DELLA QUOTA E L'HOST E' STATO PAGATO LO STESSO: "
                         "quota %d, penale %d, partiti %r, ancora da pagare %d (registro %r)"
                         % (quota, compensato, pagati, ancora, riga))
        manca = "mancano " + self.r._fmt_importo(compensato - quota, "EUR")
        self.assertTrue(self.errori_con(righe, "OLTRE LA QUOTA", manca),
                        "LA PENALE SCOPERTA NON LA DICE NESSUNO (o non dice quanto manca, %r): %r"
                        % (manca, righe))
        self.assertNotIn("parte da sola", (c or {}).get("nota", ""), "%r" % (c,))

    def test_A4_1d_la_penale_che_arriva_fra_la_lettura_e_la_scrittura_NON_torna_all_host(self):
        """La gara della A4_1: l'arbitro legge la riga ('maturato', la contestazione non l'ha
        fermata) e, prima che scriva la quota, una compensazione di penale la riduce. La quota
        calcolata sulla riga letta non si scrive sopra quella cambiata: non parte piu' di quanto
        spetta, e un ERROR lo dice."""
        b = self._pagata("casa-a41d", 2, "pi_a41d")
        rif = b["riferimento"]
        pd = self.sis.payout
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        compensato = 3000
        vera = pd.riallinea_maturato
        gara = []

        def la_penale_arriva_prima(*a, **k):
            if not gara:
                gara.append(True)
                self._compensa(rif, compensato)
            return vera(*a, **k)
        pd.riallinea_maturato = la_penale_arriva_prima
        try:
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        finally:
            pd.riallinea_maturato = vera
        _deve(s == 200 and gara == [True], "PREMESSA: l'arbitro doveva decidere e scrivere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        pagati, ancora, riga = self._pagati_e_ancora(rif)
        self.assertLessEqual(sum(pagati) + ancora, quota - compensato,
                             "LA PENALE ARRIVATA IN MEZZO E' TORNATA ALL'HOST: quota %d, penale %d, "
                             "partiti %r e ancora da pagare %d (registro %r, risposta %r)"
                             % (quota, compensato, pagati, ancora, riga, c))
        self.assertTrue(self.errori_con(righe, "BONIFICO DELL'HOST NON RIALLINEATO"),
                        "LA QUOTA FERMA NON LA DICE NESSUNO: %r" % (righe,))

    def test_A4_1e_la_riga_che_resta_pagabile_dopo_la_quota_non_scritta_si_dice(self):
        """Il ramo di difesa della A4_1 da solo (D19): la quota non si scrive e la riga e' ancora
        'maturato'. Il giro orario paga ogni 'maturato' con la garanzia 'risolto', quindi la riga
        si ferma; se nemmeno il fermo riesce, l'ERROR lo dice. Gemella (ferrea 10): con la riga
        gia' 'trattenuto' quella frase tace."""
        def errori(slug, pi, fermata_dalla_contestazione, fermo_ok):
            b = self._pagata(slug, 2, pi)
            rif = b["riferimento"]
            pd = self.sis.payout
            if fermata_dalla_contestazione:
                self._segnalata(rif)
            else:
                _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
                      "PREMESSA: la garanzia diventa contestata")
            veri = (pd.riallinea_maturato, pd.aggiorna_stato)
            pd.riallinea_maturato = lambda *a, **k: False          # l'archivio non scrive
            if not fermo_ok:
                pd.aggiorna_stato = lambda *a, **k: False          # ne' ferma la riga
            try:
                with self.ascolta() as righe:
                    s, c = self._arbitro(rif, 50)
            finally:
                pd.riallinea_maturato, pd.aggiorna_stato = veri
            _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
            return rif, self.errori_con(righe, "BONIFICO DELL'HOST NON RIALLINEATO")
        rif, err = errori("casa-a41e1", "pi_a41e1", False, True)
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif),
                         "LA RIGA CON LA QUOTA NON SCRITTA E' RIMASTA PAGABILE: %r"
                         % (self.sis.payout.info(rif),))
        self.assertTrue(err and not any("NON e' stata fermata" in e for e in err), err)
        _rif, err = errori("casa-a41e2", "pi_a41e2", False, False)
        self.assertTrue(any("NON e' stata fermata" in e for e in err),
                        "LA RIGA PAGABILE CON LA QUOTA NON SCRITTA NON LA DICE NESSUNO: %r" % (err,))
        _rif, err = errori("casa-a41e3", "pi_a41e3", True, False)
        self.assertTrue(err and not any("NON e' stata fermata" in e for e in err),
                        "FALSO ALLARME: la riga era gia' ferma dalla contestazione %r" % (err,))

    # --- Busta A4 di Proton (29/10), punti (a) e (c): la penale che usa TUTTA la riga, e quella
    # che usa GIUSTA la quota dell'host ---

    def test_A4_3a_la_penale_che_usa_TUTTA_la_riga_NON_si_paga_a_mano(self):
        """Punto (a): la penale di un'altra cancellazione dello stesso host si prende TUTTA la riga
        del bonifico, ancora 'maturato' durante la controversia, e fase177 la TOGLIE (`rimuovi`,
        non `imposta_importo`). All'arbitro la riga non c'e': il registro diceva «NON RIALLINEATO
        ... la paga una persona» con la quota intera, piu' «la riga NON e' stata fermata» su una
        riga che non esiste, e chi lo segue paga all'host soldi che la penale ha gia' usato. E' la
        penale oltre la quota (A4_1c): non parte niente e l'ERROR dice quanto manca alla penale.
        La penale e' quella vera di fase177: la sua traccia nel giornale e' cio' che distingue
        questa riga da quella illeggibile della k13_2_2, che resta «la paga una persona»."""
        b = self._pagata("casa-a43a", 2, "pi_a43a")
        rif = b["riferimento"]
        pd = self.sis.payout
        riga = pd.info(rif)
        pieno = int(riga["minori"])
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        out = self.sis.finanza.processa_penale(
            riferimento="pen-a43a", host_id=riga["host_id"], penale_cents=pieno,
            valuta=riga["valuta"], payout=pd)
        _deve(out and out["offset_cents"] == pieno and pd.info(rif) is None,
              "PREMESSA: la penale usa tutta la riga e fase177 la toglie", out, pd.info(rif))
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(0 < quota < pieno, "PREMESSA: meta' all'host", quota, pieno)
        pagati, ancora, dopo = self._pagati_e_ancora(rif)
        self.assertEqual(([], 0), (pagati, ancora),
                         "LA PENALE HA PRESO TUTTA LA RIGA E L'HOST E' STATO PAGATO LO STESSO: "
                         "partiti %r, ancora da pagare %d (registro %r)" % (pagati, ancora, dopo))
        manca = "mancano " + self.r._fmt_importo(pieno - quota, riga["valuta"])
        self.assertTrue(self.errori_con(righe, "OLTRE LA QUOTA", manca),
                        "LA PENALE CHE HA USATO TUTTA LA RIGA NON E' DETTA PENALE OLTRE LA QUOTA "
                        "(o non dice quanto manca, %r): %r" % (manca, righe))
        self.assertEqual([], self.errori_con(righe, "la paga una persona"),
                         "IL REGISTRO DICE DI PAGARE A MANO UNA QUOTA CHE LA PENALE HA GIA' USATO")
        self.assertEqual([], [r for r in righe if "NON e' stata fermata" in r],
                         "AVVISO FALSO: non c'e' nessuna riga da fermare %r" % (righe,))
        self.assertNotIn("la paga una persona", (c or {}).get("nota", ""), "%r" % (c,))

    def test_A4_3c_la_penale_che_usa_GIUSTA_la_quota_non_e_un_allarme(self):
        """Punto (c): la penale ha usato proprio la quota che l'arbitro da' all'host. All'host non
        spetta altro e alla penale non manca niente, ma il registro diceva «alla penale mancano
        0,00 EUR, da riaprire a mano» e la risposta «la penale resta in parte da riscuotere»
        (ferrea 10: un falso allarme insegna a ignorare quelli veri). Non parte niente e nessun
        ERROR sulla penale."""
        b = self._pagata("casa-a43c", 2, "pi_a43c")
        rif = b["riferimento"]
        pieno = int(self.sis.payout.info(rif)["minori"])
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        quota = pieno - int(pieno * 50 / 100)            # quello che l'arbitro dara' all'host
        self._compensa(rif, quota)
        pd = self.sis.payout
        vera, scritte = pd.riallinea_maturato, []

        def conta_e_scrive(r, minori, **k):      # mutante del 30/10: `quota_riga >= 0`
            scritte.append(minori)
            return vera(r, minori, **k)
        pd.riallinea_maturato = conta_e_scrive
        try:
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        finally:
            pd.riallinea_maturato = vera
        _deve(s == 200 and int(self.sis.garanzia.stato(rif)["host_riceve_cents"]) == quota,
              "PREMESSA: la penale e' proprio la quota dell'host", s, c)
        self.assertEqual([], [m for m in scritte if m <= 0],
                         "L'ARBITRO CHIEDE DI SCRIVERE UNA QUOTA ZERO NEL REGISTRO: lo ferma solo "
                         "la guardia di fase131, la sua difesa non c'e' (D19)")
        pagati, ancora, dopo = self._pagati_e_ancora(rif)
        self.assertEqual(([], 0), (pagati, ancora),
                         "LA PENALE HA USATO LA QUOTA E L'HOST E' STATO PAGATO LO STESSO: partiti "
                         "%r, ancora da pagare %d (registro %r)" % (pagati, ancora, dopo))
        self.assertEqual([], self.errori_con(righe, "PENALE"),
                         "FALSO ALLARME: alla penale non manca niente %r" % (righe,))
        self.assertEqual([], self.errori_con(righe, "NON RIALLINEATO"), "%r" % (righe,))
        self.assertTrue(self.avvisi_con(righe, "PARI ALLA QUOTA"),
                        "LA DECISIONE NON LASCIA TRACCIA NEL REGISTRO: %r" % (righe,))
        nota = (c or {}).get("nota", "")
        self.assertTrue("non riceve altro" in nota and "da riscuotere" not in nota
                        and "la paga una persona" not in nota, "%r" % (c,))

    def test_A4_3d_la_penale_pari_alla_quota_con_la_riga_NON_fermata_lo_grida(self):
        """Il ramo di difesa della (c) da solo (D19): la penale ha usato giusta la quota e sulla
        riga resta solo la parte dell'ospite, ma il fermo non riesce: il giro orario la pagherebbe
        all'host. Qui l'ERROR serve, e dice che la riga non e' ferma."""
        b = self._pagata("casa-a43d", 2, "pi_a43d")
        rif = b["riferimento"]
        pd = self.sis.payout
        pieno = int(pd.info(rif)["minori"])
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        self._compensa(rif, pieno - int(pieno * 50 / 100))
        vero = pd.aggiorna_stato
        pd.aggiorna_stato = lambda *a, **k: False                  # l'archivio non ferma
        try:
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        finally:
            pd.aggiorna_stato = vero
        _deve(s == 200 and pd.stato_di(rif) == "maturato",
              "PREMESSA: l'arbitro decide e la riga resta pagabile", s, c, pd.info(rif))
        self.assertTrue(self.errori_con(righe, "PARI ALLA QUOTA", "NON e' stata fermata"),
                        "LA RIGA RIMASTA PAGABILE NON LA DICE NESSUNO: %r" % (righe,))

    def test_A4_3e_col_giornale_illeggibile_la_riga_tolta_resta_da_controllare(self):
        """La lettura nuova del giornale che esplode (D19): l'arbitro non sa se una penale ha usato
        la riga. Decide lo stesso (la garanzia e' gia' 'risolto': un 500 qui lascerebbe la
        decisione senza risposta), non paga niente, e resta la strada prudente della k13_2_2:
        «la paga una persona dopo il controllo», col WARNING che dice perche' non lo sa."""
        b = self._pagata("casa-a43e", 2, "pi_a43e")
        rif = b["riferimento"]
        pd = self.sis.payout
        riga = pd.info(rif)
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
        self.sis.finanza.processa_penale(
            riferimento="pen-a43e", host_id=riga["host_id"], penale_cents=int(riga["minori"]),
            valuta=riga["valuta"], payout=pd)
        _deve(pd.info(rif) is None, "PREMESSA: la penale ha tolto la riga", pd.info(rif))

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(self.sis.finanza, "compensato_su_payout", esplode):
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        self.assertEqual(200, s, "l'arbitro senza la lettura del giornale non risponde: %r" % (c,))
        self.assertEqual([], [b_ for b_ in self.connect.bonifici if b_[3] == rif])
        self.assertTrue(self.avvisi_con(righe, "giornale illeggibile", "exc_info:OperationalError"),
                        "IL WARNING NON PORTA LA TRACCIA DELL'ERRORE: %r" % (righe,))
        self.assertTrue(self.errori_con(righe, "NON RIALLINEATO", "la paga una persona"),
                        "%r" % (righe,))

    def test_A4_3b_il_giro_orario_in_mezzo_all_arbitro_NON_paga_la_riga_piena(self):
        """Punto (b), la gara: l'arbitro non teneva `_BONIFICI_LOCK`. La riga e' ancora 'maturato'
        (la contestazione non l'ha fermata, A4_2), `g.risolvi` porta la garanzia a 'risolto', e il
        giro orario (paga ogni 'maturato' con la garanzia chiusa) legge la riga PIENA prima che
        l'arbitro la riscriva con la quota: partiva tutto all'host, e la risposta diceva «parte da
        sola». Col lucchetto il giro aspetta l'arbitro e trova la riga gia' riscritta e pagata.
        Stessa forma della gara della voce 142 (`test_142_rimborso_admin_e_bonifico_insieme`)."""
        b = self._pagata("casa-a43b", 2, "pi_a43b")
        rif = b["riferimento"]
        pd = self.sis.payout
        pieno = int(pd.info(rif)["minori"])
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and pd.stato_di(rif) == "maturato",
              "PREMESSA: garanzia contestata, bonifico non fermato", pd.info(rif))
        letto, fatto = threading.Event(), threading.Event()
        filo = threading.Thread(target=self.r._ritenta_bonifici_fermi)
        vero_risolvi = self.sis.garanzia.risolvi
        vero_addebito = self.r._addebito_del_pagamento
        tenuto = []

        def risolvi_col_giro_in_mezzo(*a, **k):        # subito DOPO la decisione dell'arbitro
            # T1 della revisione del pacco 3: la gara da sola dipende dall'attesa di 2 s (su un PC
            # carico il giro puo' arrivare tardi e la prova restare verde col difetto dentro);
            # che l'arbitro decida tenendo il lucchetto si guarda anche diretto, senza orologio.
            tenuto.append(fase83_server._BONIFICI_LOCK._is_owned())
            out = vero_risolvi(*a, **k)
            filo.start()
            letto.wait(2)    # col lucchetto il giro non arriva a leggere: si prosegue dopo 2 s
            return out

        def addebito(rec):       # il bonifico del giro ha GIA' letto stato e importo
            if threading.current_thread() is filo:
                letto.set()
                fatto.wait(2)
            return vero_addebito(rec)
        self.sis.garanzia.risolvi = risolvi_col_giro_in_mezzo
        self.r._addebito_del_pagamento = addebito
        try:
            s, c = self._arbitro(rif, 50)
        finally:
            fatto.set()
            filo.join(10)
            self.sis.garanzia.risolvi = vero_risolvi
        _deve(s == 200 and filo.ident is not None and not filo.is_alive(),
              "PREMESSA: l'arbitro decide e il giro orario parte e finisce", s, c)
        self.assertEqual([True], tenuto, "L'ARBITRO DECIDE SENZA TENERE `_BONIFICI_LOCK`")
        quota = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        _deve(0 < quota < pieno, "PREMESSA: meta' all'host", quota, pieno)
        pagati = [imp for (_a, imp, _v, r) in self.connect.bonifici if r == rif]
        self.assertEqual([quota], pagati,
                         "IL GIRO ORARIO IN MEZZO ALL'ARBITRO HA PAGATO LA RIGA PIENA: quota %d, "
                         "pieno %d, partiti %r (risposta %r)" % (quota, pieno, pagati, c))

    def test_A4_3f_la_riga_gia_partita_NON_diventa_trattenuto_e_non_si_ripaga(self):
        """Punto (b), la seconda meta' (D19: lo stato si costruisce, col lucchetto la gara non lo
        porta piu' qui): all'arbitro la riga e' gia' 'in_transito'. `riallinea_maturato` non la
        scrive, e il ramo che ferma la riga la portava a 'trattenuto' (fase131 ammette
        in_transito -> trattenuto) con l'ERROR «la paga una persona»: il registro diceva fermi
        soldi gia' partiti, e chi lo seguiva pagava l'host una seconda volta. La riga resta com'e',
        e l'ERROR dice che il bonifico e' gia' partito."""
        b = self._pagata("casa-a43f", 2, "pi_a43f")
        rif = b["riferimento"]
        pd = self.sis.payout
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and pd.aggiorna_stato(rif, "in_transito") is True,
              "PREMESSA: garanzia contestata e bonifico gia' partito", pd.info(rif))
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 50)
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        self.assertEqual("in_transito", pd.stato_di(rif),
                         "IL REGISTRO DICE FERMI SOLDI GIA' PARTITI: %r" % (pd.info(rif),))
        self.assertEqual([], self.errori_con(righe, "la paga una persona"),
                         "IL REGISTRO CHIEDE DI PAGARE DI NUOVO UN BONIFICO GIA' PARTITO: %r"
                         % (righe,))
        self.assertTrue(self.errori_con(righe, "GIA' PARTITO"),
                        "IL BONIFICO GIA' PARTITO NON LO DICE NESSUNO: %r" % (righe,))
        self.assertNotIn("la paga una persona", (c or {}).get("nota", ""), "%r" % (c,))

    # --- Busta A2 di Proton (28/10), colpo 5: il rimborso PIENO all'ospite toglie la riga del
    # bonifico senza guardare il ritorno, e una penale gia' compensata sulla riga sparisce ---

    def _rimborso_pieno(self, rif, **guasti):
        pd = self.sis.payout
        veri = {k: getattr(pd, k) for k in guasti}
        for k, v in guasti.items():
            setattr(pd, k, v)
        try:
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 100)
        finally:
            for k, v in veri.items():
                setattr(pd, k, v)
        _deve(s == 200 and int(self.sis.garanzia.stato(rif)["host_riceve_cents"]) == 0,
              "PREMESSA: l'arbitro da' tutto all'ospite", s, c)
        return righe, c

    def test_A2_5a_rimborso_pieno_con_la_riga_che_NON_si_toglie_non_paga_l_host(self):
        """Colpo 5: se `rimuovi` non toglie la riga (l'archivio non scrive: fase131 fa WARNING e
        torna False) e la riga e' 'maturato' (la contestazione non l'ha fermata, A4_2), il giro
        orario la paga all'host con la garanzia 'risolto': l'host prende tutto E l'ospite riceve
        tutto. E la risposta diceva «la quota dell'host parte da sola» su una quota zero. La riga
        si ferma, l'ERROR lo dice, e la risposta non promette niente all'host."""
        b = self._pagata("casa-a25a", 2, "pi_a25a")
        rif = b["riferimento"]
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and self.sis.payout.stato_di(rif) == "maturato",
              "PREMESSA: garanzia contestata, bonifico non fermato", self.sis.payout.info(rif))
        righe, c = self._rimborso_pieno(rif, rimuovi=lambda *a, **k: False)
        pagati, ancora, riga = self._pagati_e_ancora(rif)
        self.assertEqual(([], 0), (pagati, ancora),
                         "RIMBORSO PIENO ALL'OSPITE E L'HOST PAGATO LO STESSO: partiti %r, ancora da "
                         "pagare %d (registro %r)" % (pagati, ancora, riga))
        self.assertTrue(self.errori_con(righe, "NON TOLTA"),
                        "LA RIGA RIMASTA NEL REGISTRO NON LA DICE NESSUNO: %r" % (righe,))
        self.assertFalse(any("NON e' stata fermata" in r for r in self.errori_con(righe, "NON TOLTA")),
                         "FALSO ALLARME: la riga e' stata fermata %r" % (righe,))
        self.assertNotIn("parte da sola", (c or {}).get("nota", ""),
                         "LA RISPOSTA PROMETTE UNA QUOTA ALL'HOST CHE NON C'E': %r" % (c,))

    def test_A2_5a2_la_riga_che_NON_si_toglie_e_NON_si_ferma_lo_grida(self):
        """Il ramo di difesa della A2_5a da solo (D19; mutanti del 30/10 su `fermo` del rimborso
        pieno): la riga non si toglie e nemmeno il fermo riesce, quindi il giro orario la
        pagherebbe all'host. L'ERROR lo dice."""
        b = self._pagata("casa-a25a2", 2, "pi_a25a2")
        rif = b["riferimento"]
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and self.sis.payout.stato_di(rif) == "maturato",
              "PREMESSA: garanzia contestata, bonifico non fermato", self.sis.payout.info(rif))
        righe, c = self._rimborso_pieno(rif, rimuovi=lambda *a, **k: False,
                                        aggiorna_stato=lambda *a, **k: False)
        _deve(self.sis.payout.stato_di(rif) == "maturato",
              "PREMESSA: la riga resta pagabile", self.sis.payout.info(rif))
        self.assertTrue(self.errori_con(righe, "NON TOLTA", "NON e' stata fermata"),
                        "LA RIGA RIMASTA PAGABILE NON LA DICE NESSUNO: %r" % (righe,))

    def test_A2_5b_rimborso_pieno_dopo_una_penale_compensata_sulla_riga_lo_dice(self):
        """Trovato per strada col colpo 5 (consegne del 28/10): la penale di un'altra cancellazione
        dello stesso host ha gia' usato una parte della riga (la compensazione vera di fase177),
        poi l'arbitro rimborsa TUTTO all'ospite e la riga si toglie. La penale risultava pagata
        con soldi tornati all'ospite, in silenzio. Stessa forma della A4_1c: «PENALE COMPENSATA
        OLTRE LA QUOTA ... mancano», e la variante con la penale che si e' presa tutta la riga."""
        for slug, penale_intera in (("casa-a25b", False), ("casa-a25b2", True)):
            b = self._pagata(slug, 2, "pi_" + slug[5:])
            rif = b["riferimento"]
            pd = self.sis.payout
            riga = pd.info(rif)
            pieno = int(riga["minori"])
            _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
                  "PREMESSA: la garanzia diventa contestata (il bonifico non e' stato fermato)")
            compensato = pieno if penale_intera else 3000
            self.sis.finanza.processa_penale(
                riferimento="pen-" + slug, host_id=riga["host_id"], penale_cents=compensato,
                valuta=riga["valuta"], payout=pd)
            _deve(int((pd.info(rif) or {}).get("minori") or 0) == pieno - compensato,
                  "PREMESSA: la penale ha usato %d della riga" % compensato, pd.info(rif))
            righe, c = self._rimborso_pieno(rif)
            pagati, ancora, dopo = self._pagati_e_ancora(rif)
            self.assertEqual(([], 0), (pagati, ancora), "%s %r" % (slug, dopo))
            manca = "mancano " + self.r._fmt_importo(compensato, riga["valuta"])
            self.assertTrue(self.errori_con(righe, "OLTRE LA QUOTA", manca),
                            "LA PENALE PAGATA CON SOLDI TORNATI ALL'OSPITE NON LA DICE NESSUNO "
                            "(%s, %r): %r" % (slug, manca, righe))
            self.assertNotIn("parte da sola", (c or {}).get("nota", ""), "%r" % (c,))

    def test_A2_5_gemello_il_rimborso_pieno_sano_toglie_la_riga_e_tace(self):
        # ferrea 10: senza penale e con l'archivio sano niente ERROR sulla riga o sulla penale, la
        # riga non c'e' piu', e la risposta dice che all'host non va niente.
        b = self._pagata("casa-a25g", 2, "pi_a25g")
        rif = b["riferimento"]
        self._segnalata(rif)
        righe, c = self._rimborso_pieno(rif)
        self.assertIsNone(self.sis.payout.info(rif), "la riga del bonifico e' rimasta")
        self.assertEqual([], self.errori_con(righe, "NON TOLTA") + self.errori_con(righe, "PENALE"),
                         "FALSO ALLARME sul rimborso pieno sano: %r" % (righe,))
        nota = (c or {}).get("nota", "")
        self.assertTrue("all'host non va niente" in nota and "parte da sola" not in nota,
                        "%r" % (c,))

    def test_A2_5c_rimborso_pieno_con_la_riga_gia_partita_NON_la_cancella(self):
        """La gemella della A4_3f nel ramo del rimborso pieno (D19: lo stato si costruisce): la
        riga e' gia' 'in_transito' e `rimuovi` (senza `solo_se_stato`) la cancellava. Il registro
        perdeva la traccia di soldi gia' partiti verso l'host mentre l'ospite riceve tutto, e
        nessuno lo diceva. La riga resta, e l'ERROR dice che il bonifico e' gia' partito."""
        b = self._pagata("casa-a25c", 2, "pi_a25c")
        rif = b["riferimento"]
        pd = self.sis.payout
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and pd.aggiorna_stato(rif, "in_transito") is True,
              "PREMESSA: garanzia contestata e bonifico gia' partito", pd.info(rif))
        righe, c = self._rimborso_pieno(rif)
        self.assertEqual("in_transito", pd.stato_di(rif),
                         "IL REGISTRO HA CANCELLATO UN BONIFICO GIA' PARTITO: %r" % (pd.info(rif),))
        self.assertTrue(self.errori_con(righe, "GIA' PARTITO"),
                        "IL BONIFICO GIA' PARTITO CON IL RIMBORSO PIENO NON LO DICE NESSUNO: %r"
                        % (righe,))
        self.assertIn("gia' partito", (c or {}).get("nota", ""), "%r" % (c,))

    # --- I mutanti SOPRAVVISSUTI del job `caselle` sulla PR #283 (ff16d25, 30/10): ogni prova
    # qui sotto e' vista ROSSA col suo mutante rimesso a mano ---

    def test_A2_6a_niente_all_ospite_niente_falso_allarme_sul_rimborso(self):
        """Mutante su `if _rimb > 0` (voce 147): con l'arbitro che da' tutto all'host non c'e'
        nessun rimborso da cercare nel giornale, e «RIMBORSO DOVUTO NON REGISTRATO» sarebbe un
        falso allarme (ferrea 10)."""
        b = self._pagata("casa-a26a", 2, "pi_a26a")
        rif = b["riferimento"]
        self._segnalata(rif)
        with self.ascolta() as righe:
            s, c = self._arbitro(rif, 0)
        _deve(s == 200 and int(self.sis.garanzia.stato(rif)["ospite_rimborso_cents"]) == 0,
              "PREMESSA: niente all'ospite", s, c)
        self.assertEqual([], self.errori_con(righe, "RIMBORSO DOVUTO NON REGISTRATO"),
                         "FALSO ALLARME: all'ospite non spetta niente %r" % (righe,))

    def test_A2_6b_il_giornale_che_esplode_nella_verifica_del_rimborso_lo_grida(self):
        """Il ramo `except` della verifica della voce 147 da solo (D19; mutante su
        `_scritta = False`): se il giornale non si rilegge non si sa se la riga del rimborso
        c'e', e si grida."""
        b = self._pagata("casa-a26b", 2, "pi_a26b")
        rif = b["riferimento"]
        self._segnalata(rif)

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(self.sis.finanza, "movimenti", esplode):
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        self.assertEqual(200, s, "l'arbitro senza la rilettura del giornale non risponde: %r" % (c,))
        self.assertTrue(self.errori_con(righe, "RIMBORSO DOVUTO NON REGISTRATO"),
                        "LA RIGA DEL RIMBORSO NON SI RILEGGE E NESSUNO LO DICE: %r" % (righe,))

    def test_A4_3g_la_riga_illeggibile_senza_penale_e_non_fermata_lo_grida(self):
        """Mutanti su `consumata = _preso > 0` e sulla nota del rimborso pieno (`pieno and
        tolta`): la riga non si legge (`pd.info` None), il giornale non ha penali su di lei e il
        fermo non riesce. Non e' una riga consumata: resta «la paga una persona», con l'avviso
        che la riga non e' ferma, e la risposta lo dice."""
        b = self._pagata("casa-a43g", 2, "pi_a43g")
        rif = b["riferimento"]
        pd = self.sis.payout
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok")
              and pd.stato_di(rif) == "maturato",
              "PREMESSA: garanzia contestata, bonifico non fermato", pd.info(rif))
        veri = (pd.info, pd.aggiorna_stato)
        pd.info = lambda *a, **k: None                          # l'archivio non risponde
        pd.aggiorna_stato = lambda *a, **k: False               # ne' ferma la riga
        try:
            with self.ascolta() as righe:
                s, c = self._arbitro(rif, 50)
        finally:
            pd.info, pd.aggiorna_stato = veri
        _deve(s == 200, "PREMESSA: l'arbitro doveva decidere", s, c)
        self.assertTrue(self.errori_con(righe, "NON RIALLINEATO", "la paga una persona",
                                        "NON e' stata fermata"),
                        "LA RIGA ILLEGGIBILE E PAGABILE NON LA DICE NESSUNO: %r" % (righe,))
        self.assertIn("la paga una persona", (c or {}).get("nota", ""), "%r" % (c,))

    def test_A4_2b_il_fermo_che_ESPLODE_alla_contestazione_si_dice(self):
        """Il ramo `except` della A4_2 da solo (D19; mutante su `fermo = False`): `aggiorna_stato`
        che solleva invece di tornare False. Il bonifico non e' fermo, e gli ERROR non possono
        essere quelli della contestazione sana."""
        def errori(slug, pi, esplode):
            b = self._pagata(slug, 2, pi)
            rif = b["riferimento"]
            vero = self.sis.payout.aggiorna_stato
            if esplode:
                def _esplode(*a, **k):
                    raise sqlite3.OperationalError("database is locked")
                self.sis.payout.aggiorna_stato = _esplode
            try:
                with self.ascolta() as righe:
                    s, c = self._all_istante(b, -3600, "/api/garanzia/contesta")
            finally:
                self.sis.payout.aggiorna_stato = vero
            _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "contestato",
                  "PREMESSA: la contestazione doveva passare", s, c)
            return sorted(r.replace(rif, "<RIF>") for r in self.errori_con(righe))
        sana = errori("casa-a42bs", "pi_a42bs", False)
        _deve(sana, "PREMESSA: la contestazione sana scrive il suo ERROR", sana)
        esplosa = errori("casa-a42be", "pi_a42be", True)
        self.assertNotEqual(sana, esplosa,
                            "IL FERMO E' ESPLOSO E IL REGISTRO DICE LE STESSE COSE DELLA "
                            "CONTESTAZIONE SANA (il bonifico trattenuto): %r" % (esplosa,))


class TestLaRegolaDeiSoldiSuOgniSequenzaDellaContestazione(_BancoDeiSoldiDelServer):
    """property-based-testing (Trail of Bits, 23/11): l'invariante «Soldi» del modello TLA+
    (strumenti_verifica\\tla\\Garanzia.tla) sul codice VERO, su sequenze casuali di gesti:
    segnalazione dell'ospite, contestazione della banca, decisione della banca (won, lost,
    warning_closed, prevented), avviso di Stripe che arriva o no, arbitro con qualunque
    percentuale e con o senza la spunta (detta ONESTA: chi arbitra dice l'esito vero, e su
    'prevented' non dice niente). Regola: da questa prenotazione non esce mai piu' della
    garanzia, e se la banca l'ha PERSA non esce niente (i soldi all'ospite li ha ridati lei).

    ⚠️ COSA NON GUARDA (D18 punto 3): la banca che contesta DOPO che la garanzia e' gia' stata
    decisa o rilasciata (fuori modello anche in TLA+: il bonifico e' gia' partito e oggi si
    recupera a mano, scritto in RIPRENDI_QUI); «tutto ok» dell'ospite e il giro orario."""

    def _chiusura(self, pi, dp, esito):
        return self.evento("charge.dispute.closed",
                           {"id": dp, "object": "dispute", "payment_intent": pi,
                            "charge": "ch_banco", "amount": 20000, "currency": "eur",
                            "status": esito}, evt_id="evt_chiusa_" + dp)

    def test_su_ogni_sequenza_non_esce_piu_di_quanto_e_entrato(self):
        from hypothesis import example, given, settings, strategies as st
        conta, arrivate = [0], [0]

        # I gesti stanno nella strategia, non in un filtro (skill, generating.md): ogni esempio
        # ha la banca che apre e decide e almeno un arbitro, in un ORDINE casuale. La prima
        # versione (liste libere di gesti) era verde anche sul codice di master, rotto: la
        # sequenza del difetto non usciva quasi mai.
        @st.composite
        def gesti(draw):
            # lo scheletro: la banca apre, decide (persa due volte su cinque), l'avviso arriva
            # o no, e un arbitro DOPO; poi, in punti a caso, la segnalazione dell'ospite e altri
            # arbitri. Con le sole permutazioni a caso l'arbitro dopo una persa nota usciva in 1
            # esempio su 60 (lo dice il conteggio qui sotto).
            ev = [("banca_apre",),
                  ("banca_decide", draw(st.sampled_from(["lost", "lost", "won",
                                                         "warning_closed", "prevented"])))]
            ev += [("avviso",)] * draw(st.integers(0, 1))
            ev.append(("arbitro", draw(st.integers(0, 100)), draw(st.booleans())))
            extra = [("segnala",)] * draw(st.integers(0, 1))
            extra += [("arbitro", draw(st.integers(0, 100)), draw(st.booleans()))
                      for _ in range(draw(st.integers(0, 2)))]
            for e in extra:
                ev.insert(draw(st.integers(0, len(ev))), e)
            return ev

        @settings(max_examples=60, deadline=None, derandomize=True, database=None)
        @given(gesti())
        # la traccia di TLA+ (22/11): persa, avviso arrivato, l'arbitro da' tutto all'host
        @example([("banca_apre",), ("banca_decide", "lost"), ("avviso",), ("arbitro", 0, False)])
        # la stessa senza avviso: chi arbitra spunta e dice «persa»
        @example([("banca_apre",), ("banca_decide", "lost"), ("arbitro", 100, True)])
        # variant-analysis (23/11): la segnalazione dell'ospite prima della banca
        @example([("segnala",), ("banca_apre",), ("arbitro", 50, False),
                  ("banca_decide", "lost")])
        def prova(passi):
            conta[0] += 1
            n = conta[0]
            pi, dp = "pi_pbt_%d" % n, "dp_pbt_%d" % n
            # una casa ogni 20 esempi, date diverse per ognuno: una casa per esempio urtava il
            # freno delle pubblicazioni («troppi salvataggi in un minuto»)
            casa = "casa-pbt-%d" % (n // 20)
            if n == 1 or n % 20 == 0:
                self.pubblica(casa, "moderata")
            b = self.prenota(casa, 2 + 2 * (n % 20))
            rif = b["riferimento"]
            _deve(self.paga(rif, pi)[0] == 200, "PREMESSA: pagata", passi)
            importo = int(self.sis.garanzia.stato(rif)["importo_host_cents"])
            aperta, verita, avvisata = False, "", False

            def usciti():
                rimb = sum(int(m.get("importo_cents") or 0)
                           for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "rimborso")
                return rimb, sum(int(x[1]) for x in self.connect.bonifici if x[3] == rif)

            for p in passi:
                st_g = (self.sis.garanzia.stato(rif) or {}).get("stato")
                if p[0] == "segnala":
                    sblocco = int(self.sis.garanzia.stato(rif)["sblocco_auto_ts"])
                    with mock.patch("time.time", return_value=float(sblocco - 3600)):
                        self.g("POST", "/api/garanzia/contesta",
                               {"voucher_token": b["voucher_token"], "motivo": "non corrisponde"})
                elif p[0] == "banca_apre":
                    if aperta or st_g not in ("in_garanzia", "contestato"):
                        continue          # la banca dopo la decisione: fuori modello (docstring)
                    _deve(self.contestazione(pi, dp=dp)[0] == 200, "PREMESSA: banca", passi)
                    aperta = True
                elif p[0] == "banca_decide":
                    verita = p[1] if aperta and not verita else verita
                elif p[0] == "avviso":
                    if verita and not avvisata:
                        _deve(self._chiusura(pi, dp, verita)[0] == 200, "PREMESSA: avviso", passi)
                        avvisata = True
                else:
                    corpo = {"riferimento": rif, "percentuale_ospite": p[1]}
                    onesto = {"lost": "persa", "won": "vinta",
                              "warning_closed": "vinta"}.get(verita)
                    if p[2] and onesto:
                        corpo.update(la_banca_ha_deciso=True, esito_banca=onesto)
                    if verita == "lost" and (avvisata or "esito_banca" in corpo):
                        arrivate[0] += 1      # l'arbitro dopo una persa che la macchina conosce
                    self.g("POST", "/api/admin/controversia/risolvi", corpo, {"X-Admin-Key": "ak"})
                rimb, bon = usciti()
                self.assertLessEqual(rimb + bon, importo,
                                     "USCITI %d (rimborsi) + %d (bonifici) SU %d: %r"
                                     % (rimb, bon, importo, passi))
            if verita == "lost":
                self.assertEqual((0, 0), usciti(), "BANCA PERSA E SOLDI USCITI LO STESSO "
                                 "(rimborsi, bonifici): %r" % (passi,))

        prova()
        # una prova che non arriva mai al punto e' verde per niente (AGENTS.md di Trail of Bits:
        # «a checker that inspects zero items must fail»): oltre ai 2 esempi fissi, quelli a
        # caso devono arrivare all'arbitro dopo una persa nota. Sul codice di master ogni arrivo
        # muove soldi (con 0% all'host, sopra lo 0% all'ospite): arrivare = vederlo rosso.
        self.assertGreaterEqual(arrivate[0], 2 + 5, "gli esempi a caso non arrivano quasi mai "
                                "all'arbitro dopo una contestazione persa: %d" % arrivate[0])


class _StripeCheConosceLAddebito(StripeColBlocco):
    """Il fornitore finto del blocco sulla carta (`test_blocco_carta`), piu' la lettura
    dell'addebito per il bonifico legato (Compito 41): un pagamento incassato ha l'addebito
    `ch_<pi senza pi_>`, uno solo autorizzato non ce l'ha ancora."""

    def __init__(self):
        super().__init__()
        self.addebiti_letti = []

    def addebito_di(self, pi):
        self.addebiti_letti.append(pi)
        return "ch_" + pi[3:] if self.pagamenti.get(pi) == "succeeded" else ""


class _ConnectCheRicordaIlLegame:
    """Il bonifico Connect, finto al bordo: ricorda anche A QUALE ADDEBITO e' stato legato."""

    def __init__(self):
        self.bonifici = []

    def trasferisci(self, acct, importo, valuta, rif, source_transaction=""):
        self.bonifici.append((acct, importo, valuta, rif, source_transaction))
        return "tr_%d" % len(self.bonifici)


class _BancoDelBonificoLegato(_BancoDeiSoldiDelServer):
    """Il banco dei soldi, con il blocco sulla carta e l'addebito leggibile."""

    def setUp(self):
        super().setUp()
        self.stripe = _StripeCheConosceLAddebito()
        self.connect = _ConnectCheRicordaIlLegame()
        self.sis.connect = self.connect

    def pagata(self, slug, pi, bloccata, giorni=20, politica="flessibile", **annuncio):
        """Prenotata e pagata: `bloccata` = arrivo lontano, soldi solo AUTORIZZATI sulla carta."""
        self.pubblica(slug, politica, **annuncio)
        b = self.prenota(slug, giorni)
        rif = b["riferimento"]
        self.sis.stripe = self.stripe        # dopo il preventivo: il link lo fa il fornitore vero
        self.stripe.sessioni["cs_" + pi] = ("unpaid" if bloccata else "paid", pi)
        self.stripe.pagamenti[pi] = "requires_capture" if bloccata else "succeeded"
        s, c = self.paga(rif, pi)
        _deve(s == 200 and self.sis.pagamenti_pendenti.info(rif)["stato"] == "pagato", s, c)
        return b

    @staticmethod
    def dopo_la_finestra():
        return int(time.time()) + fase83_server.SECONDI_RIPENSAMENTO + 60

    def tutto_ok(self, b):
        with nella_finestra(self.sis, b["voucher_token"]):
            s, c = self.g("POST", "/api/garanzia/conferma", {"voucher_token": b["voucher_token"]})
        _deve(s == 200 and self.sis.garanzia.stato(b["riferimento"])["stato"] == "rilasciato",
              s, c)

    def giro_orario(self):
        # il giro di produzione (avvia_server): rilascio delle garanzie scadute + bonifico
        for r in self.sis.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400,
                                                 dettagli=True) or []:
            self.r._trasferisci_all_host(r["prenotazione_id"], r["host_riceve_cents"])


class TestIlBonificoFermatoDalBloccoRiparteAllIncasso(_BancoDelBonificoLegato):
    """DIFETTO A, trovato dalla macchina delle combinazioni dei soldi l'11/10 sera
    (`test_macchina_dei_soldi.py --una "lontano,flessibile,si,piccolo" "subito:tutto_ok"`).
    Arrivo lontano: i soldi dell'ospite sono solo AUTORIZZATI sulla carta e si incassano dopo
    48 ore. Se in quelle 48 ore l'ospite preme «tutto ok» (il pulsante e' sempre nel voucher) o
    l'arbitro decide, la garanzia passa all'host e il bonifico si FERMA, giustamente (non si
    anticipano soldi nostri). Ma dopo l'incasso nessuno lo ritentava: l'auto-rilascio guarda
    solo le garanzie ancora aperte e i giri dei bonifici fermi partono solo dai dati fiscali o
    dalla verifica dell'host. L'host collegato a Stripe restava senza i suoi soldi per sempre.

    Dal 14/10 (riparazione (ad)) i due pulsanti valgono solo dall'arrivo: qui si premono dentro
    la finestra (`nella_finestra`). Con l'incasso puntuale a 48 ore i soldi a quel punto sono
    gia' incassati; restano solo bloccati se l'incasso fallisce fino all'arrivo (il blocco
    dura 7 giorni, l'arrivo e' ad almeno `GIORNI_MINIMI_BLOCCO`): e' il caso che resta, e
    queste prove lo guardano."""

    def test_TUTTO_OK_prima_dell_incasso_il_bonifico_parte_ALL_INCASSO(self):
        b = self.pagata("casa-a1", "pi_a1", bloccata=True)
        rif = b["riferimento"]
        self.tutto_ok(b)
        _deve(self.connect.bonifici == [], "PREMESSA: soldi solo autorizzati, il bonifico si "
                                           "ferma", self.connect.bonifici)
        dovuto = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        with self.ascolta() as righe:
            conta = self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        _deve(conta["incassati"] == 1, "PREMESSA: il giro doveva incassare", conta)
        self.assertEqual([("acct_banco", dovuto, "EUR", rif, "ch_a1")], self.connect.bonifici,
                         "IL BONIFICO FERMATO DAL BLOCCO NON RIPARTE ALL'INCASSO: la garanzia "
                         "da' all'host %d e i soldi ora ci sono, ma partiti %r"
                         % (dovuto, self.connect.bonifici))
        self.assertEqual("in_transito", self.sis.payout.stato_di(rif))
        self.assertEqual([], self.avvisi_con(righe, "IMPORTO RIALLINEATO"),
                         "l'importo chiesto non e' quello della garanzia")

    def test_un_secondo_incasso_dello_stesso_pagamento_non_paga_due_volte(self):
        b = self.pagata("casa-a2", "pi_a2", bloccata=True)
        rif = b["riferimento"]
        self.tutto_ok(b)
        self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        _deve(len(self.connect.bonifici) == 1, "PREMESSA: il primo incasso paga",
              self.connect.bonifici)
        self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        # un giro morto dopo l'incasso: Stripe rifiuta il secondo, si rilegge «succeeded»
        self.assertEqual("incassato", self.r._incassa_blocco(rif, "pi_a2"))
        self.giro_orario()
        self.assertEqual(1, len(self.connect.bonifici),
                         "LO STESSO BONIFICO E' PARTITO PIU' VOLTE: %r" % (self.connect.bonifici,))

    def _scaduto_e_poi_pagato_davvero(self, b, pi_vero):
        """g3-v4a: il blocco scade su Stripe, il giro orario lo annulla, l'ospite paga davvero
        da un'altra pagina (eccezione `dopo_blocco`). La prenotazione e' gia' 'pagato': la
        conferma passa dalla strada del ritentativo."""
        rif = b["riferimento"]
        self.stripe.pagamenti[b["_pi"]] = "canceled"
        self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        _deve(self.sis.pagamenti_pendenti.info(rif)["stato"] == "pagato", "PREMESSA")
        self.stripe.sessioni["cs_" + pi_vero] = ("paid", pi_vero)
        self.stripe.pagamenti[pi_vero] = "succeeded"
        s, c = self.paga(rif, pi_vero)
        _deve(s == 200, "PREMESSA: il pagamento vero", s, c)

    def test_g3v4a_tutto_ok_poi_il_pagamento_vero_dopo_il_blocco_scaduto_paga_l_host(self):
        # code-review 3/12: la strada del ritentativo scriveva incasso e commissione ma non
        # ripartiva il bonifico fermato dal blocco (lo fa solo `_incassa_blocco`)
        b = dict(self.pagata("casa-a7", "pi_a7", bloccata=True), _pi="pi_a7")
        self.tutto_ok(b)
        self._scaduto_e_poi_pagato_davvero(b, "pi_c7")
        dovuto = int(self.sis.garanzia.stato(b["riferimento"])["host_riceve_cents"])
        self.assertEqual([("acct_banco", dovuto, "EUR", b["riferimento"], "ch_c7")],
                         self.connect.bonifici,
                         "SOLDI ENTRATI, GARANZIA ALL'HOST, BONIFICO MAI PARTITO")

    def test_g3v4a_il_pagamento_vero_dopo_il_blocco_scaduto_scala_il_credito_dell_host(self):
        # code-review 3/12: lo sconto referral sulla commissione lo scrive solo `_incassa_blocco`
        b = dict(self.pagata("casa-a8", "pi_a8", bloccata=True), _pi="pi_a8")
        rif = b["riferimento"]
        host = self.sis.pagamenti_pendenti.info(rif)["host_id"]
        viral = self.sis.viral
        con = viral._apri()
        viral._accredita(con, host, 1000, int(time.time()) + 86400, int(time.time()), "prova")
        con.commit()
        con.close()
        self._scaduto_e_poi_pagato_davvero(b, "pi_c8")
        sconti = [m for m in self.sis.finanza.movimenti(rif) if m.get("tipo") == "sconto_commissione"]
        self.assertEqual(1, len(sconti), "COMMISSIONE PIENA A UN HOST CON CREDITO: %r"
                         % (sorted(m.get("tipo") for m in self.sis.finanza.movimenti(rif)),))
        self.assertLess(viral.credito_disponibile(host), 1000)

    def test_senza_TUTTO_OK_l_incasso_non_paga_l_host_prima_del_soggiorno(self):
        # l'altra direzione (ferrea 10): i soldi incassati non sono ancora dell'host
        b = self.pagata("casa-a3", "pi_a3", bloccata=True)
        rif = b["riferimento"]
        conta = self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        _deve(conta["incassati"] == 1, "PREMESSA: il giro doveva incassare", conta)
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO PRIMA DEL SOGGIORNO: la garanzia era ancora aperta e sono "
                         "partiti %r" % (self.connect.bonifici,))
        self.assertEqual(("in_garanzia", "maturato"),
                         (self.sis.garanzia.stato(rif)["stato"], self.sis.payout.stato_di(rif)))

    def test_una_garanzia_NON_decisa_non_paga_anche_se_porta_gia_una_quota(self):
        # D19, lo stato si costruisce a mano: oggi la garanzia scrive la quota dell'host solo
        # quando decide (fase160 `_muta`), quindi aperta vale 0 e il bonifico non partirebbe
        # comunque (guasto a mano dell'11/10 rimasto VERDE). La difesa qui non deve dipendere
        # da quel modulo: conta lo STATO, non la cifra.
        b = self.pagata("casa-a6", "pi_a6", bloccata=True)
        rif = b["riferimento"]
        vera = self.sis.garanzia.stato
        for stato in ("in_garanzia", "contestato", "annullato"):
            with self.subTest(stato=stato):
                self.sis.garanzia.stato = (lambda r, stato=stato:
                                           dict(vera(r), stato=stato, host_riceve_cents=17400))
                self.assertEqual("incassato", self.r._incassa_blocco(rif, "pi_a6"))
                self.assertEqual([], self.connect.bonifici,
                                 "BONIFICO SU UNA GARANZIA '%s' (non decisa): %r"
                                 % (stato, self.connect.bonifici))

    def test_l_ARBITRO_prima_dell_incasso_la_quota_dell_host_parte_all_incasso(self):
        b = self.pagata("casa-a4", "pi_a4", bloccata=True)
        rif = b["riferimento"]
        with nella_finestra(self.sis, b["voucher_token"]):
            s, c = self.g("POST", "/api/garanzia/contesta",
                          {"voucher_token": b["voucher_token"], "motivo": "non corrisponde"})
        _deve(s == 200, s, c)
        s, c = self.g("POST", "/api/admin/controversia/risolvi",
                      {"riferimento": rif, "percentuale_ospite": 0}, {"X-Admin-Key": "ak"})
        st = self.sis.garanzia.stato(rif)
        _deve(s == 200 and st["stato"] == "risolto" and self.connect.bonifici == [],
              "PREMESSA: l'arbitro da' tutto all'host, il bonifico si ferma sul blocco", s, c,
              st, self.connect.bonifici)
        conta = self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        _deve(conta["incassati"] == 1, "PREMESSA: il giro doveva incassare", conta)
        self.assertEqual([("acct_banco", int(st["host_riceve_cents"]), "EUR", rif, "ch_a4")],
                         self.connect.bonifici,
                         "LA DECISIONE DELL'ARBITRO NON PAGA L'HOST DOPO L'INCASSO: %r"
                         % (self.connect.bonifici,))

    def test_se_la_garanzia_non_si_legge_l_incasso_RESTA_e_il_registro_lo_dice(self):
        import sqlite3
        b = self.pagata("casa-a5", "pi_a5", bloccata=True)
        rif = b["riferimento"]
        self.tutto_ok(b)

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.garanzia.stato = esplode
        with self.ascolta() as righe:
            conta = self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        self.assertEqual(1, conta["incassati"], "un guasto della garanzia ha fermato l'incasso")
        self.assertEqual([], self.connect.bonifici)
        self.assertEqual("maturato", self.sis.payout.stato_di(rif),
                         "il bonifico deve restare da pagare, non sparire")
        self.assertTrue(self.avvisi_con(righe, "bonifico dopo l'incasso non ripartito",
                                        "|exc_info:OperationalError"), "%r" % (righe,))


class TestM1IncassatoMaNonRegistratoSiDiceColSuoNome(_BancoDelBonificoLegato):
    """M1 della revisione indipendente del pezzo 7 («autorizzato M1» del fondatore, 16/11).
    Stripe INCASSA il blocco sulla carta, ma il corpo salvato della prenotazione non si legge:
    il nostro libro non scrive ne' l'incasso ne' la tassa ne' il bonifico dell'host. Il
    registro diceva solo il generico «SOLDI FERMI» di `_riasserisci_incasso`, che non sa se i
    soldi siano entrati davvero. Qui chi lo sa (Stripe ha risposto `succeeded`) lo dice col suo
    nome: soldi dell'ospite gia' presi, e nessuna riga che li racconti.
    Le due direzioni (regola ferrea 10): grida sulle due strade che incassano (`_incassa_blocco`
    e `_annulla_blocco` che trova gia' incassato) e TACE col corpo sano -- anche quando il
    bonifico resta fermo, che e' un altro guasto e ha gia' la sua riga."""

    def rompi_il_corpo(self, rif, corpo="{rotto"):
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?", (corpo, rif))
        con.close()

    def la_riga(self, righe):
        return self.errori_con(righe, "INCASSATO MA NON REGISTRATO")

    def guarda_la_riga(self, righe, rif, pi):
        trovate = self.la_riga(righe)
        self.assertEqual(1, len(trovate), "STRIPE HA INCASSATO E IL REGISTRO NON LO DICE COL SUO "
                                          "NOME: %r" % (righe,))
        for pezzo in ("codice: incassato_non_registrato",
                      "riferimento: " + fase83_server._rif_per_registro(rif), "pi: " + pi):
            self.assertIn(pezzo, trovate[0])

    def test_M1_incasso_riuscito_col_corpo_rotto_si_grida(self):
        rif = self.pagata("casa-m1a", "pi_m1a", bloccata=True)["riferimento"]
        self.rompi_il_corpo(rif)
        with self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1a")
        _deve(self.stripe.pagamenti["pi_m1a"] == "succeeded", "PREMESSA: Stripe ha incassato",
              self.stripe.pagamenti)
        _deve(self.incassi(rif) == [], "PREMESSA: col corpo rotto il libro non scrive l'incasso",
              self.incassi(rif))
        self.assertEqual("incassato", esito)
        self.guarda_la_riga(righe, rif, "pi_m1a")

    def test_M1_annullo_che_trova_gia_incassato_col_corpo_rotto_si_grida(self):
        rif = self.pagata("casa-m1b", "pi_m1b", bloccata=True)["riferimento"]
        self.stripe.pagamenti["pi_m1b"] = "succeeded"   # il giro orario ha incassato un istante prima
        self.rompi_il_corpo(rif)
        with self.ascolta() as righe:
            esito = self.r._annulla_blocco(rif, "pi_m1b")
        _deve(self.incassi(rif) == [], "PREMESSA: col corpo rotto il libro non scrive l'incasso",
              self.incassi(rif))
        self.assertEqual("incassato", esito)
        self.guarda_la_riga(righe, rif, "pi_m1b")

    def test_M1_un_corpo_che_e_json_ma_non_un_oggetto_grida_uguale(self):
        # revisione del M1: `_leggi_corpo` lo rifiuta con un errore diverso da quello del
        # JSON rotto, e anche li' i soldi sono entrati senza riga
        rif = self.pagata("casa-m1f", "pi_m1f", bloccata=True)["riferimento"]
        self.rompi_il_corpo(rif, "[1, 2]")
        with self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1f")
        _deve(self.incassi(rif) == [], "PREMESSA: il libro non scrive l'incasso",
              self.incassi(rif))
        self.assertEqual("incassato", esito)
        self.guarda_la_riga(righe, rif, "pi_m1f")

    def test_M1_senza_la_prenotazione_non_si_accusa_il_corpo(self):
        # revisione del M1: la riga sparita fra due letture non e' un corpo illeggibile; dire
        # «corpo_illeggibile» manderebbe a cercare il guasto nel posto sbagliato
        rif = self.pagata("casa-m1g", "pi_m1g", bloccata=True)["riferimento"]
        pp = self.sis.pagamenti_pendenti
        with mock.patch.object(pp, "info", return_value=None), \
                mock.patch.object(self.sis.payout, "aggiorna_stato"), self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1g")
        self.assertEqual("incassato", esito)
        _deve(self.errori_con(righe, "bonifico_non_maturato"),
              "PREMESSA: `_riasserisci_incasso` ha risposto False", righe)
        self.assertEqual([], self.la_riga(righe), "corpo accusato senza una prenotazione")

    def test_M1_col_corpo_sano_le_due_strade_tacciono(self):
        for strada, pi in (("_incassa_blocco", "pi_m1c"), ("_annulla_blocco", "pi_m1d")):
            with self.subTest(strada=strada):
                rif = self.pagata("casa-" + pi[3:], pi, bloccata=True)["riferimento"]
                if strada == "_annulla_blocco":
                    self.stripe.pagamenti[pi] = "succeeded"
                with self.ascolta() as righe:
                    esito = getattr(self.r, strada)(rif, pi)
                self.assertEqual("incassato", esito)
                _deve(len(self.incassi(rif)) == 1, "PREMESSA: a corpo sano l'incasso si scrive",
                      self.incassi(rif))
                self.assertEqual([], self.la_riga(righe), "FALSO ALLARME a corpo sano")

    def test_M1_col_bonifico_fermo_a_corpo_sano_grida_l_altra_riga_non_questa(self):
        # `_riasserisci_incasso` risponde False anche qui, ma l'incasso e' nel libro: dire
        # «non registrato» sarebbe falso (regola ferrea 10)
        rif = self.pagata("casa-m1e", "pi_m1e", bloccata=True)["riferimento"]
        with mock.patch.object(self.sis.payout, "aggiorna_stato"), self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1e")
        self.assertEqual("incassato", esito)
        _deve(len(self.incassi(rif)) == 1, "PREMESSA: l'incasso e' nel libro", self.incassi(rif))
        _deve(self.errori_con(righe, "bonifico_non_maturato"),
              "PREMESSA: il bonifico fermo ha la sua riga", righe)
        self.assertEqual([], self.la_riga(righe),
                         "«NON REGISTRATO» detto di un incasso che il libro ha scritto")


class TestM1bcdLeAltreStradeDellIncassoNonRegistrato(_BancoDelBonificoLegato):
    """M1-b, M1-c, M1-d (revisione indipendente del pezzo 7, «autorizzato M1-b/c/d» del
    fondatore il 17/11): Stripe ha incassato, a corpo SANO, e il libro restava senza la riga
    dell'incasso senza un ERROR. (b) la scrittura del blocco fallisce: il blocco resta «aperto»
    e `_riasserisci_incasso` esce con un INFO; (c) un passo dell'incasso esplode: WARNING e la
    risposta dice «fatto», cosi' il webhook risponde 200 e Stripe non ritenta; (d) il corpo non
    dice quanto ha pagato l'ospite: incasso e commissione saltati senza una riga."""

    def _riga(self, righe, codice, rif):
        trovate = self.errori_con(righe, "codice: " + codice)
        self.assertEqual(1, len(trovate), "NESSUN ERROR %r: %r" % (codice, righe))
        self.assertIn("riferimento: " + fase83_server._rif_per_registro(rif), trovate[0])
        return trovate[0]

    def test_M1b_la_scrittura_del_blocco_fallisce_si_grida_e_il_giro_dopo_registra(self):
        rif = self.pagata("casa-m1h", "pi_m1h", bloccata=True)["riferimento"]
        pp = self.sis.pagamenti_pendenti
        with mock.patch.object(pp, "segna_blocco", return_value=False), self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1h")
        _deve(self.stripe.pagamenti["pi_m1h"] == "succeeded", "PREMESSA: Stripe ha incassato",
              self.stripe.pagamenti)
        _deve(fase83_server._blocco(pp.info(rif))["stato"] == "aperto",
              "PREMESSA: il segno non e' stato scritto", pp.info(rif))
        self.assertEqual("incassato", esito)
        self._riga(righe, "blocco_non_segnato", rif)
        self.assertEqual(1, len(self.incassi(rif)), "i soldi ci sono e il libro non li ha scritti")
        # il giro dopo, con l'archivio di nuovo sano: Stripe ha gia' incassato, si rilegge
        # `succeeded`, il segno si scrive e il libro NON raddoppia (era «NON provato»)
        self.r._incassa_blocchi(ora_ts=self.dopo_la_finestra())
        self.assertEqual("incassato", fase83_server._blocco(pp.info(rif))["stato"],
                         "il giro dopo non ha segnato il blocco")
        self.assertEqual(1, len(self.incassi(rif)), "il giro dopo ha raddoppiato l'incasso")

    def test_M1b_l_annullo_che_trova_incassato_scrive_il_libro_PRIMA_del_rimborso(self):
        """Revisione di M1-b: rimandare l'incasso al giro dopo lo scriveva DOPO il rimborso che
        chi chiama scrive subito, e lo storno (che legge la commissione dal libro) non la
        trovava: commissione incassata su una prenotazione rimborsata."""
        rif = self.pagata("casa-m1k", "pi_m1k", bloccata=True)["riferimento"]
        self.stripe.pagamenti["pi_m1k"] = "succeeded"
        with mock.patch.object(self.sis.pagamenti_pendenti, "segna_blocco", return_value=False), \
                self.ascolta() as righe:
            esito = self.r._annulla_blocco(rif, "pi_m1k")
        self.assertEqual("incassato", esito)
        self._riga(righe, "blocco_non_segnato", rif)
        self.assertEqual(1, len(self.incassi(rif)),
                         "l'incasso non e' nel libro quando chi chiama scrive il rimborso")

    def test_M1c_un_passo_dell_incasso_che_esplode_si_grida_e_non_dice_fatto(self):
        rif = self.pagata("casa-m1i", "pi_m1i", bloccata=False)["riferimento"]
        rec = self.sis.pagamenti_pendenti.info(rif)
        with self.ascolta() as righe:
            sano = self.r._riasserisci_incasso(rec, rif)
        _deve(sano is True, "PREMESSA: a macchina sana risponde True", sano)
        self.assertEqual([], self.errori_con(righe, "passo_esploso"), "FALSO ALLARME a macchina sana")
        # un passo che esplode davvero (revisione: `_costo_gateway_dal_gestore` gli errori se li
        # tiene da se'): l'archivio dei bonifici bloccato
        with mock.patch.object(self.sis.payout, "aggiorna_stato",
                               side_effect=sqlite3.OperationalError("database is locked")), \
                self.ascolta() as righe:
            esito = self.r._riasserisci_incasso(rec, rif)
        self.assertIs(esito, False, "un passo esploso e la risposta dice «fatto»: Stripe non "
                                    "ritenta piu'")
        riga = self._riga(righe, "passo_esploso", rif)
        # mutazione del diff 17/11 (riga di `exc_info`): senza la traccia l'allarme non dice
        # QUALE passo e' esploso, e il messaggio lo promette (libro, tassa o bonifico)
        self.assertIn("|exc_info:OperationalError", riga,
                      "l'allarme non porta la traccia del passo esploso: %r" % riga)

    def test_M1b_a_segno_riuscito_l_allarme_tace(self):
        # l'altra direzione (ferrea 10): il segno scritto e' il caso di ogni giorno
        rif = self.pagata("casa-m1m", "pi_m1m", bloccata=True)["riferimento"]
        with self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1m")
        _deve(esito == "incassato" and len(self.incassi(rif)) == 1,
              "PREMESSA: incassato e scritto nel libro", esito, self.incassi(rif))
        self.assertEqual("incassato", fase83_server._blocco(
            self.sis.pagamenti_pendenti.info(rif))["stato"], "PREMESSA: il segno e' scritto")
        self.assertEqual([], self.errori_con(righe, "blocco_non_segnato"),
                         "FALSO ALLARME: il segno e' scritto e si grida «BLOCCO NON SEGNATO»")

    def _spia_della_tassa(self):
        led = self.sis.tassa_comunale
        _deve(led is not None, "PREMESSA: il banco ha il registro della tassa", led)
        return mock.patch.object(led, "registra_riscossione", wraps=led.registra_riscossione)

    def test_M1_la_tassa_riscossa_si_scrive_una_volta_col_suo_importo(self):
        rif = self.pagata("casa-m1n", "pi_m1n", bloccata=False)["riferimento"]
        rec = dict(self.sis.pagamenti_pendenti.info(rif), tassa_cents=250, comune="Roma")
        with self._spia_della_tassa() as spia:
            esito = self.r._riasserisci_incasso(rec, rif)
        _deve(esito is True, "PREMESSA: a macchina sana risponde True", esito)
        self.assertEqual([mock.call(rif, "Roma", 250)], spia.call_args_list,
                         "la tassa di soggiorno incassata non e' arrivata al registro del comune")

    def test_M1_una_tassa_zero_o_mancante_non_si_scrive(self):
        rif = self.pagata("casa-m1o", "pi_m1o", bloccata=False)["riferimento"]
        for tassa in (0, None):
            with self.subTest(tassa_cents=tassa):
                rec = dict(self.sis.pagamenti_pendenti.info(rif), tassa_cents=tassa,
                           comune="Roma")
                with self._spia_della_tassa() as spia, self.ascolta() as righe:
                    esito = self.r._riasserisci_incasso(rec, rif)
                self.assertIs(esito, True, "una tassa %r fa esplodere l'incasso: %r"
                              % (tassa, righe))
                self.assertEqual([], spia.call_args_list,
                                 "una riscossione di tassa %r scritta nel registro del comune"
                                 % (tassa,))

    def _senza_totale(self, rif, **resto):
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        corpo = json.loads(con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                       (rif,)).fetchone()[0])
        corpo.pop("totale_cents", None)
        corpo.pop("prezzo_guest_cents", None)
        corpo.update(resto)
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()

    def test_M1d_senza_il_totale_l_incasso_non_si_salta_in_silenzio(self):
        rif = self.pagata("casa-m1j", "pi_m1j", bloccata=True)["riferimento"]
        self._senza_totale(rif)
        with self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1j")
        _deve(self.incassi(rif) == [], "PREMESSA: senza totale l'incasso non si scrive",
              self.incassi(rif))
        self.assertEqual("incassato", esito)
        self._riga(righe, "totale_sconosciuto", rif)

    def test_M1d_un_totale_zero_scritto_tace(self):
        rif = self.pagata("casa-m1l", "pi_m1l", bloccata=True)["riferimento"]
        self._senza_totale(rif, totale_cents=0)
        with self.ascolta() as righe:
            self.r._incassa_blocco(rif, "pi_m1l")
        self.assertEqual([], self.errori_con(righe, "totale_sconosciuto"),
                         "FALSO ALLARME: zero e' un importo scritto, non un importo che manca")
        # M1-e (mutazione `totale > 0` -> `>=`): un totale zero non ha una riga da cercare
        self.assertEqual([], self.errori_con(righe, "incasso_non_scritto")
                         + self.errori_con(righe, "passo_esploso"),
                         "FALSO ALLARME: col totale zero si cerca nel libro un incasso che non "
                         "c'e' da scrivere: %r" % (righe,))

    def test_M1d_senza_la_prenotazione_non_si_accusa_il_totale(self):
        # revisione: la riga sparita fra due letture non e' un corpo senza totale
        with self.ascolta() as righe:
            self.r._riasserisci_incasso(None, "R-SPARITA")
        self.assertEqual([], self.errori_con(righe, "totale_sconosciuto"))


class TestM1eIlLibroCheNonScriveLIncasso(_BancoDelBonificoLegato):
    """M1-e (revisione silent-failure-hunter del diff M1-b/c/d, 17/11, «autorizzato» del
    fondatore): se il libro non scrive (archivio bloccato, disco pieno) `fase177.registra` dice
    solo «giornale: registrazione fallita», senza codice ne' riferimento, e torna None;
    `_giornale` non guarda il ritorno e `_riasserisci_incasso` risponde «fatto»: il webhook
    risponde 200, Stripe non ritenta e il libro resta senza l'incasso dell'ospite."""

    def _libro_in_sola_lettura(self):
        """Lo stato vero (D19), non un ritorno finto: l'archivio del libro non si lascia scrivere
        e `fase177` fallisce da se' («attempt to write a readonly database»)."""
        import contextlib
        import stat

        def _file():
            return [os.path.join(self.dir, n) for n in os.listdir(self.dir)
                    if n.startswith("fin.db")]

        @contextlib.contextmanager
        def _cm():
            _deve(_file(), "PREMESSA: il libro ha il suo archivio", os.listdir(self.dir))
            for f in _file():
                os.chmod(f, stat.S_IREAD)
            try:
                yield
            finally:
                # l'elenco si RILEGGE: su Linux, in WAL, SQLite crea `-shm` e `-wal` coi permessi
                # del db (sola lettura) e il ritentativo restava bloccato (CI della #328, 17/11)
                for f in _file():
                    os.chmod(f, stat.S_IREAD | stat.S_IWRITE)
        return _cm()

    def _prenotata(self, slug, pi):
        self.pubblica(slug)
        rif = self.prenota(slug, 20)["riferimento"]
        self.sis.stripe = self.stripe
        self.stripe.sessioni["cs_" + pi] = ("paid", pi)
        self.stripe.pagamenti[pi] = "succeeded"
        return rif

    def _tipi(self, rif):
        return sorted(m.get("tipo") for m in self.sis.finanza.movimenti(rif))

    def _riga(self, righe, rif):
        trovate = self.errori_con(righe, "codice: incasso_non_scritto")
        self.assertEqual(1, len(trovate), "NESSUN ERROR 'incasso_non_scritto': %r" % (righe,))
        self.assertIn("riferimento: " + fase83_server._rif_per_registro(rif), trovate[0])
        return trovate[0]

    def test_M1e_il_libro_che_non_scrive_grida_e_Stripe_ritenta(self):
        rif = self._prenotata("casa-m1e", "pi_m1e")
        with self._libro_in_sola_lettura(), self.ascolta() as righe:
            s, c = self.paga(rif, "pi_m1e")
        _deve(self.incassi(rif) == [], "PREMESSA: col libro in sola lettura l'incasso non c'e'",
              self._tipi(rif))
        self.assertNotEqual(200, s, "il libro non ha scritto l'incasso e il webhook risponde "
                                    "«fatto»: Stripe non ritenta piu' (%r)" % (c,))
        riga = self._riga(righe, rif)
        self.assertIn("incasso", riga.split("mancano:")[1].split("|")[0], riga)
        # Stripe ritenta col libro di nuovo sano: l'incasso si scrive, una volta
        with self.ascolta() as righe:
            s2, c2 = self.paga(rif, "pi_m1e")
        self.assertEqual(200, s2, "il ritentativo col libro sano non dice «fatto»: %r" % (c2,))
        self.assertEqual(["commissione", "incasso"], [t for t in self._tipi(rif)
                                                      if t in ("commissione", "incasso")])
        self.assertEqual([], self.errori_con(righe, "incasso_non_scritto"))

    def _libro_che_salta(self, tipo):
        """Il libro che non scrive UNA sola riga: con l'archivio intero in sola lettura non si
        distingue quale riga si guarda."""
        fc = self.sis.finanza
        vero = fc.movimento
        return mock.patch.object(fc, "movimento", side_effect=lambda **k: (
            None if k.get("tipo") == tipo else vero(**k)))

    def test_M1e_la_commissione_che_non_si_scrive_grida(self):
        rif = self._prenotata("casa-m1f", "pi_m1f")
        with self._libro_che_salta("commissione"), self.ascolta() as righe:
            s, c = self.paga(rif, "pi_m1f")
        _deve("incasso" in self._tipi(rif) and "commissione" not in self._tipi(rif),
              "PREMESSA: l'incasso c'e', la commissione no", self._tipi(rif))
        self.assertNotEqual(200, s, "commissione non scritta e il webhook dice «fatto»")
        riga = self._riga(righe, rif)
        self.assertEqual("commissione", riga.split("mancano:")[1].split("|")[0].strip(), riga)

    def test_M1e_la_tassa_che_non_si_scrive_grida(self):
        rif = self._prenotata("casa-m1g", "pi_m1g")
        s, c = self.paga(rif, "pi_m1g")
        _deve(s == 200 and "tassa_incassata" not in self._tipi(rif),
              "PREMESSA: pagata, e nessuna tassa ancora nel libro", s, c, self._tipi(rif))
        rec = dict(self.sis.pagamenti_pendenti.info(rif), tassa_cents=250, comune="Roma")
        with self._libro_che_salta("tassa_incassata"), self.ascolta() as righe:
            esito = self.r._riasserisci_incasso(rec, rif)
        self.assertIs(esito, False, "la tassa trattenuta non e' nel libro e si dice «fatto»")
        riga = self._riga(righe, rif)
        self.assertEqual("tassa_incassata", riga.split("mancano:")[1].split("|")[0].strip(), riga)

    def test_M1e_una_commissione_netta_zero_non_si_cerca(self):
        # mutazione `_comm_netta > 0` -> `>=`: la commissione netta zero (credito che copre
        # tutto) non si scrive, e cercarla nel libro griderebbe a vuoto
        rif = self.pagata("casa-m1q", "pi_m1q", bloccata=True)["riferimento"]
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        corpo = json.loads(con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                       (rif,)).fetchone()[0])
        corpo.update(commissione_cents=0, costo_pagamento_cents=0, sconto_credito_cents=0)
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        with self.ascolta() as righe:
            esito = self.r._incassa_blocco(rif, "pi_m1q")
        _deve(esito == "incassato" and self._tipi(rif).count("incasso") == 1
              and "commissione" not in self._tipi(rif),
              "PREMESSA: incassato, incasso scritto, nessuna commissione", esito, self._tipi(rif))
        self.assertEqual([], self.errori_con(righe, "incasso_non_scritto"),
                         "FALSO ALLARME: una commissione zero non e' una riga mancante: %r"
                         % (righe,))

    def test_M1e_col_libro_sano_l_allarme_tace(self):
        # l'altra direzione (ferrea 10): anche al ritentativo, con le righe gia' scritte
        rif = self._prenotata("casa-m1h2", "pi_m1h2")
        with self.ascolta() as righe:
            s, c = self.paga(rif, "pi_m1h2")
            s2, c2 = self.paga(rif, "pi_m1h2")
            rec = dict(self.sis.pagamenti_pendenti.info(rif), tassa_cents=250, comune="Roma")
            esito = self.r._riasserisci_incasso(rec, rif)
        _deve(s == 200 and s2 == 200, "PREMESSA: pagata e ritentata", s, c, s2, c2)
        self.assertIs(esito, True)
        self.assertEqual(["commissione", "incasso", "tassa_incassata"],
                         [t for t in self._tipi(rif)
                          if t in ("commissione", "incasso", "tassa_incassata")])
        self.assertEqual([], self.errori_con(righe, "incasso_non_scritto"),
                         "FALSO ALLARME col libro sano: %r" % (righe,))


class TestIlBonificoParteDaiSoldiDellOspite(_BancoDelBonificoLegato):
    """COMPITO 41 (busta 4 di GML, 4/10). Il bonifico all'host usciva dal saldo DISPONIBILE della
    piattaforma: il 4/10 era -0,27 EUR, i soldi appena incassati ci entrano solo dopo giorni e
    i bonifici automatici del conto lo svuotano ogni giorno («Automatic payouts can interfere
    with transfers that don't have a defined source_transaction»). Allora il bonifico falliva,
    Stripe non lo ritenta e l'host aspettava un bonifico a mano. Legato all'ADDEBITO
    dell'ospite (`source_transaction`) Stripe lo accetta e lo esegue quando quei soldi sono
    disponibili (docs.stripe.com/connect/separate-charges-and-transfers, letto l'11/10/2026).
    L'addebito si legge dal pagamento salvato sulla prenotazione (`stripe_pi`)."""

    def test_il_bonifico_e_LEGATO_all_addebito_dell_ospite(self):
        b = self.pagata("casa-c1", "pi_c1", bloccata=False)
        rif = b["riferimento"]
        self.giro_orario()
        dovuto = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        self.assertEqual([("acct_banco", dovuto, "EUR", rif, "ch_c1")], self.connect.bonifici,
                         "IL BONIFICO NON E' LEGATO AL PAGAMENTO DELL'OSPITE: esce dal saldo "
                         "disponibile e fallisce se non basta: %r" % (self.connect.bonifici,))
        self.assertEqual(["pi_c1"], self.stripe.addebiti_letti,
                         "l'addebito si legge dal pagamento di QUESTA prenotazione")

    def test_se_l_addebito_non_si_sa_il_bonifico_parte_come_prima_e_lo_dice(self):
        b = self.pagata("casa-c2", "pi_c2", bloccata=False)
        rif = b["riferimento"]
        self.stripe.addebito_di = lambda pi: ""
        with self.ascolta() as righe:
            self.giro_orario()
        dovuto = int(self.sis.garanzia.stato(rif)["host_riceve_cents"])
        self.assertEqual([("acct_banco", dovuto, "EUR", rif, "")], self.connect.bonifici,
                         "senza addebito il bonifico deve partire come prima: %r"
                         % (self.connect.bonifici,))
        self.assertTrue(self.avvisi_con(righe, "BONIFICO NON LEGATO AL PAGAMENTO"),
                        "un bonifico non legato parte in silenzio: %r" % (righe,))

    def test_se_la_lettura_dell_addebito_ESPLODE_il_bonifico_parte_e_il_registro_lo_dice(self):
        b = self.pagata("casa-c3", "pi_c3", bloccata=False)

        def esplode(pi):
            raise RuntimeError("stripe giu")
        self.stripe.addebito_di = esplode
        with self.ascolta() as righe:
            self.giro_orario()
        self.assertEqual([""], [x[4] for x in self.connect.bonifici], "%r" % (self.connect.bonifici,))
        self.assertTrue(self.avvisi_con(righe, "addebito dell'ospite non letto",
                                        "|exc_info:RuntimeError"), "%r" % (righe,))
        self.assertTrue(self.avvisi_con(righe, "BONIFICO NON LEGATO AL PAGAMENTO",
                                        b["riferimento"]), "%r" % (righe,))

    def test_un_legame_con_cio_che_non_e_un_addebito_non_si_manda(self):
        for i, risposta in enumerate(("pi_c4", "re_1", mock.Mock(), b"ch_1", None)):
            with self.subTest(risposta=risposta):
                self.stripe = _StripeCheConosceLAddebito()
                self.pagata("casa-c4-%d" % i, "pi_c4%d" % i, bloccata=False)
                self.connect.bonifici.clear()
                self.stripe.addebito_di = lambda pi, risposta=risposta: risposta
                self.giro_orario()
                self.assertEqual([""], [x[4] for x in self.connect.bonifici],
                                 "legame con %r: %r" % (risposta, self.connect.bonifici))

    def test_senza_un_fornitore_che_legge_l_addebito_il_bonifico_parte_come_prima(self):
        for i, fornitore in enumerate((None, object())):
            with self.subTest(fornitore=fornitore):
                self.pagata("casa-c5-%d" % i, "pi_c5%d" % i, bloccata=False)
                self.connect.bonifici.clear()
                self.sis.stripe = fornitore
                self.giro_orario()
                self.assertEqual([""], [x[4] for x in self.connect.bonifici],
                                 "%r" % (self.connect.bonifici,))


class TestDopoUnaContestazioneDiCartaLaCancellazioneNonLasciaUnBonificoFantasma(
        _BancoDelBonificoLegato):
    """D1, trovato dal giro lungo della macchina il 12/10 (chargeback -> ospite_cancella, e
    chargeback -> admin_rimborso). La contestazione della carta mette il bonifico dell'host a
    'trattenuto'; se poi l'ospite cancella o l'admin rimborsa (host a zero),
    `_payout_trattieni` toglieva la riga solo se 'in_attesa' o 'maturato': la riga restava
    'trattenuto' all'importo PIENO su una prenotazione rimborsata, per sempre (lo stesso D13
    della prova vera: soldi «Fermi» mai dovuti), e chi un giorno sbloccasse i trattenuti
    pagherebbe l'host di una prenotazione cancellata. Quando cancella l'host la riga si toglie
    gia'. Resta 'trattenuto' solo un bonifico GIA' PARTITO (riga `payout_host` nel giornale)."""

    def _contestata(self, slug, pi):
        b = self.pagata(slug, pi, bloccata=False)
        s, c = self.contestazione(pi, dp="dp_" + pi)
        _deve(s == 200 and self.sis.payout.stato_di(b["riferimento"]) == "trattenuto",
              "PREMESSA: la contestazione trattiene il bonifico", s, c,
              self.sis.payout.stato_di(b["riferimento"]))
        return b

    def test_contestazione_poi_l_OSPITE_non_cancella_e_la_riga_del_bonifico_RESTA_trattenuta(self):
        # RISCRITTA il 14/10. Prima l'ospite cancellava con la contestazione della banca aperta
        # e questa prova guardava che la riga del bonifico sparisse col rimborso pieno (D1). Da
        # F2 («autorizzato» del 14/10) con la banca che contesta decide la banca: cancellare
        # risponde `controversia_aperta` e non muove niente, quindi la riga resta 'trattenuto'
        # all'importo pieno, e non e' un fantasma: la prenotazione non e' rimborsata. Il D1 vivo
        # resta sulla strada dell'admin (la prova qui sotto).
        b = self._contestata("casa-d1a", "pi_d1a")
        rif = b["riferimento"]
        riga = self.sis.payout.info(rif)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual((409, "controversia_aperta"), (s, (c or {}).get("errore")),
                         "CANCELLATA CON LA BANCA CHE CONTESTA: %s %r" % (s, c))
        self.assertEqual(("pagato", "contestato", "trattenuto", riga),
                         (self.sis.pagamenti_pendenti.info(rif)["stato"],
                          self.sis.garanzia.stato(rif)["stato"], self.sis.payout.stato_di(rif),
                          self.sis.payout.info(rif)),
                         "la cancellazione rifiutata ha mosso pagamento, garanzia o bonifico")

    def test_contestazione_poi_l_ADMIN_rimborso_e_rifiutato_e_non_muove_niente(self):
        # RISCRITTA il 25/10 (pacco 1, voce 2, «autorizzato»; Kimi K10). Prima questa prova
        # pretendeva che l'admin rimborsasse con la banca che contesta (garanzia 'annullato',
        # riga del bonifico tolta): l'ospite riceveva i soldi da noi E dalla sua banca. Ora
        # decide la banca, come per la cancellazione dell'ospite qui sopra.
        b = self._contestata("casa-d1b", "pi_d1b")
        rif = b["riferimento"]
        riga = self.sis.payout.info(rif)
        idem = self.sis.firma.decodifica(b["voucher_token"]).get("idem_key", "")
        s, c = self.g("POST", "/api/admin/rimborso",
                      {"alloggio_id": "casa-d1b", "check_in": _fra(20), "check_out": _fra(22),
                       "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual((409, "controversia_aperta"), (s, (c or {}).get("errore")),
                         "RIMBORSATO CON LA BANCA CHE CONTESTA: %s %r" % (s, c))
        self.assertEqual(("pagato", "contestato", "trattenuto", riga),
                         (self.sis.pagamenti_pendenti.info(rif)["stato"],
                          self.sis.garanzia.stato(rif)["stato"], self.sis.payout.stato_di(rif),
                          self.sis.payout.info(rif)),
                         "il rimborso rifiutato ha mosso pagamento, garanzia o bonifico")

    def test_contestazione_poi_il_pannello_admin_NON_offre_Rimborsa(self):
        # pacco 1, voce 2 (25/10): lo stesso freno nell'elenco dell'admin (mutante della #279,
        # fase83 `_admin_prenotazioni`: la chiave del calendario resa vuota sopravviveva)
        self._contestata("casa-d1d", "pi_d1d")
        s, adm = self.g("GET", "/api/admin/prenotazioni", None, {"X-Admin-Key": "ak"})
        self.assertEqual(200, s, adm)
        riga = [p for p in adm["prenotazioni"] if p.get("alloggio_id") == "casa-d1d"]
        _deve(len(riga) == 1 and riga[0]["stato"] in ("pagata", "bloccata_sulla_carta", "attiva"),
              "PREMESSA: la prenotazione contestata e' in elenco e pagata", riga)
        self.assertIs(riga[0]["rimborsabile"], False,
                      "«Rimborsa» offerto con la banca che contesta: %r" % (riga[0],))

    def test_un_bonifico_GIA_PARTITO_resta_trattenuto_e_visibile(self):
        # D19, lo stato si costruisce a mano: i soldi sono usciti (riga `payout_host`)
        b = self.pagata("casa-d1c", "pi_d1c", bloccata=False)
        rif = b["riferimento"]
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto"), "PREMESSA: trattenuto")
        self.r._giornale(tipo="payout_host", riferimento=rif, soggetto="host:" + self.hid,
                         importo_cents=self.sis.payout.info(rif)["minori"], valuta="EUR",
                         causale="bonifico Connect tr_banco all'host")
        self.assertIs(True, self.r._payout_trattieni(rif))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif),
                         "un bonifico gia' partito e' sparito dal registro: nessuno lo vede piu'")

    def test_se_il_giornale_non_si_legge_la_riga_RESTA(self):
        import sqlite3
        b = self.pagata("casa-d1d", "pi_d1d", bloccata=False)
        rif = b["riferimento"]
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto"), "PREMESSA: trattenuto")

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        self.sis.finanza.movimenti = esplode
        with self.ascolta() as righe:
            self.assertIs(True, self.r._payout_trattieni(rif))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif),
                         "nel dubbio la riga si toglie: un bonifico partito potrebbe sparire")
        self.assertTrue(self.avvisi_con(righe, "giornale illeggibile",
                                        "|exc_info:OperationalError"), "%r" % (righe,))

    def test_senza_giornale_la_riga_RESTA(self):
        # mutante sopravvissuto del 12/10 (riga del `return True` senza giornale)
        b = self.pagata("casa-d1e", "pi_d1e", bloccata=False)
        rif = b["riferimento"]
        _deve(self.sis.payout.aggiorna_stato(rif, "trattenuto"), "PREMESSA: trattenuto")
        self.sis.finanza = None
        self.assertIs(True, self.r._payout_trattieni(rif))
        self.assertEqual("trattenuto", self.sis.payout.stato_di(rif),
                         "senza giornale non si sa se il bonifico e' partito: la riga resta")


class TestLaPenaleFermataPartePoiQuandoLHostSiSblocca(_BancoDelBonificoLegato):
    """D2, trovato dal giro lungo della macchina il 12/10 (host collegato sopra la soglia DAC7:
    l'ospite cancella con penale, poi l'host completa i dati fiscali). La quota-penale
    dell'host parte solo DENTRO la cancellazione, finche' la prenotazione e' ancora 'pagato';
    se in quell'istante il bonifico era fermo (dati fiscali, verifica revocata, interruttore),
    i giri che lo ritentano trovavano 'rimborsato' e `_trasferisci_all_host` usciva muto: la
    quota restava 'maturato' per sempre. Su 'rimborsato' si paga SOLO con la garanzia divisa
    dalla penale ('risolto'), mai oltre la quota che la garanzia assegna, e come penale (niente
    ritenuta: non e' un canone)."""

    def _penale_ferma(self, slug, pi, **annuncio):
        b = self.pagata(slug, pi, bloccata=False, giorni=2, politica="moderata", **annuncio)
        rif = b["riferimento"]
        self.r._dac7_payout_bloccato = lambda hid: (True, ["iban"])
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        del self.r._dac7_payout_bloccato
        st = self.sis.garanzia.stato(rif)
        _deve(s == 200 and st["stato"] == "risolto" and 0 < int(st["host_riceve_cents"])
              and self.connect.bonifici == []
              and self.sis.payout.stato_di(rif) == "maturato"
              and self.sis.pagamenti_pendenti.info(rif)["stato"] == "rimborsato",
              "PREMESSA: penale all'host, bonifico fermo, prenotazione rimborsata", s, c, st,
              self.connect.bonifici, self.sis.payout.stato_di(rif))
        return rif, int(st["host_riceve_cents"])

    def _dati_fiscali(self):
        s, c = self.g("POST", "/api/host/dati_fiscali",
                      {"codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1",
                       "paese": "IT", "iban": "IT60X0542811101000000123456",
                       "tipo_soggetto": "individuo"}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)

    def test_la_quota_penale_ferma_parte_quando_l_host_completa_i_dati(self):
        rif, quota = self._penale_ferma("casa-d2a", "pi_d2a")
        self._dati_fiscali()
        self.assertEqual([("acct_banco", quota, "EUR", rif, "ch_d2a")], self.connect.bonifici,
                         "LA QUOTA DELLA PENALE NON PARTE MAI: l'host ha completato i dati e "
                         "il bonifico fermo e' rimasto 'maturato' (%r)" % (self.connect.bonifici,))
        self.assertEqual("in_transito", self.sis.payout.stato_di(rif))

    def test_ripartita_dopo_e_ancora_una_PENALE_niente_ritenuta(self):
        _deve(self.sis.ritenuta.imposta(True, motivo="collaudo", chi="test"),
              "PREMESSA: la ritenuta non si accende")
        rif, quota = self._penale_ferma("casa-d2b", "pi_d2b", paese="IT", cin="IT058091C2ABCDEF12")
        self._dati_fiscali()
        self.assertEqual([quota], [x[1] for x in self.connect.bonifici],
                         "la penale ripartita dopo e' stata trattata come un canone: %r"
                         % (self.connect.bonifici,))
        self.assertEqual([], [m for m in self.sis.finanza.movimenti(rif)
                              if m.get("tipo") == "ritenuta"])

    def test_un_rimborso_PIENO_con_la_riga_rimasta_non_paga_l_host(self):
        # l'altra direzione (D19): la riga del bonifico non si e' tolta (archivio bloccato) su
        # una prenotazione rimborsata per intero; la garanzia dice 0 all'host
        b = self.pagata("casa-d2c", "pi_d2c", bloccata=False)
        rif = b["riferimento"]
        vera = self.sis.payout.rimuovi
        self.sis.payout.rimuovi = lambda *a, **k: False
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.sis.payout.rimuovi = vera
        _deve(s == 200 and self.sis.garanzia.stato(rif)["stato"] == "annullato"
              and self.sis.payout.stato_di(rif) == "maturato",
              "PREMESSA: rimborso pieno con la riga rimasta", s, c,
              self.sis.garanzia.stato(rif), self.sis.payout.stato_di(rif))
        self.r._trasferisci_all_host(rif, self.sis.payout.info(rif)["minori"])
        self.assertEqual([], self.connect.bonifici,
                         "PAGATO L'HOST DI UNA PRENOTAZIONE RIMBORSATA PER INTERO: %r"
                         % (self.connect.bonifici,))

    def test_su_una_prenotazione_rimborsata_conta_SOLO_la_garanzia_risolto(self):
        # D19 (mutante sopravvissuto del 12/10): una garanzia 'rilasciato' che porta la quota
        # piena su una prenotazione rimborsata e' il caso «rimborso all'ospite E bonifico
        # all'host»; il tetto della quota non lo ferma, deve fermarlo lo stato
        rif, quota = self._penale_ferma("casa-d2e", "pi_d2e")
        vera = self.sis.garanzia.stato
        self.sis.garanzia.stato = lambda r: dict(vera(r), stato="rilasciato",
                                                 host_riceve_cents=10 ** 9)
        self.r._trasferisci_all_host(rif, quota)
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO SU UNA PRENOTAZIONE RIMBORSATA con la garanzia 'rilasciato': %r"
                         % (self.connect.bonifici,))

    def test_una_prenotazione_NON_pagata_non_si_bonifica(self):
        # mutante sopravvissuto del 12/10: il bonifico parte solo da 'pagato' (o dalla penale)
        self.pubblica("casa-d2f")
        b = self.prenota("casa-d2f", 20)
        rif = b["riferimento"]
        _deve(self.sis.pagamenti_pendenti.info(rif)["stato"] == "in_attesa"
              and (self.sis.payout.info(rif) or {}).get("minori"),
              "PREMESSA: prenotazione non pagata con la riga del bonifico",
              self.sis.pagamenti_pendenti.info(rif), self.sis.payout.info(rif))
        self.r._trasferisci_all_host(rif, self.sis.payout.info(rif)["minori"])
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO SU UNA PRENOTAZIONE NON PAGATA: %r" % (self.connect.bonifici,))

    def test_mai_oltre_la_quota_che_la_garanzia_assegna(self):
        rif, quota = self._penale_ferma("casa-d2d", "pi_d2d")
        _deve(self.sis.payout.imposta_importo(rif, quota + 500), "PREMESSA: registro gonfiato")
        with self.ascolta() as righe:
            self.r._trasferisci_all_host(rif, quota + 500)
        self.assertEqual([], self.connect.bonifici,
                         "BONIFICO OLTRE LA PENALE: garanzia %d, partiti %r"
                         % (quota, self.connect.bonifici))
        self.assertTrue(self.errori_con(righe, "BONIFICO FERMATO", "oltre la quota"),
                        "%r" % (righe,))
        # r2-bis (23/10/2026): le due cifre in euro, non in centesimi
        chiesto = quota + 500
        self.assertTrue(self.errori_con(
            righe, "chiede %d.%02d EUR," % (chiesto // 100, chiesto % 100),
            "(%d.%02d EUR)" % (quota // 100, quota % 100)), "%r" % (righe,))


class TestLeRiparazioniDel16OttobreSottoGliOcchiDelGiudice(_BancoDeiSoldiDelServer):
    """(aq), S4 e (al), riparati il 16/10: le loro guardie stanno in `test_macchina_dei_soldi`,
    `test_admin_rimborso_money` e `test_escrow_gia_liquidato`, fuori dagli occhi che il Giudice
    accende per fase83 nel giro `--diff` (`scegli_sorveglianti`). Il job `caselle` della PR #263
    ha lasciato vivi 9 mutanti su quelle righe: qui una prova per ciascuno, nel file che il
    Giudice guarda per primo (metodo della casella 5).

    Riga per riga: il debito dell'admin solo se l'ospite ha pagato, e mai da zero euro -> le due
    `test_aq_...`; la domanda
    sulla contestazione solo con un pagamento da chiedere -> `test_S4_...`; il freno della
    cancellazione dell'host e la sua nota -> le tre `test_al_...`."""

    def _pagata(self, slug, pi, giorni=20):
        self.pubblica(slug, "moderata")
        b = self.prenota(slug, giorni)
        s, c = self.paga(b["riferimento"], pi)
        _deve(s == 200 and self.sis.pagamenti_pendenti.info(b["riferimento"])["stato"] == "pagato",
              "PREMESSA: la prenotazione doveva risultare pagata", s, c)
        return b

    def _rimborsi_nel_giornale(self, rif):
        return [m.get("importo_cents") for m in self.sis.finanza.movimenti(rif)
                if m.get("tipo") == "rimborso"]

    def _riga_dovuta(self, rif):
        s, lista = self.g("GET", "/api/admin/rimborsi_dovuti", None, {"X-Admin-Key": "ak"})
        _deve(s == 200, "PREMESSA: la lista dei rimborsi dovuti risponde", s, lista)
        return [r for r in (lista.get("rimborsi") or []) if r.get("riferimento") == rif]

    def _cancella_host(self, rif):
        return self.g("POST", "/api/host/cancella", {"riferimento": rif},
                      {"X-Host-Token": self.tok})

    def _fotografia(self, rif):
        return {"pagamento": self.sis.pagamenti_pendenti.info(rif)["stato"],
                "garanzia": self.sis.garanzia.stato(rif),
                "bonifico": self.sis.payout.info(rif),
                "rimborsi": self._rimborsi_nel_giornale(rif),
                "bonificati": list(self.connect.bonifici)}

    def test_aq_il_rimborso_dell_admin_su_una_prenotazione_NON_pagata_non_scrive_un_debito(self):
        self.pubblica("casa-aq")
        b = self.prenota("casa-aq", 20)
        rif = b["riferimento"]
        rec = self.sis.pagamenti_pendenti.info(rif)
        _deve(rec["stato"] == "in_attesa"
              and int(json.loads(rec.get("corpo_json") or "{}").get("totale_cents") or 0) > 0,
              "PREMESSA: prenotazione NON pagata, con un prezzo nel record", rec)
        idem = self.sis.firma.decodifica(b["voucher_token"]).get("idem_key", "")
        s, c = self.g("POST", "/api/admin/rimborso",
                      {"alloggio_id": "casa-aq", "check_in": _fra(20), "check_out": _fra(22),
                       "idem_key": idem}, {"X-Admin-Key": "ak"})
        _deve(s == 200, "PREMESSA: il rimborso dell'admin risponde", s, c)
        self.assertEqual(([], []), (self._rimborsi_nel_giornale(rif), self._riga_dovuta(rif)),
                         "(aq) DEBITO FINTO: l'ospite non ha pagato niente e il giornale dice che "
                         "gli dobbiamo dei soldi (risposta: %r)" % (c,))

    def test_aq_un_totale_a_zero_non_chiede_una_riga_di_rimborso(self):
        """Gemella di `test_blocco_carta.test_un_totale_a_zero_non_chiede_una_riga_di_rimborso`,
        qui sotto gli occhi di fase83. Il chiamante non chiede una riga da zero euro: che
        `_giornale` la scarti da se' e' la seconda difesa, non la prima (D19). Il 16/10 `tot > 0`
        era stato tolto come «ridondante» e quella guardia e' caduta."""
        import sqlite3
        b = self._pagata("casa-aq0", "pi_aq0")
        rif = b["riferimento"]
        rec = self.sis.pagamenti_pendenti.info(rif)
        corpo = dict(json.loads(rec.get("corpo_json") or "{}"), totale_cents=0,
                     prezzo_guest_cents=0)
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        chieste, vero = [], self.r._giornale
        self.r._giornale = lambda *a, **k: (chieste.append(k), vero(*a, **k))[1]
        idem = self.sis.firma.decodifica(b["voucher_token"]).get("idem_key", "")
        s, c = self.g("POST", "/api/admin/rimborso",
                      {"alloggio_id": "casa-aq0", "check_in": _fra(20), "check_out": _fra(22),
                       "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertEqual([k for k in chieste if k.get("tipo") == "rimborso"], [],
                         "chiesta una riga di rimborso da zero euro")
        self.assertIn("non determinabile", c.get("rimborso_stripe", ""))

    def test_S4_senza_un_pagamento_da_chiedere_la_riga_non_inventa_la_contestazione(self):
        """Il pagamento e' arrivato senza `payment_intent` (fuori da Stripe, o un webhook senza
        `pi_`): la riga dice che manca quello, e basta. Chiedere a Stripe «c'e' una contestazione?»
        senza un pagamento da nominare da' «non lo so» (`payment_intent_assente`), e un
        «verifica_contestazione» in piu' sarebbe un falso allarme (regola ferrea 10)."""
        b = self._pagata("casa-s4", "")
        rif = b["riferimento"]
        s, c = self._cancella_host(rif)
        _deve(s == 200, "PREMESSA: l'host cancella e l'ospite e' da rimborsare", s, c)
        righe = self._riga_dovuta(rif)
        _deve(len(righe) == 1, "PREMESSA: la riga del rimborso dovuto c'e'", righe)
        self.assertEqual((["payment_intent"], False), (righe[0].get("manca"), righe[0].get("bottone")),
                         "la riga senza pagamento da chiedere dice cose diverse da «manca il "
                         "payment_intent»: %r" % (righe[0],))

    def test_al_dopo_la_decisione_dell_arbitro_con_zero_all_host_l_host_NON_cancella(self):
        b = self._pagata("casa-al1", "pi_al1")
        rif = b["riferimento"]
        _deve(self.sis.garanzia.contesta(rif, "non corrisponde").get("ok"),
              "PREMESSA: la garanzia doveva poter diventare contestata")
        tutto = int(self.sis.garanzia.stato(rif)["importo_host_cents"])
        _deve(self.sis.garanzia.risolvi(rif, rimborso_ospite_cents=tutto).get("ok"),
              "PREMESSA: l'arbitro decide")
        st = self.sis.garanzia.stato(rif)
        _deve((st["stato"], int(st["host_riceve_cents"])) == ("risolto", 0),
              "PREMESSA: arbitro al 100% per l'ospite, zero all'host", st)
        prima = self._fotografia(rif)
        s, c = self._cancella_host(rif)
        self.assertEqual((409, "escrow_gia_liquidato"), (s, (c or {}).get("errore")),
                         "(al) L'HOST HA CANCELLATO DOPO LA DECISIONE DELL'ARBITRO: %s %r" % (s, c))
        self.assertIn("arbitro", str((c or {}).get("nota")), c)
        self.assertEqual(prima, self._fotografia(rif), "la cancellazione rifiutata ha mosso soldi")

    def test_al_col_soggiorno_confermato_l_host_NON_cancella(self):
        b = self._pagata("casa-al2", "pi_al2")
        rif = b["riferimento"]
        _deve(self.sis.garanzia.conferma_ospite(rif).get("ok"),
              "PREMESSA: l'ospite conferma «tutto ok»")
        st = self.sis.garanzia.stato(rif)
        _deve(st["stato"] == "rilasciato" and int(st["host_riceve_cents"]) > 0,
              "PREMESSA: garanzia sbloccata all'host", st)
        prima = self._fotografia(rif)
        s, c = self._cancella_host(rif)
        self.assertEqual((409, "escrow_gia_liquidato", int(st["host_riceve_cents"])),
                         (s, (c or {}).get("errore"), (c or {}).get("gia_liquidato_cents")),
                         "L'HOST HA CANCELLATO UN SOGGIORNO GIA' SBLOCCATO: %s %r" % (s, c))
        self.assertIn("soggiorno", str((c or {}).get("nota")), c)
        self.assertEqual(prima, self._fotografia(rif), "la cancellazione rifiutata ha mosso soldi")

    def test_al_con_la_garanzia_ancora_aperta_l_host_cancella(self):
        # l'altra direzione (regola ferrea 10): il freno non scatta prima del tempo
        b = self._pagata("casa-al3", "pi_al3")
        rif = b["riferimento"]
        _deve(self.sis.garanzia.stato(rif)["stato"] == "in_garanzia",
              "PREMESSA: garanzia aperta", self.sis.garanzia.stato(rif))
        s, c = self._cancella_host(rif)
        self.assertEqual((200, "cancellata_host"), (s, (c or {}).get("stato")),
                         "il freno ha fermato una cancellazione legittima: %s %r" % (s, c))


class TestR2bisIRegistriDeiRimborsiScrivonoInValuta(_BancoDeiSoldiDelServer):
    """r2-bis (23/10/2026, «autorizzato»), stessa malattia di r1 e r2: le righe dei rimborsi
    stampavano le UNITA' MINORI accanto alla valuta («importo=20000 EUR»): chi legge il registro
    crede 20000 euro. Trovate da GML (compito 19, punto d); l'oracolo qui sotto e' scritto a
    parte, senza chiamare il formattatore del server."""

    _pagata = TestLeRiparazioniDel16OttobreSottoGliOcchiDelGiudice._pagata

    @staticmethod
    def _eur(c):
        return "%d.%02d EUR" % (c // 100, c % 100)

    def _rimborso_admin(self, slug, pi, esito):
        b = self._pagata(slug, pi)
        chiesti = []
        idem = self.sis.firma.decodifica(b["voucher_token"]).get("idem_key", "")
        with mock.patch.object(self.sis.stripe, "rimborsa",
                               lambda p, imp, chiave=None: (chiesti.append(imp), esito)[1]), \
                self.ascolta() as righe:
            s, c = self.g("POST", "/api/admin/rimborso",
                          {"alloggio_id": slug, "check_in": _fra(20), "check_out": _fra(22),
                           "idem_key": idem}, {"X-Admin-Key": "ak"})
        _deve(len(chiesti) == 1, "PREMESSA: il rimborso doveva arrivare a Stripe", s, c, chiesti)
        return righe, chiesti[0]

    def test_il_rimborso_ESEGUITO_scrive_euro(self):
        righe, imp = self._rimborso_admin("casa-r2b1", "pi_r2b1", {"ok": True, "id": "re_r2b"})
        trovate = [r for r in righe if "RIMBORSO ESEGUITO" in r]
        self.assertEqual(len(trovate), 1, "%r" % (righe,))
        self.assertIn("importo=%s stripe=" % self._eur(imp), trovate[0])

    def test_il_rimborso_FALLITO_scrive_euro(self):
        righe, imp = self._rimborso_admin("casa-r2b2", "pi_r2b2",
                                          {"ok": False, "id": "", "motivo": "carta_chiusa"})
        trovate = self.errori_con(righe, "RIMBORSO FALLITO")
        self.assertEqual(len(trovate), 1, "%r" % (righe,))
        self.assertIn("importo=%s ->" % self._eur(imp), trovate[0])

    def test_la_cancellazione_dell_host_scrive_euro(self):
        b = self._pagata("casa-r2b3", "pi_r2b3")
        with self.ascolta() as righe:
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": b["riferimento"]},
                          {"X-Host-Token": self.tok})
        _deve(s == 200 and c.get("rimborso_cliente_cents", 0) > 0,
              "PREMESSA: cancellazione dell'host con rimborso all'ospite", s, c)
        trovate = [r for r in righe if "HOST ha cancellato" in r]
        self.assertEqual(len(trovate), 1, "%r" % (righe,))
        # la penale dipende dalla politica (qui moderata): basta che sia scritta in euro
        self.assertRegex(trovate[0], r"cliente rimborso %s, penale host \d+\.\d\d EUR \|"
                         % re.escape(self._eur(c["rimborso_cliente_cents"])))

    def test_il_formattatore_conosce_yen_dinari_e_il_segno(self):
        """GML compito 19 (e): «sempre /100» in `_fmt_importo` passava tutte le prove (lo yen
        sulla riga del bonifico a mano diventava 870.00 JPY); compito 22 (e): coi negativi la
        divisione intera dava -11.50 per -1050."""
        f = self.r._fmt_importo
        self.assertEqual(f(8700, "JPY"), "8700 JPY")
        self.assertEqual(f(8700, "KWD"), "8.700 KWD")
        self.assertEqual(f(5, "KWD"), "0.005 KWD")
        self.assertEqual(f(8700, "EUR"), "87.00 EUR")
        self.assertEqual(f(-1050, "EUR"), "-10.50 EUR")
        self.assertEqual(f(-5, "EUR"), "-0.05 EUR")
        # il confine: zero non ha segno (mutante `< 0` -> `<= 0` del giro --diff della PR #274)
        self.assertEqual(f(0, "EUR"), "0.00 EUR")


class TestLaDataDelCheckInSiLeggeUgualeSuOgniPython(unittest.TestCase):
    """DATE-311 (19/10): dal Python 3.11 `date.fromisoformat` accetta anche '20260905' e
    '2026-W36-6'. Le due funzioni del check-in accettano solo AAAA-MM-GG, su ogni versione.
    Gemella di `test_fusi_orari.test_non_si_rompe_su_una_data_assurda`, qui perche' il
    Giudice `--diff` guarda questo file: li' il mutante su `_istante_fine_tutela` passava."""

    def test_una_data_giusta_da_l_istante_e_la_fine_tutela(self):
        inizio = fase83_server._istante_checkin_prudente("2026-09-05")
        self.assertIsNotNone(inizio)
        self.assertEqual(fase83_server._istante_fine_tutela("2026-09-05", 24),
                         inizio + 24 * 3600)

    def test_le_forme_compatte_e_a_settimane_sono_rifiutate(self):
        for cattiva in ("20260905", "2026-W36-6", "2026W366", "2026-13-45", ""):
            with self.subTest(data=cattiva):
                self.assertIsNone(fase83_server._istante_checkin_prudente(cattiva))
                self.assertIsNone(fase83_server._istante_fine_tutela(cattiva, 24))


class TestIlPagamentoAMano(_BancoDeiBonifici):
    """⛔ R1 e R3 (revisione Trail of Bits della #268, 20/10; «autorizzato» del fondatore il
    21/10). LE GUARDIE STANNO QUI, NEL TEST DEDICATO DEL SERVER, come
    `TestIlPulsanteDellaControversia`: il giro `--diff master` del 21/10 (16:41-18:02) ha
    lasciato 33 mutanti vivi su 37 non perche' le righe fossero scoperte, ma perche' le guardie
    stavano in `test_movimenti_giornale`, fuori dagli 8 occhi che il Giudice accende. Il banco e'
    quello dei bonifici (importato): un solo banco, non due copie.
    R1: dopo un rifiuto di Stripe (o con l'host senza Stripe) il prodotto chiedeva il bonifico
    A MANO ma lasciava il payout 'maturato', e nessuna azione registrava il pagamento fatto a
    mano: il primo sblocco (verifica dell'host, dati fiscali) lo ripagava con Stripe. Modern
    Treasury, «Edge cases in complex payment operations»: un pagamento rimandato dopo un
    fallimento e' riuscito due volte -> «block redrafts after success».
    R3: Stripe non ritenta da solo un bonifico fallito, «You must explicitly attempt the
    transfer again» (docs.stripe.com/connect/account-balances, letta il 21/10/2026)."""

    def _rifiuto_di_stripe(self):
        corpo = json.dumps({"error": {"type": "invalid_request_error",
                                      "code": "balance_insufficient",
                                      "message": "Insufficient funds"}}).encode("utf-8")
        return urllib.error.HTTPError("https://api.stripe.com/v1/transfers", 400,
                                      "Bad Request", {}, io.BytesIO(corpo))

    def _soggiorno_confermato(self, rif):
        """«Tutto ok» dell'ospite: la garanzia e' dell'host (il bonifico lo si chiama a parte)."""
        self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))

    def _lo_pago_io_a_mano(self, rif):
        return self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif},
                      {"X-Admin-Key": "ak"})

    def _sblocco_della_verifica(self):
        codice, risposta = self.g("POST", "/api/admin/verifica_stato",
                                  {"host_id": self.hid, "stato": "verificato"},
                                  {"X-Admin-Key": "ak"})
        self.assertEqual(codice, 200, risposta)

    def test_R1_un_bonifico_preso_in_carico_A_MANO_non_lo_ripaga_Stripe(self):
        """Il fondatore paga a mano il bonifico che il prodotto gli ha chiesto. Prima lo dice al
        prodotto («Lo pago io a mano»), poi un giro automatico ritenta i payout 'maturato': quel
        payout non deve ripartire con Stripe. Due strade portano al «a mano»: Stripe rifiuta il
        bonifico, o l'host non ha collegato Stripe (e lo collega dopo)."""
        for caso in ("Stripe rifiuta", "host senza Stripe"):
            with self.subTest(caso):
                stripe = _StripeDeiBonifici(self._rifiuto_di_stripe(), ricorda_chiavi=False,
                                            eseguito_prima=False)
                rif, netto = self._bonifico_con(stripe)
                if caso == "host senza Stripe":
                    self.sis.registro_host.imposta_stripe_account(self.hid, "")
                    stripe.guasto = None                  # quando lo collega, Stripe accetta
                self._soggiorno_confermato(rif)
                self.r._trasferisci_all_host(rif, netto)  # il bonifico non parte
                self.assertEqual(stripe.bonifici, [], "premessa: nessun bonifico e' partito")
                self.assertEqual(self.sis.payout.stato_di(rif), "maturato")
                codice, risposta = self._lo_pago_io_a_mano(rif)
                self.sis.registro_host.imposta_stripe_account(self.hid, "acct_TEST")
                self._sblocco_della_verifica()            # il giro che ritenta i 'maturato'
                self.assertEqual(stripe.bonifici, [],
                                 "%s: l'host e' stato pagato DUE volte, a mano dal fondatore e poi "
                                 "da Stripe allo sblocco della verifica (risposta al «lo pago io a "
                                 "mano»: %r %r)" % (caso, codice, risposta))
                self.assertEqual(codice, 200, risposta)
                self.assertEqual(risposta.get("stato"), "preso_in_carico")
                self.assertEqual(risposta.get("importo_cents"), netto)
                # 'in_transito', come un bonifico Connect partito: il bonifico dalla banca e'
                # in viaggio, e ogni guardia anti-doppio che c'e' gia' lo riconosce
                self.assertEqual(self.sis.payout.stato_di(rif), "in_transito")
                self.assertEqual(self._tipi(rif).count("payout_host"), 1,
                                 "il pagamento a mano non e' nel giornale, o c'e' due volte")
                self.assertTrue(self.sis.finanza.verifica_catena()["ok"])
                self.assertEqual(stripe.inattesi, [])

    def test_R1_il_lo_pago_io_a_mano_rilegge_Stripe_e_si_ferma_se_non_e_sicuro(self):
        """Il pulsante non si fida del registro: chiede a Stripe se il bonifico c'e' gia'. Se c'e'
        (un esito sconosciuto che era partito davvero) o se Stripe non risponde, NON prende in
        carico niente: pagare a mano li' e' esattamente il doppio pagamento. E non paga una
        garanzia ancora aperta: quei soldi non sono ancora dell'host."""
        # il bonifico parte, la risposta no, e nemmeno la rilettura subito dopo: esito sconosciuto
        stripe = _StripeDeiBonifici(TimeoutError("The read operation timed out"),
                                    ricorda_chiavi=True, letture_rotte=(2,))
        rif, netto = self._bonifico_con(stripe)
        self._soggiorno_confermato(rif)
        self.r._trasferisci_all_host(rif, netto)
        self.assertEqual(len(stripe.bonifici), 1, "premessa: il bonifico e' su Stripe")
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato", "premessa")
        codice, risposta = self._lo_pago_io_a_mano(rif)
        self.assertEqual(codice, 409, risposta)
        self.assertEqual(risposta.get("errore"), "gia_su_stripe")
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato")
        self.assertNotIn("payout_host", self._tipi(rif))

        stripe2 = _StripeDeiBonifici(None, ricorda_chiavi=True, letture_rotte=(1,))
        rif2, _ = self._bonifico_con(stripe2)
        self._soggiorno_confermato(rif2)
        codice, risposta = self._lo_pago_io_a_mano(rif2)
        self.assertEqual(codice, 409, risposta)
        self.assertEqual(risposta.get("errore"), "stripe_non_risponde")
        self.assertEqual(self.sis.payout.stato_di(rif2), "maturato")

        stripe3 = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif3, _ = self._bonifico_con(stripe3)                # garanzia ancora aperta
        codice, risposta = self._lo_pago_io_a_mano(rif3)
        self.assertEqual(codice, 409, risposta)
        self.assertEqual(risposta.get("errore"), "garanzia_aperta")
        self.assertEqual(self.sis.payout.stato_di(rif3), "maturato")
        self.assertEqual(stripe2.bonifici + stripe3.bonifici, [])
        with mock.patch.object(self.r, "_puo_azione", return_value=False):
            codice, _ = self._lo_pago_io_a_mano(rif3)
        self.assertEqual(codice, 403, "il ruolo 'supporto' non muove soldi")

    def test_R1_con_Stripe_collegato_a_mano_solo_dopo_un_RIFIUTO_certo(self):
        """Revisione differenziale del 21/10 (RV1): un esito sconosciuto non scrive righe nel
        giornale e lascia il payout 'maturato'. Se il bonifico e' partito ma la lista di Stripe
        non lo mostra ancora, la rilettura del pulsante non lo vede: pagato a mano, l'host e'
        pagato due volte. Il bonifico a mano non ha la chiave anti-doppio di Stripe, il
        ritentativo automatico si' (docs.stripe.com/api/idempotent_requests, letta il 21/10):
        con un conto Stripe si prende in carico a mano solo dopo un rifiuto CERTO (la riga
        `payout_manuale`), e un esito sconosciuto lo chiude il giro orario."""
        stripe = _StripeDeiBonifici(TimeoutError("The read operation timed out"),
                                    ricorda_chiavi=True, eseguito_prima=False)
        rif, netto = self._bonifico_con(stripe)
        self._soggiorno_confermato(rif)
        self.r._trasferisci_all_host(rif, netto)          # nessuna risposta: esito sconosciuto
        self.assertEqual(stripe.bonifici, [], "premessa: su Stripe non c'e' (ancora) niente")
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato", "premessa")
        self.assertNotIn("payout_manuale", self._tipi(rif), "premessa: nessun rifiuto certo")
        codice, risposta = self._lo_pago_io_a_mano(rif)
        self.assertEqual(codice, 409, "preso in carico a mano dopo un esito SCONOSCIUTO: se il "
                                      "bonifico era partito l'host e' pagato due volte (%r)"
                                      % (risposta,))
        self.assertEqual(risposta.get("errore"), "nessun_rifiuto_certo")
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato")
        self.assertNotIn("payout_host", self._tipi(rif))
        self.r._ritenta_bonifici_fermi()                  # lo chiude il giro orario
        self.assertEqual(len(stripe.bonifici), 1)
        self.assertEqual(self.sis.payout.stato_di(rif), "in_transito")
        self.assertEqual(stripe.inattesi, [])

    def test_R1_il_pulsante_aspetta_il_bonifico_automatico_in_viaggio(self):
        """La gara: un giro automatico ha spedito il bonifico a Stripe e aspetta la risposta, e
        proprio allora si preme «Lo pago io a mano». Senza `_BONIFICI_LOCK` la rilettura di Stripe
        non vede ancora niente, il pulsante prende in carico, poi Stripe esegue: l'host e' pagato
        due volte. Col lucchetto il pulsante aspetta, e trova il bonifico gia' partito."""
        from fase101_stripe_connect import ProviderConnect
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, netto = self._bonifico_con(stripe)
        self._soggiorno_confermato(rif)
        in_viaggio, arriva = threading.Event(), threading.Event()

        def post_lento(url, body, headers):
            if body is not None:                      # il POST del bonifico, non le letture
                in_viaggio.set()
                arriva.wait(10)
            return stripe.post(url, body, headers)
        self.sis.connect = ProviderConnect("sk_test_x", fetch=post_lento, fetch_get=stripe.get)
        automatico = threading.Thread(target=self.r._trasferisci_all_host, args=(rif, netto))
        automatico.start()
        self.assertTrue(in_viaggio.wait(10), "premessa: il bonifico automatico e' in viaggio")
        esito = {}
        pulsante = threading.Thread(target=lambda: esito.update(r=self._lo_pago_io_a_mano(rif)))
        pulsante.start()
        pulsante.join(0.5)                            # senza lucchetto qui ha gia' risposto
        arriva.set()
        automatico.join(10)
        pulsante.join(10)
        self.assertFalse(automatico.is_alive() or pulsante.is_alive(), "un filo e' rimasto appeso")
        self.assertEqual(len(stripe.bonifici), 1, "premessa: Stripe ha eseguito il bonifico")
        codice, risposta = esito["r"]
        self.assertEqual(codice, 409, "il pulsante ha preso in carico un bonifico che Stripe stava "
                                      "gia' eseguendo: l'host viene pagato due volte (%r)"
                                      % (risposta,))
        self.assertEqual(risposta.get("errore"), "non_da_pagare")
        self.assertEqual(self.sis.payout.stato_di(rif), "in_transito")
        self.assertEqual(self._tipi(rif).count("payout_host"), 1)
        self.assertEqual(stripe.inattesi, [])

    def test_R3_un_bonifico_rifiutato_lo_ritenta_il_giro_orario(self):
        """Stripe rifiuta (saldo insufficiente), anche al primo giro orario; poi il saldo torna.
        Nessuno sblocco arriva: deve ripartire da solo al giro orario, una volta sola.
        `ricorda_chiavi=False`: Stripe ripete per 24 ore il rifiuto salvato sulla chiave, e qui
        si guarda il giro dopo. Le due direzioni: con la garanzia ancora aperta, o senza
        garanzia, il giro orario non paga niente."""
        stripe = _StripeDeiBonifici(self._rifiuto_di_stripe(), ricorda_chiavi=False,
                                    eseguito_prima=False)
        rif, netto = self._bonifico_con(stripe)
        self._soggiorno_confermato(rif)
        self.r._trasferisci_all_host(rif, netto)
        self.assertEqual(stripe.bonifici, [], "premessa: rifiutato")
        ritenta = getattr(self.r, "_ritenta_bonifici_fermi", None)
        self.assertIsNotNone(ritenta, "nessun giro orario ritenta i bonifici rifiutati: Stripe "
                                      "non lo fa da solo, e il payout resta 'maturato' finche' "
                                      "non capita uno sblocco")
        stripe._post_ricevuti, stripe.guasto = 0, self._rifiuto_di_stripe()
        ritenta()                                         # il saldo non e' ancora tornato
        self.assertEqual(stripe.bonifici, [], "premessa: rifiutato anche al giro orario")
        ritenta()                                         # il saldo e' tornato
        ritenta()
        self.assertEqual(len(stripe.bonifici), 1, "il giro orario non ha pagato, o due volte")
        self.assertEqual(self.sis.payout.stato_di(rif), "in_transito")
        self.assertEqual(self._tipi(rif).count("payout_host"), 1)
        self.assertEqual(self._tipi(rif).count("payout_manuale"), 1,
                         "il giornale scrive un promemoria a ogni tentativo rifiutato")

        stripe2 = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif2, _ = self._bonifico_con(stripe2)                # garanzia aperta
        ritenta()
        with mock.patch.object(self.sis.garanzia, "stato", return_value=None):
            ritenta()                                         # garanzia che non si trova
        self.assertEqual(stripe2.bonifici, [], "il giro orario paga soldi non ancora dell'host")
        self.assertEqual(self.sis.payout.stato_di(rif2), "maturato")
        self.assertEqual(stripe.inattesi + stripe2.inattesi, [])

    # ── i sopravvissuti del giro del 21/10 che nessuna guardia guardava, uno per uno ─────────
    def test_R1_un_riferimento_storto_non_entra(self):
        """Il riferimento finisce nel registro che legge il Guardiano: si controlla la FORMA, come
        `_admin_rimborsa_dovuto` (sopravviveva `and` -> `or`: una stringa qualunque passava)."""
        for storto in ("../payout", "a b", "", 123):
            with self.subTest(storto=storto):
                codice, risposta = self._lo_pago_io_a_mano(storto)
                self.assertEqual((codice, risposta.get("errore")), (422, "campi_non_validi"))

    def test_R1_una_garanzia_illeggibile_ferma_il_pulsante_e_lo_scrive_intero(self):
        """Non si sa se il soggiorno e' confermato: niente pagamento a mano (503), e la riga
        ERROR porta l'eccezione intera (sopravviveva `exc_info=True` -> `False`)."""
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, _ = self._bonifico_con(stripe)
        with mock.patch.object(self.sis.garanzia, "stato",
                               side_effect=RuntimeError("archivio della garanzia illeggibile")), \
                self.assertLogs("core_auto", level="ERROR") as cattura:
            codice, risposta = self._lo_pago_io_a_mano(rif)
        self.assertEqual((codice, risposta.get("errore")), (503, "garanzia_illeggibile"))
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato")
        righe = [r for r in cattura.records if "BONIFICO A MANO NON PRESO IN CARICO" in r.getMessage()]
        self.assertEqual(len(righe), 1, cattura.output)
        # il TIPO, non «non e' nullo»: `exc_info=False` scrive False, che non e' None
        self.assertIsInstance(righe[0].exc_info, tuple, "la riga ERROR non porta l'eccezione: il "
                                                        "perche' della garanzia illeggibile si perde")

    def test_R1_l_host_senza_Stripe_lo_dice_col_suo_importo(self):
        """Il registro dice QUANTO va pagato a mano e COME (prima il pulsante): sopravviveva
        `(pd.info(rif) or {})` -> `and`, cioe' «IMPORTO: None» nella riga PAYOUT_HOLD."""
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, netto = self._bonifico_con(stripe)
        self.sis.registro_host.imposta_stripe_account(self.hid, "")
        with self.assertLogs("core_auto", level="WARNING") as cattura:
            self.r._trasferisci_all_host(rif, netto)
        righe = [r.getMessage() for r in cattura.records
                 if "PAYOUT_HOLD_TRIGGERED" in r.getMessage()]
        self.assertEqual(len(righe), 1, cattura.output)
        # r2-bis (23/10/2026): in euro, non in centesimi («IMPORTO: 8700» si leggeva 8700 euro)
        self.assertIn("IMPORTO: %d.%02d EUR |" % (netto // 100, netto % 100), righe[0])
        self.assertIn("«Lo pago io a mano»", righe[0])
        self.assertEqual(stripe.bonifici, [])
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato")

    def _hold_scritto(self, motivo):
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, netto = self._bonifico_con(stripe)
        with self.assertLogs("core_auto", level="WARNING") as cattura:
            self.r._trasferisci_all_host(rif, netto)
        righe = [r.getMessage() for r in cattura.records
                 if "PAYOUT_HOLD_TRIGGERED" in r.getMessage() and motivo in r.getMessage()]
        self.assertEqual(len(righe), 1, cattura.output)
        self.assertEqual(stripe.bonifici, [], "premessa: il bonifico doveva restare fermo")
        return righe[0], netto

    def test_r2bis_la_verifica_revocata_scrive_l_importo_in_euro(self):
        """r2-bis: «PAYOUT_HOLD_TRIGGERED ... IMPORTO: 8700 | MOTIVO: VERIFICA_REVOCATA» si
        leggeva 8700 euro fermi. E' la riga che dice a una persona quanti soldi aspettano."""
        self.r._verifica_payout_bloccato = lambda hid: True
        riga, netto = self._hold_scritto("VERIFICA_REVOCATA")
        self.assertIn("IMPORTO: %d.%02d EUR |" % (netto // 100, netto % 100), riga)

    def test_r2bis_i_dati_fiscali_mancanti_scrivono_l_importo_in_euro(self):
        self.r._dac7_payout_bloccato = lambda hid: (True, ["iban"])
        riga, netto = self._hold_scritto("MANCANZA_DATI_FISCALI")
        self.assertIn("IMPORTO: %d.%02d EUR |" % (netto // 100, netto % 100), riga)

    def test_R3_un_bonifico_che_esplode_non_ferma_gli_altri(self):
        """Il giro orario passa i bonifici uno per uno: un errore su uno lo scrive per intero
        (sopravviveva `exc_info=True` -> `False`) e gli altri partono lo stesso."""
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, _ = self._bonifico_con(stripe)
        rif2, _ = self._bonifico_con(stripe)
        self._soggiorno_confermato(rif)
        self._soggiorno_confermato(rif2)
        vera, visti = self.r._garanzia_chiusa, []

        def la_prima_esplode(r):
            visti.append(r)
            if len(visti) == 1:
                raise RuntimeError("archivio della garanzia illeggibile")
            return vera(r)
        with mock.patch.object(self.r, "_garanzia_chiusa", side_effect=la_prima_esplode), \
                self.assertLogs("core_auto", level="WARNING") as cattura:
            self.r._ritenta_bonifici_fermi()
        self.assertEqual(sorted(visti), sorted([rif, rif2]), "il giro non ha visto i due bonifici")
        primo, altro = visti[0], visti[1]
        self.assertEqual(self.sis.payout.stato_di(altro), "in_transito",
                         "un bonifico che esplode ha fermato gli altri")
        self.assertEqual(self.sis.payout.stato_di(primo), "maturato")
        righe = [r for r in cattura.records if "BONIFICO FERMO NON RITENTATO" in r.getMessage()]
        self.assertEqual(len(righe), 1, cattura.output)
        self.assertIsInstance(righe[0].exc_info, tuple, "la riga non porta l'eccezione")
        self.assertEqual(len(stripe.bonifici), 1)


class TestIlGiroDeiBonificiFermiLasciaLaTraccia(unittest.TestCase):
    """R3 (21/10): il giro dei bonifici fermi e' il PRIMO passo di `_tick_garanzia`, una
    chiusura dentro `servi()`: si legge l'albero sintattico, come
    `test_blocco_carta.TestIlGiroOrarioLasciaLaTraccia`. Se esplode, il thread resta vivo e la
    riga ERROR porta l'eccezione intera (sopravviveva `exc_info=True` -> `False`)."""

    def test_il_giro_dei_bonifici_fermi_fallito_scrive_l_eccezione(self):
        import ast
        with open(fase83_server.__file__, encoding="utf-8") as f:
            albero = ast.parse(f.read())
        tick = [n for n in ast.walk(albero)
                if isinstance(n, ast.FunctionDef) and n.name == "_tick_garanzia"]
        self.assertEqual(len(tick), 1, "il tick della garanzia non si trova piu'")
        prove = [t for t in ast.walk(tick[0]) if isinstance(t, ast.Try)
                 and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                         and c.func.attr == "_ritenta_bonifici_fermi"
                         for s in t.body for c in ast.walk(s))]
        self.assertEqual(len(prove), 1, "il giro dei bonifici fermi non e' dentro il suo try")
        chiamate = [c for h in prove[0].handlers for c in ast.walk(h)
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                    and c.func.attr == "error"]
        self.assertEqual(len(chiamate), 1)
        exc = [k.value for k in chiamate[0].keywords if k.arg == "exc_info"]
        self.assertTrue(len(exc) == 1 and isinstance(exc[0], ast.Constant) and exc[0].value is True,
                        "la riga ERROR del giro dei bonifici fermi non porta l'eccezione")


class TestIlGiroOrarioOperaLaRitenuta(_BancoDellaRitenuta):
    """R3 (21/10): il giro orario chiama `_trasferisci_all_host` senza `penale`, quindi a
    interruttore acceso la ritenuta si opera come al primo tentativo. Sopravviveva il default
    `penale=False` -> `True` sulla firma: l'host avrebbe incassato anche la parte dovuta allo
    Stato. Il banco e' quello della ritenuta (importato): casa in Italia, col CIN."""

    def test_R3_il_giro_orario_opera_la_ritenuta(self):
        self._accendi()
        rif, _q = self._prenota_paga()
        pieno = self._maturato(rif)
        self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))
        self.assertEqual(self._righe(rif, "ritenuta"), [], "premessa")
        self.assertEqual(self.r._ritenta_bonifici_fermi(), 1)
        ritenute = self._righe(rif, "ritenuta")
        self.assertEqual(len(ritenute), 1, "il giro orario ha pagato l'host senza la ritenuta")
        self.assertEqual(self.connect.chiamate,
                         [("acct_TEST", pieno - ritenute[0]["importo_cents"], "EUR", rif)])


class TestIlPagamentoAManoInDollari(_BancoDellaRitenuta):
    """R1 (21/10): la risposta del pulsante porta la valuta del bonifico, che la pagina mostra
    accanto all'importo. Sopravviveva `riga.get("valuta") or "EUR"` -> `and`: con un annuncio in
    euro le due scritture danno lo stesso, in dollari no."""
    VALUTA = "USD"

    def test_R1_la_risposta_dice_la_valuta_del_bonifico(self):
        rif, _q = self._prenota_paga()
        self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))
        self.sis.registro_host.imposta_stripe_account(self.hid, "")      # niente Stripe: a mano
        s, out = self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif},
                        self._bunker())
        self.assertEqual(s, 200, out)
        self.assertEqual((out.get("valuta"), out.get("importo_cents")),
                         ("USD", self._maturato(rif)))
        self.assertEqual(self.connect.chiamate, [], "un bonifico a mano e' partito con Stripe")

    def test_r2_la_riga_del_bonifico_a_mano_scrive_dollari_e_non_centesimi(self):
        # r2 (23/10/2026): «IMPORTO: %d %s» stampava i centesimi accanto alla valuta.
        rif, _q = self._prenota_paga()
        self.assertTrue(self.sis.garanzia.conferma_ospite(rif).get("ok"))
        self.sis.registro_host.imposta_stripe_account(self.hid, "")
        minori = self._maturato(rif)
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, out = self.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": rif},
                            self._bunker())
        self.assertEqual(s, 200, out)
        riga = [r for r in reg.output if "BONIFICO A MANO PRESO IN CARICO" in r]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("IMPORTO: %d.%02d USD |" % (minori // 100, minori % 100), riga[0])


class TestF1LHostCheCancellaDecideSullaPrenotazioneDiAdesso(_BancoDeiSoldiDelServer):
    """Pacco 4, parte B, F1 (revisione differenziale del pacco 3, 29/10): `_host_cancella` legge
    la prenotazione FUORI da `_BONIFICI_LOCK`, e `_host_cancella_sotto_chiave` decide con quella
    lettura (pagata o no, la penale, il CAS) dopo l'attesa del lucchetto, che il pacco 3 tiene
    anche durante le chiamate a Stripe. Il pagamento dell'ospite (`conferma` nel webhook) allora
    non prendeva il lucchetto: se arrivava nel mezzo, la prenotazione diventava 'cancellata_host'
    come se l'ospite non avesse pagato. Niente riga di rimborso, niente penale, nessun ERROR:
    l'ospite perdeva quello che aveva pagato. Dal g3-v2 (2/12) il webhook lo prende; la
    rilettura sotto il lucchetto resta come seconda rete, e queste prove la sorvegliano facendo
    arrivare il pagamento nel punto della gara senza passare dal webhook (D19)."""

    def _da_pagare(self, slug):
        self.pubblica(slug)
        rif = self.prenota(slug, 10)["riferimento"]
        _deve((self.sis.pagamenti_pendenti.info(rif) or {}).get("stato") == "in_attesa",
              "PREMESSA: prenotata e non ancora pagata", self.sis.pagamenti_pendenti.info(rif))
        return rif

    def _soldi(self, rif):
        rimborsi = [int(m["importo_cents"]) for m in self.sis.finanza.movimenti(rif)
                    if m.get("tipo") == "rimborso"]
        return sum(int(m["importo_cents"]) for m in self.incassi(rif)), rimborsi

    def test_F1_l_ospite_paga_mentre_l_host_aspetta_il_lucchetto_e_riavra_tutto(self):
        rif = self._da_pagare("casa-f1a")
        pp = self.sis.pagamenti_pendenti
        vera, pagamento = pp.info, []

        def letta_poi_pagata(r):          # la lettura fuori dal lucchetto, poi l'ospite paga
            letto = vera(r)
            if r == rif and not pagamento:
                pagamento.append(None)
                pagamento[0] = self.paga(rif, "pi_f1a")
            return letto
        pp.info = letta_poi_pagata
        try:
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                          {"X-Host-Token": self.tok})
        finally:
            pp.info = vera
        _deve(pagamento and pagamento[0] and pagamento[0][0] == 200,
              "PREMESSA: il pagamento doveva passare mentre l'host aspettava", pagamento)
        pagato, rimborsi = self._soldi(rif)
        _deve(pagato > 0, "PREMESSA: l'incasso dell'ospite e' scritto", self.incassi(rif))
        self.assertEqual((200, "cancellata_host", [pagato], True),
                         (s, (pp.info(rif) or {}).get("stato"), rimborsi,
                          int((c or {}).get("penale_host_cents") or 0) > 0),
                         "L'HOST HA CANCELLATO UNA PRENOTAZIONE APPENA PAGATA COME SE NON LO FOSSE: "
                         "l'ospite ha pagato %d, rimborsi scritti %r, risposta %s %r"
                         % (pagato, rimborsi, s, c))

    def test_F1b_l_ospite_paga_proprio_prima_del_CAS_e_la_cancellazione_non_lo_ignora(self):
        # il pagamento arriva dopo ogni lettura, un attimo prima della marcatura: la cancellazione
        # o si ferma (la prenotazione resta pagata, l'host riprova) o rimborsa tutto; mai in mezzo
        rif = self._da_pagare("casa-f1b")
        pp = self.sis.pagamenti_pendenti
        vera, pagamento = pp.marca_cancellata_host, []

        def pagata_prima(*a, **k):
            if not pagamento:
                pagamento.append(None)
                pagamento[0] = self.paga(rif, "pi_f1b")
            return vera(*a, **k)
        pp.marca_cancellata_host = pagata_prima
        try:
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                          {"X-Host-Token": self.tok})
        finally:
            pp.marca_cancellata_host = vera
        _deve(pagamento and pagamento[0] and pagamento[0][0] == 200,
              "PREMESSA: il pagamento doveva passare prima della marcatura", pagamento)
        pagato, rimborsi = self._soldi(rif)
        _deve(pagato > 0, "PREMESSA: l'incasso dell'ospite e' scritto", self.incassi(rif))
        esito = (s, (pp.info(rif) or {}).get("stato"), rimborsi)
        self.assertIn(esito, [(409, "pagato", []), (200, "cancellata_host", [pagato])],
                      "LA CANCELLAZIONE DELL'HOST HA IGNORATO IL PAGAMENTO ARRIVATO PRIMA DELLA "
                      "MARCATURA: l'ospite ha pagato %d, esito %r, risposta %r" % (pagato, esito, c))
        if s == 409:     # ferma: l'host deve sapere che e' ancora attiva e che puo' riprovare
            self.assertEqual("prenotazione_cambiata", (c or {}).get("errore"),
                             "L'HOST LEGGE «GIA' CANCELLATA» SU UNA PRENOTAZIONE PAGATA E ATTIVA: %r"
                             % (c,))

    def test_F1c_la_prenotazione_chiusa_nel_mezzo_risponde_gia_cancellata(self):
        """Mutante del 30/10 su `(pp.info(ref) or {})` (job `caselle` della #284): il CAS dell'host
        perde perche' nel mezzo la prenotazione e' stata chiusa da un rimborso (`marca_da_rimborsare`).
        La risposta e' «gia_cancellata», non «riprova»: riprovare non serve a niente."""
        rif = self._da_pagare("casa-f1c")
        s, c = self.paga(rif, "pi_f1c")
        _deve(s == 200, "PREMESSA: l'ospite ha pagato", s, c)
        pp = self.sis.pagamenti_pendenti
        vera = pp.marca_cancellata_host

        def rimborsata_prima(*a, **k):
            _deve(pp.marca_da_rimborsare(rif) is True, "PREMESSA: il rimborso chiude la prenotazione")
            return vera(*a, **k)
        pp.marca_cancellata_host = rimborsata_prima
        try:
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif},
                          {"X-Host-Token": self.tok})
        finally:
            pp.marca_cancellata_host = vera
        self.assertEqual((409, "gia_cancellata", "rimborsato"),
                         (s, (c or {}).get("errore"), (pp.info(rif) or {}).get("stato")),
                         "L'HOST LEGGE «RIPROVA» SU UNA PRENOTAZIONE GIA' CHIUSA: %r" % (c,))


class TestR1IlGiroDeiBlocchiNonIncassaUnaPrenotazioneGiaChiusa(_OraVeraPerIlPreventivo,
                                                               _BancoDelBlocco):
    """Pacco 4, parte B, R1 (busta 54 di Claude sul pacco 3): `_incassa_blocchi` legge
    `blocchi_aperti()` una volta e, per ogni 'pagato' fuori dalla finestra, INCASSA senza rileggere
    lo stato e senza `_BONIFICI_LOCK` (le cancellazioni e il rimborso dell'admin lo tengono). Se nel
    mezzo l'ospite cancella e l'annullo non riesce, la prenotazione e' 'rimborsato' col rimborso
    dovuto segnato nel blocco, ma il giro incassa lo stesso: il blocco diventa 'incassato', il
    record esce da `blocchi_aperti` e la riga del rimborso non la scrive nessuno. Nessun ERROR."""

    def _flessibile_bloccata(self, slug, ci, co, n):
        # flessibile e arrivo lontano: dopo le 48 ore all'ospite torna tutto, quindi il blocco si
        # ANNULLA (niente da trattenere) invece di incassarsi
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": slug, "titolo": "F",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "politica_cancellazione": "flessibile"},
               _HK_BLOCCO)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": slug,
               "da": _vero("2027-04-01"), "a": _vero("2027-05-31"), "unita_totali": 1,
               "prezzo_netto_cents": 10000}, _HK_BLOCCO)
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": slug,
                      "check_in": _vero(ci), "check_out": _vero(co), "party": 2})
        _, bk = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                       "email": "o@x.it"})
        rif, vt = bk["riferimento"], bk.get("voucher_token", "")
        _s, _c, pi = self.paga_bloccato(rif, int(q["totale_cents"]), n=n)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: confermata col blocco")
        return rif, vt, pi

    def test_R1_l_ospite_cancella_dopo_la_fotografia_e_il_giro_non_incassa_senza_rimborso(self):
        rif, vt, pi = self._flessibile_bloccata("casa-r1", "2027-05-10", "2027-05-12", 11)
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        pp = self.sis.pagamenti_pendenti
        vera, cancellata = pp.blocchi_aperti, []

        def fotografia_poi_cancella(*a, **k):
            foto = vera(*a, **k)
            if not cancellata:          # l'ospite cancella dopo la fotografia, l'annullo non riesce
                self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
                self.stripe.pagamenti.pop(pi)             # e nemmeno la rilettura risponde
                with mock.patch("time.time", return_value=dopo):
                    cancellata.append(self.g("POST", "/api/concierge/cancella",
                                             {"voucher_token": vt}))
                self.stripe.esito_annullo = None
                self.stripe.pagamenti[pi] = "requires_capture"     # il blocco e' ancora vivo
            return foto
        pp.blocchi_aperti = fotografia_poi_cancella
        try:
            self.r._incassa_blocchi(ora_ts=int(dopo) + 3600)
        finally:
            pp.blocchi_aperti = vera
        self.assertEqual(200, cancellata[0][0], "PREMESSA: l'ospite doveva cancellare %r" % (cancellata,))
        dovuto = self.corpo(rif).get("blocco_rimborso_dovuto_cents")
        self.assertEqual(("rimborsato", True, True),
                         (self.stato(rif), isinstance(dovuto, int) and dovuto > 0,
                          pi in [p for p, _k in self.stripe.annulli]),
                         "PREMESSA: cancellata, rimborso dovuto segnato, annullo tentato: %r"
                         % (self.corpo(rif),))
        rimborsi = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        incassato = self.stripe.pagamenti.get(pi) == "succeeded"
        self.assertEqual([dovuto] if incassato else [], rimborsi,
                         "IL GIRO HA INCASSATO UNA PRENOTAZIONE GIA' CANCELLATA E NESSUNO RESTITUISCE: "
                         "su Stripe %r, dovuti all'ospite %r, righe di rimborso %r"
                         % (self.stripe.pagamenti.get(pi), dovuto, rimborsi))

    def test_R1b_se_la_prenotazione_non_si_rilegge_il_giro_non_incassa_alla_cieca(self):
        # D19: la rilettura fallisce (fase162 `info` torna None anche su un errore): non si sa se e'
        # ancora 'pagato', quindi niente incasso; lo rifa' il giro dopo
        rif, _vt, pi = self._flessibile_bloccata("casa-r1b", "2027-05-14", "2027-05-16", 12)
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        pp = self.sis.pagamenti_pendenti
        vera = pp.info
        pp.info = lambda *a, **k: None
        try:
            self.r._incassa_blocchi(ora_ts=int(dopo) + 3600)
        finally:
            pp.info = vera
        self.assertEqual(([], "requires_capture"),
                         ([p for p, _k in self.stripe.incassi], self.stripe.pagamenti.get(pi)),
                         "IL GIRO HA INCASSATO SENZA SAPERE SE LA PRENOTAZIONE E' ANCORA PAGATA")
        self.assertEqual("pagato", self.stato(rif))

    def test_R1c_se_la_rilettura_esplode_il_giro_non_incassa_e_va_avanti(self):
        # D19: l'archivio dei pendenti solleva sulla rilettura (fase162 `info` non isola): niente
        # incasso alla cieca, e il giro non esce a meta' (come la R4)
        rif, _vt, pi = self._flessibile_bloccata("casa-r1c", "2027-05-18", "2027-05-20", 13)
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        pp = self.sis.pagamenti_pendenti
        vera = pp.info

        def esplode(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        pp.info = esplode
        try:
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                try:
                    self.r._incassa_blocchi(ora_ts=int(dopo) + 3600)
                except Exception as e:
                    self.fail("LA RILETTURA ESPLOSA HA FERMATO IL GIRO DEI BLOCCHI: %r" % (e,))
        finally:
            pp.info = vera
        self.assertEqual(([], "requires_capture"),
                         ([p for p, _k in self.stripe.incassi], self.stripe.pagamenti.get(pi)),
                         "IL GIRO HA INCASSATO CON LA RILETTURA ESPLOSA")
        # mutante del 30/10 (job `caselle` della #284): il WARNING porta la traccia dell'errore
        self.assertTrue([r for r in reg.records if "non riletta" in r.getMessage()
                         and r.exc_info and r.exc_info[0] is sqlite3.OperationalError],
                        "LA RILETTURA ESPLOSA NON LASCIA LA TRACCIA DELL'ERRORE: %r"
                        % ([r.getMessage() for r in reg.records],))


class TestR2LaRigaDelRimborsoScrittaDalGiroSiVerifica(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """Pacco 4, parte B, R2 (busta 54 di Claude): l'ospite ha cancellato, l'annullo non e'
    riuscito e su Stripe i soldi risultano INCASSATI. Il giro dei blocchi scrive la riga del
    rimborso dovuto (`_giornale`), ma non guarda se e' atterrata: `_giornale` degrada i guasti a
    WARNING e il record e' gia' fuori da `blocchi_aperti`, quindi nessun giro la riscrive. La
    cancellazione dell'ospite invece verifica e grida «RIMBORSO DOVUTO NON REGISTRATO NEI CONTI»."""

    def _cancellata_e_incassata_dopo(self, ci, co, n):
        rif, vt, tot = self.prenota(ci, co)
        _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)                       # nemmeno la rilettura risponde
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(s, 200, "%r" % (c,))
        dovuto = self.corpo(rif).get("blocco_rimborso_dovuto_cents")
        self.assertTrue(isinstance(dovuto, int) and dovuto > 0,
                        "PREMESSA: il rimborso dovuto e' segnato nel blocco %r" % (self.corpo(rif),))
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"             # su Stripe risulta incassato
        return rif, dovuto

    def _giro(self):
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            self.r._incassa_blocchi(ora_ts=int(time.time()) + 3600)
        return [r.getMessage() for r in reg.records if r.levelname == "ERROR"]

    def test_R2_la_riga_del_giro_che_non_atterra_si_grida(self):
        rif, dovuto = self._cancellata_e_incassata_dopo("2027-04-14", "2027-04-16", 21)
        self.sis.finanza.movimento = lambda **k: None       # il giornale «accetta» e non scrive
        errori = self._giro()
        self.assertEqual([], self.movimenti(rif, "rimborso"), "PREMESSA: la riga non e' atterrata")
        self.assertTrue([e for e in errori if "RIMBORSO DOVUTO NON REGISTRATO" in e and rif[:8] in e],
                        "BLOCCO INCASSATO, %d DOVUTI ALL'OSPITE E NESSUNA RIGA: il giro non lo dice "
                        "e non la riscrivera' (errori %r)" % (dovuto, errori))

    def test_R2_gemella_con_la_riga_atterrata_tace(self):
        # ferrea 10: col giornale sano la riga c'e' e quell'allarme non si sente
        rif, dovuto = self._cancellata_e_incassata_dopo("2027-04-18", "2027-04-20", 22)
        errori = self._giro()
        self.assertEqual([dovuto], [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")])
        self.assertEqual([], [e for e in errori if "NON REGISTRATO" in e],
                         "FALSO ALLARME: la riga del rimborso c'e' %r" % (errori,))

    def test_R2c_se_la_verifica_non_si_legge_si_grida_lo_stesso(self):
        # D19: la rilettura del giornale esplode subito dopo la scrittura. Non si sa se la riga
        # c'e': si grida come la cancellazione dell'ospite, non si da' per scritta
        rif, dovuto = self._cancellata_e_incassata_dopo("2027-04-22", "2027-04-24", 23)
        vero_g, vera_m, scritta = self.r._giornale, self.sis.finanza.movimenti, []

        def giornale(*a, **k):
            esito = vero_g(*a, **k)
            if k.get("tipo") == "rimborso":
                scritta.append(True)
            return esito

        def movimenti(*a, **k):
            if scritta:
                raise sqlite3.OperationalError("database is locked")
            return vera_m(*a, **k)
        self.r._giornale, self.sis.finanza.movimenti = giornale, movimenti
        try:
            errori = self._giro()
        finally:
            self.sis.finanza.movimenti = vera_m
        self.assertEqual([dovuto], [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")],
                         "PREMESSA: la riga e' atterrata, e' la verifica che non si legge")
        self.assertTrue([e for e in errori if "RIMBORSO DOVUTO NON REGISTRATO" in e and rif[:8] in e],
                        "LA VERIFICA DELLA RIGA E' ESPLOSA E IL GIRO TACE: %r" % (errori,))

    def test_R2d_la_riga_che_manca_fra_le_altre_si_grida_nella_sua_valuta(self):
        """Mutanti del 30/10 su `m.get("tipo") == "rimborso"` e su `dj.get("valuta") or "EUR"` (job
        `caselle` della #284). Nel giornale ci sono le ALTRE righe della prenotazione (qui una scritta
        apposta, D19) e manca solo quella del rimborso; e la prenotazione e' in dollari. L'ERROR c'e',
        e dice l'importo nella valuta della prenotazione."""
        rif, dovuto = self._cancellata_e_incassata_dopo("2027-04-26", "2027-04-28", 24)
        corpo = self.corpo(rif)
        corpo["valuta"] = "USD"
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif))
        con.close()
        fc = self.sis.finanza
        _deve(fc.movimento(tipo="incasso", riferimento=rif, soggetto="ospite:" + rif,
                           importo_cents=dovuto, valuta="USD", causale="un'altra riga (prova R2d)",
                           evento_id="prova-r2d:" + rif),
              "PREMESSA: nel giornale c'e' un'altra riga della prenotazione")
        vero = fc.movimento
        fc.movimento = lambda **k: None if k.get("tipo") == "rimborso" else vero(**k)
        try:
            errori = self._giro()
        finally:
            fc.movimento = vero
        self.assertEqual([], self.movimenti(rif, "rimborso"), "PREMESSA: la riga non e' atterrata")
        _deve([m for m in fc.movimenti(rif) if m.get("tipo") != "rimborso"],
              "PREMESSA: le altre righe ci sono", fc.movimenti(rif))
        self.assertTrue([e for e in errori if "RIMBORSO DOVUTO NON REGISTRATO" in e and rif[:8] in e
                         and "USD" in e],
                        "LA RIGA DEL RIMBORSO MANCA FRA LE ALTRE E NESSUNO LO DICE (o non nella sua "
                        "valuta): %r" % (errori,))


class TestR3LaCancellazioneDellHostColBloccoIncassatoDopo(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """Pacco 4, parte B, R3 (busta 54 di Claude): l'host cancella, l'annullo del blocco non riesce,
    e poi il giro trova su Stripe i soldi INCASSATI. Per 'cancellata_host' il giro non scrive la
    riga del rimborso e non grida: la lascia alla ripresa dello sweeper, che pero' guarda solo le
    50 cancellazioni dell'host piu' recenti (`cancellate_host(limit=50)`). Se nel frattempo ne sono
    arrivate altre 50, quella ospite resta senza la riga, in silenzio."""

    def test_R3_il_giro_che_trova_incassata_una_cancellata_host_scrive_il_rimborso(self):
        from fase83_server import sweep_hold_una_passata
        pp = self.sis.pagamenti_pendenti
        rif, _vt, tot = self.prenota("2027-04-10", "2027-04-12")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=31)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)                       # nemmeno la rilettura risponde
        ora = int(time.time())
        with mock.patch.object(pp, "_now", return_value=ora - 7200):
            s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif, "host_id": "demo"},
                          _HK_BLOCCO)
        self.assertEqual(200, s, "%r" % (c,))
        dovuto = int(c.get("rimborso_cliente_cents", 0))
        self.assertGreater(dovuto, 0, "PREMESSA: l'host cancella, all'ospite spetta tutto: %r" % (c,))
        self.assertEqual([], self.movimenti(rif, "rimborso"), "PREMESSA: annullo non riuscito")
        for i in range(51):                                 # poi altre 51 cancellazioni dell'host
            self.assertTrue(pp.registra("R3ALTRA%02d" % i, alloggio_id="casa",
                                        check_in=_vero("2027-05-01"), check_out=_vero("2027-05-02"),
                                        host_id="demo"))
            self.assertTrue(pp.marca_cancellata_host("R3ALTRA%02d" % i, 0))
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"             # su Stripe risulta incassato
        self.r._incassa_blocchi(ora_ts=ora + 3600)
        sweep_hold_una_passata(self.sis, self.r)
        righe = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        self.assertEqual([dovuto], righe,
                         "L'HOST HA CANCELLATO, STRIPE HA INCASSATO E NESSUNO RESTITUISCE: dovuti %d, "
                         "righe %r (blocco %r)" % (dovuto, righe, self.corpo(rif)))

    def test_R3b_se_la_ripresa_esplode_nel_giro_lo_dice(self):
        # D19: la ripresa chiamata dal giro esplode (archivio giu'): un ERROR col riferimento, e il
        # giro va avanti
        rif, _vt, tot = self.prenota("2027-04-14", "2027-04-16")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=32)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif, "host_id": "demo"},
                      _HK_BLOCCO)
        self.assertEqual(200, s, "%r" % (c,))
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"

        def esplode(*a, **k):
            raise RuntimeError("archivio bloccato")
        with mock.patch.object(fase83_server, "_riprendi_cancellazione_host", esplode), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            conta = self.r._incassa_blocchi(ora_ts=int(time.time()) + 3600)
        errori = [r.getMessage() for r in reg.records if r.levelname == "ERROR"]
        self.assertTrue([e for e in errori if "ripresa_fallita" in e and rif[:8] in e],
                        "LA RIPRESA E' ESPLOSA NEL GIRO E NESSUNO LO DICE: %r" % (errori,))
        self.assertEqual(1, conta["incassati"] + conta["annullati"], "il giro si e' fermato: %r" % (conta,))
        # mutante del 30/10 (job `caselle` della #284): l'ERROR porta la traccia dell'errore
        self.assertTrue([r for r in reg.records if r.levelname == "ERROR"
                         and "ripresa_fallita" in r.getMessage()
                         and r.exc_info and r.exc_info[0] is RuntimeError],
                        "LA RIPRESA ESPLOSA NON LASCIA LA TRACCIA DELL'ERRORE: %r" % (errori,))

    def test_R3c_la_ripresa_dell_host_NON_parte_per_una_cancellazione_dell_ospite(self):
        """Mutante del 30/10 su `esito == "incassato" and stato == "cancellata_host"` (job `caselle`
        della #284): un blocco incassato dopo una cancellazione dell'OSPITE ('rimborsato') ha la sua
        strada (la riga del rimborso dovuto, voce 143); la ripresa della cancellazione dell'HOST non
        deve partire."""
        rif, vt, tot = self.prenota("2027-05-14", "2027-05-16")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=33)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual(200, s, "%r" % (c,))
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi] = "succeeded"
        chiamate = []
        with mock.patch.object(fase83_server, "_riprendi_cancellazione_host",
                               lambda *a, **k: chiamate.append(a)):
            conta = self.r._incassa_blocchi(ora_ts=int(time.time()) + 3600)
        _deve(conta.get("incassati") == 1, "PREMESSA: il giro trova il blocco incassato", conta)
        self.assertEqual([], chiamate,
                         "LA RIPRESA DELLA CANCELLAZIONE DELL'HOST E' PARTITA SU UNA CANCELLAZIONE "
                         "DELL'OSPITE")


class TestR4UnaLetturaDelGiornaleCheEsplodeNonFermaIlGiro(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """Pacco 4, parte B, R4 (busta 54 di Claude): nel giro dei blocchi, per una cancellazione
    dell'ospite incassata dopo e senza l'importo dovuto scritto, `fc.movimenti(rif)` si legge fuori
    da ogni try. Se esplode, esce dal giro: gli altri blocchi di quel giro non si incassano ne' si
    annullano, e al giro dopo si ferma di nuovo nello stesso punto."""

    def test_R4_il_giornale_che_esplode_su_una_non_ferma_le_altre_e_si_grida(self):
        rif_a, vt_a, tot_a = self.prenota("2027-04-26", "2027-04-28")
        _s, _c, pi_a = self.paga_bloccato(rif_a, tot_a, n=41)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi_a)
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt_a})
        self.assertEqual(s, 200, "%r" % (c,))
        corpo = self.corpo(rif_a)                          # D19: l'importo dovuto non e' scritto
        corpo.pop("blocco_rimborso_dovuto_cents", None)
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(corpo), rif_a))
        con.close()
        self.stripe.esito_annullo = None
        self.stripe.pagamenti[pi_a] = "succeeded"           # su Stripe risulta incassato
        rif_b, _vt_b, tot_b = self.prenota("2027-05-02", "2027-05-04")
        _s, _c, pi_b = self.paga_bloccato(rif_b, tot_b, n=42)
        self.assertEqual("pagato", self.stato(rif_b), "PREMESSA: l'altra e' confermata col blocco")
        vera = self.sis.finanza.movimenti

        def movimenti(rif, *a, **k):
            if rif == rif_a:
                raise sqlite3.OperationalError("database is locked")
            return vera(rif, *a, **k)
        self.sis.finanza.movimenti = movimenti
        try:
            with self.assertLogs("core_auto.server", level="INFO") as reg:
                try:
                    self.r._incassa_blocchi(ora_ts=int(time.time()) + fase83_server.SECONDI_RIPENSAMENTO
                                            + 3600)
                except Exception as e:
                    self.fail("UNA LETTURA DEL GIORNALE HA FERMATO TUTTO IL GIRO DEI BLOCCHI: %r" % (e,))
        finally:
            self.sis.finanza.movimenti = vera
        errori = [r.getMessage() for r in reg.records if r.levelname == "ERROR"]
        self.assertTrue([e for e in errori if rif_a[:8] in e and "RIMBORSO DOVUTO" in e],
                        "BLOCCO INCASSATO SU UNA CANCELLATA, RIGHE ILLEGGIBILI, E NESSUNO LO DICE: %r"
                        % (errori,))
        self.assertEqual("succeeded", self.stripe.pagamenti.get(pi_b),
                         "L'ALTRO BLOCCO NON E' STATO INCASSATO: il giro si e' fermato prima")

    def test_R4b_un_dovuto_zero_che_non_e_un_intero_si_grida(self):
        """Mutante del 30/10 su `not (type(dovuto) is int and dovuto == 0)` (F5, job `caselle` della
        #284): solo lo ZERO INTERO scritto dalla cancellazione vuol dire «niente da dare». Un dovuto
        rovinato (0.0, False: il dato assurdo, modo 10) non e' un importo noto, e il giro grida
        «importo_dovuto_sconosciuto» invece di tacere."""
        for (ci, co, n), guasto in ((("2027-05-06", "2027-05-08", 43), 0.0),
                                    (("2027-05-10", "2027-05-12", 44), False)):
            rif, vt, tot = self.prenota(ci, co)
            _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
            self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
            self.stripe.pagamenti.pop(pi)
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
            self.assertEqual(s, 200, "%r" % (c,))
            corpo = self.corpo(rif)
            corpo["blocco_rimborso_dovuto_cents"] = guasto        # D19: il dato rovinato
            con = sqlite3.connect(self.dir + "/p.db")
            with con:
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (json.dumps(corpo), rif))
            con.close()
            self.stripe.esito_annullo = None
            self.stripe.pagamenti[pi] = "succeeded"               # su Stripe risulta incassato
            with self.assertLogs("core_auto.server", level="INFO") as reg:
                self.r._incassa_blocchi(ora_ts=int(time.time()) + fase83_server.SECONDI_RIPENSAMENTO
                                        + 3600)
            errori = [r.getMessage() for r in reg.records if r.levelname == "ERROR"]
            self.assertTrue([e for e in errori if "importo_dovuto_sconosciuto" in e and rif[:8] in e],
                            "UN DOVUTO ROVINATO (%r) E' PASSATO PER «NIENTE DA DARE»: %r"
                            % (guasto, errori))


class TestF4LaPenaleIncassataPoiUnErroreLaRigaNasceSubito(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """Pacco 4, parte B, F4 (revisione differenziale del pacco 3): l'ospite cancella dopo le 48 ore,
    la penale si incassa (il blocco e' scritto 'incassato'), poi un passo dopo esplode e Stripe non
    si rilegge. Il ramo dell'errore guarda la FOTOGRAFIA della prenotazione, presa prima
    dell'incasso: dice 'aperto', quindi niente riga e l'importo dovuto segnato nel blocco. Ma il
    blocco e' gia' 'incassato': il giro non lo rivede e la riga non la scrive nessuno. E l'ERROR
    promette «il giro orario ANNULLERA' il blocco», che non succede."""

    def test_F4_la_penale_incassata_e_poi_un_errore_la_riga_del_rimborso_c_e(self):
        rif, vt, tot = self.prenota("2027-04-10", "2027-04-12")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=51)
        self.assertEqual(self.stato(rif), "pagato", "PREMESSA: confermata col blocco")
        vero = self.r._riasserisci_incasso

        def esplode(*a, **k):          # l'incasso e' riuscito e scritto, poi un passo esplode
            self.stripe.pagamenti.pop(pi, None)          # e Stripe non si rilegge
            raise RuntimeError("archivio dei conti bloccato")
        self.r._riasserisci_incasso = esplode
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        try:
            with mock.patch("time.time", return_value=dopo):
                s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            self.r._riasserisci_incasso = vero
        self.assertEqual(s, 200, "%r" % (c,))
        self.assertTrue(self.corpo(rif).get("blocco_incassato_ts"),
                        "PREMESSA: l'incasso della penale e' scritto %r" % (self.corpo(rif),))
        dovuto = int(c.get("rimborso_cents", 0))
        self.assertGreater(dovuto, 0, "PREMESSA: la tassa torna all'ospite: %r" % (c,))
        self.stripe.pagamenti[pi] = "succeeded"           # Stripe torna a rispondere
        self.r._incassa_blocchi(ora_ts=int(dopo) + 3600)
        righe = [int(m["importo_cents"]) for m in self.movimenti(rif, "rimborso")]
        self.assertEqual([dovuto], righe,
                         "PENALE INCASSATA, %d DOVUTI ALL'OSPITE E NESSUNA RIGA (blocco %r)"
                         % (dovuto, self.corpo(rif)))

    def test_F4b_se_anche_la_rilettura_esplode_la_cancellazione_arriva_in_fondo(self):
        # D19: dopo l'incasso esplodono il passo e anche la rilettura del blocco. Le date sono gia'
        # liberate e la penale incassata: la cancellazione non muore a meta' (500 con la prenotazione
        # ancora 'pagato'), si torna alla fotografia
        rif, vt, tot = self.prenota("2027-04-14", "2027-04-16")
        _s, _c, pi = self.paga_bloccato(rif, tot, n=52)
        pp = self.sis.pagamenti_pendenti
        vero_r, vera_info, esploso = self.r._riasserisci_incasso, pp.info, []

        def esplode(*a, **k):
            self.stripe.pagamenti.pop(pi, None)
            esploso.append(True)
            raise RuntimeError("archivio dei conti bloccato")

        def info(*a, **k):
            if esploso:
                raise sqlite3.OperationalError("database is locked")
            return vera_info(*a, **k)
        self.r._riasserisci_incasso, pp.info = esplode, info
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        try:
            with mock.patch("time.time", return_value=dopo):
                s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            self.r._riasserisci_incasso, pp.info = vero_r, vera_info
        self.assertEqual(esploso, [True], "PREMESSA: l'incasso e il passo dopo sono avvenuti")
        self.assertEqual((200, "rimborsato"), (s, self.stato(rif)),
                         "LA CANCELLAZIONE E' MORTA A META' SULLA RILETTURA: %s %r" % (s, c))

    def _errore_della_chiusura(self, ci, co, n, prepara):
        # l'ERROR del ramo dell'errore di `_chiudi_blocco`, dopo le 48 ore (con la penale si incassa)
        rif, vt, tot = self.prenota(ci, co)
        _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
        prepara(pi)
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        try:
            with mock.patch("time.time", return_value=dopo), \
                    self.assertLogs("core_auto.server", level="ERROR") as reg:
                s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            for nome in ("_riasserisci_incasso", "_incassa_blocco"):
                self.r.__dict__.pop(nome, None)
        self.assertEqual(s, 200, "%r" % (c,))
        righe = [r.getMessage() for r in reg.records
                 if "chiusura del blocco sulla carta esplosa" in r.getMessage()]
        self.assertEqual(1, len(righe), "PREMESSA: un ERROR della chiusura %r" % (righe,))
        # mutante del 30/10 (job `caselle` della #284): l'ERROR porta la traccia dell'errore
        self.assertTrue([r for r in reg.records
                         if "chiusura del blocco sulla carta esplosa" in r.getMessage()
                         and r.exc_info and r.exc_info[0] is RuntimeError],
                        "L'ERROR DELLA CHIUSURA NON PORTA LA TRACCIA DELL'ERRORE: %r" % (righe,))
        return rif, righe[0]

    def test_F4c_l_errore_della_chiusura_dice_cosa_e_successo_davvero(self):
        # Claude 29/10 (a): dopo la riparazione F4 la frase «il giro orario ANNULLERA' il blocco: una
        # penale, se c'era, non entra» non e' piu' sempre vera (ferrea 10, «testi che mentono»)
        def incassata_poi_esplode(pi):
            def esplode(*a, **k):
                self.stripe.pagamenti.pop(pi, None)
                raise RuntimeError("archivio dei conti bloccato")
            self.r._riasserisci_incasso = esplode
        rif, msg = self._errore_della_chiusura("2027-04-18", "2027-04-20", 53, incassata_poi_esplode)
        self.assertTrue(self.corpo(rif).get("blocco_incassato_ts"), "PREMESSA: incasso scritto")
        self.assertTrue("ANNULLERA'" not in msg and "INCASSATI" in msg,
                        "L'ERROR PROMETTE L'ANNULLO DI UN BLOCCO GIA' INCASSATO (la riga del "
                        "rimborso nasce adesso): %r" % (msg,))

        def esplode_prima(pi):         # gemella: niente incassato, Stripe muto: il giro annullera'
            def esplode(*a, **k):
                raise RuntimeError("rete caduta prima dell'incasso")
            self.r._incassa_blocco = esplode
            self.stripe.pagamenti.pop(pi, None)
        rif2, msg2 = self._errore_della_chiusura("2027-04-22", "2027-04-24", 54, esplode_prima)
        self.assertTrue("INCASSATI" not in msg2 and "annull" in msg2.lower(),
                        "L'ERROR NON DICE CHE IL BLOCCO SI ANNULLA (soldi non entrati): %r" % (msg2,))


class TestF5NienteDaRestituireNonEUnImportoSconosciuto(_OraVeraPerIlPreventivo, _BancoDelBlocco):
    """Pacco 4, parte B, F5 (revisione differenziale del pacco 3): l'ospite cancella e non gli
    spetta niente (non rimborsabile, dopo le 48 ore, senza tassa). L'incasso della penale non
    riesce al momento, e Stripe poi lo da' per fatto: il giro trova il blocco INCASSATO e, senza un
    importo dovuto scritto, grida «importo_dovuto_sconosciuto». E' un falso allarme (ferrea 10):
    l'importo e' noto, ed e' zero."""

    def test_F5_all_ospite_non_spetta_niente_e_il_giro_tace(self):
        self.g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa-f5", "titolo": "C0",
               "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
               "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
               "servizi": [], "immagini": [], "politica_cancellazione": "non_rimborsabile"},
               _HK_BLOCCO)
        self.g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa-f5",
               "da": _vero("2027-04-01"), "a": _vero("2027-05-31"), "unita_totali": 1,
               "prezzo_netto_cents": 10000}, _HK_BLOCCO)
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa-f5",
                      "check_in": _vero("2027-05-10"), "check_out": _vero("2027-05-12"),
                      "party": 2})
        self.assertEqual(q.get("tassa_soggiorno_cents"), 0, "PREMESSA: senza tassa: %r" % (q,))
        _, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"],
                                                      "email": "o@x.it"})
        rif, vt = b["riferimento"], b.get("voucher_token", "")
        _s, _c, pi = self.paga_bloccato(rif, int(q["totale_cents"]), n=61)
        self.stripe.esito_incasso = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)                       # e la rilettura non risponde
        dopo = time.time() + fase83_server.SECONDI_RIPENSAMENTO + 3600
        with mock.patch("time.time", return_value=dopo):
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        self.assertEqual((s, c.get("rimborso_cents")), (200, 0), "PREMESSA: niente rimborso: %r" % (c,))
        self.stripe.esito_incasso = None
        self.stripe.pagamenti[pi] = "succeeded"             # l'incasso era riuscito davvero
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            self.r._incassa_blocchi(ora_ts=int(dopo) + 3600)
        self.assertTrue(self.corpo(rif).get("blocco_incassato_ts"),
                        "PREMESSA: il giro vede il blocco incassato %r" % (self.corpo(rif),))
        errori = [r.getMessage() for r in reg.records if r.levelname == "ERROR"]
        self.assertEqual(([], []),
                         ([e for e in errori if "importo_dovuto_sconosciuto" in e],
                          self.movimenti(rif, "rimborso")),
                         "FALSO ALLARME: all'ospite non spetta niente e il giro grida l'importo "
                         "sconosciuto (o scrive una riga)")


class TestF7LImportoDovutoNonSegnatoNonRompeLaCancellazione(_OraVeraPerIlPreventivo,
                                                             _BancoDelBlocco):
    """Pacco 4, parte B, F7 (revisione differenziale del pacco 3): dopo il CAS 'rimborsato', con
    l'annullo del blocco non riuscito, la cancellazione dell'ospite segna nel blocco l'importo
    dovuto (`segna_blocco`) fuori da ogni try. fase162 apre l'archivio fuori dal suo try, quindi
    puo' SOLLEVARE: 500 a cancellazione fatta (e la coda, email e credito, saltata). E quando
    torna False (scrittura isolata) nessuno lo dice: se poi i soldi risultano incassati, il giro
    non sa quanto restituire."""

    def _cancella_con_annullo_fallito(self, ci, co, n, segna_finto):
        rif, vt, tot = self.prenota(ci, co)
        _s, _c, pi = self.paga_bloccato(rif, tot, n=n)
        self.stripe.esito_annullo = {"ok": False, "id": "", "motivo": "URLError: rete"}
        self.stripe.pagamenti.pop(pi)
        pp = self.sis.pagamenti_pendenti
        vero = pp.segna_blocco

        def segna(rif_, **campi):
            if "blocco_rimborso_dovuto_cents" in campi:
                return segna_finto()
            return vero(rif_, **campi)
        pp.segna_blocco = segna
        try:
            with self.assertLogs("core_auto.server", level="INFO") as reg:
                s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt})
        finally:
            pp.segna_blocco = vero
        return rif, s, c, [r.getMessage() for r in reg.records if r.levelname == "ERROR"]

    def test_F7_segna_blocco_che_solleva_non_da_500_a_cancellazione_fatta_e_si_grida(self):
        def esplode():
            raise sqlite3.OperationalError("unable to open database file")
        rif, s, c, errori = self._cancella_con_annullo_fallito("2027-04-10", "2027-04-12", 71,
                                                              esplode)
        self.assertEqual((200, "rimborsato"), (s, self.stato(rif)),
                         "LA CANCELLAZIONE E' FATTA E LA RISPOSTA E' UN ERRORE: %s %r" % (s, c))
        self.assertTrue([e for e in errori if "importo_dovuto_non_segnato" in e and rif[:8] in e],
                        "L'IMPORTO DOVUTO NON E' SEGNATO E NESSUNO LO DICE: %r" % (errori,))

    def test_F7b_segna_blocco_che_torna_False_si_grida(self):
        rif, s, c, errori = self._cancella_con_annullo_fallito("2027-04-14", "2027-04-16", 72,
                                                              lambda: False)
        self.assertEqual((200, "rimborsato"), (s, self.stato(rif)), "PREMESSA: %s %r" % (s, c))
        self.assertTrue([e for e in errori if "importo_dovuto_non_segnato" in e and rif[:8] in e],
                        "L'IMPORTO DOVUTO NON E' SEGNATO E NESSUNO LO DICE: %r" % (errori,))

    def test_F7_gemella_segnato_tace(self):
        # ferrea 10: con la scrittura riuscita l'allarme non si sente
        rif, s, c, errori = self._cancella_con_annullo_fallito(
            "2027-04-18", "2027-04-20", 73,
            lambda: True)
        self.assertEqual([], [e for e in errori if "importo_dovuto_non_segnato" in e], errori)


class _ConnectDelloStato:
    """Connect finto al bordo per lo STATO del conto. Ricorda se qualcuno ha provato a CREARE
    un conto (una domanda di stato non deve crearne) e risponde come `stato_account`:
    `dettagli_inviati` c'e' solo quando Stripe ha risposto davvero (fase101 :239)."""

    def __init__(self, risposta):
        self.risposta = risposta
        self.creati = []

    def crea_account(self, email=""):
        self.creati.append(email)
        return "acct_nuovo"

    def link_onboarding(self, acct, ritorno, refresh_url=""):
        return "https://connect.stripe.test/onboarding"

    def stato_account(self, acct):
        if isinstance(self.risposta, Exception):
            raise self.risposta
        return dict(self.risposta)


class TestIlPannelloSaSeStripeETelegramSonoGiaCollegati(_BancoDeiSoldiDelServer):
    """Giro dell'host vero, 30/10. Il fondatore: «ogni volta che apro la pagina host, stripe e'
    da ricollegare. Telegram e' da ricollegare». Riprodotto col browser sulla copia locale:
    Telegram collegato (chat salvata) e il pannello, ricaricato, dice ancora «Collega
    Telegram». Il perche': nessuna rotta dice al pannello lo STATO; `stripe_link` lo dice
    solo al clic, e intanto crea il conto e un link nuovo. Questa rotta e' di SOLA LETTURA."""

    def stato(self, tok=None):
        return self.g("GET", "/api/host/collegamenti", None,
                      {"X-Host-Token": self.tok if tok is None else tok})

    def test_host_gia_collegato_a_tutt_e_due_il_pannello_lo_sa(self):
        self.sis.registro_host.imposta_telegram_chat(self.hid, "555")
        self.sis.connect = _ConnectDelloStato({"pronto": True, "dettagli_inviati": True})
        s, d = self.stato()
        self.assertEqual((200, {"telegram": True, "stripe": "pronto"}), (s, d),
                         "IL PANNELLO NON SA CHE L'HOST E' GIA' COLLEGATO")
        self.assertEqual([], self.sis.connect.creati, "UNA DOMANDA DI STATO HA CREATO UN CONTO")

    def test_host_nuovo_vede_i_due_pulsanti_e_nessun_conto_nasce(self):
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "nuovo@banco.it", "password": "password1",
                       "accetta_termini": True, "accetta_clausole": True,
                       "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        self.sis.connect = _ConnectDelloStato({"pronto": False})
        self.assertEqual((200, {"telegram": False, "stripe": "assente"}),
                         self.stato(c["token"]))
        self.assertEqual([], self.sis.connect.creati, "UNA DOMANDA DI STATO HA CREATO UN CONTO")

    def test_conto_stripe_a_meta_si_dice_da_completare(self):
        self.sis.connect = _ConnectDelloStato({"pronto": False, "dettagli_inviati": False})
        self.assertEqual((200, {"telegram": False, "stripe": "da_completare"}), self.stato())

    def test_dati_inviati_e_bonifici_non_ancora_attivi_si_dice_in_verifica(self):
        # l'host ha finito il modulo, e' Stripe che controlla: un pulsante «Completa» lo
        # rimanderebbe a rifare un lavoro gia' fatto (code-review del 30/10)
        self.sis.connect = _ConnectDelloStato({"pronto": False, "dettagli_inviati": True})
        self.assertEqual((200, {"telegram": False, "stripe": "in_verifica"}), self.stato())

    def test_due_domande_ravvicinate_chiedono_a_stripe_una_volta_sola(self):
        # il limite di una domanda al minuto stava solo nel browser: un copione col biglietto
        # di un host consumava il limite di Stripe che serve ai pagamenti (code-review 30/10)
        chiesti = []

        class _Contato(_ConnectDelloStato):
            def stato_account(s, acct):
                chiesti.append(acct)
                return super().stato_account(acct)
        self.sis.connect = _Contato({"pronto": True, "dettagli_inviati": True})
        self.assertEqual([(200, {"telegram": False, "stripe": "pronto"})] * 2,
                         [self.stato(), self.stato()])
        self.assertEqual(["acct_banco"], chiesti, "OGNI DOMANDA DEL PANNELLO VA A STRIPE")

    def test_una_risposta_mancata_non_si_ricorda(self):
        # ferrea 10, la gemella: se Stripe tace, la domanda dopo deve riprovare
        self.sis.connect = _ConnectDelloStato({"pronto": False})
        self.assertEqual("sconosciuto", self.stato()[1]["stripe"])
        self.sis.connect = _ConnectDelloStato({"pronto": True, "dettagli_inviati": True})
        self.assertEqual("pronto", self.stato()[1]["stripe"])

    def test_stripe_che_non_risponde_non_diventa_da_completare(self):
        # ferrea 10: un host collegato non deve leggere «da completare» perche' Stripe tace.
        # `stato_account` isola il guasto e torna {"pronto": False} SENZA dettagli_inviati.
        self.sis.connect = _ConnectDelloStato({"pronto": False})
        self.assertEqual((200, {"telegram": False, "stripe": "sconosciuto"}), self.stato())

    def test_stripe_che_solleva_non_da_500(self):
        self.sis.connect = _ConnectDelloStato(OSError("rete"))
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            self.assertEqual((200, {"telegram": False, "stripe": "sconosciuto"}), self.stato())
        # ferrea 9: il guasto si scrive col suo dettaglio, non solo «non letto»
        self.assertEqual([OSError], [r.exc_info[0] for r in reg.records
                                     if "conto Stripe non letto" in r.getMessage()])

    def test_la_chiave_dell_operatore_non_e_un_host(self):
        self.assertEqual((422, {"errore": "host_id_mancante"}),
                         self.g("GET", "/api/host/collegamenti", None, {"X-Host-Key": "hk"}))

    def test_host_senza_conto_resta_assente_anche_se_stripe_risponde_pronto(self):
        # a Stripe si chiede SOLO di un conto che c'e': un host senza conto non diventa «pronto»
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "senza@banco.it", "password": "password1",
                       "accetta_termini": True, "accetta_clausole": True,
                       "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        self.sis.connect = _ConnectDelloStato({"pronto": True, "dettagli_inviati": True})
        self.assertEqual((200, {"telegram": False, "stripe": "assente"}), self.stato(c["token"]))

    def test_il_ricordo_vale_meno_di_un_minuto_esatto(self):
        from unittest import mock
        chiesti, ora = [], [1000.0]

        class _Contato(_ConnectDelloStato):
            def stato_account(s, acct):
                chiesti.append(ora[0])
                return super().stato_account(acct)
        self.sis.connect = _Contato({"pronto": True, "dettagli_inviati": True})
        with mock.patch("time.monotonic", lambda: ora[0]):
            self.stato()
            ora[0] = 1059.9
            self.stato()
            ora[0] = 1060.0
            self.stato()
        self.assertEqual([1000.0, 1060.0], chiesti,
                         "DOPO UN MINUTO ESATTO LO STATO DI STRIPE VA RICHIESTO")

    def test_pagamenti_automatici_spenti_con_conto_salvato(self):
        self.sis.connect = None
        self.assertEqual((200, {"telegram": False, "stripe": "sconosciuto"}), self.stato())

    def test_senza_accesso_401(self):
        self.assertEqual(401, self.g("GET", "/api/host/collegamenti")[0])


class TestIlPrezzoCambiatoDallHostNonTornaQuelloVecchio(_BancoDeiSoldiDelServer):
    """Giro dell'host vero, 30/10. Il fondatore: «clicco modifica, cambio la cifra, salvo e
    risulta ancora quello vecchio». Riprodotto col browser: annuncio a 80 EUR, 30 giorni aperti
    a 80, Modifica -> 95 -> «Annuncio aggiornato», e il server ha ancora 80. Il perche':
    `pubblica` scrive 95 e subito `rispecchia_prezzo` (fase57 :732) ci ricopia sopra il prezzo
    piu' basso del calendario, cioe' 80. Come su Airbnb (aiuto 37 e 474): il prezzo
    dell'annuncio e' il prezzo BASE, e i giorni che lo avevano lo seguono; i giorni con un
    prezzo diverso, scelto apposta, e quelli gia' prenotati restano com'erano."""

    SLUG = "casa-del-prezzo"

    def setUp(self):
        super().setUp()
        self.pubblica(self.SLUG)            # annuncio e giorni [0, 60) allo stesso prezzo

    def modifica(self, prezzo):
        return self.g("POST", "/api/host/pubblica",
                      {"slug": self.SLUG, "titolo": "Casa", "citta": "Roma",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": prezzo, "capacita": 2,
                       "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})

    def prezzo_del_giorno(self, giorni):
        return self.sis.inventario.stato_giorno(self.SLUG, _fra(giorni))["prezzo_netto_cents"]

    def vetrina(self):
        return self.sis.catalogo.dettaglio_owner(self.SLUG)["prezzo_notte_cents"]

    def test_il_prezzo_nuovo_resta_e_l_ospite_paga_quello(self):
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual(12500, self.vetrina(), "IL PREZZO CAMBIATO E' TORNATO QUELLO VECCHIO")
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(10),
                       "check_out": _fra(12), "party": 2})
        _deve(s == 200, s, q)
        self.assertEqual(25000, q["prezzo_netto_cents"], "L'OSPITE PAGA ANCORA IL PREZZO VECCHIO")
        self.assertEqual(60, c.get("calendario", {}).get("aggiornati"),
                         "IL PANNELLO NON SA DIRE ALL'HOST QUANTI GIORNI HANNO SEGUITO: %r" % (c,))

    def test_un_giorno_col_prezzo_scelto_apposta_resta_com_era(self):
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(20), "unita_totali": 1,
                       "prezzo_netto_cents": 15000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((12500, 15000), (self.prezzo_del_giorno(19), self.prezzo_del_giorno(20)),
                         "IL PREZZO SPECIALE DI UN GIORNO E' STATO CANCELLATO")
        self.assertEqual({"aggiornati": 59, "speciali": 1, "prenotati": 0}, c.get("calendario"))

    def test_i_giorni_gia_prenotati_restano_al_prezzo_dell_ospite(self):
        # il cruscotto ricalcola gli incassi di una prenotazione dai prezzi dei suoi giorni
        # (`_revenue_prenotazione`): cambiarli cambierebbe un incasso gia' fatto
        self.prenota(self.SLUG, 5)
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((10000, 10000, 12500), (self.prezzo_del_giorno(5),
                                                 self.prezzo_del_giorno(6),
                                                 self.prezzo_del_giorno(7)),
                         "IL PREZZO DI UNA NOTTE GIA' VENDUTA E' CAMBIATO")
        self.assertEqual({"aggiornati": 58, "speciali": 0, "prenotati": 2}, c.get("calendario"))

    def test_una_notte_chiusa_da_booking_riapre_al_prezzo_nuovo(self):
        # il calendario esterno mette da parte il prezzo dell'host e lo rimette quando la
        # notte si libera: se quel prezzo resta il vecchio, il vecchio torna da solo
        self.sis.inventario.feed_applica(self.SLUG, "booking", [_fra(30)])
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.sis.inventario.feed_applica(self.SLUG, "booking", [])
        self.assertEqual(12500, self.prezzo_del_giorno(30),
                         "LA NOTTE RIAPERTA DA BOOKING E' TORNATA AL PREZZO VECCHIO")

    def base(self):
        return self.sis.catalogo.dettaglio_owner(self.SLUG).get("prezzo_base_cents")

    def test_salvare_senza_cambiare_il_prezzo_non_tocca_il_calendario(self):
        # ferrea 10, la gemella: chi cambia solo il titolo non si vede riscrivere le date.
        # ⛔ Il modulo «Modifica» rimanda il BASE (10000), non la vetrina: la vetrina e' lo
        # specchio del giorno piu' economico (8000), e prenderla per il base riscriveva il
        # giorno che l'host aveva appena cambiato dal calendario (code-review del 30/10).
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(20), "unita_totali": 1,
                       "prezzo_netto_cents": 8000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        s, c = self.modifica(10000)
        _deve(s == 201, s, c)
        self.assertEqual((8000, 10000), (self.prezzo_del_giorno(20), self.prezzo_del_giorno(21)))
        self.assertEqual({"aggiornati": 0, "speciali": 0, "prenotati": 0},
                         c.get("calendario", {"aggiornati": 0, "speciali": 0, "prenotati": 0}))

    def test_se_i_giorni_non_seguono_l_host_lo_sa_e_il_registro_grida(self):
        # D19: lo stato «impossibile» costruito a mano -- l'archivio del calendario esplode
        def esplode(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")
        vero = self.sis.inventario.segui_prezzo_base
        self.sis.inventario.segui_prezzo_base = esplode
        try:
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                s, c = self.modifica(12500)
        finally:
            self.sis.inventario.segui_prezzo_base = vero
        self.assertEqual((201, None), (s, c.get("calendario", "manca")),
                         "L'HOST LEGGEREBBE «AGGIORNATO» CON I GIORNI AL PREZZO VECCHIO")
        self.assertEqual([sqlite3.OperationalError],
                         [r.exc_info[0] for r in reg.records
                          if "PREZZO BASE NON PORTATO" in r.getMessage()], reg.output)

    def test_prezzo_piu_comune_che_esplode_lascia_il_base_non_noto(self):
        # D19: annuncio di prima (base 0) e il calendario che non risponde: il modulo si apre
        # lo stesso, il base resta «non si sa» e il registro dice perche'
        con = sqlite3.connect(f"{self.dir}/c.db")
        con.execute("UPDATE alloggi SET prezzo_base_cents=0")
        con.commit()
        con.close()

        def esplode(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")
        vero = self.sis.inventario.prezzo_piu_comune
        self.sis.inventario.prezzo_piu_comune = esplode
        try:
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, d = self.r.gestisci("GET", "/api/host/alloggio", {"slug": self.SLUG}, None,
                                       {"X-Host-Token": self.tok})
        finally:
            self.sis.inventario.prezzo_piu_comune = vero
        self.assertEqual((200, None), (s, d.get("prezzo_base_cents", "manca")))
        self.assertEqual([sqlite3.OperationalError],
                         [r.exc_info[0] for r in reg.records
                          if "prezzo piu' comune" in r.getMessage()])

    def test_un_giorno_speciale_piu_economico_non_diventa_il_base(self):
        # la vetrina scende a 8000 (il giorno speciale): il «vecchio» e' il base, 10000
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(20), "unita_totali": 1,
                       "prezzo_netto_cents": 8000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((12500, 8000), (self.prezzo_del_giorno(19), self.prezzo_del_giorno(20)),
                         "HA SPOSTATO IL GIORNO SPECIALE E LASCIATO GLI ALTRI AL PREZZO VECCHIO")
        self.assertEqual({"aggiornati": 59, "speciali": 1, "prenotati": 0}, c.get("calendario"))
        self.assertEqual(12500, self.base())

    def test_se_nessun_giorno_segue_il_base_e_salvato_lo_stesso(self):
        # tutti i giorni a un prezzo scelto apposta: niente si sposta, ma il base nuovo resta
        # (e non viene ricoperto), e la vetrina dice onestamente «da» il giorno piu' economico
        s, c = self.g("POST", "/api/host/disponibilita_range",
                      {"alloggio_id": self.SLUG, "da": _fra(0), "a": _fra(60), "unita_totali": 1,
                       "prezzo_netto_cents": 15000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((15000, 15000), (self.prezzo_del_giorno(0), self.prezzo_del_giorno(59)),
                         "HA RISCRITTO I GIORNI CHE L'HOST AVEVA PREZZATO APPOSTA")
        self.assertEqual({"aggiornati": 0, "speciali": 60, "prenotati": 0}, c.get("calendario"))
        self.assertEqual((12500, 15000), (self.base(), self.vetrina()),
                         "IL BASE SCRITTO DALL'HOST E' SPARITO")

    def test_una_notte_con_camere_ancora_libere_segue_il_base(self):
        # 2 camere, 1 venduta: la notte e' ancora in vendita e deve avere il prezzo nuovo;
        # quella tutta venduta resta com'era
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(25), "unita_totali": 2,
                       "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        self.prenota(self.SLUG, 25)
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((12500, 10000), (self.prezzo_del_giorno(25), self.prezzo_del_giorno(26)),
                         "UNA NOTTE CON UNA CAMERA ANCORA LIBERA E' RIMASTA AL PREZZO VECCHIO")
        self.assertEqual({"aggiornati": 59, "speciali": 0, "prenotati": 1}, c.get("calendario"))

    def test_un_annuncio_di_prima_prende_come_base_il_prezzo_piu_comune(self):
        # annuncio nato prima della colonna del base: il base non si sa (0). La vetrina e' il
        # giorno piu' economico (8000) e prenderla per il base sposterebbe proprio quel giorno
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(20), "unita_totali": 1,
                       "prezzo_netto_cents": 8000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        con = sqlite3.connect(f"{self.dir}/c.db")
        con.execute("UPDATE alloggi SET prezzo_base_cents=0")
        con.commit()
        con.close()
        s, d = self.r.gestisci("GET", "/api/host/alloggio", {"slug": self.SLUG}, None,
                               {"X-Host-Token": self.tok})
        _deve(s == 200, s, d)
        self.assertEqual(10000, d.get("prezzo_base_cents"), "IL MODULO MOSTRA IL GIORNO SPECIALE")
        s, c = self.modifica(12500)
        _deve(s == 201, s, c)
        self.assertEqual((12500, 8000), (self.prezzo_del_giorno(19), self.prezzo_del_giorno(20)))

    def test_cambiare_valuta_non_sposta_i_giorni(self):
        # i prezzi dei giorni sono nella moneta di prima: confrontarli col base nuovo mescola
        # euro e yen (code-review 30/10). Senza prenotazioni il cambio e' permesso.
        s, c = self.g("POST", "/api/host/pubblica",
                      {"slug": self.SLUG, "titolo": "Casa", "citta": "Roma", "valuta": "USD",
                       "paese": "IT", "cin": "IT012034B4ABC1DEFG",
                       "prezzo_notte_cents": 12500, "capacita": 2,
                       "politica_cancellazione": "flessibile"}, {"X-Host-Token": self.tok})
        _deve(s == 201, s, c)
        self.assertEqual(10000, self.prezzo_del_giorno(5), "HA SPOSTATO I GIORNI FRA DUE MONETE")
        self.assertEqual({"aggiornati": 0, "speciali": 0, "prenotati": 0}, c.get("calendario"))

    def test_due_salvataggi_insieme_portano_i_giorni_all_ultimo_base(self):
        # due schede aperte, o un doppio clic con la cifra cambiata: tutt'e due leggevano il
        # base vecchio, e il secondo non trovava piu' giorni da spostare (code-review 30/10)
        import threading
        vera = self.sis.catalogo.pubblica

        def lenta(*a, **k):
            time.sleep(0.3)
            return vera(*a, **k)
        self.sis.catalogo.pubblica = lenta
        try:
            fili = [threading.Thread(target=self.modifica, args=(p,)) for p in (11000, 12000)]
            for f in fili:
                f.start()
                time.sleep(0.05)
            for f in fili:
                f.join(10)
        finally:
            self.sis.catalogo.pubblica = vera
        self.assertEqual(self.base(), self.prezzo_del_giorno(5),
                         "IL BASE E I GIORNI SONO RIMASTI DIVERSI DOPO DUE SALVATAGGI INSIEME")

    def test_il_modulo_e_la_tabella_ricevono_il_base(self):
        s, c = self.g("POST", "/api/host/disponibilita",
                      {"alloggio_id": self.SLUG, "giorno": _fra(20), "unita_totali": 1,
                       "prezzo_netto_cents": 8000}, {"X-Host-Token": self.tok})
        _deve(s == 200, s, c)
        h = {"X-Host-Token": self.tok}
        s, d = self.r.gestisci("GET", "/api/host/alloggio", {"slug": self.SLUG}, None, h)
        _deve(s == 200, s, d)
        s, el = self.r.gestisci("GET", "/api/host/alloggi", {}, None, h)
        _deve(s == 200, s, el)
        self.assertEqual((10000, [10000]),
                         (d.get("prezzo_base_cents"),
                          [a.get("prezzo_base_cents") for a in el["alloggi"]]),
                         "IL MODULO «MODIFICA» NON SA QUAL E' IL PREZZO BASE DELL'HOST")


class TestLaRicevutaEIlVoucherDiconoQuelloCheStripeAddebita(_BancoDeiSoldiDelServer):
    """⛔ N2 del giro «da fresca» (3/11, voce 228). Stripe addebita `totale_cents` =
    soggiorno + tassa di soggiorno (fase85 `crea_link`; se manca, il solo soggiorno). La
    ricevuta leggeva come «Totale pagato» il solo soggiorno e gli toglieva la tassa: pagato
    190,08, ricevuta 189,92 + 0,08 = 190,00. Il voucher scriveva «Totale» senza la tassa.
    Stanno qui e non in test_email_ciclo: e' questo il file che il Giudice accende per fase83
    (il giro sul diff del 4/11 le ha lasciate fuori e ha dato 3 sopravvissuti)."""

    SLUG = "casa-con-tassa"

    def setUp(self):
        super().setUp()
        self.pubblica(self.SLUG, tassa_pp_notte_cents=200)
        s, self.q = self.g("POST", "/api/concierge/quote",
                           {"alloggio_id": self.SLUG, "check_in": _fra(10),
                            "check_out": _fra(12), "party": 2})
        _deve(s == 200, s, self.q)
        _deve(self.q["tassa_soggiorno_cents"] > 0, "PREMESSA: l'annuncio ha la tassa", self.q)
        _deve(self.q["totale_cents"] == self.q["prezzo_guest_cents"]
              + self.q["tassa_soggiorno_cents"], "PREMESSA: totale = soggiorno + tassa", self.q)
        s, self.b = self.g("POST", "/api/concierge/book",
                           {"quote_token": self.q["quote_token"], "email": "cli@banco.it"})
        _deve(s == 201, s, self.b)

    @staticmethod
    def riga(pagina, etichetta):
        m = re.search(r"<span>(?:<strong>)?" + re.escape(etichetta)
                      + r"(?:</strong>)?</span><strong>([^<]+)</strong>", pagina or "")
        return m.group(1) if m else None

    @staticmethod
    def euro(cents):
        return "%.2f EUR" % (cents / 100)

    def test_la_ricevuta_e_il_voucher_dicono_soggiorno_piu_tassa(self):
        self.paga(self.b["riferimento"], "pi_ricevuta")
        vt = self.b["voucher_token"]
        ricevuta = fase83_server.pagina_ricevuta_html(self.sis, vt, "it")
        voucher = fase83_server.pagina_voucher_html(self.sis, vt, "it")
        self.assertEqual(
            (self.euro(self.q["totale_cents"]), self.euro(self.q["prezzo_guest_cents"]),
             self.euro(self.q["totale_cents"])),
            (self.riga(ricevuta, "Totale pagato"), self.riga(ricevuta, "Soggiorno"),
             self.riga(voucher, "Totale")),
            "RICEVUTA O VOUCHER NON DICONO L'IMPORTO CHE STRIPE HA ADDEBITATO")

    def test_senza_totale_la_ricevuta_dice_il_soggiorno_come_stripe(self):
        """Gemella: una prenotazione registrata con `totale_cents` 0 Stripe la addebita col
        solo soggiorno (ramo di riserva di fase85): la ricevuta dice quello, non zero."""
        rif = self.b["riferimento"]
        with sqlite3.connect(os.path.join(self.dir, "p.db")) as con:
            cj = json.loads(con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                        (rif,)).fetchone()[0])
            _deve(cj.get("totale_cents") == self.q["totale_cents"], "PREMESSA", cj)
            cj["totale_cents"] = 0
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                        (json.dumps(cj), rif))
        self.paga(rif, "pi_ricevuta_vecchia")
        ricevuta = fase83_server.pagina_ricevuta_html(self.sis, self.b["voucher_token"], "it")
        sogg = self.q["prezzo_guest_cents"]
        self.assertEqual((self.euro(sogg),
                          self.euro(sogg - self.q["tassa_soggiorno_cents"])),
                         (self.riga(ricevuta, "Totale pagato"),
                          self.riga(ricevuta, "Soggiorno")),
                         "SENZA totale_cents LA RICEVUTA NON DICE CIO' CHE STRIPE HA ADDEBITATO")

    def test_l_email_di_conferma_dice_soggiorno_piu_tassa(self):
        """La stessa N2 dall'altra porta (voce 248, 4/11): l'email «Pagamento ricevuto»
        dell'online diceva `prezzo_guest_cents`, il soggiorno SENZA la tassa addebitata."""
        from test_email_ciclo import Finta
        from fase86_email import oggetto
        posta = Finta()
        self.sis.email_provider = posta
        self.paga(self.b["riferimento"], "pi_email_tassa")
        ogg = oggetto("pc_ogg", fase83_server._lingua_pagina(None, self.sis.firma.decodifica(
            self.b["voucher_token"])))                  # la lingua firmata nel voucher
        _deve(posta.attendi(ogg), "PREMESSA: l'email di conferma e' partita", ogg,
              [o for _d, o, _h in posta.inviate])
        corpo = posta.per_oggetto(ogg)[0][2]
        self.assertIn(self.euro(self.q["totale_cents"]), corpo,
                      "L'EMAIL «PAGAMENTO RICEVUTO» NON DICE L'IMPORTO CHE STRIPE HA ADDEBITATO")


class TestLaRicevutaDiChiPagaInStrutturaDiceSoloLAnticipo(_BancoDeiSoldiDelServer):
    """⛔ VOCE 247 (4/11, la 246(b) misurata). «Paga in struttura»: online l'ospite paga solo
    l'ANTICIPO (fase85 `crea_link_anticipo`), il saldo lo da' all'host all'arrivo. La ricevuta
    scriveva «Totale pagato» = l'intero soggiorno: misurato 99,47 pagati e «Totale pagato
    900,00». Con quella carta in mano un ospite puo' dire all'host di aver gia' pagato tutto:
    l'host perde il saldo. In produzione «paga in struttura» e' acceso."""

    SLUG = "casa-in-struttura"

    def setUp(self):
        self._flag = os.environ.get("PAGA_STRUTTURA_ATTIVO")
        os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
        super().setUp()
        self.pubblica(self.SLUG)

    def tearDown(self):
        if self._flag is None:
            os.environ.pop("PAGA_STRUTTURA_ATTIVO", None)
        else:
            os.environ["PAGA_STRUTTURA_ATTIVO"] = self._flag
        super().tearDown()

    def test_la_ricevuta_dice_l_anticipo_pagato_e_il_saldo_da_pagare(self):
        import html as _html
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(10), "check_out": _fra(13),
                       "party": 2})
        _deve(s == 200, s, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@banco.it",
                       "modo_pagamento": "in_struttura"})
        _deve(s == 201 and b.get("modo_pagamento") == "in_struttura",
              "PREMESSA: la prenotazione e' in struttura", s, b)
        _deve(0 < b["anticipo_online_cents"] < q["totale_cents"], "PREMESSA: anticipo", b)
        self.paga(b["riferimento"], "pi_struttura")
        ric = fase83_server.pagina_ricevuta_html(self.sis, b["voucher_token"], "it")
        riga = TestLaRicevutaEIlVoucherDiconoQuelloCheStripeAddebita.riga
        euro = TestLaRicevutaEIlVoucherDiconoQuelloCheStripeAddebita.euro
        self.assertEqual(
            (euro(b["anticipo_online_cents"]), euro(b["saldo_in_loco_cents"]), None),
            (riga(ric, "Pagato online (anticipo)"),
             riga(ric, _html.escape("Saldo da pagare in struttura all'arrivo:")),
             riga(ric, "Totale pagato")),
            "LA RICEVUTA DI CHI PAGA IN STRUTTURA DICE PAGATO PIU' DI QUANTO E' STATO PAGATO")


class TestLePrenotazioniNonPagateHannoUnTettoPerIndirizzo(_BancoDeiSoldiDelServer):
    """⛔ N1 del giro «da fresca» (3/11, voce 227): ATTACCO «Denial of Inventory» (OWASP
    Automated Threats OAT-021). Una prenotazione NON pagata tiene le date per tutta la vita
    del pagamento (fase162, mezz'ora; 24 ore su «su richiesta»): sulla copia locale 9 su 9
    accettate in pochi secondi da un solo indirizzo con email inventate, e l'ospite vero
    leggeva «non disponibile». Un concorrente svuotava i calendari ogni mezz'ora.
    Il tetto: poche prenotazioni NUOVE per indirizzo nella finestra; il doppio clic non
    conta; IPv6 conta la rete /64 (un abbonato ne ha milioni di indirizzi)."""

    SLUG = "casa-assediata"

    def setUp(self):
        super().setUp()
        self.pubblica(self.SLUG)            # giorni [0, 60), una camera

    def preventivo(self, giorni):
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": self.SLUG, "check_in": _fra(giorni),
                       "check_out": _fra(giorni + 1), "party": 2})
        _deve(s == 200, s, q)
        return q["quote_token"]

    def prenota_da(self, ip, giorni=None, quote=None):
        s, c = self.g("POST", "/api/concierge/book",
                      {"quote_token": quote or self.preventivo(giorni), "email": "x@banco.it"},
                      {"X-Forwarded-For": ip})
        return s, c

    def test_dallo_stesso_indirizzo_la_quarta_si_ferma_e_le_date_restano_libere(self):
        q_ospite_vero = self.preventivo(20)         # chiesto PRIMA: le date sono libere
        esiti = [self.prenota_da("203.0.113.7", g)[0] for g in (10, 12, 14)]
        s, c = self.prenota_da("203.0.113.7", 20)
        altro, _ = self.prenota_da("198.51.100.9", quote=q_ospite_vero)
        self.assertEqual(
            ([201, 201, 201], 429, "troppe_prenotazioni_in_attesa", True, 201),
            (esiti, s, c.get("errore"), int(c.get("riprova_tra_sec") or 0) > 0, altro),
            "UN SOLO INDIRIZZO TIENE TUTTE LE DATE CHE VUOLE (o la quarta ha bloccato le date)")

    def test_il_doppio_clic_sullo_stesso_preventivo_non_conta(self):
        q = self.preventivo(10)
        ripetuti = [self.prenota_da("203.0.113.8", quote=q)[0] for _ in range(4)]
        nuove = [self.prenota_da("203.0.113.8", g)[0] for g in (12, 14)]
        quarta, _ = self.prenota_da("203.0.113.8", 16)
        self.assertEqual((True, [201, 201], 429),
                         (429 not in ripetuti, nuove, quarta),
                         "IL DOPPIO CLIC CONSUMA IL TETTO (o il tetto non conta le nuove)")

    def test_ipv6_conta_la_rete_non_il_singolo_indirizzo(self):
        q_altra_rete = self.preventivo(16)          # chiesto PRIMA: le date sono libere
        stessa_rete = [self.prenota_da("2001:db8:1:2::%x" % n, g)[0]
                       for n, g in ((0xa, 10), (0xb, 12), (0xc, 14))]
        quarta, _ = self.prenota_da("2001:db8:1:2::d", 16)
        altra_rete, _ = self.prenota_da("2001:db8:1:3::a", quote=q_altra_rete)
        self.assertEqual(([201, 201, 201], 429, 201), (stessa_rete, quarta, altra_rete),
                         "CAMBIANDO INDIRIZZO DENTRO LA STESSA RETE IPv6 IL TETTO SI AGGIRA")


class TestImportiDellaPagaInStruttura(unittest.TestCase):
    """Campagna soldi 8/11: i tre pezzi che decidono quanto si rimborsa (primo occhio del Giudice)."""

    def test_intero_positivo_accetta_solo_interi_veri(self):
        for valore, atteso in ((7, 7), (0, 0), (-3, 0), (True, 0), ("5", 0), (None, 0), (2.5, 0)):
            self.assertEqual(fase83_server._intero_positivo(valore), atteso, repr(valore))

    def test_incassato_online(self):
        f = fase83_server._incassato_online
        self.assertEqual(f({"modo_pagamento": "online", "anticipo_online_cents": 5}, 900), 900)
        self.assertEqual(f("non un documento", 900), 900)
        self.assertEqual(f({"modo_pagamento": "in_struttura", "anticipo_online_cents": 66}, 900), 66)
        self.assertEqual(f({"modo_pagamento": "in_struttura", "anticipo_online_cents": True}, 900), 0)
        self.assertEqual(f({"modo_pagamento": "in_struttura"}, 900), 0)

    def test_la_tassa_torna_solo_se_e_passata_online(self):
        f = fase83_server._tassa_da_rendere
        online = {"tassa_soggiorno_cents": 800}
        struttura = {"modo_pagamento": "in_struttura", "tassa_soggiorno_cents": 800}
        self.assertEqual(f(online, True), 800)
        self.assertEqual(f(online, False), 0)
        self.assertEqual(f(struttura, True), 0)
        self.assertEqual(f(struttura, False), 0)


class TestEN7IlBloccoGlobale(unittest.TestCase):
    """EN7 (8/11): il registro non deve dire «attivato» se non lo e', e col blocco globale
    acceso il giro delle carte non deve addebitare."""

    def _imposta(self, riuscito):
        import types
        from fase83_server import RouterHTTP
        bg = types.SimpleNamespace(imposta=lambda a, motivo, chi: riuscito,
                                   stato=lambda: {"attivo": riuscito})
        finto = types.SimpleNamespace(_bunker_auth=lambda h, azione: True,
                                      _sys=types.SimpleNamespace(blocco_globale=bg),
                                      _json=lambda b: {"attivo": True, "motivo": "prova"})
        with self.assertLogs("core_auto.server", level="CRITICAL") as reg:
            s, _ = RouterHTTP._bunker_blocco_globale_imposta(finto, "{}", {})
        return s, reg.output[0]

    def test_accensione_fallita_non_si_dice_attivata(self):
        s, riga = self._imposta(False)
        self.assertEqual(s, 500)
        self.assertNotIn("ATTIVATO (freeze soldi)", riga)
        self.assertIn("NON RIUSCITO", riga)

    def test_accensione_riuscita_si_dice_attivata(self):
        s, riga = self._imposta(True)
        self.assertEqual(s, 200)
        self.assertIn("ATTIVATO (freeze soldi)", riga)

    def test_col_blocco_globale_il_giro_carte_non_addebita(self):
        import os
        import types
        from unittest import mock
        from fase83_server import RouterHTTP

        def non_deve(*a, **k):
            raise AssertionError("sistema toccato col blocco acceso")

        finto = types.SimpleNamespace(_transazioni_bloccate=lambda: True,
                                      _sys=types.SimpleNamespace(finanza=types.SimpleNamespace(
                                          debiti_host=non_deve, riscuoti_da_carta=non_deve)))
        with mock.patch.dict(os.environ, {"SCATTO3_ATTIVO": "1"}):
            self.assertEqual(RouterHTTP.riscuoti_debiti_carta(finto).get("saltato"),
                             "blocco_globale")


class TestEN5IlCambioVecchioNonFissaLeSoglie(unittest.TestCase):
    """EN5 (8/11): un guasto del cambio non si vede, e un tasso vecchio di giorni fissava le
    soglie del paga in struttura. Con un tasso troppo vecchio resta solo il pagamento online."""

    def _soglie(self, eta_ore):
        import types
        from decimal import Decimal
        from fase83_server import RouterHTTP
        tassi = types.SimpleNamespace(tasso=lambda o, d: Decimal(1),
                                      stato=lambda: {"eta_ore": eta_ore})
        finto = types.SimpleNamespace(
            _valuta_estera=lambda c: True,
            _sys=types.SimpleNamespace(tassi=tassi, config=types.SimpleNamespace(valuta="EUR")))
        return RouterHTTP._soglie_struttura(finto, {"valuta": "USD"})

    def test_tasso_fresco_si_usa(self):
        self.assertTrue(self._soglie(1.0))

    def test_tasso_al_limite_si_usa(self):
        self.assertTrue(self._soglie(48.0))

    def test_tasso_troppo_vecchio_non_si_usa(self):
        self.assertIsNone(self._soglie(48.1))

    def test_tasso_di_eta_ignota_non_si_usa(self):
        self.assertIsNone(self._soglie(None))

    def test_il_guasto_del_cambio_si_scrive(self):
        from fase99_multicurrency import crea_provider_tassi

        def guasto(url):
            raise RuntimeError("rete giu'")

        with self.assertLogs("core_auto.cambi", level="WARNING") as reg:
            self.assertIs(crea_provider_tassi("chiave", fetch=guasto).aggiorna(), False)
        self.assertIn("tassi_non_aggiornati", reg.output[0])


class TestF17IlCorpoIlleggibileSullaStradaDeiSoldiSiDice(unittest.TestCase):
    """F17 (11/11, variante di F7 trovata con variant-analysis): i punti dei soldi di fase83
    (rimborsi, penali, incassi, bonifici, credito, ritenuta) leggono il corpo salvato con la
    prenotazione e, se non si legge, vanno avanti col loro ripiego IN SILENZIO: un dato rotto
    dentro un pagamento non lo vede nessuno (regola ferrea 9). Ora passano da `_leggi_corpo`,
    che lo DICE e rilancia la stessa eccezione: ogni punto tiene il SUO ripiego di prima ({},
    `continue`, `return False`, l'errore che sale), che non cambia."""

    # pr-test-analyzer (11/11): la guardia guarda gli ACCESSI al campo, non il testo dentro
    # `loads(...)` -- `t = rec.get("corpo_json"); json.loads(t)` le sfuggiva. Ammessi:
    # l'aiutante, `_blocco` (lo passa a fase162 `blocco_della_carta`, che lo dice lui) e lo
    # spazzino (ha il suo avviso dal F7). Le letture «fuori dai soldi» (ricevuta, email,
    # promemoria...) passano anche loro dall'aiutante: erano mute uguali (silent-failure-hunter).
    AMMESSI = {"_leggi_corpo", "_blocco", "_pagina_stripe_chiusa"}

    @staticmethod
    def _accessi():
        """(riga, funzione) di ogni LETTURA del campo `corpo_json` in fase83."""
        import ast
        with open(fase83_server.__file__, encoding="utf-8") as fh:
            albero = ast.parse(fh.read())
        trovati = []

        def giro(nodo, funzione):
            for figlio in ast.iter_child_nodes(nodo):
                dentro = (figlio.name if isinstance(figlio, (ast.FunctionDef,
                                                             ast.AsyncFunctionDef))
                          else funzione)
                chiave = None
                if isinstance(figlio, ast.Subscript) and isinstance(figlio.ctx, ast.Load):
                    s = figlio.slice
                    s = getattr(s, "value", s) if type(s).__name__ == "Index" else s
                    chiave = s.value if isinstance(s, ast.Constant) else None
                elif (isinstance(figlio, ast.Call) and isinstance(figlio.func, ast.Attribute)
                      and figlio.func.attr == "get" and figlio.args
                      and isinstance(figlio.args[0], ast.Constant)):
                    chiave = figlio.args[0].value
                if chiave == "corpo_json":
                    trovati.append((figlio.lineno, funzione))
                giro(figlio, dentro)
        giro(albero, "<modulo>")
        return trovati, albero

    def test_guardia_nessuna_lettura_muta_del_corpo_sulla_strada_dei_soldi(self):
        import ast
        accessi, albero = self._accessi()
        # D18: prima si prova di saper misurare -- gli accessi AMMESSI ci sono e si vedono
        self.assertTrue(self.AMMESSI <= {f for _n, f in accessi},
                        "la guardia non vede nemmeno gli accessi ammessi: non misura niente")
        scoperti = sorted((n, f) for n, f in accessi if f not in self.AMMESSI)
        self.assertEqual(scoperti, [],
                         "queste funzioni leggono il corpo salvato da sole: su un corpo "
                         "illeggibile vanno avanti in silenzio. Si legge con "
                         "`_leggi_corpo(rec, punto)`, che lo dice e tiene il ripiego di prima")
        punti = [c.args[1].value if len(c.args) > 1 and isinstance(c.args[1], ast.Constant)
                 else None for c in ast.walk(albero)
                 if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                 and c.func.id == "_leggi_corpo"]
        self.assertGreater(len(punti), 25, "PREMESSA: l'aiutante si usa nei punti")
        self.assertNotIn(None, punti, "ogni chiamata dice il suo punto con un testo scritto")
        self.assertEqual(len(punti), len(set(punti)), "un punto per chiamata: %r" % (punti,))

    def test_l_aiutante_grida_sul_corpo_rotto_rilancia_e_tace_sul_buono(self):
        from fase83_server import _leggi_corpo
        rec = {"riferimento": "BVIP-F17", "corpo_json": "{rotto"}
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            with self.assertRaises(ValueError):
                _leggi_corpo(rec, "rimborso_admin")
        for parola in ("corpo_illeggibile", "rimborso_admin", "BVIP-F17"):
            self.assertIn(parola, log.output[0])
        # I8 (12/11): un JSON che non e' un oggetto si dice e vale come illeggibile (prima
        # tornava com'era e il primo `.get` del chiamante cadeva in 500)
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            with self.assertRaises(ValueError):
                _leggi_corpo({"corpo_json": "[1]"}, "p")
        self.assertIn("non_oggetto", log.output[0])
        # regola ferrea 10: tace sul buono e sul vuoto
        for corpo, atteso in (('{"totale_cents": 100}', {"totale_cents": 100}), ("", {}),
                              (None, {})):
            with self.subTest(corpo=corpo):
                with self.assertLogs("core_auto.server", level="DEBUG") as log:
                    fase83_server.logger.debug("ascolto")
                    self.assertEqual(_leggi_corpo({"corpo_json": corpo}, "p"), atteso)
                self.assertEqual([r.getMessage() for r in log.records
                                  if r.levelname in ("WARNING", "ERROR")], [])

    def test_un_punto_dei_soldi_tiene_il_suo_ripiego_ma_lo_dice(self):
        """La prova sul difetto vero (D20): `_corpo_del_pendente` (credito e carta della
        prenotazione in attesa) ripiegava su {} senza una riga nel registro."""
        rec = {"riferimento": "BVIP-F17", "corpo_json": "{rotto"}
        with self.assertLogs("core_auto.server", level="DEBUG") as log:
            fase83_server.logger.debug("ascolto")
            self.assertEqual(fase83_server.RouterHTTP._corpo_del_pendente(rec), {},
                             "il ripiego resta quello di prima")
        avvisi = [r.getMessage() for r in log.records if r.levelname == "WARNING"]
        self.assertTrue(any("corpo_illeggibile" in a and "BVIP-F17" in a for a in avvisi),
                        log.output)


class _PendenteFinto:
    """Il registro dei pendenti ridotto a una sola prenotazione, letta da `info`."""

    def __init__(self, rec):
        self._rec = rec

    def info(self, ref):
        return dict(self._rec) if ref == self._rec.get("riferimento") else None


class _CreditiSpia:
    """Il registro dei crediti che annota chi chiede di liberarli (e puo' esplodere)."""

    def __init__(self, guasto=None):
        self.liberati = []
        self._guasto = guasto

    def libera(self, cid, rif):
        if self._guasto:
            raise self._guasto
        self.liberati.append((cid, rif))


class TestPR312PezzoUnoLeRigheCheIlGiudiceNonVedeva(unittest.TestCase):
    """PR #313 (pezzo 1 della #312), job `caselle` del 13/11 su 41f8d85: 16 righe cambiate in
    fase83 dove un guasto passava inosservato, perche' le loro prove stanno in file che il
    giudice non accende (test_paga_struttura_e2e, test_race_hold_conferma, test_fase199). Qui,
    nel file dedicato, una prova per ognuna: il doppio clic di chi paga in struttura (VA1), il
    credito restituito alla scadenza e ripreso al pagamento tardivo (EN1), il semaforo dei
    controlli che non dice ok su un archivio illeggibile (EN4)."""

    # ── VA1: il doppio clic di chi paga in struttura ridà il link dell'ANTICIPO ─────────
    def _replay(self, modo, link_anticipo):
        r = crea_router(_sistema())
        corpo = {"modo_pagamento": modo} if modo else {}
        r._sys.pagamenti_pendenti = _PendenteFinto(
            {"riferimento": "R-VA1", "stato": "in_attesa", "email": "o@x.it",
             "corpo_json": json.dumps(dict(corpo, anticipo_online_cents=4500,
                                           saldo_in_loco_cents=19500))})
        chieste = []

        def crea_link_anticipo(d):
            chieste.append(d)
            if isinstance(link_anticipo, Exception):
                raise link_anticipo
            return link_anticipo

        r._sys.stripe = types.SimpleNamespace(crea_link_anticipo=crea_link_anticipo)
        esito = r._replay_prenotazione({"riferimento": "R-VA1", "payment_url": "https://totale"})
        return esito, chieste

    def test_VA1_in_struttura_il_doppio_clic_porta_il_link_dell_anticipo(self):
        (s, b), chieste = self._replay("in_struttura", "https://anticipo")
        self.assertEqual(s, 201, b)
        self.assertEqual(b["payment_url"], "https://anticipo", b)
        self.assertEqual([d["anticipo_cents"] for d in chieste], [4500])
        self.assertEqual(b["stato"], "in_attesa_pagamento", b)

    def test_VA1_online_il_doppio_clic_non_chiede_l_anticipo(self):
        # 24/11: senza pagina salvata non si ridà il link appena rifatto (sarebbe una seconda
        # pagina pagabile): 503; e chi paga online non riceve mai una pagina dell'anticipo
        (s, b), chieste = self._replay("", RuntimeError("anticipo chiesto per un online"))
        self.assertEqual((503, "pagamento_non_disponibile"), (s, b.get("errore")), b)
        self.assertNotIn("payment_url", b, b)
        self.assertEqual(chieste, [])

    def test_VA1_senza_link_dell_anticipo_si_risponde_riprova_mai_il_totale(self):
        (s, b), _ = self._replay("in_struttura", None)
        self.assertEqual((s, b), (503, {"errore": "pagamento_non_disponibile", "riprova": True}))

    def test_VA1_stripe_che_esplode_lascia_la_traccia_e_niente_link(self):
        # Il finto porta il vero aiutante statico `_pagina_anticipo` (dal pezzo 5 il link
        # dell'anticipo passa da li'): senza, l'errore sarebbe un AttributeError del finto.
        finto = types.SimpleNamespace(_pagina_anticipo=RouterHTTP._pagina_anticipo,
                                      _sys=types.SimpleNamespace(stripe=types.SimpleNamespace(
            crea_link_anticipo=mock.Mock(side_effect=RuntimeError("stripe giu'")))))
        fuori = {"riferimento": "R-VA1", "payment_url": "https://totale"}
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.assertIs(RouterHTTP._rifai_link_anticipo(finto, fuori, {}), False)
        self.assertIsInstance(reg.records[0].exc_info, tuple, reg.output)
        self.assertIs(reg.records[0].exc_info[0], RuntimeError)
        self.assertEqual(fuori["payment_url"], "https://totale")

    def test_VA1_il_link_rifatto_entra_nella_risposta(self):
        finto = types.SimpleNamespace(_pagina_anticipo=RouterHTTP._pagina_anticipo,
                                      _sys=types.SimpleNamespace(stripe=types.SimpleNamespace(
            crea_link_anticipo=lambda d: "https://anticipo")))
        fuori = {"riferimento": "R-VA1", "payment_url": "https://totale"}
        self.assertIs(RouterHTTP._rifai_link_anticipo(finto, fuori, {}), True)
        self.assertEqual(fuori["payment_url"], "https://anticipo")

    # ── EN1: il credito torna all'ospite alla scadenza, si riprende al pagamento tardivo ──
    def _libera(self, store, corpo):
        r = crea_router(_sistema())
        r._sys.credito_usati = store
        r._libera_credito({"riferimento": "R-EN1", "corpo_json": json.dumps(corpo)})

    def test_EN1_alla_scadenza_il_credito_di_quella_prenotazione_si_libera(self):
        spia = _CreditiSpia()
        self._libera(spia, {"credito_id": "CRED-1", "sconto_credito_cents": 500})
        self.assertEqual(spia.liberati, [("CRED-1", "R-EN1")])

    def test_EN1_un_credito_che_non_e_un_codice_non_si_libera(self):
        for cid in (123, "", None):
            with self.subTest(credito_id=cid):
                spia = _CreditiSpia()
                self._libera(spia, {"credito_id": cid})
                self.assertEqual(spia.liberati, [])

    def test_EN1_un_credito_non_liberato_si_vede_con_la_traccia(self):
        spia = _CreditiSpia(guasto=RuntimeError("archivio crediti giu'"))
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self._libera(spia, {"credito_id": "CRED-1"})
        self.assertIn("credito_non_liberato", reg.output[0])
        self.assertIsInstance(reg.records[0].exc_info, tuple, reg.output)

    def _tardivo(self, rif, modo=""):
        """Hold col credito, scaduto e liberato dallo sweeper (il banco di test_race_hold_conferma)."""
        b = _thc.TestGaraSweeperConferma(methodName="setUp")
        b.setUp()
        self.addCleanup(b.tearDown)
        b._hold_col_credito(rif, modo=modo)
        _thc.sweep_hold_una_passata(b.sys, b.r)
        self.assertFalse(b.reg.usato("CRED-1"))                         # premessa: restituito
        return b

    def test_EN1_tardivo_col_credito_speso_altrove_grida(self):
        b = self._tardivo("EN1-ALTROVE")
        self.assertEqual(b.reg.consuma("CRED-1", "ALTRA"), "nuovo")
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            b.r._conferma_pagamento("EN1-ALTROVE")
        self.assertEqual(b.pp.info("EN1-ALTROVE")["stato"], "pagato")
        self.assertTrue(any("credito_tardivo" in r for r in reg.output), reg.output)

    def test_EN1_tardivo_senza_inventario_non_riprende_il_credito(self):
        for modo in ("", "in_struttura"):
            with self.subTest(modo=modo or "online"):
                b = self._tardivo("EN1-INV-" + (modo or "online"), modo=modo)
                with mock.patch.object(b.sys.inventario, "blocca",
                                       side_effect=RuntimeError("inventario giu'")):
                    b.r._conferma_pagamento("EN1-INV-" + (modo or "online"))
                self.assertFalse(b.reg.usato("CRED-1"),
                                 "stanza non ribloccata: il credito non va ripreso")

    # ── EN4: il semaforo dei controlli non dice ok se un archivio non si legge ──────────
    def test_EN4_ok_solo_senza_violazioni_e_senza_archivi_illeggibili(self):
        import fase199_invarianti
        finto = types.SimpleNamespace(_bunker_auth=lambda h, azione: True,
                                      _data_dir=lambda: ".", _client_ip=lambda h: "x")
        for viol, illeggibili, ok in (({}, ["rotto.db"], False), ({"x": [1]}, [], False),
                                      ({}, [], True)):
            with self.subTest(violazioni=viol, illeggibili=illeggibili):
                rap = {"violazioni": viol, "prenotazioni_lette": 3, "db_illeggibili": illeggibili}
                with mock.patch.object(fase199_invarianti, "scansiona_db", return_value=rap):
                    s, c = RouterHTTP._bunker_invarianti(finto, {}, {})
                self.assertEqual(s, 200, c)
                self.assertIs(c["ok"], ok, c)


class _InventarioDegliStati:
    """L'inventario ridotto a `stato_blocco`, letto da un dizionario chiave -> stato."""

    def __init__(self, stati):
        self._stati = stati

    def stato_blocco(self, chiave):
        return self._stati.get(chiave, "assente")


class _GaranziaCheChiede:
    """La garanzia ridotta al giro orario: tiene la domanda «questa si salta?» e non rilascia."""

    def __init__(self):
        self.salta_se = None

    def auto_rilascia(self, ora_ts=None, dettagli=False, salta_se=None):
        self.salta_se = salta_se
        return []


class _ConnectDeiBonifici:
    """Stripe Connect ridotto alla rilettura di un bonifico: rif -> risposta."""

    def __init__(self, risposte=None):
        self._risposte = risposte or {}

    def bonifico_di(self, acct, rif):
        return self._risposte.get(rif, {"ok": True, "bonifico": None})


class _RigheMaturate:
    """Il registro dei bonifici ridotto alle righe che `elenca` restituisce."""

    def __init__(self, righe):
        self._righe = list(righe)

    def elenca(self, host_id, stato=None):
        return [dict(r) for r in self._righe if stato is None or r.get("stato") == stato]


class _TassiSpia:
    """Il fornitore dei cambi che annota quale coppia di monete gli chiedono."""

    def __init__(self, tasso, eta_ore=1.0):
        self._tasso, self._eta, self.chiesti = tasso, eta_ore, []

    def stato(self):
        return {"eta_ore": self._eta}

    def tasso(self, origine, dest):
        self.chiesti.append((origine, dest))
        return self._tasso


class _ViralCheScala:
    """Il registro del credito referral: scala quanto gli si dice."""

    def __init__(self, scontato):
        self._scontato = scontato

    def usa_credito(self, host_id, cents):
        return {"scontato_cents": self._scontato}


def _rimetti_ambiente(nome, valore):
    if valore is None:
        os.environ.pop(nome, None)
    else:
        os.environ[nome] = valore


class TestPR314PezzoDueLeRigheCheIlGiudiceNonVedeva(unittest.TestCase):
    """PR #314 (pezzo 2 della #312), job `caselle` del 13/11 su eebc33e: 46 righe cambiate in
    fase83 dove un guasto passava inosservato, perche' le loro prove stanno in file che il
    giudice non accende (test_paga_struttura_e2e, test_regali_non_superano_la_commissione,
    test_ritenuta, test_debt_status, test_bunker_scaglioni_prove). Qui, nel file dedicato, una
    prova per ognuna; dove serve il sistema vero si monta il banco di quei file."""

    def _banco_di(self, classe):
        """Il banco di un altro file di prova, montato e smontato da questa prova."""
        classe.setUpClass()
        self.addCleanup(classe.tearDownClass)
        b = classe(methodName="setUp")
        self.addCleanup(b.doCleanups)
        try:
            b.setUp()
        except BaseException:
            # un banco montato a meta' (cartelle, variabili d'ambiente) non resta ai test dopo;
            # l'errore che si vede e' quello del setUp, non quello della pulizia
            with contextlib.suppress(Exception):
                b.tearDown()
            raise
        self.addCleanup(b.tearDown)
        return b

    # ── DA4: nel dossier le altre monete hanno righe loro, gli euro restano in testa ────
    def test_DA4_il_dossier_scrive_le_altre_monete_e_non_ripete_gli_euro(self):
        self.addCleanup(_rimetti_ambiente, "UPLOAD_DIR", os.environ.get("UPLOAD_DIR"))
        b = self._banco_di(_tbs.TestDossierLegale)
        hid, _tk = b.host()
        b.invecchia(hid, 0)
        vero = b.sis.pagamenti_pendenti.aggrega_costi_tecnici

        def con_due_monete():
            out = vero()
            out["per_valuta"] = {
                "EUR": {"incassate_cents": 900, "perdite_cents": 0, "conteggio": 1},
                "USD": {"incassate_cents": 1250, "perdite_cents": 40, "conteggio": 1}}
            return out

        b.sis.pagamenti_pendenti.aggrega_costi_tecnici = con_due_monete
        s, d = b.g("GET", "/api/bunker/export_legale", None, b.bunker(), {"formato": "csv"})
        self.assertEqual(s, 200, d)
        righe = d["contenuto"].splitlines()
        for voce, coda in (("tariffa_tecnica_incassata_USD", ",1250,12.50"),
                           ("tariffa_tecnica_non_incassata_USD", ",40,0.40")):
            with self.subTest(voce):
                riga = [r for r in righe if r.startswith(voce + ",")]
                self.assertEqual(len(riga), 1, "voce assente: %s" % voce)
                self.assertTrue(riga[0].endswith(coda), riga[0])
        self.assertEqual([r for r in righe if r.startswith("tariffa_tecnica_incassata_EUR")], [],
                         "gli euro hanno gia' la loro riga in testa")

    # ── VA3: la riga del rimborso disposto dall'admin porta la moneta della prenotazione ──
    def test_VA3_la_riga_del_rimborso_admin_e_nella_moneta_della_prenotazione(self):
        b = self._banco_di(_tarm.TestIlRimborsoARRIVADavveroAllOspite)
        rif, idem = b._prenota_e_paga("2026-09-14", "2026-09-16")
        vero = b.r._corpo_del_pendente
        b.r._corpo_del_pendente = lambda rec: dict(vero(rec), valuta="USD")
        s, res = b.g("POST", "/api/admin/rimborso",
                     {"alloggio_id": "casa", "check_in": "2026-09-14", "check_out": "2026-09-16",
                      "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(s, 200, res)
        righe = [m for m in b.sys.finanza.movimenti(rif) if m["tipo"] == "rimborso"]
        self.assertEqual([m["valuta"] for m in righe], ["USD"], righe)

    # ── VA6 e SF1: la riga del bonifico dell'host che manca grida, quella scritta tace ──
    def test_VA6_la_riga_del_bonifico_grida_solo_quando_non_e_scritta(self):
        for esito, grida in ((False, True), (True, False), (None, False)):
            with self.subTest(esito=esito):
                with mock.patch.object(fase83_server.logger, "error") as err:
                    RouterHTTP._riga_payout_scritta(esito, "R-VA6")
                self.assertIs(err.called, grida)
                if grida:
                    self.assertIn("riga_payout_non_scritta", err.call_args[0][0])

    # ── VA4 + FB1: la ritenuta scritta nel giornale e non ancora tolta dal bonifico ─────
    # (dal pezzo 5 lo dice il registro dei bonifici, `ritenuta_trattenuta`, non l'importo)
    _RITENUTA = {"tipo": "ritenuta", "causale": "ritenuta d'acconto", "importo_cents": 2000}

    def _ritenuta(self, movimenti, minori, esito_trattieni=True, gia_tolta=0):
        tolte = []

        def trattieni_ritenuta(rif, cents):
            tolte.append((rif, cents))
            return esito_trattieni

        fc = types.SimpleNamespace(movimenti=lambda rif: [dict(m) for m in movimenti])
        pd = types.SimpleNamespace(info=lambda rif: None if minori is None else {"minori": minori},
                                   ritenuta_trattenuta=lambda rif: gia_tolta,
                                   trattieni_ritenuta=trattieni_ritenuta)
        RouterHTTP._completa_ritenuta(fc, pd, "R-VA4")
        return tolte

    def test_VA4_la_ritenuta_non_ancora_tolta_si_toglie_per_l_importo_della_riga(self):
        altra = {"tipo": "commissione", "causale": "commissione", "importo_cents": 9999}
        self.assertEqual(self._ritenuta([altra, self._RITENUTA], 10000), [("R-VA4", 2000)])

    def test_VA4_la_ritenuta_gia_tolta_non_si_toglie_due_volte(self):
        self.assertEqual(self._ritenuta([self._RITENUTA], 8000, gia_tolta=2000), [])

    def test_VA4_senza_riga_o_senza_bonifico_non_si_tocca_niente(self):
        for nome, movimenti, minori in (("bonifico assente", [self._RITENUTA], None),
                                        ("nessuna riga", [], 10000)):
            with self.subTest(nome):
                self.assertEqual(self._ritenuta(movimenti, minori), [])

    def test_VA4_il_registro_che_non_si_aggiorna_solleva(self):
        with self.assertRaises(RuntimeError):
            self._ritenuta([self._RITENUTA], 10000, esito_trattieni=False)

    # ── PR4: i debiti si riscuotono quando nessun bonifico e' forse partito ─────────────
    def test_PR4_senza_bonifici_partiti_il_debito_si_riscuote_prima_di_pagare(self):
        b = self._banco_di(_tds.TestDebtStatus)
        b._pubblica("casa-a")
        b._debito_diretto(cents=2550)
        a = b._book_paga("casa-a", giorni=30)
        netto = b.pd.info(a["riferimento"])["minori"]
        with mock.patch.object(fase83_server.logger, "error") as err:
            with nella_finestra(b.sis, a["voucher_token"]):
                s, c = b.g("POST", "/api/garanzia/conferma", {"voucher_token": a["voucher_token"]})
        self.assertEqual(s, 200, c)
        self.assertEqual(b.fcn.transfers[-1][1], netto - 2550)
        self.assertEqual(b.fc.debiti_host(b.hid, stato="aperto"), [])
        self.assertNotIn("bonifico_forse_gia_partito", str(err.call_args_list))

    def test_PR4_la_penale_dell_host_guarda_i_bonifici_dell_host_giusto(self):
        b = self._banco_di(_tds.TestDebtStatus)
        b._pubblica("casa-a")
        b._pubblica("casa-b")
        x = b._book_paga("casa-a", giorni=30)
        y = b._book_paga("casa-b", giorni=40)
        visti = []
        vero = fase83_server._payout_per_penale

        def spia(sistema, host_id):
            visti.append(host_id)
            return vero(sistema, host_id)

        pp = b.sis.pagamenti_pendenti
        with mock.patch.object(fase83_server, "_payout_per_penale", spia):
            b.r._host_cancella_sotto_chiave(x["riferimento"], None, "H-DATO", pp)
            b.r._host_cancella_sotto_chiave(y["riferimento"], None, "", pp)
        self.assertEqual(visti, ["H-DATO", b.hid],
                         "conta l'host passato; senza, quello della prenotazione")

    # ── VA2: la cancellazione dell'ospite rimasta a meta' ───────────────────────────────
    _PAGATA = {"riferimento": "R-VA2", "stato": "pagato", "idem_key": "idem-1"}

    def _a_meta(self, rec, stati):
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(pagamenti_pendenti=_PendenteFinto(rec),
                                       inventario=_InventarioDegliStati(stati))
        return r._cancellazione_ospite_a_meta("R-VA2")

    def test_VA2_pagata_con_le_date_liberate_e_senza_reblock_e_a_meta(self):
        for reblock in ("assente", "rilasciato"):
            with self.subTest(reblock=reblock):
                self.assertIs(self._a_meta(self._PAGATA, {"idem-1": "rilasciato",
                                                          "reblock:R-VA2": reblock}), True)

    def test_VA2_quando_non_e_una_cancellazione_a_meta(self):
        liberate = {"idem-1": "rilasciato"}
        casi = (("prenotazione assente", {"riferimento": "ALTRA"}, liberate),
                ("gia' rimborsata", dict(self._PAGATA, stato="rimborsato"), liberate),
                ("senza chiave del blocco", dict(self._PAGATA, idem_key=""), {"": "rilasciato"}),
                ("date ancora prese", self._PAGATA, {"idem-1": "occupato"}),
                ("date mai bloccate", self._PAGATA, {"idem-1": "assente"}),
                ("pagamento tardivo col reblock vivo", self._PAGATA,
                 dict(liberate, **{"reblock:R-VA2": "occupato"})))
        for nome, rec, stati in casi:
            with self.subTest(nome):
                self.assertIs(self._a_meta(rec, stati), False)

    def test_VA2_il_giro_orario_non_rilascia_la_garanzia_di_una_cancellazione_a_meta(self):
        gz = _GaranziaCheChiede()
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(garanzia=gz, pagamenti_pendenti=_PendenteFinto(self._PAGATA))
        r._cancellazione_ospite_a_meta = lambda rif: True
        r._sblocca_garanzie_scadute(ora_ts=0)
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.assertIs(gz.salta_se("R-VA2"), True)
        self.assertIn("cancellazione_a_meta", reg.output[0])
        r._cancellazione_ospite_a_meta = lambda rif: False
        self.assertIs(gz.salta_se("R-VA2"), False)

    def _cancellazione_con(self, esiti, pagata=True):
        """Il banco della paga in struttura: una prenotazione online cancellata con l'inventario
        che risponde `esiti` (uno per chiamata a `rilascia`). Torna la risposta, il `ripresa`
        che la coda ha ricevuto e quante volte si e' chiesto di liberare le date."""
        b = self._banco_di(_tps.TestPagaStrutturaE2E)
        if pagata:
            bk = b._online_pagata()
        else:
            oggi = datetime.date.today()
            b.g("POST", "/api/host/disponibilita_range",
                {"alloggio_id": "casa", "da": (oggi + datetime.timedelta(days=10)).isoformat(),
                 "a": (oggi + datetime.timedelta(days=14)).isoformat(), "unita_totali": 2,
                 "prezzo_netto_cents": 30000}, {"X-Host-Token": b.tok})
            _, bk = b._prenota((oggi + datetime.timedelta(days=10)).isoformat(),
                               (oggi + datetime.timedelta(days=12)).isoformat())
        viste = []
        coda = b.r._cancella_prenotazione_coda

        def spia(v, rif, giorni, fatto):
            viste.append(fatto["ripresa"])
            return coda(v, rif, giorni, fatto)

        b.r._cancella_prenotazione_coda = spia
        with mock.patch.object(b.sys.inventario, "rilascia", side_effect=list(esiti)) as ril:
            s, c = b._cancella(bk)
        return s, c, viste, ril.call_count

    _LIBERATE_ORA = EsitoPrenotazione(True, "")
    _GIA_LIBERATE = EsitoPrenotazione(True, "", idempotente=True)

    def test_VA2_la_cancellazione_normale_non_e_una_ripresa(self):
        s, c, viste, chiamate = self._cancellazione_con([self._LIBERATE_ORA])
        self.assertEqual((s, c["stato"]), (200, "cancellata"), c)
        self.assertEqual((viste, chiamate), ([False], 1))

    def test_VA2_un_esito_senza_il_segno_di_replay_non_e_un_replay(self):
        for pagata in (True, False):
            with self.subTest(pagata=pagata):
                s, c, viste, chiamate = self._cancellazione_con(
                    [types.SimpleNamespace(ok=True)], pagata=pagata)
                self.assertEqual((s, c["stato"]), (200, "cancellata"), c)
                self.assertEqual((viste, chiamate), ([False], 1))

    def test_VA2_date_gia_liberate_su_una_pagata_si_finisce_come_ripresa(self):
        casi = (("niente reblock da liberare", EsitoPrenotazione(False, "blocco_inesistente"), True),
                ("reblock liberato adesso: pagamento tardivo", self._LIBERATE_ORA, False),
                ("reblock gia' liberato", self._GIA_LIBERATE, True),
                ("esito muto", types.SimpleNamespace(), True),
                ("esito senza il segno di replay", types.SimpleNamespace(ok=True), False))
        for nome, e2, ripresa in casi:
            with self.subTest(nome):
                s, c, viste, chiamate = self._cancellazione_con([self._GIA_LIBERATE, e2])
                self.assertEqual((s, c["stato"]), (200, "cancellata"), c)
                self.assertEqual((viste, chiamate), ([ripresa], 2))

    def test_VA2_il_reblock_che_esplode_risponde_riprova_con_la_traccia(self):
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            s, c, viste, _ = self._cancellazione_con([self._GIA_LIBERATE,
                                                      RuntimeError("inventario giu'")])
        self.assertEqual((s, c), (503, {"errore": "service_unavailable"}))
        self.assertEqual(viste, [])
        rec = [x for x in reg.records if "rilascio reblock esploso" in x.getMessage()]
        self.assertEqual(len(rec), 1, reg.output)
        self.assertIsInstance(rec[0].exc_info, tuple)
        self.assertIs(rec[0].exc_info[0], RuntimeError)

    def _credito_della_coda(self, ripresa, senza_incasso):
        r = RouterHTTP.__new__(RouterHTTP)
        chiesti = []

        def credito(trattenuto, valuta="EUR"):
            chiesti.append(trattenuto)
            return 0, ""

        r._credito_anti_rimpianto = credito
        fatto = {"r": {"rimborso_cents": 0, "trattenuto_cents": 1000, "politica": "moderata"},
                 "pagato_davvero": False, "tassa": 0, "senza_incasso": senza_incasso,
                 "tratt_originale": 1000, "rimborso_totale": 0, "ripresa": ripresa}
        s, _c = r._cancella_prenotazione_coda({"valuta": "EUR"}, "R-VA2", 10, fatto)
        self.assertEqual(s, 200)
        return chiesti

    def test_VA2_la_ripresa_non_conia_un_secondo_credito_viaggio(self):
        for ripresa, senza_incasso, atteso in ((True, False, 0), (False, True, 0),
                                               (False, False, 1000)):
            with self.subTest(ripresa=ripresa, senza_incasso=senza_incasso):
                self.assertEqual(self._credito_della_coda(ripresa, senza_incasso), [atteso])

    # ── DA3: lo sconto della commissione si scrive nella moneta dell'annuncio ───────────
    def test_DA3_lo_sconto_della_commissione_e_nella_moneta_dell_annuncio(self):
        b = self._banco_di(_trg.TestIRegaliNonSuperanoLaCommissione)
        fc = b._con_giornale()
        b._annuncio_in_yen(1700, _trg._TassiFinti(170))
        b._conferma()
        self.assertEqual(b._sconti_scritti(fc), [(1700, "JPY")])

    # ── DA2: il credito referral (in euro) vale al cambio buono ─────────────────────────
    def _valore(self, tassi):
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(tassi=tassi, config=types.SimpleNamespace(valuta="GBP"))
        return r._valore_del_credito({"valuta": "USD"})

    def test_DA2_il_credito_vale_al_cambio_dalla_moneta_d_incasso(self):
        t = _TassiSpia(1.25)
        self.assertEqual(self._valore(t), Decimal("1.25"))
        self.assertEqual(t.chiesti, [("GBP", "USD")])

    def test_DA2_il_cambio_di_48_ore_vale_quello_piu_vecchio_no(self):
        self.assertEqual(self._valore(_TassiSpia(1.25, eta_ore=48)), Decimal("1.25"))
        for eta in (None, 48.5, 49):
            with self.subTest(eta=eta):
                self.assertIsNone(self._valore(_TassiSpia(1.25, eta_ore=eta)))

    def test_DA2_un_tasso_zero_non_e_un_cambio(self):
        self.assertIsNone(self._valore(_TassiSpia(0)))

    def _credito_host(self, scontato):
        r = RouterHTTP.__new__(RouterHTTP)
        payout = _trg._PayoutFinto()
        r._sys = types.SimpleNamespace(viral=_ViralCheScala(scontato), payout=payout, config=None)
        return r._applica_credito_host("R-DA2", "host1", 1000, {"valuta": "EUR"}), payout.aumenti

    def test_DA2_il_credito_sull_annuncio_in_euro_si_scala_e_alza_il_bonifico(self):
        self.assertEqual(self._credito_host(300), (300, [300]))

    def test_DA2_niente_credito_scalato_niente_aumento(self):
        self.assertEqual(self._credito_host(0), (0, []))

    # ── PR4: la penale non si compensa su un bonifico forse gia' uscito ─────────────────
    def test_PR4_un_bonifico_trovato_o_illeggibile_conta_come_partito(self):
        pd = _RigheMaturate([{"prenotazione_id": "A", "stato": "maturato"}])
        for risposta, partito in (({"ok": True, "bonifico": {"id": "tr_1"}}, True),
                                  ({"ok": True, "bonifico": None}, False),
                                  ({"ok": False, "motivo": "rete"}, True)):
            with self.subTest(risposta=risposta):
                self.assertIs(fase83_server._bonifici_forse_partiti(
                    _ConnectDeiBonifici({"A": risposta}), "acct_1", "H", pd), partito)

    def _sistema_della_penale(self, **parti):
        sistema = types.SimpleNamespace(
            payout=_RigheMaturate([{"prenotazione_id": "A", "stato": "maturato"}]),
            connect=_ConnectDeiBonifici({"A": {"ok": True, "bonifico": {"id": "tr_1"}}}),
            registro_host=types.SimpleNamespace(info_host=lambda h: {"stripe_account_id": "acct_1"}))
        for nome, valore in parti.items():
            setattr(sistema, nome, valore)
        return sistema

    def test_PR4_un_bonifico_forse_partito_mette_tutta_la_penale_a_debito(self):
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            out = fase83_server._payout_per_penale(self._sistema_della_penale(), "H")
        self.assertIsInstance(out, fase83_server._NessunaRigaDaCompensare)
        self.assertIn("bonifico_forse_gia_partito", reg.output[0])

    def test_PR4_senza_bonifici_partiti_la_penale_compensa_sul_registro(self):
        for nome, parti in (("nessun bonifico su Stripe", {"connect": _ConnectDeiBonifici()}),
                            ("host senza conto", {"registro_host": types.SimpleNamespace(
                                info_host=lambda h: None)})):
            with self.subTest(nome):
                s = self._sistema_della_penale(**parti)
                self.assertIs(fase83_server._payout_per_penale(s, "H"), s.payout)

    def test_PR4_senza_una_delle_tre_parti_si_torna_il_registro_com_e(self):
        for nome in ("payout", "connect", "registro_host"):
            with self.subTest(manca=nome):
                s = self._sistema_della_penale(**{nome: None})
                self.assertIs(fase83_server._payout_per_penale(s, "H"), s.payout)

    def test_PR4_la_lettura_che_esplode_lascia_la_traccia_e_va_tutta_a_debito(self):
        def esplode(acct, rif):
            raise RuntimeError("stripe giu'")

        s = self._sistema_della_penale(connect=types.SimpleNamespace(bonifico_di=esplode))
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            out = fase83_server._payout_per_penale(s, "H")
        self.assertIsInstance(out, fase83_server._NessunaRigaDaCompensare)
        avvisi = [x for x in reg.records if x.levelname == "WARNING"]
        self.assertEqual(len(avvisi), 1, reg.output)
        self.assertIsInstance(avvisi[0].exc_info, tuple)
        self.assertIs(avvisi[0].exc_info[0], RuntimeError)

    def test_PR4_l_host_della_penale_non_scrive_righe_finte_nel_registro(self):
        """CodeQL py/log-injection sulla PR #314 (fase83 `_payout_per_penale`): l'host_id
        finiva nel registro com'era, e un a-capo dentro inventava una riga nuova."""
        finto = "H-7\nPENALE COMPENSATA | HOST_ID: nessuno"

        def esplode(acct, rif):
            raise RuntimeError("stripe giu'")

        for nome, parti in (("bonifico forse partito", {}),
                            ("lettura esplosa", {"connect": types.SimpleNamespace(bonifico_di=esplode)})):
            with self.subTest(nome):
                with self.assertLogs("core_auto.server", level="WARNING") as reg:
                    fase83_server._payout_per_penale(self._sistema_della_penale(**parti), finto)
                self.assertEqual([x.getMessage() for x in reg.records if "\n" in x.getMessage()],
                                 [], "un a-capo dell'host_id e' arrivato nel registro")
                self.assertTrue(all("H-7" in x.getMessage() for x in reg.records), reg.output)

    def test_PR4_lo_sweeper_rilegge_i_bonifici_dell_host_della_prenotazione(self):
        visti, penali = [], []

        def processa_penale(**k):
            penali.append(k)
            return {"nota": "ND-1"}

        def payout_per_penale(sistema, host_id):
            visti.append(host_id)
            return "REGISTRO"

        sistema = types.SimpleNamespace(finanza=types.SimpleNamespace(processa_penale=processa_penale))
        rec = {"riferimento": "R-PR4", "host_id": "H-7",
               "corpo_json": json.dumps({"penale_host_cents": 1500, "totale_cents": 10000,
                                         "valuta": "EUR"})}
        with mock.patch.object(fase83_server, "_cancellazione_host_a_meta", return_value=False), \
                mock.patch.object(fase83_server, "_penale_finita", return_value=False), \
                mock.patch.object(fase83_server, "_payout_per_penale", payout_per_penale):
            fase83_server._riprendi_cancellazione_host(sistema, None, rec)
        self.assertEqual(visti, ["H-7"])
        self.assertEqual([p["payout"] for p in penali], ["REGISTRO"])


class TestPR315PezzoTreLeRigheCheIlGiudiceNonVedeva(unittest.TestCase):
    """PR #315 (pezzo 3 della #312), job `caselle` del 14/11 su bb014a7: 35 righe cambiate in
    fase83 dove un guasto passava inosservato, perche' le loro prove stanno in file che il
    giudice non accende (test_blocco_carta, test_race_hold_conferma,
    test_regali_non_superano_la_commissione). Qui, nel file dedicato: le stesse prove eseguite
    sul loro banco (una sola fonte, nessuna copia che invecchia) e, dove nessuna prova guardava,
    una prova nuova."""

    _banco_di = TestPR314PezzoDueLeRigheCheIlGiudiceNonVedeva._banco_di

    # ── i banchi degli altri file, con le loro prove ──────────────────────────────────────
    def test_Vd_RV2_RV3_Vb_credito_e_premio_sul_blocco_della_carta(self):
        for nome in ("test_Vd_rimborso_totale_il_credito_dell_ospite_torna",
                     "test_Vb_il_premio_al_referente_scatta_all_incasso_del_blocco",
                     "test_RV2_il_credito_non_si_scala_due_volte_se_il_giro_si_ripete",
                     "test_RV3_rimborso_totale_il_credito_torna_una_volta_sola"):
            with self.subTest(nome):
                b = self._banco_di(_tbc.TestAFineFinestraSiIncassa)
                getattr(b, nome)()

    def test_PR6_Va_Ve_il_tardivo_interrotto_si_finisce(self):
        for nome in ("test_PR6_pagamento_tardivo_interrotto_si_finisce_al_ritentativo",
                     "test_PR6_in_struttura_interrotto_al_riblocco_si_finisce_al_ritentativo",
                     "test_PR6_morto_dopo_il_bonifico_il_ritentativo_apre_la_garanzia",
                     "test_PR6_il_ritentativo_non_riscrive_un_bonifico_gia_scritto",
                     "test_Va_tardivo_col_blocco_sulla_carta_il_bonifico_resta_in_attesa",
                     "test_Ve_sweeper_morto_dopo_scadi_il_giro_dopo_finisce",
                     "test_Ve_un_tardivo_dopo_la_morte_dello_sweeper_non_viene_disfatto"):
            with self.subTest(nome):
                b = self._banco_di(_thc.TestGaraSweeperConferma)
                getattr(b, nome)()

    def test_RV3_il_credito_reso_torna_nella_sua_moneta(self):
        self._banco_di(_trg.TestIRegaliNonSuperanoLaCommissione) \
            .test_RV3_il_credito_reso_torna_nella_sua_moneta()

    # ── prove nuove: righe che nessuna prova guardava ─────────────────────────────────────
    def test_PR6_il_ritentativo_di_un_pagamento_in_tempo_non_rifa_il_giro_tardivo(self):
        """Il segno del tardivo vale SOLO se acceso: un webhook ripetuto su un pagamento in
        tempo non deve liberare il blocco della stanza per ribloccarla con un'altra chiave."""
        b = self._banco_di(_thc.TestGaraSweeperConferma)
        e = b.sys.inventario.blocca("casa-race", _thc.CI, _thc.CO, idem_key="hold_R315")
        self.assertTrue(e.ok, getattr(e, "errore", ""))
        b.pp.registra("R315", alloggio_id="casa-race", check_in=_thc.CI, check_out=_thc.CO,
                      idem_key="hold_R315", scadenza_ts=int(time.time()) + 600)
        b.r._conferma_pagamento("R315")
        self.assertEqual(b.pp.info("R315")["stato"], "pagato")             # premessa
        b.r._conferma_pagamento("R315")                                    # Stripe ritenta
        self.assertEqual(b.pp.info("R315")["idem_key"], "hold_R315", "chiave della stanza cambiata")
        self.assertEqual(b.sys.inventario.stato_blocco("hold_R315"), "occupato",
                         "il ritentativo ha liberato la stanza di chi ha pagato in tempo")
        self.assertIsNone(b._segno("R315"), "un pagamento in tempo trattato da tardivo")

    def test_Va_tardivo_senza_niente_da_versare_non_scrive_un_bonifico_vuoto(self):
        b = self._banco_di(_thc.TestGaraSweeperConferma)
        b._scaduto_con_corpo("R315Z", {"host_id": "h_race", "netto_host_cents": 0,
                                       "valuta": "EUR"})
        b.r._conferma_pagamento("R315Z")
        self.assertEqual(b.pp.info("R315Z")["stato"], "pagato")            # premessa
        self.assertIsNone(b.sys.payout.info("R315Z"), "bonifico da zero scritto all'host")

    class _Inv:
        """Inventario finto: dice lo stato del blocco vecchio e annota cosa gli si chiede."""

        def __init__(self, stato=None, guasto=False):
            self.rilasci, self.blocchi, self._guasto = [], [], guasto
            if stato is not None:
                self.stato_blocco = lambda chiave: stato

        def rilascia(self, alloggio_id, check_in, check_out, *, idem_key):
            self.rilasci.append((alloggio_id, check_in, check_out, idem_key))

        def blocca(self, alloggio_id, check_in, check_out, *, idem_key, origine):
            if self._guasto:
                raise RuntimeError("inventario guasto")
            self.blocchi.append((alloggio_id, idem_key, origine))
            return types.SimpleNamespace(ok=True)

    def test_Ve_si_libera_solo_il_blocco_ancora_occupato_di_questa_prenotazione(self):
        rec = {"alloggio_id": "casa", "check_in": "2027-01-01", "check_out": "2027-01-03"}
        for vecchio, stato, liberato in (("hold_R", "occupato", True),
                                         ("hold_R", "rilasciato", False),
                                         ("hold_R", "assente", False),
                                         ("hold_R", None, False),        # senza stato_blocco
                                         ("", "occupato", False),
                                         (None, "occupato", False),
                                         ("reblock:R", "occupato", False)):  # e' gia' la nuova
            with self.subTest(vecchio=vecchio, stato=stato):
                inv = self._Inv(stato)
                r = dict(rec) if vecchio is None else dict(rec, idem_key=vecchio)
                esito = RouterHTTP._riblocca_tardivo(inv, r, "reblock:R", "pagamento_tardivo")
                self.assertIs(getattr(esito, "ok", None), True)
                self.assertEqual(inv.rilasci, [("casa", "2027-01-01", "2027-01-03", "hold_R")]
                                 if liberato else [])
                self.assertEqual(inv.blocchi, [("casa", "reblock:R", "pagamento_tardivo")])
        self.assertIsNone(RouterHTTP._riblocca_tardivo(None, rec, "reblock:R", "x"))
        self.assertIsNone(RouterHTTP._riblocca_tardivo(self._Inv("occupato", guasto=True),
                                                       dict(rec, idem_key="hold_R"),
                                                       "reblock:R", "x"))

    def test_RV3_senza_cambio_il_grido_dice_quanto_e_in_che_moneta(self):
        b = self._banco_di(_trg.TestIRegaliNonSuperanoLaCommissione)
        fc = b._con_giornale()
        b._annuncio_in_yen(1700, _trg._TassiFinti(170))
        b._conferma()
        b.sys.tassi = _trg._TassiFinti(None)
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = b.sys
        yen, euro = r._fmt_importo(1700, "JPY"), r._fmt_importo(1700, "EUR")
        self.assertNotEqual(yen, euro, "premessa: le due monete si scrivono diverse")
        with self.assertLogs("core_auto", level="ERROR") as reg:
            b._rendi_yen(fc)
        gridi = [x.getMessage() for x in reg.records if "credito_non_reso" in x.getMessage()]
        self.assertEqual(len(gridi), 1, reg.output)
        self.assertIn("cambio non disponibile", gridi[0])
        self.assertIn(yen, gridi[0], "lo sconto da rendere a mano va scritto nella sua moneta")

    def test_RV2_la_riga_dello_sconto_gia_scritta_ferma_un_secondo_sconto(self):
        """D19: la prima difesa contro lo sconto doppio e' la commissione gia' regalata
        (`_commissione_regalabile`); la seconda e' la riga `sconto_commissione` gia' nel
        giornale. Qui la prima si toglie a mano (regalabile sempre 500) e si guarda la seconda
        da sola, nelle due direzioni: riga scritta -> nessuno sconto; riga assente o giornale
        spento -> lo sconto si fa."""
        for finanza, scritta, scontato in ((True, True, False), (True, False, True),
                                           (False, None, True)):
            with self.subTest(finanza=finanza, scritta=scritta):
                r = RouterHTTP.__new__(RouterHTTP)
                r._sys = types.SimpleNamespace(finanza=types.SimpleNamespace(
                    esiste_evento=lambda e, s=scritta: s and e == "sconto_commissione:R-315S")
                    if finanza else None)
                applicati, righe = [], []
                r._commissione_regalabile = lambda dj: 500
                r._applica_credito_host = lambda *a, _a=applicati: _a.append(a) or 120
                r._giornale = lambda _r=righe, **k: _r.append(k)
                r._credito_host_al_pagamento("R-315S", {"host_id": "H-315", "corpo_json": "{}"})
                self.assertEqual(len(applicati), 1 if scontato else 0, applicati)
                self.assertEqual([(k["evento_id"], k["importo_cents"], k["soggetto"], k["valuta"])
                                  for k in righe],
                                 [("sconto_commissione:R-315S", 120, "host:H-315", "EUR")]
                                 if scontato else [])

    def test_RV3_il_grido_del_credito_non_reso_non_scrive_righe_finte_nel_registro(self):
        """PROTON, compito 24 (14/11): nel grido «credito_non_reso» l'host (dal giornale) e la
        moneta (dal corpo salvato della richiesta) entravano nudi nel registro, come l'host di
        #236/#237 nel pezzo 2: un a-capo dentro fabbrica una riga nuova che il Guardiano legge."""
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(
            viral=None, pagamenti_pendenti=types.SimpleNamespace(
                info=lambda rif: {"corpo_json": json.dumps({"valuta": "EUR\nVALUTA FINTA"})}))
        fc = types.SimpleNamespace(movimenti=lambda rif: [
            {"tipo": "sconto_commissione", "soggetto": "host:H-1\nCREDITO FINTO",
             "importo_cents": 100}])
        with self.assertLogs("core_auto", level="ERROR") as reg:
            r._rendi_credito_referral("R-315L", fc)
        gridi = [x.getMessage() for x in reg.records]
        self.assertEqual(len(gridi), 1, reg.output)
        self.assertIn("cambio non disponibile", gridi[0], "premessa: il ramo del grido col cambio")
        self.assertNotIn("\n", gridi[0], "un a-capo da fuori e' arrivato nel registro")
        self.assertIn("H-1\\nCREDITO FINTO", gridi[0], "l'host si deve ancora leggere")
        self.assertIn("VALUTA FINTA", gridi[0])

    def test_RV3_lo_sconto_del_credito_non_scrive_righe_finte_nel_registro(self):
        """Revisione differenziale del pezzo 3 (14/11), variante del grido qui sopra: in
        `_applica_credito_host` l'host entrava nudo in tre righe del registro (niente cambio,
        credito perso, credito scalato). L'host_id non nasce solo «h_» + esadecimale (fase88):
        con la chiave dell'operatore `_host_pubblica` lo prende dal corpo della richiesta, e
        l'import degli annunci (fase77) lo prende dal file (PROTON, compito 25): un a-capo nel
        mezzo arriva fin qui. Qui lo si costruisce a mano, una riga alla volta."""
        host = "h_1\nCREDITO FINTO"
        for marca, valore, aumentato in (("cambio_non_disponibile", None, None),
                                         ("CREDITO REFERRAL PERSO", 1, False),
                                         ("Credito referral scalato", 1, True)):
            with self.subTest(marca=marca):
                r = RouterHTTP.__new__(RouterHTTP)
                r._sys = types.SimpleNamespace(
                    viral=types.SimpleNamespace(usa_credito=lambda h, c: {"scontato_cents": 50}),
                    payout=types.SimpleNamespace(aumenta_payout=lambda rif, c, _a=aumentato: _a))
                r._valore_del_credito = lambda corpo, _v=valore: _v
                with self.assertLogs("core_auto", level="INFO") as reg:
                    r._applica_credito_host("R-315H", host, 500, {})
                gridi = [x.getMessage() for x in reg.records if marca in x.getMessage()]
                self.assertEqual(len(gridi), 1, reg.output)
                self.assertNotIn("\n", gridi[0], "un a-capo da fuori e' arrivato nel registro")
                self.assertIn("h_1\\nCREDITO FINTO", gridi[0], "l'host si deve ancora leggere")

    def test_RV3_un_guasto_nel_rendere_il_credito_grida_con_la_sua_causa(self):
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace()

        class _Guasto(Exception):
            pass

        def movimenti(rif):
            raise _Guasto("giornale illeggibile")
        with self.assertLogs("core_auto", level="ERROR") as reg:
            r._rendi_credito_referral("R-315G", types.SimpleNamespace(movimenti=movimenti))
        self.assertEqual(len(reg.records), 1, reg.output)
        self.assertIn("credito_non_reso", reg.records[0].getMessage())
        self.assertIsNotNone(reg.records[0].exc_info, "il grido ha perso la sua causa")
        # PROTON (compito 25, G36): con exc_info=False la riga sotto esplodeva (TypeError) invece
        # di fallire: il guasto era preso per errore, non per asserzione.
        self.assertIsInstance(reg.records[0].exc_info, tuple, "il grido ha perso la sua causa")
        self.assertIs(reg.records[0].exc_info[0], _Guasto)

    # ── la famiglia dell'host nel registro (14/11, «autorizzato tutta la famiglia») ─────
    # La guardia di tutta la famiglia e' strutturale (test_pipeline_ci,
    # TestIlCodiceDellHostNonEntraNudoNelRegistro). Qui i tre gridi che il giudice vede per
    # le righe toccate: la causa (exc_info) e i «-» al posto dei campi vuoti.

    class _GuastoVies(Exception):
        pass

    def _router_vies(self, vies):
        registrati = []
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(vies=vies, registro_host=types.SimpleNamespace(
            info_host=lambda h: {"partita_iva": "IT01234567890", "paese": "IT"},
            registra_verifica_piva=lambda *a: registrati.append(a)))
        return r, registrati

    def test_VIES_un_guasto_grida_con_la_sua_causa_e_la_riga_dice_cosa_manca(self):
        def vies(numero, paese):
            raise self._GuastoVies("VIES irraggiungibile")
        r, registrati = self._router_vies(vies)
        with self.assertLogs("core_auto", level="WARNING") as reg:
            self.assertEqual(r._verifica_partita_iva("h_1\nRIGA FINTA"), "errore")
        gridi = [x for x in reg.records if x.levelno == logging.ERROR]
        self.assertEqual(len(gridi), 1, reg.output)
        self.assertIsInstance(gridi[0].exc_info, tuple, "il grido del VIES ha perso la causa")
        self.assertIs(gridi[0].exc_info[0], self._GuastoVies)
        riga = [x.getMessage() for x in reg.records if "PARTITA IVA AL VIES" in x.getMessage()]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("| PROVA: - |", riga[0])
        self.assertIn("| MOTIVO: eccezione", riga[0])
        for m in [x.getMessage() for x in reg.records]:
            self.assertNotIn("\n", m, "un a-capo dell'host e' arrivato nel registro")
        self.assertIn("h_1\\nRIGA FINTA", riga[0])
        self.assertEqual([a[2] for a in registrati], ["errore"])

    def test_VIES_la_riga_scrive_la_prova_vera_e_il_trattino_al_posto_del_motivo_vuoto(self):
        r, _ = self._router_vies(lambda n, p: {"esito": "valida", "prova": "N-42",
                                               "nome": "B&B", "motivo": ""})
        with self.assertLogs("core_auto", level="WARNING") as reg:
            self.assertEqual(r._verifica_partita_iva("h_2"), "valida")
        riga = [x.getMessage() for x in reg.records if "PARTITA IVA AL VIES" in x.getMessage()]
        self.assertEqual(len(riga), 1, reg.output)
        self.assertIn("| PROVA: N-42 |", riga[0])
        self.assertTrue(riga[0].endswith("| MOTIVO: -"), riga[0])

    def test_PREMIO_REFERRAL_un_guasto_grida_con_la_causa_e_un_premio_scrive_host_puliti(self):
        cfg = types.SimpleNamespace(referral_soglia_prenotazioni=3, referral_premio_cents=4000)
        pd = types.SimpleNamespace(conta_pagati=lambda h: 3)

        def esplode(h, premio_cents):
            raise self._GuastoVies("archivio referral illeggibile")
        r = RouterHTTP.__new__(RouterHTTP)
        r._sys = types.SimpleNamespace(viral=types.SimpleNamespace(qualifica_referee=esplode),
                                       config=cfg)
        with self.assertLogs("core_auto", level="ERROR") as reg:
            r._forse_qualifica_referral("h_3\nRIGA FINTA", pd)
        self.assertEqual(len(reg.records), 1, reg.output)
        self.assertIsInstance(reg.records[0].exc_info, tuple, "il grido ha perso la causa")
        self.assertIs(reg.records[0].exc_info[0], self._GuastoVies)
        self.assertNotIn("\n", reg.records[0].getMessage())
        r._sys.viral = types.SimpleNamespace(
            qualifica_referee=lambda h, premio_cents: {"ok": True, "referente_id": "h_R\nFINTO"})
        with self.assertLogs("core_auto", level="INFO") as reg:
            r._forse_qualifica_referral("h_3\nRIGA FINTA", pd)
        premi = [x.getMessage() for x in reg.records if "Referral qualificato" in x.getMessage()]
        self.assertEqual(len(premi), 1, reg.output)
        self.assertNotIn("\n", premi[0])
        self.assertIn("h_3\\nRIGA FINTA", premi[0])
        self.assertIn("h_R\\nFINTO", premi[0])

    def test_REGISTRAZIONE_la_prova_dei_consensi_fallita_grida_con_la_sua_causa(self):
        router = crea_router(_sistema(), host_key="operatore")
        self.assertIsNotNone(getattr(router._sys, "accettazioni", None), "premessa")

        def esplode(*a, **k):
            raise self._GuastoVies("prova firmata non scrivibile")
        router._registra_consensi = esplode
        with self.assertLogs("core_auto", level="ERROR") as reg:
            s, c = router.gestisci("POST", "/api/host/registrazione", body=json.dumps(
                {"email": "consensi@bnb.it", "password": "passwordlunga",
                 "accetta_termini": True, "accetta_clausole": True, "accetta_privacy": True,
                 "ragione_sociale": "B&B Consensi"}))
        self.assertEqual(s, 201, c)
        gridi = [x for x in reg.records if "accettazione contratto FALLITA" in x.getMessage()]
        self.assertEqual(len(gridi), 1, reg.output)
        self.assertIsInstance(gridi[0].exc_info, tuple, "il grido ha perso la causa")
        self.assertIs(gridi[0].exc_info[0], self._GuastoVies)
        self.assertIn(c["host_id"], gridi[0].getMessage())


class TestPR316LEmailFallitaDiceComeEFallitaESiSalva(unittest.TestCase):
    """Pezzo 4 (PR #316): sopravvissuti del giudice sul diff (job caselle di 2bfa64b) a fase83
    :153 :168 :181 (`_invia_tracciato` e `_accoda_email`). Le prove c'erano in
    test_email_tracciata, che il giudice per fase83 non accende."""

    class _Guasto(Exception):
        pass

    class _Prov(object):
        def __init__(self, esito=False, solleva=None, coda=None):
            self.esito, self.solleva = esito, solleva
            if coda is not None:
                self.coda_email = coda

        def invia(self, destinatario, oggetto, corpo_html):
            if self.solleva is not None:
                raise self.solleva
            return self.esito

    class _Coda(object):
        def __init__(self, solleva=None):
            self.solleva, self.accodate = solleva, []

        def accoda(self, *a):
            if self.solleva is not None:
                raise self.solleva
            self.accodate.append(a)
            return True

    def _manda(self, prov):
        from fase83_server import _invia_tracciato
        with self.assertLogs("core_auto.server", level="DEBUG") as reg:
            esito = _invia_tracciato(prov, "ospite@example.com", "Voucher", "<p>v</p>",
                                     "voucher", "REF-316")
        self.assertFalse(esito)
        return reg.records

    def test_il_provider_che_risponde_NO_si_dice_una_volta(self):
        righe = [r for r in self._manda(self._Prov(esito=False))
                 if "il provider ha risposto NO" in r.getMessage()]
        self.assertEqual(1, len(righe), "il NO del provider non e' stato detto (una volta)")
        self.assertEqual("ERROR", righe[0].levelname)

    def test_un_eccezione_del_provider_non_si_spaccia_per_un_NO(self):
        scritte = [r.getMessage() for r in self._manda(self._Prov(solleva=self._Guasto("smtp")))]
        self.assertTrue(any("eccezione ISOLATA" in m for m in scritte), scritte)
        self.assertFalse(any("il provider ha risposto NO" in m for m in scritte),
                         "un'eccezione detta come un NO del provider: %r" % (scritte,))

    def test_con_la_coda_l_email_fallita_si_salva(self):
        coda = self._Coda()
        scritte = [r.getMessage() for r in self._manda(self._Prov(esito=False, coda=coda))]
        self.assertEqual([("ospite@example.com", "Voucher", "<p>v</p>", "voucher", "REF-316")],
                         coda.accodate, "email fallita e non salvata nella coda: persa")
        self.assertTrue(any("EMAIL IN CODA" in m for m in scritte), scritte)

    def test_senza_coda_non_grida_una_coda_rotta(self):
        scritte = [r.getMessage() for r in self._manda(self._Prov(esito=False))]
        self.assertFalse(any("EMAIL PERSA" in m for m in scritte),
                         "senza coda si grida una coda rotta (falso allarme): %r" % (scritte,))

    def test_la_coda_rotta_grida_con_la_sua_causa(self):
        righe = [r for r in self._manda(self._Prov(esito=False,
                                                   coda=self._Coda(solleva=self._Guasto("db"))))
                 if "coda_non_scrivibile" in r.getMessage()]
        self.assertEqual(1, len(righe))
        self.assertEqual("ERROR", righe[0].levelname)
        self.assertIsInstance(righe[0].exc_info, tuple, "il grido ha perso la causa")
        self.assertIs(righe[0].exc_info[0], self._Guasto)


class TestPR316LaBancaHaChiusoLaContestazione(_BancoDeiSoldiDelServer):
    """Pezzo 4 (PR #316): sopravvissuti del giudice a fase83 :10660 :10666 :10670 (la riga di
    `_contestazione_chiusa`) e :10676 :10677 :10683 :10684 (`_banca_ha_chiuso`). La prova ST3
    guardava che la riga ci fosse, non COSA diceva; e `_banca_ha_chiuso` si guardava solo dal
    pulsante dell'arbitro, mai nei suoi casi di confine."""

    class _Guasto(Exception):
        pass

    def _chiusura(self, pi, dp, esito):
        return self.evento("charge.dispute.closed",
                           {"id": dp, "object": "dispute", "payment_intent": pi,
                            "charge": "ch_banco", "amount": 20000, "currency": "eur",
                            "status": esito}, evt_id="evt_chiusa_" + dp)

    def _riga_di_chiusura(self, pi, dp, esito):
        with self.ascolta() as righe:
            s, c = self._chiusura(pi, dp, esito)
        self.assertEqual(200, s, c)
        trovate = self.errori_con(righe, "chargeback_chiuso", dp)
        self.assertEqual(1, len(trovate), righe)
        return trovate[0]

    def test_PERSA_la_riga_nomina_la_prenotazione_e_dice_che_va_scritta_a_mano(self):
        self.pubblica("casa-316a")
        b = self.prenota("casa-316a", 5)
        _deve(self.paga(b["riferimento"], "pi_316a")[0] == 200, "PREMESSA: pagata")
        riga = self._riga_di_chiusura("pi_316a", "dp_316a", "lost")
        self.assertIn("RIF: %s |" % fase83_server._rif_per_registro(b["riferimento"]), riga,
                      "la riga non dice QUALE prenotazione ha perso la contestazione")
        self.assertIn("PERSA: Stripe ha tenuto importo e commissione", riga)
        self.assertNotIn("Vinta o chiusa", riga)

    def test_VINTA_su_un_pagamento_sconosciuto_lo_dice(self):
        riga = self._riga_di_chiusura("pi_316_ignoto", "dp_316b", "won")
        self.assertIn("RIF: sconosciuto |", riga)
        self.assertIn("Vinta o chiusa: i soldi tornano su Stripe", riga)
        self.assertNotIn("PERSA", riga)

    class _Archivio(object):
        def __init__(self, risposta=True, solleva=None):
            self.risposta, self.solleva, self.chieste = risposta, solleva, []

        def fatto_gia_presente(self, **k):
            self.chieste.append(k)
            if self.solleva is not None:
                raise self.solleva
            return self.risposta

    def _chiede(self, archivio, dp):
        with mock.patch.object(self.sis, "eventi_stripe", archivio), self.ascolta() as righe:
            esito = self.r._banca_ha_chiuso(dp)
        return esito, righe

    def test_senza_archivio_la_banca_NON_ha_chiuso_e_non_si_grida(self):
        esito, righe = self._chiede(None, "dp_316c")
        self.assertIs(False, esito, "senza l'archivio dei webhook si sblocca l'arbitro")
        self.assertEqual([], [r for r in righe if r.startswith(("WARNING:", "ERROR:"))],
                         "un archivio assente gridato come illeggibile (falso allarme)")

    def test_senza_contestazione_la_banca_NON_ha_chiuso_anche_se_l_archivio_dice_si(self):
        arch = self._Archivio(risposta=True)
        self.assertIs(False, self._chiede(arch, "")[0])
        self.assertEqual([], arch.chieste, "chiesto all'archivio senza una contestazione")
        self.assertIs(True, self._chiede(arch, "dp_316d")[0], "PREMESSA: l'archivio dice si'")
        self.assertEqual([{"tipo": "charge.dispute.closed", "oggetto_id": "dp_316d",
                           "evt_id": "-"}], arch.chieste)

    def test_archivio_illeggibile_la_banca_NON_ha_chiuso_e_si_dice_perche(self):
        esito, righe = self._chiede(self._Archivio(solleva=self._Guasto("db")), "dp_316e")
        self.assertIs(False, esito, "un archivio illeggibile sblocca l'arbitro")
        avvisi = self.avvisi_con(righe, "archivio dei webhook illeggibile", "dp_316e")
        self.assertEqual(1, len(avvisi), righe)
        self.assertTrue(avvisi[0].endswith("|exc_info:_Guasto"), "l'avviso ha perso la causa: %r"
                        % (avvisi[0],))


class TestPR316IlTettoDiCassaDellaCancellazione(_BancoDeiSoldiDelServer):
    """Pezzo 4 (PR #316): sopravvissuti del giudice a fase83 :8930 (`and` -> `or`, `in` ->
    `not in`), la condizione che decide se la garanzia e' GIA' uscita. Le prove del taglio
    stavano in test_escrow_gia_liquidato, fuori dagli occhi del giudice, e dal 2026-10-11 il
    freno davanti (409 escrow_gia_liquidato) le ferma prima. Il taglio resta la seconda difesa
    per quando l'archivio dei pagamenti non risponde: qui lo si prova in quella strada, e
    dall'altro lato si prova che NON taglia la cancellazione morta a meta' e ripresa (FB2),
    dove la garanzia l'ha divisa proprio lei."""

    class _Morte(BaseException):          # come TestFB2...: il processo muore
        pass

    def test_garanzia_gia_dell_host_e_archivio_muto_il_rimborso_e_tagliato(self):
        self.pubblica("casa-316t", "flessibile")
        b = self.prenota("casa-316t", 20)
        rif, pagato = b["riferimento"], int(b["prezzo_guest_cents"])
        _deve(self.paga(rif, "pi_316t")[0] == 200, "PREMESSA: pagata")
        with nella_finestra(self.sis, b["voucher_token"]):
            s, c = self.g("POST", "/api/garanzia/conferma", {"voucher_token": b["voucher_token"]})
        _deve(s == 200, "PREMESSA: «tutto ok»", s, c)
        st = self.sis.garanzia.stato(rif)
        gia_host = int(st["host_riceve_cents"])
        _deve(st["stato"] == "rilasciato" and gia_host > 0, "PREMESSA: garanzia all'host", st)
        guasto = mock.patch.object(self.sis.pagamenti_pendenti, "info",
                                   side_effect=RuntimeError("archivio dei pagamenti muto"))
        with guasto, self.ascolta() as righe:
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": b["voucher_token"]})
        self.assertEqual(200, s, "PREMESSA: con l'archivio muto il freno davanti non scatta: %r"
                         % (c,))
        self.assertEqual(pagato - gia_host, int(c["rimborso_soggiorno_cents"]),
                         "PERDITA: rimborso promesso %r su %d incassati, %d gia' all'host"
                         % (c.get("rimborso_soggiorno_cents"), pagato, gia_host))
        self.assertEqual(1, len(self.errori_con(righe, "RIMBORSO TAGLIATO AL TETTO DI CASSA")),
                         righe)

    def _conti(self, rif):
        gz = self.sis.garanzia.stato(rif) or {}
        po = self.sis.payout.info(rif) or {}
        return {"pendente": self.sis.pagamenti_pendenti.info(rif)["stato"],
                "garanzia": gz.get("stato"), "host_riceve": gz.get("host_riceve_cents"),
                "ospite_dalla_garanzia": gz.get("ospite_rimborso_cents"),
                "bonifico": po.get("stato"), "bonifico_importo": po.get("minori"),
                "rimborsi": [int(m["importo_cents"]) for m in self.sis.finanza.movimenti(rif)
                             if m.get("tipo") == "rimborso"]}

    def test_FB2_con_penale_parziale_la_ripresa_non_taglia_il_rimborso(self):
        self.pubblica("casa-316o", "moderata")
        self.pubblica("casa-316m", "moderata")
        bo, bm = self.prenota("casa-316o", 2), self.prenota("casa-316m", 2)   # 50% all'ospite
        _deve(self.paga(bo["riferimento"], "pi_316o")[0] == 200, "PREMESSA: pagata")
        _deve(self.paga(bm["riferimento"], "pi_316m")[0] == 200, "PREMESSA: pagata")
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": bo["voucher_token"]})
        _deve(s == 200, "ORACOLO: la cancellazione normale riesce", s, c)
        atteso = self._conti(bo["riferimento"])
        _deve(atteso["garanzia"] == "risolto" and (atteso["host_riceve"] or 0) > 0,
              "ORACOLO: penale parziale, garanzia divisa", atteso)
        _deve(len(atteso["rimborsi"]) == 1 and atteso["rimborsi"][0] > 0
              and atteso["rimborsi"][0] > int(bo["prezzo_guest_cents"]) - (
                  int(atteso["host_riceve"]) + int(atteso["ospite_dalla_garanzia"])),
              "PREMESSA NON VALIDA: il rimborso deve superare cio' che resterebbe in cassa se "
              "la garanzia divisa contasse come gia' uscita", atteso, bo)

        rif = bm["riferimento"]
        vero = self.r._trasferisci_all_host

        def muore(*a, **k):
            raise self._Morte()
        self.r._trasferisci_all_host = muore
        try:
            with self.assertRaises(self._Morte):              # premessa: arrivata al bonifico
                self.g("POST", "/api/concierge/cancella", {"voucher_token": bm["voucher_token"]})
        finally:
            self.r._trasferisci_all_host = vero
        _deve((self.sis.garanzia.stato(rif) or {}).get("stato") == "risolto",
              "PREMESSA: la garanzia e' gia' stata divisa da questa cancellazione")
        with self.ascolta() as righe:
            s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": bm["voucher_token"]})
        self.assertEqual(200, s, "il secondo clic deve finire la cancellazione: %r" % (c,))
        self.assertEqual(atteso, self._conti(rif),
                         "la ripresa deve finire coi conti di una cancellazione normale")
        self.assertEqual([], self.errori_con(righe, "RIMBORSO TAGLIATO"),
                         "la quota divisa da questa stessa cancellazione contata come uscita")


class _GaranziaDelSubentro:
    """Una garanzia aperta e scaduta, che si lascia contestare."""

    def aperte(self):
        return [{"sblocco_auto_ts": 1000, "prenotazione_id": "R-317"}]

    def contesta(self, rif, motivo):
        return {"ok": True}


class _ChatDelSubentro:
    """Ospite e host hanno scritto tutti e due dopo il check-in."""

    def thread(self, rif, chi):
        return [{"mittente": "ospite", "ts": 1000}, {"mittente": "demo", "ts": 1000}]


class _BonificoDelSubentro:
    """Il fermo del bonifico che risponde quello che gli si dice (o esplode)."""

    def __init__(self, fermo, stato):
        self._fermo, self._stato = fermo, stato

    def aggiorna_stato(self, rif, stato):
        if isinstance(self._fermo, Exception):
            raise self._fermo
        return self._fermo

    def stato_di(self, rif):
        return self._stato


class TestPR317PezzoCinqueLeRigheCheIlGiudiceNonVedeva(unittest.TestCase):
    """Pezzo 5 (PR #317), job `caselle` del 15/11 su 978969f: 14 righe cambiate in fase83 dove un
    guasto passava inosservato, perche' le loro prove stanno in file che il giudice non accende
    (test_fase160_escrow_garanzia per il subentro) o non c'erano: la ripresa della cancellazione
    con numeri a meta' (:3286), il doppio clic con la pagina salvata vuota (:6728), la pagina
    NUOVA dell'approvazione (:7243 :7256), la pagina Stripe non chiusa (:14252 :14257) e il fermo
    del bonifico nel subentro (:14620-14626)."""

    # ── :3286 la ripresa della cancellazione legge i numeri solo se ci sono TUTTI E DUE ─────
    def _decisione(self, motivo):
        r = crea_router(_sistema())
        r._sys.garanzia = types.SimpleNamespace(
            stato=lambda rif: {"stato": "risolto", "motivo": motivo})
        return r._decisione_della_cancellazione("R-317")

    def test_3286_un_numero_solo_o_non_numerico_vale_il_calcolo_di_oggi(self):
        self.assertEqual(self._decisione("cancellazione:R-317|rimborso=500|trattenuto=200"),
                         (500, 200), "PREMESSA: coi due numeri la decisione si legge")
        for motivo in ("cancellazione:R-317|rimborso=500",
                       "cancellazione:R-317|trattenuto=200",
                       "cancellazione:R-317|rimborso=500|trattenuto=x",
                       "cancellazione:R-317|rimborso=x|trattenuto=200"):
            with self.subTest(motivo=motivo):
                try:
                    esito = self._decisione(motivo)
                except ValueError as e:
                    self.fail("un motivo con un numero solo o non numerico non deve "
                              "esplodere, vale il calcolo di oggi: %r" % (e,))
                self.assertIsNone(esito)

    # ── :6728 il doppio clic non sostituisce il link con una pagina salvata VUOTA ───────────
    def test_6728_una_pagina_salvata_vuota_non_da_una_seconda_pagina(self):
        # 24/11 (soldi, gruppo 1): prima si dava il link appena rifatto da fase59, cioe' una
        # SECONDA pagina pagabile; ora 503, senza link e senza il numero di una pagina che non c'e'
        r = crea_router(_sistema())
        r._sys.pagamenti_pendenti = _PendenteFinto(
            {"riferimento": "R-317", "stato": "in_attesa", "email": "o@x.it",
             "corpo_json": json.dumps({"payment_url": "", "stripe_cs": "cs_vecchia"})})
        s, b = r._replay_prenotazione({"riferimento": "R-317", "payment_url": "https://totale"})
        self.assertEqual((503, "pagamento_non_disponibile"), (s, b.get("errore")), b)
        self.assertNotIn("payment_url", b, b)
        self.assertNotIn("stripe_cs", b, "il numero di una pagina che non c'e'")

    # ── :7243 :7256 l'approvazione usa la pagina NUOVA e ne tiene il numero ────────────────
    def _approva(self, stripe):
        r = crea_router(_sistema())
        rec = {"riferimento": "R-317", "stato": "in_attesa_host", "alloggio_id": "casa",
               "email": "o@x.it", "check_in": "2027-01-10",
               "corpo_json": json.dumps({"totale_cents": 20000, "prezzo_guest_cents": 20000,
                                         "valuta": "EUR", "stripe_cs": "cs_della_richiesta"})}
        r._sys.pagamenti_pendenti = types.SimpleNamespace(
            info=lambda ref: dict(rec) if ref == "R-317" else None,
            rimuovi_se_stato=lambda ref, stato: True)
        r._sys.stripe = stripe
        finiti = []

        def finalizza(corpo, dati, hold_sec=None):
            finiti.append((dict(corpo), hold_sec))
            return corpo
        r._finalizza_prenotazione = finalizza
        return r._decidi_richiesta("R-317", None, True), finiti

    def test_7243_7256_l_approvazione_tiene_il_numero_della_pagina_nuova(self):
        chieste = []

        def crea_sessione(d):
            chieste.append(d)
            return {"id": "cs_nuova", "url": "https://pagina-nuova"}
        (s, b), finiti = self._approva(types.SimpleNamespace(crea_sessione=crea_sessione))
        self.assertEqual(s, 200, b)
        self.assertEqual([d["riferimento"] for d in chieste], ["R-317"])
        self.assertEqual(len(finiti), 1, finiti)
        corpo, hold = finiti[0]
        self.assertEqual(corpo["payment_url"], "https://pagina-nuova")
        self.assertEqual(corpo["stripe_cs"], "cs_nuova",
                         "il numero della pagina da chiudere e' quello della pagina NUOVA")
        self.assertEqual(hold, fase83_server.HOLD_APPROVAZIONE_SEC)

    def test_7256_un_gateway_senza_numero_lascia_vuoto_mai_quello_della_richiesta(self):
        for numero in (None, ""):
            with self.subTest(numero=numero):
                (s, b), finiti = self._approva(types.SimpleNamespace(
                    crea_sessione=lambda d, numero=numero: {"id": numero, "url": "https://pagina-nuova"}))
                self.assertEqual(s, 200, b)
                self.assertEqual(finiti[0][0]["stripe_cs"], "")

    # ── :14252 :14257 la pagina Stripe che non si chiude ─────────────────────────────────
    def _chiusa(self, esito):
        sis = types.SimpleNamespace(stripe=types.SimpleNamespace(chiudi_sessione=lambda cs: esito))
        rec = {"riferimento": "R-317", "scadenza_ts": 0,
               "corpo_json": json.dumps({"stripe_cs": "cs_317"})}
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            libera = fase83_server._pagina_stripe_chiusa(sis, rec)
        return libera, [r.getMessage() for r in log.records if r.levelname == "ERROR"], log

    def test_14252_solo_complete_con_ok_vuol_dire_gia_pagata(self):
        for esito in ({"ok": True, "stato": "open", "motivo": ""},
                      {"ok": False, "stato": "complete", "motivo": "rilettura_fallita"}):
            with self.subTest(esito=esito):
                libera, errori, log = self._chiusa(esito)
                self.assertIs(libera, True, "un giorno dopo la pagina non puo' essere viva")
                self.assertTrue([m for m in errori if "un_giorno_senza_conferma" in m], log.output)
                self.assertFalse([m for m in log.output if "pagina_gia_pagata" in m], log.output)

    def test_14257_il_registro_dice_il_motivo_di_stripe_poi_lo_stato_poi_un_trattino(self):
        for esito, atteso in (({"ok": False, "stato": "open", "motivo": "rete_giu"}, "(rete_giu)"),
                              ({"ok": False, "stato": "open", "motivo": ""}, "(open)"),
                              ({"ok": False, "stato": "", "motivo": ""}, "(-)")):
            with self.subTest(esito=esito):
                _libera, errori, log = self._chiusa(esito)
                self.assertEqual(len(errori), 1, log.output)
                self.assertIn(atteso, errori[0])

    # ── :14620-14626 il subentro guarda se il bonifico si e' fermato davvero ──────────────
    def _subentro(self, payout):
        sis = types.SimpleNamespace(garanzia=_GaranziaDelSubentro(),
                                    messaggistica=_ChatDelSubentro(), payout=payout)
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            fatte = fase83_server._subentro_per_disaccordo(sis, ora_ts=5000)
        self.assertEqual(fatte, ["R-317"], "PREMESSA: il subentro doveva scattare")
        self.assertFalse([m for m in log.output if "giro fallito" in m], log.output)
        allarmi = [r for r in log.records
                   if r.levelname == "ERROR" and "bonifico_non_fermato" in r.getMessage()]
        return allarmi, log

    def test_14623_fermo_riuscito_l_allarme_tace(self):
        for payout in (_BonificoDelSubentro(True, "pagabile"),
                       _BonificoDelSubentro(False, "trattenuto"), None):
            with self.subTest(payout=payout and (payout._fermo, payout._stato)):
                allarmi, log = self._subentro(payout)
                self.assertEqual(allarmi, [], log.output)

    def test_14623_14624_fermo_non_riuscito_l_allarme_grida(self):
        allarmi, log = self._subentro(_BonificoDelSubentro(False, "pagabile"))
        self.assertEqual(len(allarmi), 1, log.output)
        self.assertIn("R-317", allarmi[0].getMessage())

    def test_14620_14626_fermo_esploso_l_allarme_grida_e_il_registro_porta_l_eccezione(self):
        allarmi, log = self._subentro(_BonificoDelSubentro(RuntimeError("db giu'"), "pagabile"))
        self.assertEqual(len(allarmi), 1, log.output)
        esploso = [r for r in log.records if "blocco payout esploso" in r.getMessage()]
        self.assertEqual(len(esploso), 1, log.output)
        self.assertIsInstance(esploso[0].exc_info, tuple, "il registro deve portare l'eccezione")
        self.assertIsInstance(esploso[0].exc_info[1], RuntimeError)


class TestI9IlBonificoAspettaSeIlCorpoERotto(_BancoDeiBonifici):
    """I9 parte 3 (decisione A del fondatore, 12/11): col corpo rotto il bonifico all'host
    partiva lo stesso, staccato dall'addebito dell'ospite (dal nostro saldo disponibile: i
    soldi li anticipava la piattaforma). Ora resta 'maturato' e lo si grida."""

    def test_corpo_rotto_nessun_bonifico(self):
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, netto = self._bonifico_con(stripe)
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?", ("{rotto", rif))
        con.close()
        with self.assertLogs("core_auto.server", level="ERROR") as log:
            self.r._trasferisci_all_host(rif, netto)
        self.assertEqual(stripe.bonifici, [], "bonifico partito su un corpo rotto")
        self.assertEqual(self.sis.payout.stato_di(rif), "maturato")
        self.assertTrue(any("corpo_illeggibile" in r.getMessage() for r in log.records
                            if r.levelname == "ERROR"), log.output)

    def test_a_corpo_sano_il_bonifico_parte(self):
        stripe = _StripeDeiBonifici(None, ricorda_chiavi=True)
        rif, netto = self._bonifico_con(stripe)
        self.r._trasferisci_all_host(rif, netto)
        self.assertEqual(len(stripe.bonifici), 1, "premessa del banco: il bonifico parte")

    def test_corpo_rotto_l_incasso_non_matura_il_bonifico(self):
        """I9 parte 3: col corpo rotto il blocco sulla carta risulta «nessuno» (= incassato
        come sempre) e `_riasserisci_incasso` maturava il bonifico dell'host anche su soldi
        forse solo AUTORIZZATI. Ora si ferma prima di ogni passo, grida e risponde False (il
        webhook -> 503, Stripe ritenta). D19: lo stato si costruisce a mano, la porta del
        webhook davanti (`_corpo_rotto`) qui non c'e'."""
        rif = self._prenota_paga()
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?", ("{rotto", rif))
        con.close()
        rec = self.sis.pagamenti_pendenti.info(rif)
        with mock.patch.object(self.sis.payout, "aggiorna_stato") as matura, \
                self.assertLogs("core_auto.server", level="ERROR") as log:
            esito = self.r._riasserisci_incasso(rec, rif)
        self.assertIs(esito, False)
        matura.assert_not_called()
        self.assertTrue(any("corpo_illeggibile" in r.getMessage()
                            and "riasserisci_incasso" in r.getMessage()
                            for r in log.records if r.levelname == "ERROR"), log.output)

    def _penale_struttura(self, corpo):
        """La penale della disdetta tardiva (PAGA IN STRUTTURA) con un corpo dato: la carta e'
        finta e conta le chiamate, l'ora e' forzata a 2 ore dal check-in."""
        carta = mock.Mock()
        carta.dettagli_pagamento_da_sessione.return_value = {"customer": "cus_1",
                                                             "payment_method": "pm_1"}
        carta.addebita.return_value = {"stato": "riuscito"}
        pp = mock.Mock()
        pp.info.return_value = {"riferimento": "BVIP-PS", "corpo_json": corpo}
        router = fase83_server.RouterHTTP.__new__(fase83_server.RouterHTTP)
        router._sys = mock.Mock(carta=carta, pagamenti_pendenti=pp)
        router._fuso_alloggio = lambda a: "UTC"
        router._transazioni_bloccate = lambda: False
        v = {"alloggio_id": "x", "check_in": "2026-09-10", "check_out": "2026-09-11",
             "prezzo_guest_cents": 12000, "valuta": "EUR"}
        with mock.patch.dict(os.environ, {"PAGA_STRUTTURA_ATTIVO": "1"}), \
                mock.patch.object(fase83_server, "_istante_checkin",
                                  lambda ci, fuso="": 1_000_000 + 7200), \
                mock.patch("time.time", lambda: 1_000_000.0):
            return router._forse_penale_struttura("BVIP-PS", v, 0), carta

    def test_corpo_rotto_la_penale_in_struttura_si_ferma_e_lo_dice(self):
        """I9 parte 3: col corpo rotto la pagina dell'anticipo non si trovava e il motivo era
        «carta_non_recuperata», senza ERROR: sembrava una carta scaduta, non un record guasto."""
        with self.assertLogs("core_auto.server", level="ERROR") as log:
            esito, carta = self._penale_struttura("{rotto")
        self.assertEqual(esito.get("motivo"), "corpo_illeggibile", esito)
        self.assertIs(esito.get("applicata"), False, esito)          # T2: non «None»
        self.assertEqual(esito.get("importo_cents"), 12000, esito)   # la prima notte, detta
        carta.dettagli_pagamento_da_sessione.assert_not_called()
        carta.addebita.assert_not_called()
        self.assertTrue(any("corpo_illeggibile" in r.getMessage() and "BVIP-PS" in r.getMessage()
                            for r in log.records if r.levelname == "ERROR"), log.output)

    def test_corpo_sano_la_penale_in_struttura_si_addebita(self):
        esito, carta = self._penale_struttura('{"stripe_cs": "cs_test_1"}')
        self.assertTrue(esito.get("applicata"), esito)
        carta.dettagli_pagamento_da_sessione.assert_called_once_with("cs_test_1")

    def test_seconda_difesa_se_l_archivio_dice_corpo_illeggibile_non_si_paga(self):
        """(l) di PROTON (12/11, D19): il controllo dopo `pp.conferma` non lo vedeva nessuna
        prova, perche' il fermo davanti scatta prima. Lo stato si costruisce a mano: il primo
        controllo passa, poi l'archivio risponde che il corpo si e' rotto e NON ha scritto."""
        from test_movimenti_giornale import CI, CO
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa",
                      "check_in": CI, "check_out": CO, "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "o@collaudo.invalid"})
        rif = b["riferimento"]
        pp = self.sis.pagamenti_pendenti
        vero = pp.info(rif)
        self.assertEqual(vero["stato"], "in_attesa", "premessa: non ancora pagata")
        with mock.patch.object(self.r, "_corpo_rotto", return_value=False), \
                mock.patch.object(pp, "conferma", return_value=dict(vero, corpo_illeggibile=True)), \
                mock.patch.object(self.r, "_riasserisci_incasso") as riasserisci, \
                mock.patch.object(self.r, "_email_pagamento_confermato") as email:
            esito = self.r._conferma_pagamento(rif)
        self.assertIs(esito, False, "il webhook deve rispondere 503 perche' Stripe ritenti")
        riasserisci.assert_not_called()
        email.assert_not_called()

    def test_PR321_col_corpo_rotto_la_conferma_dice_False_e_non_scrive_pagato(self):
        """Pezzo 7 (PR #321), sopravvissuto del giudice a fase83:11355 (`return False` ->
        `return True`): col corpo rotto la conferma si ferma PRIMA di 'pagato' e risponde
        False, cioe' 503 a Stripe, che ritenta. Con True Stripe riceverebbe «ricevuto» e non
        ritenterebbe piu': un pagamento vero rimasto 'in_attesa' per sempre."""
        from test_movimenti_giornale import CI, CO
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "casa",
                      "check_in": CI, "check_out": CO, "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "o@collaudo.invalid"})
        rif = b["riferimento"]
        pp = self.sis.pagamenti_pendenti
        self.assertEqual(pp.info(rif)["stato"], "in_attesa", "premessa: non ancora pagata")
        con = sqlite3.connect(self.dir + "/p.db")
        with con:
            con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?", ("{rotto", rif))
        con.close()
        with mock.patch.object(pp, "conferma", wraps=pp.conferma) as conferma, \
                self.assertLogs("core_auto.server", level="ERROR"):
            esito = self.r._conferma_pagamento(rif)
        self.assertIs(esito, False, "il webhook deve rispondere 503 perche' Stripe ritenti")
        conferma.assert_not_called()
        self.assertEqual(pp.info(rif)["stato"], "in_attesa", "'pagato' scritto su un corpo rotto")

    def test_a_corpo_sano_l_incasso_si_riasserisce(self):
        rif = self._prenota_paga()
        rec = self.sis.pagamenti_pendenti.info(rif)
        with mock.patch.object(self.sis.payout, "aggiorna_stato") as matura:
            esito = self.r._riasserisci_incasso(rec, rif)
        self.assertIs(esito, True)
        matura.assert_called_once_with(rif, "maturato")


class TestI9IlCreditoSulCorpoRottoSiGrida(unittest.TestCase):
    """I9 parte 3 (decisione A, 12/11): il credito dell'ospite letto da un corpo rotto valeva
    «nessun credito» in silenzio. Alla scadenza il credito restava bruciato, al pagamento
    tardivo lo sconto non si riprendeva, e il controllo «una carta un solo sconto» non
    guardava. Il credito non si muove lo stesso (non si decide su un dato rotto), ma si grida.
    Il controllo della carta lascia pagare: e' l'ECCEZIONE scelta dal fondatore."""

    def _router(self, corpo):
        router = fase83_server.RouterHTTP.__new__(fase83_server.RouterHTTP)
        pp = mock.Mock()
        pp.info.return_value = {"riferimento": "BVIP-CR", "corpo_json": corpo}
        router._sys = mock.Mock(pagamenti_pendenti=pp)
        return router

    def _errori(self, fai):
        with self.assertLogs("core_auto.server", level="DEBUG") as log:
            logging.getLogger("core_auto.server").debug("ascolto")
            esito = fai()
        return esito, [r.getMessage() for r in log.records if r.levelname == "ERROR"]

    def test_corpo_rotto_ogni_punto_del_credito_grida(self):
        rec = {"riferimento": "BVIP-CR", "corpo_json": "{rotto"}
        # T11 (pr-test-analyzer, 12/11): ogni punto col SUO messaggio, non «un ERROR qualunque»
        casi = (("libera_credito", lambda r: r._libera_credito(rec), "punto: credito"),
                ("credito_tardivo", lambda r: r._credito_tardivo(rec, "BVIP-CR"), "punto: credito"),
                ("lock_carta_credito", lambda r: r._lock_carta_credito("BVIP-CR", "pi_1"),
                 "LOCK CARTA"))
        for nome, fai, firma in casi:
            with self.subTest(nome):
                r = self._router("{rotto")
                esito, errori = self._errori(lambda fai=fai, r=r: fai(r))
                self.assertTrue([m for m in errori if "corpo_illeggibile" in m
                                 and "BVIP-CR" in m and firma in m], errori)
                r._sys.credito_usati.libera.assert_not_called()
                r._sys.credito_usati.consuma.assert_not_called()
                if nome == "lock_carta_credito":
                    self.assertEqual(esito, "fuori_perimetro", "l'eccezione: si lascia pagare")

    def test_corpo_rotto_il_credito_referral_dell_host_si_ferma_e_lo_dice(self):
        rec = {"riferimento": "BVIP-CR", "corpo_json": "{rotto", "host_id": "h1"}
        r = self._router("{rotto")
        r._sys.finanza.esiste_evento.return_value = False
        with mock.patch.object(r, "_applica_credito_host", create=True) as applica, \
                mock.patch.object(r, "_giornale", create=True) as giornale:
            _, errori = self._errori(lambda: r._credito_host_al_pagamento("BVIP-CR", rec))
        self.assertTrue([m for m in errori if "corpo_illeggibile" in m and "BVIP-CR" in m],
                        errori)
        applica.assert_not_called()
        giornale.assert_not_called()

    def test_corpo_rotto_il_credito_referral_da_rendere_dice_perche(self):
        r = self._router("{rotto")
        fc = mock.Mock()
        fc.movimenti.return_value = [{"tipo": "sconto_commissione", "soggetto": "host:h1",
                                      "importo_cents": 300}]
        _, errori = self._errori(lambda: r._rendi_credito_referral("BVIP-CR", fc))
        self.assertTrue([m for m in errori if "corpo_illeggibile" in m and "BVIP-CR" in m
                         and "A MANO" in m], errori)
        r._sys.viral.rendi_credito.assert_not_called()

    def test_corpo_rotto_la_cancellazione_dell_ospite_si_ferma_prima_delle_date(self):
        """I9 (ALTO del silent-failure-hunter, misurato da PROTON il 12/11 col suo caso dei
        184 EUR): l'ospite cancella una prenotazione PAGATA col corpo rotto -> il blocco sulla
        carta risultava «nessuno», l'autorizzazione non si annullava, il giornale scriveva un
        rimborso senza incasso e nessuno lo vedeva. Ora 503 PRIMA di toccare date e soldi."""
        r = self._router("{rotto")
        r._sys.pagamenti_pendenti.info.return_value = {"riferimento": "BVIP-CR",
                                                       "stato": "pagato", "corpo_json": "{rotto"}
        v = {"alloggio_id": "casa", "check_in": "2027-08-10", "check_out": "2027-08-12"}
        # finti realistici: senza il fermo si arriva al rilascio delle date, e li' si grida
        r._garanzia_gia_divisa = lambda rif: False
        r._controversia_aperta = lambda rif: False
        r._sys.concierge._now.return_value = 0
        r._sys.concierge._fine_giorno_arrivo.return_value = 10 ** 12
        r._sys.inventario.rilascia.side_effect = AssertionError("date toccate su un corpo rotto")
        _, errori = self._errori(lambda: self.assertEqual(
            r._cancella_prenotazione_sotto_chiave(v, "tok", "casa", "2027-08-10", "2027-08-12",
                                                  "BVIP-CR", 18400, 30),
            (503, {"errore": "corpo_illeggibile"})))
        self.assertTrue([m for m in errori if "corpo_illeggibile" in m and "BVIP-CR" in m
                         and "cancellazione_ospite" in m], errori)
        r._sys.inventario.rilascia.assert_not_called()
        r._sys.finanza.registra.assert_not_called()

    def test_corpo_sano_il_credito_si_libera_e_si_tace(self):
        r = self._router('{"credito_id": "cr_1"}')
        _, errori = self._errori(lambda: r._libera_credito(
            {"riferimento": "BVIP-CR", "corpo_json": '{"credito_id": "cr_1"}'}))
        self.assertEqual(errori, [])
        r._sys.credito_usati.libera.assert_called_once_with("cr_1", "BVIP-CR")


class TestLaPenaleNonScriveNelRegistroLHostGrezzo(unittest.TestCase):
    """I1 (CodeQL #236 #237, py/log-injection, nati nella PR #312): `_payout_per_penale`
    scriveva l'host cosi' com'era nelle sue due righe di registro. Un a-capo dentro l'host
    fabbrica una riga intera nel registro, dove il Guardiano cerca i guasti sui soldi."""

    FINTO = "h1\nERROR PENALE COMPENSATA | HOST_ID: h1"

    def test_le_due_righe_della_penale_a_debito_non_portano_a_capo(self):
        class _RegistroGiu:
            def info_host(self, _host):
                raise RuntimeError("database giu'")

        sistema = mock.Mock(payout=object(), connect=object(), registro_host=_RegistroGiu())
        with self.assertLogs("core_auto.server", level="WARNING") as log:
            esito = fase83_server._payout_per_penale(sistema, self.FINTO)
        self.assertIsInstance(esito, fase83_server._NessunaRigaDaCompensare,
                              "premessa: lettura fallita = penale tutta a debito")
        self.assertEqual([r.levelname for r in log.records], ["WARNING", "ERROR"],
                         "premessa: le due righe, lettura fallita e penale non compensata")
        for r in log.records:
            self.assertNotIn("\n", r.getMessage(),
                             "riga %s: l'host entra grezzo nel registro" % r.levelname)
            self.assertIn("h1", r.getMessage(), "la riga deve ancora dire di quale host")


class TestLaMailInChatSiRiconosceInTempoLineare(unittest.TestCase):
    """I2 (CodeQL #235, py/polynomial-redos, aperto dal 21/09): la regex che riconosce una
    mail scritta in chat era quadratica (`[^@\\s]+\\.` puo' prendere anche il punto). Si legge
    dal sorgente la regex VERA della rotta, non una copia, e la si mette alla prova."""

    def _regex_della_rotta(self):
        import ast
        with io.open(fase83_server.__file__, encoding="utf-8") as f:
            albero = ast.parse(f.read())
        trovate = [n.args[0].value for n in ast.walk(albero)
                   if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "fullmatch" and len(n.args) == 2
                   and isinstance(n.args[1], ast.Name) and n.args[1].id == "testo_mail"]
        self.assertEqual(len(trovate), 1, "premessa: UNA regex della mail in chat, trovate %r"
                         % trovate)
        return trovate[0]

    def test_un_testo_costruito_apposta_non_la_fa_lavorare_al_quadrato(self):
        regex = self._regex_della_rotta()
        testo = "a@" + "." * 40000 + "@"
        inizio = time.perf_counter()
        self.assertIsNone(re.fullmatch(regex, testo), "premessa: non e' una mail")
        durata = time.perf_counter() - inizio
        self.assertLess(durata, 0.5, "%.2f s per 40.000 caratteri: la regex e' tornata "
                        "quadratica" % durata)

    def test_e_lineare_anche_cercata_in_ogni_punto_come_la_giudica_codeql(self):
        """CodeQL sulla PR #312 (12/11, nuovo allarme HIGH alla riga della regex): giudica la
        regex come se si cercasse in OGNI punto del testo (`search`), dove «!» ripetuto la fa
        lavorare al quadrato anche se noi usiamo `fullmatch`. L'ancora all'inizio chiude anche
        quella strada: si misura proprio cosi'."""
        regex = self._regex_della_rotta()
        testo = "!" * 20000 + "@" + "!" * 20000
        inizio = time.perf_counter()
        re.search(regex, testo)
        durata = time.perf_counter() - inizio
        self.assertLess(durata, 0.5, "%.2f s per 40.000 caratteri cercando in ogni punto: "
                        "CodeQL la segnala quadratica" % durata)

    def test_riconosce_le_stesse_mail_di_prima(self):
        regex = self._regex_della_rotta()
        for testo, mail in (("a@b.c", True), ("a.b@c.d.e", True), ("a@.b.c", True),
                            ("a@b..c", True), ("a@b.c.", True), ("a@b.", False),
                            ("a@.b", False), ("a@bc", False), ("a b@c.d", False),
                            ("a@b@c.d", False), ("@b.c", False), ("a@b.c ", False)):
            self.assertEqual(bool(re.fullmatch(regex, testo)), mail, repr(testo))


class TestPR320PezzoSeiLeRigheCheIlGiudiceNonVedeva(_BancoDeiSoldiDelServer):
    """Pezzo 6 (PR #320): i sopravvissuti del job caselle di 34bafe0 in fase83 (oltre ai due
    dello spazzino, in TestLaStanzaSiLiberaSoloAPaginaChiusa), presi nel file che il giudice
    accende. Nessuna riga di produzione toccata."""

    def _mcp(self, msg, risposta=(201, {"stato": "in_attesa_pagamento"})):
        _deve(self.sis.mcp is not None, "PREMESSA: MCP acceso nel banco")
        with mock.patch.object(self.r, "_book", return_value=risposta) as book:
            out = self.r._mcp(json.dumps(msg), {})
        return out, book

    def test_11741_11743_solo_un_tools_call_prenota_in_jsonrpc_2_passa_dal_sito(self):
        """fase83:11742 (`and` -> `or`): basta UNA condizione falsa e il messaggio non e' una
        prenotazione: va al protocollo MCP, non a `_book`."""
        giusto = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": "prenota", "arguments": {}}}
        storti = (dict(giusto, jsonrpc="1.0"), dict(giusto, method="tools/list"),
                  dict(giusto, params="prenota"), dict(giusto, params={"name": "cerca"}))
        for msg in storti:
            with self.subTest(msg=msg):
                _out, book = self._mcp(msg)
                self.assertEqual(book.call_count, 0, "non e' una prenotazione")
        _out, book = self._mcp(giusto)
        self.assertEqual(book.call_count, 1, "D18: la prenotazione vera passa da `_book`")

    def test_11741_un_corpo_che_non_e_un_oggetto_non_e_una_prenotazione(self):
        """r3 (revisore, 15/11): JSON non valido o una lista non passano da `_book` e non
        fanno esplodere la rotta (`msg.get` e' protetto dall'`isinstance` sulla stessa riga)."""
        _deve(self.sis.mcp is not None, "PREMESSA: MCP acceso nel banco")
        for corpo in ("non e' json", "[1, 2]", "null", ""):
            with self.subTest(corpo=corpo):
                with mock.patch.object(self.r, "_book") as book:
                    try:
                        self.r._mcp(corpo, {})
                    except Exception as exc:
                        self.fail("un corpo che non e' un oggetto non deve far esplodere "
                                  "la rotta: %r" % exc)
                self.assertEqual(book.call_count, 0)

    def test_11748_il_testo_della_risposta_tiene_gli_accenti(self):
        """fase83:11748 (`ensure_ascii=False` -> `True`): l'agente legge «città», non
        «citt\\u00e0»."""
        (status, corpo), _book = self._mcp(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "prenota", "arguments": {}}},
            risposta=(201, {"messaggio": "città"}))
        self.assertEqual(status, 200)
        testo = corpo["result"]["content"][0]["text"]
        self.assertIn("città", testo)
        self.assertNotIn("\\u00e0", testo)

    def test_11749_un_400_e_un_errore_per_l_agente(self):
        """fase83:11749 (`>=` -> `>`): il confine e' 400 compreso."""
        msg = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
               "params": {"name": "prenota", "arguments": {}}}
        for stato, errore in ((399, False), (400, True), (409, True), (201, False)):
            with self.subTest(stato=stato):
                (_s, corpo), _book = self._mcp(msg, risposta=(stato, {"stato": "x"}))
                self.assertIs(corpo["result"]["isError"], errore)

    def test_11725_una_risposta_che_non_e_un_oggetto_passa_com_e(self):
        """fase83:11725 (`and` -> `or`): il filtro del numero della pagina guarda solo dentro
        un oggetto; una risposta vuota o di testo esce com'era, senza esplodere."""
        from fase83_server import RouterHTTP
        for corpo in (None, "c'e' stripe_cs nel testo", ["stripe_cs"]):
            with self.subTest(corpo=corpo):
                try:
                    uscita = RouterHTTP._risposta_ospite(500, corpo)
                except Exception as exc:
                    self.fail("una risposta che non e' un oggetto deve uscire com'era, "
                              "non esplodere: %r" % exc)
                self.assertEqual(uscita, (500, corpo))
        self.assertEqual(RouterHTTP._risposta_ospite(201, {"a": 1, "stripe_cs": "cs_1"}),
                         (201, {"a": 1}), "D18: dentro un oggetto il numero si toglie")

    def test_1810_la_pagina_della_recensione_mostra_il_titolo_salvato(self):
        """fase83:1810 (`or` -> `and`): il titolo dell'annuncio salvato con la prenotazione si
        mostra; solo senza titolo si ripiega sul codice dell'alloggio."""
        from fase83_server import pagina_recensione_html
        uscita = (datetime.date.today() + datetime.timedelta(days=10)).isoformat()

        class _Firma:
            def decodifica(self, token):
                return {"tipo": "voucher", "riferimento": "r320", "alloggio_id": "attico-320",
                        "check_out": uscita}

        class _Recensioni:
            def gia_recensita(self, rif):
                return False

        for corpo, atteso, assente in (({"titolo": "Attico Vista Colosseo"},
                                         "Attico Vista Colosseo", "attico-320"),
                                        ({}, "attico-320", "Attico Vista Colosseo")):
            with self.subTest(corpo=corpo):
                rec = {"riferimento": "r320", "stato": "pagato", "corpo_json": json.dumps(corpo)}
                sistema = types.SimpleNamespace(
                    firma=_Firma(), recensioni=_Recensioni(), emettitore_recensioni=object(),
                    pagamenti_pendenti=types.SimpleNamespace(info=lambda rif, rec=rec: rec))
                pagina = pagina_recensione_html(sistema, "tok", "it")
                _deve(isinstance(pagina, str), "PREMESSA: la pagina si compone", pagina)
                self.assertIn(atteso, pagina)
                self.assertNotIn(assente, pagina)

    def test_1810_il_titolo_salvato_sta_anche_nella_pagina_col_modulo(self):
        """r2 (revisore, 15/11): a soggiorno FINITO la pagina mostra il modulo del voto (non
        «dopo il soggiorno»), e il titolo salvato deve esserci anche li'."""
        from fase83_server import pagina_recensione_html
        uscita = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
        emessi = []

        class _Firma:
            def decodifica(self, token):
                return {"tipo": "voucher", "riferimento": "r320", "alloggio_id": "attico-320",
                        "check_out": uscita}

        class _Recensioni:
            def gia_recensita(self, rif):
                return False

        class _Emettitore:
            def emetti(self, rif, allog, non_prima_ts=None):
                emessi.append((rif, allog))
                return "diritto-di-prova"

        rec = {"riferimento": "r320", "stato": "pagato",
               "corpo_json": json.dumps({"titolo": "Attico Vista Colosseo"})}
        sistema = types.SimpleNamespace(
            firma=_Firma(), recensioni=_Recensioni(), emettitore_recensioni=_Emettitore(),
            pagamenti_pendenti=types.SimpleNamespace(info=lambda rif: rec))
        pagina = pagina_recensione_html(sistema, "tok", "it")
        _deve(isinstance(pagina, str), "PREMESSA: la pagina si compone", pagina)
        self.assertEqual(emessi, [("r320", "attico-320")], "PREMESSA: e' la pagina col modulo")
        self.assertIn("recBox", pagina, "PREMESSA: il modulo del voto c'e'")
        self.assertIn("Attico Vista Colosseo", pagina)


class TestUnAnnuncioVaOnlineSoloSeDiceDoveSta(unittest.TestCase):
    """18/11, difetto di LEGGE vivo (`casa-test` a Roma, paese 'XX', senza CIN, pubblicata):
    `_manca_per_pubblicare` e' la regola unica di ogni strada verso la vetrina. Le guardie
    complete stanno in `test_cin_italia.TestPolicyItalia`; queste sono qui perche' il giudice
    della CI (`mutazione_prodotto.py --diff`) accende il test DEDICATO del modulo: nella PR #329
    quattro guasti delle righe nuove sopravvivevano perche' nessuna prova di questo file li
    guardava (fase83 :1207 `in`/`and`, :1217 `is`, :12650 `==`)."""
    CIN = "IT012034B4ABC1DEFG"

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "h@paese.it", "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        self.tk = {"X-Host-Token": c["token"]}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _pub(self, slug, paese, cin="", stato=None):
        corpo = {"slug": slug, "titolo": "Casa", "citta": "Roma", "paese": paese, "cin": cin,
                 "prezzo_notte_cents": 10000, "capacita": 2}
        if stato:
            corpo["stato"] = stato
        s, o = self.g("POST", "/api/host/pubblica", corpo, self.tk)
        return s, o.get("errore")

    def test_in_italia_senza_CIN_no_all_estero_si(self):
        # :1207 -- `in PAESI_ITALIA` rovesciato, o `and` al posto di `or`, cambia uno dei due
        self.assertEqual((422, "cin_obbligatorio_italia"), self._pub("casa-it", "IT"))
        self.assertEqual((201, None), self._pub("casa-es", "ES"))
        self.assertEqual((201, None), self._pub("casa-it-cin", "IT", self.CIN))

    def test_la_bozza_si_salva_la_pubblicazione_no(self):
        # :12650 -- la regola vale SOLO per 'pubblicato': la bozza senza CIN si salva
        self.assertEqual((201, None), self._pub("casa-bozza", "IT", stato="bozza"))
        self.assertEqual((422, "cin_obbligatorio_italia"),
                         self._pub("casa-pubb", "IT", stato="pubblicato"))

    def test_il_pulsante_Pubblica_rilegge_l_annuncio_salvato(self):
        # :1217 -- l'annuncio c'e': la regola si applica ai suoi dati salvati
        self.assertEqual((201, None), self._pub("casa-st", "IT", stato="bozza"))
        s, o = self.g("POST", "/api/host/stato", {"slug": "casa-st", "stato": "pubblicato"},
                      self.tk)
        self.assertEqual((422, "cin_obbligatorio_italia"), (s, o.get("errore")))
        self.assertEqual("bozza", self.sis.catalogo.dettaglio_owner("casa-st")["stato"])

    def test_senza_paese_non_va_online(self):
        self.assertEqual((422, "paese_obbligatorio"), self._pub("casa-xx", "XX", self.CIN))

    def test_la_ripubblicazione_dell_admin_segue_la_stessa_regola(self):
        # :3876/:3885 -- «ripubblica» dell'admin: rifiutato senza CIN, eseguito coi dati giusti
        ak = {"X-Admin-Key": "ak"}
        self.assertEqual((201, None), self._pub("casa-adm", "IT", stato="bozza"))
        s, o = self.g("POST", "/api/admin/alloggio_stato",
                      {"slug": "casa-adm", "stato": "pubblicato"}, ak)
        self.assertEqual((422, "rifiutato", "cin_obbligatorio_italia", "bozza"),
                         (s, o.get("stato"), o.get("errore"),
                          self.sis.catalogo.dettaglio_owner("casa-adm")["stato"]))
        self.assertEqual((201, None), self._pub("casa-adm-ok", "ES", stato="bozza"))
        s, o = self.g("POST", "/api/admin/alloggio_stato",
                      {"slug": "casa-adm-ok", "stato": "pubblicato"}, ak)
        self.assertEqual((200, "pubblicato"), (s, o.get("stato")))


class _Registro(logging.Handler):
    """Raccoglie le righe del registro del server senza pretendere che ce ne siano
    (`assertLogs` fallisce se non ne arriva nessuna; `assertNoLogs` c'e' solo da Python 3.10)."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.righe = []

    def emit(self, record):
        self.righe.append(record.getMessage())

    def __enter__(self):
        logging.getLogger("core_auto.server").addHandler(self)
        return self

    def __exit__(self, *_a):
        logging.getLogger("core_auto.server").removeHandler(self)


def _aspetta_i_giri_seo(caso):
    """Aspetta i fili «seo-*» ancora in volo (di qualunque prova) e pretende che siano finiti."""
    for f in threading.enumerate():
        if f.name.startswith("seo-") and f is not threading.current_thread():
            f.join(30)
    vivi = [f.name for f in threading.enumerate() if f.name.startswith("seo-")]
    caso.assertEqual([], vivi, "giri SEO ancora in volo dopo 30 s")


class TestUnSalvataggioLentoNonFaDoppioni(unittest.TestCase):
    """19/11, difetto vivo visto dal fondatore: UN gesto, TRE annunci identici (#139-#141,
    09:51:27, 09:51:46, 09:52:02). `_host_pubblica` aspettava il motore SEO (Overpass muto:
    20 s di attesa) prima di rispondere; il pannello dopo 15 s dice «connessione lenta,
    riprova», l'annuncio era gia' salvato, e ogni «riprova» ne creava un altro. Due rimedi:
    il motore SEO gira DOPO la risposta, e la `chiave_invio` del pannello fa di un invio
    ripetuto lo STESSO annuncio (come la chiave di idempotenza di Stripe)."""

    def setUp(self):
        # i giri SEO lasciati in volo da una prova di prima (anche di un'altra classe) rendono il
        # posto sul semaforo che trovano e tolgono dalla tabella il posto del loro host: si
        # aspettano PRIMA di rifare i posti, o sporcano questa prova (pr-test-analyzer,
        # silent-failure-hunter e python-reviewer, 20/11). Prima della cartella temporanea: se
        # l'attesa fallisce, non resta niente da pulire (code-reviewer 20/11)
        _aspetta_i_giri_seo(self)
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        # la memoria degli invii e' del processo: ogni prova parte pulita (code-review 19/11)
        for nome in ("_SLUG_PRENOTATI", "_INVII_PUBBLICA", "_IN_VOLO", "_SEO_PER_HOST"):
            getattr(fase83_server, nome).clear()
        getattr(fase83_server, "_SEO_IN_ATTESA", {}).clear()     # punto (5) del 20/11
        # ...e anche i posti del motore SEO (code-review 19/11 sera). Il motore e' finto e non
        # aspetta niente: le prove non chiedono ai servizi veri.
        fase83_server._POSTI_SEO = threading.BoundedSemaphore(fase83_server._TETTO_SEO_IN_CORSO)

        class MotoreFermo:
            def su_pubblicazione(self, *_a, **_k):
                return None

        self.r._motore_seo_cache = MotoreFermo()
        self.tk = self._registra("h@doppioni.it")

    def tearDown(self):
        # ogni prova chiude i suoi giri SEO e li lascia a posto: posti tutti liberi, nessun host
        try:
            _aspetta_i_giri_seo(self)
            self.assertEqual({}, fase83_server._SEO_PER_HOST)
            self.assertEqual({}, getattr(fase83_server, "_SEO_IN_ATTESA", {}))
            self.assertEqual(fase83_server._TETTO_SEO_IN_CORSO, fase83_server._POSTI_SEO._value)
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _registra(self, email):
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": email, "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        return {"X-Host-Token": c["token"]}

    def _nuovo(self, chiave, prezzo=200, tk=None, paese="ES", titolo="Test non prenotabile",
               **extra):
        # come il pannello: slug VUOTO = annuncio nuovo, lo slug lo genera il server
        corpo = {"slug": "", "titolo": titolo, "citta": "Livigno",
                 "paese": paese, "prezzo_notte_cents": prezzo, "capacita": 2}
        if chiave is not None:
            corpo["chiave_invio"] = chiave
        corpo.update(extra)
        return self.g("POST", "/api/host/pubblica", corpo, tk or self.tk)

    def _annunci(self, tk=None):
        s, o = self.g("GET", "/api/host/alloggi", None, tk or self.tk)
        _deve(s == 200, s, o)
        return sorted(a["slug"] for a in o["alloggi"])

    def test_lo_stesso_invio_ripetuto_resta_un_annuncio(self):
        s1, o1 = self._nuovo("invio-a1b2c3d4", prezzo=200)
        s2, o2 = self._nuovo("invio-a1b2c3d4", prezzo=250)   # il «riprova» dopo i 15 s
        self.assertEqual((201, 201), (s1, s2), (o1, o2))
        self.assertEqual(o1["slug"], o2["slug"], "il riprova ha creato un SECONDO annuncio")
        self.assertEqual([o1["slug"]], self._annunci())
        # vince l'ultimo invio: l'host ha corretto il prezzo prima di riprovare
        self.assertEqual(250, self.sis.catalogo.dettaglio_owner(o1["slug"])["prezzo_base_cents"])

    def test_invii_diversi_fanno_annunci_diversi(self):
        _, o1 = self._nuovo("invio-uno-111111")
        _, o2 = self._nuovo("invio-due-222222")
        _, o3 = self._nuovo(None)                  # pannello vecchio, senza chiave: come prima
        self.assertEqual(3, len({o1["slug"], o2["slug"], o3["slug"]}), (o1, o2, o3))

    def test_un_invio_rifiutato_non_tiene_l_indirizzo(self):
        # in Italia senza CIN: rifiutato, l'annuncio non nasce
        s, o = self._nuovo("invio-rifiuto-77", paese="IT")
        self.assertEqual((422, "cin_obbligatorio_italia"), (s, o.get("errore")))
        # l'indirizzo e' di nuovo libero per il prossimo annuncio...
        _, altro = self._nuovo(None)
        self.assertEqual("test-non-prenotabile", altro["slug"])
        # ...e la chiave rifiutata non punta li': il suo riprova fa un annuncio suo
        s, mio = self._nuovo("invio-rifiuto-77")
        self.assertEqual(201, s, mio)
        self.assertEqual(["test-non-prenotabile", "test-non-prenotabile-2"], self._annunci())

    def test_un_riprova_rifiutato_non_perde_l_annuncio_gia_nato(self):
        _, o1 = self._nuovo("invio-nato-8888")
        s, o2 = self._nuovo("invio-nato-8888", paese="IT")      # rifiutato: senza CIN
        self.assertEqual(422, s, o2)
        _, o3 = self._nuovo("invio-nato-8888", prezzo=260)
        self.assertEqual(o1["slug"], o3["slug"])
        self.assertEqual([o1["slug"]], self._annunci())

    def test_la_stessa_chiave_di_un_altro_host_non_tocca_il_mio_annuncio(self):
        _, mio = self._nuovo("invio-comune-333")
        altro = self._registra("altro@doppioni.it")
        s, suo = self._nuovo("invio-comune-333", tk=altro)
        self.assertEqual(201, s, suo)
        self.assertNotEqual(mio["slug"], suo["slug"])
        self.assertEqual([mio["slug"]], self._annunci())
        self.assertEqual([suo["slug"]], self._annunci(altro))

    def _gara(self, chiave_prima, chiave_seconda):
        # il secondo invio arriva mentre il primo e' ancora dentro `pubblica`
        vero, vero_slug = self.sis.catalogo.pubblica, self.r._slug_per_invio
        esiti, fili, scelto = [], [], threading.Event()

        def secondo():
            esiti.append(self._nuovo(chiave_seconda, prezzo=300))

        def slug_segnato(*a, **k):
            try:
                return vero_slug(*a, **k)
            finally:
                if fili and threading.current_thread() is fili[0]:
                    scelto.set()

        def pubblica_lenta(*a, **k):
            if not fili:
                fili.append(threading.Thread(target=secondo))
                fili[0].start()
                # il secondo ha scelto il suo indirizzo mentre il primo e' qui dentro: il punto
                # della gara e' garantito, non affidato a un'attesa a occhio (revisione 20/11)
                self.assertTrue(scelto.wait(5), "il secondo invio non ha scelto l'indirizzo")
            return vero(*a, **k)

        with mock.patch.object(self.sis.catalogo, "pubblica", pubblica_lenta), \
                mock.patch.object(self.r, "_slug_per_invio", slug_segnato):
            esiti.append(self._nuovo(chiave_prima))
            fili[0].join(5)
        self.assertTrue(scelto.is_set())
        self.assertFalse(fili[0].is_alive(), "il secondo invio e' rimasto bloccato")
        self.assertEqual([201, 201], [s for s, _ in esiti], esiti)
        return self._annunci()

    def _raffica(self, chiavi):
        # tutti gli invii partono NELLO STESSO ISTANTE (la prova regina delle skill scaricate il
        # 19/11: samber api-idempotency-retry «N identical concurrent requests, exactly one side
        # effect»; yaklang race-condition «20-100 copies as simultaneously as possible»)
        cancello, esiti = threading.Barrier(len(chiavi)), []

        def invio(ch):
            # un errore dentro il filo si scrive nell'esito: prima restava solo «manca un
            # esito», senza dire quale errore (silent-failure-hunter 20/11)
            try:
                cancello.wait(5)
                esiti.append(self._nuovo(ch)[0])
            except Exception as e:
                esiti.append(repr(e))

        fili = [threading.Thread(target=invio, args=(ch,)) for ch in chiavi]
        for f in fili:
            f.start()
        for f in fili:
            f.join(20)
        self.assertEqual([], [f.name for f in fili if f.is_alive()], "invii rimasti appesi")
        self.assertEqual([201] * len(chiavi), esiti, esiti)
        return self._annunci()

    def test_venti_invii_identici_insieme_fanno_un_annuncio(self):
        self.assertEqual(1, len(self._raffica(["invio-raffica-0000"] * 20)))

    def test_venti_annunci_diversi_insieme_sono_venti(self):
        self.assertEqual(20, len(self._raffica(["invio-raffica-%04d" % i for i in range(20)])))

    def test_due_invii_insieme_restano_un_annuncio(self):
        self.assertEqual(1, len(self._gara("invio-gara-4444", "invio-gara-4444")))

    def test_due_annunci_nuovi_insieme_non_si_sovrascrivono(self):
        # stesso titolo, stesso istante, invii DIVERSI: prima prendevano lo stesso indirizzo
        # e il secondo scriveva sopra il primo (da due host diversi: un annuncio rubato)
        self.assertEqual(2, len(self._gara("invio-gara-5555", "invio-gara-6666")))
        # e senza chiave (pannello vecchio): altri due annunci, non uno
        self.assertEqual(4, len(self._gara(None, None)))

    # ── i rilievi delle revisioni indipendenti dello stesso giorno (code-review, silent-failure-
    #    hunter, differential-review): ognuno qui sotto e' stato visto ROSSO prima del rimedio.

    def test_una_chiave_scritta_male_non_fa_rispondere_500(self):
        # una lista non si puo' usare come chiave di un dizionario: il `finally` esplodeva e
        # l'host riceveva un errore del server al posto di «serve il CIN». Solo con la memoria
        # degli invii NON vuota (Python non calcola la chiave su un dizionario vuoto): come in
        # produzione, dove c'e' sempre l'invio di qualcun altro.
        self._nuovo("invio-di-un-altro-1")
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, o = self._nuovo([1, 2], paese="IT")
        self.assertEqual((422, "cin_obbligatorio_italia"), (s, o.get("errore")))
        self.assertTrue(any("chiave_invio_non_valida" in r for r in reg.output), reg.output)

    def test_un_riprova_con_un_altra_casa_non_sovrascrive_la_prima(self):
        # risposta persa, poi l'host scrive un'ALTRA casa e preme Pubblica con la stessa chiave
        _, prima = self._nuovo("invio-impronta-1", titolo="Baita sul lago")
        _, altra = self._nuovo("invio-impronta-1", titolo="Attico in centro")
        self.assertNotEqual(prima["slug"], altra["slug"])
        self.assertEqual("Baita sul lago",
                         self.sis.catalogo.dettaglio_owner(prima["slug"])["titolo"])
        self.assertEqual(2, len(self._annunci()))

    def test_un_invio_rifiutato_non_libera_cio_che_un_altro_in_volo_sta_salvando(self):
        # B (valido) e' dentro `pubblica`; A, stessa chiave, viene rifiutato e finisce prima;
        # C, il riprova dopo, deve ritrovare l'annuncio di B -- non farne un secondo
        vero = self.sis.catalogo.pubblica
        dentro, libera, esiti = threading.Event(), threading.Event(), []

        def pubblica_trattenuta(*a, **k):
            dentro.set()
            libera.wait(5)
            return vero(*a, **k)

        with mock.patch.object(self.sis.catalogo, "pubblica", pubblica_trattenuta):
            b = threading.Thread(target=lambda: esiti.append(self._nuovo("invio-volo-999")))
            b.start()
            self.assertTrue(dentro.wait(5))
            s, o = self._nuovo("invio-volo-999", paese="IT")       # A: senza CIN, rifiutato
            self.assertEqual(422, s, o)
            libera.set()
            b.join(5)
        self.assertEqual(201, esiti[0][0], esiti)
        _, c = self._nuovo("invio-volo-999", prezzo=270)
        self.assertEqual(esiti[0][1]["slug"], c["slug"])
        self.assertEqual(1, len(self._annunci()), self._annunci())

    def test_la_proprieta_si_controlla_nello_stesso_gesto_del_salvataggio(self):
        # fra il controllo «e' tuo?» e il salvataggio, un ALTRO host crea lo stesso indirizzo:
        # prima il salvataggio di A lo riassegnava ad A (annuncio rubato a B)
        altro = self._registra("b@doppioni.it")
        vera = self.r._geocodifica_se_serve
        fatto = []

        def nel_mezzo(dati):
            if not fatto:
                fatto.append(None)   # prima della chiamata: quella di B ripassa di qui
                fatto[0] = self.g("POST", "/api/host/pubblica", {
                    "slug": dati["slug"], "titolo": "Casa di B", "citta": "Livigno",
                    "paese": "ES", "prezzo_notte_cents": 900, "capacita": 2}, altro)
            return vera(dati)

        with mock.patch.object(self.r, "_geocodifica_se_serve", nel_mezzo):
            s, o = self._nuovo("invio-furto-1234")
        self.assertEqual(201, fatto[0][0], fatto)
        slug = fatto[0][1]["slug"]
        self.assertEqual((403, "non_tuo"), (s, o.get("errore")))
        self.assertEqual("Casa di B", self.sis.catalogo.dettaglio_owner(slug)["titolo"])
        self.assertEqual([slug], self._annunci(altro))
        # e la chiave di A non resta legata all'annuncio di B: il suo riprova ne fa uno suo
        s, mio = self._nuovo("invio-furto-1234")
        self.assertEqual(201, s, mio)
        self.assertNotEqual(slug, mio["slug"])

    def test_l_operatore_non_sposta_l_annuncio_di_un_host_su_un_altro(self):
        hk = {"X-Host-Key": "hk"}
        _, a = self._nuovo("invio-operatore-1", tk=hk, host_id="host-A")
        _, b = self._nuovo("invio-operatore-1", tk=hk, host_id="host-B")
        self.assertNotEqual(a["slug"], b["slug"])
        self.assertEqual("host-A", self.sis.catalogo.host_di_alloggio(a["slug"]))

    def test_un_catalogo_che_non_risponde_si_scrive_nel_registro(self):
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                s, _o = self._nuovo("invio-catalogo-77")
        # proprieta' non verificabile: si nega (fail-closed), col motivo vero -- 503 «riprova»,
        # non piu' 403 «non e' tuo» sul suo annuncio nuovo (punto (1) del 20/11)
        self.assertEqual(503, s)
        self.assertTrue(any("invio_non_verificabile" in r for r in reg.output), reg.output)
        # mutazione 20/11: i due `exc_info=True` cambiavano senza che nessuno lo vedesse; un
        # ERROR senza traccia dice «catalogo muto» ma non dove ne' perche'
        for codice in ("invio_non_verificabile", "slug_non_verificabile"):
            righe = [r for r in reg.records if codice in r.getMessage()]
            self.assertTrue(righe and righe[0].exc_info, (codice, reg.output))
        # e cosa lascia (revisione 20/11): la chiave resta legata allo slug (non si sa di chi
        # e'), ma niente resta «in volo» o prenotato...
        legate = list(fase83_server._INVII_PUBBLICA.values())
        self.assertEqual(1, len(legate), legate)
        self.assertEqual({}, fase83_server._IN_VOLO)
        self.assertEqual({}, fase83_server._SLUG_PRENOTATI)
        # ...e tornato il catalogo, il riprova salva su quello stesso slug: un annuncio, non due
        s, o = self._nuovo("invio-catalogo-77")
        self.assertEqual(201, s, o)
        self.assertEqual([legate[0][0]], self._annunci())

    def test_il_motore_seo_ha_un_tetto_di_lavori_insieme(self):
        chiamati, libera = [], threading.Event()

        class MotoreMuto:
            def su_pubblicazione(self, det, *_a, **_k):
                chiamati.append(det["slug"])
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        self.assertEqual(4, tetto)
        # un host diverso per ogni lavoro: un host solo ne tiene al piu' uno (vedi sotto)
        host = [self.tk] + [self._registra("tetto%d@doppioni.it" % i) for i in range(1, tetto)]
        # ...e quello «oltre» e' di un host NUOVO: col primo host sarebbe finito nella sua coda,
        # e la prova misurava il posto per host invece del tetto generale (revisione 20/11)
        oltre = self._registra("oltre@doppioni.it")
        try:
            for i in range(tetto):
                self._nuovo("invio-tetto-%04d" % i, titolo="Casa %d" % i, tk=host[i])
            for _ in range(50):
                if len(chiamati) == tetto:
                    break
                time.sleep(0.05)
            # ⛔ CI 20/11 (PR #334): col mutante blocking=False -> True questo salvataggio
            #    aspettava un posto TENENDO la serratura dei posti, e i quattro giri SEO, per
            #    chiudere, aspettavano quella serratura: blocco eterno, giro di mutazione «non
            #    determinabile». In un filo a tempo; se resta appeso lo si sblocca dal semaforo.
            with _Registro() as reg:
                filo = threading.Thread(target=lambda: self._nuovo(
                    "invio-tetto-oltre", titolo="Casa oltre", tk=oltre), daemon=True)
                filo.start()
                filo.join(5)
                appeso = filo.is_alive()
                if appeso:
                    fase83_server._POSTI_SEO.release()
                    filo.join(5)
            self.assertFalse(appeso, "a tetto pieno il salvataggio ASPETTA un posto SEO: la "
                                     "richiesta del pannello resta appesa")
            in_volo = len(chiamati)
        finally:
            libera.set()
        self.assertEqual(tetto, in_volo, chiamati)
        # punto (5) del 20/11: a tetto pieno la casa NON salta i motori (prima: `seo_saltato`
        # «tetto_pieno»): aspetta il suo turno e ci arriva quando un giro finisce
        self.assertEqual([], [r for r in reg.righe if "seo_saltato" in r])
        for _ in range(100):
            if "casa-oltre" in chiamati:
                break
            time.sleep(0.05)
        self.assertIn("casa-oltre", chiamati, "a tetto pieno la casa di un host nuovo non e' "
                                             "mai arrivata ai motori")
        # finiti i lavori, il posto torna libero (si riprova per un po': i fili chiudono da soli)
        for i in range(40):
            self._nuovo("invio-tetto-dopo-%02d" % i, titolo="Casa dopo %d" % i)
            time.sleep(0.05)
            if any(s.startswith("casa-dopo") for s in chiamati):
                break
        self.assertTrue(any(s.startswith("casa-dopo") for s in chiamati), chiamati)

    def test_a_tetto_pieno_il_salvataggio_non_aspetta_un_posto(self):
        """Mutazione n.6 (20/11), punto rimasto NON DETERMINABILE: `acquire(blocking=False)`
        reso bloccante faceva restare APPESA la richiesta di pubblicazione finche' un giro SEO
        non finiva (e i test scadevano senza dirlo). La prova ora lo vede in 5 secondi."""
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        for i in range(tetto):
            self.assertEqual("parti", self.r._prendi_posto_seo("pieno-%d" % i, "casa-%d" % i))
        esito = []
        filo = threading.Thread(
            target=lambda: esito.append(self.r._prendi_posto_seo("oltre", "casa-oltre")),
            daemon=True)
        try:
            filo.start()
            filo.join(5)
            self.assertFalse(filo.is_alive(), "a tetto pieno il salvataggio ASPETTA un posto: "
                             "la richiesta del pannello resta appesa")
            # punto (5) del 20/11: non salta, va in sala d'attesa (e il filo risponde subito)
            self.assertEqual(["in_attesa"], esito)
            self.assertEqual({"oltre": {"casa-oltre": None}}, fase83_server._SEO_IN_ATTESA)
            # il primo giro che finisce passa il posto a chi aspetta, senza renderlo
            self.assertEqual(("oltre", "casa-oltre"), self.r._prossimo_seo("pieno-0"))
            self.assertEqual({}, fase83_server._SEO_IN_ATTESA)
            self.assertEqual(0, fase83_server._POSTI_SEO._value)
        finally:
            # Il filo appeso tiene la serratura dei posti: `_prossimo_seo` lo aspetterebbe per
            # sempre (prova appesa invece che rossa). Lo si sblocca da fuori, sul semaforo.
            sbloccato = filo.is_alive()
            if sbloccato:
                fase83_server._POSTI_SEO.release()
                filo.join(5)
            for h in list(fase83_server._SEO_PER_HOST):
                fase83_server._SEO_PER_HOST.pop(h)
            getattr(fase83_server, "_SEO_IN_ATTESA", {}).clear()
            fase83_server._POSTI_SEO = threading.BoundedSemaphore(tetto)

    def test_la_sala_d_attesa_ha_un_tetto_e_oltre_si_dice(self):
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        try:
            for i in range(tetto):
                self.assertEqual("parti", self.r._prendi_posto_seo("p-%d" % i, "c-%d" % i))
            with mock.patch.object(fase83_server, "_HOST_SEO_IN_ATTESA", 1, create=True):
                self.assertEqual("in_attesa", self.r._prendi_posto_seo("a1", "x"))
                self.assertEqual("in_attesa", self.r._prendi_posto_seo("a1", "y"))
                self.assertEqual("tetto_pieno", self.r._prendi_posto_seo("a2", "z"))
        finally:
            fase83_server._SEO_PER_HOST.clear()
            getattr(fase83_server, "_SEO_IN_ATTESA", {}).clear()
            fase83_server._POSTI_SEO = threading.BoundedSemaphore(tetto)

    def test_la_sala_d_attesa_di_un_host_si_ferma_al_confine_esatto(self):
        # mutazione PR #335 (riga 13080, `>=` -> `>`): con la coda d'attesa dell'host gia' a
        # _CODA_SEO_PER_HOST case, una casa NUOVA e' «coda_piena»; una gia' in attesa no
        tetto, coda = fase83_server._TETTO_SEO_IN_CORSO, fase83_server._CODA_SEO_PER_HOST
        try:
            for i in range(tetto):
                self.assertEqual("parti", self.r._prendi_posto_seo("p-%d" % i, "c-%d" % i))
            for i in range(coda):
                self.assertEqual("in_attesa", self.r._prendi_posto_seo("a1", "casa-%d" % i))
            self.assertEqual("coda_piena", self.r._prendi_posto_seo("a1", "casa-oltre"))
            self.assertEqual("in_attesa", self.r._prendi_posto_seo("a1", "casa-0"))
            self.assertEqual(coda, len(fase83_server._SEO_IN_ATTESA["a1"]))
        finally:
            fase83_server._SEO_PER_HOST.clear()
            getattr(fase83_server, "_SEO_IN_ATTESA", {}).clear()
            fase83_server._POSTI_SEO = threading.BoundedSemaphore(tetto)

    def test_un_filo_che_non_parte_passa_il_posto_a_chi_aspetta(self):
        # mutazione PR #335 (riga 13055, `is None` -> `is not None`): se il filo non parte e il
        # posto passa a un host in attesa, si fa partire il SUO giro (col guasto restava appeso
        # per sempre); senza nessuno in attesa il posto torna libero e si esce senza errori
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        chiamate = []

        def filo(target, args, name, daemon):
            chiamate.append(args)
            if len(chiamate) == 1:
                raise RuntimeError("can't start new thread")
            return types.SimpleNamespace(start=lambda: None)

        try:
            for i in range(tetto):
                self.assertEqual("parti", self.r._prendi_posto_seo("p-%d" % i, "c-%d" % i))
            self.assertEqual("in_attesa", self.r._prendi_posto_seo("chi-aspetta", "casa-w"))
            with mock.patch.object(fase83_server, "_FILO_SEO", filo):
                with self.assertLogs("core_auto.server", level="WARNING"):
                    self.r._lancia_giro_seo(None, "c-0", "p-0")
            self.assertEqual([(None, "c-0", "p-0"), (None, "casa-w", "chi-aspetta")], chiamate)
            self.assertIn("chi-aspetta", fase83_server._SEO_PER_HOST)
            chiamate.clear()
            with mock.patch.object(fase83_server, "_FILO_SEO", filo):
                with self.assertLogs("core_auto.server", level="WARNING"):
                    self.r._lancia_giro_seo(None, "c-1", "p-1")
            self.assertEqual([(None, "c-1", "p-1")], chiamate)
            self.assertNotIn("p-1", fase83_server._SEO_PER_HOST)
        finally:
            fase83_server._SEO_PER_HOST.clear()
            getattr(fase83_server, "_SEO_IN_ATTESA", {}).clear()
            fase83_server._POSTI_SEO = threading.BoundedSemaphore(tetto)

    def test_un_giro_seo_fermato_da_un_errore_grave_rende_il_posto(self):
        """Mutazione n.6 (20/11), punto SOPRAVVISSUTO: `if prossimo is not None` nel `finally`
        del giro SEO. Un errore che `except Exception` non prende (qui un BaseException) ferma
        il giro a meta': il posto deve tornare libero e le case in coda vanno dichiarate perse,
        o quell'host non avvisa piu' i motori fino al riavvio."""
        class Fermo(BaseException):
            pass

        class MotoreCheSiFerma:
            def su_pubblicazione(self, *_a, **_k):
                raise Fermo()

        self.r._motore_seo_cache = MotoreCheSiFerma()
        self.assertEqual("parti", self.r._prendi_posto_seo("h-fermo", "casa-a"))
        self.assertEqual("in_coda", self.r._prendi_posto_seo("h-fermo", "casa-b"))
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            with self.assertRaises(Fermo):
                self.r._seo_su_pubblicazione({"slug": "casa-a"}, "casa-a", "h-fermo")
        self.assertEqual({}, fase83_server._SEO_PER_HOST,
                         "il giro fermato tiene ancora il posto dell'host")
        self.assertEqual(fase83_server._TETTO_SEO_IN_CORSO, fase83_server._POSTI_SEO._value,
                         "il giro fermato non ha reso il posto sul semaforo")
        self.assertTrue(any("giro_interrotto" in r and "casa-b" in r for r in reg.output),
                        reg.output)

    def test_un_a_capo_in_host_o_slug_non_scrive_righe_false_nel_registro(self):
        """CodeQL py/log-injection sulla PR #334 (20/11): host e slug finivano nel registro cosi'
        com'erano. L'host di un invio da operatore arriva dal corpo della richiesta: con un «a
        capo» dentro scriveva nel registro una riga intera inventata (un falso `codice:`)."""
        falso = "h\nSEO | codice: falso | messaggio: riga inventata"

        def senza_a_capo(reg, codice):
            righe = [r.getMessage() for r in reg.records if codice in r.getMessage()]
            self.assertTrue(righe, "premessa: nessuna riga %s nel registro" % codice)
            for riga in righe:
                self.assertNotIn("\n", riga, "%s: riga falsa nel registro" % codice)

        # (1) e (2): tetto pieno e coda piena, da un invio da OPERATORE (host dal corpo)
        for esito in ("tetto_pieno", "coda_piena"):
            self.r._prendi_posto_seo = lambda chi, slug, e=esito: e
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, o = self.g("POST", "/api/host/pubblica",
                              {"slug": "", "titolo": "Casa %s" % esito, "citta": "Livigno",
                               "paese": "ES", "prezzo_notte_cents": 200, "capacita": 2,
                               "host_id": falso, "chiave_invio": "invio-acapo-%s" % esito},
                              {"X-Host-Key": "hk"})
            self.assertEqual(201, s, o)
            senza_a_capo(reg, "motivo: " + esito)
        del self.r._prendi_posto_seo
        # (3): giro interrotto, con uno slug in coda che porta un a capo
        self.assertEqual("parti", self.r._prendi_posto_seo(falso, "casa-a"))
        self.assertEqual("in_coda", self.r._prendi_posto_seo(falso, "casa\nb"))
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            self.r._rendi_posto_seo(falso)
        senza_a_capo(reg, "giro_interrotto")

        # (4): invio non verificabile col catalogo muto
        def muto(_slug):
            raise OSError("catalogo muto")
        self.r._sys.catalogo.host_di_alloggio = muto
        voce = (falso, "invio-acapo-4", "casa")
        fase83_server._INVII_PUBBLICA[voce] = ("casa\nz", time.time())
        fase83_server._IN_VOLO["casa\nz"] = 1
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            self.r._chiudi_invio("casa\nz", voce, 500)
        senza_a_capo(reg, "invio_non_verificabile")

    def test_un_host_solo_non_occupa_tutti_i_posti_del_motore_seo(self):
        # adversarial-modeler 19/11 sera: un host che salva di continuo mentre Overpass e' muto
        # teneva TUTTI i posti, e gli annunci degli altri host non avvisavano piu' i motori
        chiamati, libera = [], threading.Event()

        class MotoreMuto:
            def su_pubblicazione(self, det, *_a, **_k):
                chiamati.append(det["slug"])
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        altro = self._registra("vittima@doppioni.it")
        try:
            for i in range(getattr(fase83_server, "_TETTO_SEO_IN_CORSO", 4) + 1):
                self._nuovo("invio-ingordo-%04d" % i, titolo="Ingordo %d" % i)
            self._nuovo("invio-vittima-0001", titolo="Casa della vittima", tk=altro)
            for _ in range(60):
                if "casa-della-vittima" in chiamati:
                    break
                time.sleep(0.05)
            # contati PRIMA di liberare: dopo, il filo dell'ingordo fa la sua coda (20/11)
            visti = list(chiamati)
        finally:
            libera.set()
        self.assertIn("casa-della-vittima", visti, visti)
        self.assertEqual(1, sum(s.startswith("ingordo") for s in visti), visti)

    def test_il_filo_seo_non_trattiene_lo_spegnimento_e_i_suoi_errori_hanno_la_traccia(self):
        # mutazione 19/11 sera: `daemon=True` e i due `exc_info=True` cambiavano senza che
        # nessuna prova se ne accorgesse. Un filo NON daemon tiene vivo il processo allo
        # spegnimento (il deploy aspetta Overpass); un avviso senza traccia non dice dove.
        visto = []

        class MotoreRotto:
            def su_pubblicazione(self, *_a, **_k):
                visto.append(threading.current_thread().daemon)
                raise RuntimeError("overpass muto")

        self.r._motore_seo_cache = MotoreRotto()
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, o = self._nuovo("invio-filo-0001")
            for _ in range(60):
                if any("seo_fallito" in r.getMessage() for r in reg.records):
                    break
                time.sleep(0.05)
        self.assertEqual(201, s, o)
        self.assertEqual([True], visto)
        rotto = [r for r in reg.records if "seo_fallito" in r.getMessage()]
        self.assertTrue(rotto and rotto[0].exc_info, reg.output)
        self.assertIn(o["slug"], rotto[0].getMessage())

    def test_un_filo_seo_che_non_parte_lo_dice_e_rende_il_posto(self):
        tetto = getattr(fase83_server, "_TETTO_SEO_IN_CORSO", 4)
        with mock.patch.object(fase83_server, "_FILO_SEO",
                               side_effect=RuntimeError("can't start new thread")):
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, o = self._nuovo("invio-filo-0002")
        self.assertEqual(201, s, o)
        partito = [r for r in reg.records if "seo_non_avviato" in r.getMessage()]
        self.assertTrue(partito and partito[0].exc_info, reg.output)
        self.assertEqual(tetto, fase83_server._POSTI_SEO._value, "il posto non e' tornato")
        self.assertEqual({}, getattr(fase83_server, "_SEO_PER_HOST", {}))

    def test_la_memoria_di_un_invio_dura_ventiquattro_ore_giuste(self):
        # mutazione 19/11 sera: `>` -> `>=` sul confine delle 24 ore non lo vedeva nessuno
        durata = fase83_server._DURATA_INVIO_S
        with mock.patch.object(fase83_server, "_adesso_invii", return_value=1000.0):
            _, prima = self._nuovo("invio-orologio-1")
        with mock.patch.object(fase83_server, "_adesso_invii", return_value=1000.0 + durata):
            _, stessa = self._nuovo("invio-orologio-1")
        self.assertEqual(prima["slug"], stessa["slug"], "allo scoccare delle 24 ore e' ancora "
                                                         "lo stesso invio")
        with mock.patch.object(fase83_server, "_adesso_invii",
                               return_value=1001.0 + 2 * durata):
            _, dopo = self._nuovo("invio-orologio-1")
        self.assertNotEqual(prima["slug"], dopo["slug"], "dopo le 24 ore e' un invio nuovo")

    def test_un_indirizzo_prenotato_resta_tale_fino_alle_ventiquattro_ore(self):
        durata = fase83_server._DURATA_INVIO_S
        fase83_server._SLUG_PRENOTATI["test-non-prenotabile"] = 1000.0
        with mock.patch.object(fase83_server, "_adesso_invii", return_value=1000.0 + durata):
            _, o = self._nuovo(None)
        self.assertEqual("test-non-prenotabile-2", o["slug"])
        fase83_server._SLUG_PRENOTATI["test-non-prenotabile"] = 1000.0
        with mock.patch.object(fase83_server, "_adesso_invii", return_value=1001.0 + durata):
            _, o = self._nuovo(None, titolo="Test non prenotabile")
        self.assertEqual("test-non-prenotabile", o["slug"], "la prenotazione scaduta resta")

    def test_l_operatore_senza_host_non_crea_annunci_senza_proprietario(self):
        # silent-failure-hunter 19/11 sera temeva che gli invii dell'operatore SENZA host_id
        # (proprietario vuoto nella memoria degli invii) si sovrascrivessero fra loro. Non
        # possono: un annuncio senza host e' rifiutato prima. Chiuso con questa misura.
        hk = {"X-Host-Key": "hk"}
        for titolo in ("Una casa", "Altra casa"):
            s, o = self._nuovo("invio-operatore-9", tk=hk, titolo=titolo)
            self.assertEqual((422, "host_id_non_valido"), (s, o.get("dettaglio")), o)
        self.assertEqual({}, fase83_server._INVII_PUBBLICA)

    def test_il_salvataggio_non_aspetta_il_motore_seo(self):
        chiamato, libera = threading.Event(), threading.Event()

        class MotoreMuto:   # come Overpass il 19/11: risponde dopo 20 secondi
            def su_pubblicazione(self, *_a, **_k):
                chiamato.set()
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        t0 = time.monotonic()
        try:
            s, o = self._nuovo("invio-seo-55555")
            durata = time.monotonic() - t0
        finally:
            libera.set()
        self.assertEqual(201, s, o)
        self.assertLess(durata, 3.0, "il salvataggio ha aspettato il motore SEO: l'host vede "
                                     "«connessione lenta, riprova» e l'annuncio raddoppia")
        self.assertTrue(chiamato.wait(5), "il motore SEO non e' piu' stato chiamato")

    # --- mutazione n.4 (20/11): una prova per ogni punto sopravvissuto -----------------------

    def test_l_operatore_da_a_ogni_host_il_suo_giro_seo(self):
        # `chi = hid or str(dati.get("host_id") or "")`: per l'operatore (chiave host, senza
        # token) il posto SEO e' dell'host per cui pubblica. Con un `and` al posto di un `or`
        # tutti gli invii dell'operatore finivano sullo stesso posto, e il secondo host saltava
        chiamati, libera = [], threading.Event()

        class MotoreMuto:
            def su_pubblicazione(self, det, *_a, **_k):
                chiamati.append(det["slug"])
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        hk = {"X-Host-Key": "hk"}
        try:
            sa, a = self._nuovo("invio-op-seo-a1", tk=hk, host_id="host-A", titolo="Casa di A")
            sb, b = self._nuovo("invio-op-seo-b1", tk=hk, host_id="host-B", titolo="Casa di B")
            for _ in range(60):
                if len(chiamati) == 2:
                    break
                time.sleep(0.05)
        finally:
            libera.set()
        self.assertEqual((201, 201), (sa, sb), (a, b))
        self.assertEqual(sorted([a["slug"], b["slug"]]), sorted(chiamati))

    def test_a_posti_pieni_un_host_nuovo_non_resta_appeso(self):
        # `_POSTI_SEO.acquire(blocking=False)`: a posti pieni il salvataggio di un host NUOVO
        # salta il giro SEO e risponde. Se aspettasse il posto, terrebbe la serratura dei posti
        # e i giri in corso non potrebbero renderlo: il salvataggio resterebbe appeso per sempre
        chiamati, libera = [], threading.Event()

        class MotoreMuto:
            def su_pubblicazione(self, det, *_a, **_k):
                chiamati.append(det["slug"])
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        tetto = getattr(fase83_server, "_TETTO_SEO_IN_CORSO", 4)
        host = [self.tk] + [self._registra("pieno%d@doppioni.it" % i) for i in range(1, tetto)]
        nuovo = self._registra("nuovo@doppioni.it")
        esito = []
        try:
            for i in range(tetto):
                self._nuovo("invio-pieno-%04d" % i, titolo="Piena %d" % i, tk=host[i])
            for _ in range(60):
                if len(chiamati) == tetto:
                    break
                time.sleep(0.05)
            self.assertEqual(tetto, len(chiamati), chiamati)
            with _Registro() as reg:
                t = threading.Thread(target=lambda: esito.append(self._nuovo(
                    "invio-pieno-oltre", titolo="Casa oltre", tk=nuovo)), daemon=True)
                t.start()
                t.join(3)
                appeso = t.is_alive()
                if appeso:      # si sblocca a mano, o le prove dopo resterebbero ferme
                    fase83_server._POSTI_SEO.release()
                    t.join(5)
        finally:
            libera.set()
        self.assertFalse(appeso, "a posti pieni il salvataggio aspettava un posto SEO")
        self.assertEqual(201, esito[0][0], esito)
        # punto (5) del 20/11: risponde subito E la casa aspetta il turno invece di saltare
        self.assertEqual([], [r for r in reg.righe if "seo_saltato" in r])
        for _ in range(100):
            if "casa-oltre" in chiamati:
                break
            time.sleep(0.05)
        self.assertIn("casa-oltre", chiamati)

    def test_un_invio_riuscito_non_interroga_il_catalogo_alla_fine(self):
        # `_chiudi_invio`: dopo un 201 l'annuncio e' nel catalogo e la chiave resta sua; non
        # c'e' niente da verificare. Con l'`or` cambiato in `and` la chiusura richiedeva il
        # catalogo dopo ogni salvataggio riuscito (e con il catalogo muto scriveva un ERROR finto)
        voce = ("host-x", "invio-chiuso-01", "casa|livigno")
        fase83_server._INVII_PUBBLICA[voce] = ("casa-chiusa", time.monotonic())
        fase83_server._IN_VOLO["casa-chiusa"] = 1
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio",
                               side_effect=sqlite3.OperationalError("database is locked")) as m:
            self.r._chiudi_invio("casa-chiusa", voce, 201)
        m.assert_not_called()
        self.assertEqual("casa-chiusa", fase83_server._INVII_PUBBLICA[voce][0])
        self.assertNotIn("casa-chiusa", fase83_server._IN_VOLO)

    def test_un_invio_fallito_non_stacca_la_chiave_che_ora_indica_un_altro_annuncio(self):
        # `_chiudi_invio`: un invio vecchio sullo slug S1 fallisce DOPO che la stessa chiave e'
        # stata legata a S2 (24 ore passate mentre era in volo, e un riprova ha fatto S2). La
        # chiave non e' piu' di S1: non si tocca. Con l'`or` cambiato in `and` si staccava da S2,
        # e il riprova seguente creava un TERZO annuncio
        voce = ("host-y", "invio-vecchio-01", "casa|livigno")
        fase83_server._INVII_PUBBLICA[voce] = ("casa-s2", time.monotonic())
        fase83_server._IN_VOLO["casa-s1"] = 1
        fase83_server._SLUG_PRENOTATI["casa-s1"] = time.monotonic()
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio",
                               wraps=self.sis.catalogo.host_di_alloggio) as m:
            self.r._chiudi_invio("casa-s1", voce, 422)
        self.assertEqual("casa-s2", fase83_server._INVII_PUBBLICA.get(voce, ("staccata",))[0])
        m.assert_not_called()
        self.assertNotIn("casa-s1", fase83_server._SLUG_PRENOTATI)

    def test_un_invio_senza_chiave_non_tocca_la_memoria_degli_invii(self):
        # D19: lo stato «impossibile» costruito a mano. Senza chiave (`voce` None) la chiusura
        # non legge la memoria degli invii: anche se ci fosse una voce None, non si sfoglia
        # `voce[0]` (TypeError) e non si chiede niente al catalogo
        fase83_server._INVII_PUBBLICA[None] = ("casa-senza", time.monotonic())
        fase83_server._IN_VOLO["casa-senza"] = 1
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio") as m:
            self.r._chiudi_invio("casa-senza", None, 422)
        m.assert_not_called()
        self.assertEqual("casa-senza", fase83_server._INVII_PUBBLICA[None][0])

    def test_il_motore_seo_si_costruisce_alla_prima_chiamata(self):
        # `_motore_seo`: senza motore gia' pronto lo costruisce (fase173) una volta sola. Col
        # primo `is None` rovesciato non lo costruiva mai e ogni giro SEO falliva
        del self.r._motore_seo_cache
        finto = object()
        with mock.patch("fase173_motore_seo.crea_motore_da_sistema",
                        return_value=finto) as crea:
            self.assertIs(finto, self.r._motore_seo())
            self.assertIs(finto, self.r._motore_seo())
        crea.assert_called_once_with(self.sis)

    def test_scegliere_un_indirizzo_senza_prenotarlo_non_lo_tiene(self):
        # `_slug_unico(prenota=False)`: l'importazione e gli altri chiamanti senza `prenota`
        # scelgono l'indirizzo e basta; prenotarlo per 24 ore lo toglierebbe al prossimo
        primo = self.r._slug_unico("Casa Importata", "Roma")
        secondo = self.r._slug_unico("Casa Importata", "Roma")
        self.assertEqual(("casa-importata", "casa-importata"), (primo, secondo))
        self.assertEqual({}, fase83_server._SLUG_PRENOTATI)

    # --- revisioni 20/11: il secondo salvataggio veloce dello STESSO host -------------------

    def _motore_trattenuto(self):
        # il primo giro resta fermo finche' la prova non lo libera (Overpass muto); i giri
        # dopo passano subito. Ogni giro scrive slug e prezzo che il motore ha ricevuto
        chiamati, libera = [], threading.Event()

        class MotoreMuto:
            def su_pubblicazione(self, det, *_a, **_k):
                chiamati.append((det["slug"], det["prezzo_notte_cents"]))
                libera.wait(10)

        self.r._motore_seo_cache = MotoreMuto()
        return chiamati, libera

    def _aspetta(self, condizione, volte=100):
        for _ in range(volte):
            if condizione():
                return True
            time.sleep(0.05)
        return False

    def test_il_secondo_salvataggio_veloce_avvisa_comunque_i_motori(self):
        # code-review 20/11: l'host salva la casa A e subito la casa B mentre il giro di A e'
        # ancora fermo su Overpass. Il posto dell'host era occupato e B saltava l'avviso
        # (`seo_saltato`): con IndexNow acceso in produzione, B non arrivava mai ai motori
        chiamati, libera = self._motore_trattenuto()
        try:
            with self.assertLogs("core_auto.server", level="INFO") as reg:
                fase83_server.logger.info("inizio")
                _, a = self._nuovo("invio-veloce-a1", titolo="Casa A")
                self.assertTrue(self._aspetta(lambda: len(chiamati) == 1), chiamati)
                _, b = self._nuovo("invio-veloce-b1", titolo="Casa B")
                # la casa B e' davvero in coda (non arrivata per un'altra strada)
                self.assertEqual([{b["slug"]: None}], list(fase83_server._SEO_PER_HOST.values()))
                libera.set()
                self.assertTrue(self._aspetta(lambda: len(chiamati) == 2), chiamati)
        finally:
            libera.set()
        self.assertEqual([a["slug"], b["slug"]], [s for s, _ in chiamati])
        self.assertFalse(any("seo_saltato" in r for r in reg.output), reg.output)
        self.assertTrue(self._aspetta(lambda: fase83_server._SEO_PER_HOST == {}),
                        fase83_server._SEO_PER_HOST)
        self.assertEqual(fase83_server._TETTO_SEO_IN_CORSO, fase83_server._POSTI_SEO._value)

    def test_due_salvataggi_della_stessa_casa_in_coda_avvisano_l_ultimo(self):
        # mentre il giro di A e' fermo, l'host corregge B due volte: in coda resta l'ultima
        # versione di B (un avviso per casa, col prezzo giusto), non due avvisi ne' il vecchio
        chiamati, libera = self._motore_trattenuto()
        try:
            _, a = self._nuovo("invio-coda-a1", titolo="Casa A")
            self.assertTrue(self._aspetta(lambda: len(chiamati) == 1), chiamati)
            _, b = self._nuovo("invio-coda-b1", titolo="Casa B", prezzo=300)
            self._nuovo("invio-coda-b1", titolo="Casa B", prezzo=350)
            libera.set()
            self.assertTrue(self._aspetta(lambda: len(chiamati) >= 2), chiamati)
            self.assertTrue(self._aspetta(lambda: fase83_server._SEO_PER_HOST == {}))
        finally:
            libera.set()
        self.assertEqual([(a["slug"], 200), (b["slug"], 350)], chiamati)

    def test_la_coda_avvisa_la_casa_com_e_quando_tocca_a_lei(self):
        # code-reviewer 20/11: due salvataggi della stessa casa quasi insieme; quello partito
        # prima legge la scheda (300), quello dopo salva 350 e la mette in coda, poi il primo
        # scrive in coda la sua scheda VECCHIA sopra la nuova: ai motori arrivava il 300.
        # Qui la lettura in ritardo si imita: durante il secondo salvataggio il catalogo
        # restituisce la scheda di prima. La coda deve rileggere la casa quando tocca a lei
        chiamati, libera = self._motore_trattenuto()
        try:
            self._nuovo("invio-fresca-a1", titolo="Casa A")
            self.assertTrue(self._aspetta(lambda: len(chiamati) == 1), chiamati)
            _, b = self._nuovo("invio-fresca-b1", titolo="Casa B", prezzo=300)
            vecchia = self.sis.catalogo.dettaglio(b["slug"])
            with mock.patch.object(self.sis.catalogo, "dettaglio", return_value=vecchia):
                self._nuovo("invio-fresca-b1", titolo="Casa B", prezzo=350)
            libera.set()
            self.assertTrue(self._aspetta(lambda: len(chiamati) >= 2), chiamati)
            self.assertTrue(self._aspetta(lambda: fase83_server._SEO_PER_HOST == {}))
        finally:
            libera.set()
        self.assertEqual([("casa-a", 200), (b["slug"], 350)], chiamati)

    def test_la_coda_di_un_host_non_prende_i_posti_degli_altri(self):
        # la coda di un host non occupa posti del tetto generale: mentre l'host 1 ha un giro
        # fermo e uno in coda, gli altri tre host trovano ancora il loro posto
        chiamati, libera = self._motore_trattenuto()
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        altri = [self._registra("coda%d@doppioni.it" % i) for i in range(1, tetto)]
        try:
            self._nuovo("invio-posti-a1", titolo="Casa A")
            self._nuovo("invio-posti-b1", titolo="Casa B")
            for i, tk in enumerate(altri):
                self._nuovo("invio-posti-x%d" % i, titolo="Altra %d" % i, tk=tk)
            self.assertTrue(self._aspetta(lambda: len(chiamati) == tetto), chiamati)
            in_volo = sorted(s for s, _ in chiamati)
            in_coda = [list(q) for q in fase83_server._SEO_PER_HOST.values() if q]
        finally:
            libera.set()
        self.assertEqual(sorted(["casa-a"] + ["altra-%d" % i for i in range(tetto - 1)]),
                         in_volo)
        self.assertEqual([["casa-b"]], in_coda)

    def test_la_coda_di_un_host_ha_un_tetto(self):
        # una coda senza limite e' memoria che cresce a ogni salvataggio di un host che non
        # smette: oltre il tetto il salvataggio lo dice nel registro e non si mette in coda
        chiamati, libera = self._motore_trattenuto()
        coda = fase83_server._CODA_SEO_PER_HOST
        try:
            self._nuovo("invio-tettocoda-00", titolo="Casa ferma")
            self.assertTrue(self._aspetta(lambda: len(chiamati) == 1), chiamati)
            for i in range(coda):
                self._nuovo("invio-tettocoda-%02d" % (i + 1), titolo="Casa %d" % i)
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                self._nuovo("invio-tettocoda-oltre", titolo="Casa oltre")
            libera.set()
            self.assertTrue(self._aspetta(lambda: len(chiamati) == coda + 1), chiamati)
            self.assertTrue(self._aspetta(lambda: fase83_server._SEO_PER_HOST == {}))
        finally:
            libera.set()
        self.assertTrue(any("seo_saltato" in r and "coda_piena" in r and "casa-oltre" in r
                            for r in reg.output), reg.output)
        self.assertNotIn("casa-oltre", [s for s, _ in chiamati])

    def test_venti_case_dello_stesso_host_insieme_arrivano_tutte_ai_motori(self):
        # gara (barriera da 20) mentre il motore e' fermo: un giro in corso, 19 in coda; finito
        # il primo, lo stesso filo le fa tutte, ognuna una volta, e i posti tornano liberi
        chiamati, libera = self._motore_trattenuto()
        try:
            case = self._raffica(["invio-coda20-%04d" % i for i in range(20)])
            self.assertEqual(20, len(case))
            # uno in corso, diciannove davvero in coda (non arrivati per un'altra strada)
            self.assertEqual([19], [len(q) for q in fase83_server._SEO_PER_HOST.values()])
            libera.set()
            self.assertTrue(self._aspetta(lambda: len(chiamati) >= 20, 200), chiamati)
            self.assertTrue(self._aspetta(lambda: fase83_server._SEO_PER_HOST == {}))
        finally:
            libera.set()
        self.assertEqual(sorted(case), sorted(s for s, _ in chiamati))

    def test_rendere_un_posto_che_nessuno_tiene_non_regala_un_posto(self):
        # D19, lo stato «impossibile» costruito a mano: un «rendi» per un host che non ha un
        # giro (un secondo rendi, o un filo che rende dopo che il suo posto e' gia' stato reso)
        # non tocca il semaforo. Prima rilasciava comunque: col tetto pieno regalava un quinto
        # posto, col tetto vuoto esplodeva (silent-failure-hunter 20/11)
        tetto = fase83_server._TETTO_SEO_IN_CORSO
        self.assertEqual("parti", self.r._prendi_posto_seo("host-1", "casa-1"))
        self.r._rendi_posto_seo("host-1")
        self.r._rendi_posto_seo("host-1")
        self.r._rendi_posto_seo("host-mai-visto")
        self.assertEqual(tetto, fase83_server._POSTI_SEO._value)
        self.assertEqual({}, fase83_server._SEO_PER_HOST)

    # --- prove mancanti segnalate dalle revisioni del 20/11 --------------------------------

    def test_la_chiave_dell_invio_ha_confini_esatti(self):
        # `_CHIAVE_INVIO_OK`: da 8 a 64 fra lettere senza accento, cifre, «-» e «_», e TUTTA la
        # chiave (un a-capo in fondo non passa)
        dati = {"titolo": " Casa ", "citta": "ROMA"}
        for chiave, buona in (("a" * 7, False), ("a" * 8, True), ("a" * 64, True),
                              ("a" * 65, False), ("", False), ("abcdefgh\n", False),
                              ("abcd.efgh", False), ("abcd efgh", False), ("àbcdefgh", False),
                              ("Ab-_09xyz", True)):
            with self.subTest(chiave=chiave):
                voce = self.r._voce_invio("h1", dict(dati, chiave_invio=chiave))
                self.assertEqual(("h1", chiave, "casa|roma") if buona else None, voce)

    def test_la_stessa_casa_scritta_diversa_e_lo_stesso_invio(self):
        # l'impronta della casa ignora maiuscole e spazi ai lati; una citta' diversa e' un'altra
        _, a = self._nuovo("invio-impronta-2", titolo="Baita sul lago")
        _, b = self._nuovo("invio-impronta-2", titolo="  BAITA SUL LAGO ")
        self.assertEqual(a["slug"], b["slug"])
        _, c = self._nuovo("invio-impronta-2", titolo="Baita sul lago", citta="Bormio")
        self.assertNotEqual(a["slug"], c["slug"])
        self.assertEqual(2, len(self._annunci()))

    def test_un_annuncio_gia_esistente_non_usa_la_memoria_degli_invii(self):
        # slug scritto = modifica di un annuncio: la chiave non si ricorda e non si prenota
        # niente, per l'host, per un altro host e per l'operatore
        altro = self._registra("esplicito@doppioni.it")
        for i, (tk, extra) in enumerate(((self.tk, {}), (altro, {}),
                                         ({"X-Host-Key": "hk"}, {"host_id": "host-op"}))):
            corpo = dict({"slug": "casa-esplicita-%d" % i, "titolo": "Casa", "citta": "Livigno",
                          "paese": "ES", "prezzo_notte_cents": 200, "capacita": 2,
                          "chiave_invio": "invio-esplicito-1"}, **extra)
            s, o = self.g("POST", "/api/host/pubblica", corpo, tk)
            self.assertEqual(201, s, o)
            self.assertEqual(({}, {}, {}), (fase83_server._INVII_PUBBLICA,
                                            fase83_server._IN_VOLO,
                                            fase83_server._SLUG_PRENOTATI))

    def test_un_catalogo_che_si_rompe_nel_salvare_non_lascia_l_invio_appeso(self):
        with mock.patch.object(self.sis.catalogo, "pubblica",
                               side_effect=sqlite3.OperationalError("disk I/O error")):
            try:
                s, _o = self._nuovo("invio-rotto-0001")
            except sqlite3.OperationalError:
                s = "eccezione"
        self.assertNotEqual(201, s)
        # l'annuncio non e' nato: niente in volo, niente prenotato, la chiave si stacca...
        self.assertEqual(({}, {}, {}), (fase83_server._INVII_PUBBLICA, fase83_server._IN_VOLO,
                                        fase83_server._SLUG_PRENOTATI))
        # ...e il riprova salva davvero, una volta sola
        s, o = self._nuovo("invio-rotto-0001")
        self.assertEqual(201, s, o)
        self.assertEqual([o["slug"]], self._annunci())

    def test_queste_prove_non_cambiano_orologio_e_fili_a_tutto_il_processo(self):
        """Punto (9) del 20/11: `mock.patch("time.monotonic")` e `threading.Thread` sostituiti
        in `fase83_server.threading` cambiano l'orologio e i fili di TUTTO il processo per la
        durata della prova (limitatori, fili delle email, giri SEO di altre prove). Il server
        ha i suoi due punti per le prove: `_adesso_invii` e `_FILO_SEO`."""
        import ast
        import inspect
        import textwrap
        # l'ALBERO, non il testo (sbaglio S6): un commento che nomina la patch non conta
        albero = ast.parse(textwrap.dedent(inspect.getsource(TestUnSalvataggioLentoNonFaDoppioni)))
        trovati = []
        for n in ast.walk(albero):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr in ("patch", "object") and n.args):
                continue
            primo = ast.unparse(n.args[0]) if hasattr(ast, "unparse") else ""
            secondo = n.args[1].value if (len(n.args) > 1
                                          and isinstance(n.args[1], ast.Constant)) else None
            if (isinstance(n.args[0], ast.Constant) and n.args[0].value == "time.monotonic") \
                    or (secondo == "Thread" and primo == "fase83_server.threading"):
                trovati.append(n.lineno)
        self.assertEqual([], trovati, "righe della classe che cambiano orologio o fili a tutto "
                                      "il processo")


class TestGliInviiASequenzeCasuali(unittest.TestCase):
    """19/11, skill property-based-testing (Trail of Bits): sequenze CASUALI di invii nuovi,
    riprova con la stessa casa, riprova con un'altra casa, invii rifiutati, due host. Quattro
    regole che valgono dopo OGNI passo, qualunque sia l'ordine:
    1. un annuncio non cambia MAI proprietario;
    2. un annuncio salvato non sparisce e non cambia casa (titolo);
    3. per ogni (host, chiave, casa) c'e' al piu' UN annuncio;
    4. un invio riuscito con una coppia (chiave, casa) mai vista aggiunge esattamente UN
       annuncio; una gia' vista non ne aggiunge."""

    def test_le_quattro_regole_reggono_su_ogni_sequenza(self):
        from hypothesis import settings, strategies as st
        from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
        caso = self

        class Invii(RuleBasedStateMachine):
            def __init__(self):
                super().__init__()
                b = TestUnSalvataggioLentoNonFaDoppioni("test_invii_diversi_fanno_annunci_diversi")
                b.setUp()
                self.b = b
                self.host = [b.tk, b._registra("h2@stati.it")]
                self.visti = {}         # (host, chiave, casa) -> slug
                self.proprietario = {}  # slug -> indice dell'host
                self.casa_di = {}       # slug -> titolo

            def teardown(self):
                self.b.tearDown()

            def _tutti(self):
                return {s for i in range(2) for s in self.b._annunci(self.host[i])}

            @rule(h=st.integers(0, 1),
                  chiave=st.sampled_from(["invio-aaaa1111", "invio-bbbb2222", "invio-cccc3333",
                                          None]),
                  casa=st.sampled_from(["Baita", "Attico", "Loft"]),
                  rifiutato=st.booleans())
            def invia(self, h, chiave, casa, rifiutato):
                prima = self._tutti()
                s, o = self.b._nuovo(chiave, tk=self.host[h], titolo=casa,
                                     paese="IT" if rifiutato else "ES")
                dopo = self._tutti()
                if rifiutato:
                    caso.assertEqual(422, s, o)
                    caso.assertEqual(prima, dopo)
                    return
                caso.assertEqual(201, s, o)
                slug = o["slug"]
                voce = (h, chiave, casa)
                if chiave is not None and voce in self.visti:
                    caso.assertEqual(self.visti[voce], slug)       # regola 3
                    caso.assertEqual(prima, dopo)                  # regola 4
                else:
                    caso.assertNotIn(slug, prima)
                    caso.assertEqual(prima | {slug}, dopo)         # regola 4
                    if chiave is not None:
                        self.visti[voce] = slug
                    self.proprietario[slug] = h
                    self.casa_di[slug] = casa

            @invariant()
            def nessun_annuncio_cambia_proprietario_ne_casa(self):
                for i in range(2):
                    for slug in self.b._annunci(self.host[i]):
                        caso.assertEqual(self.proprietario.get(slug), i, slug)   # regola 1
                for slug, casa in self.casa_di.items():                          # regola 2
                    caso.assertEqual(casa,
                                     self.b.sis.catalogo.dettaglio_owner(slug)["titolo"])

        # ⛔ SENZA la fase che RIDUCE il controesempio (19/11 sera): ogni passo ricrea un
        #    sistema con i suoi database, e sotto mutazione la riduzione durava oltre il tempo
        #    concesso -- 20 punti «non esaminati». La sequenza che fallisce si stampa lo stesso.
        # ⛔ E le stesse sequenze a ogni giro (revisione 20/11): a caso, un mutante poteva
        #    morire in un giro e sopravvivere nel successivo, e la CI diventare rossa a sorte.
        from hypothesis import Phase
        Invii.TestCase.settings = settings(max_examples=60, stateful_step_count=12,
                                           deadline=None, derandomize=True, database=None,
                                           phases=(Phase.explicit, Phase.generate))
        Invii.TestCase("runTest").runTest()


class TestLaCodaSeoASequenzeCasuali(unittest.TestCase):
    """20/11, skill property-based-testing (Trail of Bits): la coda SEO per host contro un
    MODELLO scritto a parte. Salvataggi, fine di un giro e giri interrotti in ordine casuale;
    dopo ogni passo: posti presi = giri in corso (mai oltre il tetto), coda di un host mai oltre
    il suo tetto, e ogni casa salvata arriva al motore nella sua ULTIMA versione, oppure il
    salvataggio ha detto «pieno» o il giro interrotto l'ha dichiarata persa."""

    def test_la_coda_seo_segue_il_modello(self):
        from hypothesis import Phase, settings, strategies as st
        from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule
        R = fase83_server.RouterHTTP
        caso = self

        class Coda(RuleBasedStateMachine):
            def __init__(self):
                super().__init__()
                # i fili SEO di altre prove renderebbero il posto sul semaforo di questa
                # (code-reviewer 20/11): si aspettano prima
                _aspetta_i_giri_seo(caso)
                self.vecchi = (fase83_server._POSTI_SEO, dict(fase83_server._SEO_PER_HOST),
                               dict(fase83_server._SEO_IN_ATTESA))
                fase83_server._SEO_PER_HOST.clear()
                fase83_server._SEO_IN_ATTESA.clear()
                fase83_server._POSTI_SEO = threading.BoundedSemaphore(
                    fase83_server._TETTO_SEO_IN_CORSO)
                self.giro = {}      # host -> casa che il motore sta facendo
                self.coda = {}      # host -> {casa: None}, in ordine d'arrivo
                self.attesa = {}    # host -> {casa: None}: aspettano un posto (punto (5) 20/11)
                self.ultima = {}    # (host, casa) -> ultima versione salvata (il catalogo)
                self.arrivata = {}  # (host, casa) -> ultima versione arrivata al motore
                self.persa = set()  # (host, casa) dichiarate non avvisate

            def prendi_entro_5_secondi(self, h, casa):
                # ⛔ CI 20/11 (PR #334, giudice --diff): col mutante blocking=False -> True un
                #    salvataggio a tetto pieno ASPETTAVA un posto per sempre e la prova restava
                #    ferma -- punto «non determinabile», CI rossa. In un filo a tempo: se resta
                #    appeso si sblocca a mano e la prova FALLISCE, cioe' il mutante muore.
                esito = []
                filo = threading.Thread(
                    target=lambda: esito.append(R._prendi_posto_seo(h, casa)), daemon=True)
                filo.start()
                filo.join(5)
                if filo.is_alive():
                    fase83_server._POSTI_SEO.release()
                    filo.join(5)
                    caso.fail("il salvataggio di %s/%s aspetta un posto SEO invece di "
                              "rispondere subito" % (h, casa))
                return esito[0]

            def teardown(self):
                fase83_server._POSTI_SEO, vecchia, attesa = self.vecchi
                fase83_server._SEO_PER_HOST.clear()
                fase83_server._SEO_PER_HOST.update(vecchia)
                fase83_server._SEO_IN_ATTESA.clear()
                fase83_server._SEO_IN_ATTESA.update(attesa)

            @rule(h=st.sampled_from("abcdef"), casa=st.sampled_from("xyz") | st.integers(0, 25),
                  v=st.integers(0, 9))
            def salva(self, h, casa, v):
                casa = str(casa)
                esito = self.prendi_entro_5_secondi(h, casa)
                self.ultima[(h, casa)] = v
                self.persa.discard((h, casa))
                tetto_coda = fase83_server._CODA_SEO_PER_HOST
                coda = self.coda.get(h, {})
                attesa = self.attesa.get(h)
                if h in self.giro:
                    if casa not in coda and len(coda) >= tetto_coda:
                        caso.assertEqual("coda_piena", esito)
                        self.persa.add((h, casa))
                    else:
                        caso.assertEqual("in_coda", esito)
                        coda[casa] = None
                        self.coda[h] = coda
                elif len(self.giro) >= fase83_server._TETTO_SEO_IN_CORSO:
                    # punto (5) del 20/11: niente salto, si aspetta il turno
                    if attesa is None and len(self.attesa) >= fase83_server._HOST_SEO_IN_ATTESA:
                        caso.assertEqual("tetto_pieno", esito)
                        self.persa.add((h, casa))
                    elif attesa is not None and casa not in attesa and len(attesa) >= tetto_coda:
                        caso.assertEqual("coda_piena", esito)
                        self.persa.add((h, casa))
                    else:
                        caso.assertEqual("in_attesa", esito)
                        self.attesa.setdefault(h, {})[casa] = None
                else:
                    caso.assertEqual("parti", esito)
                    resto = self.attesa.pop(h, {})
                    resto.pop(casa, None)
                    self.coda[h] = resto
                    self.giro[h] = casa
                    self.arrivata[(h, casa)] = v

            def passa_il_posto(self):
                # il primo host in attesa prende il posto: (host, prima casa), il resto in coda
                if not self.attesa:
                    return None
                b = next(iter(self.attesa))
                case = self.attesa.pop(b)
                prima = next(iter(case))
                del case[prima]
                self.coda[b] = case
                self.giro[b] = prima
                self.arrivata[(b, prima)] = self.ultima[(b, prima)]
                return b, prima

            def dopo_il_giro(self, h, dopo):
                coda = self.coda.get(h, {})
                if coda:
                    casa = next(iter(coda))
                    del coda[casa]
                    caso.assertEqual((h, casa), dopo)
                    self.giro[h] = casa
                    # il filo rilegge la casa adesso: arriva l'ultima versione salvata
                    self.arrivata[(h, casa)] = self.ultima[(h, casa)]
                else:
                    del self.giro[h]
                    self.coda.pop(h, None)
                    caso.assertEqual(self.passa_il_posto(), dopo)

            @precondition(lambda self: self.giro)
            @rule(data=st.data())
            def finisce_un_giro(self, data):
                h = data.draw(st.sampled_from(sorted(self.giro)))
                self.dopo_il_giro(h, R._prossimo_seo(h))

            @precondition(lambda self: self.giro)
            @rule(data=st.data())
            def un_giro_si_interrompe(self, data):
                h = data.draw(st.sampled_from(sorted(self.giro)))
                dopo = R._rendi_posto_seo(h)
                for casa in self.coda.pop(h, {}):
                    self.persa.add((h, casa))
                del self.giro[h]
                caso.assertEqual(self.passa_il_posto(), dopo)

            @invariant()
            def posti_e_code(self):
                tetto = fase83_server._TETTO_SEO_IN_CORSO
                caso.assertLessEqual(len(self.giro), tetto)
                caso.assertEqual(tetto - len(self.giro), fase83_server._POSTI_SEO._value)
                vera = {h: list(q) for h, q in fase83_server._SEO_PER_HOST.items()}
                caso.assertEqual({h: list(self.coda.get(h, {})) for h in self.giro}, vera)
                for q in vera.values():
                    caso.assertLessEqual(len(q), fase83_server._CODA_SEO_PER_HOST)
                # la sala d'attesa, nello stesso ordine d'arrivo, e mai con un posto libero
                caso.assertEqual([(h, list(q)) for h, q in self.attesa.items()],
                                 [(h, list(q)) for h, q in fase83_server._SEO_IN_ATTESA.items()])
                if self.attesa:
                    caso.assertEqual(tetto, len(self.giro), "c'e' chi aspetta col posto libero")

            def finisce_tutto(self):
                while self.giro:
                    h = sorted(self.giro)[0]
                    self.dopo_il_giro(h, R._prossimo_seo(h))

            @rule()
            def alla_fine_ogni_casa_arriva_nell_ultima_versione(self):
                self.finisce_tutto()
                for chiave, v in self.ultima.items():
                    if chiave not in self.persa:
                        caso.assertEqual(v, self.arrivata.get(chiave), chiave)
                caso.assertEqual({}, fase83_server._SEO_PER_HOST)
                caso.assertEqual({}, fase83_server._SEO_IN_ATTESA)

        # ⛔ SENZA la fase che riduce il controesempio, come la prova degli invii qui sopra
        #    (CI 20/11, PR #334): col mutante blocking=False -> True ogni sequenza ridotta
        #    ripeteva l'attesa di 5 s del salvataggio appeso, e il giro durava oltre il tempo
        #    concesso. La sequenza che fallisce si stampa lo stesso.
        Coda.TestCase.settings = settings(max_examples=300, stateful_step_count=60,
                                          deadline=None, derandomize=True, database=None,
                                          phases=(Phase.explicit, Phase.generate))
        # la sala d'attesa a 2 host (6 host nel modello): cosi' le sequenze passano anche dalla
        # sala piena, «tetto_pieno», che con 100 host non si raggiungerebbe mai
        with mock.patch.object(fase83_server, "_HOST_SEO_IN_ATTESA", 2):
            Coda.TestCase("runTest").runTest()


class TestArchivioMutoNonDiceNonETuo(unittest.TestCase):
    """20/11, punto (1) fuori lavoro dei doppioni: `_verifica_proprieta` col catalogo che non
    risponde diceva all'host «non_tuo» (403) sul SUO annuncio -- anche su quello che stava
    creando -- e scriveva un WARNING senza codice ne' annuncio. Il rifiuto resta (nessuna
    scrittura passa se il padrone non si legge), ma la risposta deve dire il vero: archivio
    non disponibile, riprova (503), e il registro dice quale annuncio e perche'."""

    S = "casa-mia"

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")

        class MotoreFermo:
            def su_pubblicazione(self, *_a, **_k):
                return None

        self.r._motore_seo_cache = MotoreFermo()
        self.tk = self._registra("padrone@muto.it")
        s, c = self.g("POST", "/api/host/pubblica", self._scheda(), self.tk)
        _deve(s == 201, s, c)
        _aspetta_i_giri_seo(self)

    def tearDown(self):
        _aspetta_i_giri_seo(self)
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    def _registra(self, email):
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": email, "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        return {"X-Host-Token": c["token"]}

    def _scheda(self):
        return {"slug": self.S, "titolo": "Casa mia", "citta": "Livigno", "paese": "ES",
                "prezzo_notte_cents": 200, "capacita": 2}

    def _rotte(self):
        S = self.S
        giorni = {"da": "2027-03-01", "a": "2027-03-05"}
        prezzo = {"unita_totali": 1, "prezzo_netto_cents": 10000}
        return [
            ("POST", "/api/host/pubblica", self._scheda(), None),
            ("GET", "/api/host/seo_report", None, {"alloggio_id": S}),
            ("POST", "/api/host/disponibilita",
             dict(prezzo, alloggio_id=S, giorno="2027-03-01"), None),
            ("POST", "/api/host/disponibilita_range", dict(prezzo, alloggio_id=S, **giorni), None),
            ("GET", "/api/host/metriche", None, {"alloggio": S}),
            ("GET", "/api/host/export", None, {"alloggio": S}),
            ("GET", "/api/host/calendario_prezzi", None, {"alloggio": S}),
            ("GET", "/api/host/ical_link", None, {"alloggio": S}),
            ("GET", "/api/host/alloggio", None, {"slug": S}),
            ("POST", "/api/host/stato", {"slug": S, "stato": "pausa"}, None),
            ("POST", "/api/host/alloggio_elimina", {"slug": S}, None),
            ("GET", "/api/host/calendario", None, dict(giorni, alloggio=S)),
            ("POST", "/api/host/ical", {"alloggio_id": S, "ical": "BEGIN:VCALENDAR\r\n"
                                        "END:VCALENDAR\r\n"}, None),
        ]

    def test_col_catalogo_muto_ogni_rotta_dell_host_dice_riprova_e_non_non_tuo(self):
        def muto(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")

        prima = self.sis.catalogo.dettaglio_owner(self.S)
        sbagliate = {}
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio", muto):
            for metodo, percorso, corpo, query in self._rotte():
                with self.assertLogs("core_auto.server", level="WARNING") as reg:
                    s, c = self.g(metodo, percorso, corpo, self.tk, query)
                # `riprova` e la traccia dell'errore vero: mutazione PR #335 (righe 2422-2423,
                # True -> False passava senza che nessuna prova se ne accorgesse)
                if (s, c.get("errore"), c.get("riprova")) != (503, "storage_non_disponibile",
                                                               True):
                    sbagliate[percorso] = (s, c)
                righe = [r for r in reg.records
                         if "codice: proprietario_non_verificabile" in r.getMessage()]
                # QUELL'errore, non «una traccia qualsiasi»: fuori da un `except` exc_info=True
                # registra (None, None, None), che e' vero (code-review 21/11)
                if not any("slug: " + self.S in r.getMessage() and r.exc_info
                           and isinstance(r.exc_info[1], sqlite3.OperationalError)
                           for r in righe):
                    sbagliate[percorso + " (registro)"] = reg.output
        self.assertEqual({}, sbagliate)
        # niente e' cambiato: l'annuncio c'e' ancora, com'era (stato, titolo, padrone)
        self.assertEqual(prima, self.sis.catalogo.dettaglio_owner(self.S))
        self.assertEqual(self._host_id(), self.sis.catalogo.host_di_alloggio(self.S))

    def test_col_catalogo_sano_l_annuncio_di_un_altro_resta_non_tuo(self):
        # l'altra direzione (regola ferrea 10): il 503 non deve prendere il posto del 403 vero
        altro = self._registra("altro@muto.it")
        for metodo, percorso, corpo, query in self._rotte():
            s, c = self.g(metodo, percorso, corpo, altro, query)
            self.assertEqual((403, "non_tuo"), (s, c.get("errore")), percorso)

    def test_decidere_una_richiesta_col_catalogo_muto_guarda_il_padrone_scritto(self):
        # mutazione PR #335 (riga 7508, tre mutanti sopravvissuti): col catalogo muto vale il
        # padrone scritto sulla richiesta. Se e' un ALTRO host: «non tua» (403), mai «riprova»;
        # se manca: «riprova» (503), mai un «non tua» che all'host vero direbbe il falso
        def muto(*_a, **_k):
            raise sqlite3.OperationalError("database is locked")

        hid = self._host_id()
        for padrone, atteso in (("un-altro-host", (403, "non_tua")),
                                (None, (503, "storage_non_disponibile"))):
            rec = {"riferimento": "R-335", "stato": "in_attesa_host", "alloggio_id": self.S}
            if padrone is not None:
                rec["host_id"] = padrone
            self.sis.pagamenti_pendenti = types.SimpleNamespace(
                info=lambda ref, rec=rec: dict(rec) if ref == "R-335" else None)
            with mock.patch.object(self.sis.catalogo, "host_di_alloggio", muto):
                with self.assertLogs("core_auto.server", level="WARNING"):
                    s, c = self.r._decidi_richiesta("R-335", hid, False)
            self.assertEqual(atteso, (s, (c or {}).get("errore")), padrone)

    def _host_id(self):
        return self.r._host_id_da_token(self.tk)


class TestLaChatDellOspiteConArchivioMuto(unittest.TestCase):
    """20/11, variante del punto (1) dei doppioni nella chat dell'OSPITE: `_voucher_chat_ctx`
    col catalogo che non risponde dava come padrone un finto host «host». Il messaggio (e la
    foto di prova di una controversia) finiva in una conversazione che il vero host non vede
    mai, e l'ospite leggeva «inviato». Ora: 503 riprova, registro col codice, niente scritto;
    leggere la propria chat resta possibile (non serve sapere chi e' l'host)."""

    def setUp(self):
        from fase57_vetrina import SchedaAlloggio
        d = self.dir = tempfile.mkdtemp()
        self._upload = mock.patch.dict(os.environ, {"UPLOAD_DIR": d + "/up"})
        self._upload.start()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_messaggi=f"{d}/m.db", db_pendenti=f"{d}/p.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak")
        self.sis.catalogo.pubblica(SchedaAlloggio(host_id="h1", slug="casa", titolo="Casa",
                                                  citta="Roma", prezzo_notte_cents=10000,
                                                  capacita=2))
        oggi = datetime.date.today()
        ci, co = oggi + datetime.timedelta(days=60), oggi + datetime.timedelta(days=61)
        self.sis.inventario.imposta_disponibilita("casa", ci.isoformat(), unita_totali=1,
                                                  prezzo_netto_cents=10000)
        s, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": ci.isoformat(), "check_out": co.isoformat(),
            "party": 2})
        _deve(s == 200, s, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "ospite@x.it"})
        _deve(s in (200, 201), s, b)
        self.v, self.rif = b["voucher_token"], b["riferimento"]

    def tearDown(self):
        self._upload.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    @staticmethod
    def _muto(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    def _scritti(self):
        return self.sis.messaggistica.thread(self.rif, "ospite")

    def test_col_catalogo_muto_l_ospite_sente_riprova_e_non_si_scrive_niente(self):
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJ"
               "RU5ErkJggg==")
        sbagliate = {}
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio", self._muto):
            for percorso, corpo in (
                    ("/api/voucher/messaggio", {"voucher_token": self.v, "testo": "Ciao"}),
                    ("/api/voucher/prova", {"voucher_token": self.v, "image_base64": png})):
                with self.assertLogs("core_auto.server", level="WARNING") as reg:
                    s, c = self.g("POST", percorso, corpo)
                if (s, c.get("errore")) != (503, "storage_non_disponibile"):
                    sbagliate[percorso] = (s, c)
                if not any("codice: proprietario_non_verificabile" in r
                           and "riferimento: " + self.rif in r for r in reg.output):
                    sbagliate[percorso + " (registro)"] = reg.output
        self.assertEqual({}, sbagliate)
        self.assertEqual([], self._scritti())
        self.assertEqual([], os.listdir(self.dir + "/up") if os.path.isdir(self.dir + "/up")
                         else [])

    def test_col_catalogo_muto_l_ospite_legge_la_sua_chat(self):
        s, _ = self.g("POST", "/api/voucher/messaggio", {"voucher_token": self.v, "testo": "Ciao"})
        self.assertEqual(201, s)
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio", self._muto):
            s, t = self.g("GET", "/api/voucher/messaggi", q={"voucher_token": self.v})
        self.assertEqual(200, s, t)
        self.assertEqual(["Ciao"], [m["testo"] for m in t["messaggi"]])

    def test_col_catalogo_sano_il_messaggio_arriva_al_vero_host(self):
        # l'altra direzione (regola ferrea 10): a catalogo sano si scrive e lo vede h1
        s, c = self.g("POST", "/api/voucher/messaggio", {"voucher_token": self.v, "testo": "Ciao"})
        self.assertEqual((201, "inviato"), (s, c.get("stato")))
        conv = self.sis.messaggistica.conversazioni_host("h1")
        self.assertEqual([self.rif], [x.get("prenotazione_id") for x in conv])
        self.assertEqual([], self.sis.messaggistica.conversazioni_host("host"))

    def test_alloggio_senza_padrone_non_scrive_col_finto_host(self):
        # silent-failure-hunter + code-review 20/11: alloggio cancellato dopo la prenotazione.
        # Una riga col finto «host» non la legge nessuno E nasconde all'host vero TUTTA la chat
        # (`thread` nega a chi non e' in ogni riga). Niente scritto, 410 e registro col codice.
        s, _ = self.g("POST", "/api/voucher/messaggio", {"voucher_token": self.v, "testo": "Prima"})
        self.assertEqual(201, s)
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio", lambda *_a, **_k: None):
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, c = self.g("POST", "/api/voucher/messaggio",
                              {"voucher_token": self.v, "testo": "C'e' qualcuno?"})
        self.assertEqual((410, "alloggio_non_disponibile"), (s, c.get("errore")))
        self.assertTrue(any("codice: padrone_sconosciuto" in r and self.rif in r
                            for r in reg.output), reg.output)
        self.assertEqual(["Prima"], [m["testo"] for m in self.sis.messaggistica.thread(self.rif, "h1")])

    def test_la_pagina_del_voucher_dice_all_ospite_se_il_messaggio_non_parte(self):
        # code-review 20/11: il pulsante «manda» guardava solo il 201; 503 riprova, 410 e la rete
        # caduta erano MUTI. Provato nel browser vero (Playwright, 503/410/rete: rosso su master,
        # verde dopo; script in Core_Auto_GUARDIE_PRONTE\...\errori_20_11\prova.js). Qui la guardia
        # di suite legge il gestore del pulsante nella pagina VERA: rete in try, ramo d'errore.
        from fase83_server import pagina_voucher_html
        with mock.patch.object(self.sis, "pagamenti_pendenti",
                               types.SimpleNamespace(info=lambda _r: {"stato": "pagato"})):
            html = pagina_voucher_html(self.sis, self.v, "it")
        inizio = html.index("chSend').onclick")
        gestore = html[inizio:html.index("chFile')", inizio)]
        for pezzo in ("try{", "catch(", "else{", "BVL.riprova", "BVL.op_ko", "status>=500"):
            self.assertIn(pezzo, gestore, gestore)

    def test_venti_prove_nello_stesso_istante_non_superano_il_tetto(self):
        # GARA (cassetta degli attrezzi 20/11): il tetto si contava PRIMA di salvare, senza
        # serratura -- 20 caricamenti insieme con la chat a una prova dal tetto ne facevano
        # passare 19 (misurato: 28 prove su un tetto di 10). Il tetto e' la difesa del disco.
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJ"
               "RU5ErkJggg==")
        corpo = {"voucher_token": self.v, "image_base64": png}
        for _ in range(fase83_server.MAX_PROVE_FOTO - 1):
            self.assertEqual(201, self.g("POST", "/api/voucher/prova", corpo)[0])
        barriera, stati = threading.Barrier(20), []

        def uno():
            barriera.wait()
            stati.append(self.g("POST", "/api/voucher/prova", corpo)[0])

        # la finestra fra «conto» e «salvo» si allarga a mano (50 ms): senza, la gara dipende
        # dai tempi della macchina e la guardia potrebbe non vederla (nella suite era verde
        # anche sul codice difettoso)
        vero = fase83_server.RouterHTTP._salva_foto_raw

        def lento(router, *a, **k):
            time.sleep(0.05)
            return vero(router, *a, **k)

        with mock.patch.object(fase83_server.RouterHTTP, "_salva_foto_raw", lento):
            fili = [threading.Thread(target=uno) for _ in range(20)]
            for f in fili:
                f.start()
            for f in fili:
                f.join(30)
        prove = [m for m in self._scritti() if "/uploads/" in m["testo"]]
        self.assertEqual(fase83_server.MAX_PROVE_FOTO, len(prove), sorted(stati))
        self.assertEqual((1, 19), (stati.count(201), stati.count(429)), sorted(stati))
        self.assertEqual(len(prove), len(os.listdir(self.dir + "/up")))

    def test_le_prove_non_contate_chiudono(self):
        # code-review 20/11: il tetto alle foto di prova e' cio' che impedisce di riempire il
        # disco. Se la chat non si legge il tetto non si conta: si nega (503), non si salva niente.
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJ"
               "RU5ErkJggg==")
        with mock.patch.object(self.sis.messaggistica, "thread", self._muto):
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, c = self.g("POST", "/api/voucher/prova",
                              {"voucher_token": self.v, "image_base64": png})
        # `riprova` e la traccia dell'errore vero: mutazione PR #335 (righe 3230-3231)
        self.assertEqual((503, "storage_non_disponibile", True),
                         (s, c.get("errore"), c.get("riprova")))
        self.assertTrue(any("codice: prove_non_contate" in r.getMessage()
                            and self.rif in r.getMessage() and r.exc_info
                            and isinstance(r.exc_info[1], sqlite3.OperationalError)
                            for r in reg.records), reg.output)
        self.assertEqual([], os.listdir(self.dir + "/up") if os.path.isdir(self.dir + "/up")
                         else [])


class TestIlTettoDeiPreventiviEmailReggeLaGara(unittest.TestCase):
    """GARA (cassetta degli attrezzi 20/11, variante della gara sulle foto di prova): il tetto
    per indirizzo di POST /api/preventivo/email si contava, poi si mandava l'email e SOLO DOPO si
    registrava l'invio, senza serratura -- 20 richieste insieme allo stesso indirizzo (date
    diverse) passavano tutte: 20 email a una persona ignara dal nostro dominio. Il tetto esiste
    proprio contro questo (test_abuso_email)."""

    def setUp(self):
        from fase57_vetrina import SchedaAlloggio
        self.sis = crea_sistema(ConfigCasaVIP(abilitato=True, segreto_hmac=b"0" * 32))
        inviate, serratura = self.inviate, self.serratura = [], threading.Lock()

        class Lento:
            def invia(self, dest, _ogg, _html):
                time.sleep(0.05)      # la finestra fra «conto» e «registro» si allarga a mano
                with serratura:
                    inviate.append(dest)
                return True

        self.sis.email_provider = Lento()
        self.sis.catalogo.pubblica(SchedaAlloggio(host_id="h", slug="casa-x", titolo="T",
                                                  citta="Roma", prezzo_notte_cents=10000,
                                                  capacita=2))
        self.oggi = datetime.date.today()
        for g in range(30, 60):
            self.sis.inventario.imposta_disponibilita(
                "casa-x", (self.oggi + datetime.timedelta(days=g)).isoformat(),
                unita_totali=1, prezzo_netto_cents=10000)
        self.r = crea_router(self.sis)

    def _chiedi(self, g):
        ci = self.oggi + datetime.timedelta(days=30 + g)
        return self.r.gestisci("POST", "/api/preventivo/email", body=json.dumps({
            "email": "vittima@estraneo.example", "alloggio_id": "casa-x",
            "check_in": ci.isoformat(),
            "check_out": (ci + datetime.timedelta(days=1)).isoformat()}))[0]

    def test_venti_richieste_insieme_non_superano_il_tetto(self):
        barriera, stati = threading.Barrier(20), []

        def una(g):
            barriera.wait()
            stati.append(self._chiedi(g))

        fili = [threading.Thread(target=una, args=(g,)) for g in range(20)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(30)
        self.assertEqual(fase83_server.MAX_PREVENTIVI_EMAIL_ORA, len(self.inviate), sorted(stati))
        self.assertEqual(fase83_server.MAX_PREVENTIVI_EMAIL_ORA, stati.count(200), sorted(stati))

    def test_il_tetto_regge_qualunque_sequenza(self):
        # property-based-testing (Trail of Bits) 20/11: invariante su sequenze casuali di
        # (indirizzo, date, invio riuscito o no, tempo che passa): per indirizzo mai piu' di
        # MAX_PREVENTIVI_EMAIL_ORA email partite in un'ora, stesse date mai due volte in 10
        # minuti, e un invio fallito non consuma il tetto (dopo, a posto libero, si passa).
        from hypothesis import given, settings, strategies as st
        tetto = fase83_server.MAX_PREVENTIVI_EMAIL_ORA
        passo = st.tuples(st.sampled_from(["a@x.example", "b@x.example"]), st.integers(0, 5),
                          st.booleans(), st.integers(0, 4000))

        @settings(max_examples=150, deadline=None, derandomize=True, database=None)
        @given(st.lists(passo, max_size=25))
        def prova(passi):
            self.r = crea_router(self.sis)
            orologio, partite = [1_900_000_000.0], []
            for em, g, ok, avanti in passi:
                orologio[0] += avanti
                self.sis.email_provider = types.SimpleNamespace(invia=lambda *_a, _ok=ok: _ok)
                ci = self.oggi + datetime.timedelta(days=30 + g)
                with mock.patch("time.time", lambda: orologio[0]):
                    s, _ = self.r.gestisci("POST", "/api/preventivo/email", body=json.dumps({
                        "email": em, "alloggio_id": "casa-x", "check_in": ci.isoformat(),
                        "check_out": (ci + datetime.timedelta(days=1)).isoformat()}))
                ora = orologio[0]
                ultima_ora = [t for e, _g, t in partite if e == em and ora - t < 3600]
                stesse = [t for e, gg, t in partite if e == em and gg == g and ora - t < 600]
                if s == 200:
                    self.assertTrue(ok, passi)
                    self.assertLess(len(ultima_ora), tetto, passi)
                    self.assertEqual([], stesse, passi)
                    partite.append((em, g, ora))
                elif ok and len(ultima_ora) < tetto and not stesse:
                    self.fail("posto libero ma rifiutato (%s): un fallimento ha consumato il "
                              "tetto? %s" % (s, passi))

        prova()

    def test_un_invio_fallito_non_consuma_il_tetto(self):
        # l'altra direzione: la prenotazione del posto si restituisce se l'email non parte
        self.sis.email_provider = types.SimpleNamespace(invia=lambda *_a: False)
        self.assertEqual(502, self._chiedi(0))
        self.sis.email_provider = types.SimpleNamespace(invia=lambda *_a: True)
        esiti = [self._chiedi(g) for g in range(1, 8)]
        self.assertEqual(fase83_server.MAX_PREVENTIVI_EMAIL_ORA, esiti.count(200), esiti)

    def test_la_pulizia_toglie_solo_le_voci_di_piu_di_un_ora(self):
        # mutazione PR #335 (riga 10454, `>` -> `>=`): una voce di ESATTAMENTE un'ora resta,
        # una di un'ora e un secondo se ne va
        ora = 1_900_000_000.0
        giusta = ("a@x.example", "casa-x", "2030-01-01", "2030-01-02")
        oltre = ("b@x.example", "casa-x", "2030-01-01", "2030-01-02")
        self.r._prev_email_ts = {giusta: ora - 3600, oltre: ora - 3601}
        with mock.patch("time.time", lambda: ora):
            self.assertEqual(200, self._chiedi(0))
        self.assertIn(giusta, self.r._prev_email_ts)
        self.assertNotIn(oltre, self.r._prev_email_ts)

    def test_un_invio_che_esplode_lascia_la_traccia_e_rende_il_posto(self):
        # mutazione PR #335 (riga 10463, `exc_info=True` -> False): la riga dell'invio esploso
        # porta l'errore vero; e il posto prenotato torna libero (le stesse date ripartono)
        with mock.patch.object(self.r, "_manda_preventivo_email",
                               side_effect=RuntimeError("smtp esploso")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                self.assertEqual(500, self._chiedi(0))
        righe = [r for r in reg.records if "invio ISOLATO fallito" in r.getMessage()]
        self.assertEqual(["smtp esploso"], [r.exc_info and str(r.exc_info[1]) for r in righe],
                         reg.output)
        self.assertEqual(200, self._chiedi(0))


def _ferma_i_postini_non_demoni():
    """Mutazione PR #335, riga 196 (`daemon=True` -> False) NON DETERMINABILE in CI: un postino
    NON daemon tiene vivo il processo per sempre, e il giro dei test non finiva -- ne' rosso ne'
    verde. La guardia vera e' `test_i_postini_non_trattengono_lo_spegnimento`; questa funzione
    fa solo si' che il processo, col guasto dentro, FINISCA e dica rosso: allo spegnimento, prima
    che Python aspetti i fili non daemon, a ogni postino non daemon si da' una lettera che lo
    chiude (SystemExit, che `_invia_tracciato` non prende). A codice sano non fa niente.
    Vale per TUTTO il processo che importa questo file (registrata all'import) e usa un'API
    privata di CPython: se sparisse, `test_il_gancio_dei_postini_e_registrato` diventa rosso."""
    postini = [f for f in threading.enumerate() if f.name.startswith("email-") and f.is_alive()]
    if all(f.daemon for f in postini):
        return
    vivi = postini          # una lettera per OGNI postino: la puo' prendere uno qualunque

    class Fine:
        def invia(self, *_a):
            raise SystemExit

    with fase83_server._SEGNALE_EMAIL:
        for _ in vivi:
            fase83_server._FILA_EMAIL.append((Fine(), "", "", "", "", "", None))
        fase83_server._SEGNALE_EMAIL.notify_all()


if hasattr(threading, "_register_atexit"):      # Python 3.9+: gira PRIMA dell'attesa dei fili
    threading._register_atexit(_ferma_i_postini_non_demoni)


class TestLeEmailHannoUnTetto(unittest.TestCase):
    """20/11, punto (7) fuori lavoro dei doppioni (variant-analysis): ogni email partiva nel
    SUO filo, senza tetto -- una raffica (prenotazioni, reset password) apriva un filo e una
    connessione al server di posta per ciascuna. Ora poche alla volta, le altre aspettano in
    fila; a fila piena l'email va nella coda durevole dei ritentativi e il registro lo dice.
    Nessuna si perde."""

    class Posta:
        def __init__(self):
            self.serratura, self.via = threading.Lock(), threading.Event()
            self.in_corso = self.massimo = 0
            self.consegnate, self.accodate = [], []
            posta = self

            class Coda:
                def accoda(self, dest, *_a):
                    posta.accodate.append(dest)
                    return True
            self.coda_email = Coda()

        def invia(self, dest, *_a):
            with self.serratura:
                self.in_corso += 1
                self.massimo = max(self.massimo, self.in_corso)
            self.via.wait(10)
            with self.serratura:
                self.in_corso -= 1
                self.consegnate.append(dest)
            return True

    def setUp(self):
        self.posta = self.Posta()
        sis = types.SimpleNamespace(email_provider=self.posta)
        self.r = fase83_server.RouterHTTP.__new__(fase83_server.RouterHTTP)
        self.r._sys = sis

    def tearDown(self):
        self.posta.via.set()

    def _aspetta(self, condizione, secondi=10):
        for _ in range(int(secondi / 0.05)):
            if condizione():
                return True
            time.sleep(0.05)
        return condizione()

    def test_una_raffica_non_apre_un_filo_per_email(self):
        for i in range(30):
            self.r._email_bg("ospite%d@x.it" % i, "o", "<p>x</p>", "voucher", "R%d" % i)
        time.sleep(0.5)
        massimo = self.posta.massimo
        self.posta.via.set()
        self.assertTrue(self._aspetta(lambda: len(self.posta.consegnate) == 30),
                        "email consegnate: %d su 30" % len(self.posta.consegnate))
        self.assertLessEqual(massimo, getattr(fase83_server, "_FILI_EMAIL", 4),
                             "invii aperti insieme: %d" % massimo)

    def test_a_fila_piena_l_email_va_nei_ritentativi_e_si_dice(self):
        with mock.patch.object(fase83_server, "_TETTO_EMAIL_IN_ATTESA", 2, create=True):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                for i in range(4):          # occupano i fili, uno per volta: con la fila a 2,
                    # mandate di corsa la terza troverebbe la fila piena prima che un filo la
                    # prenda (gara della prova, non del codice)
                    self.r._email_bg("primo%d@x.it" % i, "o", "<p>x</p>", "voucher", "P%d" % i)
                    self.assertTrue(self._aspetta(lambda n=i + 1: self.posta.in_corso == n))
                for i in range(6):          # 2 in fila, 4 oltre
                    self.r._email_bg("poi%d@x.it" % i, "o", "<p>x</p>", "voucher", "Q%d" % i)
        self.assertEqual(4, len(self.posta.accodate), self.posta.accodate)
        self.assertTrue(any("codice: coda_email_piena" in r for r in reg.output), reg.output)
        self.posta.via.set()
        self.assertTrue(self._aspetta(lambda: len(self.posta.consegnate) == 6))
        self.assertEqual(10, len(self.posta.consegnate) + len(self.posta.accodate))

    def _con_fili_finti(self, filo):
        """Fila, fili e segnale NUOVI (i postini veri di altre prove aspettano sul segnale
        vecchio: non prendono la lettera di prova), e dentro fase83_server un `threading` uguale
        al vero tranne `Thread` (code-review 21/11: senza Lock e Condition un filo rimasto da
        un'altra prova cadeva con AttributeError)."""
        th = types.SimpleNamespace(**dict(vars(threading), Thread=filo))
        return (mock.patch.object(fase83_server, "_FILI_EMAIL_VIVI", []),
                mock.patch.object(fase83_server, "_FILA_EMAIL", []),
                mock.patch.object(fase83_server, "_SEGNALE_EMAIL", threading.Condition()),
                mock.patch.object(fase83_server, "threading", th))

    def test_se_nessun_filo_parte_l_email_va_nei_ritentativi_e_si_dice(self):
        # mutazione PR #335 (righe 201 e 206): senza un filo che la mandi l'email va nei
        # ritentativi (`piena = True`; col guasto restava fuori da tutto: persa in silenzio),
        # e la riga del filo non partito porta l'errore vero
        class FiloCheNonParte:
            def __init__(self, *_a, **_k):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

        vivi, fila, segnale, th = self._con_fili_finti(FiloCheNonParte)
        with vivi, fila, segnale, th:
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                self.r._email_bg("solo@x.it", "o", "<p>x</p>", "voucher", "S1")
            self.assertEqual([], fase83_server._FILA_EMAIL, "lettera in una fila senza fili")
        self.assertEqual(["solo@x.it"], self.posta.accodate)
        non_partito = [r for r in reg.records if "codice: postino_non_avviato" in r.getMessage()]
        self.assertEqual(["can't start new thread"],
                         [r.exc_info and str(r.exc_info[1]) for r in non_partito], reg.output)
        self.assertTrue(any("codice: coda_email_piena" in r for r in reg.output), reg.output)

    def test_i_postini_non_trattengono_lo_spegnimento(self):
        # mutazione PR #335 (riga 196, `daemon=True` -> False, NON DETERMINABILE in CI): un
        # postino non daemon tiene vivo il processo per sempre (il deploy aspetta). Vedi
        # `_ferma_i_postini_non_demoni` per come la prova finisce anche col guasto dentro.
        nati = []

        class FiloSpia:
            def __init__(self, *_a, daemon=None, **_k):
                nati.append(daemon)

            def start(self):
                pass

            def is_alive(self):
                return True

        vivi, fila, segnale, th = self._con_fili_finti(FiloSpia)
        with vivi, fila, segnale, th:
            self.r._email_bg("demone@x.it", "o", "<p>x</p>", "voucher", "D1")
        self.assertEqual([True] * fase83_server._FILI_EMAIL, nati)

    def test_il_gancio_dei_postini_e_registrato(self):
        # D18 punto 4: il controllo che fa finire il giro col guasto 196 e' sotto guardia. Se
        # l'API privata sparisse o qualcuno togliesse la registrazione, questo diventa rosso
        # subito, non il giorno in cui la riga 196 cambia e il giro torna ad appendersi
        ganci = getattr(threading, "_threading_atexits", None)
        self.assertIsNotNone(ganci, "threading._threading_atexits non c'e' piu'")
        self.assertTrue(any(getattr(g, "func", g) is _ferma_i_postini_non_demoni
                            for g in ganci), ganci)

    # ── 21/11, code-review della PR #335: un'email in fila non si perde a un riavvio ──────────
    def _posta_con_coda_vera(self):
        """Un fornitore che risponde subito, con la coda DUREVOLE vera di fase86 su disco e un
        orologio nostro."""
        from fase86_email import CodaEmail
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.t = [1_900_000_000.0]

        class Prov:
            def __init__(self):
                self.mandate, self.esito = [], True

            def invia(self, dest, *_a):
                self.mandate.append(dest)
                return self.esito

        prov = Prov()
        prov.coda_email = CodaEmail(os.path.join(d, "coda.db"), prov.invia,
                                    ora=lambda: self.t[0])
        prov.coda_email.inizializza_schema()
        self.r._sys = types.SimpleNamespace(email_provider=prov)
        return prov

    def _righe(self, prov):
        con = prov.coda_email._apri()
        try:
            return con.execute("SELECT a, stato FROM coda_email ORDER BY id").fetchall()
        finally:
            con.close()

    def test_un_email_in_fila_non_si_perde_se_il_processo_muore(self):
        # il difetto: la fila stava solo in memoria. Qui i postini non partono mai (il processo
        # «muore» prima dell'invio): dopo la presa, il giro dei ritentativi la deve mandare
        from fase86_email import PRESA_SCADE_S
        prov = self._posta_con_coda_vera()

        class FiloMorto:
            def __init__(self, *_a, **_k):
                pass

            def start(self):
                pass

            def is_alive(self):
                return True

        vivi, fila, segnale, th = self._con_fili_finti(FiloMorto)
        with vivi, fila, segnale, th:
            self.r._email_bg("ospite@x.it", "o", "<p>x</p>", "voucher", "R1")
        self.assertEqual([], prov.mandate)
        self.t[0] += PRESA_SCADE_S
        self.assertEqual(1, prov.coda_email.un_giro(), "email persa col processo")
        self.assertEqual(["ospite@x.it"], prov.mandate)

    def test_venticinque_email_nello_stesso_istante_partono_una_volta_ciascuna(self):
        # gara (cassetta degli attrezzi 21/11): 25 invii insieme con la barriera, coda vera e
        # postini veri: ognuna parte UNA volta e su disco non resta niente
        prov = self._posta_con_coda_vera()
        barriera = threading.Barrier(25)

        def uno(i):
            barriera.wait()
            self.r._email_bg("g%d@x.it" % i, "o", "<p>x</p>", "voucher", "G%d" % i)

        fili = [threading.Thread(target=uno, args=(i,)) for i in range(25)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(30)
        attese = sorted("g%d@x.it" % i for i in range(25))
        self.assertTrue(self._aspetta(lambda: len(prov.mandate) >= 25
                                      and self._righe(prov) == []),
                        (len(prov.mandate), self._righe(prov)))
        self.assertEqual(attese, sorted(prov.mandate), "doppioni o email mancanti")

    def test_il_postino_manda_la_riga_e_la_cancella(self):
        prov = self._posta_con_coda_vera()
        self.r._email_bg("ospite@x.it", "o", "<p>x</p>", "voucher", "R2")
        self.assertTrue(self._aspetta(lambda: prov.mandate == ["ospite@x.it"]
                                      and self._righe(prov) == []),
                        (prov.mandate, self._righe(prov)))

    def test_se_la_coda_non_si_scrive_l_email_parte_lo_stesso_e_si_dice(self):
        prov = self._posta_con_coda_vera()
        with mock.patch.object(prov.coda_email, "accoda_in_volo", create=True,
                               side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                self.r._email_bg("ospite@x.it", "o", "<p>x</p>", "voucher", "R3")
        righe = [r for r in reg.records if "codice: coda_non_scritta" in r.getMessage()]
        self.assertEqual([True], [bool(r.exc_info) and isinstance(r.exc_info[1],
                                                                   sqlite3.OperationalError)
                                  for r in righe], reg.output)
        self.assertTrue(self._aspetta(lambda: prov.mandate == ["ospite@x.it"]), prov.mandate)

    def test_a_fila_piena_la_riga_gia_su_disco_non_si_raddoppia(self):
        prov = self._posta_con_coda_vera()
        with mock.patch.object(fase83_server, "_TETTO_EMAIL_IN_ATTESA", 0):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                self.r._email_bg("ospite@x.it", "o", "<p>x</p>", "voucher", "R4")
        self.assertTrue(any("codice: coda_email_piena" in r for r in reg.output), reg.output)
        self.assertEqual([("ospite@x.it", "attesa")], self._righe(prov))
        # ...e parte al prossimo giro, non dopo la presa (code-review 21/11: 10 minuti muti)
        self.assertEqual(1, prov.coda_email.un_giro())
        self.assertEqual(["ospite@x.it"], prov.mandate)

    def test_a_fila_piena_se_la_riga_non_si_anticipa_si_dice(self):
        prov = self._posta_con_coda_vera()
        with mock.patch.object(fase83_server, "_TETTO_EMAIL_IN_ATTESA", 0), \
                mock.patch.object(prov.coda_email, "anticipa", create=True,
                                  side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                self.r._email_bg("ospite@x.it", "o", "<p>x</p>", "voucher", "R9")
        righe = [r for r in reg.records if "codice: coda_non_anticipata" in r.getMessage()]
        self.assertEqual([True], [bool(r.exc_info) and isinstance(r.exc_info[1],
                                                                   sqlite3.OperationalError)
                                  for r in righe], reg.output)

    def test_coda_illeggibile_e_invio_fallito_non_raddoppia_la_riga(self):
        # code-review 21/11: la riga su disco c'e' gia' (la ritenta il giro): un fallimento con
        # la coda illeggibile non ne scrive una seconda (due voucher all'ospite)
        prov = self._posta_con_coda_vera()
        prov.esito = False
        id_riga = prov.coda_email.accoda_in_volo("ospite@x.it", "o", "<p>x</p>", "voucher", "R10")
        with mock.patch.object(prov.coda_email, "prendi",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="ERROR"):
                fase83_server._invia_lettera(*self._lettera(prov, id_riga))
        self.assertEqual([("ospite@x.it", "attesa")], self._righe(prov))

    def _lettera(self, prov, id_riga):
        return (prov, "ospite@x.it", "o", "<p>x</p>", "voucher", "R5", id_riga)

    def test_il_postino_con_la_riga_su_disco(self):
        prov = self._posta_con_coda_vera()
        coda = prov.coda_email
        # invio fallito: la STESSA riga torna in attesa (nessuna seconda riga) e si dice
        prov.esito = False
        id_riga = coda.accoda_in_volo("ospite@x.it", "o", "<p>x</p>", "voucher", "R5")
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            fase83_server._invia_lettera(*self._lettera(prov, id_riga))
        self.assertEqual([("ospite@x.it", "attesa")], self._righe(prov))
        self.assertTrue(any("EMAIL NON CONSEGNATA" in r for r in reg.output), reg.output)
        # riga gia' presa dal giro: il postino non la manda
        prov.esito, prov.mandate = True, []
        self.assertTrue(coda.prendi(id_riga))
        fase83_server._invia_lettera(*self._lettera(prov, id_riga))
        self.assertEqual([], prov.mandate)

    def test_il_postino_con_la_coda_illeggibile_manda_lo_stesso(self):
        prov = self._posta_con_coda_vera()
        id_riga = prov.coda_email.accoda_in_volo("ospite@x.it", "o", "<p>x</p>", "voucher", "R6")
        with mock.patch.object(prov.coda_email, "prendi",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                fase83_server._invia_lettera(*self._lettera(prov, id_riga))
        self.assertEqual(["ospite@x.it"], prov.mandate, "email persa con la coda illeggibile")
        righe = [r for r in reg.records if "codice: coda_illeggibile" in r.getMessage()]
        self.assertEqual([True], [bool(r.exc_info) and isinstance(r.exc_info[1],
                                                                   sqlite3.OperationalError)
                                  for r in righe], reg.output)

    def test_il_postino_che_non_chiude_la_riga_lo_dice(self):
        prov = self._posta_con_coda_vera()
        id_riga = prov.coda_email.accoda_in_volo("ospite@x.it", "o", "<p>x</p>", "voucher", "R7")
        with mock.patch.object(prov.coda_email, "chiudi",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                fase83_server._invia_lettera(*self._lettera(prov, id_riga))
        self.assertEqual(["ospite@x.it"], prov.mandate)
        righe = [r for r in reg.records if "codice: coda_non_chiusa" in r.getMessage()]
        self.assertEqual([True], [bool(r.exc_info) and isinstance(r.exc_info[1],
                                                                   sqlite3.OperationalError)
                                  for r in righe], reg.output)

    def test_senza_coda_durevole_un_invio_fallito_va_nei_ritentativi(self):
        # la strada di prima resta per i fornitori senza `accoda_in_volo`
        prov = types.SimpleNamespace(invia=lambda *_a: False, coda_email=self.posta.coda_email)
        with self.assertLogs("core_auto.server", level="ERROR"):
            self.assertFalse(fase83_server._invia_tracciato(prov, "vecchia@x.it", "o", "h",
                                                            "voucher", "R8"))
        self.assertEqual(["vecchia@x.it"], self.posta.accodate)


class TestLaPubblicazioneHaIFreni(unittest.TestCase):
    """20/11, punti (2) (3) (4) fuori lavoro dei doppioni, sicurezza: (4) l'indirizzo di un
    annuncio nuovo si sceglieva PRIMA di controllare la scheda, con fino a 79 letture del
    catalogo sotto la serratura che tutti gli invii condividono; (2) nessun tetto di annunci
    per host; (3) nessun limite di frequenza. Insieme: un host solo rallentava le
    pubblicazioni di tutti."""

    def setUp(self):
        _aspetta_i_giri_seo(self)
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        for nome in ("_SLUG_PRENOTATI", "_INVII_PUBBLICA", "_IN_VOLO", "_SEO_PER_HOST"):
            getattr(fase83_server, nome).clear()

        class MotoreFermo:
            def su_pubblicazione(self, *_a, **_k):
                return None

        self.r._motore_seo_cache = MotoreFermo()
        self.tk = self._registra("freni@pubblica.it")

    def tearDown(self):
        _aspetta_i_giri_seo(self)
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _registra(self, email):
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": email, "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        _deve(s == 201, s, c)
        return {"X-Host-Token": c["token"]}

    def _nuovo(self, titolo="Casa freni", tk=None, **extra):
        corpo = {"slug": "", "titolo": titolo, "citta": "Livigno", "paese": "ES",
                 "prezzo_notte_cents": 200, "capacita": 2}
        corpo.update(extra)
        return self.g("POST", "/api/host/pubblica", corpo, tk or self.tk)

    def _spia_catalogo(self):
        """Ogni lettura «di chi e' questo indirizzo?» col suo indirizzo e se avveniva sotto la
        serratura comune degli invii."""
        letture, vera = [], self.sis.catalogo.host_di_alloggio

        def spia(slug):
            # serratura rientrante: «la tengo io?» (le letture avvengono nel filo dell'invio)
            letture.append((slug, fase83_server._SERRATURA_INVII._is_owned()))
            return vera(slug)
        return letture, mock.patch.object(self.sis.catalogo, "host_di_alloggio", spia)

    def test_una_scheda_sbagliata_non_sceglie_l_indirizzo(self):
        letture, spia = self._spia_catalogo()
        with spia:
            s, c = self._nuovo(prezzo_notte_cents=-5)
        self.assertEqual(422, s, c)
        self.assertEqual([], letture, "una scheda rifiutata ha letto il catalogo per scegliere "
                                      "l'indirizzo")
        self.assertEqual({}, fase83_server._SLUG_PRENOTATI)

    def test_sotto_la_serratura_comune_una_lettura_sola(self):
        for _ in range(6):
            s, c = self._nuovo()
            _deve(s == 201, s, c)
        letture, spia = self._spia_catalogo()
        with spia:
            s, c = self._nuovo()
        self.assertEqual(201, s, c)
        self.assertEqual("casa-freni-7", c.get("slug"), c)
        sotto = [x for x, serrata in letture if serrata]
        self.assertLessEqual(len(sotto), 1, "letture del catalogo sotto la serratura comune "
                                            "degli invii: %s" % sotto)

    def test_c_e_un_tetto_di_annunci_per_host(self):
        with mock.patch.object(fase83_server, "_TETTO_ANNUNCI_PER_HOST", 3, create=True):
            for i in range(3):
                s, c = self._nuovo(titolo="Casa %d" % i)
                _deve(s == 201, s, c)
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, c = self._nuovo(titolo="Casa oltre")
            self.assertEqual((422, "troppi_annunci"), (s, c.get("errore")))
            self.assertTrue(any("codice: troppi_annunci" in r for r in reg.output), reg.output)
            # al tetto si AGGIORNA ancora un annuncio proprio
            s, c = self.g("POST", "/api/host/pubblica",
                          {"slug": "casa-0", "titolo": "Casa 0 nuova", "citta": "Livigno",
                           "paese": "ES", "prezzo_notte_cents": 300, "capacita": 2}, self.tk)
            self.assertEqual(201, s, c)
            # ...e il tetto e' per host: un altro ne crea
            altro = self._registra("altro@pubblica.it")
            s, c = self._nuovo(titolo="Casa altrui", tk=altro)
            self.assertEqual(201, s, c)

    def test_c_e_un_limite_di_frequenza_per_host(self):
        with mock.patch.object(fase83_server, "_PUBBLICA_PER_FINESTRA", 3, create=True):
            r = crea_router(self.sis, host_key="hk", admin_key="ak",
                            base_url="https://bookinvip.com")
            r._motore_seo_cache = self.r._motore_seo_cache
        self.r = r
        for i in range(3):
            s, c = self._nuovo(titolo="Fretta %d" % i)
            _deve(s == 201, s, c)
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, c = self._nuovo(titolo="Fretta oltre")
        self.assertEqual(429, s, c)
        self.assertEqual("troppe_pubblicazioni", c.get("errore"))
        self.assertGreater(c.get("riprova_tra_sec", 0), 0)
        self.assertTrue(any("codice: troppe_pubblicazioni" in r for r in reg.output), reg.output)
        # il limite e' per host: un altro host pubblica
        altro = self._registra("lento@pubblica.it")
        s, c = self._nuovo(titolo="Calma", tk=altro)
        self.assertEqual(201, s, c)

    def test_il_blocco_non_cresce_a_ogni_raffica(self):
        # code-reviewer 20/11: il conto dei blocchi del limitatore non cala mai; col raddoppio
        # un host vero che salva molto aspettava 60, 120, 240... fino a 600 s
        with mock.patch.object(fase83_server, "_PUBBLICA_PER_FINESTRA", 2, create=True):
            r = crea_router(self.sis, host_key="hk", admin_key="ak",
                            base_url="https://bookinvip.com")
        r._motore_seo_cache = self.r._motore_seo_cache
        self.r = r
        ora = [1000.0]
        attese = []
        with mock.patch.object(r._tetto_pubblica, "_now", lambda: ora[0]):
            for giro in range(3):
                for i in range(2):
                    s, c = self._nuovo(titolo="Raffica %d %d" % (giro, i))
                    _deve(s == 201, s, c)
                s, c = self._nuovo(titolo="Raffica oltre %d" % giro)
                self.assertEqual(429, s, c)
                attese.append(c["riprova_tra_sec"])
                ora[0] += c["riprova_tra_sec"] + 1
        self.assertEqual(attese[0], attese[2], attese)
        self.assertLessEqual(attese[2], 61, attese)

    def test_il_conto_degli_annunci_che_fallisce_dice_riprova(self):
        # silent-failure-hunter 20/11: diventava un 500 generico senza codice
        with mock.patch.object(self.sis.catalogo, "conta_alloggi_host",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                s, c = self._nuovo(titolo="Casa conto")
        self.assertEqual((503, "storage_non_disponibile"), (s, c.get("errore")))
        self.assertTrue(any("sottocodice: tetto_annunci" in r for r in reg.output), reg.output)
        self.assertEqual({}, fase83_server._SLUG_PRENOTATI)

    def test_se_l_indirizzo_scelto_nasce_intanto_si_prende_il_libero_dopo(self):
        # code-reviewer e silent-failure-hunter 20/11: si saltava al suffisso casuale senza
        # provare gli altri liberi gia' trovati
        vera, viste = self.sis.catalogo.host_di_alloggio, []

        def nasce_intanto(slug):
            viste.append(slug)
            if slug == "casa-intanto" and viste.count(slug) >= 2:
                return "altro-host"
            return vera(slug)

        with mock.patch.object(self.sis.catalogo, "host_di_alloggio", nasce_intanto):
            s, c = self._nuovo(titolo="Casa intanto")
        self.assertEqual(201, s, c)
        self.assertEqual("casa-intanto-2", c.get("slug"), c)

    def test_il_suffisso_casuale_si_scrive_nel_registro(self):
        with mock.patch.object(self.sis.catalogo, "host_di_alloggio",
                               lambda slug: "altro-host" if slug.startswith("casa-piena")
                               else None):
            with self.assertLogs("core_auto.server", level="WARNING") as reg:
                slug = self.r._slug_unico("Casa piena", "Livigno")
        self.assertRegex(slug, r"^casa-piena-[0-9a-f]{6}$")
        self.assertTrue(any("codice: slug_casuale" in r for r in reg.output), reg.output)

    def test_un_freno_che_non_parte_si_scrive_nel_registro(self):
        # silent-failure-hunter 20/11: il freno delle prenotazioni non pagate si spegneva muto
        import fase179_rate_limit
        with mock.patch.object(fase179_rate_limit, "crea_rate_limiter",
                               side_effect=RuntimeError("rotto")):
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                crea_router(self.sis, host_key="hk", admin_key="ak",
                            base_url="https://bookinvip.com")
        freni = [r for r in reg.records if "codice: freno_non_attivo" in r.getMessage()]
        self.assertEqual({"prenotazioni_non_pagate", "pubblicazioni"},
                         {r.getMessage().split("freno: ")[1].split(" ")[0] for r in freni},
                         reg.output)
        # ...e ogni riga porta l'errore vero: mutazione PR #335 (righe 2478 e 2492)
        self.assertEqual(["rotto", "rotto"],
                         [r.exc_info and str(r.exc_info[1]) for r in freni], reg.output)

    def test_aggiornare_un_annuncio_proprio_non_dipende_dal_conto_degli_annunci(self):
        # mutazione PR #335 (riga 12928, `and` -> `or`): il conto serve solo a un annuncio
        # NUOVO; un aggiornamento non lo chiede, e non fallisce se il conto non risponde
        s, c = self._nuovo(titolo="Casa da aggiornare")
        _deve(s == 201, s, c)
        with mock.patch.object(self.sis.catalogo, "conta_alloggi_host",
                               side_effect=sqlite3.OperationalError("database is locked")):
            s, c2 = self.g("POST", "/api/host/pubblica",
                           {"slug": c["slug"], "titolo": "Casa aggiornata", "citta": "Livigno",
                            "paese": "ES", "prezzo_notte_cents": 300, "capacita": 2}, self.tk)
        self.assertEqual(201, s, c2)
        self.assertEqual("Casa aggiornata", self.sis.catalogo.dettaglio(c["slug"])["titolo"])

    def test_la_ricerca_degli_indirizzi_liberi_si_ferma_a_cinque(self):
        # mutazione PR #335 (riga 13493, `>=` -> `>`): fuori dalla serratura comune si leggono
        # solo gli indirizzi che servono -- cinque liberi, poi basta -- e sotto la serratura uno
        letture, spia = self._spia_catalogo()
        with spia:
            slug = self.r._slug_unico("Casa cinque", "Livigno")
        self.assertEqual("casa-cinque", slug)
        self.assertEqual(["casa-cinque"] + ["casa-cinque-%d" % i for i in range(2, 6)],
                         [x for x, serrata in letture if not serrata])
        self.assertEqual(["casa-cinque"], [x for x, serrata in letture if serrata])

    def test_l_email_di_benvenuto_porta_l_indirizzo_del_pannello(self):
        # mutazione PR #335 (riga 12525, `or` -> `and`): senza indirizzo del sito configurato il
        # link e' quello di bookinvip.com; con l'indirizzo configurato, quello
        spedite = {}
        self.sis.email_provider = types.SimpleNamespace(invia=lambda *_a: True)
        with mock.patch.object(fase83_server, "_spedisci_email",
                               lambda _p, dest, _o, corpo, *_a: spedite.update({dest: corpo})):
            for base, email in (("", "senza@base.it"), ("https://prova.bookinvip.com",
                                                        "con@base.it")):
                self.r = crea_router(self.sis, host_key="hk", admin_key="ak", base_url=base)
                self._registra(email)
        self.assertIn('https://bookinvip.com/host.html', spedite.get("senza@base.it", ""))
        self.assertIn('https://prova.bookinvip.com/host.html', spedite.get("con@base.it", ""))


class TestUnPreventivoDaUnaSolaPaginaDiPagamento(_OraVeraPerIlPreventivo, unittest.TestCase):
    """Soldi, gruppo 1 (24/11): «un secondo pagamento sulla stessa prenotazione». MISURATO prima di
    riparare (sonda nello scratchpad della sessione 1d401f8f, `sonda_soldi1`): due clic sullo STESSO
    preventivo a 0,05 s, con la pagina del primo piu' lenta da creare su Stripe, davano all'ospite DUE
    pagine pagabili. fase59 ne crea una a ogni chiamata, e in `_book` il doppio clic si riconosce dal
    pendente, che il primo clic non ha ancora scritto: il secondo proseguiva come una prenotazione
    nuova. Pagate tutte e due, il secondo pagamento riscriveva `stripe_pi` (il primo spariva), la
    conferma lo prendeva per un ritentativo: nessuna riga di rimborso, nessun ERROR. Il server vero e'
    un ThreadingHTTPServer, quindi le due richieste girano davvero insieme. Stessa causa: dopo un primo
    clic fallito (Stripe giu', fase59 libera la stanza) il blocco rilasciato risponde ancora «gia'
    tuo», e il secondo clic confermava una prenotazione SENZA la stanza tenuta."""
    WH = "whsec_un_preventivo"
    CHIAVE_STRIPE_FINTA = "sk"           # finta: Stripe qui e' `_stripe_finto`, nessuna rete

    def setUp(self):
        super().setUp()
        import fase85_pagamenti_stripe as _stripe
        self.create = []
        self.chiuse = []
        self.lento_il_primo = False
        self.creazioni_rotte = 0
        self.rimborsi = []        # g1 (25/11): (pagamento, importo, chiave) arrivati a Stripe
        self.annulli = []         # (pagamento, chiave)
        self.stati_pi = {}        # pagamento -> stato su Stripe, solo quelli che la prova sceglie
        self.contestati = set()   # pagamenti contestati dalla banca
        self.rimborsi_in_corso = set()   # pagamenti il cui rimborso Stripe tiene «pending»
        # g4 (29/11): il pagamento che Stripe dice dietro una sessione riletta; senza voce e'
        # quello di sempre (`pi_` + il numero della pagina), None = nessun pagamento dietro
        self.pi_delle_sessioni = {}
        self.stati_delle_sessioni = {}   # g4: `payment_status` della sessione, senza voce «paid»
        self._lock = threading.Lock()
        self._seconda_partita = threading.Event()
        p = mock.patch.object(_stripe.ProviderStripe, "_fetch_reale", staticmethod(self._stripe_finto))
        p.start()
        self.addCleanup(p.stop)
        d = self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_accettazioni=f"{d}/a.db", db_pendenti=f"{d}/p.db", db_payout=f"{d}/po.db",
            db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
            db_finanza=f"{d}/fin.db",     # g1: il giornale immutabile, come in produzione
            commissione_bps=1500, psp_bps=300,
            stripe_secret_key=self.CHIAVE_STRIPE_FINTA, stripe_webhook_secret=self.WH,
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak", base_url="https://b.com")
        _s, c = self.g("POST", "/api/host/registrazione",
                       {"email": "h@b.it", "password": "password1", "accetta_termini": True,
                        "accetta_clausole": True, "accetta_privacy": True,
                        "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        H = self.H = {"X-Host-Token": c["token"]}     # g6: anche un annuncio su richiesta
        self.sis.registro_host.imposta_stripe_account(c["host_id"], "acct_un_preventivo")
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa1", "titolo": "C1", "citta": "Roma", "paese": "IT",
                "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 20000, "capacita": 4,
                "politica_cancellazione": "flessibile"}, H)
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa1", "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=30)).isoformat(), "unita_totali": 1,
                "prezzo_netto_cents": 20000}, H)
        self.ci = (oggi + datetime.timedelta(days=3)).isoformat()
        self.co = (oggi + datetime.timedelta(days=5)).isoformat()
        _s, q = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa1", "check_in": self.ci, "check_out": self.co,
                        "party": 2})
        self.qt = q["quote_token"]

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _stripe_finto(self, url, body, headers):
        if "/v1/refunds" in url:                                   # g1: i rimborsi di un pagamento
            if body:
                from urllib.parse import parse_qs
                q = parse_qs(body.decode("utf-8"))
                self.rimborsi.append((q["payment_intent"][0], int(q["amount"][0]),
                                      headers.get("Idempotency-Key")))
                return {"id": "re_%d" % len(self.rimborsi), "amount": int(q["amount"][0]),
                        "status": ("pending" if q["payment_intent"][0] in self.rimborsi_in_corso
                                   else "succeeded")}
            chiesto = url.split("payment_intent=", 1)[1].split("&", 1)[0]
            return {"data": [{"id": "re_x", "amount": imp,
                              "status": "pending" if pi in self.rimborsi_in_corso else "succeeded"}
                             for pi, imp, _k in self.rimborsi if pi == chiesto]}
        if "/v1/payment_intents/" in url:            # g1: stato, annullo, addebito contestato
            pi = url.split("/v1/payment_intents/", 1)[1].split("/", 1)[0].split("?", 1)[0]
            if pi not in self.stati_pi:
                return {}
            if url.endswith("/cancel") and body:
                self.annulli.append((pi, headers.get("Idempotency-Key")))
                self.stati_pi[pi] = "canceled"
            return {"id": pi, "status": self.stati_pi[pi],
                    "latest_charge": {"id": "ch_" + pi[3:], "disputed": pi in self.contestati}}
        if not body and "/checkout/sessions/" in url:              # rilettura della sessione
            cs = url.rsplit("/", 1)[-1]
            return {"id": cs, "payment_status": self.stati_delle_sessioni.get(cs, "paid"),
                    "payment_intent": self.pi_delle_sessioni.get(cs, "pi_" + cs[3:])}
        if url.endswith("/expire") and body:                       # la pagina si chiude
            cs = url.rsplit("/", 2)[-2]
            self.chiuse.append(cs)
            return {"id": cs, "status": "expired"}
        if url.rstrip("/").endswith("/checkout/sessions") and body:  # una pagina nuova
            with self._lock:
                if self.creazioni_rotte > 0:            # Stripe non risponde: nessuna pagina
                    self.creazioni_rotte -= 1
                    return {}
                cs = "cs_pagina%d" % (len(self.create) + 1)
                self.create.append(cs)
                primo = len(self.create) == 1
            if self.lento_il_primo and primo:
                # la prima pagina arriva DOPO la seconda: l'ordine lo comanda l'evento, non l'ora
                # (tetto lungo: su una CI lenta l'attesa non scade, e se scade la PREMESSA lo dice)
                self.seconda_arrivata = self._seconda_partita.wait(30)
                time.sleep(0.3)
            return {"url": "https://checkout.stripe.test/" + cs, "id": cs}
        return {}

    def _book(self):
        return self.g("POST", "/api/concierge/book", {"quote_token": self.qt, "email": "o@prova.it"})

    def _pendente(self, rif):
        rec = self.sis.pagamenti_pendenti.info(rif)
        return rec, (json.loads(rec["corpo_json"] or "{}") if rec else {})

    def _paga(self, rif, cs, pi, evt, tipo="checkout.session.completed"):
        from fase87_stripe_webhook import firma_di_test
        # g1 (25/11): l'importo e la moneta che Stripe mette in ogni sessione (`amount_total`,
        # `currency`): qui il totale della prenotazione, letto dal pendente. Due prove rompono
        # l'archivio APPOSTA (illeggibile, assente): li' l'evento parte senza importo, come prima
        try:
            totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        except (sqlite3.OperationalError, AttributeError):
            totale = 0
        pl = json.dumps({"id": evt, "type": tipo,
                         "data": {"object": {"id": cs, "payment_intent": pi,
                                             "amount_total": totale, "currency": "eur",
                                             "metadata": {"riferimento": rif}}}})
        return self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                               {"Stripe-Signature": firma_di_test(pl, self.WH, int(time.time()))})

    def test_due_clic_insieme_danno_all_ospite_UNA_sola_pagina(self):
        self.lento_il_primo = True
        barriera = threading.Barrier(2)
        risposte = [None, None]

        def clic(i):
            barriera.wait()
            if i == 1:
                time.sleep(0.05)
            risposte[i] = self._book()
            # g10: il clic respinto non arriva piu' a Stripe; la sua risposta sveglia quello che
            # aspetta la pagina (chiunque dei due sia: l'ordine dei fili non e' garantito)
            self._seconda_partita.set()
        fili = [threading.Thread(target=clic, args=(i,)) for i in range(2)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(60)
        self.assertNotIn(None, risposte, "PREMESSA: un clic non ha risposto entro 60 s")
        self.assertTrue(getattr(self, "seconda_arrivata", False),
                        "PREMESSA: il secondo clic non ha finito mentre il primo aspettava la sua "
                        "pagina da Stripe: non c'e' stata la gara")
        # g10 (30/11): il clic respinto non chiede piu' una pagina a Stripe (prima: crea + chiudi)
        self.assertEqual(["cs_pagina1"], self.create,
                         "DOPPIO CLIC: chiesta a Stripe una pagina che nessuno avra' (%r)"
                         % (self.create,))
        pagine = {c.get("payment_url") for _s, c in risposte if c.get("payment_url")}
        self.assertEqual(1, len(pagine),
                         "DUE PAGINE PAGABILI SULLA STESSA PRENOTAZIONE: l'ospite puo' pagare due "
                         "volte (%r)" % (risposte,))
        rif = next(c["riferimento"] for _s, c in risposte if c.get("riferimento"))
        _rec, dj = self._pendente(rif)
        self.assertEqual(pagine, {dj.get("payment_url")},
                         "la pagina data all'ospite non e' quella salvata: lo spazzino chiuderebbe "
                         "l'altra (%r, salvata %r)" % (pagine, dj.get("payment_url")))
        altra = [(s, c) for s, c in risposte if not c.get("payment_url")]
        self.assertEqual([409], [s for s, _c in altra], "%r" % (risposte,))
        self.assertEqual("prenotazione_in_corso", altra[0][1].get("errore"), "%r" % (altra,))
        self.assertTrue(altra[0][1].get("riprova"), "%r" % (altra,))
        self.assertEqual([c for c in self.create if c not in dj.get("payment_url", "")],
                         self.chiuse, "la pagina in piu', che nessuno ha avuto, non e' stata "
                                      "chiusa su Stripe (chiuse %r)" % (self.chiuse,))
        s, c = self._book()                  # l'ospite riprova: riceve la STESSA pagina
        self.assertEqual((201, pagine), (s, {c.get("payment_url")}), "%r" % (c,))

    def test_dopo_uno_stripe_caduto_il_secondo_clic_non_conferma_senza_stanza(self):
        self.creazioni_rotte = 1
        s, c = self._book()
        self.assertEqual((503, "pagamento_non_disponibile"), (s, c.get("errore")),
                         "PREMESSA: Stripe non risponde, fase59 libera la stanza: %r" % (c,))
        s, c = self._book()                  # Stripe e' tornato, l'ospite riclicca
        rif = c.get("riferimento") or ""
        rec, _dj = self._pendente(rif) if rif else (None, {})
        vivi = [p for p in self.sis.inventario.elenco_prenotazioni(alloggio_id="casa1", limit=50)
                if not p.get("rimborsato")]
        self.assertFalse(s == 201 and rec is not None,
                         "PRENOTAZIONE CONFERMATA SENZA LA STANZA: il blocco era stato liberato e il "
                         "secondo clic l'ha creata lo stesso (blocchi vivi sulla casa: %d) (%s %r)"
                         % (len(vivi), s, c))
        # la stanza e' gia' libera: riprovare non serve, va rifatto il preventivo (codice tradotto)
        self.assertEqual((409, "preventivo_scaduto"), (s, c.get("errore")), "%r" % (c,))
        self.assertFalse(c.get("riprova"), "«riprova» su un blocco liberato: non servirebbe mai")
        # g10 (30/11): il clic respinto non chiede piu' una pagina a Stripe (prima: crea + chiudi)
        self.assertEqual(([], []), (self.create, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic respinto")
        _s, q = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa1", "check_in": self.ci, "check_out": self.co,
                        "party": 2})
        self.qt = q["quote_token"]           # un preventivo nuovo prenota come sempre
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        self.assertTrue(c.get("payment_url"), "%r" % (c,))

    def test_g6_su_richiesta_due_clic_insieme_una_sola_richiesta_all_host(self):
        """g6 (30/11), CHIUSO CON LA MISURA (scritta in REGISTRO_INGEGNERIA, voce g6-g7). Su richiesta,
        dentro la gara il secondo clic riceve 409 «riprova» e non `in_attesa_host`: e' il vero,
        perche' in quell'istante la richiesta del primo non e' ancora scritta (se il primo
        fallisse, «richiesta inviata» sarebbe una promessa falsa). Qui si tiene cio' che conta:
        UNA richiesta all'host, la pagina in piu' chiusa, e al clic dopo la risposta giusta."""
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa-rich", "titolo": "CR", "citta": "Roma", "paese": "IT",
                "cin": "IT012034B4ABC1DEFH", "prezzo_notte_cents": 20000, "capacita": 4,
                "politica_cancellazione": "flessibile", "modalita_prenotazione": "su_richiesta"},
               self.H)
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa-rich", "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=30)).isoformat(), "unita_totali": 1,
                "prezzo_netto_cents": 20000}, self.H)
        _s, q = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa-rich", "check_in": self.ci, "check_out": self.co,
                        "party": 2})
        self.qt = q.get("quote_token")
        self.assertTrue(self.qt, "PREMESSA: preventivo sull'annuncio su richiesta (%r)" % (q,))
        richieste = []
        vera = self.r._registra_richiesta

        def spia(corpo, dati):
            richieste.append(corpo.get("riferimento"))
            return vera(corpo, dati)
        self.r._registra_richiesta = spia
        self.lento_il_primo = True
        barriera = threading.Barrier(2)
        risposte = [None, None]

        def clic(i):
            barriera.wait()
            if i == 1:
                time.sleep(0.05)
            risposte[i] = self._book()
            self._seconda_partita.set()       # g10: come nella prova qui sopra
        fili = [threading.Thread(target=clic, args=(i,)) for i in range(2)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(60)
        self.assertNotIn(None, risposte, "PREMESSA: un clic non ha risposto entro 60 s")
        self.assertTrue(getattr(self, "seconda_arrivata", False),
                        "PREMESSA: il secondo clic non ha finito mentre il primo aspettava la sua "
                        "pagina da Stripe: non c'e' stata la gara")
        esiti = sorted((s, c.get("stato") or c.get("errore")) for s, c in risposte)
        self.assertEqual([(201, "in_attesa_host"), (409, "prenotazione_in_corso")], esiti,
                         "%r" % (risposte,))
        self.assertEqual([None, None], [c.get("payment_url") for _s, c in risposte],
                         "UNA PAGINA DI PAGAMENTO PRIMA CHE L'HOST APPROVI (%r)" % (risposte,))
        rif = next(c["riferimento"] for _s, c in risposte if c.get("riferimento"))
        self.assertEqual([rif], richieste, "l'host deve ricevere UNA richiesta (%r)" % (richieste,))
        self.assertEqual("in_attesa_host", self._pendente(rif)[0]["stato"])
        s, c = self._book()                  # l'ospite riprova: la sua richiesta c'e'
        self.assertEqual((201, "in_attesa_host", None, rif),
                         (s, c.get("stato"), c.get("payment_url"), c.get("riferimento")),
                         "%r" % (c,))
        self.assertEqual([rif], richieste, "il clic dopo ha rifatto la richiesta (%r)" % (richieste,))
        # g10 (30/11): i due clic dopo il primo non chiedono pagine a Stripe (prima: crea + chiudi,
        # due volte). La sola pagina e' quella del primo clic, e (gruppo A, 1/12) e' la pagina della
        # RICHIESTA, che l'ospite non ha: si chiude una volta sola, al primo clic
        self.assertEqual((1, 1), (len(self.create), len(self.chiuse)),
                         "DOPPIO CLIC: pagine chieste a Stripe (create %r, chiuse %r)"
                         % (self.create, self.chiuse))

    # g7 (30/11): fase59 rifaceva una pagina su Stripe a OGNI clic, anche a quello che arriva
    # quando la prenotazione e' gia' scritta; `_book` la chiudeva. g10 (30/11): due chiamate a
    # Stripe per clic, fuori dal tetto N1 -- fase59 non la rifa' piu'. Misura nel REGISTRO.
    def test_g10_doppio_clic_in_attesa_di_pagamento_non_chiede_pagine_a_stripe(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        s2, c2 = self._book()
        self.assertEqual((201, c["payment_url"]), (s2, c2.get("payment_url")),
                         "PREMESSA: il doppio clic ridà la pagina salvata (%r)" % (c2,))
        self.assertEqual((["cs_pagina1"], []), (self.create, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic che non le usa")
        # il segno e' fra fase59 e `_book`: all'ospite (o all'agente) direbbe «pagina non rifatta»
        # accanto alla pagina buona (silent-failure-hunter, g10)
        self.assertNotIn("pagina_non_rifatta", c2, "%r" % (c2,))

    def test_g10_doppio_clic_a_pagamento_fatto_non_chiede_pagine_a_stripe(self):
        rif = self._secondo_pagamento()
        s, c = self._book()
        self.assertEqual((201, "pagata", None, rif),
                         (s, c.get("stato"), c.get("payment_url"), c.get("riferimento")),
                         "PREMESSA: il doppio clic dopo il pagamento non da' pagine (%r)" % (c,))
        self.assertEqual((["cs_pagina1"], []), (self.create, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic che non le usa")
        self.assertNotIn("pagina_non_rifatta", c, "il segno interno e' arrivato all'ospite (%r)" % (c,))

    def test_g10_doppio_clic_su_una_prenotazione_scaduta_non_chiede_pagine_a_stripe(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        self.assertTrue(self.sis.pagamenti_pendenti.scadi(c["riferimento"]), "PREMESSA: scaduta")
        s2, c2 = self._book()
        self.assertEqual((409, "preventivo_scaduto"), (s2, c2.get("errore")), "PREMESSA %r" % (c2,))
        self.assertEqual((["cs_pagina1"], []), (self.create, self.chiuse),
                         "DOPPIO CLIC: pagine chieste a Stripe per un clic che non le usa")

    def _concierge_che_rifa_la_pagina(self):
        """D19 (g10): lo stato che dopo g10 non capita piu' si costruisce a mano -- al doppio clic
        il concierge riporta una pagina rifatta (come fase59 prima di g10), che nessuno ha avuto.
        Se tornasse, `_book` la deve ancora chiudere (g7) e mai darla all'ospite."""
        vera = self.sis.concierge.prenota

        def prenota(dati):
            r = vera(dati)
            if r.corpo.get("idempotente"):
                r.corpo.pop("pagina_non_rifatta", None)
                r.corpo["payment_url"] = "https://checkout.stripe.test/cs_rifatta"
                r.corpo["stripe_cs"] = "cs_rifatta"
            return r
        return mock.patch.object(self.sis.concierge, "prenota", prenota)

    def test_g7_difesa_una_pagina_rifatta_sul_pendente_scritto_si_chiude(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        with self._concierge_che_rifa_la_pagina():
            s2, c2 = self._book()
        self.assertEqual((201, c["payment_url"]), (s2, c2.get("payment_url")),
                         "la pagina rifatta e' finita all'ospite (%r)" % (c2,))
        self.assertEqual(["cs_rifatta"], self.chiuse,
                         "PAGINA APERTA CHE NESSUNO HA (chiuse %r)" % (self.chiuse,))

    def test_g7_difesa_una_pagina_rifatta_senza_pendente_si_chiude_e_niente_prenotazione(self):
        self.creazioni_rotte = 1
        s, c = self._book()
        self.assertEqual((503, "pagamento_non_disponibile"), (s, c.get("errore")), "PREMESSA %r" % (c,))
        with self._concierge_che_rifa_la_pagina():
            s2, c2 = self._book()
        self.assertEqual((409, "preventivo_scaduto", None), (s2, c2.get("errore"),
                                                             c2.get("payment_url")), "%r" % (c2,))
        self.assertEqual(["cs_rifatta"], self.chiuse,
                         "PAGINA APERTA CHE NESSUNO HA (chiuse %r)" % (self.chiuse,))

    # identificativi lunghi come quelli veri di Stripe (pi_ + 24): il testo dell'ERROR deve stare
    # nei 180 caratteri che il Guardiano manda per email (fase186), dopo i 47 dell'intestazione
    # del registro (main_casavip: ora, livello, nome)
    PI_PRIMO, PI_SECONDO = "pi_" + "P" * 24, "pi_" + "S" * 24

    def _secondo_pagamento(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.assertEqual(200, self._paga(rif, cs, self.PI_PRIMO, "evt_1")[0])
        rec, dj = self._pendente(rif)
        self.assertEqual(("pagato", self.PI_PRIMO), (rec["stato"], dj.get("stripe_pi")), "PREMESSA")
        return rif

    def test_il_doppio_clic_su_un_corpo_illeggibile_non_da_una_seconda_pagina(self):
        # differential-review 24/11 (R1): senza la pagina salvata leggibile, il doppio clic dava la
        # pagina appena rifatta da fase59 -- una SECONDA pagina pagabile (per chi paga in
        # struttura, quella del totale). D19: il corpo rotto si costruisce a mano.
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        prima = c["payment_url"]
        con = sqlite3.connect(os.path.join(self.d, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json='{rotto' WHERE riferimento=?",
                        (c["riferimento"],))
        con.close()
        s, c2 = self._book()
        self.assertNotEqual(201, s, "DOPPIO CLIC SU UN CORPO ROTTO: data una seconda pagina %r "
                                    "(la prima era %r)" % (c2.get("payment_url"), prima))
        self.assertEqual((503, "pagamento_non_disponibile"), (s, c2.get("errore")), "%r" % (c2,))
        self.assertNotIn("payment_url", c2)
        self.assertEqual(self.create[1:], self.chiuse,
                         "la pagina rifatta da fase59 non e' stata chiusa su Stripe")

    def test_un_secondo_pagamento_diverso_non_cancella_il_primo_e_grida(self):
        rif = self._secondo_pagamento()
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        self.assertEqual((200, {"ricevuto": True, "tipo": "checkout.session.completed",
                                "secondo_pagamento": True}), (s, esito))
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_PRIMO, dj.get("stripe_pi"),
                         "IL SECONDO PAGAMENTO HA CANCELLATO IL PRIMO: i rimborsi partirebbero dal "
                         "secondo e del primo non resta traccia")
        errori = [x.getMessage() for x in reg.records if x.levelname == "ERROR"]
        gridato = [e for e in errori if "secondo_pagamento" in e]
        self.assertEqual(1, len(gridato), "SECONDO PAGAMENTO IN SILENZIO: %r" % (errori,))
        self.assertIn("sottocodice: restituire", gridato[0])
        fine = gridato[0].index(rif) + len(rif)
        self.assertIn(self.PI_SECONDO, gridato[0][:fine])
        self.assertLessEqual(47 + fine, 180,
                             "il Guardiano taglia a 180: il secondo pagamento o la prenotazione "
                             "uscirebbero mozzati dall'email (%d) %r" % (47 + fine, gridato[0]))
        self.assertIn(self.PI_PRIMO, gridato[0])

    def test_il_secondo_pagamento_si_vede_anche_a_conferma_del_primo_non_finita(self):
        # code-review 24/11 (mutante B1): il primo pagamento e' salvato ma la sua conferma e'
        # fallita (503, Stripe la ritentera'): la prenotazione e' ancora 'in_attesa'
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        with mock.patch.object(self.r, "_conferma_pagamento", return_value=False):
            s, esito = self._paga(rif, cs, self.PI_PRIMO, "evt_1")
        rec, dj = self._pendente(rif)
        self.assertEqual((503, "in_attesa", self.PI_PRIMO), (s, rec["stato"], dj.get("stripe_pi")),
                         "PREMESSA: primo salvato, conferma da finire (%r)" % (esito,))
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, self.PI_PRIMO), (s, dj.get("stripe_pi")),
                         "A CONFERMA NON FINITA IL SECONDO PAGAMENTO CANCELLA IL PRIMO (%r)" % (esito,))
        self.assertTrue(any("secondo_pagamento" in x.getMessage() for x in reg.records
                            if x.levelname == "ERROR"))
        s, _e = self._paga(rif, cs, self.PI_PRIMO, "evt_1")        # Stripe ritenta il primo
        rec, dj = self._pendente(rif)
        self.assertEqual((200, "pagato", self.PI_PRIMO), (s, rec["stato"], dj.get("stripe_pi")))

    def test_un_secondo_pagamento_solo_bloccato_sulla_carta_si_annulla(self):
        # mutante B7: se il secondo e' un blocco sulla carta non c'e' niente da restituire, c'e'
        # un'autorizzazione da annullare: il sottocodice dice il rimedio giusto
        rif = self._secondo_pagamento()
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", "", "evt_2")
        self.assertEqual(200, s, "%r" % (esito,))
        gridato = [x.getMessage() for x in reg.records
                   if x.levelname == "ERROR" and "secondo_pagamento" in x.getMessage()]
        self.assertEqual(1, len(gridato), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIn("sottocodice: annullare", gridato[0])
        self.assertIn(self.PI_SECONDO, gridato[0])
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_PRIMO, dj.get("stripe_pi"))

    # ── g1 (RIPRENDI, voce 24/11 sera tardi; «autorizzato» 25/11): il secondo pagamento restava
    # SOLO in una riga ERROR. Nessuna lista di lavoro lo mostrava e il pulsante dei rimborsi
    # dovuti conosce un solo pagamento per prenotazione (`stripe_pi`, il primo).
    def _lista(self, rif):
        s, lista = self.g("GET", "/api/admin/rimborsi_dovuti", None, {"X-Admin-Key": "ak"})
        self.assertEqual((200, True), (s, lista.get("controllabile")), "%r" % (lista,))
        return [r for r in lista.get("rimborsi") or [] if r.get("riferimento") == rif]

    def _premi(self, corpo):
        return self.g("POST", "/api/admin/rimborsa_dovuto", corpo, {"X-Admin-Key": "ak"})

    def test_il_secondo_pagamento_va_nei_rimborsi_dovuti_e_il_pulsante_rende_proprio_quello(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "succeeded"      # incassato, nessuna contestazione
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        self.assertGreater(totale, 0, "PREMESSA: la prenotazione ha un totale")
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        righe = self._lista(rif)
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso", True)],
                         [(r.get("payment_intent"), r.get("dovuto_cents"), r.get("gesto"),
                           r.get("bottone")) for r in righe],
                         "L'OSPITE HA PAGATO DUE VOLTE E NESSUNA LISTA LO DICE: resta solo una riga "
                         "nel registro (%r)" % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((200, "rimborsato", totale), (s, o.get("stato"), o.get("importo_cents")),
                         "%r" % (o,))
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso_secondo:" + self.PI_SECONDO)],
                         self.rimborsi, "IL PULSANTE HA RESO ALTRO DAL SECONDO PAGAMENTO (il primo "
                                        "e' quello del soggiorno): %r" % (self.rimborsi,))
        self.assertEqual([], self._lista(rif), "Stripe ha reso e la riga e' ancora in lista")
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((200, "gia_rimborsato", 1), (s, o.get("stato"), len(self.rimborsi)),
                         "PREMUTO DUE VOLTE: %r %r" % (o, self.rimborsi))

    def test_il_secondo_pagamento_solo_bloccato_va_in_lista_e_il_pulsante_lo_annulla(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", "", "evt_2")[0])
        righe = self._lista(rif)
        self.assertEqual([(self.PI_SECONDO, "annullo", True)],
                         [(r.get("payment_intent"), r.get("gesto"), r.get("bottone")) for r in righe],
                         "IL BLOCCO IN PIU' SULLA CARTA NON E' IN LISTA: %r" % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((200, "annullato"), (s, o.get("stato")), "%r" % (o,))
        self.assertEqual(([(self.PI_SECONDO, "annullo_secondo:" + self.PI_SECONDO)], []),
                         (self.annulli, self.rimborsi),
                         "un blocco non incassato si ANNULLA, non si rimborsa (Stripe rifiuta)")
        self.assertEqual([], self._lista(rif), "Stripe dice annullato e la riga e' ancora in lista")

    # ── rilievi di code-review (25/11) sul secondo pagamento ──
    def test_il_secondo_pagamento_contestato_dalla_banca_ha_il_pulsante_spento(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "succeeded"
        self.contestati.add(self.PI_SECONDO)
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        righe = self._lista(rif)
        self.assertEqual([(False, ["contestazione_banca"])],
                         [(r.get("bottone"), r.get("manca")) for r in righe],
                         "PULSANTE ACCESO SU UN PAGAMENTO CONTESTATO: la banca lo rende gia' (%r)"
                         % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((409, []), (s, self.rimborsi), "%r" % (o,))

    def test_un_secondo_blocco_poi_incassato_si_rende_invece_di_restare_fermo(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "succeeded"       # bloccato al webhook, incassato dopo
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", "", "evt_2")[0])
        righe = self._lista(rif)
        self.assertEqual([("rimborso", True)], [(r.get("gesto"), r.get("bottone")) for r in righe],
                         "UN BLOCCO INCASSATO RESTA IN LISTA SENZA STRADA: %r" % (righe,))
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        self.assertEqual(200, self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})[0])
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso_secondo:" + self.PI_SECONDO)],
                         self.rimborsi)

    def test_un_annullo_senza_risposta_non_dice_che_niente_e_partito(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", "", "evt_2")[0])
        with mock.patch.object(self.sis.stripe, "annulla",
                               return_value={"ok": False, "id": "", "motivo": "URLError: timeout"}):
            s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((202, "esito_sconosciuto"), (s, o.get("stato")),
                         "UN ANNULLO SENZA RISPOSTA PUO' ESSERE PARTITO: %r" % (o,))

    def test_col_giornale_illeggibile_il_pulsante_dice_non_lo_so(self):
        rif = self._secondo_pagamento()
        with mock.patch.object(self.sis.finanza, "movimenti",
                               side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((503, "giornale_non_leggibile"), (s, o.get("errore")),
                         "«NON LO SO» DETTO COME «NIENTE DA FARE»: %r" % (o,))
        # giudice della CI (25/11): il TIPO vero nella traccia, «non e' nullo» non basta
        gridato = [x for x in reg.records if "giornale illeggibile" in x.getMessage()]
        self.assertEqual(1, len(gridato), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIs(sqlite3.OperationalError, (gridato[0].exc_info or (None,))[0],
                      "il registro dice che il giornale non si legge ma non dice perche'")

    def test_un_secondo_pagamento_con_un_numero_storto_non_finisce_nel_pannello(self):
        # code-review (25/11): il `pi_` va nel pulsante del pannello; un apice spezzerebbe il codice
        rif = self._secondo_pagamento()
        s, esito = self._paga(rif, "cs_altra_pagina", "pi_x'y", "evt_2")
        self.assertEqual((503, "secondo_pagamento_non_registrato"), (s, esito.get("sottocodice")),
                         "%r" % (esito,))
        self.assertEqual([], self._lista(rif))

    def test_il_secondo_pagamento_ritentato_da_stripe_resta_una_riga_sola(self):
        rif = self._secondo_pagamento()
        for evt in ("evt_2", "evt_3"):        # Stripe rimanda lo stesso pagamento con un altro evento
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, evt)[0])
        self.assertEqual(1, len(self._lista(rif)), "LO STESSO SECONDO PAGAMENTO CONTATO DUE VOLTE")

    def test_il_pulsante_senza_il_pagamento_non_rende_il_secondo_dal_primo(self):
        rif = self._secondo_pagamento()
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        s, o = self._premi({"riferimento": rif})
        self.assertEqual((404, "nessun_rimborso_dovuto", []), (s, o.get("errore"), self.rimborsi),
                         "%r %r" % (o, self.rimborsi))
        s, o = self._premi({"riferimento": rif, "payment_intent": "pi_" + "X" * 24})
        self.assertEqual((404, "nessun_rimborso_dovuto", []), (s, o.get("errore"), self.rimborsi),
                         "un pagamento che il giornale non conosce: %r" % (o,))
        for strano in ("cs_altra_pagina", 7, "pi_ con spazio"):
            s, o = self._premi({"riferimento": rif, "payment_intent": strano})
            self.assertEqual((422, []), (s, self.rimborsi), "%r -> %r" % (strano, o))

    def test_se_il_giornale_non_scrive_il_secondo_pagamento_stripe_ritenta(self):
        # D19: il giornale che non risponde si costruisce a mano; senza la riga il secondo
        # pagamento tornerebbe a vivere solo nel registro
        rif = self._secondo_pagamento()
        with mock.patch.object(self.sis.finanza, "movimento", return_value=None):
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        self.assertEqual((503, "secondo_pagamento_non_registrato"), (s, esito.get("sottocodice")),
                         "%r" % (esito,))
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        self.assertEqual(1, len(self._lista(rif)), "al ritentativo la riga c'e'")

    def _venti_insieme(self, bloccati=False):
        # g3 (29/11): webhook di pagamenti DIVERSI sulla stessa prenotazione nello stesso istante.
        # Il controllo del secondo pagamento legge `stripe_pi`, e `salva_stripe_session` lo scrive
        # dopo, in un'altra transazione: chi ha letto prima che l'altro scrivesse non vede niente e
        # sovrascrive. La gara qui si fa nel modo peggiore e sempre uguale: venti webhook, e la
        # barriera tiene ognuno fermo DOPO il controllo e PRIMA del salvataggio finche' non ci sono
        # arrivati tutti. Chi riceve 503 lo si rimanda, come fa Stripe. `bloccati`: venti blocchi
        # sulla carta (sessione `unpaid`, pagamento `requires_capture` riletto dall'API).
        if bloccati:
            for q in (mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"),
                      mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                        side_effect=lambda cs: {"ok": True, "pi": "pi_" + cs[3:],
                                                                "stato": "requires_capture"})):
                q.start()
                self.addCleanup(q.stop)
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif = c["riferimento"]
        nomi = ["G%02d" % i + "Q" * 21 for i in range(20)]   # lunghi come i veri (pi_ + 24)
        pagamenti = ["pi_" + n for n in nomi]
        pp = self.sis.pagamenti_pendenti
        vero = pp.salva_stripe_session
        barriera = threading.Barrier(20, timeout=30)
        finita_la_gara = threading.Event()
        rotte = []

        def salva_in_gara(*a, **k):
            if not finita_la_gara.is_set():
                try:
                    barriera.wait()
                except threading.BrokenBarrierError:
                    rotte.append(a)
            return vero(*a, **k)
        risposte = [None] * 20

        def avviso(i):
            risposte[i] = self._paga(rif, "cs_" + nomi[i], "" if bloccati else pagamenti[i],
                                     "evt_g3_%d" % i)
        # l'archivio degli eventi su FILE, come in produzione (main_casavip: DB_EVENTI_STRIPE): quello
        # in memoria dei test ha una connessione sola condivisa e venti fili insieme la rompono
        # («cannot commit transaction - SQL statements in progress», misurato il 29/11)
        from fase204_eventi_stripe import crea_archivio_eventi
        su_file = crea_archivio_eventi(os.path.join(self.d, "ev.db"))
        su_file.inizializza_schema()                 # come fa fase81 all'avvio
        q = mock.patch.object(self.sis, "eventi_stripe", su_file)
        q.start()
        self.addCleanup(q.stop)
        with mock.patch.object(pp, "salva_stripe_session", side_effect=salva_in_gara):
            fili = [threading.Thread(target=avviso, args=(i,)) for i in range(20)]
            for f in fili:
                f.start()
            for f in fili:
                f.join(60)
            finita_la_gara.set()
        self.assertNotIn(None, risposte, "PREMESSA: un webhook non ha risposto entro 60 s")
        self.assertEqual([], rotte, "PREMESSA: non tutti e venti sono arrivati insieme al "
                                    "salvataggio: non c'e' stata la gara (%r)" % (risposte,))
        for _giro in range(3):                     # Stripe ritenta chi non ha avuto 200
            for i in [i for i in range(20) if risposte[i][0] != 200]:
                avviso(i)
        self.assertEqual([200] * 20, [s for s, _e in risposte], "%r" % (risposte,))
        rec, dj = self._pendente(rif)
        tenuto = dj.get("stripe_pi")
        self.assertIn(tenuto, pagamenti, "%r" % (dj,))
        self.assertEqual(("pagato", "cs_" + tenuto[3:]), (rec["stato"], dj.get("stripe_cs")),
                         "la pagina salvata non e' quella del pagamento tenuto")
        righe = {str(m.get("evento_id")): m.get("causale") for m in self.sis.finanza.movimenti(rif)
                 if m.get("tipo") == "secondo_pagamento"}
        attese = {"secondo_pagamento:" + x for x in pagamenti if x != tenuto}
        self.assertEqual(attese, set(righe),
                         "PAGAMENTI SPARITI IN SILENZIO: %d su 19 secondi pagamenti senza la loro "
                         "riga, cioe' l'ospite li ha pagati e nessuno li restituira' (mancano %r)"
                         % (len(attese - set(righe)), sorted(attese - set(righe))[:3]))
        return tenuto, dj, righe

    def test_venti_pagamenti_diversi_nello_stesso_istante_non_ne_perdono_nessuno(self):
        _tenuto, _dj, righe = self._venti_insieme()
        self.assertEqual({"restituire"}, set(righe.values()), "%r" % (righe,))

    def test_venti_blocchi_sulla_carta_insieme_segnano_solo_quello_tenuto(self):
        # il blocco si segna PRIMA della conferma (`_segna_blocco_aperto`): un webhook che ha perso
        # la gara del salvataggio non deve arrivarci, o il giro orario incasserebbe a fine finestra
        # un blocco diverso da quello tenuto, e quello tenuto resterebbe un'autorizzazione che scade
        from fase162_pagamenti_pendenti import blocco_della_carta
        tenuto, dj, righe = self._venti_insieme(bloccati=True)
        b = blocco_della_carta(dj)
        self.assertEqual((tenuto, "aperto"), (b.get("pi"), b.get("stato")),
                         "IL BLOCCO SEGNATO NON E' QUELLO DEL PAGAMENTO TENUTO: %r" % (b,))
        self.assertEqual({"annullare"}, set(righe.values()), "%r" % (righe,))

    def _salvataggio_perso(self, poi_info, gia_pagato=False):
        # D19: la gara persa si costruisce a mano, senza fili: il salvataggio dice False e da li'
        # l'archivio risponde come sceglie la prova (`poi_info`, il side_effect di `info`).
        # `gia_pagato`: c'e' gia' un pagamento salvato, e arriva lo STESSO pagamento da un'altra
        # pagina: la lettura non e' vuota e il controllo del secondo pagamento non scatta (stessa
        # pagina = doppione, si ferma prima). Fino a g4 qui arrivava un evento SENZA
        # `payment_intent`: era la scorciatoia che g4 ha chiuso, ora e' un secondo pagamento.
        pi = self.PI_PRIMO
        if gia_pagato:
            rif, cs = self._secondo_pagamento(), "cs_altra_pagina"
        else:
            s, c = self._book()
            self.assertEqual(201, s, "%r" % (c,))
            rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        pp = self.sis.pagamenti_pendenti
        dopo = mock.patch.object(pp, "info", side_effect=poi_info)
        self.addCleanup(dopo.stop)

        def salva_perso(*_a, **_k):
            dopo.start()
            return False
        with mock.patch.object(pp, "salva_stripe_session", side_effect=salva_perso), \
                mock.patch.object(self.r, "_conferma_pagamento", return_value=True) as conferma, \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, cs, pi, "evt_perso")
        return s, esito, conferma.called, reg.records

    def test_un_salvataggio_perso_con_la_rilettura_muta_non_conferma_e_dice_perche(self):
        # non si sa se c'e' stata la gara: niente conferma, col nome vero (non «gara», che
        # manderebbe a cercare un secondo pagamento che magari non c'e') e il TIPO nella traccia
        s, esito, confermato, reg = self._salvataggio_perso(
            sqlite3.OperationalError("database is locked"))
        self.assertEqual((503, "lettura_pendente_fallita"), (s, esito.get("sottocodice")),
                         "%r" % (esito,))
        self.assertFalse(confermato, "CONFERMATO SENZA SAPERE SE UN ALTRO PAGAMENTO HA VINTO")
        detto = [x for x in reg if "salvataggio non riuscito e archivio non riletto"
                 in x.getMessage()]
        self.assertEqual(["ERROR"], [x.levelname for x in detto],
                         "%r" % ([x.getMessage() for x in reg],))
        self.assertIs(sqlite3.OperationalError, (detto[0].exc_info or (None,))[0])
        self.assertFalse([x for x in reg if "sottocodice: in_gara" in x.getMessage()],
                         "UNA GARA DICHIARATA SENZA SAPERE SE C'E' STATA")

    def test_un_salvataggio_perso_con_la_prenotazione_sparita_non_e_una_gara(self):
        # il record non c'e' piu': e' il caso (b) di sempre (si conferma, la conferma lo dice, 503)
        self._sparita(gia_pagato=False)

    def test_un_salvataggio_perso_con_la_prenotazione_sparita_dopo_un_pagamento_non_e_una_gara(self):
        # la lettura teneva gia' un pagamento: «sparita» non e' «cambiata» (la prova di sopra parte
        # da una lettura vuota, dove le due cose coincidono)
        self._sparita(gia_pagato=True)

    def _sparita(self, gia_pagato):
        s, esito, confermato, reg = self._salvataggio_perso(lambda _rif: None, gia_pagato)
        self.assertEqual(503, s, "%r" % (esito,))
        self.assertNotEqual("in_gara", esito.get("sottocodice"), "%r" % (esito,))
        self.assertTrue(confermato, "la strada di sempre (b) non e' stata fatta")
        self.assertFalse([x for x in reg if "sottocodice: in_gara" in x.getMessage()],
                         "FALSO ALLARME DI GARA SU UNA PRENOTAZIONE SPARITA")

    def test_la_gara_persa_si_dice_col_nome_della_risposta_e_del_pagamento(self):
        # code-review 29/11: nel registro lo stesso sottocodice della risposta, e il pagamento
        # arrivato per primo (entro i 180 caratteri del Guardiano)
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        pp = self.sis.pagamenti_pendenti
        vero = pp.salva_stripe_session

        def un_altro_in_mezzo(*a, **k):        # un altro webhook scrive fra lettura e salvataggio
            vero(rif, "cs_altra_pagina", self.PI_PRIMO)
            return vero(*a, **k)
        with mock.patch.object(pp, "salva_stripe_session", side_effect=un_altro_in_mezzo), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            s, esito = self._paga(rif, cs, self.PI_SECONDO, "evt_2")
        self.assertEqual((503, {"errore": "secondo_pagamento", "sottocodice": "in_gara"}),
                         (s, esito))
        detto = [x.getMessage() for x in reg.records
                 if "codice: secondo_pagamento | sottocodice: in_gara |" in x.getMessage()]
        self.assertEqual(1, len(detto), "%r" % ([x.getMessage() for x in reg.records],))
        fine = detto[0].index(rif) + len(rif)
        self.assertIn(self.PI_SECONDO, detto[0][:fine])
        self.assertLessEqual(47 + fine, 180, "%r" % (detto[0],))
        self.assertEqual(self.PI_PRIMO, self._pendente(rif)[1].get("stripe_pi"))

    # ── i rami di difesa del secondo pagamento, costruiti a mano (D19; misurati il 25/11 sui
    # guasti che il giudice della CI genera sulle righe cambiate: nessuna prova li guardava) ──
    def test_se_il_giornale_esplode_stripe_ritenta_e_il_registro_dice_perche(self):
        rif = self._secondo_pagamento()
        with mock.patch.object(self.sis.finanza, "movimento",
                               side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        self.assertEqual((503, "secondo_pagamento_non_registrato"), (s, esito.get("sottocodice")),
                         "IL GIORNALE E' ESPLOSO E STRIPE NON RITENTA: il secondo pagamento "
                         "resterebbe solo nel registro (%r)" % (esito,))
        esploso = [x for x in reg.records if "giornale e' esploso" in x.getMessage()]
        self.assertEqual(1, len(esploso), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIs(sqlite3.OperationalError, (esploso[0].exc_info or (None,))[0],
                      "il registro dice che il giornale e' esploso ma non dice perche'")
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        self.assertEqual(1, len(self._lista(rif)), "al ritentativo la riga c'e'")

    def _lista_intera(self):
        s, lista = self.g("GET", "/api/admin/rimborsi_dovuti", None, {"X-Admin-Key": "ak"})
        self.assertEqual(200, s, "%r" % (lista,))
        return lista

    def test_se_stripe_non_dice_i_rimborsi_del_secondo_la_lista_dice_non_lo_so(self):
        rif = self._secondo_pagamento()
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        vero = self.sis.stripe.rimborsi_di

        def rimborsi_di(pi):       # solo il SECONDO pagamento: il primo si legge come sempre
            if pi == self.PI_SECONDO:
                return {"ok": False, "rimborsi": [], "rimborsato_cents": 0,
                        "motivo": "HTTPError 500"}
            return vero(pi)
        with mock.patch.object(self.sis.stripe, "rimborsi_di", side_effect=rimborsi_di):
            lista = self._lista_intera()
        righe = [r for r in lista.get("rimborsi") or [] if r.get("riferimento") == rif]
        self.assertFalse(lista.get("controllabile"),
                         "STRIPE NON HA DETTO SE E' GIA' RESO E LA LISTA SI DICE CONTROLLATA: %r"
                         % (lista,))
        self.assertIn(rif + ": HTTPError 500", lista.get("motivo_non_controllabile") or "")
        self.assertEqual([(False, [], "HTTPError 500")],
                         [(r.get("bottone"), r.get("manca"), r.get("motivo_stripe")) for r in righe],
                         "PULSANTE ACCESO SENZA SAPERE SE I SOLDI SONO GIA' TORNATI: %r" % (righe,))

    def test_se_stripe_non_dice_lo_stato_del_blocco_la_lista_dice_non_lo_so(self):
        rif = self._secondo_pagamento()
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", "", "evt_2")[0])
        # il finto Stripe non conosce PI_SECONDO (`stati_pi` vuoto): lo stato non si rilegge
        lista = self._lista_intera()
        righe = [r for r in lista.get("rimborsi") or [] if r.get("riferimento") == rif]
        self.assertFalse(lista.get("controllabile"), "%r" % (lista,))
        self.assertEqual([("annullo", False, [])],
                         [(r.get("gesto"), r.get("bottone"), r.get("manca")) for r in righe],
                         "%r" % (righe,))
        self.assertTrue(str(righe[0].get("motivo_stripe")).startswith("risposta_inattesa"),
                        "%r" % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((409, [], []), (s, self.annulli, self.rimborsi),
                         "UN BLOCCO DI CUI STRIPE NON DICE LO STATO E' STATO TOCCATO: %r" % (o,))

    def test_un_rimborso_del_secondo_ancora_in_corso_non_riparte(self):
        rif = self._secondo_pagamento()
        self.stati_pi[self.PI_SECONDO] = "succeeded"
        self.rimborsi_in_corso.add(self.PI_SECONDO)       # Stripe lo prende e lo tiene «pending»
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((202, "in_lavorazione"), (s, o.get("stato")), "%r" % (o,))
        righe = self._lista(rif)
        self.assertEqual([(False, ["rimborso_in_corso"])],
                         [(r.get("bottone"), r.get("manca")) for r in righe],
                         "UN RIMBORSO IN CORSO HA DI NUOVO IL PULSANTE: %r" % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((409, 1), (s, len(self.rimborsi)),
                         "PREMUTO MENTRE IL PRIMO RIMBORSO E' IN CORSO: %r %r" % (o, self.rimborsi))

    def test_se_la_contestazione_non_si_legge_il_pulsante_resta_spento(self):
        rif = self._secondo_pagamento()
        # il finto Stripe non conosce PI_SECONDO: i rimborsi si leggono, la contestazione no
        # (una risposta che non so leggere vuol dire «non lo so», mai «non contestato»)
        self.assertEqual(200, self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")[0])
        righe = self._lista(rif)
        self.assertEqual([(False, ["verifica_contestazione"], 0)],
                         [(r.get("bottone"), r.get("manca"), r.get("attesa_ore")) for r in righe],
                         "PULSANTE ACCESO SENZA SAPERE SE LA BANCA HA CONTESTATO: %r" % (righe,))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((409, []), (s, self.rimborsi), "%r" % (o,))

    def test_se_l_archivio_non_si_legge_stripe_ritenta_e_il_primo_resta(self):
        rif = self._secondo_pagamento()
        vero = self.sis.pagamenti_pendenti.info

        def rotto(r):
            raise sqlite3.OperationalError("database is locked")
        self.sis.pagamenti_pendenti.info = rotto
        try:
            with self.assertLogs("core_auto.server", level="ERROR") as reg:
                s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        finally:
            self.sis.pagamenti_pendenti.info = vero
        self.assertEqual((503, "lettura_pendente_fallita"), (s, esito.get("sottocodice")),
                         "archivio muto e risposta 2xx: Stripe non ritenta e il secondo pagamento "
                         "passa senza controllo (%r)" % (esito,))
        gridato = [x for x in reg.records if "lettura_pendente_fallita" in x.getMessage()]
        self.assertEqual(1, len(gridato), "%r" % ([x.getMessage() for x in reg.records],))
        # il TIPO vero nella traccia: «non e' nullo» non basta, `exc_info=False` vale False
        self.assertIs(sqlite3.OperationalError, (gridato[0].exc_info or (None,))[0],
                      "il guasto dell'archivio senza la sua traccia")
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_PRIMO, dj.get("stripe_pi"))

    def test_senza_archivio_dei_pendenti_il_webhook_non_inventa_un_guasto(self):
        # giudice della mutazione (CI #349, riga del `_pp_gia ... and rif`): un sistema senza
        # l'archivio dei pendenti non e' un archivio guasto -- niente 503 inventato
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        with mock.patch.object(self.sis, "pagamenti_pendenti", None):
            s, esito = self._paga(rif, cs, self.PI_PRIMO, "evt_1")
        self.assertNotEqual("lettura_pendente_fallita", esito.get("sottocodice"), "%r" % (esito,))
        self.assertEqual(200, s, "%r" % (esito,))

    def test_il_409_guarda_il_blocco_solo_se_e_quello_del_preventivo(self):
        # giudice della mutazione (CI #349, righe del 409): rami che la gara non percorre. D19: lo
        # stato si costruisce a mano -- fase59 risponde «gia' tuo» e il pendente non c'e'
        idem = self.qt.split(".")[-1]
        corpo = {"idempotente": True, "payment_url": "https://checkout.stripe.test/cs_x",
                 "stripe_cs": "cs_x", "stato": "confermata"}
        concierge = self.sis.concierge
        # (1) un riferimento che NON e' l'inizio della chiave: il blocco non si legge
        with mock.patch.object(concierge, "prenota", return_value=types.SimpleNamespace(
                status=201, corpo=dict(corpo, riferimento="R-NON-DEL-PREVENTIVO"))), \
                mock.patch.object(self.sis.inventario, "stato_blocco",
                                  return_value="rilasciato") as letto:
            s, c = self._book()
        self.assertEqual((409, "prenotazione_in_corso"), (s, c.get("errore")), "%r" % (c,))
        self.assertEqual([], letto.call_args_list, "letto il blocco di un'altra chiave")
        # (2) un inventario che non sa leggere il blocco: «riprova», senza avvisi inventati
        with mock.patch.object(concierge, "prenota", return_value=types.SimpleNamespace(
                status=201, corpo=dict(corpo, riferimento=idem[:24]))), \
                mock.patch.object(self.sis.inventario, "stato_blocco", None), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s, c = self._book()
        self.assertEqual((409, "prenotazione_in_corso"), (s, c.get("errore")), "%r" % (c,))
        self.assertEqual([], [x.getMessage() for x in reg.records
                              if "stato del blocco non letto" in x.getMessage()])
        # (3) la lettura del blocco esplode: «riprova», e il guasto si dice con la sua traccia
        with mock.patch.object(concierge, "prenota", return_value=types.SimpleNamespace(
                status=201, corpo=dict(corpo, riferimento=idem[:24]))), \
                mock.patch.object(self.sis.inventario, "stato_blocco",
                                  side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s, c = self._book()
        self.assertEqual((409, "prenotazione_in_corso"), (s, c.get("errore")), "%r" % (c,))
        guasto = [x for x in reg.records if "stato del blocco non letto" in x.getMessage()]
        self.assertEqual(1, len(guasto), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIs(sqlite3.OperationalError, (guasto[0].exc_info or (None,))[0],
                      "il guasto della lettura senza la sua traccia")

    def test_la_pagina_in_piu_si_chiude_solo_se_c_e_e_il_guasto_si_vede(self):
        # giudice della mutazione (CI #349, `_chiudi_pagina_in_piu`)
        chiamate = []
        with mock.patch.object(self.sis, "stripe",
                               types.SimpleNamespace(chiudi_sessione=chiamate.append)):
            self.r._chiudi_pagina_in_piu("")
            self.r._chiudi_pagina_in_piu(None)
            self.r._chiudi_pagina_in_piu("cs_vera")
        self.assertEqual(["cs_vera"], chiamate, "chiusa una pagina che non c'e', o non quella vera")
        with mock.patch.object(self.sis, "stripe", types.SimpleNamespace()), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            logging.getLogger("core_auto.server").info("segnale della prova")
            self.r._chiudi_pagina_in_piu("cs_vera")      # un gateway che non sa chiudere: niente
        self.assertEqual(["segnale della prova"], [x.getMessage() for x in reg.records])

        def esplode(_cs):
            raise RuntimeError("Stripe non risponde")
        with mock.patch.object(self.sis, "stripe", types.SimpleNamespace(chiudi_sessione=esplode)), \
                self.assertLogs("core_auto.server", level="WARNING") as reg:
            self.r._chiudi_pagina_in_piu("cs_vera")
        guasto = [x for x in reg.records if "pagina in piu' non chiusa" in x.getMessage()]
        self.assertEqual(1, len(guasto), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIs(RuntimeError, (guasto[0].exc_info or (None,))[0],
                      "il guasto della chiusura senza la sua traccia")

    def test_dopo_un_blocco_mai_incassato_il_secondo_pagamento_e_quello_vero(self):
        rif = self._secondo_pagamento()
        # D19: lo stato si costruisce a mano -- il pagamento tenuto e' un blocco sulla carta finito
        # senza incasso (autorizzazione scaduta): i soldi veri, se arrivano, sono il secondo
        self.assertTrue(self.sis.pagamenti_pendenti.segna_blocco(
            rif, blocco_pi=self.PI_PRIMO, blocco_annullato_ts=int(time.time())))
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        self.assertEqual(200, s, "%r" % (esito,))
        self.assertFalse(esito.get("secondo_pagamento"), "%r" % (esito,))
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_SECONDO, dj.get("stripe_pi"),
                         "SOLDI VERI SCARTATI: il primo non e' mai entrato e il secondo non e' "
                         "stato tenuto")
        self.assertTrue(any("sottocodice: dopo_blocco" in x.getMessage() for x in reg.records
                            if x.levelname == "ERROR"), "nessuno controlla incasso e bonifico")

    # g3-v4a (3/12, misura scritta in RIPRENDI_QUI.md, voce del 3/12): il pagamento VERO che prende il
    # posto di un blocco SCADUTO (eccezione `dopo_blocco`) restava «soldi mai entrati» per il lettore
    # del blocco: il libro non scriveva incasso ne' commissione, il bonifico dell'host non maturava,
    # e chiudendo la prenotazione (ospite, host, admin) l'ospite non riceveva niente -- all'ospite si
    # diceva «rimborso» e a Stripe non partiva nulla. Stato costruito dalla strada vera: il blocco si
    # segna dal webhook, scade su Stripe e lo annulla il giro orario.
    PI_C = "pi_" + "C" * 24

    def _pagata_col_vero_dopo_un_blocco_scaduto(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.stati_pi[self.PI_PRIMO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}):
            self.assertEqual(200, self._paga(rif, cs, "", "evt_1")[0], "PREMESSA: il blocco")
        self.stati_pi[self.PI_PRIMO] = "canceled"            # l'autorizzazione e' scaduta
        self.r._incassa_blocchi(ora_ts=int(time.time()) + 10 * 24 * 3600)
        self.assertIsNotNone(self._pendente(rif)[1].get("blocco_annullato_ts"), "PREMESSA: annullato")
        self.stati_pi[self.PI_C] = "succeeded"
        self.assertEqual(200, self._paga(rif, "cs_terza_pagina", self.PI_C, "evt_C")[0])
        rec, dj = self._pendente(rif)
        self.assertEqual(("pagato", self.PI_C), (rec["stato"], dj.get("stripe_pi")), "PREMESSA")
        return rif

    def _libro(self, rif):
        return sorted((m.get("tipo"), int(m.get("importo_cents") or 0))
                      for m in self.sis.finanza.movimenti(rif))

    def test_g3v4a_il_pagamento_vero_dopo_un_blocco_scaduto_entra_nei_conti(self):
        rif = self._pagata_col_vero_dopo_un_blocco_scaduto()
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        self.assertIn(("incasso", totale), self._libro(rif),
                      "SOLDI ENTRATI E NON REGISTRATI: %r" % (self._libro(rif),))
        self.assertEqual("maturato", self.sis.payout.stato_di(rif),
                         "IL BONIFICO DELL'HOST NON MATURA SU SOLDI ENTRATI")

    def test_g3v4a_l_ospite_che_cancella_riceve_i_soldi_del_pagamento_vero(self):
        rif = self._pagata_col_vero_dopo_un_blocco_scaduto()
        s, c = self.g("POST", "/api/concierge/cancella",
                      {"voucher_token": self._pendente(rif)[1].get("voucher_token")})
        self.assertEqual(200, s, "%r" % (c,))
        promesso = int(c.get("rimborso_cents") or 0)
        self.assertGreater(promesso, 0, "PREMESSA: all'ospite si promette un rimborso (%r)" % (c,))
        self.assertIn((self.PI_C, promesso), [(r[0], r[1]) for r in self._righe(rif)],
                      "PROMESSO UN RIMBORSO CHE NON NASCE: %r, libro %r"
                      % (self._righe(rif), self._libro(rif)))

    def test_g3v4a_cancellata_dall_host_l_ospite_riceve_i_soldi_del_pagamento_vero(self):
        rif = self._pagata_col_vero_dopo_un_blocco_scaduto()
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": rif}, self.H)
        self.assertEqual(200, s, "%r" % (c,))
        self.assertIn((self.PI_C, totale), [(r[0], r[1]) for r in self._righe(rif)],
                      "L'HOST HA CANCELLATO E L'OSPITE NON RIAVRA' NIENTE: %r, libro %r"
                      % (self._righe(rif), self._libro(rif)))

    def test_g3v4a_il_rimborso_dell_admin_restituisce_il_pagamento_vero(self):
        rif = self._pagata_col_vero_dopo_un_blocco_scaduto()
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        idem = (self.sis.pagamenti_pendenti.info(rif) or {}).get("idem_key") or ""
        s, c = self.g("POST", "/api/admin/rimborso", {"alloggio_id": "casa1", "check_in": self.ci,
                      "check_out": self.co, "idem_key": idem}, {"X-Admin-Key": "ak"})
        self.assertEqual(200, s, "%r" % (c,))
        self.assertEqual([(self.PI_C, totale)], [(p, imp) for p, imp, _k in self.rimborsi],
                         "RIMBORSO DELL'ADMIN SENZA SOLDI RESTITUITI: libro %r" % (self._libro(rif),))

    def test_g3v4a_un_blocco_nuovo_salvato_ma_non_segnato_non_e_un_pagamento_vero(self):
        # GEMELLA (ferrea 10): dopo il blocco scaduto arriva un ALTRO blocco; la sessione si salva
        # (`stripe_pi` = il nuovo) ma il segno del blocco fallisce (503, Stripe ritentera'). Fino al
        # ritentativo la prenotazione nomina un pagamento solo AUTORIZZATO: chiudendola adesso non
        # deve nascere un rimborso di soldi mai entrati (la prima stesura di g3-v4a lo faceva).
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.stati_pi[self.PI_PRIMO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}):
            self.assertEqual(200, self._paga(rif, cs, "", "evt_1")[0], "PREMESSA: il blocco")
        self.stati_pi[self.PI_PRIMO] = "canceled"
        self.r._incassa_blocchi(ora_ts=int(time.time()) + 10 * 24 * 3600)
        self.stati_pi[self.PI_C] = "requires_capture"
        self.stati_delle_sessioni["cs_terza_pagina"] = "unpaid"
        self.pi_delle_sessioni["cs_terza_pagina"] = self.PI_C
        with mock.patch.object(self.sis.pagamenti_pendenti, "segna_blocco", return_value=False):
            s2, e2 = self._paga(rif, "cs_terza_pagina", "", "evt_C")
        _rec, dj = self._pendente(rif)
        self.assertEqual((503, self.PI_C, self.PI_PRIMO),
                         (s2, dj.get("stripe_pi"), dj.get("blocco_pi")), "PREMESSA %r %r" % (e2, dj))
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": dj.get("voucher_token")})
        self.assertEqual(200, s, "%r" % (c,))
        self.assertEqual(([], []), (self._righe(rif), self.rimborsi),
                         "RIMBORSO DI SOLDI MAI ENTRATI: libro %r" % (self._libro(rif),))

    def test_lo_stesso_pagamento_rimandato_da_stripe_tace(self):
        # GEMELLO della prova del secondo pagamento (ferrea 10): da sola passerebbe anche senza la
        # guardia, vale in coppia con quella -- che grida, mentre qui sullo STESSO pagamento si tace
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.assertEqual(200, self._paga(rif, cs, "pi_" + cs[3:], "evt_1")[0])
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, cs, "pi_" + cs[3:], "evt_2",
                                  tipo="checkout.session.async_payment_succeeded")
        self.assertEqual(200, s, "%r" % (esito,))
        self.assertEqual([], [x.getMessage() for x in reg.records
                              if x.levelname == "ERROR" and "secondo_pagamento" in x.getMessage()],
                         "FALSO ALLARME: e' lo stesso pagamento")
        _rec, dj = self._pendente(rif)
        self.assertEqual("pi_" + cs[3:], dj.get("stripe_pi"))

    # g4 (29/11, «autorizzato»): un evento di Checkout SENZA `payment_intent` nel corpo. Il controllo
    # del secondo pagamento guardava solo quello dell'evento: non scattava, e il salvataggio riscriveva
    # la pagina (`stripe_cs`) del primo pagamento con quella del secondo. Il pagamento dietro la
    # sessione si chiede a Stripe (casella 10: l'evento e' una fotografia), come per il blocco.
    def test_g4_un_secondo_pagamento_senza_payment_intent_nell_evento_si_vede_lo_stesso(self):
        rif = self._secondo_pagamento()
        cs_primo = self._pendente(rif)[1].get("stripe_cs")
        self.pi_delle_sessioni["cs_altra_pagina"] = self.PI_SECONDO
        self.stati_pi[self.PI_SECONDO] = "succeeded"
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", None, "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, True, self.PI_PRIMO, cs_primo),
                         (s, esito.get("secondo_pagamento"), dj.get("stripe_pi"),
                          dj.get("stripe_cs")),
                         "SECONDO PAGAMENTO SENZA payment_intent NELL'EVENTO: sparito in silenzio e "
                         "la pagina del primo riscritta (%r)" % (esito,))
        gridato = [x.getMessage() for x in reg.records
                   if x.levelname == "ERROR" and "secondo_pagamento" in x.getMessage()]
        self.assertEqual(1, len(gridato), "%r" % (gridato,))
        self.assertIn(self.PI_SECONDO, gridato[0])
        self.assertEqual([self.PI_SECONDO], [r.get("payment_intent") for r in self._lista(rif)],
                         "il secondo pagamento non e' nella lista dei rimborsi col SUO pagamento")

    def test_g4_una_sessione_senza_soldi_non_riscrive_la_pagina_del_pagamento_tenuto(self):
        rif = self._secondo_pagamento()
        cs_primo = self._pendente(rif)[1].get("stripe_cs")
        # una pagina da zero (Stripe: «niente da pagare», nessun pagamento dietro). Oggi fase85 non
        # ne crea (rifiuta un totale non positivo): lo stato si costruisce a mano (D19)
        self.stati_delle_sessioni["cs_altra_pagina"] = "no_payment_required"
        self.pi_delle_sessioni["cs_altra_pagina"] = None
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", None, "evt_2")
        rec, dj = self._pendente(rif)
        # la risposta INTERA (giudice della CI, PR #363: `"ricevuto": True -> False` passava)
        self.assertEqual((200, {"ricevuto": True, "tipo": "checkout.session.completed",
                                "confermato": False, "motivo": "sessione_senza_pagamento"},
                          "pagato", self.PI_PRIMO, cs_primo),
                         (s, esito, rec["stato"], dj.get("stripe_pi"), dj.get("stripe_cs")),
                         "UNA SESSIONE CHE NON HA PRESO SOLDI HA RISCRITTO LA PAGINA DEL PAGAMENTO "
                         "TENUTO (%r)" % (esito,))
        self.assertEqual([], [x.getMessage() for x in reg.records if x.levelname == "ERROR"],
                         "FALSO ALLARME: nessun soldo si e' mosso")
        self.assertTrue(any("sessione_senza_pagamento" in x.getMessage() for x in reg.records
                            if x.levelname == "WARNING"), "la sessione senza soldi passa muta")

    def test_g4_un_altra_sessione_pagata_senza_pagamento_dietro_e_un_non_lo_so(self):
        # la prenotazione tiene gia' un pagamento e un'altra sessione arriva «pagata» senza nessun
        # pagamento dietro: le due letture di Stripe si contraddicono e il secondo pagamento non
        # si sa quale sia. Un 200 lo renderebbe definitivo senza riga di rimborso: 503, ritenta
        rif = self._secondo_pagamento()
        cs_primo = self._pendente(rif)[1].get("stripe_cs")
        self.pi_delle_sessioni["cs_altra_pagina"] = None
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", None, "evt_2")
        rec, dj = self._pendente(rif)
        self.assertEqual((503, "esito_non_applicato", "pagamento_non_trovato", self.PI_PRIMO,
                          cs_primo),
                         (s, esito.get("errore"), esito.get("sottocodice"), dj.get("stripe_pi"),
                          dj.get("stripe_cs")),
                         "UN'ALTRA SESSIONE «PAGATA» SENZA PAGAMENTO: chiusa con un 200 o la pagina "
                         "del primo riscritta (%r)" % (esito,))
        self.assertTrue(any("pagamento_non_trovato" in x.getMessage() for x in reg.records
                            if x.levelname == "ERROR"))

    def test_g4_una_pagina_da_zero_senza_pagamento_tenuto_si_conferma_come_prima(self):
        # GEMELLO (code-review 29/11): «niente da pagare» su una prenotazione senza pagamento e'
        # una prenotazione da zero, che prima di g4 si confermava: si conferma ancora, muta
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.stati_delle_sessioni[cs] = "no_payment_required"
        self.pi_delle_sessioni[cs] = None
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, cs, None, "evt_1")
        rec, dj = self._pendente(rif)
        self.assertEqual((200, "pagato", cs, None),
                         (s, rec["stato"], dj.get("stripe_cs"), dj.get("stripe_pi")),
                         "UNA PRENOTAZIONE DA ZERO NON SI CONFERMA PIU' (%r)" % (esito,))
        self.assertEqual([], [x.getMessage() for x in reg.records if x.levelname == "ERROR"])

    def test_g4_se_stripe_non_dice_il_pagamento_della_sessione_ritenta(self):
        rif = self._secondo_pagamento()
        cs_primo = self._pendente(rif)[1].get("stripe_cs")
        self.pi_delle_sessioni["cs_altra_pagina"] = self.PI_SECONDO   # stato del pagamento muto
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", None, "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((503, "esito_non_applicato", "rilettura_pagamento_fallita", cs_primo),
                         (s, esito.get("errore"), esito.get("sottocodice"), dj.get("stripe_cs")),
                         "NON SI SA SE E' UN SECONDO PAGAMENTO e si e' andati avanti (%r)" % (esito,))
        detto = [x.getMessage() for x in reg.records
                 if x.levelname == "ERROR" and "rilettura_pagamento_fallita" in x.getMessage()]
        self.assertEqual(1, len(detto), "%r" % (detto,))
        # ferrea 9: il motivo che fase85 ha dato (qui la risposta di un altro oggetto), non solo
        # «non riletto»: rete e risposta strana hanno rimedi diversi (silent-failure-hunter 29/11)
        self.assertIn("motivo: risposta_inattesa", detto[0])

    def test_g4_un_primo_pagamento_senza_payment_intent_nell_evento_si_tiene_quello_di_stripe(self):
        # GEMELLO (ferrea 10): sul primo pagamento non si grida, e il pagamento da restituire c'e'
        s, c = self._book()
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.pi_delle_sessioni[cs] = self.PI_PRIMO
        self.stati_pi[self.PI_PRIMO] = "succeeded"
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, cs, None, "evt_1")
        rec, dj = self._pendente(rif)
        self.assertEqual((200, "pagato", self.PI_PRIMO, cs),
                         (s, rec["stato"], dj.get("stripe_pi"), dj.get("stripe_cs")),
                         "PAGATO MA SENZA IL PAGAMENTO DA RESTITUIRE (%r)" % (esito,))
        self.assertEqual([], [x.getMessage() for x in reg.records if x.levelname == "ERROR"])

    # ── g5 (30/11, «autorizzato» del fondatore in questa finestra): una prenotazione CHIUSA
    # ('rimborsato', che e' anche il «da rimborsare» di `marca_da_rimborsare`, o 'cancellata_host')
    # non leggeva il pagamento tenuto: un secondo pagamento riscriveva `stripe_pi` e cadeva nella
    # riga `rimborso_non_confermabile:<rif>`, una sola per prenotazione. MISURATO prima (sonda
    # `sonda_g5` nello scratchpad della sessione 49a17fae): cancellata prima di pagare e poi due
    # pagamenti = UNA riga col SECONDO pagamento, il primo sparito dalla lista dei rimborsi dovuti.
    def _righe(self, rif):
        return sorted((r.get("payment_intent"), r.get("dovuto_cents"), r.get("gesto"),
                       r.get("bottone")) for r in self._lista(rif))

    def _gridati(self, reg):
        return [x.getMessage() for x in reg.records
                if x.levelname == "ERROR" and "codice: secondo_pagamento" in x.getMessage()]

    def _chiusa_prima_di_pagare_e_pagata(self):
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        # l'ospite cancella prima di pagare: fase83 marca il pendente perche' «il link morto non
        # potra' mai piu' confermarla»; il pagamento da quella pagina arriva dopo
        self.assertTrue(self.sis.pagamenti_pendenti.marca_da_rimborsare(rif), "PREMESSA")
        self.assertEqual(200, self._paga(rif, cs, self.PI_PRIMO, "evt_1")[0])
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        self.assertGreater(totale, 0, "PREMESSA: la prenotazione ha un totale")
        prima = self._righe(rif)
        self.assertEqual([(self.PI_PRIMO, totale, None, False)], prima,
                         "PREMESSA: il primo pagamento su una prenotazione chiusa e' un rimborso "
                         "dovuto col SUO pagamento")
        return rif, cs, totale, prima

    def test_g5_cancellata_prima_di_pagare_due_pagamenti_restano_due_rimborsi(self):
        rif, _cs, totale, prima = self._chiusa_prima_di_pagare_e_pagata()
        self.stati_pi[self.PI_SECONDO] = "succeeded"      # incassato: senza, il pulsante e' spento
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        rec, dj = self._pendente(rif)
        self.assertEqual((200, {"ricevuto": True, "tipo": "checkout.session.completed",
                                "secondo_pagamento": True}, "rimborsato", self.PI_PRIMO),
                         (s, esito, rec["stato"], dj.get("stripe_pi")),
                         "IL SECONDO PAGAMENTO HA CANCELLATO IL PRIMO SU UNA PRENOTAZIONE CHIUSA")
        self.assertEqual(sorted(prima + [(self.PI_SECONDO, totale, "rimborso", True)]),
                         self._righe(rif),
                         "L'OSPITE HA PAGATO DUE VOLTE E LA LISTA DEI RIMBORSI DOVUTI NE DICE UNO")
        gridato = self._gridati(reg)
        self.assertEqual(1, len(gridato), "SECONDO PAGAMENTO IN SILENZIO: %r"
                         % ([x.getMessage() for x in reg.records],))
        self.assertIn("sottocodice: restituire", gridato[0])

    def _secondo_su_chiusa(self, chiudi, stato):
        rif = self._secondo_pagamento()
        self.assertTrue(chiudi(rif), "PREMESSA: la prenotazione pagata si chiude (%s)" % stato)
        self.stati_pi[self.PI_SECONDO] = "succeeded"      # incassato, nessuna contestazione
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        rec, dj = self._pendente(rif)
        self.assertEqual((200, {"ricevuto": True, "tipo": "checkout.session.completed",
                                "secondo_pagamento": True}, stato, self.PI_PRIMO),
                         (s, esito, rec["stato"], dj.get("stripe_pi")),
                         "IL SECONDO PAGAMENTO HA CANCELLATO IL PRIMO SU UNA PRENOTAZIONE CHIUSA")
        self.assertEqual(1, len(self._gridati(reg)), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso", True)], self._righe(rif))
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((200, "rimborsato", totale), (s, o.get("stato"), o.get("importo_cents")),
                         "%r" % (o,))
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso_secondo:" + self.PI_SECONDO)],
                         self.rimborsi, "IL PULSANTE HA RESO ALTRO DAL SECONDO PAGAMENTO")

    def test_g5_cancellata_dall_host_il_secondo_pagamento_si_rende_e_il_primo_resta(self):
        self._secondo_su_chiusa(
            lambda rif: self.sis.pagamenti_pendenti.marca_cancellata_host(rif, 0), "cancellata_host")

    def test_g5_rimborsata_il_secondo_pagamento_si_rende_e_il_primo_resta(self):
        self._secondo_su_chiusa(self.sis.pagamenti_pendenti.marca_da_rimborsare, "rimborsato")

    def test_g5_lo_stesso_pagamento_rimandato_su_una_prenotazione_chiusa_resta_una_riga(self):
        # GEMELLO (ferrea 10): lo STESSO pagamento in un evento nuovo (un evento con lo stesso id lo
        # scarta il registro degli eventi prima di arrivare qui); verde prima e dopo
        rif, cs, _totale, prima = self._chiusa_prima_di_pagare_e_pagata()
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, _esito = self._paga(rif, cs, self.PI_PRIMO, "evt_1_bis",
                                   tipo="checkout.session.async_payment_succeeded")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, self.PI_PRIMO, prima), (s, dj.get("stripe_pi"), self._righe(rif)))
        self.assertEqual([], self._gridati(reg))

    def test_g5_chiusa_dopo_un_blocco_mai_incassato_il_pagamento_vero_si_rende(self):
        # code-review 30/11: su una prenotazione CHIUSA il cui pagamento era un blocco mai incassato
        # (l'ospite ha cancellato durante il blocco), un pagamento VERO da un'altra pagina non
        # «diventa il pagamento» (l'ERROR `dopo_blocco` lo diceva al Guardiano) e la strada di
        # sempre lo inghiottiva: `_chiudi_blocco` vedeva il blocco annullato -> «niente da
        # rimborsare», nessuna riga, solo un INFO. MISURATO il 30/11. D19: stato costruito a mano.
        rif = self._secondo_pagamento()
        self.assertTrue(self.sis.pagamenti_pendenti.segna_blocco(
            rif, blocco_pi=self.PI_PRIMO, blocco_annullato_ts=int(time.time())))
        self.assertTrue(self.sis.pagamenti_pendenti.marca_da_rimborsare(rif), "PREMESSA")
        self.stati_pi[self.PI_SECONDO] = "succeeded"      # soldi veri, incassati
        totale = int(self._pendente(rif)[1].get("totale_cents") or 0)
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        gridato = self._gridati(reg)
        self.assertEqual(1, len(gridato), "PAGAMENTO VERO INGHIOTTITO IN SILENZIO: %r"
                         % ([x.getMessage() for x in reg.records],))
        self.assertIn("sottocodice: restituire", gridato[0],
                      "SU UNA PRENOTAZIONE CHIUSA IL GUARDIANO NON DEVE DIRE CHE IL PAGAMENTO NUOVO "
                      "E' QUELLO DELLA PRENOTAZIONE: e' da restituire")
        self.assertEqual((200, True), (s, esito.get("secondo_pagamento")), "%r" % (esito,))
        self.assertEqual([(self.PI_SECONDO, totale, "rimborso", True)], self._righe(rif),
                         "IL PAGAMENTO VERO NON E' FRA I RIMBORSI DOVUTI")

    def test_g5_chiusa_un_secondo_pagamento_solo_bloccato_va_in_lista_e_il_pulsante_lo_annulla(self):
        # code-review 30/11: prima di g5 qui il blocco nuovo si annullava da solo ma riscriveva il
        # pagamento tenuto; ora vale la regola di ogni secondo pagamento (24/11: una persona lo
        # rende, il pulsante ANNULLA un blocco, Stripe rifiuterebbe un rimborso)
        rif = self._secondo_pagamento()
        self.assertTrue(self.sis.pagamenti_pendenti.marca_cancellata_host(rif, 0), "PREMESSA")
        self.stati_pi[self.PI_SECONDO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            self.assertEqual(200, self._paga(rif, "cs_altra_pagina", "", "evt_2")[0])
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_PRIMO, dj.get("stripe_pi"), "IL BLOCCO NUOVO HA CANCELLATO IL PRIMO")
        self.assertEqual([(self.PI_SECONDO, "annullo", True)],
                         [(r[0], r[2], r[3]) for r in self._righe(rif)])
        s, o = self._premi({"riferimento": rif, "payment_intent": self.PI_SECONDO})
        self.assertEqual((200, "annullato"), (s, o.get("stato")), "%r" % (o,))
        self.assertEqual(([(self.PI_SECONDO, "annullo_secondo:" + self.PI_SECONDO)], []),
                         (self.annulli, self.rimborsi))

    def test_g9_dopo_un_blocco_annullato_un_nuovo_blocco_nasce_aperto_e_va_nel_giro(self):
        # g9 (30/11, differential-review R7 del 24/11): il pagamento tenuto era un blocco sulla
        # carta finito senza incasso; arriva un secondo pagamento che e' ANCH'ESSO un blocco.
        # Diventa il pagamento (eccezione `dopo_blocco`), ma `segna_blocco` fondeva i campi e
        # lasciava il segno «annullato» del blocco vecchio: il nuovo nasceva annullato, il giro
        # orario non lo incassava mai e l'autorizzazione scadeva (7 giorni) -- soldi mai entrati.
        from fase162_pagamenti_pendenti import blocco_della_carta
        rif = self._secondo_pagamento()
        self.assertTrue(self.sis.pagamenti_pendenti.segna_blocco(
            rif, blocco_pi=self.PI_PRIMO, blocco_annullato_ts=int(time.time())), "PREMESSA")
        self.stati_pi[self.PI_SECONDO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_SECONDO}):
            s, esito = self._paga(rif, "cs_altra_pagina", "", "evt_2")
        self.assertEqual(200, s, "%r" % (esito,))
        _rec, dj = self._pendente(rif)
        self.assertEqual(self.PI_SECONDO, dj.get("stripe_pi"), "PREMESSA: e' il pagamento vero")
        blocco = blocco_della_carta(dj)
        self.assertEqual((self.PI_SECONDO, "aperto"), (blocco["pi"], blocco["stato"]),
                         "IL BLOCCO NUOVO NASCE ANNULLATO: nessuno lo incassera' (%r)" % (dj,))
        self.assertIn(rif, [r["riferimento"]
                            for r in self.sis.pagamenti_pendenti.blocchi_aperti()],
                      "il giro orario che incassa i blocchi non lo vede")

    def test_g9_il_giro_sul_blocco_gia_sostituito_non_grida_e_non_tocca_il_nuovo(self):
        # giudice della CI #366: il ramo «blocco gia' sostituito» di `_incassa_blocco`. Il giro
        # aveva letto il vecchio aperto; su Stripe e' annullato e la prenotazione (pagata) ha gia'
        # un blocco nuovo vivo: niente ERROR «autorizzazione_scaduta», il nuovo resta aperto
        pp = self.sis.pagamenti_pendenti
        rif = self._secondo_pagamento()
        self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO,
                                        blocco_annullato_ts=int(time.time())), "PREMESSA")
        self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_SECONDO,
                                        blocco_incassa_dal_ts=int(time.time()) + 3600), "PREMESSA")
        self.stati_pi[self.PI_PRIMO] = "canceled"
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            esito = self.r._incassa_blocco(rif, self.PI_PRIMO)
        self.assertEqual("annullato", esito)
        testi = [x.getMessage() for x in reg.records]
        self.assertEqual([], [t for t in testi if "autorizzazione_scaduta" in t],
                         "falso allarme su un blocco gia' sostituito")
        self.assertEqual(1, len([t for t in testi if "annullato un blocco gia' sostituito" in t]),
                         "%r" % (testi,))
        _rec, dj = self._pendente(rif)
        self.assertEqual((self.PI_SECONDO, None), (dj.get("blocco_pi"),
                                                   dj.get("blocco_annullato_ts")), "%r" % (dj,))

    def test_g3v3_il_blocco_nuovo_arrivato_dopo_il_segno_dell_annullo_non_fa_gridare(self):
        # g3-v3 (3/12, gara a barriera giro orario contro webhook, 1 su 25): il giro segna
        # annullato il blocco scaduto e, prima che rilegga la prenotazione, il webhook segna il
        # blocco nuovo (g9). Il giro gridava «soldi mai entrati, contattare l'ospite» mentre il
        # blocco nuovo e' vivo e lo incassera' il giro dopo: falso allarme (ferrea 10). La gemella
        # che grida davvero e' `TestLAutorizzazioneScadutaNonFaDividereSoldiMaiEntrati`.
        pp = self.sis.pagamenti_pendenti
        rif = self._secondo_pagamento()
        self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO, blocco_incassa_dal_ts=1),
                        "PREMESSA")
        self.stati_pi[self.PI_PRIMO] = "canceled"
        vero_segna = pp.segna_blocco

        def il_nuovo_arriva_subito_dopo(r, **k):
            esito = vero_segna(r, **k)
            if k.get("blocco_annullato_ts"):
                self.assertTrue(vero_segna(r, blocco_pi=self.PI_SECONDO,
                                           blocco_incassa_dal_ts=int(time.time()) + 3600),
                                "PREMESSA: il blocco nuovo non si segna sopra l'annullato")
            return esito

        with mock.patch.object(pp, "segna_blocco", side_effect=il_nuovo_arriva_subito_dopo), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            esito = self.r._incassa_blocco(rif, self.PI_PRIMO)
        self.assertEqual("annullato", esito)
        testi = [x.getMessage() for x in reg.records]
        self.assertEqual([], [t for t in testi if "autorizzazione_scaduta" in t],
                         "FALSO ALLARME: il blocco nuovo e' vivo e lo incassa il giro dopo")
        _rec, dj = self._pendente(rif)
        self.assertEqual((self.PI_SECONDO, None), (dj.get("blocco_pi"),
                                                   dj.get("blocco_annullato_ts")), "%r" % (dj,))

    def test_g9_un_fornitore_che_non_sa_annullare_non_finge_l_annullo(self):
        # giudice della CI #366: il ripiego `{"ok": False}` di `_annulla_blocco` senza `annulla`
        pp = self.sis.pagamenti_pendenti
        rif = self._secondo_pagamento()
        self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO,
                                        blocco_incassa_dal_ts=int(time.time()) + 3600), "PREMESSA")
        with mock.patch.object(self.sis, "stripe", types.SimpleNamespace()):
            esito = self.r._annulla_blocco(rif, self.PI_PRIMO)
        self.assertEqual("fallito", esito)
        self.assertIsNone(self._pendente(rif)[1].get("blocco_annullato_ts"),
                          "SEGNATO ANNULLATO UN BLOCCO CHE NESSUNO HA ANNULLATO")

    def test_g12_blocco_segnato_senza_sessione_salvata_un_secondo_pagamento_si_vede(self):
        # g12 (differential-review R8 del 25/11): il controllo del secondo pagamento legge il
        # pagamento tenuto solo da `stripe_pi`. Il primo pagamento e' un blocco sulla carta: il
        # webhook segna il blocco (`blocco_pi`) anche quando il salvataggio della sessione non
        # riesce, e risponde 503 perche' Stripe ritenti. Se prima del ritentativo arriva un
        # pagamento VERO da un'altra pagina, non deve diventare «il pagamento» in silenzio
        # mentre il blocco resta aperto e il giro orario lo incassa: due addebiti, nessun allarme.
        from fase162_pagamenti_pendenti import blocco_della_carta
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        self.stati_pi[self.PI_PRIMO] = "requires_capture"
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}), \
                mock.patch.object(self.sis.pagamenti_pendenti, "salva_stripe_session",
                                  return_value=False):
            s1, e1 = self._paga(rif, cs, "", "evt_1")
        self.assertEqual(503, s1, "PREMESSA: sessione non salvata, Stripe deve ritentare (%r)" % (e1,))
        _rec, dj = self._pendente(rif)
        self.assertEqual(("", self.PI_PRIMO), (dj.get("stripe_pi") or "", blocco_della_carta(dj)["pi"]),
                         "PREMESSA: blocco segnato, sessione non salvata (%r)" % (dj,))
        self.stati_pi[self.PI_SECONDO] = "succeeded"
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s2, e2 = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertNotEqual(self.PI_SECONDO, dj.get("stripe_pi"),
                            "IL SECONDO PAGAMENTO E' DIVENTATO IL PAGAMENTO mentre il blocco %s resta "
                            "aperto: esito %r, %r" % (self.PI_PRIMO, (s2, e2), dj))
        # code-review 1/12: niente di quello che c'era si e' mosso
        self.assertEqual((200, "", self.PI_PRIMO, cs),
                         (s2, dj.get("stripe_pi") or "", blocco_della_carta(dj)["pi"],
                          dj.get("stripe_cs")), "%r %r" % (e2, dj))
        self.assertEqual(1, len(self._gridati(reg)), "SECONDO PAGAMENTO NON GRIDATO: %r"
                         % ([x.getMessage() for x in reg.records],))
        self.assertIn(self.PI_SECONDO, [r[0] for r in self._righe(rif)],
                      "IL SECONDO PAGAMENTO NON E' FRA I RIMBORSI DOVUTI")
        # il ritentativo di Stripe sul primo evento: ora la sessione si salva e il blocco e' il
        # pagamento, IN SILENZIO (ferrea 10: l'allarme tace a macchina sana, code-review 1/12)
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}), \
                self.assertLogs("core_auto.server", level="INFO") as reg3:
            s3, e3 = self._paga(rif, cs, "", "evt_1")
        self.assertEqual(200, s3, "IL RITENTATIVO DEL PRIMO PAGAMENTO NON PASSA PIU': %r" % (e3,))
        self.assertEqual([], [x.getMessage() for x in reg3.records if x.levelname == "ERROR"],
                         "IL RITENTATIVO DEL PRIMO PAGAMENTO GRIDA")
        _rec, dj = self._pendente(rif)
        self.assertEqual((self.PI_PRIMO, self.PI_PRIMO),
                         (dj.get("stripe_pi"), blocco_della_carta(dj)["pi"]), "%r" % (dj,))

    def test_g12_un_blocco_segnato_mentre_un_altro_pagamento_si_salva_non_fa_due_addebiti(self):
        # g12, gara (code-review e silent-failure-hunter 1/12): il pagamento VERO da un'altra pagina
        # legge «nessun pagamento tenuto»; PRIMA che salvi, l'altro webhook (il blocco sulla carta,
        # sessione non salvata) segna il blocco. Il confronto del salvataggio guardava solo
        # `stripe_pi`, ancora vuoto: il secondo diventava il pagamento con il blocco aperto, e il
        # giro orario incassava anche quello. Due addebiti, nessun allarme.
        from fase162_pagamenti_pendenti import blocco_della_carta
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif = c["riferimento"]
        pp = self.sis.pagamenti_pendenti
        vero_salva = pp.salva_stripe_session
        self.stati_pi[self.PI_SECONDO] = "succeeded"

        def il_blocco_arriva_adesso(*a, **k):
            self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO, blocco_incassa_dal_ts=1),
                            "PREMESSA: il blocco dell'altro webhook non si segna")
            return vero_salva(*a, **k)

        with mock.patch.object(pp, "salva_stripe_session", side_effect=il_blocco_arriva_adesso):
            s2, e2 = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((503, "in_gara", "", self.PI_PRIMO),
                         (s2, e2.get("sottocodice"), dj.get("stripe_pi") or "",
                          blocco_della_carta(dj)["pi"]),
                         "IL SECONDO PAGAMENTO E' PASSATO SOPRA IL BLOCCO: %r %r" % (e2, dj))
        # il ritentativo di Stripe lo vede come secondo pagamento, col suo rimborso dovuto
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s3, e3 = self._paga(rif, "cs_altra_pagina", self.PI_SECONDO, "evt_2")
        self.assertEqual((200, 1), (s3, len(self._gridati(reg))), "%r" % (e3,))
        self.assertIn(self.PI_SECONDO, [r[0] for r in self._righe(rif)],
                      "IL SECONDO PAGAMENTO NON E' FRA I RIMBORSI DOVUTI")

    def test_g12_un_pagamento_salvato_mentre_il_blocco_si_segna_non_fa_due_addebiti(self):
        # g12, gara nell'altro ordine (code-review 1/12): il blocco sulla carta non salva la sessione
        # e, fra la sua rilettura e il segno del blocco, il pagamento VERO da un'altra pagina si
        # salva. Il blocco si segnava lo stesso sopra un altro pagamento: il giro orario lo avrebbe
        # incassato.
        from fase162_pagamenti_pendenti import blocco_della_carta
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        pp = self.sis.pagamenti_pendenti
        vero_salva, vero_segna = pp.salva_stripe_session, pp.segna_blocco
        self.stati_pi[self.PI_PRIMO] = "requires_capture"

        def il_pagamento_si_salva_adesso(*a, **k):
            self.assertTrue(vero_salva(rif, "cs_altra_pagina", self.PI_SECONDO, pi_letto=""),
                            "PREMESSA: il pagamento dell'altra pagina non si salva")
            return vero_segna(*a, **k)

        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}), \
                mock.patch.object(pp, "salva_stripe_session", return_value=False), \
                mock.patch.object(pp, "segna_blocco", side_effect=il_pagamento_si_salva_adesso):
            s1, e1 = self._paga(rif, cs, "", "evt_1")
        _rec, dj = self._pendente(rif)
        self.assertEqual((503, self.PI_SECONDO, ""),
                         (s1, dj.get("stripe_pi"), blocco_della_carta(dj)["pi"]),
                         "IL BLOCCO SI E' SEGNATO SOPRA UN ALTRO PAGAMENTO: %r %r" % (e1, dj))
        # il ritentativo di Stripe vede il blocco come secondo pagamento, da annullare
        with mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"), \
                mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                                  return_value={"ok": True, "stato": "requires_capture",
                                                "pi": self.PI_PRIMO}), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s2, e2 = self._paga(rif, cs, "", "evt_1")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, 1, self.PI_SECONDO, ""),
                         (s2, len(self._gridati(reg)), dj.get("stripe_pi"),
                          blocco_della_carta(dj)["pi"]), "%r %r" % (e2, dj))

    def test_g12_un_blocco_nuovo_dopo_uno_annullato_con_la_sessione_non_salvata_resta_il_pagamento(self):
        # g12 (seconda code-review 1/12): g9 col salvataggio della sessione fallito. Il blocco nuovo
        # si segna aperto, `stripe_pi` nomina ancora il vecchio annullato. Al ritentativo di Stripe
        # il controllo leggeva il tenuto da `stripe_pi` (il vecchio) e scriveva il blocco nuovo fra
        # i secondi pagamenti «da annullare», senza salvarlo mai come il pagamento: una persona lo
        # avrebbe annullato e l'host non sarebbe stato pagato. Il blocco APERTO e' il pagamento.
        from fase162_pagamenti_pendenti import blocco_della_carta
        pp = self.sis.pagamenti_pendenti
        rif = self._secondo_pagamento()
        self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO,
                                        blocco_annullato_ts=int(time.time())), "PREMESSA")
        self.stati_pi[self.PI_SECONDO] = "requires_capture"
        sessione_del_blocco = (
            mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"),
            mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                              return_value={"ok": True, "stato": "requires_capture",
                                            "pi": self.PI_SECONDO}))
        with sessione_del_blocco[0], sessione_del_blocco[1], \
                mock.patch.object(pp, "salva_stripe_session", return_value=False):
            s1, e1 = self._paga(rif, "cs_altra_pagina", "", "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((self.PI_PRIMO, self.PI_SECONDO, "aperto"),
                         (dj.get("stripe_pi"), blocco_della_carta(dj)["pi"],
                          blocco_della_carta(dj)["stato"]),
                         "PREMESSA: blocco nuovo aperto, sessione non salvata (%r %r)" % ((s1, e1), dj))
        with sessione_del_blocco[0], sessione_del_blocco[1], \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s2, e2 = self._paga(rif, "cs_altra_pagina", "", "evt_2")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, [], self.PI_SECONDO, []),
                         (s2, self._gridati(reg), dj.get("stripe_pi"), self._righe(rif)),
                         "IL BLOCCO NUOVO E' FINITO FRA I SECONDI PAGAMENTI DA ANNULLARE: %r" % (e2,))
        with mock.patch.object(self.sis.stripe, "incassa", return_value={"ok": True}) as incassa:
            self.r._incassa_blocchi(ora_ts=int(time.time()) + 10 ** 7)
        self.assertEqual([self.PI_SECONDO], [k[0][0] for k in incassa.call_args_list],
                         "IL GIRO ORARIO NON INCASSA IL BLOCCO CHE E' IL PAGAMENTO")

    def test_g12_lo_stesso_blocco_consegnato_due_volte_insieme_non_grida(self):
        # g12 (seconda code-review 1/12): Stripe consegna lo stesso evento due volte nello stesso
        # istante; la prima segna il blocco mentre la seconda decide. Non e' un secondo pagamento:
        # niente ERROR al Guardiano (ferrea 10), e alla fine il blocco e' il pagamento.
        from fase162_pagamenti_pendenti import blocco_della_carta
        s, c = self._book()
        self.assertEqual(201, s, "%r" % (c,))
        rif, cs = c["riferimento"], c["payment_url"].rsplit("/", 1)[-1]
        pp = self.sis.pagamenti_pendenti
        vero_salva = pp.salva_stripe_session
        self.stati_pi[self.PI_PRIMO] = "requires_capture"

        def l_altra_consegna_segna_adesso(*a, **k):
            self.assertTrue(pp.segna_blocco(rif, blocco_pi=self.PI_PRIMO, blocco_incassa_dal_ts=1),
                            "PREMESSA: l'altra consegna non segna il blocco")
            return vero_salva(*a, **k)

        sessione_del_blocco = (
            mock.patch.object(self.sis.stripe, "stato_sessione", return_value="unpaid"),
            mock.patch.object(self.sis.stripe, "pagamento_della_sessione",
                              return_value={"ok": True, "stato": "requires_capture",
                                            "pi": self.PI_PRIMO}))
        with sessione_del_blocco[0], sessione_del_blocco[1], \
                mock.patch.object(pp, "salva_stripe_session",
                                  side_effect=l_altra_consegna_segna_adesso), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            s1, e1 = self._paga(rif, cs, "", "evt_1")
        self.assertEqual([], [x.getMessage() for x in reg.records if x.levelname == "ERROR"],
                         "LO STESSO PAGAMENTO CONSEGNATO DUE VOLTE GRIDA: %r" % ((s1, e1),))
        with sessione_del_blocco[0], sessione_del_blocco[1]:
            s2, e2 = self._paga(rif, cs, "", "evt_1")
        _rec, dj = self._pendente(rif)
        self.assertEqual((200, self.PI_PRIMO, self.PI_PRIMO),
                         (s2, dj.get("stripe_pi"), blocco_della_carta(dj)["pi"]), "%r %r" % (e2, dj))

    # g11 (1/12): il record della prenotazione (il pendente) non si scrive. MISURATO prima di
    # riparare (sonda g11 nello scratchpad della sessione 49a17fae): su richiesta l'ospite leggeva
    # «in_attesa_host», l'host non riceveva niente e i clic dopo avevano «riprova» per tutto il
    # preventivo; immediata, l'ospite riceveva «confermata» e la pagina, pagava, il webhook
    # rispondeva 503 a ogni ritentativo e la pulizia degli orfani liberava un'ora dopo la stanza
    # gia' pagata. Ora: niente prenotazione, stanza liberata, pagina chiusa, 503 onesto.
    def _g11_guasto_alla_prossima_scrittura(self):
        pp = self.sis.pagamenti_pendenti
        vera = pp.registra
        self.scritture = []

        def rotta(*a, **k):
            self.scritture.append(a[0] if a else k.get("riferimento"))
            if len(self.scritture) == 1:
                raise sqlite3.OperationalError("disk I/O error")
            return vera(*a, **k)
        p = mock.patch.object(pp, "registra", side_effect=rotta)
        p.start()
        self.addCleanup(p.stop)

    def _g11_spie(self):
        self.effetti = []
        for nome in ("_avvisa_host_prenotazione", "_avvisa_host_richiesta", "_apri_garanzia",
                     "_registra_payout"):
            p = mock.patch.object(self.r, nome,
                                  side_effect=lambda *a, _n=nome, **k: self.effetti.append(_n))
            p.start()
            self.addCleanup(p.stop)
        for nome in ("_spedisci_email", "_email_provider_spento"):
            p = mock.patch.object(fase83_server, nome,
                                  side_effect=lambda *a, _n=nome, **k: self.effetti.append(_n))
            p.start()
            self.addCleanup(p.stop)

    def _g11_su_richiesta(self):
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": "casa-rich", "titolo": "CR", "citta": "Roma", "paese": "IT",
                "cin": "IT012034B4ABC1DEFH", "prezzo_notte_cents": 20000, "capacita": 4,
                "politica_cancellazione": "flessibile", "modalita_prenotazione": "su_richiesta"},
               self.H)
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": "casa-rich", "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=30)).isoformat(), "unita_totali": 1,
                "prezzo_netto_cents": 20000}, self.H)
        _s, q = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": "casa-rich", "check_in": self.ci, "check_out": self.co,
                        "party": 2})
        self.qt = q.get("quote_token")
        self.assertTrue(self.qt, "PREMESSA: preventivo sull'annuncio su richiesta (%r)" % (q,))

    def _g11_registro_rosso(self, reg):
        righe = [x for x in reg.records
                 if x.levelno >= logging.ERROR and "prenotazione_non_registrata" in x.getMessage()]
        self.assertEqual(1, len(righe), "%r" % ([x.getMessage() for x in reg.records],))
        self.assertIn(self.qt.split(".")[-1][:24], righe[0].getMessage(),
                      "la riga rossa senza il riferimento: non si sa quale prenotazione guardare")
        self.assertIs(sqlite3.OperationalError, (righe[0].exc_info or (None,))[0],
                      "il guasto dell'archivio senza la sua traccia")

    def test_g11_immediata_senza_il_record_non_c_e_prenotazione_ne_pagina(self):
        self._g11_guasto_alla_prossima_scrittura()
        self._g11_spie()
        idem = self.qt.split(".")[-1]
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, c = self._book()
        self.assertEqual((503, "prenotazione_non_registrata", None),
                         (s, c.get("errore"), c.get("payment_url")),
                         "SENZA IL RECORD l'ospite riceve una prenotazione da pagare (%r)" % (c,))
        self.assertEqual("rilasciato", self.sis.inventario.stato_blocco(idem),
                         "la stanza resta tenuta da una prenotazione che non esiste")
        self.assertEqual(self.create, self.chiuse,
                         "la pagina di Stripe resta pagabile: soldi senza prenotazione")
        self.assertEqual([], self.effetti,
                         "ospite o host avvisati, o garanzia e payout aperti, di una prenotazione "
                         "che non esiste")
        self._g11_registro_rosso(reg)
        s, c = self._book()                  # l'ospite riprova: esce subito, niente «riprova»
        self.assertEqual((409, "preventivo_scaduto"), (s, c.get("errore")), "%r" % (c,))
        self.assertEqual(1, len(self.create), "%r" % (self.create,))

    def test_g11_su_richiesta_senza_il_record_l_ospite_non_aspetta_un_host_che_non_sa(self):
        self._g11_su_richiesta()
        self._g11_guasto_alla_prossima_scrittura()
        self._g11_spie()
        idem = self.qt.split(".")[-1]
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, c = self._book()
        self.assertEqual((503, "prenotazione_non_registrata"), (s, c.get("errore")),
                         "SENZA IL RECORD l'ospite legge «richiesta inviata» (%r)" % (c,))
        self.assertNotEqual("in_attesa_host", c.get("stato"), "%r" % (c,))
        self.assertEqual("rilasciato", self.sis.inventario.stato_blocco(idem),
                         "la stanza resta tenuta da una richiesta che nessuno vedra'")
        self.assertEqual(self.create, self.chiuse, "la pagina del primo clic resta aperta")
        self.assertEqual([], self.effetti, "%r" % (self.effetti,))
        self._g11_registro_rosso(reg)
        s, c = self._book()
        self.assertEqual((409, "preventivo_scaduto"), (s, c.get("errore")), "%r" % (c,))

    def test_g11_approvazione_senza_il_record_niente_pagina_all_ospite(self):
        self._g11_su_richiesta()
        s, c = self._book()
        rif = c.get("riferimento")
        self.assertEqual((201, "in_attesa_host"), (s, c.get("stato")), "PREMESSA %r" % (c,))
        idem = self.qt.split(".")[-1]
        self._g11_guasto_alla_prossima_scrittura()
        self._g11_spie()
        esiti_all_ospite = []
        p = mock.patch.object(self.r, "_email_esito_richiesta",
                              side_effect=lambda rec, e: esiti_all_ospite.append(
                                  (rec.get("riferimento"), e)))
        p.start()
        self.addCleanup(p.stop)
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            s, esito = self.r._decidi_richiesta(rif, None, True)
        self.assertEqual((503, "prenotazione_non_registrata"), (s, esito.get("errore")),
                         "SENZA IL RECORD l'host approva e l'ospite riceve la pagina (%r)" % (esito,))
        self.assertEqual("rilasciato", self.sis.inventario.stato_blocco(idem))
        self.assertIn(self.create[-1], self.chiuse,
                      "la pagina dell'approvazione resta pagabile (create %r, chiuse %r)"
                      % (self.create, self.chiuse))
        self.assertEqual([], self.effetti, "%r" % (self.effetti,))
        self._g11_registro_rosso(reg)
        # silent-failure-hunter (1/12): la richiesta e' gia' tolta, quindi l'ospite va avvisato
        # (aspetterebbe un host che ha gia' deciso) e l'host legge un messaggio per lui
        self.assertEqual([(rif, "non_registrata")], esiti_all_ospite,
                         "l'ospite non sa che la sua richiesta e' finita")
        self.assertIn("l'ospite", esito.get("messaggio", ""), "%r" % (esito,))
        self.assertNotIn("rifai il preventivo", esito.get("messaggio", ""),
                         "all'host un messaggio scritto per l'ospite (%r)" % (esito,))

    def test_g11_niente_da_scrivere_non_e_un_guasto(self):
        # giudice della mutazione (1/12, previsto dal PC): senza pagina, senza archivio o senza
        # riferimento non c'e' record da scrivere, e la prenotazione va avanti come prima
        corpo = {"riferimento": "R-g11", "alloggio_id": "casa1", "check_in": self.ci,
                 "check_out": self.co}
        self.assertIs(True, self.r._registra_hold(dict(corpo), "casa1", "R-g11", self.ci,
                                                  self.co, self.qt))          # nessuna pagina
        con_pagina = dict(corpo, payment_url="https://checkout.stripe.test/cs_x")
        self.assertIs(True, self.r._registra_hold(dict(con_pagina), "casa1", "", self.ci,
                                                  self.co, self.qt))          # nessun riferimento
        with mock.patch.object(self.sis, "pagamenti_pendenti", None):
            self.assertIs(True, self.r._registra_hold(dict(con_pagina), "casa1", "R-g11",
                                                      self.ci, self.co, self.qt))
            self.assertIs(True, self.r._registra_richiesta(dict(corpo), {"quote_token": self.qt}))

    def test_g11_il_link_dell_host_dice_cosa_e_successo(self):
        # code-review (1/12): dal link firmato il motivo nuovo finiva in «Link non valido»
        pagina = fase83_server.pagina_azione_html(
            {"ok": False, "azione": "approva", "motivo": "prenotazione_non_registrata"})
        self.assertNotIn("Link non valido", pagina)
        self.assertIn("Approvazione non registrata", pagina)
        self.assertIn("avvisato", pagina)

    def test_g11_la_mail_all_ospite_dice_il_vero(self):
        spedite = []
        rec = {"email": "o@prova.it", "alloggio_id": "casa1", "riferimento": "R-g11",
               "check_in": self.ci, "check_out": self.co}
        with mock.patch.object(self.sis, "email_provider", object()), \
                mock.patch.object(fase83_server, "_spedisci_email",
                                  side_effect=lambda *a: spedite.append(a)):
            self.r._email_esito_richiesta(rec, "non_registrata")
        self.assertEqual(1, len(spedite), "%r" % (spedite,))
        _ep, a, oggetto, corpo, modello, rif = spedite[0]
        self.assertEqual(("o@prova.it", "esito_richiesta", "R-g11"), (a, modello, rif))
        self.assertNotIn("host non", oggetto + corpo,
                         "la colpa all'host, che aveva accettato (%r)" % (oggetto,))
        self.assertIn("Nessun addebito", corpo)

    def test_g11_la_stanza_non_liberata_si_dice(self):
        # silent-failure-hunter (1/12): `rilascia` risponde ok=False SENZA eccezione
        corpo = {"riferimento": "R-g11", "alloggio_id": "casa1", "check_in": self.ci,
                 "check_out": self.co}
        for guasto, motivo in (
                (dict(return_value=types.SimpleNamespace(ok=False, motivo="blocco_inesistente")),
                 "blocco_inesistente"),
                (dict(return_value=None), "ok_falso"),          # nessun esito leggibile
                (dict(side_effect=sqlite3.OperationalError("database is locked")),
                 "OperationalError")):
            with mock.patch.object(self.sis.inventario, "rilascia", **guasto), \
                    self.assertLogs("core_auto.server", level="INFO") as reg:
                s, c = self.r._niente_prenotazione({"quote_token": self.qt}, corpo)
            self.assertEqual((503, "prenotazione_non_registrata"), (s, c.get("errore")))
            righe = [x for x in reg.records if x.levelno >= logging.ERROR
                     and "stanza_non_liberata" in x.getMessage() and "R-g11" in x.getMessage()
                     and "motivo: " + motivo in x.getMessage()]
            self.assertEqual(1, len(righe), "%r %r" % (guasto, [x.getMessage() for x in reg.records]))
        with mock.patch.object(self.sis.inventario, "rilascia",
                               return_value=types.SimpleNamespace(ok=True)), \
                self.assertLogs("core_auto.server", level="INFO") as reg:
            logging.getLogger("core_auto.server").info("g11: rilascio riuscito")
            self.r._niente_prenotazione({"quote_token": self.qt}, corpo)
        self.assertEqual([], [x.getMessage() for x in reg.records
                              if "stanza_non_liberata" in x.getMessage()], "falso allarme")

    def test_g11_senza_il_record_il_credito_torna_all_ospite(self):
        self._g11_guasto_alla_prossima_scrittura()
        liberati = []
        negozio = types.SimpleNamespace(consuma=lambda cid, rif: "nuovo",
                                        libera=lambda cid, rif: liberati.append((cid, rif)))
        vera = self.sis.concierge.prenota

        def con_credito(dati):
            r = vera(dati)
            r.corpo.update({"credito_id": "CR-g11", "sconto_credito_cents": 100})
            return r
        with mock.patch.object(self.sis, "credito_usati", negozio), \
                mock.patch.object(self.sis.concierge, "prenota", side_effect=con_credito):
            s, c = self._book()
        self.assertEqual((503, "prenotazione_non_registrata"), (s, c.get("errore")), "%r" % (c,))
        self.assertEqual([("CR-g11", self.qt.split(".")[-1][:24])], liberati,
                         "il credito resta bruciato su una prenotazione che non esiste")

    def test_g11_un_archivio_che_rifiuta_il_record_vale_come_non_scritto(self):
        # `registra` risponde False senza eccezione: il record non c'e' lo stesso
        with mock.patch.object(self.sis.pagamenti_pendenti, "registra", return_value=False):
            s, c = self._book()
        self.assertEqual((503, "prenotazione_non_registrata"), (s, c.get("errore")), "%r" % (c,))
        self.assertEqual("rilasciato", self.sis.inventario.stato_blocco(self.qt.split(".")[-1]))
        self._g11_su_richiesta()
        with mock.patch.object(self.sis.pagamenti_pendenti, "registra", return_value=False):
            s, c = self._book()
        self.assertEqual((503, "prenotazione_non_registrata"), (s, c.get("errore")), "%r" % (c,))

    def test_g11_col_record_scritto_tutto_come_prima(self):
        # ferrea 10: la strada sana non cambia -- pagina data, niente chiuso, niente riga rossa
        self._g11_spie()
        with self.assertLogs("core_auto.server", level="INFO") as reg:
            logging.getLogger("core_auto.server").info("g11: strada sana")  # assertLogs vuole una riga
            s, c = self._book()
        self.assertEqual((201, "in_attesa_pagamento"), (s, c.get("stato")), "%r" % (c,))
        self.assertTrue(c.get("payment_url"), "%r" % (c,))
        self.assertEqual([], self.chiuse)
        self.assertEqual(("in_attesa", "o@prova.it"),
                         tuple(self._pendente(c["riferimento"])[0][k] for k in ("stato", "email")))
        self.assertEqual([], [x.getMessage() for x in reg.records
                              if "prenotazione_non_registrata" in x.getMessage()])
        for atteso in ("_avvisa_host_prenotazione", "_apri_garanzia", "_registra_payout"):
            self.assertIn(atteso, self.effetti, "%r" % (self.effetti,))


if __name__ == "__main__":
    unittest.main()
