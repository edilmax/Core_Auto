"""
Test Fase 88 - Registro Host self-service.

Copre: registrazione (termini obbligatori, email/password validate, email unica), password
mai in chiaro + hash robusto, login (giusto/sbagliato/sospeso, niente leak utenti), token
firmato verificabile + scadenza + manomissione, sospensione invalida il token.
"""
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from fase59_concierge import FirmaQuote
from fase88_registro_host import (TTL_TOKEN_DEFAULT, RegistroHost, _ConnCondivisa,
                                  _hash_password, crea_registro_host)

SEG = b"0123456789abcdef0123456789abcdef"
# Il token di prova sta in una costante: passato come stringa letterale a un argomento chiamato
# `*_token` conta per bandit come segreto cablato (B106).
CANALE_LINE = "LINE-1"


class TestLaRISPOSTAVersoIlMondoEsternoDiceIlVero(unittest.TestCase):
    """`as_dict` e' cio' che il sito RESTITUISCE a chi si registra o entra: e' il confine fra
    il registro e il mondo. La mutazione ha rovesciato il suo `ok` e nessuno se n'e' accorto,
    perche' tutte le prove guardavano l'oggetto interno (`e.ok`) e mai la risposta vera.

    Un successo raccontato come fallimento manda via un host appena registrato; un fallimento
    raccontato come successo gli fa credere di essere dentro quando non lo e'. In entrambi i
    casi il registro sarebbe a posto e il cliente no.
    """

    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)

    def test_il_SUCCESSO_si_racconta_come_successo(self):
        e = self.reg.registra("nuovo@mail.it", "passwordlunga", accetta_termini=True)
        d = e.as_dict()
        self.assertIs(True, d["ok"], "una registrazione RIUSCITA viene raccontata come "
                                     "fallita: %r" % (d,))
        self.assertEqual(e.host_id, d["host_id"])
        self.assertEqual(e.token, d["token"])
        self.assertNotIn("errore", d, "un successo non deve portare un errore con se'")

    def test_il_FALLIMENTO_si_racconta_come_fallimento(self):
        e = self.reg.registra("x@y.it", "corta", accetta_termini=True)
        d = e.as_dict()
        self.assertIs(False, d["ok"], "un rifiuto viene raccontato come successo: %r" % (d,))
        self.assertTrue(d.get("errore"), "il rifiuto non dice perche'")
        self.assertNotIn("token", d,
                         "una risposta di FALLIMENTO porta con se' un gettone d'accesso")


class TestIlTEMPODiVitaDelGettoneNonSiAzzera(unittest.TestCase):
    """La durata del gettone d'accesso e' validata all'avvio: se il valore e' assurdo si
    ripiega sul valore di serie. La mutazione ha indebolito quel controllo in due modi e
    nessuno se n'e' accorto: con `>=` un `ttl=0` verrebbe accettato e ogni gettone nascerebbe
    GIA' SCADUTO -- nessuno riuscirebbe piu' a entrare, e il motivo sarebbe invisibile."""

    def test_un_ttl_ASSURDO_ripiega_sul_valore_di_serie(self):
        for cattivo in (0, -1, True, False, "3600", None, 3.5):
            reg = crea_registro_host(":memory:", SEG, ttl_token=cattivo)
            e = reg.registra("a@b.it", "passwordlunga", accetta_termini=True)
            self.assertTrue(e.ok)
            self.assertEqual(e.host_id, reg.verifica_token(e.token),
                             "con ttl_token=%r il gettone non vale: ogni host resterebbe "
                             "fuori dal proprio pannello" % (cattivo,))

    def test_un_ttl_VALIDO_viene_rispettato(self):
        reg = crea_registro_host(":memory:", SEG, ttl_token=7200)
        self.assertEqual(7200, reg._ttl, "un ttl valido e' stato scartato")


class TestLAntiRicicloNonPerdeIlSuoAPPIGLIOPiuForte(unittest.TestCase):
    """L'ANTI-RICICLO PROVATO SUI GUASTI, non solo sul caso felice.

    Scritto la mattina del 2026-07-31, la mutazione l'ha passato al setaccio la sera stessa e
    ha trovato che quasi nessuna delle sue condizioni era sorvegliata. Serve a impedire che un
    host si cancelli e si ri-iscriva per ripartire dal **-0% dei primi 90 giorni**: e' una
    protezione sui SOLDI, non un dettaglio.

    IL PIU' GRAVE: `for v in (extra or ())`. Rovesciando quell'`or` in `and`, l'elenco delle
    impronte EXTRA diventa sempre vuoto -- e le extra sono il **CIN della struttura**, cioe'
    l'unico identificativo che lo Stato rilascia e che un host **non puo' cambiare**. L'email
    si cambia in due minuti; il CIN no. Perdendolo, la protezione resta in piedi
    solo sulla carta: nessun errore, nessun log, e il primo furbo che si ri-iscrive con
    un'altra email riparte da zero.
    """

    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)

    def _riga(self, **campi):
        base = {"email": "h@mail.it", "telefono": "+393331112233",
                "codice_fiscale": "RSSMRA80A01H501U", "partita_iva": ""}
        base.update(campi)
        return base

    def test_il_CIN_finisce_DAVVERO_fra_le_impronte(self):
        senza = self.reg._impronte_di(self._riga())
        con_cin = self.reg._impronte_di(self._riga(), ("IT058091C2XXXXXXXX",))
        self.assertEqual(len(senza) + 1, len(con_cin),
                         "il CIN passato come identificativo EXTRA non e' stato impresso: "
                         "l'anti-riciclo perde l'unico appiglio che l'host non puo' cambiare")
        self.assertTrue(set(senza).issubset(set(con_cin)),
                        "le impronte del registro sono cambiate aggiungendo un extra")

    def test_piu_identificativi_extra_contano_TUTTI(self):
        r = self.reg._impronte_di(self._riga(), ("CIN-UNO", "CIN-DUE"))
        self.assertEqual(len(set(r)), len(r), "impronte duplicate")
        self.assertEqual(4, len(r), "attese 2 dal registro (il telefono non conta) + 2 extra, "
                                    "ottenute %d" % len(r))

    def test_i_valori_VUOTI_o_non_testuali_non_diventano_impronte(self):
        """Un'impronta di stringa vuota sarebbe la STESSA per tutti: un host qualunque
        risulterebbe «gia' visto» e si vedrebbe negare i 90 giorni che gli spettano.
        Negarli per sbaglio significa rubargli dei soldi."""
        pulite = self.reg._impronte_di(self._riga(partita_iva=""))
        sporche = self.reg._impronte_di(self._riga(partita_iva=""), ("", "   ", None, 12345))
        self.assertEqual(pulite, sporche,
                         "un valore vuoto o non testuale e' diventato un'impronta: due host "
                         "diversi risulterebbero la stessa persona")

    def test_deposita_impronte_RIFIUTA_un_host_id_non_valido(self):
        for cattivo in ("", None, 123, b"h_1"):
            self.assertEqual(0, self.reg.deposita_impronte(cattivo),
                             "host_id non valido accettato: %r" % (cattivo,))

    def test_deposita_impronte_su_host_INESISTENTE_non_inventa_nulla(self):
        self.assertEqual(0, self.reg.deposita_impronte("h_mai_esistito"))

    def test_il_deposito_e_IDEMPOTENTE(self):
        """Chiamarlo due volte non deve moltiplicare le impronte ne' spostare la data."""
        e = self.reg.registra("via@mail.it", "passwordlunga", accetta_termini=True,
                              telefono="+393334445566")
        primo = self.reg.deposita_impronte(e.host_id, extra=("CIN-X",))
        secondo = self.reg.deposita_impronte(e.host_id, extra=("CIN-X",))
        self.assertEqual(primo, secondo, "il secondo deposito conta un numero diverso")
        con = self.reg._apri()
        try:
            n = con.execute("SELECT COUNT(*) FROM host_impronte").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(primo, n, "le impronte si sono moltiplicate: %d righe per %d impronte"
                         % (n, primo))


class TestIlRipristinoPasswordRIFIUTADavvero(unittest.TestCase):
    """IL PUNTO PIU' PERICOLOSO TROVATO DALLA MUTAZIONE il 2026-07-31.

    `reset_password` e' il magic-link: chi lo attraversa **cambia la password di un host** ed
    entra nel suo pannello -- pagamenti, dati, incassi. E' la via classica per impadronirsi di
    un account.

    Il modulo ha 4 rifiuti in quella funzione (link non valido · link scaduto · password
    troppo corta · link gia' usato). La mutazione li ha rovesciati tutti e quattro in
    «accettato» e **nessun test se n'e' accorto**: nel file del registro non c'era una sola
    prova sul ripristino, e gli altri file che lo nominano provano solo il caso FELICE.
    Un rifiuto che nessuno verifica e' una porta che sembra chiusa.

    Il codice di produzione E' CORRETTO: qui si aggiungono le guardie che mancavano, piu' i
    due CONFINI (la scadenza e la lunghezza minima) che nessuno toccava.
    """

    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)
        self.e = self.reg.registra("host@mail.it", "passwordlunga", accetta_termini=True)
        self.assertTrue(self.e.ok)

    def _link(self):
        t = self.reg.token_reset_password("host@mail.it")
        self.assertTrue(t, "il magic-link non viene emesso: la prova non vale")
        return t

    def test_un_link_MANOMESSO_non_cambia_la_password(self):
        for cattivo in (self._link() + "x", "robaccia", "", None, 12345):
            e = self.reg.reset_password(cattivo, "nuovapasswordlunga")
            self.assertFalse(e.ok, "link manomesso ACCETTATO: %r" % (cattivo,))
            self.assertEqual("link_non_valido", e.errore)
        # e la password vecchia funziona ancora: nessun effetto collaterale
        self.assertTrue(self.reg.login("host@mail.it", "passwordlunga").ok)

    def test_un_link_di_ALTRO_TIPO_non_vale_come_ripristino(self):
        """Un gettone firmato da noi ma nato per un'altra cosa non deve aprire questa porta."""
        altro = self.reg._firma.codifica({"tipo": "quote", "host_id": self.e.host_id,
                                          "exp": 9999999999})
        esito = self.reg.reset_password(altro, "nuovapasswordlunga")
        self.assertFalse(esito.ok, "un gettone di tipo diverso ha cambiato la password")
        self.assertEqual("link_non_valido", esito.errore)

    def test_un_link_SCADUTO_non_cambia_la_password(self):
        orologio = {"t": 1_000_000}
        reg = crea_registro_host(":memory:", SEG, orologio=lambda: orologio["t"])
        reg.registra("a@b.it", "passwordlunga", accetta_termini=True)
        tok = reg.token_reset_password("a@b.it")
        orologio["t"] += 1801                       # il link dura 30 minuti
        esito = reg.reset_password(tok, "nuovapasswordlunga")
        self.assertFalse(esito.ok, "link SCADUTO accettato: la porta resta aperta per sempre")
        self.assertEqual("link_scaduto", esito.errore)
        self.assertTrue(reg.login("a@b.it", "passwordlunga").ok)

    def test_un_link_GIA_USATO_non_vale_una_seconda_volta(self):
        """SINGLE-USE: dentro il link c'e' l'impronta dell'hash attuale, quindi appena la
        password cambia il link diventa carta straccia. Se non fosse cosi', chiunque abbia
        visto quel link una volta potrebbe rientrare quando vuole."""
        tok = self._link()
        self.assertTrue(self.reg.reset_password(tok, "primanuovapassword").ok)
        esito = self.reg.reset_password(tok, "secondanuovapassword")
        self.assertFalse(esito.ok, "il magic-link e' stato riusato: NON e' single-use")
        self.assertEqual("link_non_valido", esito.errore)
        # e la password buona resta la prima nuova
        self.assertTrue(self.reg.login("host@mail.it", "primanuovapassword").ok)
        self.assertFalse(self.reg.login("host@mail.it", "secondanuovapassword").ok)

    def test_una_password_TROPPO_CORTA_viene_rifiutata_e_il_CONFINE_e_giusto(self):
        """Il minimo e' 8 caratteri: 7 no, 8 SI. Il mutante che stringeva il confine a 9
        e' sopravvissuto -- nessuno provava quel punto, e avrebbe rifiutato password
        legittime senza che nessuno capisse perche'."""
        esito = self.reg.reset_password(self._link(), "corta12")          # 7
        self.assertFalse(esito.ok, "password di 7 caratteri accettata")
        self.assertEqual("password_troppo_corta", esito.errore)
        for cattiva in (None, 12345678, b"ottobyte"):
            self.assertFalse(self.reg.reset_password(self._link(), cattiva).ok,
                             "password non testuale accettata: %r" % (cattiva,))
        self.assertTrue(self.reg.reset_password(self._link(), "otto1234").ok,
                        "password di 8 caratteri ESATTI rifiutata: il confine e' storto")

    def test_a_host_SOSPESO_non_si_emette_nemmeno_il_link(self):
        """Anti-enumerazione: a un host non attivo non si dice «non esiste», si tace --
        ma soprattutto non gli si apre una porta."""
        self.reg.sospendi(self.e.host_id) if hasattr(self.reg, "sospendi") else None
        con = self.reg._apri()
        con.execute("UPDATE host SET stato='sospeso' WHERE host_id=?", (self.e.host_id,))
        con.commit()
        con.close()
        self.assertIsNone(self.reg.token_reset_password("host@mail.it"),
                          "emesso un magic-link per un host SOSPESO")

    def test_un_link_IN_MANO_smette_di_valere_se_l_host_viene_SOSPESO(self):
        """IL CASO CHE MANCAVA, e resta il piu' pericoloso di tutti.

        Provare che a un host sospeso non si EMETTE il link non basta: bisogna provare che
        un link gia' consegnato smetta di funzionare. Lo scenario e' esattamente quello di
        un host bloccato per frode che rientra con un link vecchio, si rimette la password
        e si riprende il pannello -- pagamenti compresi.

        Il controllo di produzione c'e' (`stato != "attivo"` nella riga del rifiuto), ma
        nessuno lo verificava: il mutante che lo indebolisce era sopravvissuto anche alle
        cinque guardie nuove qui sopra.
        """
        tok = self._link()                      # link consegnato mentre l'host e' attivo
        con = self.reg._apri()
        con.execute("UPDATE host SET stato='sospeso' WHERE host_id=?", (self.e.host_id,))
        con.commit()
        con.close()
        esito = self.reg.reset_password(tok, "nuovapasswordlunga")
        self.assertFalse(esito.ok,
                         "un host SOSPESO ha cambiato la password con un link ricevuto "
                         "prima del blocco: rientra nel pannello e nei pagamenti")
        self.assertEqual("link_non_valido", esito.errore)

    def test_un_link_di_un_host_CANCELLATO_non_vale(self):
        """L'altra faccia: se la riga dell'host non c'e' piu', il link non deve aprire
        nulla (ne' esplodere in faccia a chi lo usa)."""
        tok = self._link()
        con = self.reg._apri()
        con.execute("DELETE FROM host WHERE host_id=?", (self.e.host_id,))
        con.commit()
        con.close()
        esito = self.reg.reset_password(tok, "nuovapasswordlunga")
        self.assertFalse(esito.ok, "link di un host CANCELLATO accettato")
        self.assertEqual("link_non_valido", esito.errore)

    def test_a_una_email_INESISTENTE_non_si_emette_il_link(self):
        self.assertIsNone(self.reg.token_reset_password("mai-vista@mail.it"))
        self.assertIsNone(self.reg.token_reset_password("non-e-una-email"))


class TestRegistrazione(unittest.TestCase):
    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)

    def test_registra_ok(self):
        e = self.reg.registra("Host@Mail.it", "passwordlunga", accetta_termini=True,
                              ragione_sociale="B&B Sole")
        self.assertTrue(e.ok)
        self.assertTrue(e.host_id.startswith("h_"))
        self.assertTrue(e.token)
        # il token identifica proprio quell'host
        self.assertEqual(self.reg.verifica_token(e.token), e.host_id)

    def test_termini_obbligatori(self):
        e = self.reg.registra("a@b.it", "passwordlunga", accetta_termini=False)
        self.assertFalse(e.ok)
        self.assertEqual(e.errore, "termini_non_accettati")

    def test_email_e_password_validate(self):
        self.assertEqual(self.reg.registra("non-email", "passwordlunga",
                                           accetta_termini=True).errore, "email_non_valida")
        self.assertEqual(self.reg.registra("a@b.it", "corta",
                                           accetta_termini=True).errore,
                         "password_troppo_corta")

    def test_email_unica(self):
        self.reg.registra("dup@b.it", "passwordlunga", accetta_termini=True)
        e = self.reg.registra("DUP@b.it", "altrapassword", accetta_termini=True)
        self.assertEqual(e.errore, "email_gia_registrata")    # case-insensitive

    def test_password_mai_in_chiaro(self):
        self.reg.registra("p@b.it", "segretissima", accetta_termini=True)
        con = self.reg._apri()
        try:
            row = con.execute("SELECT pw_hash, salt FROM host WHERE email='p@b.it'"
                              ).fetchone()
        finally:
            con.close()
        self.assertNotIn("segretissima", row["pw_hash"])
        self.assertEqual(len(row["pw_hash"]), 64)             # sha256 hex
        # l'hash dipende dal salt: due salt diversi -> hash diversi
        self.assertNotEqual(_hash_password("x", b"a" * 16), _hash_password("x", b"b" * 16))

    # ── ORDINE DEL FONDATORE 10/11: telefono in formato internazionale (E.164) ──────
    def _telefono_salvato(self, email):
        con = self.reg._apri()
        try:
            return con.execute("SELECT telefono FROM host WHERE email=?",
                               (email,)).fetchone()["telefono"]
        finally:
            con.close()

    def test_il_telefono_si_salva_in_formato_internazionale(self):
        for i, (scritto, atteso) in enumerate((("+39 333 123 4567", "+393331234567"),
                                               ("0039-333-123-4567", "+393331234567"),
                                               ("+1 (415) 555.0123", "+14155550123"),
                                               (" +6681234567 ", "+6681234567"))):
            email = "tel%d@b.it" % i
            e = self.reg.registra(email, "passwordlunga", accetta_termini=True,
                                  telefono=scritto)
            self.assertTrue(e.ok, (scritto, e.errore))
            self.assertEqual(self._telefono_salvato(email), atteso, scritto)

    def test_un_telefono_senza_prefisso_o_sbagliato_si_rifiuta(self):
        for cattivo in ("3331234567", "+39 abc 1234", "+0391234567", "+3912",
                        "+3933312345678901", "++393331234567", "+39 333 123 4567 int 2"):
            e = self.reg.registra("x@b.it", "passwordlunga", accetta_termini=True,
                                  telefono=cattivo)
            self.assertFalse(e.ok, cattivo)
            self.assertEqual(e.errore, "telefono_non_valido", cattivo)

    def test_il_telefono_resta_facoltativo(self):
        e = self.reg.registra("vuoto@b.it", "passwordlunga", accetta_termini=True,
                              telefono="   ")
        self.assertTrue(e.ok, e.errore)
        self.assertEqual(self._telefono_salvato("vuoto@b.it"), "")


class TestRegistrazioneDalSitoTelefono(unittest.TestCase):
    """Il cablaggio fino alla rotta: il sito risponde 422 col codice che la pagina traduce."""

    def setUp(self):
        import json
        import shutil
        import tempfile
        from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema
        from fase83_server import crea_router
        from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
        self.json = json
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        d = self.dir
        self.r = crea_router(crea_sistema(ConfigCasaVIP(
            abilitato=True, segreto_hmac=b"S" * 32, con_registrazione_host=True,
            db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db",
            db_registro_host=f"{d}/r.db", db_accettazioni=f"{d}/a.db")),
            host_key="hk", base_url="https://bookinvip.com")
        self.base = {"password": "password1", "accetta_termini": True,
                     "accetta_clausole": True, "accetta_privacy": True,
                     "doc_sha256": doc_sha256(), "versione": CONTRATTO_HOST_VERSIONE}

    def _registra(self, email, telefono):
        corpo = dict(self.base, email=email, telefono=telefono)
        return self.r.gestisci("POST", "/api/host/registrazione", {},
                               self.json.dumps(corpo), {})

    def test_telefono_senza_prefisso_422(self):
        s, c = self._registra("t1@b.it", "333 1234567")
        self.assertEqual((s, c.get("errore")), (422, "telefono_non_valido"), c)

    def test_telefono_con_prefisso_201(self):
        s, c = self._registra("t2@b.it", "+39 333 1234567")
        self.assertEqual(s, 201, c)


class TestLogin(unittest.TestCase):
    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)
        self.reg.registra("host@b.it", "passwordlunga", accetta_termini=True)

    def test_login_ok(self):
        e = self.reg.login("HOST@b.it", "passwordlunga")
        self.assertTrue(e.ok)
        self.assertTrue(self.reg.verifica_token(e.token))

    def test_login_password_errata(self):
        self.assertEqual(self.reg.login("host@b.it", "sbagliata").errore,
                         "credenziali_non_valide")

    def test_login_utente_inesistente(self):
        # stesso messaggio dell'errore password: niente enumerazione utenti
        self.assertEqual(self.reg.login("nessuno@b.it", "x").errore,
                         "credenziali_non_valide")

    def test_sospensione(self):
        e = self.reg.login("host@b.it", "passwordlunga")
        self.assertTrue(self.reg.imposta_stato(e.host_id, "sospeso"))
        self.assertEqual(self.reg.login("host@b.it", "passwordlunga").errore,
                         "account_sospeso")
        self.assertIsNone(self.reg.verifica_token(e.token))   # token non vale più


class TestToken(unittest.TestCase):
    def test_token_manomesso(self):
        reg = crea_registro_host(":memory:", SEG)
        self.assertIsNone(reg.verifica_token("falso.token"))
        self.assertIsNone(reg.verifica_token(""))
        self.assertIsNone(reg.verifica_token(None))

    def test_token_scaduto(self):
        t = {"v": 1000}
        reg = crea_registro_host(":memory:", SEG, orologio=lambda: t["v"], ttl_token=10)
        e = reg.registra("a@b.it", "passwordlunga", accetta_termini=True)
        self.assertTrue(reg.verifica_token(e.token))
        t["v"] = 2000                                          # ben oltre la scadenza
        self.assertIsNone(reg.verifica_token(e.token))

    def test_token_di_altro_segreto(self):
        e = crea_registro_host(":memory:", SEG).registra("a@b.it", "passwordlunga",
                                                         accetta_termini=True)
        altro = crea_registro_host(":memory:", b"X" * 32)
        self.assertIsNone(altro.verifica_token(e.token))       # firma di un altro segreto


class TestPromozioneNonSiRicicla(unittest.TestCase):
    """CHI SI CANCELLA E TORNA VIENE RICONOSCIUTO: la sua data d'iscrizione e' quella vera.

    La cancellazione totale (fase156) fa DELETE e non lasciava tracce: bastava farsi
    cancellare e ri-registrarsi per ripartire da capo, e nessuno se ne sarebbe accorto.
    Dalla voce 322 la commissione guarda la prima casa online e il posto, che passano dalle
    stesse impronte (`TestIPostiDelloZeroSonoContati`); qui si prova la data d'iscrizione.

    Ora, PRIMA di cancellare, restano SOLO IMPRONTE IRREVERSIBILI (HMAC con la nostra
    chiave) di email, codice fiscale, P.IVA e CIN degli annunci -- MAI i dati.
    Dall'impronta non si risale a niente e non si puo' contattare nessuno; serve solo a
    riconoscere che quella struttura e' gia' stata da noi.

    L'email si cambia in dieci secondi. CODICE FISCALE e CIN no: quelli li
    rilascia lo Stato. Per questo sono le chiavi che contano davvero.

    ⚠️ E la direzione OPPOSTA vale quanto l'altra: un host DAVVERO NUOVO deve partire da
    oggi. Riconoscerlo per sbaglio significherebbe RUBARGLI dei soldi -- stesso peso
    di un falso allarme.
    """

    def setUp(self):
        self.reg = crea_registro_host(":memory:", SEG)

    def _nato(self, host_id):
        """`info_host` non espone `creato_ts`: si legge qui, senza aggiungere un metodo alla
        produzione solo per rendere provabile il test."""
        con = self.reg._apri()
        try:
            r = con.execute("SELECT creato_ts FROM host WHERE host_id=?", (host_id,)).fetchone()
        finally:
            con.close()
        self.assertIsNotNone(r, "host %s non trovato" % host_id)
        return int(r[0])

    def _invecchia(self, host_id, giorni):
        """Sposta indietro la data d'iscrizione. Si fa QUI, con una UPDATE nel test: non si
        aggiunge un metodo alla produzione solo per rendere provabile un test."""
        con = self.reg._apri()
        try:
            with con:
                con.execute("UPDATE host SET creato_ts=creato_ts-? WHERE host_id=?",
                            (int(giorni) * 86400, host_id))
        finally:
            con.close()

    def test_stessa_email_dopo_la_cancellazione_NON_azzera_l_anzianita(self):
        e1 = self.reg.registra("furbo@x.it", "passwordlunga", accetta_termini=True,
                               telefono="+39 333 1234567")
        self._invecchia(e1.host_id, 200)                 # host di 200 giorni
        vecchio = self._nato(e1.host_id)

        self.assertGreater(self.reg.deposita_impronte(e1.host_id), 0, "impronte non depositate")
        self.reg.cancella_host(e1.host_id)

        e2 = self.reg.registra("furbo@x.it", "passwordlunga", accetta_termini=True)
        self.assertTrue(e2.ok, e2.errore)
        self.assertEqual(self._nato(e2.host_id), vecchio,
                         "la promozione si e' riciclata: l'anzianita' e' ripartita da zero")

    def test_un_host_DAVVERO_NUOVO_ha_i_suoi_90_giorni(self):
        """Prova di rimozione: nessun falso riconoscimento, o gli rubiamo la promozione."""
        e1 = self.reg.registra("vecchio@x.it", "passwordlunga", accetta_termini=True,
                               telefono="+39 333 1111111")
        self.reg.deposita_impronte(e1.host_id)
        self.reg.cancella_host(e1.host_id)

        import time as _t
        e2 = self.reg.registra("nuovo@x.it", "passwordlunga", accetta_termini=True,
                               telefono="+39 333 2222222")      # nessun legame col primo
        self.assertGreaterEqual(self._nato(e2.host_id), int(_t.time()) - 5,
                                "a un host NUOVO abbiamo rubato i 90 giorni di promozione")

    def test_le_impronte_non_contengono_i_dati(self):
        """Si conservano IMPRONTE, non dati: nella tabella non dev'esserci nulla di leggibile."""
        e1 = self.reg.registra("chiaro@x.it", "passwordlunga", accetta_termini=True,
                               telefono="+39 333 4444444")
        self.reg.deposita_impronte(e1.host_id)
        con = self.reg._apri()
        try:
            righe = con.execute("SELECT impronta FROM host_impronte").fetchall()
        finally:
            con.close()
        tutto = " ".join(str(r[0]) for r in righe)
        self.assertGreater(len(righe), 0, "nessuna impronta depositata")
        self.assertNotIn("chiaro@x.it", tutto, "l'email e' conservata IN CHIARO")
        self.assertNotIn("4444444", tutto, "il telefono e' conservato IN CHIARO")


# ═══════════════════════════════════════════════════════════════════════════════════════
# I 52 PUNTI SOPRAVVISSUTI DELLA NOTTE FRA IL 6 E IL 7 SETTEMBRE 2026 (Giudice, Blocco 7)
# ═══════════════════════════════════════════════════════════════════════════════════════

LOGGER_REGISTRO = "core_auto.registro_host"


class _Orecchio(logging.Handler):
    """Raccoglie i record del registro: serve a pretendere il SILENZIO (nessun ERROR
    quando l'ingresso e' semplicemente non valido) oltre che il grido."""

    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _ConnEsplosiva:
    """Involucro della connessione VERA che si rompe sulla prima istruzione che contiene
    `parola` (sqlite3.OperationalError), oppure -- se `cursore` e' dato -- risponde con
    quel cursore finto invece di eseguirla. Tutto il resto passa alla connessione vera.
    E' il modo di costruire A MANO lo stato «archivio rotto a meta' operazione» (D19),
    cosi' i rami `except` del modulo vengono attraversati davvero, uno per uno."""

    def __init__(self, con, parola, cursore=None):
        object.__setattr__(self, "_con", con)
        object.__setattr__(self, "_parola", parola)
        object.__setattr__(self, "_cursore", cursore)

    def execute(self, sql, *a, **k):
        if self._parola in str(sql):
            if self._cursore is not None:
                return self._cursore
            raise sqlite3.OperationalError("archivio rotto dal test su: " + self._parola)
        return self._con.execute(sql, *a, **k)

    def close(self):
        pass

    def __enter__(self):
        return self._con.__enter__()

    def __exit__(self, *a):
        return self._con.__exit__(*a)

    def __getattr__(self, name):
        return getattr(self._con, name)

    def __setattr__(self, name, value):
        setattr(self._con, name, value)


class _CursoreSenzaConteggio:
    """Un cursore che non sa quante righe ha toccato (rowcount -1: e' cio' che sqlite3
    risponde per le istruzioni che non sono DML). Non capita su una DELETE vera: si
    costruisce a mano per attraversare il ramo difensivo di `cancella_host`."""
    rowcount = -1


class TestI52PuntiSopravvissutiDellaNotteDel7Settembre(unittest.TestCase):
    """Il Giudice della notte fra il 6 e il 7 settembre 2026 (giudice_notte_blocchi_4_7) ha
    trovato 52 punti di questo modulo in cui il guasto passa e i test restano verdi.
    Qui c'e' UNA guardia per punto, col numero di riga nel nome, ognuna vista ROSSA col
    mutante iniettato con l'editor e poi ripristino byte-identico.

    Le famiglie:
      · `EsitoHost(False, ...)` -> `True`: i rifiuti che i vecchi test guardavano solo dal
        MOTIVO (`.errore`) e mai dall'ESITO (`.ok`): un rifiuto raccontato come successo;
      · `exc_info=True` -> `False`: il ramo `except` grida ma senza la traccia, cioe' un
        guasto senza nome nel registro (regola ferrea 9); la guardia pretende la TUPLA
        del tipo giusto, non «non e' nullo»;
      · `isinstance(x, str) and x` -> `or`: un ingresso non valido che finisce lo stesso
        nell'archivio: qui si pretende che l'archivio NON venga nemmeno aperto;
      · `r["campo"] or ""` -> `and`: il pannello host restituisce campi VUOTI al posto dei
        dati veri;
      · i confini (`>=`/`<`) e gli `or` delle scadenze, provati sul secondo esatto.
    """

    def setUp(self):
        self.orologio = {"t": 1_000_000}
        self.reg = crea_registro_host(":memory:", SEG, orologio=lambda: self.orologio["t"])

    # ── attrezzi ────────────────────────────────────────────────────────────────────
    def _reale(self, reg):
        """La connessione VERA sotto l'involucro condiviso della modalita' :memory:."""
        return reg._conn_factory()._con

    def _rompi(self, reg, parola, cursore=None):
        reale = self._reale(reg)
        reg._conn_factory = lambda: _ConnEsplosiva(reale, parola, cursore)

    def _conta_aperture(self, reg):
        fabbrica = reg._conn_factory
        conto = {"n": 0}

        def contata():
            conto["n"] += 1
            return fabbrica()
        reg._conn_factory = contata
        return conto

    def _ascolta(self):
        orecchio = _Orecchio()
        logging.getLogger(LOGGER_REGISTRO).addHandler(orecchio)
        self.addCleanup(logging.getLogger(LOGGER_REGISTRO).removeHandler, orecchio)
        return orecchio

    def _nato(self, reg, host_id):
        con = reg._apri()
        try:
            r = con.execute("SELECT creato_ts FROM host WHERE host_id=?", (host_id,)).fetchone()
        finally:
            con.close()
        self.assertIsNotNone(r, "host %s non trovato" % host_id)
        return int(r[0])

    def _pw_hash(self, reg, host_id):
        con = reg._apri()
        try:
            r = con.execute("SELECT pw_hash FROM host WHERE host_id=?", (host_id,)).fetchone()
        finally:
            con.close()
        return r["pw_hash"]

    def _host(self, email="host@mail.it", **kw):
        e = self.reg.registra(email, "passwordlunga", accetta_termini=True, **kw)
        self.assertTrue(e.ok, e.errore)
        return e

    def _pretendi_traccia(self, cm, livello):
        """Il ramo except ha lasciato nel registro LA traccia (tupla exc_info) del tipo
        giusto, al livello dichiarato: non «qualcosa di non nullo»."""
        self.assertEqual(1, len(cm.records), [r.getMessage() for r in cm.records])
        rec = cm.records[0]
        self.assertEqual(livello, rec.levelno, "livello sbagliato: %s" % rec.levelname)
        self.assertIsInstance(rec.exc_info, tuple,
                              "il registro NON porta la traccia dell'eccezione: guasto senza nome")
        self.assertTrue(issubclass(rec.exc_info[0], sqlite3.OperationalError),
                        "la traccia non e' quella del guasto costruito: %r" % (rec.exc_info[0],))

    # ── riga 87: la durata del gettone ─────────────────────────────────────────────
    def test_riga87_un_ttl_di_ZERO_ripiega_sul_valore_di_serie_e_il_gettone_vale_ANCHE_dopo(self):
        """Con `>=` un ttl di 0 viene accettato: il gettone nasce con scadenza uguale
        all'istante e vale ancora in quel secondo (per questo il vecchio test non lo
        vedeva), ma UN secondo dopo ogni host e' fuori dal proprio pannello."""
        reg = crea_registro_host(":memory:", SEG, orologio=lambda: self.orologio["t"], ttl_token=0)
        self.assertEqual(TTL_TOKEN_DEFAULT, reg._ttl, "ttl_token=0 e' stato accettato")
        e = reg.registra("a@b.it", "passwordlunga", accetta_termini=True)
        self.orologio["t"] += 1
        self.assertEqual(e.host_id, reg.verifica_token(e.token),
                         "un secondo dopo la registrazione il gettone non vale piu'")

    # ── righe 171 · 228 · 441 · 533 · 588 · 605 · 622 · 638: ingresso non valido ──
    def _non_apre_l_archivio(self, nome, chiamata, atteso):
        conto = self._conta_aperture(self.reg)
        for cattivo in ("", 123):
            self.assertEqual(atteso, chiamata(cattivo),
                             "%s(%r) non ha risposto col rifiuto" % (nome, cattivo))
        self.assertEqual(0, conto["n"], "%s ha APERTO l'archivio per un host_id non valido"
                         % nome)

    def test_riga171_deposita_impronte_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("deposita_impronte", self.reg.deposita_impronte, 0)

    def test_riga228_riconosci_ritorno_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("riconosci_ritorno",
                                  lambda h: self.reg.riconosci_ritorno(h, ("CIN1",)), None)

    def test_riga441_info_host_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("info_host", self.reg.info_host, None)

    def test_riga533_imposta_verifica_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("imposta_verifica",
                                  lambda h: self.reg.imposta_verifica(h, "verificato"), False)

    def test_riga588_imposta_stripe_account_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("imposta_stripe_account",
                                  lambda h: self.reg.imposta_stripe_account(h, "acct_1"), False)

    def test_riga605_imposta_carta_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("imposta_carta",
                                  lambda h: self.reg.imposta_carta(h, "cus_1", "pm_1"), False)

    def test_riga622_imposta_telegram_chat_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("imposta_telegram_chat",
                                  lambda h: self.reg.imposta_telegram_chat(h, "42"), False)

    def test_riga638_cancella_host_con_host_id_non_valido_non_apre_l_archivio(self):
        self._non_apre_l_archivio("cancella_host", self.reg.cancella_host, 0)

    # ── riga 189: il deposito delle impronte grida CON la traccia ──────────────────
    def test_riga189_deposito_impronte_su_archivio_rotto_grida_ERROR_con_la_traccia(self):
        e = self._host()
        self._rompi(self.reg, "SELECT h.*, l.inizio_ts")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            self.assertEqual(0, self.reg.deposita_impronte(e.host_id))
        self._pretendi_traccia(cm, logging.ERROR)

    # ── riga 200: un valore VUOTO o non testuale non e' un'identita' ───────────────
    def test_riga200_un_codice_VUOTO_non_lega_due_persone(self):
        """Stato costruito a mano: un'impronta del vuoto in cassaforte con una data vecchia. Il
        modulo deve saltare i valori vuoti PRIMA di cercarli: se li cercasse, ogni host che non
        ha ancora scritto il codice fiscale erediterebbe quella data e perderebbe i suoi giorni
        a zero."""
        vecchia = self.orologio["t"] - 200 * 86400
        con = self.reg._apri()
        try:
            with con:
                for vuoto in ("", "codice "):
                    con.execute("INSERT INTO host_impronte (impronta, creato_ts, ts, inizio_ts) "
                                "VALUES (?,?,?,?)",
                                (self.reg._firma.impronta(vuoto), vecchia, vecchia, vecchia))
        finally:
            con.close()
        e = self._host("nuovo@mail.it")
        self.assertEqual(self.orologio["t"], self._nato(self.reg, e.host_id),
                         "un host NUOVO ha ereditato l'anzianita' di un altro")
        self.assertEqual(self.orologio["t"], self.reg.prima_casa_online(e.host_id)["inizio_ts"],
                         "un host NUOVO senza codice fiscale ha ereditato i giorni di un altro")

    def test_riga200_un_valore_NON_testuale_fra_gli_identificativi_non_fa_gridare_nessuno(self):
        e = self._host()
        orecchio = self._ascolta()
        self.assertIsNone(self.reg.riconosci_ritorno(e.host_id, (None, 42, "")))
        self.assertEqual([], [r.getMessage() for r in orecchio.records],
                         "un identificativo non testuale e' arrivato fino all'archivio")

    # ── riga 233: la struttura GIA' VISTA riporta l'anzianita' indietro ────────────
    def test_riga233_il_CIN_gia_visto_riporta_l_anzianita_alla_PRIMA_iscrizione(self):
        prima = self.orologio["t"]
        vecchio = self._host("vecchio@mail.it", telefono="+39 333 1111111")
        self.assertGreater(self.reg.deposita_impronte(vecchio.host_id, extra=("CIN-RM-0001",)), 0)
        self.reg.cancella_host(vecchio.host_id)
        self.orologio["t"] += 100 * 86400
        nuovo = self._host("nuovo@mail.it", telefono="+39 333 2222222")
        self.assertEqual(self.orologio["t"], self._nato(self.reg, nuovo.host_id))
        self.assertEqual(prima, self.reg.riconosci_ritorno(nuovo.host_id, ("CIN-RM-0001",)),
                         "la struttura gia' vista NON e' stata riconosciuta: 90 giorni riciclati")
        self.assertEqual(prima, self._nato(self.reg, nuovo.host_id))

    def test_riga233_una_struttura_MAI_vista_non_tocca_niente_e_non_grida(self):
        e = self._host()
        orecchio = self._ascolta()
        self.assertIsNone(self.reg.riconosci_ritorno(e.host_id, ("CIN-MAI-VISTO",)))
        self.assertEqual(self.orologio["t"], self._nato(self.reg, e.host_id))
        self.assertEqual([], [r.getMessage() for r in orecchio.records])

    # ── riga 244: la rilettura delle impronte grida ERROR con la traccia ───────────
    def test_riga244_riconosci_ritorno_su_archivio_rotto_grida_ERROR_con_la_traccia(self):
        e = self._host()
        self._rompi(self.reg, "host_impronte")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            self.assertIsNone(self.reg.riconosci_ritorno(e.host_id, ("CIN-RM-0001",)))
        self._pretendi_traccia(cm, logging.ERROR)

    # ── riga 284: la scadenza del magic-link, sul secondo esatto e sui tipi storti ──
    def _link_forgiato(self, host_id, exp):
        return self.reg._firma.codifica({"tipo": "host_pw_reset", "host_id": host_id,
                                         "fp": self._pw_hash(self.reg, host_id)[:16],
                                         "exp": exp})

    def test_riga284_un_link_con_scadenza_NON_numerica_e_scaduto_non_un_errore_interno(self):
        e = self._host()
        esito = self.reg.reset_password(self._link_forgiato(e.host_id, "abc"), "nuovapassword1")
        self.assertIs(False, esito.ok)
        self.assertEqual("link_scaduto", esito.errore)

    def test_riga284_un_link_con_scadenza_BOOLEANA_e_scaduto_anche_a_orologio_zero(self):
        """`True` e' un int per Python: l'unico modo di respingerlo e' il controllo sul
        bool, e a orologio 0 (`True < 0` falso) e' quel controllo da solo a tenere."""
        e = self._host()
        self.orologio["t"] = 0
        esito = self.reg.reset_password(self._link_forgiato(e.host_id, True), "nuovapassword1")
        self.assertIs(False, esito.ok, "un link con scadenza booleana ha cambiato la password")
        self.assertEqual("link_scaduto", esito.errore)

    def test_riga284_il_link_vale_ancora_nel_SECONDO_ESATTO_della_scadenza(self):
        e = self._host()
        esito = self.reg.reset_password(self._link_forgiato(e.host_id, self.orologio["t"]),
                                        "nuovapassword1")
        self.assertIs(True, esito.ok, "link rifiutato nel secondo esatto della scadenza: %s"
                      % esito.errore)

    # ── righe 309 · 310: il ripristino su archivio rotto ───────────────────────────
    def test_riga309_310_reset_password_su_archivio_rotto_e_un_RIFIUTO_e_grida_con_la_traccia(self):
        self._host()
        link = self.reg.token_reset_password("host@mail.it")
        self._rompi(self.reg, "BEGIN IMMEDIATE")
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as cm:
            esito = self.reg.reset_password(link, "nuovapassword1")
        self.assertIs(False, esito.ok, "un ripristino FALLITO e' raccontato come riuscito")
        self.assertEqual("errore_interno", esito.errore)
        self.assertEqual("", esito.token, "un ripristino fallito porta con se' un gettone")
        self._pretendi_traccia(cm, logging.WARNING)

    # ── righe 317-345: cambia_password ─────────────────────────────────────────────
    def test_riga318_cambia_password_con_ingressi_non_validi_e_un_RIFIUTO(self):
        e = self._host()
        for hid, vecchia in (("", "passwordlunga"), (123, "passwordlunga"), (e.host_id, None),
                             (None, "passwordlunga")):
            esito = self.reg.cambia_password(hid, vecchia, "nuovapassword1")
            self.assertIs(False, esito.ok, "cambio password accettato con %r/%r" % (hid, vecchia))
            self.assertEqual("credenziali_non_valide", esito.errore)
        self.assertTrue(self.reg.login("host@mail.it", "passwordlunga").ok)

    def test_riga319_320_la_nuova_password_di_8_caratteri_passa_e_quella_di_7_e_un_RIFIUTO(self):
        e = self._host()
        esito = self.reg.cambia_password(e.host_id, "passwordlunga", "sette77")
        self.assertIs(False, esito.ok, "password di 7 caratteri accettata")
        self.assertEqual("password_troppo_corta", esito.errore)
        esito = self.reg.cambia_password(e.host_id, "passwordlunga", "otto8888")
        self.assertIs(True, esito.ok, "password di 8 caratteri ESATTI rifiutata: %s" % esito.errore)
        self.assertTrue(self.reg.login("host@mail.it", "otto8888").ok)

    def test_riga328_cambia_password_di_un_host_INESISTENTE_o_SOSPESO_e_un_RIFIUTO(self):
        e = self._host()
        esito = self.reg.cambia_password("h_inesistente", "passwordlunga", "nuovapassword1")
        self.assertIs(False, esito.ok, "cambio password su host inesistente RIUSCITO")
        self.assertEqual("credenziali_non_valide", esito.errore)
        self.assertTrue(self.reg.imposta_stato(e.host_id, "sospeso"))
        esito = self.reg.cambia_password(e.host_id, "passwordlunga", "nuovapassword1")
        self.assertIs(False, esito.ok, "un host SOSPESO ha cambiato la password")
        self.assertEqual("credenziali_non_valide", esito.errore)

    def test_riga332_la_vecchia_password_SBAGLIATA_e_un_RIFIUTO_e_non_cambia_nulla(self):
        e = self._host()
        esito = self.reg.cambia_password(e.host_id, "sbagliata", "nuovapassword1")
        self.assertIs(False, esito.ok, "password cambiata senza conoscere quella vecchia")
        self.assertEqual("credenziali_non_valide", esito.errore)
        self.assertTrue(self.reg.login("host@mail.it", "passwordlunga").ok)
        self.assertFalse(self.reg.login("host@mail.it", "nuovapassword1").ok)

    def test_riga344_345_cambia_password_su_archivio_rotto_e_un_RIFIUTO_e_grida_con_la_traccia(self):
        e = self._host()
        self._rompi(self.reg, "BEGIN IMMEDIATE")
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as cm:
            esito = self.reg.cambia_password(e.host_id, "passwordlunga", "nuovapassword1")
        self.assertIs(False, esito.ok, "un cambio password FALLITO e' raccontato come riuscito")
        self.assertEqual("errore_interno", esito.errore)
        self.assertEqual("", esito.token)
        self._pretendi_traccia(cm, logging.WARNING)

    # ── righe 349-390: registra ────────────────────────────────────────────────────
    def test_riga349_senza_dire_nulla_sui_termini_la_registrazione_e_un_RIFIUTO(self):
        """Il valore di serie del consenso e' NO: chi non lo dichiara non si iscrive."""
        esito = self.reg.registra("a@b.it", "passwordlunga")
        self.assertIs(False, esito.ok, "registrato SENZA accettare i termini")
        self.assertEqual("termini_non_accettati", esito.errore)
        self.assertFalse(self.reg.login("a@b.it", "passwordlunga").ok)

    def test_riga357_una_email_non_valida_e_un_RIFIUTO(self):
        esito = self.reg.registra("non-email", "passwordlunga", accetta_termini=True)
        self.assertIs(False, esito.ok, "registrazione RIUSCITA con una email non valida")
        self.assertEqual("email_non_valida", esito.errore)
        self.assertEqual("", esito.token)

    def test_riga358_la_password_di_8_caratteri_passa_e_quella_di_7_e_un_RIFIUTO(self):
        esito = self.reg.registra("a@b.it", "sette77", accetta_termini=True)
        self.assertIs(False, esito.ok, "password di 7 caratteri accettata alla registrazione")
        self.assertEqual("password_troppo_corta", esito.errore)
        esito = self.reg.registra("a@b.it", "otto8888", accetta_termini=True)
        self.assertIs(True, esito.ok, "password di 8 caratteri ESATTI rifiutata: %s" % esito.errore)

    def test_riga380_381_i_contatti_dati_alla_registrazione_vengono_SALVATI(self):
        e = self._host(telefono=" +39 333 7777777 ", line_token=CANALE_LINE,
                       wechat_webhook="https://wx.example/hook")
        info = self.reg.info_host(e.host_id)
        # dal 10/11 si salva in formato internazionale (ordine del fondatore), senza spazi
        self.assertEqual("+393337777777", info["telefono"], "telefono perso alla registrazione")
        self.assertEqual("LINE-1", info["line_token"], "line_token perso alla registrazione")
        self.assertEqual("https://wx.example/hook", info["wechat_webhook"],
                         "wechat_webhook perso alla registrazione")

    def test_riga380_381_i_contatti_ASSENTI_restano_VUOTI_non_la_parola_None(self):
        e = self._host(telefono=None, line_token=None, wechat_webhook=None)
        info = self.reg.info_host(e.host_id)
        for campo in ("telefono", "line_token", "wechat_webhook"):
            self.assertEqual("", info[campo], "%s assente salvato come %r" % (campo, info[campo]))

    def test_riga390_registra_su_archivio_rotto_e_un_RIFIUTO_e_grida_con_la_traccia(self):
        self._rompi(self.reg, "BEGIN IMMEDIATE")
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as cm:
            esito = self.reg.registra("a@b.it", "passwordlunga", accetta_termini=True)
        self.assertIs(False, esito.ok)
        self.assertEqual("errore_interno", esito.errore)
        self._pretendi_traccia(cm, logging.WARNING)

    # ── righe 398 · 407: login ─────────────────────────────────────────────────────
    def test_riga398_login_con_email_non_valida_o_password_non_testuale_e_un_RIFIUTO(self):
        self._host()
        for email, pw in (("non-email", "passwordlunga"), ("host@mail.it", None),
                          ("host@mail.it", 12345678), (None, "passwordlunga")):
            esito = self.reg.login(email, pw)
            self.assertIs(False, esito.ok, "login RIUSCITO con %r/%r" % (email, pw))
            self.assertEqual("credenziali_non_valide", esito.errore)
            self.assertEqual("", esito.token)

    def test_riga407_login_di_una_email_MAI_registrata_e_un_RIFIUTO(self):
        self._host()
        esito = self.reg.login("nessuno@mail.it", "passwordlunga")
        self.assertIs(False, esito.ok, "login RIUSCITO per una email mai registrata")
        self.assertEqual("credenziali_non_valide", esito.errore)
        self.assertEqual("", esito.token)
        self.assertEqual("", esito.host_id)

    # ── riga 424: la scadenza del gettone d'accesso ────────────────────────────────
    def _gettone_forgiato(self, host_id, exp):
        # D3: un gettone vero porta l'impronta della password ATTUALE (`fp`). Senza, questo
        # gettone forgiato sarebbe rifiutato per l'impronta e non per la scadenza, e le prove
        # qui sotto passerebbero per il motivo sbagliato.
        con = self.reg._apri()
        try:
            r = con.execute("SELECT pw_hash FROM host WHERE host_id=?", (host_id,)).fetchone()
        finally:
            con.close()
        return self.reg._firma.codifica({"tipo": "host_token", "host_id": host_id,
                                         "email": "host@mail.it", "exp": exp,
                                         "fp": r["pw_hash"][:16] if r else ""})

    def test_riga424_un_gettone_con_scadenza_NON_numerica_non_vale_e_non_esplode(self):
        e = self._host()
        self.assertIsNone(self.reg.verifica_token(self._gettone_forgiato(e.host_id, "abc")))
        self.assertIsNone(self.reg.verifica_token(self._gettone_forgiato(e.host_id, None)))

    def test_riga424_un_gettone_con_scadenza_BOOLEANA_non_vale_anche_a_orologio_zero(self):
        e = self._host()
        self.orologio["t"] = 0
        self.assertIsNone(self.reg.verifica_token(self._gettone_forgiato(e.host_id, True)),
                          "un gettone con scadenza booleana apre il pannello")

    def test_riga424_il_gettone_vale_ancora_nel_SECONDO_ESATTO_della_scadenza(self):
        e = self._host()
        self.assertEqual(e.host_id, self.reg.verifica_token(
            self._gettone_forgiato(e.host_id, self.orologio["t"])),
            "gettone rifiutato nel secondo esatto della scadenza")

    # ── righe 457-460 · 518 · 519 · 581: il pannello dice i dati VERI ──────────────
    def test_riga458_459_460_info_host_riporta_i_contatti_VERI_non_campi_vuoti(self):
        e = self._host("Host@Mail.it", telefono="+39 333 7777777", line_token=CANALE_LINE,
                       wechat_webhook="https://wx.example/hook", ragione_sociale="B&B Sole")
        self.assertTrue(self.reg.imposta_telegram_chat(e.host_id, "4242"))
        self.assertTrue(self.reg.imposta_stripe_account(e.host_id, "acct_1"))
        info = self.reg.info_host(e.host_id)
        atteso = {"email": "host@mail.it", "telefono": "+393337777777", "line_token": "LINE-1",
                  "wechat_webhook": "https://wx.example/hook", "telegram_chat_id": "4242",
                  "stripe_account_id": "acct_1", "ragione_sociale": "B&B Sole"}
        for k, v in atteso.items():
            self.assertEqual(v, info[k], "info_host riporta %s=%r invece di %r" % (k, info[k], v))

    def _registro_su_archivio_VECCHIO(self):
        """Un archivio nato PRIMA delle migrazioni, con le colonne che ammettono NULL: e'
        l'unico modo di far arrivare un NULL alle letture del pannello (lo schema di oggi
        le dichiara NOT NULL DEFAULT ''). Stato costruito a mano (D19)."""
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.execute("""CREATE TABLE host (host_id TEXT PRIMARY KEY, email TEXT, salt TEXT,
            pw_hash TEXT, ragione_sociale TEXT, telefono TEXT, line_token TEXT,
            wechat_webhook TEXT, telegram_chat_id TEXT, stripe_account_id TEXT,
            termini_versione TEXT, termini_ts INTEGER, stato TEXT, creato_ts INTEGER,
            codice_fiscale TEXT, partita_iva TEXT, indirizzo_fiscale TEXT, paese TEXT,
            iban TEXT, tipo_soggetto TEXT, data_nascita TEXT, verifica_stato TEXT,
            verifica_note TEXT, verifica_ts TEXT, verifica_da TEXT, stripe_customer_id TEXT,
            stripe_payment_method TEXT)""")
        return RegistroHost(lambda: _ConnCondivisa(con), FirmaQuote(SEG),
                            orologio=lambda: self.orologio["t"])

    def test_riga457_info_host_su_archivio_VECCHIO_con_NULL_risponde_stringhe_vuote(self):
        reg = self._registro_su_archivio_VECCHIO()
        e = reg.registra("host@mail.it", "passwordlunga", accetta_termini=True)
        self.assertTrue(e.ok, e.errore)
        info = reg.info_host(e.host_id)
        for k, v in info.items():
            self.assertIsInstance(v, str, "info_host[%s] = %r: un NULL e' uscito dal pannello"
                                  % (k, v))
        self.assertEqual("", info["codice_fiscale"])

    def test_riga518_elenco_host_su_archivio_VECCHIO_con_NULL_risponde_stringhe_vuote(self):
        reg = self._registro_su_archivio_VECCHIO()
        self.assertTrue(reg.registra("host@mail.it", "passwordlunga", accetta_termini=True).ok)
        righe = reg.elenco_host()
        self.assertEqual(1, len(righe))
        for k, v in righe[0].items():
            self.assertIsInstance(v, str, "elenco_host[%s] = %r: un NULL e' uscito dall'audit"
                                  % (k, v))
        self.assertEqual("", righe[0]["iban"])

    def test_riga519_elenco_host_riporta_le_email_VERE(self):
        self._host("uno@mail.it")
        self._host("due@mail.it")
        self.assertEqual(["uno@mail.it", "due@mail.it"],
                         [r["email"] for r in self.reg.elenco_host()],
                         "l'audit DAC7 riporta email vuote o in ordine sbagliato")

    def test_riga581_cerca_host_riporta_le_email_VERE(self):
        e = self._host("cercami@mail.it", ragione_sociale="Villa Cerca")
        trovati = self.reg.cerca_host("cercami")
        self.assertEqual(1, trovati["totale"])
        self.assertEqual({"host_id": e.host_id, "email": "cercami@mail.it",
                          "ragione_sociale": "Villa Cerca", "stato": "attivo"}, trovati["host"][0])

    # ── righe 498 · 548 · 577 · 597 · 615 · 631: i rami ISOLATI gridano con la traccia ─
    def _grida_warning_e_risponde(self, parola, chiamata, atteso):
        self._rompi(self.reg, parola)
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as cm:
            self.assertEqual(atteso, chiamata())
        self._pretendi_traccia(cm, logging.WARNING)

    def test_riga498_imposta_dati_fiscali_su_archivio_rotto_risponde_False_e_grida_con_la_traccia(self):
        e = self._host()
        self._grida_warning_e_risponde(
            "UPDATE host SET", lambda: self.reg.imposta_dati_fiscali(e.host_id, {"iban": "IT00"}),
            False)

    def test_riga548_imposta_verifica_su_archivio_rotto_risponde_False_e_grida_con_la_traccia(self):
        e = self._host()
        self._grida_warning_e_risponde(
            "verifica_stato=?", lambda: self.reg.imposta_verifica(e.host_id, "verificato"), False)

    def test_riga577_cerca_host_su_archivio_rotto_risponde_VUOTO_e_grida_con_la_traccia(self):
        self._host()
        self._grida_warning_e_risponde(
            "SELECT COUNT(*)", lambda: self.reg.cerca_host("host"), {"host": [], "totale": 0})

    def test_riga597_imposta_stripe_account_su_archivio_rotto_risponde_False_e_grida_con_la_traccia(self):
        e = self._host()
        self._grida_warning_e_risponde(
            "stripe_account_id=?", lambda: self.reg.imposta_stripe_account(e.host_id, "acct_1"),
            False)

    def test_riga615_imposta_carta_su_archivio_rotto_risponde_False_e_grida_con_la_traccia(self):
        e = self._host()
        self._grida_warning_e_risponde(
            "stripe_customer_id=?", lambda: self.reg.imposta_carta(e.host_id, "cus_1", "pm_1"),
            False)

    def test_riga631_imposta_telegram_chat_su_archivio_rotto_risponde_False_e_grida_con_la_traccia(self):
        e = self._host()
        self._grida_warning_e_risponde(
            "telegram_chat_id=?", lambda: self.reg.imposta_telegram_chat(e.host_id, "42"), False)

    # ── righe 506 · 559 · 561 · 562: i limiti ASSURDI ripiegano sul valore di serie ──
    def test_riga506_elenco_host_con_limite_ASSURDO_ripiega_e_riporta_tutti(self):
        for i in range(3):
            self._host("h%d@mail.it" % i)
        self.assertEqual(3, len(self.reg.elenco_host(limit=0)),
                         "un limite di 0 ha svuotato l'audit invece di ripiegare")
        self.assertEqual(3, len(self.reg.elenco_host(limit="5")))
        self.assertEqual(3, len(self.reg.elenco_host(limit=-1)))

    def test_riga559_un_termine_di_DUE_caratteri_cerca_e_uno_di_UNO_no(self):
        self._host("ab@mail.it")
        self.assertEqual(1, self.reg.cerca_host("ab")["totale"], "termine di 2 caratteri ignorato")
        self.assertEqual({"host": [], "totale": 0}, self.reg.cerca_host("a"))
        self.assertEqual({"host": [], "totale": 0}, self.reg.cerca_host(" a "))

    def test_riga561_cerca_host_con_limite_ASSURDO_ripiega_e_trova(self):
        self._host("cercami@mail.it")
        self.assertEqual(1, len(self.reg.cerca_host("cercami", limit=0)["host"]),
                         "un limite di 0 ha nascosto il risultato invece di ripiegare")
        self.assertEqual(1, len(self.reg.cerca_host("cercami", limit="3")["host"]))

    def test_riga562_cerca_host_con_scostamento_ASSURDO_ripiega_e_trova(self):
        self._host("cercami@mail.it")
        self.assertEqual(1, len(self.reg.cerca_host("cercami", offset=10 ** 7)["host"]),
                         "uno scostamento oltre il tetto ha nascosto il risultato")
        self.assertEqual(1, len(self.reg.cerca_host("cercami", offset="1")["host"]))

    # ── riga 644: mai un numero NEGATIVO di host cancellati ────────────────────────
    def test_riga644_cancella_host_con_un_cursore_che_non_conta_risponde_ZERO_mai_negativo(self):
        e = self._host()
        self._rompi(self.reg, "DELETE FROM host", cursore=_CursoreSenzaConteggio())
        self.assertEqual(0, self.reg.cancella_host(e.host_id),
                         "cancella_host ha risposto un conteggio negativo")


class TestIPostiDelloZeroSonoContati(unittest.TestCase):
    """Voce 322: lo zero dei primi mesi ha posti contati, una regione alla volta. Qui si
    guarda il REGISTRO (chi ha quale posto e da quando); quanto si paga davvero lo prova
    `test_promo_lancio_e2e.TestPrimiVentiDellaRegioneAperta` su un preventivo."""

    GIORNO = 86400
    NIENTE = {"giorni": None, "posto": 0, "regione": "", "inizio_ts": None}

    def setUp(self):
        self.orologio = {"t": 2_000_000_000}
        self.reg = crea_registro_host(":memory:", SEG, orologio=lambda: self.orologio["t"])
        self.assertTrue(self.reg.apri_regione("Lazio"))

    def _cin(self, n, provincia="058"):
        return "IT%s091C2%08d" % (provincia, n)

    def _iscrivi(self, nome, reg=None, **kw):
        e = (reg or self.reg).registra(nome + "@posti.it", "passwordlunga",
                                       accetta_termini=True, **kw)
        self.assertTrue(e.ok, e.errore)
        return e.host_id

    def _pubblica(self, nome, cin, **kw):
        h = self._iscrivi(nome, **kw)
        return h, self.reg.prima_casa_online(h, cin)

    def _col_codice(self, nome, codice, cin=None):
        h = self._iscrivi(nome)
        self.assertTrue(self.reg.imposta_dati_fiscali(h, {"codice_fiscale": codice}))
        return h, None if cin is None else self.reg.prima_casa_online(h, cin)

    def _se_ne_va(self, host_id, *cin):
        self.assertGreater(self.reg.deposita_impronte(host_id, extra=cin), 0)
        self.assertEqual(self.reg.cancella_host(host_id), 1)

    def _rompi(self, parola):
        reale = self.reg._conn_factory()._con
        self.reg._conn_factory = lambda: _ConnEsplosiva(reale, parola)
        return reale

    # ── i posti ─────────────────────────────────────────────────────────────────────
    def test_i_posti_si_danno_in_ordine_e_finiscono(self):
        from fase98_policy_commissione import LANCIO_POSTI_ZERO
        posti = [self._pubblica("h%d" % n, self._cin(n))[1]["posto"]
                 for n in range(LANCIO_POSTI_ZERO + 2)]
        self.assertEqual(posti, list(range(1, LANCIO_POSTI_ZERO + 1)) + [0, 0])
        a = self.reg.regione_aperta()
        self.assertEqual((a["regione"], a["posti"], a["presi"]),
                         ("Lazio", LANCIO_POSTI_ZERO, LANCIO_POSTI_ZERO))

    def test_il_posto_di_chi_si_cancella_non_torna_libero(self):
        """Se tornasse libero, venti host che vanno via regalerebbero altri venti zeri."""
        h, stato = self._pubblica("primo", self._cin(1))
        self.assertEqual(stato["posto"], 1)
        self._se_ne_va(h, self._cin(1))
        self.assertEqual(self.reg.regione_aperta()["presi"], 1)
        self.assertEqual(self._pubblica("secondo", self._cin(2))[1]["posto"], 2)

    def test_chi_si_cancella_non_lascia_il_suo_nome_ma_il_posto_resta_preso(self):
        """Diritto all'oblio: con l'identificativo ancora scritto qui la cancellazione intera
        risponde «non riuscita» (`fase156`). E il posto non dipende dalle impronte: `muto` se
        ne va senza averle depositate."""
        primo = self._pubblica("primo", self._cin(1))[0]
        muto = self._pubblica("muto", self._cin(2))[0]
        senza = self._pubblica("senza", self._cin(3, "015"))[0]
        resta = self._pubblica("resta", self._cin(4))[0]
        self._se_ne_va(primo, self._cin(1))
        self.assertEqual(self.reg.cancella_host(muto), 1)
        self._se_ne_va(senza, self._cin(3, "015"))
        righe = [tuple(r) for r in self.reg._conn_factory().execute(
            "SELECT host_id, regione, posto, inizio_ts FROM lancio_host ORDER BY posto")]
        for andato in (primo, muto, senza):
            self.assertNotIn(andato, repr(righe))
        self.assertEqual([r[1:] for r in righe],
                         [("Lazio", 1, 0), ("Lazio", 2, 0), ("Lazio", 3, self.orologio["t"])])
        self.assertEqual(righe[2][0], resta)
        self.assertEqual(self.reg.regione_aperta()["presi"], 3)
        self.assertEqual(self._pubblica("dopo", self._cin(5))[1]["posto"], 4)

    def test_due_host_nello_stesso_istante_non_prendono_lo_stesso_ultimo_posto(self):
        """Gara vera su un archivio su file: resta UN posto e arrivano in dodici insieme."""
        from fase98_policy_commissione import LANCIO_POSTI_ZERO
        cartella = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cartella, ignore_errors=True)
        reg = crea_registro_host(os.path.join(cartella, "host.db"), SEG)
        self.assertTrue(reg.apri_regione("Lazio"))
        for n in range(LANCIO_POSTI_ZERO - 1):
            reg.prima_casa_online(self._iscrivi("g%d" % n, reg), self._cin(n))
        gara = [self._iscrivi("gara%d" % n, reg) for n in range(12)]
        via, presi, lucchetto = threading.Barrier(len(gara)), [], threading.Lock()

        def pubblica(n, h):
            via.wait(30)
            stato = reg.prima_casa_online(h, self._cin(500 + n))
            with lucchetto:
                presi.append(stato["posto"])
        fili = [threading.Thread(target=pubblica, args=(n, h)) for n, h in enumerate(gara)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(60)
        self.assertEqual(sorted(presi), [0] * 11 + [LANCIO_POSTI_ZERO])
        self.assertEqual(reg.regione_aperta()["presi"], LANCIO_POSTI_ZERO)
        tutti = [r["posto"] for r in reg.anzianita_host(limit=100) if r["posto"]]
        self.assertEqual(sorted(tutti), list(range(1, LANCIO_POSTI_ZERO + 1)))

    # ── la regione aperta ───────────────────────────────────────────────────────────
    def test_riaprire_una_regione_CONTINUA_il_suo_conto(self):
        self.assertEqual(self._pubblica("a", self._cin(1))[1]["posto"], 1)
        self.assertTrue(self.reg.apri_regione("Lombardia"))
        self.assertEqual(self.reg.regione_aperta()["presi"], 0)
        self.assertEqual(self._pubblica("b", self._cin(2, "015"))[1]["posto"], 1)
        self.assertEqual(self._pubblica("fuori", self._cin(3))[1]["posto"], 0)
        self.assertTrue(self.reg.apri_regione("Lazio"))
        self.assertEqual(self.reg.regione_aperta()["presi"], 1)
        self.assertEqual(self._pubblica("c", self._cin(4))[1]["posto"], 2)

    def test_riaprire_quella_GIA_aperta_non_cambia_la_data(self):
        prima = self.reg.regione_aperta()
        self.orologio["t"] += 5 * self.GIORNO
        self.assertTrue(self.reg.apri_regione("Lazio"))
        self.assertEqual(self.reg.regione_aperta(), prima)

    def test_un_nome_che_non_e_una_regione_non_apre_e_non_chiude_niente(self):
        prima = self.reg.regione_aperta()
        for storto in ("", None, "lazio", " Lazio", "Atlantide", 5, True, ["Lazio"], {}):
            self.assertIs(self.reg.apri_regione(storto), False, "accettata %r" % (storto,))
        self.assertEqual(self.reg.regione_aperta(), prima)

    def test_senza_regione_aperta_si_dice_nessuna_e_nessuno_ha_il_posto(self):
        reg = crea_registro_host(":memory:", SEG, orologio=lambda: self.orologio["t"])
        a = reg.regione_aperta()
        self.assertEqual((a["regione"], a["aperta_ts"], a["presi"]), ("", None, 0))
        h = self._iscrivi("solo", reg)
        self.assertEqual(reg.prima_casa_online(h, self._cin(1)),
                         {"giorni": 0, "posto": 0, "regione": "Lazio",
                          "inizio_ts": self.orologio["t"]})

    def test_aprire_la_regione_DOPO_non_da_il_posto_a_chi_era_gia_online(self):
        h, stato = self._pubblica("milanese", self._cin(1, "015"))
        self.assertEqual(stato["posto"], 0)
        self.assertTrue(self.reg.apri_regione("Lombardia"))
        self.assertEqual(self.reg.prima_casa_online(h, self._cin(2, "015"))["posto"], 0)

    def test_un_CIN_senza_regione_fa_partire_i_giorni_ma_AVVISA(self):
        h = self._iscrivi("ignota")
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as cm:
            stato = self.reg.prima_casa_online(h, "IT999091C2AB1234Z")
        self.assertEqual((stato["giorni"], stato["posto"], stato["regione"]), (0, 0, ""))
        self.assertIn("IT999", cm.output[0])
        self.assertNotIn("091C2AB1234Z", cm.output[0], "nel registro c'e' il CIN intero")

    def test_senza_CIN_non_si_avvisa_nessuno(self):
        orecchio = _Orecchio()
        logging.getLogger(LOGGER_REGISTRO).addHandler(orecchio)
        self.addCleanup(logging.getLogger(LOGGER_REGISTRO).removeHandler, orecchio)
        h = self._iscrivi("estero")
        self.assertEqual(self.reg.prima_casa_online(h)["posto"], 0)
        self.assertEqual(orecchio.records, [])

    # ── chi torna ───────────────────────────────────────────────────────────────────
    def test_chi_torna_la_TERZA_volta_ritrova_ancora_giorni_e_posto(self):
        inizio = self.orologio["t"]
        for giro in range(3):
            h, stato = self._pubblica("giro%d" % giro, self._cin(7),
                                      telefono="+39 333 700000%d" % giro)
            self.assertEqual(stato, {"giorni": 40 * giro, "posto": 1, "regione": "Lazio",
                                     "inizio_ts": inizio}, "al giro %d" % giro)
            self._se_ne_va(h, self._cin(7))
            self.orologio["t"] += 40 * self.GIORNO
        self.assertEqual(self.reg.regione_aperta()["presi"], 1)

    def test_un_impronta_senza_casa_si_aggiorna_quando_la_casa_arriva(self):
        """Prima iscrizione cancellata senza pubblicare, seconda pubblicata e cancellata: la
        terza deve ritrovare i giorni della seconda, non ripartire da zero."""
        codice = "RSSMRA80A01H501U"
        self._se_ne_va(self._col_codice("mai", codice)[0])
        h, stato = self._col_codice("poi", codice, self._cin(1))
        self.assertEqual((stato["giorni"], stato["posto"]), (0, 1))
        self._se_ne_va(h, self._cin(1))
        self.orologio["t"] += 100 * self.GIORNO
        stato = self._col_codice("ancora", codice, self._cin(2))[1]
        self.assertEqual((stato["giorni"], stato["posto"]), (100, 1))

    def test_fra_due_storie_vale_la_piu_VECCHIA_e_resta_scritta(self):
        t0, codice = self.orologio["t"], "RSSMRA80A01H501U"
        a, _ = self._pubblica("a", self._cin(1))
        self._se_ne_va(a, self._cin(1))
        self.orologio["t"] += 10 * self.GIORNO
        b, _ = self._col_codice("b", codice, self._cin(2))
        self._se_ne_va(b, self._cin(2))
        self.orologio["t"] += 10 * self.GIORNO
        # l'email di «a» e il codice fiscale di «b»: tutti e due dicono chi e' la persona
        c, stato = self._col_codice("a", codice, self._cin(4))
        self.assertEqual((stato["inizio_ts"], stato["posto"]), (t0, 1))
        self._se_ne_va(c, self._cin(4))
        # anche la casa di «c» porta la storia piu' vecchia
        d, stato = self._pubblica("d", self._cin(4))
        self.assertEqual((stato["inizio_ts"], stato["posto"]), (t0, 1))
        self._se_ne_va(d, self._cin(4))
        # il codice fiscale tiene la sua, quella di chi l'ha lasciato per primo (voce 454)
        stato = self._col_codice("e", codice, self._cin(5))[1]
        self.assertEqual((stato["inizio_ts"], stato["posto"]), (t0 + 10 * self.GIORNO, 2))

    def test_alla_prima_casa_vale_la_storia_piu_vecchia_fra_la_persona_e_la_casa(self):
        """Voce 454: chi torna riconosciuto da una storia giovane non copre con quella una casa
        che ha gia' finito i suoi giorni."""
        for prima, dopo in (("casa", "persona"), ("persona", "casa")):
            with self.subTest(piu_vecchia=prima):
                self.setUp()
                t0 = self.orologio["t"]
                case = {"casa": 1, "persona": 2}
                vecchio, _ = self._pubblica(prima, self._cin(case[prima]))
                self._se_ne_va(vecchio, self._cin(case[prima]))
                self.orologio["t"] += 400 * self.GIORNO
                giovane, stato = self._pubblica(dopo, self._cin(case[dopo]))
                self.assertEqual((stato["giorni"], stato["posto"]), (0, 2))
                self._se_ne_va(giovane, self._cin(case[dopo]))
                # torna con l'email «persona» e pubblica la casa di «casa»
                stato = self._pubblica("persona", self._cin(1))[1]
                self.assertEqual((stato["inizio_ts"], stato["posto"]), (t0, 1))

    # ── nessuno porta via i giorni a un altro (voce 454) ────────────────────────────────
    def test_lo_stesso_telefono_non_lega_due_persone(self):
        """Il telefono si divide in famiglia e in ufficio, ed e' facoltativo: legarci una storia
        punisce chi lo scrive e non ferma chi lo lascia vuoto."""
        tel = "+39 333 9000003"
        for resta in (True, False):
            for giorni in (20, 100, 400):
                with self.subTest(il_primo_resta=resta, giorni=giorni):
                    self.setUp()
                    primo, _ = self._pubblica("primo", self._cin(1), telefono=tel)
                    self.orologio["t"] += giorni * self.GIORNO
                    if not resta:
                        self._se_ne_va(primo, self._cin(1))
                    self.assertEqual(self._pubblica("altro", self._cin(2), telefono=tel)[1],
                                     {"giorni": 0, "posto": 2, "regione": "Lazio",
                                      "inizio_ts": self.orologio["t"]})

    def test_il_telefono_di_un_giovane_non_copre_i_giorni_di_una_casa_vecchia(self):
        vecchio, _ = self._pubblica("vecchio", self._cin(1))
        self.orologio["t"] += 399 * self.GIORNO
        self._pubblica("giovane", self._cin(2), telefono="+39 333 9000004")
        self.orologio["t"] += self.GIORNO
        self._se_ne_va(vecchio, self._cin(1))
        stato = self._pubblica("torna", self._cin(1), telefono="+39 333 9000004")[1]
        self.assertEqual((stato["giorni"], stato["posto"]), (400, 1))

    def test_chi_scrive_la_partita_iva_di_un_altro_non_gli_toglie_niente(self):
        """La partita IVA di un'azienda la legge chiunque. Il sabotatore e' online da piu' giorni
        e la mette nel PROPRIO profilo, prima o dopo che l'abbia scritta il proprietario."""
        piva, iban = {"partita_iva": "12345678903"}, {"iban": "IT60X0542811101000000123456"}
        for prima_il_proprietario in (True, False):
            for se_ne_va in (True, False):
                with self.subTest(prima_il_proprietario=prima_il_proprietario,
                                  il_sabotatore_se_ne_va=se_ne_va):
                    self.setUp()
                    sabota, _ = self._pubblica("sabota", self._cin(1))
                    self.orologio["t"] += 390 * self.GIORNO
                    mio, mia = self._pubblica("mio", self._cin(2))
                    self.assertEqual((mia["giorni"], mia["posto"]), (0, 2))
                    chi = [mio, sabota] if prima_il_proprietario else [sabota, mio]
                    for h in chi:
                        self.orologio["t"] += self.GIORNO
                        self.assertTrue(self.reg.imposta_dati_fiscali(h, piva))
                    if se_ne_va:
                        self._se_ne_va(sabota, self._cin(1))
                    self.assertTrue(self.reg.imposta_dati_fiscali(mio, iban))
                    self.reg.prima_casa_online(mio, self._cin(2))
                    self.assertEqual(self.reg.lancio_di(mio), {**mia, "giorni": 2})
                    self.assertEqual(self.reg.regione_aperta()["presi"], 2)
                    # e se si cancella e torna con la sua email, ritrova la sua
                    self._se_ne_va(mio, self._cin(2))
                    torna = self._iscrivi("mio")
                    self.assertTrue(self.reg.imposta_dati_fiscali(torna, piva))
                    self.assertEqual(self.reg.prima_casa_online(torna, self._cin(2)),
                                     {**mia, "giorni": 2})
                    if prima_il_proprietario:           # anche con la sola partita IVA
                        self._se_ne_va(torna, self._cin(2))
                        nuovo = self._iscrivi("nuovo")
                        self.assertTrue(self.reg.imposta_dati_fiscali(nuovo, piva))
                        self.assertEqual(self.reg.prima_casa_online(nuovo, self._cin(3)),
                                         {**mia, "giorni": 2})

    def test_le_impronte_seguono_la_storia_di_chi_le_ha_lasciate(self):
        """Un secondo account riconosciuto dal codice fiscale passa alla storia vecchia: tutto
        quello che ha lasciato lui -- partita IVA, email, case, anche quella eliminata prima di
        cancellarsi -- la porta con se'. Se no bastava tornare con una di quelle."""
        t0, codice = self.orologio["t"], {"codice_fiscale": "RSSMRA80A01H501U"}
        piva = {"partita_iva": "12345678903"}
        for torna_con in ("partita", "email", "casa"):
            with self.subTest(torna_con=torna_con):
                self.setUp()
                vecchio, _ = self._pubblica("vecchio", self._cin(1, "015"))
                self.assertTrue(self.reg.imposta_dati_fiscali(vecchio, codice))
                self.orologio["t"] += 380 * self.GIORNO
                y, stato = self._pubblica("y", self._cin(2))
                self.assertEqual(stato["posto"], 1, "premessa rotta")
                self.assertTrue(self.reg.imposta_dati_fiscali(y, piva))
                self.orologio["t"] += 20 * self.GIORNO
                self.assertTrue(self.reg.imposta_dati_fiscali(y, codice))
                self.assertEqual(self.reg.lancio_di(y)["inizio_ts"], t0)
                self._se_ne_va(y)
                z = self._iscrivi("y" if torna_con == "email" else "z")
                if torna_con == "partita":
                    self.assertTrue(self.reg.imposta_dati_fiscali(z, piva))
                stato = self.reg.prima_casa_online(z, self._cin(2 if torna_con == "casa" else 3))
                self.assertEqual((stato["inizio_ts"], stato["posto"]), (t0, 0))

    def test_chi_eredita_i_giorni_di_una_casa_si_riconosce_ancora_dal_codice_fiscale(self):
        """Conta da quando QUESTO account e' online, non i giorni che ha ereditato: il codice
        lasciato dal suo primo account viene prima, anche se la casa e' ancora piu' vecchia."""
        t0, codice = self.orologio["t"], {"codice_fiscale": "RSSMRA80A01H501U"}
        primo, _ = self._pubblica("primo", self._cin(1))
        self.orologio["t"] += 200 * self.GIORNO
        altri, _ = self._pubblica("altri", self._cin(2))
        self._se_ne_va(altri, self._cin(2))
        self.orologio["t"] += 100 * self.GIORNO
        self.assertTrue(self.reg.imposta_dati_fiscali(primo, codice))
        self.orologio["t"] += 100 * self.GIORNO
        secondo, stato = self._pubblica("secondo", self._cin(2))
        self.assertEqual(stato["giorni"], 200, "premessa rotta")
        self.orologio["t"] += self.GIORNO
        self.assertTrue(self.reg.imposta_dati_fiscali(secondo, codice))
        self.assertEqual(self.reg.lancio_di(secondo)["inizio_ts"], t0)

    def test_la_casa_online_da_prima_delle_impronte_porta_i_giorni_di_chi_l_aveva(self):
        """Chi era gia' online quando le impronte non c'erano ha le case dopo la prima senza la
        loro riga: la scrive chi cancella l'account, coi giorni veri."""
        primo, stato = self._pubblica("primo", self._cin(1))
        self.orologio["t"] += 95 * self.GIORNO
        self._se_ne_va(primo, self._cin(1), self._cin(2))
        self.assertEqual(self._pubblica("nuovo", self._cin(2))[1],
                         {"giorni": 95, "posto": 1, "regione": "Lazio",
                          "inizio_ts": stato["inizio_ts"]})

    def test_un_codice_lasciato_senza_mai_una_casa_resta_senza_giorni(self):
        """Chi l'ha scritto torna e si riconosce da un ALTRO codice in uno piu' vecchio: le
        impronte che aveva lasciato online prendono quella storia, quelle mai andate online no."""
        t0, vecchio, altrui = self.orologio["t"], "RSSMRA80A01H501U", "VRDLGI75B02H501K"
        primo, _ = self._pubblica("primo", self._cin(1))
        self.assertTrue(self.reg.imposta_dati_fiscali(primo, {"codice_fiscale": vecchio}))
        self._se_ne_va(self._col_codice("gestore", altrui)[0])
        self.orologio["t"] += 400 * self.GIORNO
        self.assertEqual(self._col_codice("gestore", vecchio, self._cin(3))[1]["inizio_ts"], t0)
        self.assertEqual(self._col_codice("vero", altrui, self._cin(2))[1]["giorni"], 0)

    def test_chi_prende_i_giorni_da_una_casa_non_ne_prende_il_posto_tornando(self):
        """Il posto era del proprietario, che lo teneva: chi ha pubblicato la sua casa non l'ha
        mai avuto, e nelle sue impronte non deve esserci. Se no torna per primo e glielo toglie,
        con una casa nuova o ripubblicando proprio quella."""
        for torna_con in (2, 1):
            with self.subTest(torna_con="casa nuova" if torna_con == 2 else "la stessa casa"):
                self.setUp()
                stessa = {"giorni": 30, "regione": "Lazio", "inizio_ts": self.orologio["t"]}
                mio, stato = self._pubblica("mio", self._cin(1))
                self.assertEqual(stato["posto"], 1, "premessa rotta")
                self.orologio["t"] += 30 * self.GIORNO
                altro, stato = self._pubblica("altro", self._cin(1))
                self.assertEqual(stato, {**stessa, "posto": 0}, "premessa rotta")
                self._se_ne_va(mio, self._cin(1))
                self._se_ne_va(altro, self._cin(1))
                self.assertEqual(self._pubblica("altro", self._cin(torna_con))[1],
                                 {**stessa, "posto": 0})
                self.assertEqual(self._pubblica("mio", self._cin(1))[1], {**stessa, "posto": 1})

    def test_i_giorni_presi_da_una_casa_non_passano_a_chi_ha_la_stessa_partita_iva(self):
        """Due soci, una casa ciascuno. Uno si cancella, torna e pubblica una casa che ha gia'
        avuto un altro proprietario: quei giorni li prende lui, non il socio rimasto online."""
        piva = {"partita_iva": "12345678903"}
        prima, _ = self._pubblica("prima", self._cin(9))
        self._se_ne_va(prima, self._cin(9))
        self.orologio["t"] += 380 * self.GIORNO
        uno, due = self._iscrivi("uno"), self._iscrivi("due")
        self.assertTrue(self.reg.imposta_dati_fiscali(uno, piva))
        self.assertTrue(self.reg.imposta_dati_fiscali(due, piva))
        self.reg.prima_casa_online(uno, self._cin(1))
        self.orologio["t"] += 20 * self.GIORNO
        stato = self.reg.prima_casa_online(due, self._cin(2))
        self.assertEqual(stato["giorni"], 20, "premessa rotta")
        self._se_ne_va(uno, self._cin(1))
        self.assertEqual(self._pubblica("uno", self._cin(9))[1]["giorni"], 400)
        self.assertEqual(self.reg.prima_casa_online(due, self._cin(2)), stato)

    def test_i_giorni_presi_da_una_casa_non_toccano_le_impronte_senza_firma(self):
        """Quelle salvate prima di sapere chi le lasciava hanno la firma vuota: sono di tutti,
        cioe' di nessuno. Chi eredita da una casa non deve spostarle insieme alla sua."""
        prima, _ = self._pubblica("prima", self._cin(1))
        self._se_ne_va(prima, self._cin(1))
        self.orologio["t"] += 400 * self.GIORNO
        vecchia = self.reg._firma.impronta("vecchio@posti.it")
        con = self.reg._conn_factory()
        con.execute("INSERT INTO host_impronte (impronta, creato_ts, ts) VALUES (?,?,?)",
                    (vecchia, self.orologio["t"], self.orologio["t"]))
        con.commit()
        self.assertEqual(self._pubblica("altro", self._cin(1))[1]["giorni"], 400)
        self.assertEqual(self._pubblica("vecchio", self._cin(2))[1]["giorni"], 0)

    def test_a_parita_di_giorni_il_codice_di_un_altro_non_da_il_suo_posto(self):
        """Chi ha gia' gli stessi giorni non e' «piu' giovane»: scrivere il codice fiscale di chi
        se n'e' andato non gli deve dare il posto, che aspetta il suo proprietario."""
        codice = "RSSMRA80A01H501U"
        mio, _ = self._col_codice("mio", codice, self._cin(1))
        self.orologio["t"] += self.GIORNO
        altro, stato = self._pubblica("altro", self._cin(1))
        self.assertEqual((stato["giorni"], stato["posto"]), (1, 0), "premessa rotta")
        self._se_ne_va(mio, self._cin(1))
        self.assertTrue(self.reg.imposta_dati_fiscali(altro, {"codice_fiscale": codice}))
        self.assertEqual(self.reg.lancio_di(altro), stato)
        self.assertEqual(self._pubblica("mio", self._cin(1))[1]["posto"], 1)

    def test_e_non_lo_da_nemmeno_se_dall_archivio_manca_la_sua_impronta(self):
        """Di solito a fermarlo e' la sua email, che ha gia' quei giorni. Qui la riga non c'e'
        piu' (un salvataggio vecchio rimesso su): resta il confronto fra le due date."""
        codice = "RSSMRA80A01H501U"
        mio, _ = self._col_codice("mio", codice, self._cin(1))
        self.orologio["t"] += self.GIORNO
        altro, stato = self._pubblica("altro", self._cin(1))
        self.assertEqual((stato["giorni"], stato["posto"]), (1, 0), "premessa rotta")
        self._se_ne_va(mio, self._cin(1))
        con = self.reg._conn_factory()
        self.assertEqual(con.execute("DELETE FROM host_impronte WHERE impronta=?",
                                     (self.reg._firma.impronta("altro@posti.it"),)).rowcount, 1)
        con.commit()
        self.assertTrue(self.reg.imposta_dati_fiscali(altro, {"codice_fiscale": codice}))
        self.assertEqual(self.reg.lancio_di(altro), stato)

    def test_nei_dati_fiscali_non_si_segna_la_casa_o_l_email_di_un_altro(self):
        """Quei due campi accettano qualsiasi scritta, e il CIN sta su ogni annuncio: scriverlo
        li' non deve valere come aver pubblicato quella casa."""
        for campo in self.reg.DELLO_STATO:
            for valore in (self._cin(2), "mio@posti.it"):
                with self.subTest(campo=campo, valore=valore):
                    self.setUp()
                    s, _ = self._pubblica("s", self._cin(1))
                    self.orologio["t"] += 100 * self.GIORNO
                    self.assertTrue(self.reg.imposta_dati_fiscali(s, {campo: valore}))
                    self.assertEqual(self._pubblica("mio", self._cin(2))[1],
                                     {"giorni": 0, "posto": 2, "regione": "Lazio",
                                      "inizio_ts": self.orologio["t"]})

    def test_chi_prende_i_giorni_di_un_altro_account_lascia_una_riga_nel_registro(self):
        """Se il codice fiscale o il CIN li ha scritti un altro, chi protesta deve poter essere
        creduto: nel registro c'e' chi ha ereditato e quando. Chi torna da se' non fa rumore."""
        with self.assertLogs(LOGGER_REGISTRO, level="WARNING") as registro:
            primo, _ = self._pubblica("primo", self._cin(1))
            self._se_ne_va(primo, self._cin(1))
            self.orologio["t"] += self.GIORNO
            torna, _ = self._pubblica("primo", self._cin(1))
            self._se_ne_va(torna, self._cin(1))
            logging.getLogger(LOGGER_REGISTRO).warning("fin qui niente")
            altro, _ = self._pubblica("altro", self._cin(1))
        self.assertEqual(len(registro.records), 2, registro.output)
        self.assertIn(altro, registro.output[1])
        self.assertIn("ereditati", registro.output[1])

    def test_del_telefono_non_resta_nessuna_impronta(self):
        """Non serve piu' a riconoscere nessuno: conservarlo «per la sola prevenzione degli
        abusi», come dice la privacy, non sarebbe vero. E la data d'iscrizione era del parente."""
        tel, nato = "+39 333 9000005", self.orologio["t"]
        primo, _ = self._pubblica("primo", self._cin(1), telefono=tel)
        self.assertEqual(self.reg.deposita_impronte(primo, extra=(self._cin(1),)), 2)
        self.assertEqual(self.reg.cancella_host(primo), 1)
        self.orologio["t"] += self.GIORNO
        self._iscrivi("altro", telefono=tel)
        con = self.reg._conn_factory()
        try:
            nati = [r[0] for r in con.execute("SELECT creato_ts FROM host").fetchall()]
        finally:
            con.close()
        self.assertEqual(nati, [nato + self.GIORNO])

    def test_una_storia_gia_partita_la_sposta_solo_un_codice_lasciato_PRIMA(self):
        """Chi apre un secondo account ha lasciato il suo codice fiscale col primo, prima. Un
        codice comparso altrove quando la mia casa e' gia' online non dice niente di me."""
        codice = {"codice_fiscale": "RSSMRA80A01H501U"}
        for scarto, giorni in ((-1, 40), (0, 0), (1, 0)):
            with self.subTest(secondi_dopo_la_mia_casa=scarto):
                self.setUp()
                primo, _ = self._pubblica("primo", self._cin(1))
                mia = self.orologio["t"] + 40 * self.GIORNO
                istanti = [(mia, lambda: self._pubblica("secondo", self._cin(2))[0]),
                           (mia + scarto,
                            lambda h=primo: self.reg.imposta_dati_fiscali(h, codice))]
                fatti = []
                for quando, cosa in sorted(istanti, key=lambda i: i[0]):
                    self.orologio["t"] = quando
                    fatti.append(cosa())
                secondo = next(f for f in fatti if isinstance(f, str))
                self.orologio["t"] = mia + 2
                self.assertTrue(self.reg.imposta_dati_fiscali(secondo, codice))
                self.assertEqual(self.reg.lancio_di(secondo)["giorni"], giorni)

    def test_un_impronta_rimasta_senza_casa_non_e_una_porta_per_il_sabotaggio(self):
        """Il proprietario si era gia' iscritto una volta e se n'era andato senza pubblicare: la
        sua partita IVA e' in archivio da prima, ma la storia che ci scrive un altro no."""
        piva = {"partita_iva": "12345678903"}
        sabota, _ = self._pubblica("sabota", self._cin(1))
        prova = self._iscrivi("prova")
        self.assertTrue(self.reg.imposta_dati_fiscali(prova, piva))
        self._se_ne_va(prova)
        self.orologio["t"] += 100 * self.GIORNO
        mio, mia = self._pubblica("mio", self._cin(2))
        self.orologio["t"] += self.GIORNO
        self.assertTrue(self.reg.imposta_dati_fiscali(sabota, piva))
        self.assertTrue(self.reg.imposta_dati_fiscali(mio, piva))
        self.assertEqual(self.reg.lancio_di(mio), {**mia, "giorni": 1})

    def test_un_codice_dello_stato_scritto_diverso_e_lo_stesso_codice(self):
        for campo, lasciato, scritto in (
                ("codice_fiscale", "RSSMRA80A01H501U", "rssmra80a01h501u"),
                ("codice_fiscale", "RSSMRA80A01H501U", "RSS MRA 80A01 H501U"),
                ("codice_fiscale", "RSS-MRA-80A01-H501U", "RSSMRA80A01H501U"),
                ("partita_iva", "12345678903", "IT12345678903"),
                ("partita_iva", "it 123 4567 8903", "12345678903")):
            with self.subTest(lasciato=lasciato, scritto=scritto):
                self.setUp()
                primo = self._iscrivi("primo")
                self.assertTrue(self.reg.imposta_dati_fiscali(primo, {campo: lasciato}))
                self.reg.prima_casa_online(primo, self._cin(1))
                self.orologio["t"] += 40 * self.GIORNO
                secondo = self._iscrivi("secondo")
                self.assertTrue(self.reg.imposta_dati_fiscali(secondo, {campo: scritto}))
                stato = self.reg.prima_casa_online(secondo, self._cin(2))
                self.assertEqual((stato["giorni"], stato["posto"]), (40, 0))

    def test_due_numeri_diversi_non_diventano_lo_stesso_numero(self):
        """«IT» si toglie solo davanti a una partita IVA italiana: tutto il resto e' il numero."""
        for uno, altro in (("FR12345678903", "12345678903"), ("IT1234567890", "1234567890"),
                           ("IT123456789030", "123456789030"), ("- -", ". .")):
            with self.subTest(uno=uno, altro=altro):
                self.setUp()
                primo = self._iscrivi("primo")
                self.assertTrue(self.reg.imposta_dati_fiscali(primo, {"partita_iva": uno}))
                self.reg.prima_casa_online(primo, self._cin(1))
                self.orologio["t"] += 40 * self.GIORNO
                secondo = self._iscrivi("secondo")
                self.assertTrue(self.reg.imposta_dati_fiscali(secondo, {"partita_iva": altro}))
                stato = self.reg.prima_casa_online(secondo, self._cin(2))
                self.assertEqual((stato["giorni"], stato["posto"]), (0, 2))

    # ── un posto e' di un host solo (voce 452) ──────────────────────────────────────────
    def test_la_casa_di_un_ex_host_non_cambia_la_storia_di_chi_ne_ha_gia_una(self):
        ex, _ = self._pubblica("ex", self._cin(1), telefono="+39 333 1000001")
        self._se_ne_va(ex, self._cin(1))
        self.orologio["t"] += 100 * self.GIORNO
        h, mia = self._pubblica("io", self._cin(2))
        self.assertEqual((mia["giorni"], mia["posto"]), (0, 2))
        self.orologio["t"] += 5 * self.GIORNO
        dopo = self.reg.prima_casa_online(h, self._cin(1))
        self.assertEqual((dopo["inizio_ts"], dopo["posto"]), (mia["inizio_ts"], 2))
        self.assertEqual(self.reg.regione_aperta()["presi"], 2)
        self.assertEqual(self._pubblica("terzo", self._cin(3))[1]["posto"], 3,
                         "un posto gia' dato e' tornato libero")

    def test_nemmeno_l_email_o_il_telefono_di_un_ex_host_cambiano_una_storia_gia_partita(self):
        ex, _ = self._pubblica("ex", self._cin(1), telefono="+39 333 1000001")
        self._se_ne_va(ex, self._cin(1))
        self.orologio["t"] += 100 * self.GIORNO
        h, mia = self._pubblica("io", self._cin(2))
        with self.reg._conn_factory()._con as con:              # salvata, non lasciata aperta
            cambiate = con.execute("UPDATE host SET telefono='+39 333 1000001', "
                                   "email='ex@posti.it' WHERE host_id=?", (h,)).rowcount
        self.assertEqual(cambiate, 1)
        self.assertEqual(self.reg.prima_casa_online(h, self._cin(3)), mia)

    def test_un_posto_ereditato_lo_tiene_un_host_solo_alla_volta(self):
        codice, inizio = "RSSMRA80A01H501U", self.orologio["t"]
        ex, _ = self._col_codice("ex", codice, self._cin(1))
        self._se_ne_va(ex, self._cin(1))
        self.orologio["t"] += 7 * self.GIORNO
        eredi = [self._col_codice("e%d" % n, codice, self._cin(50 + n)) for n in range(4)]
        self.assertEqual([s["posto"] for _h, s in eredi], [1, 0, 0, 0])
        self.assertEqual({s["inizio_ts"] for _h, s in eredi}, {inizio})
        self.assertEqual(self.reg.regione_aperta()["presi"], 1)
        # chi lo tiene, quando pubblica ancora, continua a tenerlo; se va via, passa a chi viene
        self.assertEqual(self.reg.prima_casa_online(eredi[0][0], self._cin(60))["posto"], 1)
        self.assertEqual(self.reg.cancella_host(eredi[0][0]), 1)
        self.assertEqual(self._col_codice("e9", codice, self._cin(61))[1]["posto"], 1)

    def test_due_posti_con_lo_stesso_numero_in_due_regioni_sono_due_posti(self):
        ex, _ = self._pubblica("ex", self._cin(1))
        self._se_ne_va(ex, self._cin(1))
        self.assertTrue(self.reg.apri_regione("Lombardia"))
        self.assertEqual(self._pubblica("milano", self._cin(2, "015"))[1]["posto"], 1)
        stato = self._pubblica("torna", self._cin(1))[1]
        self.assertEqual((stato["regione"], stato["posto"]), ("Lazio", 1))

    def test_chi_torna_e_trova_il_posto_preso_ritrova_i_giorni_ma_non_il_posto(self):
        codice, inizio = "RSSMRA80A01H501U", self.orologio["t"]
        x, _ = self._col_codice("x", codice, self._cin(1))
        self._se_ne_va(x, self._cin(1))
        self.assertEqual(self._pubblica("gestore", self._cin(1))[1]["posto"], 1)
        self.orologio["t"] += 3 * self.GIORNO
        self.assertEqual(self._col_codice("x2", codice, self._cin(2))[1],
                         {"giorni": 3, "posto": 0, "regione": "Lazio", "inizio_ts": inizio})
        self.assertEqual(self.reg.regione_aperta()["presi"], 1)

    def test_quando_il_posto_si_libera_chi_torna_lo_ritrova(self):
        """Il secondo account aveva i giorni ma non il posto, perche' lo teneva un altro: quando
        torna, dalla sola email o anche dal codice fiscale, il posto e' libero ed e' suo."""
        codice = "RSSMRA80A01H501U"
        x, _ = self._col_codice("x", codice, self._cin(1))
        self._se_ne_va(x, self._cin(1))
        gestore, _ = self._pubblica("gestore", self._cin(1))
        x2, stato = self._col_codice("x2", codice, self._cin(2))
        self.assertEqual(stato["posto"], 0, "premessa rotta")
        self._se_ne_va(x2, self._cin(2))
        self._se_ne_va(gestore, self._cin(1))
        x3, stato = self._pubblica("x2", self._cin(4))
        self.assertEqual(stato["posto"], 1)
        self._se_ne_va(x3, self._cin(4))
        self.assertEqual(self._col_codice("x2", codice, self._cin(5))[1]["posto"], 1)

    def test_un_secondo_account_senza_chiudere_il_primo_non_ricomincia(self):
        cf, piva = "RSSMRA80A01H501U", "12345678903"
        for nome, casa, fiscali in (
                ("casa", 1, {}), ("codice", 2, {"codice_fiscale": cf}),
                ("partita", 2, {"partita_iva": piva})):
            with self.subTest(uguale=nome):
                self.setUp()
                inizio = self.orologio["t"]
                primo = self._iscrivi("primo")
                self.assertTrue(self.reg.imposta_dati_fiscali(
                    primo, {"codice_fiscale": cf, "partita_iva": piva}))
                prima = self.reg.prima_casa_online(primo, self._cin(1))
                self.orologio["t"] += 40 * self.GIORNO
                secondo = self._iscrivi("secondo")
                if fiscali:
                    self.assertTrue(self.reg.imposta_dati_fiscali(secondo, fiscali))
                self.assertEqual(self.reg.prima_casa_online(secondo, self._cin(casa)),
                                 {"giorni": 40, "posto": 0, "regione": "Lazio",
                                  "inizio_ts": inizio})
                self.assertEqual(self.reg.regione_aperta()["presi"], 1)
                self.assertEqual((self.reg.lancio_di(primo)["posto"], prima["posto"]), (1, 1))

    def test_la_casa_lascia_la_sua_impronta_quando_va_online_non_quando_si_cancella(self):
        """Alla cancellazione il CIN si legge solo dalle case pubblicate: una casa sospesa,
        eliminata o col codice cambiato non lascerebbe niente."""
        h, _ = self._pubblica("parte", self._cin(1))
        self.reg.prima_casa_online(h, self._cin(2))
        self._se_ne_va(h)                                       # nessun CIN alla cancellazione
        self.orologio["t"] += 200 * self.GIORNO
        for n, casa in enumerate((1, 2)):
            stato = self._pubblica("torna%d" % n, self._cin(casa))[1]
            self.assertEqual((stato["giorni"], stato["posto"]), (200, 1), "casa %d" % casa)
            self.assertEqual(self.reg.cancella_host(
                self.reg.anzianita_host(limit=1)[0]["host_id"]), 1)

    def test_il_codice_fiscale_scritto_DOPO_riconosce_la_persona(self):
        """Il codice fiscale e la partita IVA li rilascia lo Stato: sono l'unica cosa che puo'
        cambiare una storia gia' partita, e solo con una piu' vecchia."""
        for campo, valore in (("codice_fiscale", "RSSMRA80A01H501U"), ("partita_iva", "12345678903")):
            with self.subTest(campo=campo):
                self.setUp()
                inizio = self.orologio["t"]
                primo, _ = self._pubblica("primo", self._cin(1))
                self.assertTrue(self.reg.imposta_dati_fiscali(primo, {campo: valore}))
                self.orologio["t"] += 40 * self.GIORNO
                secondo, stato = self._pubblica("secondo", self._cin(2))
                self.assertEqual((stato["giorni"], stato["posto"]), (0, 2))
                self.assertTrue(self.reg.imposta_dati_fiscali(secondo, {campo: valore}))
                stato = self.reg.lancio_di(secondo)
                self.assertEqual((stato["inizio_ts"], stato["posto"]), (inizio, 0))
                self.assertEqual(self.reg.lancio_di(primo)["posto"], 1)
                # il posto lasciato non torna libero, ne' subito ne' quando i due se ne vanno
                self.assertEqual(self.reg.regione_aperta()["presi"], 2)
                self.assertEqual(self._pubblica("terzo", self._cin(3))[1]["posto"], 3)
                self._se_ne_va(primo, self._cin(1))
                self._se_ne_va(secondo, self._cin(2))
                self.assertEqual(self.reg.regione_aperta()["presi"], 3)

    def test_chi_scrive_il_codice_fiscale_di_un_account_chiuso_ritrova_il_suo_posto(self):
        inizio, fiscali = self.orologio["t"], {"codice_fiscale": "RSSMRA80A01H501U"}
        primo, _ = self._pubblica("primo", self._cin(1))
        self.assertTrue(self.reg.imposta_dati_fiscali(primo, fiscali))
        self._se_ne_va(primo, self._cin(1))
        self.orologio["t"] += 40 * self.GIORNO
        nuovo, stato = self._pubblica("nuovo", self._cin(2))
        self.assertEqual((stato["giorni"], stato["posto"]), (0, 2))
        self.assertTrue(self.reg.imposta_dati_fiscali(nuovo, fiscali))
        self.assertEqual(self.reg.lancio_di(nuovo), {"giorni": 40, "posto": 1, "regione": "Lazio",
                                                     "inizio_ts": inizio})
        self.assertEqual(self.reg.regione_aperta()["presi"], 2)

    def test_un_codice_fiscale_con_una_storia_piu_nuova_non_cambia_niente(self):
        fiscali = {"codice_fiscale": "RSSMRA80A01H501U"}
        vecchio, mia = self._pubblica("vecchio", self._cin(1))
        self.orologio["t"] += 10 * self.GIORNO
        giovane, _ = self._pubblica("giovane", self._cin(2))
        self.assertTrue(self.reg.imposta_dati_fiscali(giovane, fiscali))
        self.assertTrue(self.reg.imposta_dati_fiscali(vecchio, fiscali))
        dopo = self.reg.lancio_di(vecchio)
        self.assertEqual((dopo["inizio_ts"], dopo["posto"]), (mia["inizio_ts"], 1))

    def test_ripubblicare_con_la_PROPRIA_storia_non_lascia_un_secondo_posto_scritto(self):
        # il suo codice fiscale porta alla SUA storia, dello stesso giorno: non c'e' niente da
        # ereditare, e a ogni casa in piu' resterebbe scritta una riga di posto senza padrone
        h, _ = self._pubblica("una", self._cin(1))
        self.assertTrue(self.reg.imposta_dati_fiscali(h, {"codice_fiscale": "RSSMRA80A01H501U"}))
        self.reg.prima_casa_online(h, self._cin(2))
        con = self.reg._apri()
        try:
            righe = [tuple(r) for r in con.execute("SELECT host_id, posto FROM lancio_host")]
        finally:
            con.close()
        self.assertEqual(righe, [(h, 1)])

    def test_i_dati_fiscali_senza_una_casa_online_non_fanno_partire_i_giorni(self):
        h = self._iscrivi("prima-i-dati")
        self.assertTrue(self.reg.imposta_dati_fiscali(h, {"codice_fiscale": "RSSMRA80A01H501U"}))
        self.assertIsNone(self.reg.lancio_di(h)["inizio_ts"])
        self.orologio["t"] += 30 * self.GIORNO
        stato = self.reg.prima_casa_online(h, self._cin(1))
        self.assertEqual((stato["giorni"], stato["posto"]), (0, 1))

    def test_una_storia_piu_NUOVA_non_ne_copre_una_vecchia(self):
        t0 = self.orologio["t"]
        a, _ = self._pubblica("a", self._cin(1))
        self._se_ne_va(a, self._cin(1))
        self.orologio["t"] += 50 * self.GIORNO
        b, _ = self._pubblica("b", self._cin(2))
        self.reg.deposita_impronte(b, extra=(self._cin(1),))
        self.assertEqual(self._pubblica("c", self._cin(1))[1]["inizio_ts"], t0)

    def test_un_deposito_di_PRIMA_di_questa_regola_vale_la_data_di_iscrizione(self):
        """Archivio gia' in produzione: le impronte vecchie non hanno il giorno della prima
        casa. Vale la data d'iscrizione, senza posto: mai regalare altri giorni."""
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.execute("CREATE TABLE host_impronte (impronta TEXT PRIMARY KEY, "
                    "creato_ts INTEGER NOT NULL, ts INTEGER NOT NULL)")
        vecchia = self.orologio["t"] - 200 * self.GIORNO
        con.execute("INSERT INTO host_impronte VALUES (?,?,?)",
                    (FirmaQuote(SEG).impronta(self._cin(1)), vecchia, vecchia))
        con.commit()
        reg = RegistroHost(lambda: _ConnCondivisa(con), FirmaQuote(SEG),
                           orologio=lambda: self.orologio["t"])
        self.assertTrue(reg.apri_regione("Lazio"))
        h = self._iscrivi("tornato", reg)
        self.assertEqual(reg.prima_casa_online(h, self._cin(1)),
                         {"giorni": 200, "posto": 0, "regione": "", "inizio_ts": vecchia})
        nuovo = self._iscrivi("nuovo", reg)
        self.assertEqual(reg.prima_casa_online(nuovo, self._cin(2))["posto"], 1)

    # ── ingressi storti e archivio rotto ────────────────────────────────────────────
    def test_un_host_che_non_c_e_non_prende_il_posto(self):
        for storto in ("", None, 123, "h_inesistente"):
            self.assertEqual(self.reg.prima_casa_online(storto, self._cin(1)), self.NIENTE)
        self.assertEqual(self.reg.regione_aperta()["presi"], 0)

    def test_senza_un_host_vero_non_si_prende_il_lucchetto_dell_archivio(self):
        """Il lucchetto di scrittura mette in fila tutti gli altri: per un nome vuoto o che non
        e' un nome si legge soltanto."""
        for storto in ("", None, 123):
            fatti = []
            reale = self.reg._conn_factory()._con
            reale.set_trace_callback(fatti.append)
            try:
                self.assertEqual(self.reg.prima_casa_online(storto, self._cin(1)), self.NIENTE)
            finally:
                reale.set_trace_callback(None)
            self.assertTrue(fatti, "premessa rotta: non si vede cosa arriva all'archivio")
            self.assertEqual([f for f in fatti if f.startswith("BEGIN")], [], repr(storto))

    def test_giorni_illeggibili_non_regalano_niente_e_gridano(self):
        h, _stato = self._pubblica("rotto", self._cin(1))
        self._rompi("FROM host h")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            self.assertEqual(self.reg.lancio_di(h), self.NIENTE)
        self._pretendi_traccia(cm)

    def test_i_giorni_si_contano_sull_ora_data_e_mai_sotto_zero(self):
        h, stato = self._pubblica("tempo", self._cin(1))
        t0 = stato["inizio_ts"]
        self.assertEqual(self.reg.lancio_di(h, ora_ts=t0 + 90 * self.GIORNO - 1)["giorni"], 89)
        self.assertEqual(self.reg.lancio_di(h, ora_ts=t0 + 90 * self.GIORNO)["giorni"], 90)
        self.assertEqual(self.reg.lancio_di(h, ora_ts=t0 - 5)["giorni"], 0)
        self.orologio["t"] += 3 * self.GIORNO
        for storto in (True, "9", 1.5, None):
            self.assertEqual(self.reg.lancio_di(h, ora_ts=storto)["giorni"], 3)
            self.assertEqual(self.reg.anzianita_host(ora_ts=storto)[0]["giorni"], 3)

    def _pretendi_traccia(self, cm):
        self.assertEqual([r.levelno for r in cm.records], [logging.ERROR])
        self.assertIsInstance(cm.records[0].exc_info, tuple)
        self.assertTrue(issubclass(cm.records[0].exc_info[0], sqlite3.OperationalError))

    def test_regione_non_scritta_su_archivio_rotto_e_un_NO_e_grida(self):
        self._rompi("INSERT INTO lancio_regioni")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            self.assertIs(self.reg.apri_regione("Lombardia"), False)
        self._pretendi_traccia(cm)
        self.assertEqual(self.reg.regione_aperta()["regione"], "Lazio")

    def test_regione_illeggibile_non_e_NESSUNA_regione_e_grida(self):
        self._rompi("FROM lancio_regioni")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            self.assertIsNone(self.reg.regione_aperta())
        self._pretendi_traccia(cm)

    def test_prima_casa_non_scritta_grida_non_da_il_posto_e_libera_l_archivio(self):
        h = self._iscrivi("sfortunato")
        reale = self._rompi("INSERT OR REPLACE INTO lancio_host")
        with self.assertLogs(LOGGER_REGISTRO, level="ERROR") as cm:
            stato = self.reg.prima_casa_online(h, self._cin(1))
        self._pretendi_traccia(cm)
        self.assertEqual(stato, {"giorni": 0, "posto": 0, "regione": "", "inizio_ts": None})
        self.assertFalse(reale.in_transaction, "l'archivio e' rimasto chiuso a meta' scrittura")
        # e al giro dopo, ad archivio sano, il posto arriva
        self.reg._conn_factory = lambda: _ConnCondivisa(reale)
        self.assertEqual(self.reg.prima_casa_online(h, self._cin(1))["posto"], 1)


class TestIlViesMutoNonToglieLaConferma(unittest.TestCase):
    """Voce 316: online incassa solo chi ha la partita IVA «valida». Se il VIES non risponde
    mentre l'host risalva i suoi dati, «errore» non deve coprire quella conferma; una risposta
    vera (qui «non_valida») invece la copre, e «errore» si scrive su chi conferma non ne ha."""

    def test_errore_copre_tutto_tranne_una_conferma(self):
        numero = "IT01234567890"
        for prima, dopo, resta in (("valida", "errore", "valida"),
                                   ("valida", "non_valida", "non_valida"),
                                   ("valida", "valida", "valida"),
                                   ("non_valida", "errore", "errore")):
            with self.subTest(prima=prima, dopo=dopo):
                reg = crea_registro_host(":memory:", SEG)
                chi = reg.registra("h@m.it", "passwordlunga", accetta_termini=True).host_id
                self.assertTrue(reg.imposta_dati_fiscali(chi, {"partita_iva": numero}))
                self.assertTrue(reg.registra_verifica_piva(chi, numero, prima, "P1", "ROSSI"))
                scritto = reg.registra_verifica_piva(chi, numero, dopo, "P2", "BIANCHI")
                info = reg.info_host(chi)
                self.assertIs(scritto, resta == dopo)
                self.assertEqual(
                    (info["piva_vies_esito"], info["piva_vies_prova"], info["piva_vies_nome"]),
                    (dopo, "P2", "BIANCHI") if scritto else (prima, "P1", "ROSSI"))


class TestIlCambioPasswordChiudeIGettoniDiPrima(unittest.TestCase):
    """D3 (busta 6): il gettone d'accesso dell'host restava valido fino alla scadenza (30
    giorni) anche dopo il cambio o il ripristino della password. Chi aveva rubato un gettone
    restava dentro il pannello -- annunci, prenotazioni, dati per i bonifici -- anche dopo che
    l'host, accorgendosene, aveva cambiato la password: cioe' proprio il gesto con cui si
    caccia un intruso non lo cacciava.

    Fonti (D25): OWASP ASVS (le altre sessioni si chiudono dopo il cambio di un fattore
    d'autenticazione); Django, «Session invalidation on password change» (la sessione porta
    un'impronta della password e non vale piu' quando la password cambia). Qui l'impronta e'
    la stessa che usa gia' il link di ripristino (`fp`): nessuna colonna nuova.
    """

    def setUp(self):
        self.orologio = {"t": 1_700_000_000}
        self.reg = crea_registro_host(":memory:", SEG, orologio=lambda: self.orologio["t"])
        self.e = self.reg.registra("host@mail.it", "passwordlunga", accetta_termini=True)
        self.assertTrue(self.e.ok)

    def test_il_CAMBIO_della_password_chiude_tutti_i_gettoni_di_prima(self):
        rubato = self.reg.login("host@mail.it", "passwordlunga").token
        self.assertEqual(self.e.host_id, self.reg.verifica_token(rubato))
        cambio = self.reg.cambia_password(self.e.host_id, "passwordlunga", "nuovapassword1")
        self.assertTrue(cambio.ok)
        self.assertIsNone(self.reg.verifica_token(rubato),
                          "un gettone di PRIMA del cambio password apre ancora il pannello")
        self.assertIsNone(self.reg.verifica_token(self.e.token),
                          "il gettone della registrazione sopravvive al cambio password")
        self.assertEqual(self.e.host_id, self.reg.verifica_token(cambio.token),
                         "il gettone NUOVO, dato a chi ha cambiato la password, non vale")

    def test_il_RIPRISTINO_della_password_chiude_tutti_i_gettoni_di_prima(self):
        rubato = self.reg.login("host@mail.it", "passwordlunga").token
        link = self.reg.token_reset_password("host@mail.it")
        esito = self.reg.reset_password(link, "nuovapassword1")
        self.assertTrue(esito.ok)
        self.assertIsNone(self.reg.verifica_token(rubato),
                          "un gettone di PRIMA del ripristino apre ancora il pannello")
        self.assertEqual(self.e.host_id, self.reg.verifica_token(esito.token))

    def test_un_gettone_SENZA_impronta_o_con_un_impronta_SBAGLIATA_non_entra(self):
        senza = self.reg._firma.codifica({"tipo": "host_token", "host_id": self.e.host_id,
                                          "email": "host@mail.it",
                                          "exp": self.orologio["t"] + 100})
        self.assertIsNone(self.reg.verifica_token(senza),
                          "un gettone firmato ma senza l'impronta della password entra")
        for fp in ("0" * 16, None, 7, ""):
            falso = self.reg._firma.codifica({"tipo": "host_token", "host_id": self.e.host_id,
                                              "email": "host@mail.it", "fp": fp,
                                              "exp": self.orologio["t"] + 100})
            self.assertIsNone(self.reg.verifica_token(falso),
                              "un gettone con impronta %r entra" % (fp,))

    def test_un_cambio_password_RIFIUTATO_non_butta_fuori_nessuno(self):
        tok = self.reg.login("host@mail.it", "passwordlunga").token
        self.assertFalse(self.reg.cambia_password(self.e.host_id, "sbagliata!!", "nuova12345").ok)
        self.assertEqual(self.e.host_id, self.reg.verifica_token(tok),
                         "un tentativo FALLITO di cambio password ha chiuso le sessioni")

    def test_la_pagina_dell_host_TIENE_il_gettone_nuovo_dopo_il_cambio_password(self):
        # Il server, cambiata la password, restituisce un gettone nuovo: se la pagina non lo
        # conserva, l'host che ha appena cambiato la propria password viene buttato fuori
        # alla richiesta successiva (il vecchio non vale piu').
        import os
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy",
                               "host.html"), encoding="utf-8") as f:
            pagina = f.read()
        inizio = pagina.find("getElementById('lnkPwCh')")
        self.assertGreater(inizio, 0, "il gestore del cambio password non c'e' piu' in host.html")
        fine = pagina.find("\n};", inizio)
        gestore = pagina[inizio:fine]
        self.assertIn("/api/host/cambia_password", gestore)
        self.assertIn("r.data.token", gestore,
                      "la pagina non legge il gettone nuovo dalla risposta del cambio password")
        self.assertIn("localStorage.setItem('bookinvip_host_token',r.data.token)", gestore,
                      "la pagina non conserva il gettone nuovo dopo il cambio password")


if __name__ == "__main__":
    unittest.main()
