"""GUARDIA — la valuta di un annuncio non si azzera e non cambia sotto le prenotazioni.

DUE DIFETTI dell'audit del 2026-07-22 sull'integrita' fra archivi.

1) AZZERAMENTO SILENZIOSO A EUR.
   La pubblicazione e' un upsert: modificare un annuncio senza rimandare il campo valuta
   faceva scattare il default `"EUR"` di `da_dict`. Un annuncio in **yen** che l'host
   ritoccava (una foto, il prezzo) **tornava in euro di nascosto** — e siccome lo yen non
   ha decimali, il prezzo cambiava anche di scala. La famiglia del difetto dello yen.

2) CAMBIO VALUTA CON PRENOTAZIONI GIA' FATTE.
   Cambiare la valuta di un annuncio dopo che qualcuno ha prenotato renderebbe l'annuncio
   (es. JPY) diverso dal **voucher**, dal **contratto** e dal **registro incassi** di
   quella prenotazione (EUR): lo stesso soggiorno raccontato in due monete. Le prove sono
   firmate nella valuta di allora e non si riscrivono: quindi e' la valuta dell'annuncio
   che non deve cambiare.

COSA SI PRETENDE
  1. modificare un annuncio SENZA mandare la valuta ne conserva la valuta (mai reset a EUR);
  2. cambiare valuta si puo' finche' NON ci sono prenotazioni;
  3. cambiare valuta con una prenotazione gia' fatta -> 409 'valuta_bloccata';
  4. su un annuncio NUOVO la valuta scelta e' libera.
"""

import json
import shutil
import sqlite3
import tempfile
import threading
import unittest

import fase83_server
import fase85_pagamenti_stripe as _stripe
from fase57_vetrina import SLUG_MAX
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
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


def _fake_fetch(url, body, headers):
    import secrets
    return {"url": "https://t/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class TestValutaAnnuncioBloccata(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.sys = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"V" * 32, con_registrazione_host=True,
            db_catalogo="%s/c.db" % d, db_inventario="%s/i.db" % d,
            db_registro_host="%s/r.db" % d, db_accettazioni="%s/a.db" % d,
            db_pendenti="%s/p.db" % d, db_payout="%s/y.db" % d,
            db_garanzia="%s/g.db" % d, db_tassa_comunale="%s/t.db" % d,
            commissione_bps=1000, psp_bps=300, stripe_secret_key="sk"))
        self.r = crea_router(self.sys, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        st, c = self.g("POST", "/api/host/registrazione",
                       {"email": "h@v.it", "password": "password1",
                        "accetta_termini": True, "accetta_clausole": True,
                        "accetta_privacy": True, "doc_sha256": doc_sha256(),
                        "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(st, 201, c)
        self.tok = c["token"]

    def g(self, m, p, b=None, h=None):
        return self.r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    def _pubblica(self, **extra):
        base = {"slug": "zen", "titolo": "Zen House", "citta": "Tokyo", "paese": "JP",
                "prezzo_notte_cents": 18000, "capacita": 2,
                "politica_cancellazione": "flessibile"}
        base.update(extra)
        return self.g("POST", "/api/host/pubblica", base, {"X-Host-Token": self.tok})

    def _valuta_attuale(self):
        d = self.sys.catalogo.dettaglio("zen")
        return d.get("valuta") if isinstance(d, dict) else None

    def _prenota(self, slug="zen"):
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": "2026-08-01", "a": "2026-12-31",
                "unita_totali": 1, "prezzo_netto_cents": 18000}, {"X-Host-Token": self.tok})
        st, q = self.g("POST", "/api/concierge/quote",
                       {"alloggio_id": slug, "check_in": "2026-09-05",
                        "check_out": "2026-09-08", "party": 2})
        self.assertEqual(st, 200, q)
        st, b = self.g("POST", "/api/concierge/book",
                       {"quote_token": q["quote_token"], "email": "o@v.it"})
        self.assertIn(st, (200, 201), b)

    # ─────────────────────────────────────────────────────────────────────────
    def test_annuncio_nuovo_la_valuta_e_libera(self):
        st, c = self._pubblica(valuta="JPY")
        self.assertIn(st, (200, 201), c)
        self.assertEqual(self._valuta_attuale(), "JPY")

    def test_modifica_senza_valuta_NON_azzera_a_EUR(self):
        self._pubblica(valuta="JPY")
        # ritocco il prezzo, NON mando la valuta
        st, c = self._pubblica(prezzo_notte_cents=19000)
        self.assertIn(st, (200, 201), c)
        self.assertEqual(self._valuta_attuale(), "JPY",
                         "modificando senza mandare la valuta e' tornata EUR in silenzio")

    def test_cambio_valuta_consentito_SENZA_prenotazioni(self):
        self._pubblica(valuta="JPY")
        st, c = self._pubblica(valuta="USD")
        self.assertIn(st, (200, 201), c)
        self.assertEqual(self._valuta_attuale(), "USD")

    def test_cambio_valuta_BLOCCATO_con_prenotazioni(self):
        self._pubblica(valuta="JPY")
        self._prenota()
        st, c = self._pubblica(valuta="EUR")
        self.assertEqual(st, 409,
                         "valuta cambiata mentre esistono prenotazioni in JPY: %s" % c)
        self.assertEqual(c.get("errore"), "valuta_bloccata")
        self.assertEqual(self._valuta_attuale(), "JPY", "la valuta e' cambiata lo stesso")

    def test_ripubblicare_la_STESSA_valuta_con_prenotazioni_e_ok(self):
        self._pubblica(valuta="JPY")
        self._prenota()
        st, c = self._pubblica(valuta="JPY", prezzo_notte_cents=20000)
        self.assertIn(st, (200, 201),
                      "ripubblicare con la stessa valuta viene rifiutato: %s" % c)

    # ── 391 e 392 (27/12, «autorizzato»): l'annuncio che il pubblico non vede ─────────
    def _metti(self, stato, slug="zen"):
        st, c = self.g("POST", "/api/host/stato", {"slug": slug, "stato": stato},
                       {"X-Host-Token": self.tok})
        self.assertEqual((200, {"stato": stato}), (st, c))

    def _riga(self, slug="zen"):
        """Moneta, stato e prezzo scritti nel catalogo: `dettaglio` un sospeso non lo vede."""
        d = self.sys.catalogo.dettaglio_owner(slug)
        return d and (d["valuta"], d["stato"], d["prezzo_base_cents"])

    def test_391_sospeso_o_in_bozza_con_prenotazioni_la_valuta_e_BLOCCATA(self):
        self._pubblica(valuta="JPY")
        self._prenota()
        for stato in ("sospeso", "bozza"):
            with self.subTest(stato=stato):
                self._metti(stato)
                st, c = self._pubblica(valuta="USD", prezzo_notte_cents=19000)
                self.assertEqual((409, "valuta_bloccata", ("JPY", stato, 18000)),
                                 (st, c.get("errore"), self._riga()))

    def test_391_392_l_indirizzo_scritto_sporco_e_lo_STESSO_annuncio(self):
        """`valida_scheda` ripulisce l'indirizzo («zen'» diventa «zen»): le protezioni devono
        guardare l'annuncio che verra' salvato, non quello che non esiste. Misurato il 27/12:
        da sospeso e con una prenotazione in yen passava in dollari e tornava ONLINE."""
        self._pubblica(valuta="JPY")
        self._prenota()
        self._metti("sospeso")
        for sporco in ("zen ", " zen", "zen'"):
            with self.subTest(indirizzo=sporco):
                st, c = self._pubblica(slug=sporco, valuta="USD", prezzo_notte_cents=19000)
                self.assertEqual((409, "valuta_bloccata", ("JPY", "sospeso", 18000)),
                                 (st, c.get("errore"), self._riga()))
        st, c = self._pubblica(slug="zen'", prezzo_notte_cents=19000)
        self.assertEqual((201, "zen", ("JPY", "sospeso", 19000)),
                         (st, c.get("slug"), self._riga()), c)
        st, c = self._pubblica(slug="'!'")
        self.assertEqual((422, {"errore": "scheda_non_valida", "dettaglio": "slug_non_valido"}),
                         (st, c))

    def test_391_392_l_indirizzo_TAGLIATO_sul_trattino_e_lo_STESSO_annuncio(self):
        """Il server pulisce l'indirizzo per i controlli e `valida_scheda` lo ripulisce per
        salvare: tagliato alla lunghezza massima proprio su un trattino, la seconda pulizia dava
        un altro indirizzo. Misurato il 27/12: controllato un annuncio che non c'e', cambiato
        moneta e rimesso ONLINE quello vero, sospeso e con una prenotazione."""
        casa = "a" * (SLUG_MAX - 1)
        self._pubblica(slug=casa, valuta="JPY")
        self._prenota(casa)
        self._metti("sospeso", casa)
        st, c = self._pubblica(slug=casa + "-bbb", valuta="USD", prezzo_notte_cents=19000)
        self.assertEqual((409, "valuta_bloccata", ("JPY", "sospeso", 18000)),
                         (st, c.get("errore"), self._riga(casa)))
        st, c = self._pubblica(slug=casa + "-bbb", prezzo_notte_cents=19000)
        self.assertEqual((201, casa, ("JPY", "sospeso", 19000)),
                         (st, c.get("slug"), self._riga(casa)), c)

    def test_391_sospeso_senza_mandare_la_valuta_tiene_la_sua(self):
        self._pubblica(valuta="JPY")
        self._metti("sospeso")
        st, c = self._pubblica(prezzo_notte_cents=19000)
        self.assertEqual((201, ("JPY", "sospeso", 19000)), (st, self._riga()), c)

    def test_391_sospeso_SENZA_prenotazioni_la_valuta_si_cambia(self):
        self._pubblica(valuta="JPY")
        self._metti("sospeso")
        st, c = self._pubblica(valuta="USD")
        self.assertEqual((201, ("USD", "sospeso", 18000)), (st, self._riga()), c)

    def test_391_392_se_l_annuncio_non_si_legge_si_riprova_e_non_si_salva_niente(self):
        """Cade UNA lettura sola, poi il catalogo torna sano. Prima il salvataggio andava avanti:
        moneta di serie (euro) e stato di serie (pubblicato) su un annuncio in yen e sospeso."""
        self._pubblica(valuta="JPY")
        self._metti("sospeso")
        vera = self.sys.catalogo.dettaglio_owner
        # Quante volte legge l'annuncio un salvataggio sano: si MISURA, e cadono tutte, una per
        # volta. Una lettura in piu' nata domani entra da sola nella prova.
        with mock.patch.object(self.sys.catalogo, "dettaglio_owner", side_effect=vera) as sana:
            self._pubblica()
        self.assertGreaterEqual(sana.call_count, 1, "il salvataggio non legge piu' l'annuncio")
        for slug, quale, altro in [
                (s, n, a) for n in range(1, sana.call_count + 1)
                for s, a in (("zen", {}), ("zen", {"valuta": "JPY"}), ("casa-nuova", {}))]:
            with self.subTest(slug=slug, cade_la_lettura=quale, altro=altro):
                prima, letture = self._riga(slug), []

                def cade_una_volta(s, quale=quale, letture=letture):
                    letture.append(s)
                    if len(letture) == quale:
                        raise sqlite3.OperationalError("database is locked")
                    return vera(s)
                with self.assertLogs("core_auto", "ERROR") as registro:
                    with mock.patch.object(self.sys.catalogo, "dettaglio_owner", cade_una_volta):
                        st, c = self._pubblica(slug=slug, prezzo_notte_cents=19000, **altro)
                    self.assertEqual((503, {"errore": "service_unavailable"}, prima),
                                     (st, c, self._riga(slug)))
                self.assertIn("codice: annuncio_illeggibile", "\n".join(registro.output))
        st, c = self._pubblica(prezzo_notte_cents=19000)
        self.assertEqual((201, ("JPY", "sospeso", 19000)), (st, self._riga()), c)

    def _salva_il_prezzo_mentre(self, gesto):
        """Salva il prezzo (senza dire ne' moneta ne' stato) mentre arriva `gesto`. L'ordine non e'
        affidato al caso: appena il salvataggio ha letto l'annuncio parte `gesto`, e si va avanti
        quando ha finito, oppure quando si e' messo in coda alla serratura."""
        vera, serratura = self.sys.catalogo.dettaglio_owner, fase83_server._SERRATURA_PREZZO_BASE
        avanti, risposte, fili = threading.Event(), [], []

        class _InCoda:
            def __enter__(self):
                if not serratura.acquire(blocking=False):
                    avanti.set()
                    serratura.acquire()

            def __exit__(self, *_a):
                serratura.release()

        def l_altro():
            try:
                risposte.append(gesto())
            finally:
                avanti.set()

        def legge(slug):
            riga = vera(slug)
            if not fili:
                fili.append(threading.Thread(target=l_altro, daemon=True))
                fili[0].start()
                self.assertTrue(avanti.wait(30), "l'altro gesto non e' ne' finito ne' in coda")
            return riga
        with mock.patch.object(fase83_server, "_SERRATURA_PREZZO_BASE", _InCoda()), \
                mock.patch.object(self.sys.catalogo, "dettaglio_owner", legge):
            st, c = self._pubblica(prezzo_notte_cents=19000)
            fili[0].join(30)
        self.assertEqual((201, 1), (st, len(risposte)), c)
        return risposte[0]

    def test_392_sospesa_MENTRE_si_salva_il_prezzo_resta_sospesa(self):
        """La gara trovata dalla seconda lettura del 27/12: il salvataggio leggeva lo stato FUORI
        dalla serratura e lo riscriveva dentro. L'host sospendeva in quel mezzo, il server gli
        rispondeva «sospeso», e la casa tornava online."""
        self._pubblica(valuta="JPY")
        risposta = self._salva_il_prezzo_mentre(lambda: self.g(
            "POST", "/api/host/stato", {"slug": "zen", "stato": "sospeso"},
            {"X-Host-Token": self.tok}))
        self.assertEqual(((200, {"stato": "sospeso"}), ("JPY", "sospeso", 19000)),
                         (risposta, self._riga()))

    def test_391_moneta_cambiata_MENTRE_si_salva_il_prezzo_resta_cambiata(self):
        """La stessa gara sulla moneta (annuncio aperto in due schede): una la cambia e riceve
        «salvato», l'altra salvava la moneta letta prima e la rimetteva com'era."""
        self._pubblica(valuta="JPY")
        st, c = self._salva_il_prezzo_mentre(lambda: self._pubblica(valuta="USD"))
        self.assertEqual((201, ("USD", "pubblicato", 18000)), (st, self._riga()), c)


if __name__ == "__main__":
    unittest.main(verbosity=2)
