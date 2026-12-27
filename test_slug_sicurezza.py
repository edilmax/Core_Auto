"""Test FASE 1 (collaudo) — SICUREZZA slug: niente XSS/traversal dal catalogo.

BUG trovato in collaudo 2026-07-15 (stored XSS, provato): `valida_scheda` accettava QUALSIASI
stringa come `slug`. Lo slug e' auto-generato e ripulito da `fase83._slug_unico` SOLO se l'host
non lo manda; ma via API l'host poteva mandarne uno suo, e uno slug nuovo non ha proprietario
-> `_verifica_proprieta` lo consentiva. Lo slug finisce poi nel frontend dentro:
  - il popup mappa:  onclick="apri('<slug>')"        -> `x');alert(1);//`  = injection JS
  - le card:         data-slug="<slug>"              -> `a" onmouseover=…` = injection HTML
  - gli URL:         /api/catalogo/<slug>            -> `../../etc/passwd` = traversal
FIX alla radice (fase57 `_norm_slug`): lo slug e' NORMALIZZATO a SOLO [a-z0-9-]. Si normalizza
(non si rifiuta) ed e' DETERMINISTICO, cosi' gli import per id esterno (fase77) restano stabili
e il dedup per slug continua a funzionare.
"""
from __future__ import annotations

import os
import re
import unittest

from fase57_vetrina import SLUG_MAX, valida_scheda

SLUG_OK = re.compile(r"^[A-Za-z0-9-]+$")   # il case si PRESERVA: lo slug e' identita'


def _valida(slug):
    return valida_scheda({"host_id": "h", "slug": slug, "titolo": "T", "citta": "Roma",
                          "prezzo_notte_cents": 10000, "capacita": 2})


class TestSlugSicurezza(unittest.TestCase):

    def test_payload_xss_neutralizzati(self):
        """Nessun apice/parentesi/tag puo' entrare nel catalogo (erano injection nel frontend)."""
        cattivi = ["x');alert(1);//",
                   'a" onmouseover=alert(1) x="',
                   "<script>alert(1)</script>",
                   "'; DROP TABLE alloggi;--",
                   "casa<img src=x onerror=alert(1)>"]
        for s in cattivi:
            ok, err, sch = _valida(s)
            self.assertTrue(ok, "%r: atteso normalizzato, non respinto (%s)" % (s, err))
            self.assertRegex(sch.slug, SLUG_OK, "%r -> slug ancora pericoloso: %r" % (s, sch.slug))
            for ch in "'\"<>();/\\":
                self.assertNotIn(ch, sch.slug, "%r: carattere %r sopravvissuto" % (s, ch))

    def test_path_traversal_neutralizzato(self):
        """Lo slug sta negli URL: niente punti/slash o si esce dalla cartella."""
        ok, _, sch = _valida("../../etc/passwd")
        self.assertTrue(ok)
        self.assertEqual(sch.slug, "etc-passwd")
        self.assertNotIn("..", sch.slug)
        self.assertNotIn("/", sch.slug)

    def test_slug_legittimi_invariati(self):
        """NON deve rompere gli annunci esistenti ne' gli import per id esterno (fase77).

        Il MAIUSCOLO va PRESERVATO: lo slug e' un'identita'. Regressione vera presa dalla suite:
        col `.lower()` le sim pubblicavano 'casa-R' ma lo trovavano salvato 'casa-r' -> le
        prenotazioni non maturavano -> saltava il premio referral (2 failure).
        """
        for s in ("casa-a-roma", "12345678", "bella-casa-2", "casa-R", "casa-refB"):
            ok, _, sch = _valida(s)
            self.assertTrue(ok)
            self.assertEqual(sch.slug, s, "slug legittimo alterato: %r -> %r" % (s, sch.slug))

    def test_normalizzazione_deterministica(self):
        """Stesso input -> stesso slug: il dedup per slug degli import deve restare stabile."""
        for s in ("Bella Casa_Roma", "Appartamento  Centro!!", "ÀÉÎÕÜ casa"):
            primo = _valida(s)[2].slug
            for _ in range(5):
                self.assertEqual(_valida(s)[2].slug, primo)
            self.assertRegex(primo, SLUG_OK)

    def test_slug_vuoto_dopo_pulizia_respinto(self):
        """Se dopo la pulizia non resta nulla, non e' un identificatore: respinto."""
        for s in ('"""', "!!!", "///", "  ", "<>"):
            ok, err, _ = _valida(s)
            self.assertFalse(ok, "%r doveva essere respinto" % s)
            self.assertEqual(err, "slug_non_valido")

    def test_slug_non_stringa_respinto(self):
        for s in (None, 123, [], {}):
            self.assertFalse(_valida(s)[0], "%r doveva essere respinto" % (s,))

    def test_lunghezza_limitata(self):
        """Slug lungo ma plausibile -> TAGLIATO a SLUG_MAX (resta un identificatore)."""
        ok, _, sch = _valida("a" * 200)          # entro LIMITE_CAMPO (256)
        self.assertTrue(ok)
        self.assertLessEqual(len(sch.slug), SLUG_MAX)

    def test_ripulire_due_volte_non_cambia_l_indirizzo(self):
        """Chi controlla e chi salva puliscono ognuno per conto suo (voci 391 e 392): l'indirizzo
        pulito, ripulito, dev'essere lo stesso. Si prova ogni posto del trattino attorno al
        taglio; dove il trattino non cade in fondo il risultato resta quello di sempre."""
        for prima in range(1, SLUG_MAX + 3):
            with self.subTest(lettere_prima_del_trattino=prima):
                una = _valida("-" + "a" * prima + "-" + "b" * SLUG_MAX)[2].slug
                intero = ("a" * prima + "-" + "b" * SLUG_MAX)[:SLUG_MAX]
                atteso = intero[:-1] if prima == SLUG_MAX - 1 else intero
                self.assertEqual((atteso, atteso), (una, _valida(una)[2].slug))

    def test_slug_assurdo_respinto(self):
        """Oltre LIMITE_CAMPO (256) resta respinto come prima del fix: anti-abuso, non e' un id."""
        self.assertFalse(_valida("a" * 300)[0])


class TestXssFrontend(unittest.TestCase):
    """GUARDIA: i campi scritti dall'host non devono finire GREZZI dentro innerHTML.

    BUG trovato in collaudo 2026-07-15 (provato): `valida_scheda` accetta il `titolo` cosi' com'e'
    (giusto: il titolo vero va conservato) — ma `cardHtml` lo interpolava senza escape dentro
    innerHTML e dentro attributi (`alt="${a.titolo}"`, `src="${a.thumbnail}"`). Payload accettati:
    `<img src=x onerror=alert(1)>`, `Casa " onload=alert(1) x="` -> XSS STORED contro gli OSPITI.
    FIX: escape all'USCITA (`esc()`), che e' il punto giusto (il modale usa gia' textContent).
    """
    def setUp(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "index.html"), encoding="utf-8") as f:
            self.html = f.read()

    def test_funzione_esc_esiste(self):
        """Dal 2026-07-18 (app.js FONTE UNICA, commit 125d6f7) l'escaper non vive piu'
        DENTRO la pagina: la pagina DEVE agganciarsi alla fonte unica (`const esc = BV.esc`)
        e l'implementazione vera, con TUTTE e 5 le entita', vive in deploy/app.js.
        (La vecchia pretesa `function esc(` in pagina contraddiceva la guardia
        anti-duplicazione di test_app_js: una copia locale oggi e' VIETATA.)"""
        self.assertIn("const esc = BV.esc", self.html,
                      "index.html: manca l'aggancio alla fonte unica dell'escape")
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("BV.esc =", js, "app.js: manca l'escaper centrale BV.esc")
        for ch in ("&amp;", "&lt;", "&gt;", "&quot;", "&#39;"):
            self.assertIn(ch, js, "BV.esc deve coprire anche %s" % ch)

    def test_campi_host_sempre_escapati(self):
        """Nessun `${a.CAMPO}` nudo: i campi dell'host passano SEMPRE da esc()."""
        nudi = re.findall(r"\$\{a\.(titolo|citta|paese|thumbnail|slug)\}", self.html)
        self.assertEqual(nudi, [], "campi host interpolati SENZA esc(): %s" % nudi)

    def test_admin_testi_liberi_escapati(self):
        """admin.html: i testi scritti da UTENTI non devono finire grezzi nel pannello ADMIN.

        Il piu' pericoloso e' `motivo` della controversia: lo scrive l'OSPITE (non serve nemmeno
        essere host) e veniva reso senza escape -> eseguiva nel browser dell'admin, cioe' sul
        profilo con TUTTI i poteri. Idem `titolo` (host). La chat (`m.testo`) era gia' escapata.
        """
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "admin.html"), encoding="utf-8") as f:
            adm = f.read()
        self.assertIn("const esc = BV.esc", adm,
                      "admin.html: manca l'aggancio alla fonte unica dell'escape")
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("&#39;", js, "BV.esc deve coprire anche l'apice singolo")
        for campo in ("c.motivo", "c.titolo", "m.testo"):
            nudi = re.findall(r"\$\{" + re.escape(campo) + r"[^}]*\}", adm)
            for n in nudi:
                self.assertIn("esc(", n, "admin.html: %s reso SENZA esc() -> %s" % (campo, n))

    def test_diventa_host_citta_waitlist_escapata(self):
        """diventa-host.html: la "citta" della waitlist la digita un VISITATORE QUALSIASI.

        Catena PROVATA: POST /api/domanda con citta=`<img src=x onerror=alert(1)>` -> accettato
        (201); GET /api/domanda/citta la ritorna grezza; la pagina la rendeva con `cap(c.citta)`
        in innerHTML -> eseguiva. `cap()` capitalizza soltanto: NON e' una difesa. Vittima: chi
        apre la pagina PUBBLICA che recluta gli host. Barriera d'ingresso: zero (nessun account).
        """
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "deploy", "diventa-host.html"), encoding="utf-8") as f:
            h = f.read()
        self.assertIn("const esc", h, "diventa-host.html: manca la funzione di escape")
        nudi = re.findall(r"\$\{cap\(c\.citta\)\}", h)
        self.assertEqual(nudi, [], "diventa-host.html: citta' della waitlist resa SENZA esc()")
        self.assertIn("esc(cap(c.citta))", h, "la citta' deve passare da esc()")

    def test_popup_mappa_escapato(self):
        """Il popup mappa mette lo slug dentro onclick="apri('...')": deve passare da esc()."""
        self.assertNotIn("+p.slug+", self.html,
                         "popup mappa: slug non escapato dentro onclick (injection JS)")


if __name__ == "__main__":
    unittest.main()
