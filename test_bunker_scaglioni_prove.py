"""SALA CONTROLLO SUPER-ADMIN: scaglioni · prove legali · tariffa tecnica · dossier
(2026-07-21, dall'audit "il super-admin è cieco").

Cosa mancava prima:
  - nessuna vista degli SCAGLIONI: per sapere a che tariffa stava un host bisognava
    leggere il database a mano; e la rampa era calcolata in DUE punti con parametri
    diversi (motore vs vetrina) -> potevano divergere in silenzio;
  - le PROVE legali (IP, ora, firma HMAC) si vedevano dal pannello operativo con la SOLA
    chiave admin, e nessuno verificava mai che fossero ancora integre;
  - la TARIFFA TECNICA persa sui rimborsi (Stripe non la restituisce) non compariva da
    nessuna parte: perdita reale invisibile al commercialista;
  - nessun export unico con valore probatorio.

Guardie di questo compartimento:
  - FONTE UNICA: il bps mostrato dal Bunker == quello che il motore ADDEBITA (a ogni età).
  - SCAGLIONI: etichetta, giorni al prossimo scatto e DATA del cambio corretti agli estremi.
  - PERMESSI: tutte e 4 le rotte 403 senza sessione Bunker (la sola chiave admin non basta).
  - PROVE: IP, ora UTC, versione, firma HMAC e flag `integra`; manomissione -> smascherata.
  - FIELD CIECO: /api/admin/verifiche/dettaglio non espone piu' IP ne' impronta.
  - COSTI: la tariffa tecnica di una prenotazione rimborsata finisce nelle PERDITE.
  - DOSSIER: CSV e JSON completi e CERTIFICATI (riga finale con l'impronta).
"""
import dataclasses
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import tempfile
import time
import types
import unittest

import fase85_pagamenti_stripe as _stripe
from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router
from fase87_stripe_webhook import firma_di_test
from fase98_policy_commissione import (LANCIO_BPS_AVVIO, LANCIO_BPS_FASE1, LANCIO_BPS_REGIME,
                                       LANCIO_GIORNI_GRATIS, LANCIO_POSTI_ZERO, REGIONI,
                                       stato_scaglione)
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256

PW = "SuperPw@1"
AK = {"X-Admin-Key": "ak", "X-Forwarded-For": "203.0.113.9", "User-Agent": "Firefox"}
PSP = 300
PREZZO = 20000
LOMBARDO, LAZIALE = "IT012034B4ABC1DEFG", "IT058091C2X5V0ABCD"


def _fake_fetch(url, body, headers):
    if not body and "/checkout/sessions/" in url:     # rilettura dello stato (casella 10)
        return {"id": url.rsplit("/", 1)[-1], "payment_status": "paid"}
    import secrets
    return {"url": "https://x/" + secrets.token_hex(4), "id": "cs_" + secrets.token_hex(4)}


class BaseSala(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = _stripe.ProviderStripe._fetch_reale
        _stripe.ProviderStripe._fetch_reale = staticmethod(_fake_fetch)

    @classmethod
    def tearDownClass(cls):
        _stripe.ProviderStripe._fetch_reale = cls._orig

    def setUp(self):
        self.dir = d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        os.environ["UPLOAD_DIR"] = f"{d}/uploads"
        self.db_reg, self.db_acc = f"{d}/r.db", f"{d}/a.db"
        self.sis = crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=self.db_reg,
            db_accettazioni=self.db_acc, db_pendenti=f"{d}/p.db", db_messaggi=f"{d}/m.db",
            db_garanzia=f"{d}/g.db", db_finanza=f"{d}/f.db", db_recensioni=f"{d}/rec.db",
            commissione_bps=1000, psp_bps=PSP, promo_lancio_attiva=True, bunker_password=PW,
            stripe_secret_key="sk", stripe_webhook_secret="whsec_x",
            stripe_success_url="https://x/ok", stripe_cancel_url="https://x/no"))
        self.r = crea_router(self.sis, host_key="hk", admin_key="ak",
                             base_url="https://bookinvip.com")
        self.assertTrue(self.sis.registro_host.apri_regione("Lombardia"))   # quella di LOMBARDO

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {},
                               json.dumps(b) if b is not None else None, h or AK)

    def bunker(self):
        s, o = self.g("POST", "/api/bunker/login", {"codice": PW})
        self.assertEqual(s, 200, o)
        d = dict(AK)
        d["X-Bunker-Session"] = o["sessione"]
        return d

    def host(self, email="h@sala.local", slug="casa", cin=LOMBARDO):
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": email, "password": "password1", "accetta_termini": True,
                       "accetta_clausole": True, "accetta_privacy": True,
                       "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        tk = {"X-Host-Token": c["token"]}
        oggi = datetime.date.today()
        self.g("POST", "/api/host/pubblica",
               {"slug": slug, "titolo": "Casa", "citta": "Roma",
                "paese": "IT", "cin": cin,
                "prezzo_notte_cents": PREZZO, "capacita": 4}, tk)
        self.g("POST", "/api/host/disponibilita_range",
               {"alloggio_id": slug, "da": oggi.isoformat(),
                "a": (oggi + datetime.timedelta(days=20)).isoformat(),
                "unita_totali": 5, "prezzo_netto_cents": PREZZO}, tk)
        return c["host_id"], tk

    def invecchia(self, hid, giorni):
        """Come se iscrizione e prima casa online fossero di `giorni` fa (il posto resta)."""
        quando = int(time.time()) - giorni * 86400 - 60
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("UPDATE host SET creato_ts=? WHERE host_id=?", (quando, hid))
            self.assertEqual(1, con.execute("UPDATE lancio_host SET inizio_ts=? WHERE host_id=?",
                                            (quando, hid)).rowcount, "nessuna casa online")
            con.commit()
        finally:
            con.close()

    def prenota_e_paga(self, slug="casa", giorni_avanti=3):
        oggi = datetime.date.today()
        s, q = self.g("POST", "/api/concierge/quote",
                      {"alloggio_id": slug,
                       "check_in": (oggi + datetime.timedelta(days=giorni_avanti)).isoformat(),
                       "check_out": (oggi + datetime.timedelta(days=giorni_avanti + 1)).isoformat(),
                       "party": 2})
        self.assertEqual(s, 200, q)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "osp@sala.local"})
        self.assertEqual(s, 201, b)
        pl = json.dumps({"type": "checkout.session.completed",
                         "data": {"object": {"id": "cs_" + b["riferimento"], "metadata": {"riferimento": b["riferimento"]}}}})
        self.r.gestisci("POST", "/api/payments/webhook", {}, pl,
                        {"Stripe-Signature": firma_di_test(pl, "whsec_x", int(time.time()))})
        return b["riferimento"], b["voucher_token"], q


class TestPermessi(BaseSala):
    def test_tutte_le_rotte_403_senza_bunker(self):
        """La sola chiave admin NON basta: sono dati legali e fiscali."""
        for rotta in ("scaglioni_host", "prove_legali", "costi_tecnici", "export_legale",
                      "regione_lancio"):
            s, o = self.g("GET", "/api/bunker/" + rotta)
            self.assertEqual(s, 403, "%s accessibile senza Bunker: %s" % (rotta, o))
            self.assertEqual(o.get("errore"), "bunker_richiesto")
        # e aprire una regione sposta soldi: senza Bunker non cambia niente
        s, o = self.g("POST", "/api/bunker/regione_lancio", {"regione": "Lazio"})
        self.assertEqual((s, o.get("errore")), (403, "bunker_richiesto"))
        self.assertEqual("Lombardia", self.sis.registro_host.regione_aperta()["regione"])

    def test_field_non_vede_piu_ip_ne_impronta(self):
        """Il pannello operativo mostra lo STATO della prova, mai i dati legali/personali."""
        hid, _tk = self.host()
        s, d = self.g("GET", "/api/admin/verifiche/dettaglio", None, AK, {"host_id": hid})
        self.assertEqual(s, 200, d)
        for p in d["contratto_prove"]:
            self.assertNotIn("ip", p, "il Field espone ancora l'IP senza secondo fattore")
            self.assertNotIn("doc_sha256", p, "il Field espone ancora l'impronta")
            self.assertNotIn("firma", p)
            self.assertIn("integra", p)          # lo stato sì: serve a lavorare


class TestScaglioni(BaseSala):
    def test_scaglioni_agli_estremi_con_date(self):
        """Chi ha il posto nella regione aperta: zero fino al bordo, poi la rampa di tutti."""
        hid, _tk = self.host()
        self._agli_estremi(hid, "promo", 0, "Lombardia", 1)

    def test_scaglioni_agli_estremi_senza_il_posto(self):
        """Chi e' fuori dalla regione aperta: tariffa d'avvio, stessi bordi e stesse date."""
        hid, _tk = self.host(cin=LAZIALE)
        self._agli_estremi(hid, "avvio", LANCIO_BPS_AVVIO, "Lazio", 0)

    def _agli_estremi(self, hid, primo, bps_primo, regione, posto):
        bk = self.bunker()
        attesi = [(0, primo, bps_primo, LANCIO_GIORNI_GRATIS), (89, primo, bps_primo, 1),
                  (90, "fase1", LANCIO_BPS_FASE1, 275), (364, "fase1", LANCIO_BPS_FASE1, 1),
                  (365, "regime", LANCIO_BPS_REGIME, None), (900, "regime", LANCIO_BPS_REGIME, None)]
        for giorni, scaglione, bps, al_prossimo in attesi:
            self.invecchia(hid, giorni)
            s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk)
            self.assertEqual(s, 200, d)
            v = d["host"][0]
            self.assertEqual(v["scaglione"], scaglione, "a %d giorni" % giorni)
            self.assertEqual(v["bps"], bps, "a %d giorni" % giorni)
            self.assertEqual((v["regione"], v["posto"]), (regione, posto))
            self.assertEqual(v["prima_casa_online_il"], datetime.datetime.utcfromtimestamp(
                self.sis.registro_host.lancio_di(hid)["inizio_ts"]).date().isoformat())
            self.assertEqual(v["giorni_al_prossimo"], al_prossimo, "a %d giorni" % giorni)
            if al_prossimo is None:
                self.assertEqual(v["prossimo_scatto_il"], "")
            else:
                # ⏰ ANTI-INSTABILITA' NOTTURNA (chiuso 2026-07-29): il server calcola la data
                # col SUO date.today(); se il test la ricalcola dopo la mezzanotte locale i due
                # valori differiscono di un giorno senza che nulla sia rotto. Finestra di 1 giorno.
                base = datetime.date.today()
                ammessi = {(base + datetime.timedelta(days=al_prossimo)).isoformat(),
                           (base + datetime.timedelta(days=al_prossimo - 1)).isoformat()}
                self.assertIn(v["prossimo_scatto_il"], ammessi,
                              "data scatto a %d gg fuori finestra: %r"
                              % (giorni, v.get("prossimo_scatto_il")))
            self.assertEqual(v["bps_diretto"], 500)      # il diretto non lo tocca la rampa

    def test_il_bunker_mostra_ESATTAMENTE_cio_che_il_motore_addebita(self):
        """La prova che conta: il numero della sala controllo == quello del preventivo, per chi
        ha il posto a zero e per chi non ce l'ha."""
        bk = self.bunker()
        for slug, cin in (("casa", LOMBARDO), ("casa-lazio", LAZIALE)):
            hid, _tk = self.host(slug + "@sala.local", slug, cin)
            for giorni in (0, 45, 90, 200, 365, 800):
                self.invecchia(hid, giorni)
                s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk, {"q": hid})
                mostrato = d["host"][0]["bps"]
                oggi = datetime.date.today()
                s, q = self.g("POST", "/api/concierge/quote",
                              {"alloggio_id": slug,
                               "check_in": (oggi + datetime.timedelta(days=2)).isoformat(),
                               "check_out": (oggi + datetime.timedelta(days=3)).isoformat(),
                               "party": 2})
                addebitato = q["commissione_cents"] * 10000 // PREZZO
                self.assertEqual(mostrato, addebitato,
                                 "%s a %d giorni: il Bunker mostra %d bps ma il motore ne "
                                 "addebita %d" % (slug, giorni, mostrato, addebitato))

    def test_filtri_e_conteggi(self):
        h1, _ = self.host("a@sala.local", "casa1")
        h2, _ = self.host("b@sala.local", "casa2")
        h3, _ = self.host("c@sala.local", "casa3", LAZIALE)
        self.invecchia(h1, 0)             # promo
        self.invecchia(h2, 500)           # regime
        self.invecchia(h3, 0)             # avvio: fuori dalla regione aperta
        bk = self.bunker()
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk)
        self.assertEqual(d["conteggi"], {"promo": 1, "avvio": 1, "fase1": 0, "regime": 1,
                                         "ignoti": 0})
        for scaglione, atteso in (("promo", h1), ("avvio", h3), ("regime", h2)):
            s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk,
                          {"scaglione": scaglione})
            self.assertEqual([x["host_id"] for x in d["host"]], [atteso], scaglione)
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk, {"q": "b@sala"})
        self.assertEqual([x["host_id"] for x in d["host"]], [h2])

    def test_chi_non_ha_ancora_una_casa_online_non_ha_scadenze(self):
        """I giorni non sono partiti: una data di scatto sarebbe inventata."""
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "senza@sala.local", "password": "password1",
                       "accetta_termini": True, "accetta_clausole": True,
                       "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, self.bunker())
        v = d["host"][0]
        self.assertEqual((v["scaglione"], v["posto"], v["regione"]), ("avvio", 0, ""))
        self.assertEqual((v["prima_casa_online_il"], v["prossimo_scatto_il"]), ("", ""))
        self.assertIsNone(v["giorni_al_prossimo"])
        self.assertTrue(v["registrato_il"])

    def test_indicatore_riaccettazione(self):
        """Chi non e' in regola con la versione CORRENTE del contratto deve risultare
        'da ri-accettare' nella sala controllo: prima era invisibile a chiunque."""
        hid, _tk = self.host()
        bk = self.bunker()
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk)
        self.assertEqual(d["da_riaccettare"], 0, "host appena registrato: gia' in regola")
        self.assertFalse(d["host"][0]["deve_riaccettare"])
        self.assertEqual(d["versione_contratto_corrente"], CONTRATTO_HOST_VERSIONE)
        # simulo un contratto aggiornato: le prove restano su una versione vecchia
        con = sqlite3.connect(self.db_acc)
        try:
            con.execute("UPDATE accettazioni SET versione='2020-01-01' WHERE host_id=?", (hid,))
            con.commit()
        finally:
            con.close()
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk)
        self.assertEqual(d["da_riaccettare"], 1, "l'host indietro non viene segnalato")
        self.assertTrue(d["host"][0]["deve_riaccettare"])
        self.assertIn("versione del contratto", d["nota_riaccettazione"])

    def test_host_senza_data_non_regala_lo_zero(self):
        """FINTO VERDE CHIUSO (2026-07-21). Questo test provava a mettere `creato_ts`
        a NULL nel database e, siccome la colonna e' NOT NULL, si SALTAVA da solo: non
        ha mai verificato niente. L'invariante vero pero' esiste ed e' importante —
        *una data mancante o assurda non deve mai regalare la commissione 0%* — e si
        prova direttamente sulla funzione che decide, senza violare il database."""
        from fase98_policy_commissione import LANCIO_BPS_REGIME, stato_scaglione
        for anzianita in (None, "", "abc", -5, -99999, [], {}, float("nan")):
            s = stato_scaglione(anzianita)
            self.assertEqual(
                s["scaglione"], "regime",
                "con anzianita' %r la macchina non applica il regime: rischia di "
                "regalare lo 0%%" % (anzianita,))
            self.assertEqual(s["bps"], LANCIO_BPS_REGIME,
                             "con anzianita' %r la commissione non e' quella di "
                             "regime" % (anzianita,))
            self.assertGreater(s["bps"], 0,
                               "commissione ZERO con anzianita' %r: soldi regalati"
                               % (anzianita,))

    def test_prove_complete_e_integre(self):
        hid, _tk = self.host()
        s, d = self.g("GET", "/api/bunker/prove_legali", None, self.bunker())
        self.assertEqual(s, 200, d)
        self.assertEqual(d["totale"], 2)                  # contratto + privacy
        self.assertTrue(d["integrita_ok"])
        self.assertEqual(d["manomesse"], 0)
        c = [p for p in d["prove"] if p["documento"] == "contratto_host"][0]
        self.assertEqual(c["ip"], "203.0.113.9")
        self.assertEqual(c["versione"], CONTRATTO_HOST_VERSIONE)
        self.assertEqual(c["doc_sha256"], doc_sha256())
        self.assertTrue(c["accettato_utc"].endswith("UTC"))
        self.assertTrue(c["clausole_vessatorie"])
        self.assertEqual(len(c["firma_hmac_sha256"]), 64)   # HMAC-SHA256 esadecimale
        self.assertTrue(c["integra"])
        self.assertTrue(any(p["documento"] == "privacy_gdpr" for p in d["prove"]))

    def test_manomissione_smascherata(self):
        hid, _tk = self.host()
        con = sqlite3.connect(self.db_acc)
        try:
            con.execute("UPDATE accettazioni SET ip='1.2.3.4' WHERE host_id=?", (hid,))
            con.commit()
        finally:
            con.close()
        s, d = self.g("GET", "/api/bunker/prove_legali", None, self.bunker())
        self.assertFalse(d["integrita_ok"])
        self.assertEqual(d["manomesse"], 2)
        self.assertTrue(all(not p["integra"] for p in d["prove"]))

    def test_filtro_per_host(self):
        h1, _ = self.host("x@sala.local", "casa1")
        self.host("y@sala.local", "casa2")
        s, d = self.g("GET", "/api/bunker/prove_legali", None, self.bunker(), {"host_id": h1})
        self.assertEqual(d["totale"], 2)
        self.assertTrue(all(p["host_id"] == h1 for p in d["prove"]))


class TestCostiTecnici(BaseSala):
    def test_incassata_vs_persa_su_rimborso(self):
        self.host()
        self.prenota_e_paga(giorni_avanti=3)                       # resta pagata
        _rif2, vt2, _q = self.prenota_e_paga(giorni_avanti=8)      # poi cancellata
        s, c = self.g("POST", "/api/concierge/cancella", {"voucher_token": vt2})
        self.assertEqual(s, 200, c)
        s, d = self.g("GET", "/api/bunker/costi_tecnici", None, self.bunker())
        self.assertEqual(s, 200, d)
        tecnica = PREZZO * PSP // 10000
        self.assertEqual(d["incassate"]["conteggio"], 1)
        self.assertEqual(d["incassate"]["cents"], tecnica)
        self.assertEqual(d["perdite"]["conteggio"], 1, "il rimborso non è finito nelle perdite")
        self.assertEqual(d["perdite"]["cents"], tecnica)
        self.assertEqual(d["coperto_cents"], 0)                    # una copre, una perde
        self.assertEqual(d["tariffa_tecnica_bps"], PSP)
        self.assertIn("EUR", d["per_valuta"])

    def test_etichetta_fiscale_esplicita(self):
        """Il commercialista deve leggere la voce e sapere cosa farne, senza interpretare.

        ⛔ QUESTA PROVA PRETENDEVA L'ETICHETTA SBAGLIATA, E VA DETTO. Fino al 2026-08-17
        chiedeva che `perdite` si chiamasse «COSTO TECNICO IRRECUPERABILE ... deducibile».
        Ma `perdite` somma la NOSTRA tariffa tecnica: e' un **ricavo che non abbiamo
        incassato**, non un costo che abbiamo sostenuto. La prova difendeva il difetto — ed
        e' per questo che il difetto ha attraversato quattromila test senza che nessuno
        gridasse. Misurato sul primo pagamento vero: il prospetto dichiarava **30**, il
        gestore aveva trattenuto **27**; su 200 EUR sarebbero 10,25 contro ~3,25.

        Adesso pretende DI PIU', non di meno: che le due voci siano separate, che quella
        della nostra tariffa **non** si spacci per un costo, e che esista la casella di chi
        non lo sa — perche' «non lo so» non e' zero.
        """
        self.host()
        s, d = self.g("GET", "/api/bunker/costi_tecnici", None, self.bunker())
        self.assertEqual(s, 200, d)
        # (1) la NOSTRA tariffa non incassata: ricavo mancato, MAI un costo del gestore
        perdite = d["perdite"]["voce_fiscale"]
        self.assertIn("MANCATO", perdite.upper())
        self.assertNotIn("stripe", perdite.lower(),
                         "la voce che somma la NOSTRA tariffa attribuisce a Stripe un numero "
                         "che Stripe non ha mai visto: %r" % perdite)
        self.assertNotIn("deducibile", perdite.lower(),
                         "un ricavo mancato portato in deduzione gonfia la voce fiscale")
        # (2) il costo VERO del gestore: quello si', ed e' deducibile
        irr = d["costo_stripe_irrecuperabile"]["voce_fiscale"]
        self.assertIn("COSTO TECNICO IRRECUPERABILE", irr)
        self.assertIn("deducibile", irr)
        # (3) e la casella di cio' che non si sa, che non vale zero
        self.assertIn("NON DETERMINATO", d["costo_stripe_sconosciuto"]["voce_fiscale"])
        # la nota e la classificazione devono portarsele dietro tutte e tre
        self.assertIn("COSTO TECNICO IRRECUPERABILE", d["nota"])
        self.assertIn("RICAVO TECNICO MANCATO", d["nota"])
        for chiave in ("perdite", "costo_stripe_irrecuperabile", "costo_stripe_sconosciuto"):
            self.assertIn(chiave, d["classificazione_fiscale"])
        self.assertIn("coperto", d["incassate"]["voce_fiscale"].lower())

    def test_senza_pagamenti_tutto_zero(self):
        self.host()
        s, d = self.g("GET", "/api/bunker/costi_tecnici", None, self.bunker())
        self.assertEqual(d["incassate"]["cents"], 0)
        self.assertEqual(d["perdite"]["cents"], 0)


class TestDossierLegale(BaseSala):
    def test_csv_completo_e_certificato(self):
        hid, _tk = self.host()
        self.invecchia(hid, 0)
        self.prenota_e_paga()
        s, d = self.g("GET", "/api/bunker/export_legale", None, self.bunker(),
                      {"formato": "csv"})
        self.assertEqual(s, 200, d)
        csv = d["contenuto"]
        self.assertTrue(d["certificato"])
        self.assertIn("# FINE DOSSIER - INTEGRITÀ:", csv)          # non troncato
        for colonna in ("host_id", "contratto_sha256", "contratto_ip",
                        "contratto_firma_hmac_sha256", "clausole_vessatorie",
                        "privacy_versione", "scaglione", "commissione_marketplace_pct"):
            self.assertIn(colonna, csv, "colonna mancante: %s" % colonna)
        self.assertIn("203.0.113.9", csv)                          # IP reale
        self.assertIn(doc_sha256(), csv)                           # impronta del contratto
        self.assertIn("PROSPETTO TARIFFA TECNICA", csv)
        # ⛔ QUATTRO RIGHE, NON PIU' UNA. Fino al 2026-08-17 il dossier aveva una sola voce di
        # perdita — `perdita_tecnica_su_rimborsi` — e ci metteva dentro la NOSTRA tariffa
        # dichiarandola «costo irrecuperabile deducibile». E' un ricavo mancato, non un costo:
        # portarlo in deduzione gonfiava la voce (misurato: su 200 EUR 10,25 contro ~3,25).
        # Adesso il commercialista legge le due cose separate, piu' quella che non si sa.
        for voce in ("tariffa_tecnica_incassata",
                     "tariffa_tecnica_non_incassata",
                     "commissione_gestore_non_restituita",
                     "commissione_gestore_NON_DETERMINATA"):
            self.assertIn(voce, csv, "voce mancante nel prospetto fiscale: %s" % voce)
        self.assertNotIn(
            "perdita_tecnica_su_rimborsi", csv,
            "la vecchia voce e' tornata: rimetteva la nostra tariffa fra i costi deducibili")
        self.assertIn("promo", csv)                                # scaglione dell'host

    def test_DA4_le_altre_monete_hanno_le_loro_righe_nella_loro_unita(self):
        """DA4 (8/11): il commercialista leggeva yen e dollari sommati agli euro e divisi per 100."""
        hid, _tk = self.host()
        self.invecchia(hid, 0)
        vero = self.sis.pagamenti_pendenti.aggrega_costi_tecnici

        def con_altre_monete():
            out = vero()
            out["per_valuta"]["JPY"] = {"incassate_cents": 1700, "perdite_cents": 300, "conteggio": 2}
            out["per_valuta"]["USD"] = {"incassate_cents": 1250, "perdite_cents": 0, "conteggio": 1}
            return out

        self.sis.pagamenti_pendenti.aggrega_costi_tecnici = con_altre_monete
        s, d = self.g("GET", "/api/bunker/export_legale", None, self.bunker(), {"formato": "csv"})
        self.assertEqual(s, 200, d)
        righe = d["contenuto"].splitlines()
        attese = (("tariffa_tecnica_incassata_JPY", "1700,1700"),
                  ("tariffa_tecnica_non_incassata_JPY", "300,300"),
                  ("tariffa_tecnica_incassata_USD", "1250,12.50"))
        for voce, coda in attese:
            with self.subTest(voce):
                riga = [r for r in righe if r.startswith(voce + ",")]
                self.assertEqual(len(riga), 1, "voce assente: %s" % voce)
                self.assertTrue(riga[0].endswith("," + coda), riga[0])
        self.assertFalse([r for r in righe if r.startswith("tariffa_tecnica_incassata_EUR")],
                         "gli euro hanno gia' la loro riga in testa")

    def test_json_strutturato(self):
        hid, _tk = self.host()
        self.invecchia(hid, 400)
        s, d = self.g("GET", "/api/bunker/export_legale", None, self.bunker(),
                      {"formato": "json"})
        self.assertEqual(s, 200, d)
        testo = d["contenuto"]
        self.assertIn("# FINE DOSSIER", testo)
        dati = json.loads(testo.split("\n# FINE DOSSIER")[0])
        self.assertEqual(dati["totale_host"], 1)
        self.assertEqual(dati["prove_manomesse"], 0)
        h = dati["host"][0]
        self.assertEqual(h["scaglione"], "regime")
        self.assertEqual((h["regione_lancio"], h["posto_zero"]), ("Lombardia", 1))
        self.assertTrue(h["prima_casa_online_utc"].startswith(
            (datetime.datetime.utcnow() - datetime.timedelta(days=400, seconds=60))
            .date().isoformat()), h["prima_casa_online_utc"])
        self.assertEqual(h["commissione_marketplace_pct"], "10.00")
        self.assertEqual(h["contratto_ip"], "203.0.113.9")
        self.assertEqual(len(h["contratto_firma_hmac_sha256"]), 64)
        self.assertEqual(h["clausole_vessatorie"], "SI")
        self.assertEqual(dati["tariffa_tecnica"]["bps"], PSP)

    def test_il_dossier_dice_quando_cambia_la_tariffa_solo_a_chi_ha_una_casa_online(self):
        online, _tk = self.host()
        self.invecchia(online, 10)
        s, c = self.g("POST", "/api/host/registrazione",
                      {"email": "senza@sala.local", "password": "password1",
                       "accetta_termini": True, "accetta_clausole": True,
                       "accetta_privacy": True, "doc_sha256": doc_sha256(),
                       "versione": CONTRATTO_HOST_VERSIONE})
        self.assertEqual(s, 201, c)
        s, d = self.g("GET", "/api/bunker/export_legale", None, self.bunker(),
                      {"formato": "json"})
        dati = json.loads(d["contenuto"].split("\n# FINE DOSSIER")[0])
        self.assertEqual({h["host_id"]: h["giorni_al_prossimo_scatto"] for h in dati["host"]},
                         {online: LANCIO_GIORNI_GRATIS - 10, c["host_id"]: None})

    def test_dossier_dichiara_le_prove_manomesse(self):
        hid, _tk = self.host()
        con = sqlite3.connect(self.db_acc)
        try:
            con.execute("UPDATE accettazioni SET ip='9.9.9.9' WHERE host_id=?", (hid,))
            con.commit()
        finally:
            con.close()
        s, d = self.g("GET", "/api/bunker/export_legale", None, self.bunker(),
                      {"formato": "json"})
        dati = json.loads(d["contenuto"].split("\n# FINE DOSSIER")[0])
        self.assertEqual(dati["prove_manomesse"], 1)
        self.assertEqual(dati["host"][0]["contratto_integra"], "NO")


class TestRegioneDiLancio(BaseSala):
    """Voce 322: la regione dei primi venti a zero la apre il fondatore dal bunker, e le pagine
    pubbliche dicono quella vera e i posti che restano davvero."""

    def _regione(self, bk):
        s, d = self.g("GET", "/api/bunker/regione_lancio", None, bk)
        self.assertEqual(s, 200, d)
        return d

    def _pubblico(self):
        return self.r.gestisci("GET", "/api/lancio", {}, None, {})     # senza nessuna chiave

    def test_il_bunker_la_mostra_e_la_cambia_e_chi_ha_il_posto_lo_tiene(self):
        h1, _ = self.host("a@sala.local", "casa1")
        bk = self.bunker()
        d = self._regione(bk)
        self.assertEqual((d["regione"], d["posti"], d["presi"], d["liberi"]),
                         ("Lombardia", LANCIO_POSTI_ZERO, 1, LANCIO_POSTI_ZERO - 1))
        self.assertEqual(d["regioni"], sorted(REGIONI))
        s, d = self.g("POST", "/api/bunker/regione_lancio", {"regione": "Lazio"}, bk)
        self.assertEqual((s, d["impostato"], d["regione"], d["presi"], d["liberi"]),
                         (200, True, "Lazio", 0, LANCIO_POSTI_ZERO), d)
        h2, _ = self.host("b@sala.local", "casa2", LAZIALE)
        h3, _ = self.host("c@sala.local", "casa3", LOMBARDO)     # la Lombardia ora e' chiusa
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, bk)
        visti = {v["host_id"]: (v["scaglione"], v["regione"], v["posto"]) for v in d["host"]}
        self.assertEqual(visti, {h1: ("promo", "Lombardia", 1), h2: ("promo", "Lazio", 1),
                                 h3: ("avvio", "Lombardia", 0)})
        self.assertEqual(self._regione(bk)["presi"], 1)

    def test_ogni_riquadro_si_legge_entrando_con_la_password_e_rientrando_da_admin(self):
        """Voce 452: chi arrivava da `admin.html` trovava il menu delle regioni VUOTO, perche' al
        rientro la pagina leggeva solo il primo riquadro. Si eseguono i due ingressi veri."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node non installato: la pagina non si puo' eseguire qui")
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", "bunker.html"),
                  encoding="utf-8") as f:
            pagina = f.read()
        riquadri = sorted(set(re.findall(r"async function (\w+Stato|aaLista|aggiorna)\(", pagina)))
        self.assertIn("rlStato", riquadri)
        self.assertGreaterEqual(len(riquadri), 7, "i riquadri della sala non si trovano piu'")
        entra = re.search(r"^async function entra\(\)\{.*?(?=^function esci\()", pagina, re.S | re.M)
        rientra = re.search(r"^try\{\s*var _s=sessionStorage.*?^\}catch.*?$", pagina, re.S | re.M)
        self.assertTrue(entra and rientra, "gli ingressi della sala non si trovano piu'")
        finti = "\n".join("function %s(){visti.push('%s');}" % (n, n)
                          for n in riquadri + ["avviaTimer"])
        programma = """
const visti = [], T = {}, console_ = console;
const el = {value:'x', textContent:'', classList:{add(){}, remove(){}}};
const $ = () => el;
const sessionStorage = {getItem: k => k.endsWith('_exp') ? String(Date.now()+60000) : 'gettone',
                        setItem(){}, removeItem(){}};
const fetch = async () => ({status:200, json: async () => ({sessione:'s', scade_tra_sec:900})});
let SESS='', EXP=0, USCITA=null;
%s
%s
(async () => {
  await entra(); const password = visti.splice(0).sort();
%s
  console_.log(JSON.stringify([password, visti.sort(), el.textContent]));
})();
""" % (finti, entra.group(0), rientra.group(0))
        e = subprocess.run([node, "-"], input=programma, capture_output=True,  # nosec B603  # noqa: S603
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, e.returncode, e.stderr[-900:])
        attesi = sorted(riquadri + ["avviaTimer"])
        self.assertEqual(json.loads(e.stdout), [attesi, attesi, ""])

    def test_un_comando_sbagliato_non_cambia_la_regione(self):
        bk = self.bunker()
        for corpo, stato, errore in (
                ({}, 400, "json_non_valido"), ([], 400, "json_non_valido"),
                (None, 400, "json_non_valido"), ({"regione": 7}, 400, "json_non_valido"),
                ({"regione": ["Lazio"]}, 400, "json_non_valido"),
                ({"regione": ""}, 422, "regione_non_valida"),
                ({"regione": "lazio"}, 422, "regione_non_valida"),
                ({"regione": "Baviera\r\nfalso"}, 422, "regione_non_valida")):
            with self.subTest(corpo=corpo):
                s, d = self.g("POST", "/api/bunker/regione_lancio", corpo, bk)
                self.assertEqual((s, d.get("errore")), (stato, errore))
        self.assertEqual("Lombardia", self._regione(bk)["regione"])

    def test_una_regione_non_scritta_o_non_leggibile_non_si_racconta(self):
        bk = self.bunker()
        reg = self.sis.registro_host
        reg.apri_regione, vera = (lambda regione: False), reg.apri_regione
        s, d = self.g("POST", "/api/bunker/regione_lancio", {"regione": "Lazio"}, bk)
        self.assertEqual((s, d["impostato"], d["regione"]), (500, False, "Lombardia"))
        reg.apri_regione = vera
        reg.regione_aperta = lambda: None
        self.assertEqual(503, self.g("GET", "/api/bunker/regione_lancio", None, bk)[0])
        self.assertEqual(503, self._pubblico()[0])
        self.sis.registro_host = None
        self.assertEqual(503, self.g("POST", "/api/bunker/regione_lancio",
                                     {"regione": "Lazio"}, bk)[0])

    def test_la_risposta_pubblica_dice_la_regione_e_i_posti_veri(self):
        self.host()
        self.assertEqual(self._pubblico(), (200, {
            "regione": "Lombardia", "posti": LANCIO_POSTI_ZERO, "liberi": LANCIO_POSTI_ZERO - 1}))
        con = sqlite3.connect(self.db_reg)
        try:                                     # tutti i posti presi: restano zero, mai meno
            con.executemany("INSERT INTO lancio_host (host_id, regione, posto, inizio_ts) "
                            "VALUES (?,'Lombardia',?,1)",
                            [("h_%d" % n, n) for n in range(2, LANCIO_POSTI_ZERO + 1)])
            con.commit()
        finally:
            con.close()
        self.assertEqual(0, self._pubblico()[1]["liberi"])
        # promozione spenta: nessuna pagina deve promettere una regione
        self.sis.config = dataclasses.replace(self.sis.config, promo_lancio_attiva=False)
        self.assertEqual((200, {"regione": "", "posti": 0, "liberi": 0}), self._pubblico())
        # impostazioni che non lo dicono, o che mancano del tutto: nel dubbio non si promette
        for config in (types.SimpleNamespace(), None):
            self.sis.config = config
            self.assertEqual((200, {"regione": "", "posti": 0, "liberi": 0}), self._pubblico())

    def test_nessuna_regione_aperta_nessuno_zero(self):
        con = sqlite3.connect(self.db_reg)
        try:
            con.execute("DELETE FROM lancio_regioni")
            con.commit()
        finally:
            con.close()
        self.assertEqual((200, {"regione": "", "posti": LANCIO_POSTI_ZERO, "liberi": 0}),
                         self._pubblico())
        hid, _ = self.host()
        s, d = self.g("GET", "/api/bunker/scaglioni_host", None, self.bunker())
        self.assertEqual((d["host"][0]["scaglione"], d["host"][0]["posto"]), ("avvio", 0))


class TestFonteUnica(unittest.TestCase):
    """Il calcolo dello scaglione deve vivere in UN SOLO posto (fase98)."""

    def test_stato_scaglione_e_deterministico(self):
        for posto, primo in ((True, 0), (False, LANCIO_BPS_AVVIO)):
            for giorni, atteso in ((0, primo), (89, primo), (90, LANCIO_BPS_FASE1),
                                   (364, LANCIO_BPS_FASE1), (365, LANCIO_BPS_REGIME)):
                self.assertEqual(stato_scaglione(giorni, posto_zero=posto)["bps"], atteso)

    def test_fail_safe_anzianita_ignota(self):
        for cattivo in (None, -1, "ieri", True, 3.5):
            st = stato_scaglione(cattivo, posto_zero=True)
            self.assertEqual(st["bps"], LANCIO_BPS_REGIME, "%r regala lo 0%%" % (cattivo,))
            self.assertFalse(st["anzianita_nota"])

    def test_rampa_mai_oltre_il_regime_configurato(self):
        for regime in (200, 500, 800, 1000, 1500):      # 200: piu' basso della tariffa d'avvio
            for giorni in (0, 90, 200, 400):
                st = stato_scaglione(giorni, bps_regime_config=regime)
                self.assertLessEqual(st["bps"], regime,
                                     "a %d giorni la rampa supera il regime %d" % (giorni, regime))

    def test_promo_spenta_sempre_regime(self):
        for giorni in (0, 45, 400):
            st = stato_scaglione(giorni, promo_attiva=False, bps_regime_config=1200)
            self.assertEqual(st["bps"], 1200)
            self.assertIsNone(st["giorni_al_prossimo"])


if __name__ == "__main__":
    unittest.main()
