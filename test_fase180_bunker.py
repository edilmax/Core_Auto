# -*- coding: utf-8 -*-
"""IL DEDICATO DI fase180_bunker — il secondo fattore e la sessione blindata del super-admin.

Fino al 2026-09-06 questo modulo non aveva un test dedicato: il Giudice lo dichiarava NON
GIUDICABILE (46 punti mai esaminati). Tutto in memoria: una FirmaQuote con un segreto di
prova e un orologio iniettato. NESSUNA chiamata al bunker vero, nessuna rete, nessun segreto
letto dall'ambiente.

Il TOTP si prova contro il VETTORE DELLO STANDARD (RFC 6238, Appendice B: segreto ASCII
«12345678901234567890», SHA-1, T=59 s -> «94287082» a 8 cifre, cioe' «287082» a 6): un
giudice esterno, non il nostro stesso codice.

VISTA ROSSA (2026-09-06, con l'editor, ripristino byte-identico sha256): fase180:140 `<=` -> `<`
(la sessione vale ANCORA nel secondo esatto della scadenza) ->
`test_la_sessione_scade_nel_secondo_esatto_e_non_un_secondo_dopo` ROSSO; fase180:142 il
confronto dell'IP tolto (`False`) -> `test_un_token_rubato_da_un_altro_ip_e_negato` ROSSO.
"""
import base64
import unittest

from fase59_concierge import FirmaQuote
from fase180_bunker import (DURATA_SESSIONE_SEC, Bunker, _codice_at, crea_bunker,
                            genera_segreto, otpauth_uri, verifica_totp)

SEGRETO_RFC = base64.b32encode(b"12345678901234567890").decode("ascii")   # RFC 6238 App. B


class _Orologio:
    def __init__(self, t=1_700_000_000.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def avanza(self, sec):
        self.t += sec


# Le password di prova stanno in costanti, come in test_marca_temporale_server (`bunker_password=PW`):
# passate come stringhe letterali contano per bandit come segreti cablati (B106).
PW = "Pass@word1"
PW_ACCENTI = "càffè-Ünïcode"
PW_VUOTA = ""
PW_X = "x"


def _bunker(**kw):
    oro = _Orologio()
    base = dict(totp_secret=SEGRETO_RFC, password=PW, break_glass="ROMPI-VETRO")
    base.update(kw)
    return crea_bunker(FirmaQuote(b"S" * 32), orologio=oro, **base), oro


class TestIlTOTP(unittest.TestCase):

    def test_il_codice_coincide_col_vettore_dello_standard_RFC_6238(self):
        # T=59 s -> contatore 1 -> 94287082 (8 cifre) -> ultime 6: 287082
        self.assertEqual(_codice_at(SEGRETO_RFC, 1), "287082")
        self.assertTrue(verifica_totp(SEGRETO_RFC, "287082", ora=59, finestra=0))
        # T=1111111109 s -> contatore 37037036 -> 07081804 -> 081804
        self.assertEqual(_codice_at(SEGRETO_RFC, 37037036), "081804")
        self.assertTrue(verifica_totp(SEGRETO_RFC, "081804", ora=1111111109, finestra=0))

    def test_la_finestra_accetta_un_passo_prima_e_dopo_e_rifiuta_due(self):
        ora = 1_700_000_000
        t = ora // 30
        for d, atteso in ((-1, True), (0, True), (1, True), (-2, False), (2, False)):
            self.assertEqual(verifica_totp(SEGRETO_RFC, _codice_at(SEGRETO_RFC, t + d), ora=ora),
                             atteso, "drift di %d passi" % d)
        self.assertTrue(verifica_totp(SEGRETO_RFC, _codice_at(SEGRETO_RFC, t + 2), ora=ora, finestra=2))

    def test_i_codici_malformati_e_i_segreti_vuoti_o_rotti_sono_rifiutati(self):
        ora = 1_700_000_000
        buono = _codice_at(SEGRETO_RFC, ora // 30)
        for codice in (None, 123456, "", "12345", "1234567", "12a456", " ", buono + "0"):
            self.assertFalse(verifica_totp(SEGRETO_RFC, codice, ora=ora), repr(codice))
        self.assertTrue(verifica_totp(SEGRETO_RFC, " %s " % buono, ora=ora), "gli spazi attorno si tolgono")
        self.assertFalse(verifica_totp("", buono, ora=ora))
        self.assertFalse(verifica_totp(None, buono, ora=ora))
        self.assertFalse(verifica_totp("!!!non-base32!!!", buono, ora=ora), "segreto rotto -> False, mai un'eccezione")

    def test_un_codice_con_cifre_NON_latine_e_sbagliato_non_un_errore_del_server(self):
        """Voce 301 (22/12): `isdigit()` dice di si' anche alle cifre arabe, a tutta larghezza e agli
        esponenti; `compare_digest` su quelle lancia TypeError e la porta rispondeva 500 invece di 403."""
        b, oro = _bunker()
        ora = int(oro())
        buono = _codice_at(SEGRETO_RFC, ora // 30)
        for zero in (0x0660, 0x06F0, 0x0966, 0xFF10):
            strano = "".join(chr(zero + int(c)) for c in buono)
            self.assertTrue(strano.isdigit(), "misura non valida: non sono cifre")
            self.assertFalse(verifica_totp(SEGRETO_RFC, strano, ora=ora), repr(strano))
            self.assertEqual(b.verifica_secondo_fattore(strano), "", repr(strano))
        self.assertFalse(verifica_totp(SEGRETO_RFC, chr(0xB2) * 6, ora=ora))
        self.assertEqual(b.verifica_secondo_fattore(buono), "totp", "il codice giusto deve passare")

    def test_il_segreto_generato_e_base32_e_l_uri_lo_porta_intero(self):
        seg = genera_segreto()
        self.assertEqual(len(seg), 32)
        self.assertTrue(base64.b32decode(seg + "=" * (-len(seg) % 8)))
        uri = otpauth_uri(seg, account="capo", issuer="BookinVIP")
        self.assertTrue(uri.startswith("otpauth://totp/BookinVIP%3Acapo?secret=" + seg))
        self.assertIn("&digits=6&period=30", uri)
        self.assertIn("algorithm=SHA1", uri)


class TestIlSecondoFattore(unittest.TestCase):

    def test_riconosce_totp_password_e_break_glass_e_rifiuta_il_resto(self):
        b, oro = _bunker()
        self.assertEqual(b.verifica_secondo_fattore(_codice_at(SEGRETO_RFC, int(oro()) // 30)), "totp")
        self.assertEqual(b.verifica_secondo_fattore("Pass@word1"), "password")
        self.assertEqual(b.verifica_secondo_fattore("  Pass@word1 "), "password", "gli spazi attorno si tolgono")
        self.assertEqual(b.verifica_secondo_fattore("ROMPI-VETRO"), "break_glass")
        for sbagliato in ("Pass@word2", "000000", "", "   ", None, 12, b"Pass@word1"):
            self.assertEqual(b.verifica_secondo_fattore(sbagliato), "", repr(sbagliato))

    def test_una_password_con_accenti_funziona_e_una_sbagliata_con_accenti_non_esplode(self):
        b, _ = _bunker(password=PW_ACCENTI)
        self.assertEqual(b.verifica_secondo_fattore("càffè-Ünïcode"), "password")
        self.assertEqual(b.verifica_secondo_fattore("càffè-Ünïcodé"), "", "diverso, senza TypeError")

    def test_un_codice_vuoto_non_apre_mai_nemmeno_con_password_vuota(self):
        b, _ = _bunker(totp_secret=PW_VUOTA, password=PW_VUOTA, break_glass="")
        self.assertFalse(b.configurato)
        self.assertEqual(b.verifica_secondo_fattore(""), "")
        b2, _ = _bunker(totp_secret=PW_VUOTA, password=PW_VUOTA, break_glass="X")
        self.assertTrue(b2.configurato)
        self.assertEqual(b2.verifica_secondo_fattore(""), "")
        self.assertEqual(b2.verifica_secondo_fattore("X"), "break_glass")

    def test_configurato_vuole_la_firma_E_almeno_un_fattore(self):
        self.assertFalse(Bunker(None, password=PW_X).configurato)
        self.assertFalse(Bunker(FirmaQuote(b"S" * 32)).configurato)
        self.assertTrue(Bunker(FirmaQuote(b"S" * 32), totp_secret=SEGRETO_RFC).configurato)


class TestLaSessioneBlindata(unittest.TestCase):

    def test_una_sessione_appena_creata_vale_dal_suo_ip_e_porta_iat_ed_exp(self):
        b, oro = _bunker()
        tok = b.crea_sessione("203.0.113.5")
        self.assertIsInstance(tok, str)
        esito = b.valida_sessione(tok, "203.0.113.5")
        self.assertTrue(esito["ok"], esito)
        self.assertEqual(esito["iat"], int(oro()))
        self.assertEqual(esito["exp"], int(oro()) + DURATA_SESSIONE_SEC)
        self.assertEqual(DURATA_SESSIONE_SEC, 15 * 60, "policy del fondatore: quindici minuti")

    def test_la_sessione_scade_nel_secondo_esatto_e_non_un_secondo_dopo(self):
        b, oro = _bunker()
        tok = b.crea_sessione("1.2.3.4")
        oro.avanza(DURATA_SESSIONE_SEC - 1)
        self.assertTrue(b.valida_sessione(tok, "1.2.3.4")["ok"], "un secondo prima vale ancora")
        oro.avanza(1)
        self.assertEqual(b.valida_sessione(tok, "1.2.3.4"), {"ok": False, "motivo": "sessione_scaduta"},
                         "nel secondo esatto della scadenza NON vale piu' (exp <= ora)")

    def test_un_token_rubato_da_un_altro_ip_e_negato(self):
        b, _ = _bunker()
        tok = b.crea_sessione("1.2.3.4")
        self.assertEqual(b.valida_sessione(tok, "5.6.7.8"), {"ok": False, "motivo": "ip_non_coincidente"})
        self.assertEqual(b.valida_sessione(tok, ""), {"ok": False, "motivo": "ip_non_coincidente"})
        self.assertTrue(b.valida_sessione(tok, "1.2.3.4")["ok"])

    def test_un_token_manomesso_o_di_un_altro_tipo_e_negato(self):
        b, oro = _bunker()
        tok = b.crea_sessione("1.2.3.4")
        rotto = tok[:-3] + ("AAA" if not tok.endswith("AAA") else "BBB")
        self.assertEqual(b.valida_sessione(rotto, "1.2.3.4")["motivo"], "sessione_assente_o_manomessa")
        for vuoto in (None, "", "x", 42):
            self.assertEqual(b.valida_sessione(vuoto, "1.2.3.4")["motivo"], "sessione_assente_o_manomessa")
        # un token FIRMATO BENE ma di un altro tipo (un voucher) non e' una sessione del bunker
        firma = FirmaQuote(b"S" * 32)
        altro = firma.codifica({"k": "voucher", "exp": int(oro()) + 999, "ip": "1.2.3.4", "nonce": "n"})
        self.assertEqual(b.valida_sessione(altro, "1.2.3.4")["motivo"], "sessione_assente_o_manomessa")

    def test_la_scadenza_si_controlla_PRIMA_dell_ip(self):
        b, oro = _bunker()
        tok = b.crea_sessione("1.2.3.4")
        oro.avanza(DURATA_SESSIONE_SEC)
        self.assertEqual(b.valida_sessione(tok, "9.9.9.9")["motivo"], "sessione_scaduta")

    def test_l_esci_chiude_subito_quella_e_TUTTE_le_altre_sessioni(self):
        """Voci 286-288 (21/12): una scheda che butta la sua sessione senza dirlo al server, un «Esci»
        non riuscito e poi la scheda ricaricata: la sessione restava VIVA sul server fino alla
        scadenza, e nessuno poteva piu' chiuderla. Ora un «Esci» riuscito, dallo STESSO indirizzo
        della sessione (22/12, errore A), chiude TUTTE le sessioni del bunker, anche quelle di un
        altro indirizzo. Fino al 21/12 qui si pretendeva il contrario («l'altra sessione vive»):
        cambiata apposta, scritto nella consegna."""
        b, oro = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        oro.avanza(1)
        t2 = b.crea_sessione("1.2.3.4")
        t3 = b.crea_sessione("5.6.7.8")
        self.assertNotEqual(t1, t2)
        self.assertTrue(b.revoca(t1, "1.2.3.4"))
        for tok, ip in ((t1, "1.2.3.4"), (t2, "1.2.3.4"), (t3, "5.6.7.8")):
            self.assertEqual(b.valida_sessione(tok, ip), {"ok": False, "motivo": "sessione_revocata"},
                             "dopo «Esci» una sessione e' ancora VIVA sul server")
        self.assertFalse(b.revoca("spazzatura"))
        self.assertFalse(b.revoca(None))
        self.assertFalse(b.revoca(FirmaQuote(b"S" * 32).codifica({"k": "bunker", "exp": 1})),
                         "senza nonce non c'e' niente da revocare")

    def test_un_esci_da_un_ALTRO_indirizzo_o_senza_indirizzo_chiude_solo_quella_sessione(self):
        """Errore A della /code-review (21/12): `revoca` svuotava tutto senza guardare l'indirizzo,
        e con una sessione aperta rubata chi l'aveva rubata buttava fuori tutti. Ora svuota tutto
        SOLO se l'indirizzo di chi esce coincide con quello della sessione; senza indirizzo (il
        default sicuro) o da un altro indirizzo chiude solo quella sessione."""
        b, oro = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        t2 = b.crea_sessione("1.2.3.4")
        t3 = b.crea_sessione("5.6.7.8")
        self.assertTrue(b.revoca(t1))                                    # senza indirizzo
        self.assertEqual(b.valida_sessione(t1, "1.2.3.4"), {"ok": False, "motivo": "sessione_revocata"})
        self.assertTrue(b.valida_sessione(t2, "1.2.3.4")["ok"], "un «Esci» SENZA indirizzo ha chiuso le altre")
        self.assertTrue(b.valida_sessione(t3, "5.6.7.8")["ok"], "un «Esci» SENZA indirizzo ha chiuso le altre")
        self.assertTrue(b.revoca(t2, "9.9.9.9"))                         # da un altro indirizzo
        self.assertEqual(b.valida_sessione(t2, "1.2.3.4"), {"ok": False, "motivo": "sessione_revocata"})
        self.assertTrue(b.valida_sessione(t3, "5.6.7.8")["ok"], "un «Esci» da un ALTRO indirizzo ha chiuso le altre")

    def test_l_esci_dice_cosa_ha_chiuso(self):
        """Rilievo delle revisioni del 22/12 (silent-failure-hunter e /code-review): `revoca`
        rispondeva True sia quando chiudeva TUTTE le sessioni, sia quando ne chiudeva una sola, sia
        quando non chiudeva niente, e il registro dell'«Esci» non poteva dire cosa era successo.
        «una» e' il caso da allarme: una sessione VIVA chiusa da chi non e' al suo indirizzo."""
        b, _ = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        t2 = b.crea_sessione("1.2.3.4")
        t3 = b.crea_sessione("1.2.3.4")
        self.assertEqual(b.revoca(t1, "9.9.9.9"), "una")
        self.assertEqual(b.revoca(t1, "1.2.3.4"), "gia_chiusa")
        self.assertEqual(b.revoca(t2, "1.2.3.4"), "tutte")
        self.assertEqual(b.valida_sessione(t3, "1.2.3.4")["motivo"], "sessione_revocata",
                         "misura non valida: «tutte» non ha chiuso la terza")
        self.assertEqual(b.revoca(t3), "gia_chiusa")
        self.assertEqual(b.revoca("spazzatura"), "", "un token storto non chiude niente e lo dice")

    def test_l_esci_RIPETUTO_da_un_altra_rete_dice_ancora_che_le_altre_restano_aperte(self):
        """Voce 296 (c): se la risposta «una» si perde per strada, al secondo tentativo il server diceva
        «gia_chiusa» e l'avviso non usciva. «gia_una» = gia' chiusa, chiesta da un altro indirizzo, e
        qualche ALTRA sessione vale ancora. Nell'altra direzione tace: nessuna altra aperta, altre solo
        scadute, oppure stesso indirizzo."""
        b, oro = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        self.assertEqual(b.revoca(t1, "9.9.9.9"), "una")
        self.assertEqual(b.revoca(t1, "9.9.9.9"), "gia_chiusa", "nessun'altra sessione aperta: niente da dire")
        oro.avanza(10)
        t2 = b.crea_sessione("1.2.3.4")
        self.assertEqual(b.revoca(t1, "9.9.9.9"), "gia_una")
        self.assertEqual(b.revoca(t1), "gia_una", "senza indirizzo vale come un altro indirizzo")
        self.assertEqual(b.revoca(t1, "1.2.3.4"), "gia_chiusa")
        self.assertTrue(b.valida_sessione(t2, "1.2.3.4")["ok"], "ripetere «Esci» ha chiuso un'altra sessione")
        oro.avanza(DURATA_SESSIONE_SEC)
        self.assertEqual(b.revoca(t1, "9.9.9.9"), "gia_chiusa", "l'altra e' scaduta: non resta aperta")

    def test_due_ingressi_nello_stesso_secondo_sono_due_sessioni(self):
        """Il codice della sessione era indirizzo + secondo (visto il 21/12): due dispositivi sulla
        stessa rete che entrano nello stesso secondo ricevevano la STESSA sessione, e l'«Esci» di
        uno chiudeva l'altro (la sua sala si richiudeva senza un perche'). OWASP Session
        Management Cheat Sheet: ogni sessione unica, da un generatore casuale sicuro.
        Dalla sera del 21/12 «Esci» le chiude tutte APPOSTA (voci 286-288): la seconda meta' di
        questa prova, che pretendeva l'altra viva dopo l'«Esci», e' stata tolta per questo."""
        b, oro = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        t2 = b.crea_sessione("1.2.3.4")              # stesso indirizzo, stesso secondo
        self.assertNotEqual(t1, t2, "due ingressi hanno ricevuto la stessa sessione")
        self.assertTrue(b.valida_sessione(t1, "1.2.3.4")["ok"])
        self.assertTrue(b.valida_sessione(t2, "1.2.3.4")["ok"], "il secondo ingresso ha spento il primo")

    def test_un_riavvio_chiude_tutte_le_sessioni_anche_quelle_gia_chiuse(self):
        """Voce 288 (21/12): l'elenco delle sessioni annullate stava solo in memoria, e un riavvio
        lo perdeva: la sessione chiusa con «Esci» tornava VIVA. Ora valgono solo le sessioni nate
        in QUESTO processo: dopo un riavvio (ogni deploy) si rientra nel bunker."""
        firma, oro = FirmaQuote(b"S" * 32), _Orologio()
        prima = crea_bunker(firma, password=PW, orologio=oro)
        chiusa = prima.crea_sessione("1.2.3.4")
        aperta = prima.crea_sessione("1.2.3.4")
        self.assertTrue(prima.revoca(chiusa))
        dopo = crea_bunker(firma, password=PW, orologio=oro)      # stesso segreto, processo nuovo
        for tok in (chiusa, aperta):
            self.assertEqual(dopo.valida_sessione(tok, "1.2.3.4"), {"ok": False, "motivo": "sessione_revocata"},
                             "dopo il riavvio una sessione del processo di prima e' VIVA")

    def test_un_token_firmato_bene_ma_MAI_emesso_non_e_una_scheda_rimasta_aperta(self):
        """22/12, /code-review: un token con la NOSTRA firma che nessun ingresso ha creato vuol dire che la
        chiave della firma e' in mano a qualcuno. Era `sessione_revocata`, cioe' WARNING nel server: nessun
        allarme. Le tre schede oneste (chiusa con «Esci», chiusa insieme alle altre, nata prima di un
        riavvio) restano `sessione_revocata`, fino all'ultimo secondo prima della scadenza."""
        firma, oro = FirmaQuote(b"S" * 32), _Orologio()
        b = crea_bunker(firma, password=PW, orologio=oro)

        def finto(iat, durata=DURATA_SESSIONE_SEC):
            return firma.codifica({"k": "bunker", "exp": iat + durata, "ip": "1.2.3.4", "iat": iat, "nonce": "f" * 32})

        def motivo(quale, tok):
            esito = quale.valida_sessione(tok, "1.2.3.4")
            self.assertFalse(esito["ok"], "una sessione mai emessa apre il bunker")
            return esito["motivo"]

        nata = int(oro())
        oro.avanza(5)
        self.assertEqual(motivo(b, finto(nata + 1)), "sessione_mai_emessa", "nata dopo l'avvio e mai emessa")
        self.assertEqual(motivo(b, finto(nata, DURATA_SESSIONE_SEC + 1)), "sessione_mai_emessa",
                         "dura piu' di quanto diamo noi")
        self.assertEqual(motivo(b, finto(nata)), "sessione_revocata", "puo' essere del processo di prima")
        # la stessa sessione falsa mandata all'«Esci», che non chiede la chiave admin: era «gia_chiusa», un avviso
        self.assertEqual(b.revoca(finto(nata + 1), "1.2.3.4"), "mai_emessa")
        self.assertEqual(b.revoca(finto(nata), "1.2.3.4"), "gia_chiusa", "puo' essere del processo di prima")
        # date scritte male: il nostro ingresso scrive sempre interi. Sollevavano un errore al posto dell'allarme
        for campo, valore, atteso in (("iat", None, "sessione_mai_emessa"), ("iat", "x", "sessione_mai_emessa"),
                                      ("iat", True, "sessione_mai_emessa"), ("exp", None, "sessione_assente_o_manomessa"),
                                      ("exp", "x", "sessione_assente_o_manomessa")):
            storta = firma.codifica(dict({"k": "bunker", "exp": nata + 600, "ip": "1.2.3.4", "iat": nata,
                                          "nonce": "e" * 32}, **{campo: valore}))
            self.assertEqual((motivo(b, storta), b.revoca(storta, "1.2.3.4")), (atteso, "mai_emessa"), (campo, valore))
        # le schede oneste
        chiusa, sorella = b.crea_sessione("1.2.3.4"), b.crea_sessione("1.2.3.4")
        sola = b.crea_sessione("9.9.9.9")
        self.assertEqual(b.revoca(chiusa, "1.2.3.4"), "tutte")
        spenta = b.crea_sessione("1.2.3.4")
        self.assertEqual(b.revoca(spenta, "5.6.7.8"), "una")
        oro.avanza(DURATA_SESSIONE_SEC - 1)
        b.crea_sessione("1.2.3.4")                          # un ingresso nuovo pulisce le scadute, non queste
        for nome, tok in (("chiusa con «Esci»", chiusa), ("chiusa insieme", sorella), ("spenta da fuori", spenta)):
            self.assertEqual(motivo(b, tok), "sessione_revocata", nome)
        self.assertEqual(b.valida_sessione(sola, "9.9.9.9")["motivo"], "sessione_revocata", "altra rete, chiusa insieme")
        self.assertEqual(b.revoca(chiusa, "1.2.3.4"), "gia_chiusa", "ripetere «Esci» non e' un furto")
        dopo = crea_bunker(firma, password=PW, orologio=oro)
        self.assertEqual(motivo(dopo, chiusa), "sessione_revocata", "nata prima del riavvio")
        oro.avanza(1)
        b.crea_sessione("1.2.3.4")
        self.assertEqual(b._chiuse, {}, "l'elenco delle chiuse cresce per sempre: le scadute non si tolgono")
        self.assertEqual(b.revoca(chiusa, "1.2.3.4"), "gia_chiusa", "ne' ripeterlo dopo la scadenza")

    def test_un_token_gia_morto_non_chiude_le_sessioni_nate_dopo(self):
        """Il confine della cura: solo una sessione APERTA chiude le altre. Un token gia' chiuso o
        scaduto (rubato e vecchio, o la scheda dimenticata) non deve buttare fuori chi e' entrato
        dopo; la risposta resta True, perche' quel token e' davvero morto. Gli «Esci» arrivano
        dallo STESSO indirizzo (22/12): e' l'unico caso in cui un token aperto chiude tutto, quindi
        l'unico in cui questo confine si vede."""
        b, oro = _bunker()
        vecchio = b.crea_sessione("1.2.3.4")
        self.assertTrue(b.revoca(vecchio, "1.2.3.4"))
        nuovo = b.crea_sessione("1.2.3.4")
        self.assertTrue(b.revoca(vecchio, "1.2.3.4"), "un token gia' chiuso resta chiuso: la risposta e' la stessa")
        self.assertTrue(b.valida_sessione(nuovo, "1.2.3.4")["ok"], "un token gia' chiuso ha chiuso un ingresso nuovo")
        oro.avanza(DURATA_SESSIONE_SEC - 1)
        ultimo = b.crea_sessione("1.2.3.4")
        oro.avanza(1)                                        # `nuovo` scade in questo secondo esatto
        self.assertTrue(b.revoca(nuovo, "1.2.3.4"))
        self.assertTrue(b.valida_sessione(ultimo, "1.2.3.4")["ok"], "un token scaduto ha chiuso un ingresso vivo")

    def test_trenta_ingressi_e_un_esci_nello_stesso_istante(self):
        """Gara (regola degli attrezzi: 20+ richieste nello STESSO istante, con una barriera): il
        server serve piu' richieste insieme, e l'elenco delle sessioni si legge e si cambia da tutte.
        Nessuna deve esplodere, ogni ingresso e' una sessione diversa, e dopo un «Esci» finale non
        resta viva nessuna."""
        import threading
        b, _ = _bunker()
        primo = b.crea_sessione("1.2.3.4")
        n = 30
        barriera = threading.Barrier(n + 1)
        token, errori = [], []

        def entra():
            try:
                barriera.wait()
                token.append(b.crea_sessione("1.2.3.4"))
            except Exception as e:  # noqa: BLE001 - la gara deve dire COSA e' esploso
                errori.append(repr(e))

        def esce():
            try:
                barriera.wait()
                b.revoca(primo, "1.2.3.4")
            except Exception as e:  # noqa: BLE001
                errori.append(repr(e))
        fili = [threading.Thread(target=entra) for _ in range(n)] + [threading.Thread(target=esce)]
        for f in fili:
            f.start()
        for f in fili:
            f.join(10)
        self.assertEqual(errori, [], "la gara ha fatto esplodere il bunker")
        self.assertEqual(len(token), n)
        self.assertEqual(len(set(token)), n, "due ingressi nello stesso istante hanno la stessa sessione")
        self.assertFalse(b.valida_sessione(primo, "1.2.3.4")["ok"], "la sessione che ha fatto «Esci» vive")
        vivi = [t for t in token if b.valida_sessione(t, "1.2.3.4")["ok"]]
        if vivi:
            self.assertTrue(b.revoca(vivi[0], "1.2.3.4"))
        self.assertEqual([t for t in token if b.valida_sessione(t, "1.2.3.4")["ok"]], [],
                         "dopo l'ultimo «Esci» resta viva una sessione")

    def test_sequenze_casuali_di_ingressi_uscite_tempo_e_riavvii(self):
        """property-based-testing (Trail of Bits; Hypothesis gia' nel progetto, seme fisso come in
        test_fase83_server; 22/12, cura 286-288): un modello scritto a parte dice, dopo ogni gesto,
        quali sessioni devono valere e cosa deve rispondere «Esci»; il bunker vero deve dire lo
        stesso su sequenze casuali di ingressi da due indirizzi, uscite da qualunque indirizzo (o
        senza), tempo che passa fino alla scadenza esatta e riavvii (un riavvio chiude tutto)."""
        from hypothesis import given, settings, strategies as st
        ip_noti = ["1.2.3.4", "5.6.7.8"]
        gesto = st.one_of(
            st.tuples(st.just("entra"), st.sampled_from(ip_noti)),
            st.tuples(st.just("esci"), st.integers(0, 7), st.sampled_from(ip_noti + ["9.9.9.9", None])),
            st.tuples(st.just("tempo"), st.sampled_from([0, 1, DURATA_SESSIONE_SEC - 1, DURATA_SESSIONE_SEC])),
            st.tuples(st.just("riavvio")),
        )

        @settings(max_examples=300, deadline=None, derandomize=True, database=None)
        @given(st.lists(gesto, max_size=25))
        def prova(gesti):
            firma, oro = FirmaQuote(b"S" * 32), _Orologio()
            b = crea_bunker(firma, password=PW, orologio=oro)
            sessioni = []                                   # [token, indirizzo, scadenza, aperta]
            for g in gesti:
                ora = int(oro())
                if g[0] == "entra":
                    sessioni.append([b.crea_sessione(g[1]), g[1], ora + DURATA_SESSIONE_SEC, True])
                elif g[0] == "esci" and sessioni:
                    s = sessioni[g[1] % len(sessioni)]
                    viva = s[3] and s[2] > ora
                    altre = any(x[3] and x[2] > ora for x in sessioni)
                    atteso = (("tutte" if g[2] == s[1] else "una") if viva
                              else "gia_una" if altre and g[2] != s[1] else "gia_chiusa")
                    self.assertEqual(b.revoca(s[0], g[2]), atteso, (g, s[1:], ora))
                    for x in (sessioni if atteso == "tutte" else [s] if atteso == "una" else []):
                        x[3] = False
                elif g[0] == "tempo":
                    oro.avanza(g[1])
                elif g[0] == "riavvio":
                    b = crea_bunker(firma, password=PW, orologio=oro)
                    for x in sessioni:
                        x[3] = False
                ora = int(oro())
                for tok, ip, scadenza, aperta in sessioni:
                    self.assertEqual(b.valida_sessione(tok, ip)["ok"], aperta and scadenza > ora,
                                     (g, ip, scadenza, ora))
                    altro = ip_noti[1] if ip == ip_noti[0] else ip_noti[0]
                    self.assertFalse(b.valida_sessione(tok, altro)["ok"], "una sessione vale da un altro indirizzo")
        prova()

    def test_il_registro_delle_sessioni_vive_si_pulisce_delle_scadute(self):
        """Era la pulizia della lista dei revocati; dal 21/12 sera l'elenco e' quello delle sessioni
        APERTE, e si pulisce a ogni ingresso: su un server che gira per mesi non deve crescere."""
        b, oro = _bunker()
        t1 = b.crea_sessione("1.2.3.4")
        self.assertEqual(len(b._vive), 1)
        oro.avanza(DURATA_SESSIONE_SEC)          # t1 e' scaduta: al prossimo ingresso si butta
        b.crea_sessione("1.2.3.4")
        self.assertEqual(len(b._vive), 1, "resta solo la sessione nuova")
        self.assertNotIn(b._firma.decodifica(t1)["nonce"], b._vive)

    def test_senza_firma_non_si_creano_ne_valgono_sessioni(self):
        b = Bunker(None, password=PW_X, orologio=lambda: 1.0)
        self.assertIsNone(b.crea_sessione("1.2.3.4"))
        self.assertEqual(b.valida_sessione("qualunque", "1.2.3.4"), {"ok": False, "motivo": "bunker_non_configurato"})
        self.assertFalse(b.revoca("qualunque"))

    def test_una_firma_che_esplode_non_fa_esplodere_il_bunker(self):
        class _FirmaRotta:
            def codifica(self, d):
                raise RuntimeError("segreto perso")

            def decodifica(self, t):
                return None
        b = Bunker(_FirmaRotta(), password=PW_X, orologio=lambda: 1.0)
        self.assertIsNone(b.crea_sessione("1.2.3.4"))


if __name__ == "__main__":
    unittest.main()
