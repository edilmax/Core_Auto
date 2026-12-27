"""Collaudo ARCHIVIAZIONE LOGICA di 'Le mie prenotazioni' (contratto PAGINATO server-side).

Dal 2026-07-18 l'endpoint GET /api/host/prenotazioni accetta `vista` (attive|archivio),
`page` e `limit`: il DATABASE taglia la pagina, al client viaggia solo il sottoinsieme.
Invarianti difesi qui (la paginazione fine e' in test_prenotazioni_paginazione):
  1. una prenotazione rimborsata dall'admin -> vista archivio, stato 'rimborsata';
  2. una cancellata dall'host -> vista archivio, stato 'cancellata' (distinta);
  3. una prenotazione viva futura -> vista attive, stato 'futura';
  4. la vista predefinita (attive) NON contiene mai rimborsate/cancellate;
  5. NESSUN DELETE fisico: attive+archivio == tutte, e i movimenti grezzi restano
     nel magazzino (audit integro);
  6. i contatori (totale_attive/totale_archivio) dicono la verita'.
"""
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
from fase83_server import crea_router

SEG = b"h" * 32
HK = {"X-Host-Key": "hk"}
AK = {"X-Admin-Key": "ak"}
WHSEC = "whsec_test"
def _fra(giorni):
    """Una data scritta come INTENZIONE, non come cifra sul calendario."""
    import datetime
    return (datetime.date.today() + datetime.timedelta(days=giorni)).isoformat()


# ⛔ IL COMMENTO QUI ACCANTO DICEVA GIA' TUTTO — «soggiorno nel FUTURO» — e sotto c'era
# scritto `2027-09-10`. Misurato il 2026-08-13: sarebbe diventato rosso da solo il
# **2027-09-10**, il giorno in cui quel futuro sarebbe diventato passato e l'etichetta
# 'futura' non sarebbe piu' stata giusta. 💡 Quando un commento deve spiegare che una
# cifra significa «futuro», la cifra e' gia' sbagliata: si scrive l'intenzione.
CI, CO = _fra(30), _fra(32)              # soggiorno nel FUTURO -> etichetta 'futura'


class TestArchivioPrenotazioni(unittest.TestCase):
    def setUp(self):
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
               "da": _fra(1), "a": _fra(60), "unita_totali": 10,
               "prezzo_netto_cents": 10000}, HK)
        self._seq = 0

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def g(self, m, p, b=None, h=None, q=None):
        return self.r.gestisci(m, p, q or {}, json.dumps(b) if b is not None else None, h or {})

    def _prenota_paga(self):
        self._seq += 1
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel",
                      "check_in": CI, "check_out": CO, "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": f"o{self._seq}@collaudo.invalid"})
        rif = b["riferimento"]
        payload = json.dumps({"type": "checkout.session.completed",
                              "data": {"object": {"metadata": {"riferimento": rif}}}})
        ts = str(int(time.time()))
        mac = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
        s, _ = self.r.gestisci("POST", "/api/payments/webhook", {}, payload,
                               {"Stripe-Signature": "t=%s,v1=%s" % (ts, mac)})
        self.assertEqual(s, 200)
        return rif

    def _vista(self, vista, page=1, limit=50):
        s, d = self.g("GET", "/api/host/prenotazioni", None, HK,
                      {"host_id": "demo", "vista": vista, "page": str(page),
                       "limit": str(limit)})
        self.assertEqual(s, 200)
        return d

    def test_archiviazione_logica_completa(self):
        [self._prenota_paga() for _ in range(2)]
        rimb = self._prenota_paga()
        canc = self._prenota_paga()

        idem = self.sis.pagamenti_pendenti.info(rimb)["idem_key"]
        s, _ = self.g("POST", "/api/admin/rimborso", {"alloggio_id": "hotel",
                      "check_in": CI, "check_out": CO, "idem_key": idem}, AK)
        self.assertEqual(s, 200)
        s, _ = self.g("POST", "/api/host/cancella", {"riferimento": canc, "host_id": "demo"}, HK)
        self.assertEqual(s, 200)

        att = self._vista("attive")
        arch = self._vista("archivio")
        attive, archivio = att["prenotazioni"], arch["prenotazioni"]

        # (4) la vista predefinita non contiene annullate
        self.assertEqual({p["stato"] for p in attive} & {"rimborsata", "cancellata"}, set())
        self.assertTrue(all(not p["archiviata"] for p in attive))
        # (3) vive future -> 'futura'
        self.assertEqual({p["stato"] for p in attive}, {"futura"})
        # (1)+(2) archivio: esattamente 1 rimborsata + 1 cancellata, distinte
        per_stato = {}
        for p in archivio:
            per_stato[p["stato"]] = per_stato.get(p["stato"], 0) + 1
        self.assertEqual(per_stato, {"rimborsata": 1, "cancellata": 1})
        self.assertTrue(all(p["archiviata"] for p in archivio))
        # (6) contatori veritieri, uguali su entrambe le viste
        for d in (att, arch):
            self.assertEqual(d["totale_attive"], 2)
            self.assertEqual(d["totale_archivio"], 2)
        self.assertEqual(att["totale"], 2)
        self.assertEqual(arch["totale"], 2)
        # (5) NESSUN DELETE: attive+archivio == tutte, movimenti grezzi intatti
        self.assertEqual(len(attive) + len(archivio), 4)
        grezze = self.sis.inventario.elenco_prenotazioni(alloggio_id="hotel", limit=500)
        self.assertEqual(len(grezze), 4, "un movimento e' SPARITO: ci sarebbe stato un DELETE")
        self.assertEqual(sum(1 for x in grezze if x["rimborsato"]), 2)

    def test_una_prenotazione_MAI_PAGATA_non_e_in_arrivo_e_non_ha_il_PIN(self):
        """D20(a) della prova vera (foto del fondatore, 29/9): 9fa7aecc, in attesa di pagamento,
        risultava nel pannello host «In arrivo» col PIN di check-in. Il voucher dell'ospite il
        PIN lo nasconde finche' non paga; il pannello no. Un host che vede il PIN crede che
        l'ospite abbia pagato e puo' consegnare le chiavi a chi non ha pagato niente."""
        from fase59_concierge import codice_prenotazione
        pagata = self._prenota_paga()
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel",
                      "check_in": CI, "check_out": CO, "party": 2})
        _, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "mai@collaudo.invalid"})
        self.assertEqual(self.sis.pagamenti_pendenti.info(b["riferimento"])["stato"],
                         "in_attesa", "premessa: la seconda non e' pagata")
        righe = {p["codice"]: p for p in self._vista("attive")["prenotazioni"]}
        mai = righe[codice_prenotazione(b["riferimento"])]
        self.assertEqual(mai["pin"], "", "il pannello mostra il PIN di chi non ha pagato")
        self.assertEqual(mai["stato"], "in_attesa_pagamento")
        buona = righe[codice_prenotazione(pagata)]
        self.assertEqual(buona["stato"], "futura")
        self.assertEqual(buona["pin"], self.sis.firma.pin_checkin(pagata))

    def test_default_vuoto_e_contratto(self):
        d = self._vista("attive")
        self.assertEqual(d["prenotazioni"], [])
        self.assertEqual(d["totale"], 0)
        self.assertEqual(d["pagine"], 1)
        self._prenota_paga()
        d = self._vista("attive")
        self.assertEqual(len(d["prenotazioni"]), 1)
        self.assertFalse(d["prenotazioni"][0]["archiviata"])
        self.assertEqual(d["vista"], "attive")

    # ── Voce 344 (26/12): la stanza si blocca PRIMA di chiamare Stripe, il record del pagamento nasce DOPO.
    #    Finche' Stripe tace il record non c'e', e «nessun record» valeva «pagata» in quattro posti.

    def _cosa_si_vede(self):
        """I quattro posti che parlano di quella prenotazione, letti dalle rotte vere."""
        host = self._vista("attive")["prenotazioni"]
        s1, adm = self.g("GET", "/api/admin/prenotazioni", None, AK, {"alloggio": "hotel"})
        s2, met = self.g("GET", "/api/host/metriche", None, HK, {"alloggio": "hotel"})
        s3, exp = self.g("GET", "/api/host/export", None, HK, {"alloggio": "hotel"})
        self.assertEqual((s1, s2, s3), (200, 200, 200))
        self.assertEqual((len(host), len(adm["prenotazioni"]), exp["righe"]), (1, 1, 1), "premessa: una sola riga")
        return {"pin": host[0]["pin"], "stato_host": host[0]["stato"], "stato_admin": adm["prenotazioni"][0]["stato"],
                "rimborsabile": adm["prenotazioni"][0]["rimborsabile"], "guadagno": met["revenue_cents"],
                "csv": exp["csv"].splitlines()[1].split(",")[6]}

    def _prenota_guardando_mentre_stripe_tace(self):
        visto = {}

        def stripe_lento(dati):
            visto.update(self._cosa_si_vede())
            return "https://pay/" + str(dati.get("riferimento", ""))
        self.sis.concierge._link = stripe_lento
        self._prenota_paga()
        self.assertTrue(visto, "premessa: il pannello e' stato letto mentre Stripe taceva")
        return visto

    def test_mentre_stripe_tace_l_host_non_vede_ne_PIN_ne_in_arrivo(self):
        v = self._prenota_guardando_mentre_stripe_tace()
        self.assertEqual((v["pin"], v["stato_host"]), ("", "in_attesa_pagamento"))

    def test_mentre_stripe_tace_l_admin_non_offre_il_rimborso_di_soldi_mai_presi(self):
        v = self._prenota_guardando_mentre_stripe_tace()
        self.assertEqual((v["stato_admin"], v["rimborsabile"]), ("in_attesa", False))

    def test_mentre_stripe_tace_il_guadagno_dell_host_resta_zero(self):
        self.assertEqual(self._prenota_guardando_mentre_stripe_tace()["guadagno"], 0)

    def test_mentre_stripe_tace_il_file_dell_host_dice_zero(self):
        self.assertEqual(float(self._prenota_guardando_mentre_stripe_tace()["csv"]), 0.0)

    def test_quando_il_pagamento_arriva_i_quattro_posti_dicono_pagata(self):
        """L'altra direzione: la cura non toglie PIN e guadagno a chi ha pagato."""
        rif = self._prenota_paga()
        v = self._cosa_si_vede()
        self.assertEqual((v["pin"], v["stato_host"], v["stato_admin"], v["rimborsabile"]),
                         (self.sis.firma.pin_checkin(rif), "futura", "pagata", True))
        self.assertEqual((v["guadagno"], float(v["csv"])), (20000, 200.0), "due notti da 100 euro")

    def test_senza_stripe_configurato_la_conferma_immediata_resta_com_era(self):
        self.sis.concierge._link = None
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel",
                      "check_in": CI, "check_out": CO, "party": 2})
        s, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"], "email": "o@collaudo.invalid"})
        self.assertEqual((s, b["stato"]), (201, "confermata"), b)
        v = self._cosa_si_vede()
        self.assertEqual((v["pin"], v["stato_host"]), (self.sis.firma.pin_checkin(b["riferimento"]), "futura"))
        self.assertEqual((v["guadagno"], float(v["csv"])), (20000, 200.0))

    def test_se_il_pagamento_non_si_legge_niente_PIN_e_il_registro_grida(self):
        self._prenota_paga()
        self.sis.pagamenti_pendenti.info = lambda rif: (_ for _ in ()).throw(OSError("archivio giu'"))
        with self.assertLogs("core_auto.server", level="ERROR") as reg:
            v = self._cosa_si_vede()
        self.assertEqual(v["pin"], "", "PIN mostrato senza sapere se e' stato pagato")
        self.assertNotIn(v["stato_host"], self.VIVE, "«in arrivo» senza sapere se e' stata pagata")
        self.assertNotIn(v["stato_admin"], ("attiva", "pagata"))
        self.assertFalse(v["rimborsabile"], "rimborso offerto senza sapere se i soldi ci sono")
        self.assertTrue([r for r in reg.output if "archivio giu'" in r], reg.output)
        # e la parola mandata dal server la pagina la conosce: una sconosciuta usciva «confermata»
        for pagina, pezzo in (("host.html", "if(st==='%s')" % v["stato_host"]),
                              ("admin.html", "st_%s:" % v["stato_admin"])):
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy", pagina),
                      encoding="utf-8") as f:
                self.assertIn(pezzo, f.read(), pagina)

    def test_se_l_archivio_dei_pagamenti_e_giu_il_guadagno_di_chi_ha_pagato_non_sparisce(self):
        """Nel dubbio il numero non si toglie (scelta scritta in `_hold_non_pagato`): pannello e file dell'host."""
        self._prenota_paga()
        pp = self.sis.pagamenti_pendenti
        pp.info = pp.stati_di = lambda *a: (_ for _ in ()).throw(OSError("archivio giu'"))
        v = self._cosa_si_vede()
        self.assertEqual((v["guadagno"], float(v["csv"])), (20000, 200.0))

    VIVE =("futura", "attiva", "confermata")        # le parole che dicono all'host «l'ospite arriva»

    def _prenota_senza_pagare(self, ci=CI, co=CO):
        _, q = self.g("POST", "/api/concierge/quote", {"alloggio_id": "hotel", "check_in": ci,
                                                       "check_out": co, "party": 2})
        _, b = self.g("POST", "/api/concierge/book", {"quote_token": q["quote_token"], "email": "n@collaudo.invalid"})
        return b["riferimento"]

    def _scrivi_nel_record(self, rif, colonna, valore):
        comando = {"stato": "UPDATE pendenti SET stato=? WHERE riferimento=?",
                   "scadenza_ts": "UPDATE pendenti SET scadenza_ts=? WHERE riferimento=?"}[colonna]
        con = sqlite3.connect(self.dir + "/p.db")
        try:
            with con:
                toccate = con.execute(comando, (valore, rif)).rowcount
        finally:
            con.close()
        self.assertEqual(toccate, 1, "premessa: il record c'e'")

    def test_un_blocco_esterno_senza_record_resta_com_era_anche_con_stripe_acceso(self):
        """Contro la cura sbagliata «nessun record = in attesa» per qualunque origine."""
        self.assertTrue(self.sis.inventario.registra_evento_esterno("hotel", CI, CO, idem_key="x1", fonte="altra").ok)
        v = self._cosa_si_vede()
        self.assertEqual((v["stato_host"], v["stato_admin"], v["guadagno"], float(v["csv"])),
                         ("futura", "attiva", 20000, 200.0))
        self.assertTrue(v["pin"])

    def test_una_muta_non_azzera_il_guadagno_di_quella_pagata(self):
        """Contro la cura sbagliata che azzera tutto appena una prenotazione e' muta."""
        self._prenota_paga()
        visto = []

        def stripe_lento(dati):
            visto.append(self.g("GET", "/api/host/metriche", None, HK, {"alloggio": "hotel"})[1]["revenue_cents"])
            return "https://pay/x"
        self.sis.concierge._link = stripe_lento
        self._prenota_senza_pagare(_fra(10), _fra(13))
        self.assertEqual(visto[:1], [20000], "il guadagno e' esattamente quello della pagata")

    def test_stesse_notti_una_pagata_e_una_no_il_file_da_i_soldi_solo_alla_pagata(self):
        """In un hotel due camere hanno le stesse date: i soldi si legano alla prenotazione, non alle date."""
        self._prenota_paga()
        self._prenota_senza_pagare()
        _, exp = self.g("GET", "/api/host/export", None, HK, {"alloggio": "hotel"})
        self.assertEqual(sorted(float(r.split(",")[6]) for r in exp["csv"].splitlines()[1:]), [0.0, 200.0])

    def test_scaduta_ma_non_ancora_spazzata_non_e_un_guadagno(self):
        rif = self._prenota_senza_pagare()
        self._scrivi_nel_record(rif, "scadenza_ts", int(time.time()) - 5)
        v = self._cosa_si_vede()
        self.assertEqual((v["pin"], v["guadagno"], float(v["csv"])), ("", 0, 0.0))

    def test_chiusa_con_la_stanza_non_ancora_rilasciata_non_e_in_arrivo_e_non_e_un_guadagno(self):
        for stato in ("scaduto", "rimborsato", "cancellata_host"):
            with self.subTest(stato=stato):
                self.setUp()
                self._scrivi_nel_record(self._prenota_senza_pagare(), "stato", stato)
                v = self._cosa_si_vede()
                self.assertNotIn(v["stato_host"], self.VIVE)
                self.assertEqual((v["pin"], v["guadagno"], float(v["csv"])), ("", 0, 0.0))

    def test_una_ribloccata_pagata_ha_PIN_e_guadagno_giusti(self):
        rif = self._prenota_paga()
        pp, inv = self.sis.pagamenti_pendenti, self.sis.inventario
        inv.rilascia("hotel", CI, CO, idem_key=pp.info(rif)["idem_key"])
        self.assertTrue(inv.blocca("hotel", CI, CO, idem_key="reblock:" + rif, origine="pagamento_tardivo").ok)
        self.assertTrue(pp.aggiorna_idem(rif, "reblock:" + rif))
        righe = self._vista("attive")["prenotazioni"]
        self.assertEqual([(r["pin"], r["stato"]) for r in righe], [(self.sis.firma.pin_checkin(rif), "futura")])
        _, met = self.g("GET", "/api/host/metriche", None, HK, {"alloggio": "hotel"})
        self.assertEqual(met["revenue_cents"], 20000)

    def test_una_ribloccata_con_la_chiave_vecchia_sul_record_dice_lo_stato_del_record(self):
        """`aggiorna_idem` fallito: il calendario ha `reblock:<rif>`, il record la chiave di prima. Il riferimento
        e' certo lo stesso, quindi una cancellata non ha PIN ne' guadagno, e una pagata li ha."""
        for stato in ("cancellata_host", "rimborsato", "pagato"):
            with self.subTest(stato=stato):
                self.setUp()
                rif = self._prenota_paga()
                pp, inv = self.sis.pagamenti_pendenti, self.sis.inventario
                inv.rilascia("hotel", CI, CO, idem_key=pp.info(rif)["idem_key"])
                self.assertTrue(inv.blocca("hotel", CI, CO, idem_key="reblock:" + rif, origine="pagamento_tardivo").ok)
                self._scrivi_nel_record(rif, "stato", stato)
                riga, = self._vista("attive")["prenotazioni"]
                _, adm = self.g("GET", "/api/admin/prenotazioni", None, AK, {"alloggio": "hotel"})
                riga_adm, = [p for p in adm["prenotazioni"] if p["idem_key"] == "reblock:" + rif]
                _, met = self.g("GET", "/api/host/metriche", None, HK, {"alloggio": "hotel"})
                _, exp = self.g("GET", "/api/host/export", None, HK, {"alloggio": "hotel"})
                soldi = sum(float(r.split(",")[6]) for r in exp["csv"].splitlines()[1:])
                if stato == "pagato":
                    self.assertEqual((riga["pin"], riga["stato"], riga_adm["stato"]),
                                     (self.sis.firma.pin_checkin(rif), "futura", "pagata"))
                    self.assertEqual((met["revenue_cents"], soldi), (20000, 200.0))
                else:
                    self.assertNotIn(riga["stato"], self.VIVE)
                    self.assertEqual((riga["pin"], riga_adm["rimborsabile"], met["revenue_cents"], soldi),
                                     ("", False, 0, 0.0))

    def test_in_archivio_il_PIN_non_c_e_mai(self):
        """Una cancellata e una scaduta non aprono nessuna porta."""
        canc, mai = self._prenota_paga(), self._prenota_senza_pagare()
        s, _ = self.g("POST", "/api/host/cancella", {"riferimento": canc, "host_id": "demo"}, HK)
        self.assertEqual(s, 200)
        self.sis.inventario.rilascia("hotel", CI, CO, idem_key=self.sis.pagamenti_pendenti.info(mai)["idem_key"])
        self._scrivi_nel_record(mai, "stato", "scaduto")
        arch = self._vista("archivio")["prenotazioni"]
        self.assertEqual(sorted((r["stato"], r["pin"]) for r in arch), [("cancellata", ""), ("scaduta", "")])


if __name__ == "__main__":
    unittest.main()
