"""
COERENZA della trasparenza commissionale (fase69 via /api/trasparenza).

BUG provato 2026-07-16: la trasparenza — "l'arma che converte l'host" — mostrava un 10% FISSO,
ignorando sia la commissione configurata sia la rampa di lancio. Due incoerenze:
  - COMMISSIONE_BPS=1500 (15%) -> mostrava 10% (SOTTO-stima: l'host crede di tenere di piu').
  - promo di lancio attiva + host nuovo (paga 0%) -> mostrava 10% (undercuta la strategia 0%).
Fix: la commissione mostrata riflette quella REALE (config, o rampa per l'host loggato).
"""
import json
import shutil
import tempfile
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase98_policy_commissione import LANCIO_BPS_AVVIO
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256


def _sistema(bps, promo):
    d = tempfile.mkdtemp()
    s = crea_sistema(ConfigCasaVIP(
        abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
        db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
        db_accettazioni=f"{d}/a.db", commissione_bps=bps, promo_lancio_attiva=promo))
    return d, s, crea_router(s, host_key="hk", base_url="https://bookinvip.com")


def _comm_mostrata(r, headers=None):
    s, c = r.gestisci("GET", "/api/trasparenza",
                      {"prezzo_cents": "10000", "ota": "booking"}, None, headers or {})
    return s, c["scenario_nostro"]["commissione_cents"]


class TestTrasparenzaCoerente(unittest.TestCase):
    def test_riflette_la_config(self):
        # COMMISSIONE_BPS=15% (promo off) -> la trasparenza deve dire 15% su 10000 = 1500
        d, s, r = _sistema(1500, False)
        try:
            st, comm = _comm_mostrata(r)
            self.assertEqual(st, 200)
            self.assertEqual(comm, 1500, "trasparenza sotto/ sovra-stima vs la commissione configurata")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_default_10_percento(self):
        # nessuna regressione: default 10% promo off -> 1000
        d, s, r = _sistema(1000, False)
        try:
            _, comm = _comm_mostrata(r)
            self.assertEqual(comm, 1000)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_rampa_lancio_zero_solo_a_chi_ha_il_posto(self):
        # promo attiva: tariffa d'avvio finche' non ha una casa nella regione aperta; appena la
        # pubblica prende il posto e la trasparenza deve dire zero, come il preventivo
        d, s, r = _sistema(1000, True)
        try:
            self.assertTrue(s.registro_host.apri_regione("Lazio"))
            st, c = r.gestisci("POST", "/api/host/registrazione", {}, json.dumps({
                "email": "h@x.it", "password": "password1", "accetta_termini": True,
                "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
                "versione": CONTRATTO_HOST_VERSIONE}), {})
            self.assertEqual(st, 201, c)
            tok = {"X-Host-Token": c["token"]}
            _, comm = _comm_mostrata(r, tok)
            self.assertEqual(comm, LANCIO_BPS_AVVIO, "senza casa online non ha ancora il posto")
            st, c = r.gestisci("POST", "/api/host/pubblica", {}, json.dumps({
                "slug": "casa", "titolo": "Casa", "citta": "Roma", "paese": "IT",
                "cin": "IT058091C2X5V0ABCD", "prezzo_notte_cents": 10000, "capacita": 2}), tok)
            self.assertEqual(st, 201, c)
            _, comm = _comm_mostrata(r, tok)
            self.assertEqual(comm, 0, "ha il posto e paga zero, ma la trasparenza dice altro")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_promo_generico_senza_host_regime(self):
        """CAMBIO 2026-07-21 (fonte unica `fase98.stato_scaglione`): il visitatore generico
        (nessun host loggato) vede la tariffa A REGIME **configurata**, non un 10% fisso.
        Prima la rampa ignorava COMMISSIONE_BPS mentre il motore la rispettava: la pagina
        MOSTRAVA 10% e il preventivo ne ADDEBITAVA 15%. Ora i due numeri coincidono."""
        d, s, r = _sistema(1500, True)
        try:
            _, comm = _comm_mostrata(r)
            self.assertEqual(comm, 1500,
                             "il generico in promo deve vedere il regime CONFIGURATO (15%), "
                             "cioe' quello che il motore addebiterebbe a un host anziano")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_il_pannello_host_manda_chi_e_l_host(self):
        """⛔ N18 (sito vero, 03/11). Il server sa fare il conto con la commissione VERA
        dell'host (test qui sopra), ma solo se la richiesta dice chi e' l'host. Il
        calcolatore di host.html chiamava /api/trasparenza SENZA authHeaders(): al fondatore
        (8%) diceva «con noi 85 €» su 100 invece di 87, a un host nuovo (0%) 85 invece di 95."""
        import os
        import re
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "host.html"), encoding="utf-8") as f:
            pagina = f.read()
        chiamate = re.findall(r"getJson\(\s*'/api/trasparenza[^;]*;", pagina)
        self.assertTrue(chiamate, "PREMESSA: il calcolatore chiama /api/trasparenza")
        for c in chiamate:
            self.assertIn("headers:authHeaders()", c.replace(" ", ""),
                          "il calcolatore non dice al server chi e' l'host: " + c)

    def test_nessuna_divergenza_mostrato_vs_addebitato(self):
        """GUARDIA ANTI-DIVERGENZA: la vetrina e il motore devono usare la STESSA funzione.
        Rossa se qualcuno reintroduce un calcolo parallelo con parametri diversi."""
        import inspect
        import fase81_bootstrap_casavip as f81
        import fase83_server as f83
        for modulo, nome in ((f81, "fase81 (motore che addebita)"),
                             (f83, "fase83 (vetrina che mostra)")):
            src = inspect.getsource(modulo)
            self.assertIn("stato_scaglione", src, "%s non usa la fonte unica" % nome)
            self.assertNotIn("commissione_bps_lancio(", src,
                             "%s chiama ancora la rampa grezza: rischio divergenza" % nome)


if __name__ == "__main__":
    unittest.main(verbosity=2)
