"""Collaudo SALA DI CONTROLLO Bunker (Incremento 4): integrità + log, sotto sessione Bunker.

Read-only, solo dal Bunker. Invarianti:
  1. /api/bunker/integrita: SENZA sessione -> 403; CON -> {catena, diagnosi}; se il giornale
     e' MANOMESSO la catena lo dice (ok=False + seq_rotta);
  2. /api/bunker/log: SENZA sessione -> 403; CON -> ultime N righe del log persistente,
     N clampato (1..300); righe presenti quando il log esiste;
  3. tutto gated: nessun accesso alla sala senza il 2° muro.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router


# Una costante, non una stringa letterale nel banco: per bandit una password passata come
# letterale e' un segreto cablato (B106), ed e' lo stesso rimedio di test_fase180_bunker.
_CHIAVE_BUNKER_DI_PROVA = "SuperPw@1"


class TestUnaPortaChiusaNonEUnaIntrusione(unittest.TestCase):
    """⛔ D20 — scritta PRIMA della riparazione e vista ROSSA sul codice di produzione.

    `_bunker_auth` scriveva CRITICAL per QUALUNQUE negazione, anche quando la sessione era
    semplicemente ASSENTE: cioe' per ogni scanner che bussa a `/api/bunker/*` e per il
    NOSTRO giudice (`collaudi/verifica_produzione.py`), che a ogni deploy sonda quelle porte
    senza sessione per provare che rispondano 403. Il 2026-09-14, appena il Guardiano ha
    imparato a leggere le righe CRITICAL, ha gridato «7 stati anomali» per 33 sonde del
    giudice, e il watchdog l'ha mandato su Telegram: un falso allarme fabbricato da noi,
    grave quanto uno mancato (regola ferrea 10).

    Le due direzioni: una richiesta SENZA sessione e' una porta chiusa (403, WARNING);
    una richiesta con una sessione PRESENTE MA NON VALIDA e' un possibile attacco (403,
    CRITICAL). Chiave sbagliata, 2FA fallito e break-glass restano CRITICAL altrove.
    """

    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_finanza=f"{d}/fin.db", bunker_password=_CHIAVE_BUNKER_DI_PROVA))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _chiama(self, sessione=None, ip="203.0.113.9"):
        h = {"X-Admin-Key": "ak", "X-Forwarded-For": ip}
        if sessione is not None:
            h["X-Bunker-Session"] = sessione
        return self.r.gestisci("GET", "/api/bunker/integrita", {}, None, h)

    def test_una_sessione_CHIUSA_dallo_stesso_indirizzo_e_403_e_WARNING_non_CRITICAL(self):
        """Errore B della /code-review (21/12, cura 286-288): dopo ogni deploy (un riavvio chiude
        tutte le sessioni) e dopo ogni «Esci» la scheda rimasta aperta manda la sessione chiusa, e
        `_bunker_auth` la scriveva CRITICAL: `fase178_watchdog` ne faceva un allarme al fondatore,
        falso (ferrea 10). L'indirizzo il bunker lo controlla PRIMA della chiusura: chi arriva a
        «sessione_revocata» e' lo stesso indirizzo di quella sessione, non un estraneo."""
        import logging
        tok = self.sis.bunker.crea_sessione("203.0.113.9")
        self.assertTrue(self.sis.bunker.revoca(tok), "misura non valida: la sessione non si chiude")
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, _ = self._chiama(tok)
        self.assertEqual(s, 403, "una sessione chiusa apre ancora la porta")
        negati = [r for r in reg.records if "accesso NEGATO" in r.getMessage()]
        self.assertTrue(any("sessione_revocata" in r.getMessage() for r in negati),
                        "misura non valida: la negazione non dice «sessione_revocata»: %r"
                        % ([r.getMessage() for r in negati],))
        # mutante sopravvissuto del 22/12 (`azione or "?"` -> `and`): la riga deve dire QUALE porta
        self.assertTrue(all("azione=integrita " in r.getMessage() for r in negati),
                        "la riga non dice quale porta del bunker e' stata negata: %r"
                        % ([r.getMessage() for r in negati],))
        self.assertTrue(all(r.levelno < logging.CRITICAL for r in negati),
                        "una sessione CHIUSA mandata dal suo stesso indirizzo e' scritta CRITICAL: "
                        "dopo ogni deploy e ogni «Esci» il fondatore riceve un allarme falso. "
                        "Livelli: %r" % ([logging.getLevelName(r.levelno) for r in negati],))

    def test_una_sessione_CHIUSA_da_un_ALTRO_indirizzo_resta_CRITICAL(self):
        """L'altra direzione dell'errore B: la stessa sessione chiusa, mandata da un indirizzo che
        non e' il suo, e' una sessione rubata, e resta un'intrusione."""
        import logging
        tok = self.sis.bunker.crea_sessione("203.0.113.9")
        self.assertTrue(self.sis.bunker.revoca(tok), "misura non valida: la sessione non si chiude")
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, _ = self._chiama(tok, ip="198.51.100.7")
        self.assertEqual(s, 403)
        negati = [r for r in reg.records if "accesso NEGATO" in r.getMessage()]
        self.assertTrue(negati and all(r.levelno == logging.CRITICAL for r in negati),
                        "una sessione usata da un ALTRO indirizzo non e' piu' CRITICAL: %r"
                        % ([(logging.getLevelName(r.levelno), r.getMessage()) for r in negati],))

    def test_senza_sessione_e_403_e_WARNING_non_CRITICAL(self):
        import logging
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, _ = self._chiama(None)
        self.assertEqual(s, 403, "la porta deve restare chiusa")
        negati = [r for r in reg.records if "accesso NEGATO" in r.getMessage()]
        self.assertTrue(negati, "la negazione deve restare scritta nel registro")
        self.assertTrue(all(r.levelno < logging.CRITICAL for r in negati),
                        "una richiesta SENZA sessione e' scritta CRITICAL: ogni scanner e il "
                        "nostro stesso giudice diventano un'intrusione, e l'allarme che vale "
                        "viene sepolto dal rumore. Livelli: %r"
                        % ([logging.getLevelName(r.levelno) for r in negati],))
        self.assertTrue(any("assente" in r.getMessage() for r in negati),
                        "il motivo deve dire che la sessione era ASSENTE: %r"
                        % ([r.getMessage() for r in negati],))

    def test_con_una_sessione_MANOMESSA_e_403_e_CRITICAL(self):
        """L'altra direzione: un token presente ma falso resta un'intrusione."""
        import logging
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            s, _ = self._chiama("token.falso.manomesso")
        self.assertEqual(s, 403)
        negati = [r for r in reg.records if "accesso NEGATO" in r.getMessage()]
        self.assertTrue(negati and all(r.levelno == logging.CRITICAL for r in negati),
                        "una sessione PRESENTE ma non valida non e' piu' CRITICAL: %r"
                        % ([logging.getLevelName(r.levelno) for r in negati],))


class TestSalaControllo(unittest.TestCase):
    def setUp(self):
        d = self.dir = tempfile.mkdtemp()
        self.finanza_path = f"{d}/fin.db"
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"h" * 32, db_catalogo=f"{d}/c.db",
            db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
            db_finanza=self.finanza_path, bunker_password="SuperPw@1"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak")
        # un movimento nel giornale (cosi' la catena ha qualcosa da verificare)
        self.sis.finanza.movimento(tipo="incasso", riferimento="R1", soggetto="host:h",
                                   importo_cents=1000, valuta="EUR", causale="t")
        # DATA_DIR -> temp, con un app.log finto per il test del log
        self._old_env = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = d
        with open(f"{d}/app.log", "w", encoding="utf-8") as f:
            f.write("2026-07-19 10:00:00 INFO core_auto.server avvio\n")
            f.write("2026-07-19 10:01:00 CRITICAL core_auto.server BUNKER: accesso NEGATO ip=1.2.3.4\n")

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self._old_env
        shutil.rmtree(self.dir, ignore_errors=True)

    def _sessione(self):
        s, out = self.r.gestisci("POST", "/api/bunker/login", {},
                                 json.dumps({"codice": "SuperPw@1"}),
                                 {"X-Admin-Key": "ak", "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(s, 200, out)
        return out["sessione"]

    def _h(self, sess=None):
        h = {"X-Admin-Key": "ak", "X-Forwarded-For": "203.0.113.9"}
        if sess:
            h["X-Bunker-Session"] = sess
        return h

    def test_integrita_gated_e_catena(self):
        s, _ = self.r.gestisci("GET", "/api/bunker/integrita", {}, None, self._h())
        self.assertEqual(s, 403)                       # senza sessione
        sess = self._sessione()
        s, d = self.r.gestisci("GET", "/api/bunker/integrita", {}, None, self._h(sess))
        self.assertEqual(s, 200, d)
        self.assertTrue(d["catena"]["ok"])             # giornale integro
        self.assertIn("diagnosi", d)
        # MANOMISSIONE del giornale -> la sala la denuncia
        con = sqlite3.connect(self.finanza_path)
        con.execute("DROP TRIGGER lg_no_update")
        with con:
            con.execute("UPDATE libro_giornale SET importo_cents=9 WHERE seq=1")
        con.close()
        s, d = self.r.gestisci("GET", "/api/bunker/integrita", {}, None, self._h(sess))
        self.assertFalse(d["catena"]["ok"])
        self.assertEqual(d["catena"]["seq_rotta"], 1)

    def test_log_gated_e_righe(self):
        s, _ = self.r.gestisci("GET", "/api/bunker/log", {}, None, self._h())
        self.assertEqual(s, 403)                       # senza sessione
        sess = self._sessione()
        s, d = self.r.gestisci("GET", "/api/bunker/log", {"n": "50"}, None, self._h(sess))
        self.assertEqual(s, 200, d)
        self.assertIsInstance(d["righe"], list)
        testo = "\n".join(d["righe"])
        self.assertIn("BUNKER: accesso NEGATO", testo)  # gli eventi critici ci sono
        # clamp: n enorme -> non esplode
        s, d = self.r.gestisci("GET", "/api/bunker/log", {"n": "99999"}, None, self._h(sess))
        self.assertEqual(s, 200)
        self.assertLessEqual(len(d["righe"]), 300)


if __name__ == "__main__":
    unittest.main()
