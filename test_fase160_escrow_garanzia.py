"""Test ESCROW DI GARANZIA (fase160): i soldi all'host solo se l'ospite conferma o passa la
finestra; contestazione blocca; risoluzione a conservazione esatta. + E2E book->garanzia->conferma."""
import json
import logging
import shutil
import sqlite3
import tempfile
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase160_escrow_garanzia import crea_escrow_garanzia
from unittest import mock

import fase59_concierge

# IL PREVENTIVO SI CHIEDE PRIMA DEL SOGGIORNO (bombe a tempo del lotto D, 2026-10-10): il passato
# non si vende piu', e le date fisse di questo file si quotano con l'orologio del preventivo fermo
# al 1 gennaio 2026, prima di tutte; il resto del sistema resta sull'ora vera.
_PREVENTIVO_PRIMA = mock.patch.object(fase59_concierge, "time",
                                      mock.Mock(time=lambda: 1767225600))


def setUpModule():
    _PREVENTIVO_PRIMA.start()


def tearDownModule():
    _PREVENTIVO_PRIMA.stop()


SEG = b"g" * 32
HK = {"X-Host-Key": "hk"}
AK = {"X-Admin-Key": "ak"}


def nella_finestra(sis, voucher_token):
    """L'OROLOGIO DENTRO LE 24 ORE, per premere «tutto ok» o «c'e' un problema» quando lo puo'
    fare l'ospite vero. Regola del fondatore (D-10 nel libro, riparazione (ad) del 14/10): i due
    pulsanti valgono solo fra l'arrivo e lo sblocco della garanzia; prima rispondono
    `non_ancora_arrivato`, dopo `finestra_chiusa`. Le prove scritte prima premevano settimane
    prima dell'arrivo, o a soggiorno finito: proprio i momenti che la regola vieta. D27 punto 2:
    la prova si rende realistica, la regola non si allenta. L'istante e' un'ora prima dello
    sblocco (23 ore dopo l'arrivo), lo stesso di `test_ad_DENTRO_le_24_ore_la_segnalazione_vale`.
    Si ferma solo `time.time`: chi ha un orologio suo (il preventivo) resta dov'e'."""
    rif = sis.firma.decodifica(voucher_token)["riferimento"]
    sblocco = int(sis.garanzia.stato(rif)["sblocco_auto_ts"])
    return mock.patch("time.time", return_value=float(sblocco - 3600))


class TestModulo(unittest.TestCase):
    def setUp(self):
        self.clock = {"t": 1000}
        self.g = crea_escrow_garanzia(":memory:", orologio=lambda: self.clock["t"])
        self.g.inizializza_schema()

    def test_conferma_rilascia_tutto_allhost(self):
        self.assertTrue(self.g.apri("P1", 8500, ora_checkin_ts=1000))
        out = self.g.conferma_ospite("P1")
        self.assertTrue(out["ok"]); self.assertEqual(out["stato"], "rilasciato")
        self.assertEqual(out["host_riceve_cents"], 8500)
        self.assertEqual(self.g.stato("P1")["host_riceve_cents"], 8500)

    def test_apri_idempotente_e_importo_zero(self):
        self.assertTrue(self.g.apri("P2", 5000, ora_checkin_ts=1000))
        self.assertTrue(self.g.apri("P2", 9999, ora_checkin_ts=1000))   # idempotente
        self.assertEqual(self.g.stato("P2")["importo_host_cents"], 5000)
        self.assertFalse(self.g.apri("P3", 0))                          # importo nullo -> no

    def test_contesta_blocca_e_risolvi_conserva(self):
        self.g.apri("P4", 10000, ora_checkin_ts=1000)
        self.assertEqual(self.g.contesta("P4", "manca il wifi dichiarato")["stato"], "contestato")
        # auto-rilascio NON tocca una contestata anche se la finestra e' passata
        self.clock["t"] = 10**9
        self.assertEqual(self.g.auto_rilascia(), 0)
        r = self.g.risolvi("P4", rimborso_ospite_cents=4000)
        self.assertTrue(r["ok"])
        st = self.g.stato("P4")
        self.assertEqual(st["ospite_rimborso_cents"], 4000)
        self.assertEqual(st["host_riceve_cents"], 6000)
        self.assertEqual(st["host_riceve_cents"] + st["ospite_rimborso_cents"], 10000)  # conservazione

    def test_risolvi_clampa_rimborso_oltre_importo(self):
        # GUARDIA (dal mutation testing ⑨): un rimborso richiesto SUPERIORE all'escrow
        # (chiamata diretta a risolvi, bypassando il clamp 0-100% della UI admin) NON
        # deve mai far andare l'host in NEGATIVO. Il min() interno lo blocca a 'imp'.
        self.g.apri("P9", 10000, ora_checkin_ts=1000)
        self.g.contesta("P9", "problema grave")
        r = self.g.risolvi("P9", rimborso_ospite_cents=999999)   # >> importo
        self.assertTrue(r["ok"])
        st = self.g.stato("P9")
        self.assertEqual(st["ospite_rimborso_cents"], 10000)     # clampato all'escrow
        self.assertEqual(st["host_riceve_cents"], 0)             # MAI negativo
        self.assertEqual(st["host_riceve_cents"] + st["ospite_rimborso_cents"], 10000)

    def test_auto_rilascio_dopo_finestra(self):
        self.g.apri("P5", 7000, ora_checkin_ts=1000, finestra_ore=24)
        self.clock["t"] = 1000 + 25 * 3600
        self.assertEqual(self.g.auto_rilascia(), 1)
        self.assertEqual(self.g.stato("P5")["stato"], "rilasciato")

    def test_conferma_solo_da_in_garanzia(self):
        self.g.apri("P6", 5000, ora_checkin_ts=1000)
        self.g.conferma_ospite("P6")
        self.assertFalse(self.g.conferma_ospite("P6")["ok"])           # gia' rilasciata

    def test_annulla_blocca_auto_rilascio(self):
        # prenotazione cancellata SENZA penale -> garanzia annullata -> MAI payout (no auto-rilascio)
        self.g.apri("P7", 5000, ora_checkin_ts=1000)
        self.assertEqual(self.g.annulla("P7")["stato"], "annullato")
        self.clock["t"] = 10 ** 9
        self.assertEqual(self.g.auto_rilascia(), 0)

    # ── TLA+ (22/11) e variant-analysis (23/11): la contestazione della banca ─────────────
    def test_PERSA_chiude_risolto_con_zero_a_tutti_e_il_motivo(self):
        self.g.apri("PP1", 10000, ora_checkin_ts=1000)
        self.g.contesta("PP1", "chargeback:dp_1")
        out = self.g.chiudi_contestazione_persa("PP1", motivo="chargeback_persa:dp_1")
        self.assertEqual({"ok": True, "stato": "risolto", "host_riceve_cents": 0,
                          "ospite_rimborso_cents": 0}, out)
        st = self.g.stato("PP1")
        self.assertEqual(("risolto", 0, 0, "chargeback_persa:dp_1"),
                         (st["stato"], st["host_riceve_cents"], st["ospite_rimborso_cents"],
                          st["motivo"]))

    def test_PERSA_solo_da_contestato(self):
        self.g.apri("PP2", 10000, ora_checkin_ts=1000)
        self.assertEqual({"ok": False, "motivo": "stato_non_valido", "stato": "in_garanzia"},
                         self.g.chiudi_contestazione_persa("PP2", motivo="x"))
        self.assertEqual("in_garanzia", self.g.stato("PP2")["stato"])
        self.assertEqual({"ok": False, "motivo": "id_non_valido"},
                         self.g.chiudi_contestazione_persa(7, motivo="x"))

    def test_PERSA_un_pagamento_tardivo_non_la_riapre(self):
        # il perche' di 'risolto' e non 'annullato': `apri` resuscita solo gli 'annullato'
        self.g.apri("PP3", 10000, ora_checkin_ts=1000)
        self.g.contesta("PP3", "chargeback:dp_3")
        self.g.chiudi_contestazione_persa("PP3", motivo="chargeback_persa:dp_3")
        self.assertTrue(self.g.apri("PP3", 10000, ora_checkin_ts=1000))
        self.clock["t"] = 10 ** 9
        self.assertEqual(0, self.g.auto_rilascia())
        self.assertEqual(("risolto", 0), (self.g.stato("PP3")["stato"],
                                          self.g.stato("PP3")["host_riceve_cents"]))

    def test_la_banca_sopra_la_segnalazione_cambia_solo_il_motivo(self):
        self.g.apri("PB1", 10000, ora_checkin_ts=1000)
        self.g.contesta("PB1", "non corrisponde")
        self.clock["t"] = 2000
        out = self.g.segna_contestazione_banca("PB1", motivo="chargeback:dp_9")
        self.assertEqual({"ok": True, "stato": "contestato"}, out)
        st = self.g.stato("PB1")
        self.assertEqual(("contestato", "chargeback:dp_9|ospite:non corrisponde", 0, 0),
                         (st["stato"], st["motivo"], st["host_riceve_cents"],
                          st["ospite_rimborso_cents"]))
        self.assertEqual(2000, self._aggiornato("PB1"))

    def _aggiornato(self, pid):
        con = self.g._apri()
        try:
            return con.execute("SELECT aggiornato_ts FROM garanzia WHERE prenotazione_id=?",
                               (pid,)).fetchone()[0]
        finally:
            con.close()

    def test_la_banca_sopra_la_segnalazione_senza_testo_e_col_prefisso(self):
        for pid, prima, dopo in (("PB3", "", "chargeback:dp"),
                                 ("PB4", "ospite:chargeback:x", "chargeback:dp|ospite:chargeback:x")):
            with self.subTest(prima=prima):
                self.g.apri(pid, 10000, ora_checkin_ts=1000)
                self.g.contesta(pid, prima)
                self.assertTrue(self.g.segna_contestazione_banca(pid, motivo="chargeback:dp")["ok"])
                self.assertEqual(dopo, self.g.stato(pid)["motivo"])

    def test_la_banca_non_scrive_sopra_un_altra_banca(self):
        self.g.apri("PB5", 10000, ora_checkin_ts=1000)
        self.g.contesta("PB5", "chargeback:dp_prima")
        self.assertEqual({"ok": False, "motivo": "gia_della_banca", "stato": "contestato"},
                         self.g.segna_contestazione_banca("PB5", motivo="chargeback:dp_seconda"))
        self.assertEqual("chargeback:dp_prima", self.g.stato("PB5")["motivo"])
        self.assertEqual({"ok": False, "motivo": "non_trovata"},
                         self.g.segna_contestazione_banca("PB_mai", motivo="chargeback:dp"))

    def test_la_banca_sopra_la_segnalazione_solo_da_contestato(self):
        self.g.apri("PB2", 10000, ora_checkin_ts=1000)
        self.assertEqual({"ok": False, "motivo": "stato_non_valido", "stato": "in_garanzia"},
                         self.g.segna_contestazione_banca("PB2", motivo="chargeback:dp"))
        self.assertEqual(("in_garanzia", ""), (self.g.stato("PB2")["stato"],
                                               self.g.stato("PB2")["motivo"]))
        self.assertEqual({"ok": False, "motivo": "id_non_valido"},
                         self.g.segna_contestazione_banca(None, motivo="chargeback:dp"))

    def test_chiudi_proporzionale_host_tiene_penale(self):
        # cancellazione CON penale: l'host tiene la sua quota, il resto torna all'ospite (conservazione)
        self.g.apri("P8", 10000, ora_checkin_ts=1000)
        self.assertTrue(self.g.chiudi_proporzionale("P8", 8500)["ok"])
        st = self.g.stato("P8")
        self.assertEqual(st["stato"], "risolto")
        self.assertEqual(st["host_riceve_cents"], 8500)
        self.assertEqual(st["ospite_rimborso_cents"], 1500)
        self.assertEqual(st["host_riceve_cents"] + st["ospite_rimborso_cents"], 10000)
        self.clock["t"] = 10 ** 9
        self.assertEqual(self.g.auto_rilascia(), 0)               # risolta -> mai auto-rilascio


class TestE2E(unittest.TestCase):
    def test_book_apre_garanzia_e_ospite_conferma(self):
        d = tempfile.mkdtemp(); self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db",
            db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db", file_referral=f"{d}/ref.json",
            commissione_bps=1500))
        r = crea_router(sis, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")
        def g(m, p, b=None, h=None, q=None):
            return r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})
        g("POST", "/api/host/pubblica", {"host_id": "demo", "slug": "casa", "titolo": "Casa",
          "citta": "Roma", "paese": "IT", "cin": "IT012034B4ABC1DEFG",
          "descrizione": "x", "prezzo_notte_cents": 10000, "capacita": 2,
          "servizi": [], "immagini": []}, HK)
        g("POST", "/api/host/disponibilita_range", {"alloggio_id": "casa", "da": "2026-11-01",
          "a": "2026-11-30", "unita_totali": 1, "prezzo_netto_cents": 10000}, HK)
        _, q = g("POST", "/api/concierge/quote", {"alloggio_id": "casa", "check_in": "2026-11-10",
                 "check_out": "2026-11-12", "party": 1})
        _, b = g("POST", "/api/concierge/book", {"quote_token": q["quote_token"], "email": "o@x.it"})
        ref = b["riferimento"]
        # garanzia aperta col netto host (20000 - 15% = 17000)
        s, st = g("GET", "/api/garanzia/stato", q={"ref": ref}, h=AK)
        self.assertEqual(s, 200)
        self.assertEqual(st["stato"], "in_garanzia")
        self.assertEqual(st["importo_host_cents"], 17000)
        # l'ospite conferma "tutto ok" col voucher -> rilasciato all'host
        with nella_finestra(sis, b["voucher_token"]):
            s, c = g("POST", "/api/garanzia/conferma", {"voucher_token": b["voucher_token"]})
        self.assertEqual(s, 200); self.assertEqual(c["stato"], "rilasciato")
        # contestazione su una gia' rilasciata -> rifiutata. Dentro la finestra anche lei e col
        # motivo letto: fuori, il 409 verrebbe dall'orologio e non dalla garanzia gia' rilasciata
        with nella_finestra(sis, b["voucher_token"]):
            s2, c2 = g("POST", "/api/garanzia/contesta", {"voucher_token": b["voucher_token"]})
        self.assertEqual((s2, c2.get("motivo"), c2.get("stato")),
                         (409, "stato_non_valido", "rilasciato"), c2)


class TestCassaforteNonApertaDeveGRIDARE(unittest.TestCase):
    """SE LA CASSAFORTE NON SI APRE, NON PUO' RESTARE UN SUSSURRO.

    `_apri_garanzia` protegge i soldi dell'ospite: trattiene l'importo dell'host finche' non
    passa la finestra di contestazione. Se `garanzia.apri()` fallisce (archivio bloccato,
    disco pieno) l'errore era ingoiato con un semplice `logger.warning` e la prenotazione
    proseguiva CONFERMATA: l'ospite crede di essere protetto e non lo e'.

    E nessuno se ne accorgeva. Il Guardiano cerca escrow BLOCCATI o SU RIMBORSATA, non
    prenotazioni SENZA escrow -- quel controllo non esiste (registrato come candidato: va
    costruito quando ci saranno prenotazioni vere su cui validarlo, altrimenti rischia falsi
    allarmi sulle 'paga in struttura', che la cassaforte la saltano di proposito).

    Il livello ERROR non e' cosmetico: dal 2026-07-30 il Guardiano LEGGE il registro ogni
    giorno e manda un'email sugli ERROR delle ultime 24h (mai sui warning, che sono 131 e
    includono cose innocue). Alzare il livello e' cio' che trasforma questo guasto da
    invisibile-per-sempre a visibile-entro-un-giorno.

    VISTO ROSSO: col vecchio `logger.warning` questa guardia fallisce.
    """

    def test_il_fallimento_dell_apertura_e_registrato_come_ERRORE(self):
        d = tempfile.mkdtemp(); self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_garanzia=f"{d}/g.db", commissione_bps=1500))
        r = crea_router(sis, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")

        class _CassaforteRotta:
            def apri(self, *a, **k):
                raise RuntimeError("archivio garanzia guasto")
        sis.garanzia = _CassaforteRotta()

        with self.assertLogs("core_auto", level="ERROR") as reg:
            r._apri_garanzia("rif-x", {"netto_host_cents": 17000}, "casa", "2026-11-10")
        unito = " ".join(reg.output).lower()
        self.assertIn("garanzia", unito,
                      "il messaggio non dice che e' la CASSAFORTE a non essersi aperta: %r"
                      % (reg.output,))

    def test_quando_si_apre_NON_scrive_errori(self):
        """Prova di rimozione: sul percorso sano nessun ERROR, o l'email del Guardiano
        diventerebbe rumore quotidiano (regola 10: un falso allarme e' un difetto)."""
        import logging
        d = tempfile.mkdtemp(); self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_garanzia=f"{d}/g.db", commissione_bps=1500))
        r = crea_router(sis, host_key="hk", admin_key="ak", base_url="https://bookinvip.com")
        reg = logging.getLogger("core_auto")
        catturati = []

        class _Spia(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    catturati.append(record.getMessage())
        h = _Spia(); reg.addHandler(h); self.addCleanup(lambda: reg.removeHandler(h))
        r._apri_garanzia("rif-ok", {"netto_host_cents": 17000}, "casa", "2026-11-10")
        self.assertEqual(catturati, [], "grida su un'apertura riuscita: %r" % (catturati,))
        self.assertEqual((sis.garanzia.stato("rif-ok") or {}).get("stato"), "in_garanzia",
                         "setup: la cassaforte doveva aprirsi davvero")


class TestBuchiDiMutazione(unittest.TestCase):
    """LE 20 GUARDIE NATE DALLA MUTAZIONE DEL 2026-08-04.

    Misura di partenza su `fase160_escrow_garanzia.py`: 35 punti esaminati, **15 uccisi e
    20 SOPRAVVISSUTI** con tutti e 13 i sorveglianti — copertura reale 43%. Non voleva dire
    che il modulo fosse rotto: i test erano verdi e il codice fa il suo lavoro. Voleva dire
    che se una di quelle 20 righe cambiasse — per errore, per una riscrittura o per un
    mutante lasciato dentro — **la suite resterebbe verde e nessuno se ne accorgerebbe**. In
    un modulo che decide CHI PRENDE QUANTO fra piattaforma, host e ospite, un interruttore
    invertito e' denaro che finisce alla persona sbagliata.

    LA CONTABILITA' ESATTA, perche' 20 guardie per 20 sopravvissuti non torna da sola:
      · 19 sopravvissuti hanno avuto ognuno la SUA guardia, vista rossa sul suo mutante;
      ·  1 sopravvissuto (riga 43, `_cent`, `>=` -> `>`) resta APERTO e dichiarato: la
         dimostrazione di equivalenza che avevo scritto e' stata REFUTATA da una revisione
         a contesto fresco (basta una sottoclasse di `int` che valga 0 per distinguerli), e
         un sopravvissuto aperto vale piu' di una cecita' dichiarata;
      ·  1 guardia in piu' (`test_riga247`) non nasce da un mutante: copre un punto che il
         generatore NON SA rompere (confronto a catena), e il guasto e' stato iniettato a
         mano per vederla rossa.
      Fa 19 + 1 = 20 prove nuove, con 34 uccisi su 35 e 1 sopravvissuto dichiarato.

    ⚠️ IL DENOMINATORE VERO E' 46, NON 35 — e per un giorno intero questa riga ha detto 43.
    Oltre ai 35 punti mutati lo strumento rinuncia su **11**: 1 operatore a cavallo di due
    righe, **6** dentro i confronti a catena (3 catene da 2 operatori ciascuna) e 4 operatori
    che non sa rompere (`is`, `is not`, `not in`). ⛔ **Il 43 era sbagliato in due modi, tutti
    e due corretti il 2026-08-05:** i 4 muti non venivano contati affatto, e le catene
    venivano contate **per nodo invece che per operatore**. Il conteggio a mano del
    2026-08-04 aveva fatto lo stesso secondo errore, e quando lo strumento riparato ci e'
    arrivato sopra le due misure sembravano confermarsi: **non lo facevano — sbagliavano allo
    stesso modo**. L'ha visto solo un conteggio scritto SEPARATAMENTE, oggi guardia della
    suite (`test_pipeline_ci.TestGeneratoreDiMutanti.
    test_IL_DENOMINATORE_DICHIARATO_COINCIDE_CON_UN_ORACOLO_INDIPENDENTE`).
    Fra i 4 muti c'e' la riga 126, `r["stato"] not in attesi`: **il cancello che decide se
    una transizione che muove denaro e' permessa**. Non e' scoperto (invertirlo fa fallire
    `test_conferma_rilascia_tutto_allhost`), ma nessuno l'ha mai messo alla prova.

    ⚠️ Il numero si legge SOLO con tutti e 13 i sorveglianti (compreso `test_happy_soldi`,
    che esercita l'escrow senza nominare il modulo, quindi lo strumento non lo vede da
    solo). Con 5 killer i sopravvissuti risultavano 23: tre erano FALSI, morti appena
    entrati gli altri occhi.

    Ogni guardia qui sotto e' stata VISTA ROSSA sul suo mutante prima di essere contata
    buona, e dichiara nel nome la riga che sorveglia.
    """

    def setUp(self):
        self.clock = {"t": 1000}
        self.g = crea_escrow_garanzia(":memory:", orologio=lambda: self.clock["t"])
        self.g.inizializza_schema()

    def _sentinella(self):
        """Una garanzia VERA, aperta accanto, che l'operazione rifiutata non deve toccare.

        Senza di lei una guardia sul rifiuto controlla solo l'ESITO: «non ha cambiato
        niente» sarebbe vero per costruzione, perche' l'archivio e' vuoto. Con lei si
        controlla anche l'EFFETTO, che e' la meta' che conta davvero.
        """
        self.g.apri("SENT", 7777, alloggio_id="ALL-SENT", ora_checkin_ts=1000)
        return "SENT"

    def _sentinella_intatta(self, dove):
        st = self.g.stato("SENT")
        self.assertEqual(st["stato"], "in_garanzia", "%s ha toccato un'ALTRA garanzia" % dove)
        self.assertEqual(st["host_riceve_cents"], 0, "%s ha mosso denaro altrui" % dove)
        self.assertEqual(st["ospite_rimborso_cents"], 0, "%s ha mosso denaro altrui" % dove)

    def _su_file(self, stato, importo):
        """Costruisce a mano uno STATO IMPOSSIBILE: una garanzia con importo ZERO.

        `apri()` lo vieta (riga 85), quindi oggi non si raggiunge — ma la D19 vieta di
        dichiarare irraggiungibile un ramo difensivo per merito di un'ALTRA funzione: e' una
        conclusione con una premessa, e il giorno che la premessa cade la cecita' resta. Lo
        stato si costruisce adesso, che costa tre righe.
        """
        import os
        import sqlite3
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        p = os.path.join(d, "g.db")
        g = crea_escrow_garanzia(p, orologio=lambda: self.clock["t"])
        g.inizializza_schema()
        con = sqlite3.connect(p)
        with con:
            con.execute("INSERT INTO garanzia (prenotazione_id, alloggio_id, "
                        "importo_host_cents, stato, sblocco_auto_ts, aperto_ts, "
                        "aggiornato_ts) VALUES ('Z0','',?,?,?,1000,1000)",
                        (importo, stato, 10 ** 12))
        con.close()
        return g

    # ── I CINQUE RIFIUTI DI UN ID NON VALIDO (righe 140 · 147 · 153 · 160 · 172) ──────────
    # Mutante: `False` -> `True` nel dizionario di rifiuto. La chiamata verrebbe dichiarata
    # RIUSCITA pur non avendo fatto niente: chi la usa crede che i soldi si siano mossi.

    def test_riga140_conferma_ospite_rifiuta_id_non_stringa(self):
        self._sentinella()
        out = self.g.conferma_ospite(12345)
        self.assertIs(out["ok"], False, "una conferma con id non valido si dichiara RIUSCITA")
        self.assertEqual(out["motivo"], "id_non_valido")
        self._sentinella_intatta("conferma_ospite con id non valido")

    def test_riga147_contesta_rifiuta_id_non_stringa(self):
        self._sentinella()
        out = self.g.contesta(None, "motivo qualsiasi")
        self.assertIs(out["ok"], False, "una contestazione con id non valido risulta riuscita")
        self.assertEqual(out["motivo"], "id_non_valido")
        self._sentinella_intatta("contesta con id non valido")

    def test_riga153_annulla_rifiuta_id_non_stringa(self):
        self._sentinella()
        out = self.g.annulla(3.14)
        self.assertIs(out["ok"], False, "un annullamento con id non valido risulta riuscito")
        self.assertEqual(out["motivo"], "id_non_valido")
        self._sentinella_intatta("annulla con id non valido")

    def test_riga160_chiudi_proporzionale_rifiuta_id_non_stringa(self):
        self._sentinella()
        out = self.g.chiudi_proporzionale(["P1"], 500)
        self.assertIs(out["ok"], False, "una divisione con id non valido risulta riuscita")
        self.assertEqual(out["motivo"], "id_non_valido")
        self._sentinella_intatta("chiudi_proporzionale con id non valido")

    def test_riga172_risolvi_rifiuta_id_non_stringa(self):
        self._sentinella()
        out = self.g.risolvi(b"P1", rimborso_ospite_cents=500)
        self.assertIs(out["ok"], False, "una risoluzione con id non valido risulta riuscita")
        self.assertEqual(out["motivo"], "id_non_valido")
        self._sentinella_intatta("risolvi con id non valido")

    # ── I DUE CONFINI SU IMPORTO ZERO (righe 162 · 174) ───────────────────────────────────
    # Mutante: `imp <= 0` -> `imp < 0`. Con importo ZERO la funzione non si ferma piu' e
    # CHIUDE la garanzia dichiarandola risolta: una pratica si chiude senza che un centesimo
    # sia stato assegnato a nessuno, e lo stato 'in_garanzia' sparisce per sempre.

    # ⚠️ Queste due NON inchiodano il testo del motivo, di proposito. Oggi il modulo risponde
    # `non_trovata` anche per una riga che ESISTE e vale zero: e' un osservabile debole (due
    # situazioni con rimedi opposti fuse in una stringa sola, regola 9). Se un giorno qualcuno
    # la separasse in `importo_nullo`, sarebbe un MIGLIORAMENTO — e una guardia che diventa
    # rossa su un miglioramento e' una guardia che frena il progetto invece di proteggerlo.
    # Cio' che conta, e che qui e' preteso, e' che l'operazione sia RIFIUTATA e che lo stato
    # non si muova: e' quello che uccide il mutante.

    def test_riga162_chiudi_proporzionale_non_chiude_una_garanzia_da_zero(self):
        g = self._su_file("in_garanzia", 0)
        out = g.chiudi_proporzionale("Z0", 0)
        self.assertIs(out["ok"], False, "ha CHIUSO una garanzia da zero euro")
        self.assertEqual(g.stato("Z0")["stato"], "in_garanzia",
                         "lo stato e' stato cambiato lo stesso: la pratica e' andata persa")
        self.assertEqual(g.stato("Z0")["host_riceve_cents"], 0)

    def test_riga174_risolvi_non_chiude_una_garanzia_da_zero(self):
        g = self._su_file("contestato", 0)
        out = g.risolvi("Z0", rimborso_ospite_cents=0)
        self.assertIs(out["ok"], False, "ha RISOLTO una contestazione da zero euro")
        self.assertEqual(g.stato("Z0")["stato"], "contestato",
                         "la contestazione e' stata chiusa senza assegnare nulla a nessuno")
        self.assertEqual(g.stato("Z0")["ospite_rimborso_cents"], 0)

    # ── I TRE «NON TROVATA» (righe 125 · 163 · 175) ───────────────────────────────────────
    # Mutante: `False` -> `True`. Un'operazione su una garanzia INESISTENTE torna «riuscita»:
    # il chiamante prosegue convinto che i soldi siano stati sistemati.

    def test_riga125_conferma_su_garanzia_inesistente_non_e_riuscita(self):
        self._sentinella()
        out = self.g.conferma_ospite("mai-esistita")
        self.assertIs(out["ok"], False, "conferma su una garanzia che non esiste: riuscita")
        self.assertEqual(out["motivo"], "non_trovata")
        self._sentinella_intatta("conferma su garanzia inesistente")

    def test_riga163_chiudi_proporzionale_su_inesistente_non_e_riuscita(self):
        self._sentinella()
        out = self.g.chiudi_proporzionale("mai-esistita", 100)
        self.assertIs(out["ok"], False, "divisione su una garanzia che non esiste: riuscita")
        self.assertEqual(out["motivo"], "non_trovata")
        self._sentinella_intatta("divisione su garanzia inesistente")

    def test_riga175_risolvi_su_inesistente_non_e_riuscita(self):
        self._sentinella()
        out = self.g.risolvi("mai-esistita", rimborso_ospite_cents=100)
        self.assertIs(out["ok"], False, "risoluzione su una garanzia che non esiste: riuscita")
        self.assertEqual(out["motivo"], "non_trovata")
        self._sentinella_intatta("risoluzione su garanzia inesistente")

    # ── L'APERTURA DELLA GARANZIA (righe 82 · 83 · 99) ────────────────────────────────────

    def test_riga82_83_apri_rifiuta_id_vuoto_e_non_crea_nulla(self):
        # Mutante: `and` -> `or` nel controllo dell'id, e il `return False` che ne segue.
        # Con `or` un id VUOTO passa: nasce una garanzia che nessuno potra' piu' nominare,
        # e i soldi dell'host restano appesi a una riga irraggiungibile.
        self.assertIs(self.g.apri("", 5000, ora_checkin_ts=1000), False)
        self.assertEqual(self.g.aperte(), [], "ha creato una garanzia con id VUOTO")
        self.assertIsNone(self.g.stato(""))

    def test_riga82_apri_rifiuta_id_di_tipo_sbagliato(self):
        # Stesso punto, input DIVERSO (appendice, regola 9: una correzione non si accetta
        # sul solo caso che l'ha fatta nascere).
        self.assertIs(self.g.apri(12345, 5000, ora_checkin_ts=1000), False)
        self.assertEqual(self.g.aperte(), [], "ha creato una garanzia con id numerico")

    def test_riga99_apri_conserva_l_alloggio(self):
        # Mutante: `alloggio_id or ""` -> `alloggio_id and ""`, che azzera SEMPRE l'alloggio.
        # Senza alloggio, `aperte_per_alloggio` non vede piu' niente: si potrebbe cancellare
        # un alloggio che custodisce ancora i soldi di un ospite (riga orfana).
        self.assertTrue(self.g.apri("PA", 5000, alloggio_id="A1", ora_checkin_ts=1000))
        self.assertEqual(self.g.aperte_per_alloggio("A1"), 1,
                         "l'alloggio e' sparito dalla riga: la garanzia diventa orfana")
        self.assertEqual(self.g.aperte()[0]["alloggio_id"], "A1")

    # ── I TETTI E LE VALIDAZIONI DELLE LISTE (righe 246 · 270 · 288 · 291 · 311) ──────────
    # Mutante: `and` -> `or` nelle catene di validazione. Un valore assurdo smette di essere
    # scartato e diventa il tetto vero: la lista si accorcia in silenzio, e chi la legge
    # (pannello admin, Guardiano) crede di vedere tutto.

    def test_riga246_contestate_scarta_un_limite_assurdo(self):
        for rif in ("C1", "C2"):
            self.g.apri(rif, 5000, ora_checkin_ts=1000)
            self.g.contesta(rif, "non conforme")
        self.assertEqual(len(self.g.contestate(limit=True)), 2,
                         "un limite booleano e' stato preso per buono: controversie NASCOSTE "
                         "al pannello admin")

    def test_riga247_contestate_scarta_un_limite_zero(self):
        # ⚠️ PUNTO CHE IL GENERATORE NON SA ROMPERE — rinuncia «catena»
        # (`mutazione_prodotto.py:441`: salta gli `ast.Compare` con piu' di un operatore).
        # `0 < limit <= 500` e' un confronto A CATENA: nessun mutante l'ha mai toccato, ne'
        # oggi ne' mai. Un punto che lo strumento non esamina non e' un punto sicuro: e' un
        # punto di cui NON SAPPIAMO NIENTE, e la guardia la scrive un essere umano o non la
        # scrive nessuno.
        # Se `0 <` diventasse `0 <=`, lo zero passerebbe come tetto valido: il pannello admin
        # mostrerebbe una lista VUOTA con le controversie aperte, i soldi fermi in garanzia e
        # nessun operatore che le vede. Provata a mano iniettando la modifica il 2026-08-04.
        for rif in ("D1", "D2"):
            self.g.apri(rif, 5000, ora_checkin_ts=1000)
            self.g.contesta(rif, "non conforme")
        self.assertEqual(len(self.g.contestate(limit=0)), 2,
                         "limite zero preso per buono: le controversie spariscono dal "
                         "pannello admin e nessuno decide piu' su quei soldi")

    def test_riga270_aperte_per_alloggio_scarta_un_id_vuoto(self):
        self.g.apri("PB", 5000, ora_checkin_ts=1000)          # alloggio_id vuoto per difetto
        self.assertEqual(self.g.aperte_per_alloggio(""), 0,
                         "un id vuoto conta le garanzie di TUTTI gli alloggi senza nome")

    def test_riga288_aperte_scadute_scarta_un_orario_booleano(self):
        self.g.apri("PC", 5000, ora_checkin_ts=1000, finestra_ore=24)
        self.clock["t"] = 10 ** 9
        self.assertEqual(len(self.g.aperte_scadute(ora_ts=True)), 1,
                         "un orario booleano e' stato usato come data: il Guardiano non vede "
                         "piu' le garanzie in ritardo e nessuno grida")

    def test_riga291_aperte_scadute_scarta_un_limite_zero(self):
        self.g.apri("PD", 5000, ora_checkin_ts=1000, finestra_ore=24)
        self.clock["t"] = 10 ** 9
        self.assertEqual(len(self.g.aperte_scadute(limit=0)), 1,
                         "limite zero preso per buono: elenco VUOTO e allarme spento")

    def test_riga311_aperte_scarta_un_limite_zero(self):
        self.g.apri("PE", 5000, ora_checkin_ts=1000)
        self.assertEqual(len(self.g.aperte(limit=0)), 1,
                         "limite zero preso per buono: il Guardiano non vede piu' nulla")

    # ── L'ALLARME QUASI SPENTO (2026-08-05, difetto VIVO, «autorizzato» dal fondatore) ────
    #
    # In Python `True` E' un intero e vale 1. `contestate()` lo sa e lo scarta (riga 246:
    # `not isinstance(limit, bool)`); `aperte()` e `aperte_scadute()` NO, quindi
    # `0 < True <= 2000` e' vero, `lim` resta `True`, e SQLite esegue `LIMIT 1`.
    # Sono i due metodi con cui `fase186_guardiano` si accorge degli escrow bloccati: un
    # elenco troncato a UNA riga non e' un allarme rotto, e' un allarme che grida piano --
    # peggio, perche' continua a sembrare acceso.
    # ⚠️ Le due guardie qui sotto pretendono DUE righe: con una sola l'errore sarebbe
    # invisibile (1 troncato a 1 fa sempre 1), ed e' il motivo per cui le guardie gemelle
    # sul limite zero, che aprono un escrow solo, non lo vedevano.

    def test_riga311_aperte_scarta_un_limite_BOOLEANO(self):
        self.g.apri("PF1", 5000, ora_checkin_ts=1000)
        self.g.apri("PF2", 6000, ora_checkin_ts=1000)
        self.assertEqual(len(self.g.aperte(limit=True)), 2,
                         "`limit=True` e' stato preso per il numero 1: il Guardiano vede UN "
                         "escrow aperto su due e crede che gli altri non esistano. L'allarme "
                         "non tace -- grida piano, che e' peggio")

    def test_riga291_aperte_scadute_scarta_un_limite_BOOLEANO(self):
        self.g.apri("PG1", 5000, ora_checkin_ts=1000, finestra_ore=24)
        self.g.apri("PG2", 6000, ora_checkin_ts=1000, finestra_ore=24)
        self.clock["t"] = 10 ** 9
        self.assertEqual(len(self.g.aperte_scadute(limit=True)), 2,
                         "`limit=True` preso per il numero 1: degli escrow IN RITARDO (uno "
                         "stato impossibile: il giro orario avrebbe gia' dovuto pagarli) il "
                         "Guardiano ne vede uno solo, e gli altri restano bloccati in "
                         "silenzio con dentro i soldi di un ospite")

    # ── IL MODO :memory: (riga 348) ───────────────────────────────────────────────────────

    def test_riga348_memory_usabile_da_un_altro_filo(self):
        # Mutante: `check_same_thread=False` -> `True`. La connessione condivisa smette di
        # funzionare fuori dal filo che l'ha creata: il server, che lavora a fili, esplode
        # con ProgrammingError sul percorso dei soldi.
        import threading
        g = crea_escrow_garanzia(":memory:")
        g.inizializza_schema()
        esito = {}

        def _lavora():
            try:
                esito["ok"] = g.apri("T1", 5000, ora_checkin_ts=1000)
            except Exception as e:                      # noqa: BLE001 - serve il tipo esatto
                esito["errore"] = "%s: %s" % (type(e).__name__, e)

        t = threading.Thread(target=_lavora)
        t.start()
        t.join(30)
        self.assertNotIn("errore", esito,
                         "la garanzia in memoria non si usa da un altro filo: %s"
                         % esito.get("errore"))
        self.assertIs(esito.get("ok"), True)
        self.assertEqual(g.stato("T1")["stato"], "in_garanzia")


class TestSeNonSiMettonoDAccordoSubentriamoNoi(unittest.TestCase):
    """Regola del fondatore, 2026-09-06 («poi c'e' anche la chat host e cliente: se non si
    mettono d'accordo subentriamo noi», «autorizzato se esce finito senza tornare piu' indietro»).
    Alla scadenza delle 24 ore, se dopo il check-in hanno scritto ENTRAMBI nella chat e l'ospite
    non ha premuto «tutto ok», i soldi NON vanno all'host da soli: si apre la controversia
    (motivo `disaccordo_in_chat`), il payout resta trattenuto e decide l'arbitro. Il silenzio
    resta silenzio: chat vuota, o un solo mittente, o messaggi solo PRIMA del check-in -> il
    rilascio automatico va come sempre. VISTA ROSSA prima della modifica a fase83."""

    CHECKIN = 1_800_000_000

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=SEG, db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_viral=f"{d}/v.db", db_messaggi=f"{d}/m.db",
            db_domanda=f"{d}/dom.db", db_garanzia=f"{d}/g.db", db_payout=f"{d}/y.db",
            file_referral=f"{d}/ref.json", commissione_bps=1500))
        self.g = self.sis.garanzia
        self.msg = self.sis.messaggistica
        self.assertTrue(self.g.apri("R1", 17000, alloggio_id="casa", ora_checkin_ts=self.CHECKIN))
        self.assertTrue(self.sis.payout.registra_maturato("R1", "demo", 17000, "EUR"))
        self.dopo = self.CHECKIN + 24 * 3600 + 60          # la finestra e' scaduta

    def _scrive(self, chi, quando, testo="ciao"):
        self.msg._now = lambda: quando
        self.assertTrue(self.msg.invia("R1", "demo", "ospite", chi, testo))

    def _subentro(self):
        import fase83_server as S
        return S._subentro_per_disaccordo(self.sis, ora_ts=self.dopo)

    def test_ENTRAMBI_SCRIVONO_DOPO_IL_CHECKIN_E_NESSUN_OK_niente_rilascio_si_apre_la_controversia(self):
        self._scrive("ospite", self.CHECKIN + 3600, "la doccia non funziona")
        self._scrive("demo", self.CHECKIN + 7200, "non e' vero")
        self.assertEqual(["R1"], self._subentro())
        st = self.g.stato("R1")
        self.assertEqual("contestato", st["stato"])
        self.assertEqual("disaccordo_in_chat", st.get("motivo"))
        self.assertEqual("trattenuto", self.sis.payout.stato_di("R1"))
        # e il rilascio automatico, che gira subito dopo, NON paga l'host
        self.assertEqual([], self.g.auto_rilascia(ora_ts=self.dopo, dettagli=True))
        self.assertEqual("contestato", self.g.stato("R1")["stato"])

    def test_UN_MESSAGGIO_NEL_SECONDO_ESATTO_DELL_ARRIVO_conta_uno_prima_no(self):
        for prima, atteso in ((1, []), (0, ["R1"])):
            self._scrive("ospite", self.CHECKIN - prima, "la porta non si apre")
            self._scrive("demo", self.CHECKIN - prima, "arrivo")
            self.assertEqual(atteso, self._subentro(), "%d secondi prima dell'arrivo" % prima)

    def test_SOLO_L_OSPITE_SCRIVE_il_rilascio_automatico_va_come_sempre(self):
        self._scrive("ospite", self.CHECKIN + 3600, "che ore fa colazione?")
        self.assertEqual([], self._subentro())
        self.assertEqual(1, len(self.g.auto_rilascia(ora_ts=self.dopo, dettagli=True)))
        self.assertEqual("rilasciato", self.g.stato("R1")["stato"])

    def test_SCRIVONO_SOLO_PRIMA_DEL_CHECKIN_il_rilascio_automatico_va_come_sempre(self):
        self._scrive("ospite", self.CHECKIN - 7200, "a che ora posso arrivare?")
        self._scrive("demo", self.CHECKIN - 3600, "dalle 15")
        self.assertEqual([], self._subentro())
        self.assertEqual(1, len(self.g.auto_rilascia(ora_ts=self.dopo, dettagli=True)))

    def test_SE_L_OSPITE_HA_PREMUTO_OK_la_chat_non_conta_piu(self):
        self._scrive("ospite", self.CHECKIN + 3600, "manca un asciugamano")
        self._scrive("demo", self.CHECKIN + 7200, "te lo porto")
        self.assertIs(self.g.conferma_ospite("R1")["ok"], True)
        self.assertEqual([], self._subentro())
        self.assertEqual("rilasciato", self.g.stato("R1")["stato"])

    def test_PRIMA_DELLA_SCADENZA_non_si_subentra_stanno_ancora_parlando(self):
        self._scrive("ospite", self.CHECKIN + 3600, "la doccia non funziona")
        self._scrive("demo", self.CHECKIN + 7200, "arrivo")
        import fase83_server as S
        self.assertEqual([], S._subentro_per_disaccordo(self.sis, ora_ts=self.CHECKIN + 10_000))
        self.assertEqual("in_garanzia", self.g.stato("R1")["stato"])

    def test_SE_IL_BONIFICO_NON_SI_FERMA_LO_DICE_UN_ERROR(self):
        """CodeGraphContext (11/11): il subentro non guardava il ritorno del fermo del bonifico
        (`aggiorna_stato` su un errore del database torna False senza sollevare) e scriveva solo
        un WARNING: garanzia contestata da noi, bonifico forse pagabile, e il Guardiano (che legge
        gli ERROR) non lo sapeva. E' la Busta A3 del 28/10, riparata allora nel pulsante
        dell'ospite e rimasta qui."""
        self._scrive("ospite", self.CHECKIN + 3600, "la doccia non funziona")
        self._scrive("demo", self.CHECKIN + 7200, "non e' vero")
        self.sis.payout.aggiorna_stato = lambda *a, **k: False
        with self.assertLogs("core_auto.server", level="ERROR") as log:
            self.assertEqual(["R1"], self._subentro())
        righe = [r.getMessage() for r in log.records if r.levelname == "ERROR"]
        self.assertTrue(any("bonifico_non_fermato" in m and "R1" in m for m in righe), log.output)

    def test_A_BONIFICO_FERMATO_L_ALLARME_TACE(self):
        """Regola ferrea 10: lo stesso allarme TACE quando il fermo riesce."""
        import fase83_server as S
        self._scrive("ospite", self.CHECKIN + 3600, "la doccia non funziona")
        self._scrive("demo", self.CHECKIN + 7200, "non e' vero")
        with mock.patch.object(S.logger, "error") as errore:
            self.assertEqual(["R1"], self._subentro())
        self.assertEqual("trattenuto", self.sis.payout.stato_di("R1"))
        self.assertFalse([c for c in errore.call_args_list if "bonifico_non_fermato" in str(c)],
                         errore.call_args_list)

    def test_SENZA_CHAT_NEL_SISTEMA_non_solleva_e_non_blocca(self):
        import fase83_server as S
        self.sis.messaggistica = None
        self.assertEqual([], S._subentro_per_disaccordo(self.sis, ora_ts=self.dopo))
        self.assertEqual(1, len(self.g.auto_rilascia(ora_ts=self.dopo, dettagli=True)))

    # -- la chat che NON SI LEGGE (variante della voce 345, 26/12) -------------------------------
    # `thread` su un errore del database risponde [] come se nessuno avesse scritto, e il rilascio
    # gira subito dopo: basta UNA lettura fallita e l'host e' pagato mentre stanno litigando.
    # «Non lo so» non e' «nessuno ha scritto»: quel giro non si rilascia, si riprova al prossimo.
    GUASTI = (("la chat si apre ma non si legge", lambda: sqlite3.connect(":memory:")),
              ("la chat non si apre", None))

    def _giro(self, router, ora):
        """I due passi del giro orario, nell'ordine vero; ritorna i bonifici che partirebbero."""
        import fase83_server as S
        partiti = []
        with mock.patch.object(router, "_trasferisci_all_host",
                               side_effect=lambda rif, cents, **_k: partiti.append((rif, cents))):
            S._subentro_per_disaccordo(self.sis, ora_ts=ora)
            router._sblocca_garanzie_scadute(ora_ts=ora)
        return partiti

    @staticmethod
    def _non_si_apre():
        raise sqlite3.OperationalError("unable to open database file")

    def test_CHAT_ILLEGGIBILE_MENTRE_LITIGANO_i_soldi_NON_vanno_all_host(self):
        for nome, guasto in self.GUASTI:
            with self.subTest(nome):
                self.setUp()
                router = crea_router(self.sis)
                self._scrive("ospite", self.CHECKIN + 3600, "la doccia non funziona")
                self._scrive("demo", self.CHECKIN + 7200, "non e' vero")
                buona = self.msg._cf
                self.msg._cf = guasto or self._non_si_apre
                with self.assertLogs("core_auto.server", level="ERROR") as log:
                    logging.getLogger("core_auto.server").error("riga di prova")
                    partiti = self._giro(router, self.dopo)
                self.assertEqual([], partiti, "chat illeggibile: l'host e' stato pagato")
                self.assertEqual("in_garanzia", self.g.stato("R1")["stato"])
                self.assertTrue(any("R1" in r.getMessage() for r in log.records),
                                "nessun ERROR dice quale garanzia aspetta: %s" % log.output)
                # la chat torna leggibile: al giro dopo decide l'arbitro, non il silenzio
                self.msg._cf = buona
                self.assertEqual([], self._giro(router, self.dopo + 3600))
                self.assertEqual("contestato", self.g.stato("R1")["stato"])

    def test_CHAT_ILLEGGIBILE_MA_NESSUNO_LITIGA_l_host_e_pagato_al_giro_dopo(self):
        """Il verso opposto: la lettura fallita fa aspettare un giro, non toglie i soldi all'host."""
        for nome, guasto in self.GUASTI:
            with self.subTest(nome):
                self.setUp()
                router = crea_router(self.sis)
                buona = self.msg._cf
                self.msg._cf = guasto or self._non_si_apre
                self.assertEqual([], self._giro(router, self.dopo))
                self.msg._cf = buona
                self.assertEqual([("R1", 17000)], self._giro(router, self.dopo + 3600))
                self.assertEqual("rilasciato", self.g.stato("R1")["stato"])

    def test_A_CHAT_SANA_E_SILENZIOSA_l_host_e_pagato_subito(self):
        """Controllo della prova: a macchina sana il giro paga, quindi un [] sopra vuol dire
        «fermato», non «il giro non paga mai»."""
        self.assertEqual([("R1", 17000)], self._giro(crea_router(self.sis), self.dopo))
        self.assertEqual("rilasciato", self.g.stato("R1")["stato"])

    def test_IL_TICK_DELLA_GARANZIA_CHIAMA_IL_SUBENTRO_PRIMA_DEL_RILASCIO(self):
        import ast
        import io
        import os
        with io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fase83_server.py"),
                     encoding="utf-8") as f:
            albero = ast.parse(f.read())
        tick = [n for n in ast.walk(albero)
                if isinstance(n, ast.FunctionDef) and n.name == "_tick_garanzia"]
        self.assertEqual(1, len(tick), "il tick della garanzia non si trova piu'")
        nomi = []
        for n in ast.walk(tick[0]):
            if isinstance(n, ast.Call):
                fn = n.func
                nomi.append((n.lineno, fn.id if isinstance(fn, ast.Name) else
                             fn.attr if isinstance(fn, ast.Attribute) else ""))
        righe = {nome: riga for riga, nome in sorted(nomi, reverse=True)}
        self.assertIn("_subentro_per_disaccordo", righe,
                      "il tick non chiama il subentro: i soldi vanno all'host anche se in chat "
                      "stanno litigando")
        # voce 177 (26/10): il rilascio sta in `_sblocca_garanzie_scadute` del router, che il tick
        # chiama (cosi' le prove chiamano il giro vero e il rilascio sta sotto `_BONIFICI_LOCK`)
        self.assertLess(righe["_subentro_per_disaccordo"], righe["_sblocca_garanzie_scadute"],
                        "il subentro deve venire PRIMA del rilascio automatico, o arriva a soldi partiti")
        metodo = [n for n in ast.walk(albero)
                  if isinstance(n, ast.FunctionDef) and n.name == "_sblocca_garanzie_scadute"]
        self.assertEqual(1, len(metodo), "il giro della garanzia del router non si trova piu'")
        self.assertIn("auto_rilascia", [n.func.attr for n in ast.walk(metodo[0])
                                        if isinstance(n, ast.Call)
                                        and isinstance(n.func, ast.Attribute)])


if __name__ == "__main__":
    unittest.main()
