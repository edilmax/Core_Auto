"""GLI HOST PRIVATI INCASSANO SOLO IN STRUTTURA (voce 316, decisione del fondatore del 24/12:
«gli host privati solo «paga in struttura»; online solo gli host con partita IVA valida nel VIES»).

PERCHE'. Chi INCASSA il canone di una locazione breve di un privato deve trattenere la ritenuta
(art. 4 comma 5 DL 50/2017) e versarla allo Stato. L'interruttore `ritenuta` e' spento: un privato
pagato online riceveva il bonifico intero, e quella ritenuta la dovevamo noi. Trovato il
27/12/2026 dal controllo alla cieca, sul programma vero.

COSA SI PRETENDE (ogni prova vista ROSSA sul codice di prima):
  1. senza partita IVA che il VIES ha detto valida, l'ospite NON puo' pagare online: rifiuto
     chiaro PRIMA di toccare le date e prima di aprire pagine su Stripe;
  2. in struttura prenota, e se la pagina dell'anticipo non nasce NON si ricade sull'online;
  3. la stessa porta vale per un agente IA e per una richiesta che l'host approva;
  4. il preventivo lo dice prima, e una casa che nessuno puo' prenotare non da' un prezzo;
  5. a ritenuta accesa l'online si riapre da solo; con la partita IVA valida non cambia niente;
  6. se il registro degli host non risponde la porta resta CHIUSA;
  7. la PRODUZIONE (`main_casavip`) nasce con la porta chiusa.
"""
import dataclasses
import json
import os
import re
import sqlite3
import time
import unittest
from unittest import mock
from urllib.parse import unquote

import fase83_server
import test_paga_struttura_e2e as banco
from fase163_accettazioni import testo_contratto
from fase83_server import pagina_azione_html

QUI = os.path.dirname(os.path.abspath(__file__))
LINGUE = ("it", "en", "es", "fr", "de", "pt", "ja", "zh")
PIVA = "IT12345678903"


def setUpModule():
    banco.setUpModule()


def tearDownModule():
    banco.tearDownModule()


class _Banco(banco._BancoPenaleStruttura):
    TARIFFA = {"psp_bps": 0, "privati_solo_struttura": True}

    def setUp(self):
        super().setUp()
        self.ci, self.co = self._dates(5, 2)

    def _societa(self, esito="valida"):
        self.assertTrue(self.sys.registro_host.imposta_dati_fiscali(
            self.hid, {"partita_iva": PIVA, "tipo_soggetto": "societa"}))
        if esito:
            self.assertTrue(self.sys.registro_host.registra_verifica_piva(self.hid, PIVA, esito))

    def _cambia_casa(self, **campi):
        self.g("POST", "/api/host/pubblica",
               dict({"slug": "casa", "titolo": "Casa", "citta": "Roma", "paese": "IT",
                     "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 30000, "capacita": 4,
                     "politica_cancellazione": "flessibile"}, **campi),
               {"X-Host-Token": self.tok})

    def _preventivo(self):
        return self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": self.ci, "check_out": self.co, "party": 2})

    def _gettone(self):
        s, q = self._preventivo()
        self.assertEqual(s, 200, q)
        return q["quote_token"]

    def _prenota(self, gettone, modo=""):
        return self.g("POST", "/api/concierge/book", {
            "quote_token": gettone, "email": "cli@ps.it", "modo_pagamento": modo})

    def _unita_libere(self):
        g = self.sys.inventario.stato_giorno("casa", self.ci)
        return g["unita_totali"] - g["unita_occupate"]

    def _niente_e_successo(self, risposta):
        """Rifiuto col suo codice, date libere, nessuna pagina su Stripe, nessuna prenotazione."""
        s, c = risposta
        self.assertEqual((s, c.get("errore")), (409, "solo_in_struttura"), c)
        self.assertNotIn("payment_url", c)
        self.assertEqual(self._unita_libere(), 5, "le date sono rimaste bloccate")
        self.assertEqual(banco._BODIES, [], "e' stata aperta una pagina di pagamento")
        self.assertEqual(self.sys.pagamenti_pendenti.idem_keys(), set())


class TestIlPrivatoNonIncassaOnline(_Banco):
    def test_senza_partita_iva_online_e_rifiutato(self):
        self._niente_e_successo(self._prenota(self._gettone()))

    def test_la_partita_iva_solo_dichiarata_non_basta(self):
        for esito in ("", "non_valida", "errore", "non_verificabile"):
            with self.subTest(esito=esito):
                self._societa(esito)
                self._niente_e_successo(self._prenota(self._gettone()))

    def test_chi_si_dichiara_privato_non_incassa_online_nemmeno_con_un_numero_valido(self):
        """Porta 3 (27/12): un privato scriveva il numero di un'altra ditta, il VIES lo dava
        valido, e l'online si apriva. La legge parla di persone fisiche fuori dall'impresa."""
        for tipo in ("individuo", "persona_fisica", "SOCIETA"):
            with self.subTest(tipo=tipo):
                self.assertTrue(self.sys.registro_host.imposta_dati_fiscali(
                    self.hid, {"partita_iva": PIVA, "tipo_soggetto": tipo}))
                self.assertTrue(self.sys.registro_host.registra_verifica_piva(
                    self.hid, PIVA, "valida", "W1", "DITTA DI UN ALTRO SPA"))
                self._niente_e_successo(self._prenota(self._gettone()))

    def test_il_vies_muto_non_toglie_l_online_a_chi_era_confermato(self):
        """Porta 3 (27/12): l'host in regola risalvava gli stessi dati, il VIES non rispondeva,
        e «errore» copriva «valida»."""
        reg = self.sys.registro_host
        self._societa()
        self._societa(None)                      # risalva gli stessi dati, il VIES non risponde
        self.assertFalse(reg.registra_verifica_piva(self.hid, PIVA, "errore"))
        self.assertEqual(self._prenota(self._gettone())[0], 201)
        # ma un «no» vero conta, e un numero nuovo riparte da zero
        self._societa("non_valida")
        del banco._BODIES[:]
        self.assertEqual(self._prenota(self._gettone())[1].get("errore"), "solo_in_struttura")
        self._societa()
        self.assertTrue(reg.imposta_dati_fiscali(self.hid, {"partita_iva": "IT00000000001"}))
        self.assertTrue(reg.registra_verifica_piva(self.hid, "IT00000000001", "errore"))
        self.assertEqual(reg.info_host(self.hid)["piva_vies_esito"], "errore")

    def test_un_modo_di_pagamento_inventato_non_passa(self):
        for modo in ("online", "IN_STRUTTURA", "x"):
            with self.subTest(modo=modo):
                self._niente_e_successo(self._prenota(self._gettone(), modo))

    def test_anche_l_agente_ia_e_rifiutato(self):
        def agente(**arg):
            s, r = self.g("POST", "/api/mcp", {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "prenota", "arguments": dict(email="ia@ps.it", **arg)}})
            self.assertEqual(s, 200, r)
            return r["result"]
        r = agente(quote_token=self._gettone())
        self.assertTrue(r["isError"], r)
        self._niente_e_successo((409, r["structuredContent"]))
        # e l'attrezzo gli dice come fare
        s, elenco = self.g("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        prenota = next(t for t in elenco["result"]["tools"] if t["name"] == "prenota")
        self.assertIn("modo_pagamento", prenota["inputSchema"]["properties"])
        r = agente(quote_token=self._gettone(), modo_pagamento="in_struttura")
        self.assertFalse(r["isError"], r)

    def test_con_la_partita_iva_valida_online_come_prima(self):
        self._societa()
        s, q = self._preventivo()
        self.assertIs(q["solo_in_struttura"], False)
        s, b = self._prenota(q["quote_token"])
        self.assertEqual(s, 201, b)
        self.assertTrue(b["payment_url"])
        self.assertNotEqual(b.get("modo_pagamento"), "in_struttura")

    def test_a_ritenuta_accesa_l_online_si_riapre(self):
        self.assertTrue(self.sys.ritenuta.imposta(True, motivo="collaudo", chi="test"))
        s, q = self._preventivo()
        self.assertIs(q["solo_in_struttura"], False)
        s, b = self._prenota(q["quote_token"])
        self.assertEqual(s, 201, b)

    def test_a_ritenuta_accesa_non_serve_sapere_chi_e_l_host(self):
        """Regola sospesa: un archivio che inciampa non deve togliere la casa dalla vendita."""
        self.assertTrue(self.sys.ritenuta.imposta(True, motivo="collaudo", chi="test"))
        with mock.patch.object(self.sys.catalogo, "host_di_alloggio",
                               side_effect=sqlite3.OperationalError("database is locked")):
            self.assertIs(self.r._online_vietato("casa"), False)

    def test_se_il_registro_non_risponde_la_porta_resta_chiusa(self):
        self._societa()
        gettone = self._gettone()
        with mock.patch.object(self.sys.registro_host, "info_host",
                               side_effect=OSError("disco")), \
                self.assertLogs("core_auto.server", level="ERROR") as reg:
            risposta = self._prenota(gettone)
        self._niente_e_successo(risposta)
        righe = [r for r in reg.records if "host_non_leggibile" in r.getMessage()]
        self.assertTrue(righe, reg.output)
        self.assertTrue(righe[0].exc_info, "la riga non dice quale guasto e' stato")
        self.assertIs(righe[0].exc_info[0], OSError)


class TestInStrutturaPrenotaEMaiOnlineDiRiserva(_Banco):
    def test_in_struttura_prenota(self):
        s, b = self._prenota(self._gettone(), "in_struttura")
        self.assertEqual(s, 201, b)
        self.assertEqual(b["modo_pagamento"], "in_struttura")
        self.assertTrue(b["payment_url"])

    def test_se_l_anticipo_non_nasce_non_si_ricade_sull_online(self):
        gettone = self._gettone()
        banco._FAIL_ANTICIPO[0] = True
        chiuse = []
        with mock.patch.object(self.sys.stripe, "chiudi_sessione", side_effect=chiuse.append):
            s, b = self._prenota(gettone, "in_struttura")
        self.assertEqual(s, 503, b)
        self.assertNotIn("payment_url", b)
        self.assertEqual(self._unita_libere(), 5, "la stanza doveva tornare libera")
        self.assertEqual(self.sys.pagamenti_pendenti.idem_keys(), set())
        self.assertEqual(len(chiuse), 1, "la pagina del totale online doveva essere chiusa")

    def test_con_la_partita_iva_valida_la_riserva_online_resta(self):
        """Il contrario: per chi puo' incassare online un intoppo non perde la prenotazione."""
        self._societa()
        gettone = self._gettone()
        banco._FAIL_ANTICIPO[0] = True
        s, b = self._prenota(gettone, "in_struttura")
        self.assertEqual(s, 201, b)
        self.assertTrue(b["payment_url"])


class TestSuRichiesta(_Banco):
    def test_una_richiesta_si_paga_solo_online_quindi_il_privato_non_la_riceve(self):
        gettone = self._gettone()
        self._cambia_casa(modalita_prenotazione="su_richiesta")
        for modo in ("", "in_struttura"):
            with self.subTest(modo=modo):
                self._niente_e_successo(self._prenota(gettone, modo))

    def test_l_approvazione_di_una_richiesta_gia_arrivata_non_crea_una_pagina_online(self):
        """La richiesta e' nata quando la partita IVA valeva; all'approvazione non vale piu'."""
        self._societa()
        self._cambia_casa(modalita_prenotazione="su_richiesta")
        s, b = self._prenota(self._gettone())
        self.assertEqual((s, b["stato"]), (201, "in_attesa_host"), b)
        self._societa("non_valida")
        del banco._BODIES[:]
        s, c = self.g("POST", "/api/host/richieste/approva", {"riferimento": b["riferimento"]},
                      {"X-Host-Token": self.tok})
        self.assertEqual((s, c.get("errore")), (409, "solo_in_struttura"), c)
        self.assertEqual(banco._BODIES, [], "l'approvazione ha aperto una pagina online")
        self.assertEqual(self.sys.pagamenti_pendenti.info(b["riferimento"])["stato"],
                         "in_attesa_host")

    def test_anche_dal_pulsante_dell_email_e_la_pagina_dice_il_motivo_vero(self):
        """Senza una frase sua il rifiuto diventava «Link non valido»: falso, il link e' buono."""
        self._societa()
        self._cambia_casa(modalita_prenotazione="su_richiesta")
        s, b = self._prenota(self._gettone())
        self.assertEqual((s, b["stato"]), (201, "in_attesa_host"), b)
        self._societa("non_valida")
        del banco._BODIES[:]
        router = self.r
        gettone = router._link_azione(b["riferimento"], self.hid, "approva").split("t=", 1)[1]
        esito = router._azione_richiesta(unquote(gettone))
        self.assertEqual((esito["ok"], esito.get("motivo")), (False, "solo_in_struttura"), esito)
        self.assertEqual(banco._BODIES, [], "il pulsante ha aperto una pagina online")
        pagina = pagina_azione_html(esito)
        self.assertNotIn("Link non valido", pagina)
        self.assertIn("partita IVA", pagina)
        self.assertIn("in struttura", pagina)


class TestIlPreventivoLoDicePrima(_Banco):
    def test_la_casa_del_privato_si_paga_solo_in_struttura(self):
        s, q = self._preventivo()
        self.assertEqual(s, 200, q)
        self.assertIs(q["solo_in_struttura"], True)
        self.assertTrue(q["paga_in_struttura"]["accettato"])

    def test_se_nessuno_la_puo_prenotare_niente_prezzo(self):
        for campi in ({"paga_in_struttura": False}, {"modalita_prenotazione": "su_richiesta"}):
            with self.subTest(campi=campi):
                self._cambia_casa(**campi)
                s, q = self._preventivo()
                self.assertEqual((s, q), (409, {"errore": "casa_non_prenotabile"}))

    def test_la_ricerca_non_promette_la_cancellazione_gratuita(self):
        """In struttura l'anticipo non torna: scritta sulla scheda, «cancellazione gratuita» faceva
        perdere soldi a chi si fidava (visto nel browser il 27/12)."""
        def leggi(rotta, **filtri):
            s, r = self.r.gestisci("GET", rotta, filtri, None, {})
            self.assertEqual(200, s, r)
            return r

        def visto():
            tutte = leggi("/api/catalogo", citta="Roma")["risultati"]
            gratuite = leggi("/api/catalogo", citta="Roma", solo_gratuita="1")["risultati"]
            return ([(c["slug"], c["cancellazione_gratuita"]) for c in tutte],
                    [c["slug"] for c in gratuite],
                    leggi("/api/catalogo/casa").get("solo_in_struttura"))
        self.assertEqual(([("casa", False)], [], True), visto())
        self._societa()
        self.assertEqual(([("casa", True)], ["casa"], False), visto())

    def test_l_host_lo_sa_appena_salva(self):
        def salva(**campi):
            s, r = self.g("POST", "/api/host/pubblica",
                          dict({"slug": "casa", "titolo": "Casa", "citta": "Roma", "paese": "IT",
                                "cin": "IT012034B4ABC1DEFG", "prezzo_notte_cents": 30000,
                                "capacita": 4}, **campi), {"X-Host-Token": self.tok})
            self.assertEqual(s, 201, r)
            return r["prenotabile"]
        self.assertIs(salva(paga_in_struttura=True), True)
        self.assertIs(salva(paga_in_struttura=False), False)
        self.assertIs(salva(paga_in_struttura=True, modalita_prenotazione="su_richiesta"), False)
        self._societa()
        self.assertIs(salva(paga_in_struttura=False), True)


    def test_l_agente_ia_riceve_lo_stesso_preventivo_del_sito(self):
        """Porta 3 (27/12): l'agente andava dritto al motore, senza la regola."""
        def agente():
            s, r = self.g("POST", "/api/mcp", {
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "ottieni_preventivo", "arguments": {
                    "alloggio_id": "casa", "check_in": self.ci, "check_out": self.co,
                    "party": 2}}})
            self.assertEqual((s, r["id"]), (200, 7), r)
            corpo = r["result"]["structuredContent"]
            self.assertEqual(json.loads(r["result"]["content"][0]["text"]), corpo)
            return r["result"]["isError"], corpo
        errore, corpo = agente()
        self.assertFalse(errore, corpo)
        self.assertIs(corpo["solo_in_struttura"], True)
        self.assertTrue(corpo["paga_in_struttura"]["accettato"])
        self.assertTrue(corpo["quote_token"])
        self._cambia_casa(paga_in_struttura=False)
        self.assertEqual(agente(), (True, {"errore": "casa_non_prenotabile"}))

    def test_l_host_legge_nei_dati_fiscali_se_incassa_online_e_l_admin_di_chi_e_il_numero(self):
        esiti = {"IT00000000002": "valida", "IT00000000003": "errore"}
        self.sys.vies = lambda numero, paese: {"esito": esiti[numero], "prova": "W",
                                               "nome": "ALTRA DITTA SPA"}

        def salva(numero, tipo):
            s, r = self.g("POST", "/api/host/dati_fiscali",
                          {"partita_iva": numero, "tipo_soggetto": tipo},
                          {"X-Host-Token": self.tok})
            self.assertEqual(s, 200, r)
            s, r = self.g("GET", "/api/host/dac7_stato", None, {"X-Host-Token": self.tok})
            self.assertEqual(s, 200, r)
            return r["solo_in_struttura"]
        self.assertIs(salva("IT00000000002", "individuo"), True)
        self.assertIs(salva("IT00000000002", "societa"), False)
        s, r = self.r.gestisci("GET", "/api/admin/verifiche/dettaglio", {"host_id": self.hid},
                               None, {"X-Admin-Key": "ak"})
        self.assertEqual((s, r["vies"]), (200, {"esito": "valida", "nome": "ALTRA DITTA SPA"}))
        self.assertIs(salva("IT00000000003", "societa"), True)


class TestIlBonificoRiguardaLaRegola(banco._BancoSoldiStruttura):
    """Porta 3 (27/12): a `ritenuta` spenta nessuno riguardava la regola al bonifico. Chi perde la
    partita IVA dopo la prenotazione riceveva il canone intero, senza ritenuta."""
    TARIFFA = {"psp_bps": 0, "privati_solo_struttura": True}

    def setUp(self):
        super().setUp()
        self._esito("valida")
        # senza questa risposta i debiti non si riscuotono: «un bonifico e' forse gia' partito»
        self.connect.bonifico_di = lambda _acct, rif: {
            "ok": True, "bonifico": {"id": "tr", "stornato_tutto": False}
            if rif in [x[3] for x in self.connect.bonifici] else None}

    def _esito(self, esito):
        reg = self.sys.registro_host
        self.assertTrue(reg.imposta_dati_fiscali(
            self.hid, {"partita_iva": PIVA, "tipo_soggetto": "societa"}))
        self.assertTrue(reg.registra_verifica_piva(self.hid, PIVA, esito))

    def _pagata_online(self, slug="cento", giorni=5):
        ci, co = self._dates(giorni, 1)
        s, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2})
        s, b = self.g("POST", "/api/concierge/book", {
            "quote_token": q["quote_token"], "email": "cli@ps.it"})
        self.assertEqual(s, 201, b)
        rif = b["riferimento"]
        self.assertEqual(self._wh(rif)[0], 200)
        minori = self.sys.payout.info(rif)["minori"]
        self.assertGreater(minori, 0)
        return rif, minori

    def test_senza_partita_iva_il_canone_online_aspetta_e_poi_riparte_intero(self):
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        with self.assertLogs("core_auto.server", level="WARNING") as reg:
            self.r._trasferisci_all_host(rif, minori)
        self.assertEqual(self.connect.bonifici, [])
        # un avviso e non un allarme: il giro orario lo riscrive ogni ora, e di un bonifico fermo da
        # giorni grida gia' il Guardiano
        self.assertEqual([r.levelname for r in reg.records if "host_non_impresa" in r.getMessage()],
                         ["WARNING"])
        self.assertEqual(self.sys.payout.info(rif)["minori"], minori)
        self._esito("valida")
        self.r._trasferisci_all_host(rif, minori)
        self.assertEqual([(x[1], x[3]) for x in self.connect.bonifici], [(minori, rif)])

    def test_per_chi_resta_privato_se_ne_esce_con_la_ritenuta_e_nemmeno_a_mano_senza(self):
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        self.assertNotEqual(self.r._trasferisci_all_host(rif, minori, a_mano=True), "")
        self.assertEqual(self.sys.payout.info(rif)["minori"], minori)
        self.sys.ritenuta.imposta(True, motivo="prova", chi="prova")
        self.r._trasferisci_all_host(rif, minori)
        self.r._trasferisci_all_host(rif, minori)
        # la casa «cento» costa 100,00 a notte: 21,00 all'Erario, una volta sola
        self.assertEqual([(x[1], x[3]) for x in self.connect.bonifici], [(minori - 2100, rif)])

    def test_la_penale_in_struttura_va_all_host_anche_senza_partita_iva(self):
        self._esito("non_valida")
        b, _c = self._cancellata()
        self._giro(8)
        self.assertEqual([x[3] for x in self.connect.bonifici], [b["riferimento"]])

    def test_col_corpo_rotto_il_bonifico_resta_fermo_con_un_allarme_e_gli_altri_partono(self):
        """Porta 3 (28/12): col corpo della prenotazione illeggibile l'errore usciva dalla regola e
        restava solo un avviso generico, che il Guardiano non legge: il bonifico fermo non lo
        sapeva nessuno."""
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        b, _c = self._cancellata(giorni=8)
        con = sqlite3.connect(os.path.join(self.dir, "p.db"))
        with con:
            con.execute("UPDATE pendenti SET corpo_json='{rotto' WHERE riferimento=?", (rif,))
        con.close()
        self.sys.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400)
        # DUE difese in fila, ognuna provata da sola: il conto rifatto alla porta (voce 457: senza il
        # corpo il dovuto non torna con l'incassato) e, tolto quello, la regola, che dice la causa
        for freno, riga, con_la_causa in (
                (self.r._conti_fermi, "BONIFICO FERMATO DAL FRENO | ", False),
                (lambda *_a: "", "BONIFICO FERMATO | codice: corpo_illeggibile", True)):
            with self.subTest(riga=riga), mock.patch.object(self.r, "_conti_fermi", freno):
                with self.assertLogs("core_auto.server", level="ERROR") as reg:
                    self._giro(8)
                self.assertTrue(any(r.getMessage().startswith(riga) and rif in r.getMessage()
                                    and bool(r.exc_info) is con_la_causa for r in reg.records),
                                reg.output)
                self.r._trasferisci_all_host(rif, minori, a_mano=True)       # nemmeno a mano
                self.assertEqual(self.sys.payout.info(rif)["minori"], minori)
                self.assertEqual(self.sys.payout.stato_di(rif), "maturato")
                self.assertEqual([x[3] for x in self.connect.bonifici], [b["riferimento"]])

    def test_una_prenotazione_in_struttura_non_si_ferma_nemmeno_fuori_dalla_penale(self):
        """Lo stato costruito a mano (D19): il canone in struttura non passa da noi."""
        rif, _minori = self._pagata_online()
        self._esito("non_valida")
        rec = dict(self.sys.pagamenti_pendenti.info(rif))
        info = self.sys.registro_host.info_host(self.hid)
        self.assertIs(self.r._opera_ritenuta(rif, rec, self.hid, info, False), False)
        # corpo rotto: ferma da sola, senza contare sulle guardie che vengono dopo
        self.assertIs(self.r._opera_ritenuta(rif, dict(rec, corpo_json="{rotto"), self.hid, info,
                                             False), False)
        rec["corpo_json"] = json.dumps(dict(json.loads(rec["corpo_json"]),
                                            modo_pagamento="in_struttura"))
        self.assertIs(self.r._opera_ritenuta(rif, rec, self.hid, info, False), True)

    def test_con_la_regola_spenta_il_bonifico_parte_come_prima(self):
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        spenta = dataclasses.replace(self.sys.config, privati_solo_struttura=False)
        with mock.patch.object(self.sys, "config", spenta):
            self.r._trasferisci_all_host(rif, minori)
        self.assertEqual([x[3] for x in self.connect.bonifici], [rif])

    # ── un debito dell'host non si prende da un canone che aspetta la ritenuta (28/12) ──
    def _ritenuta(self, accesa):
        self.sys.ritenuta.imposta(accesa, motivo="prova", chi="prova")

    def _debito(self, cents):
        """Una penale vecchia rimasta tutta scoperta, con la sua nota: il debito si rifa' da li'."""
        class _NessunBonifico:
            def elenca(self, *a, **k):
                return []
        self.sys.finanza.processa_penale(riferimento="rif-vecchio", host_id=self.hid,
                                         penale_cents=cents, valuta="EUR",
                                         payout=_NessunBonifico())

    def _aperti(self):
        return [d["residuo_cents"] for d in self.sys.finanza.debiti_host(self.hid, stato="aperto")]

    def _ritenute(self, rif):
        return [m["importo_cents"] for m in self.sys.finanza.movimenti(rif) if m["tipo"] == "ritenuta"]

    def test_il_bonifico_di_una_penale_non_riscuote_dal_canone_fermo(self):
        """Trovato dall'altra chat: il debito si mangiava il canone fermo, e a ritenuta accesa non
        restava capienza per i 21,00 (o non restava la riga, e nessuno lo diceva)."""
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        b, _c = self._cancellata(giorni=8)
        self.sys.garanzia.auto_rilascia(ora_ts=int(time.time()) + 40 * 86400)
        self.r._matura_penali_struttura(ora_ts=int(time.time()) + 8 * 86400)
        self._debito(self.sys.payout.info(b["riferimento"])["minori"] + 3000)
        self._giro(8)
        self.assertEqual(((self.sys.payout.info(rif) or {}).get("minori"), self._aperti()),
                         (minori, [3000]))
        self._ritenuta(True)
        self.r._trasferisci_all_host(rif, minori)
        # la casa «cento» costa 100,00 a notte: 21,00 all'Erario, poi il debito, il resto all'host
        self.assertEqual((self._ritenute(rif), self._aperti()), ([2100], []))
        self.assertEqual([(x[1], x[3]) for x in self.connect.bonifici], [(minori - 2100 - 3000, rif)])

    def test_nemmeno_l_host_che_cancella_un_altra_prenotazione(self):
        rif, minori = self._pagata_online()
        altra, _m = self._pagata_online(giorni=20)
        self._esito("non_valida")
        s, c = self.g("POST", "/api/host/cancella", {"riferimento": altra}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, c)
        self.assertGreater(c["penale_host_cents"], 0)
        self.assertEqual((self.sys.payout.info(rif)["minori"], self._aperti()),
                         (minori, [c["penale_host_cents"]]))

    def test_dal_bonifico_in_corso_si_riscuote_anche_dove_la_ritenuta_non_e_dovuta(self):
        """Una casa all'estero non ha ritenuta: il suo bonifico non deve far sparire il debito."""
        s, c = self.g("POST", "/api/host/pubblica", {
            "slug": "estera", "titolo": "Casa", "citta": "Paris", "paese": "FR", "capacita": 4,
            "prezzo_notte_cents": 10000, "politica_cancellazione": "rigida"},
            {"X-Host-Token": self.tok})
        self.assertEqual(s, 201, c)
        s, c = self.g("POST", "/api/host/disponibilita_range", {
            "alloggio_id": "estera", "da": self._dates(0)[0], "a": self._dates(40)[0],
            "unita_totali": 5, "prezzo_netto_cents": 10000}, {"X-Host-Token": self.tok})
        self.assertEqual(s, 200, c)
        rif, minori = self._pagata_online("estera")
        self._esito("non_valida")
        self._ritenuta(True)
        self._debito(3000)
        self.r._trasferisci_all_host(rif, minori)
        self.assertEqual((self._ritenute(rif), self._aperti()), ([], []))
        self.assertEqual([(x[1], x[3]) for x in self.connect.bonifici], [(minori - 3000, rif)])

    def test_si_salta_solo_il_canone_da_cui_la_ritenuta_puo_ancora_togliersi(self):
        rif, _minori = self._pagata_online()
        riga = self.sys.payout.elenca(self.hid, stato="maturato")[0]
        self.assertEqual(riga["prenotazione_id"], rif)

        def salta(regola=True, **pezzi):
            config = dataclasses.replace(self.sys.config, privati_solo_struttura=regola)
            with mock.patch.multiple(self.sys, config=config, **pezzi):
                return fase83_server._non_sono_dell_host(self.sys, riga)
        self.assertIs(salta(), False, "impresa confermata: niente ritenuta da aspettare")
        self._esito("non_valida")
        self.assertIs(salta(), True)
        self.assertIs(salta(regola=False), False, "regola e ritenuta spente: tutto come prima")
        self.assertIs(salta(regola=False, ritenuta=None), False)
        self._ritenuta(True)
        self.assertIs(salta(regola=False), True, "la ritenuta accesa basta da sola")
        self.assertTrue(self.sys.payout.trattieni_ritenuta(rif, 2100))
        self.assertIs(salta(), False, "la ritenuta e' gia' stata tolta")

    def test_a_ritenuta_gia_tolta_e_poi_spenta_il_resto_parte(self):
        """Stripe rifiuta il bonifico dopo la ritenuta, poi l'interruttore si spegne: i 21,00 li
        abbiamo gia', il resto e' dell'host."""
        rif, minori = self._pagata_online()
        self._esito("non_valida")
        self.assertTrue(self.sys.payout.trattieni_ritenuta(rif, 2100))
        self.r._trasferisci_all_host(rif, minori)
        self.assertEqual([(x[1], x[3]) for x in self.connect.bonifici], [(minori - 2100, rif)])


class TestIlBancoSenzaLaRegolaResta(banco._BancoPenaleStruttura):
    def test_spenta_nella_configurazione_non_cambia_niente(self):
        ci, co = self._dates(5, 2)
        s, q = self.g("POST", "/api/concierge/quote", {
            "alloggio_id": "casa", "check_in": ci, "check_out": co, "party": 2})
        self.assertIs(q["solo_in_struttura"], False)
        s, b = self.g("POST", "/api/concierge/book",
                      {"quote_token": q["quote_token"], "email": "cli@ps.it"})
        self.assertEqual(s, 201, b)


class TestLaProduzioneNasceChiusa(unittest.TestCase):
    def test_main_passa_la_regola_accesa_e_nessuna_variabile_la_spegne(self):
        import main_casavip
        presa = {}

        def finto(cfg):
            presa["cfg"] = cfg
            raise SystemExit("basta la configurazione")
        ambiente = {"SEGRETO_HMAC": "5a" * 32, "HOST_KEY": "h" * 40, "ADMIN_KEY": "a" * 40,
                    "PRIVATI_SOLO_STRUTTURA": "0"}
        with mock.patch.dict(os.environ, ambiente), \
                mock.patch.object(main_casavip, "crea_sistema", finto), \
                self.assertRaises(SystemExit):
            main_casavip.main()
        self.assertIs(presa["cfg"].privati_solo_struttura, True)


class TestLoDiconoIlContrattoELePagine(unittest.TestCase):
    @staticmethod
    def _leggi(nome):
        with open(os.path.join(QUI, "deploy", nome), encoding="utf-8") as f:
            return f.read()

    def test_il_contratto(self):
        for lingua, frasi in (
                ("it", ("un Host che non sia un'impresa con partita IVA validata",
                        "il relativo Payout e' sospeso finche'")),
                ("en", ("a Host that is not a business with a VAT number validated",
                        "the related Payout is suspended until"))):
            testo = " ".join(testo_contratto(lingua).split())
            for frase in frasi:
                self.assertIn(frase, testo)

    def test_i_codici_hanno_una_frase_in_ogni_lingua(self):
        js = self._leggi("app.js")
        for codice in ("solo_in_struttura", "casa_non_prenotabile"):
            self.assertEqual(len(re.findall(r"\b%s:['\"]" % codice, js)), len(LINGUE), codice)

    def test_le_frasi_nuove_ci_sono_in_ogni_lingua(self):
        for pagina, chiavi in (("index.html", ("ps_solo",)),
                               ("host.html", ("h_privati", "non_prenotabile", "fx_solo"))):
            testo = self._leggi(pagina)
            for chiave in chiavi:
                self.assertEqual(len(re.findall(r"\b%s:['\"]" % chiave, testo)), len(LINGUE),
                                 "%s in %s" % (chiave, pagina))

    def test_diventa_host_dice_a_chi_arrivano_i_soldi_online(self):
        """La pagina prometteva a tutti «i soldi arrivano sul tuo conto, zero attese»."""
        testo = self._leggi("diventa-host.html")
        frasi = re.findall(r'\bc3_p:"([^"]*)"', testo) + re.findall(
            r'data-i18n="c3_p">([^<]*)<', testo)
        self.assertEqual(len(frasi), len(LINGUE) + 1)
        for frase in frasi:
            self.assertRegex(frase, r"\bIVA\b|VAT|TVA|USt-IdNr|增值税号", frase)


if __name__ == "__main__":
    unittest.main()
