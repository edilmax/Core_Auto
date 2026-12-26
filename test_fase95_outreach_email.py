"""Test Fase 95 - Outreach durevole. Store iniettato, niente rete, deterministico."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fase89_jurisdiction_outreach import Contatto, FonteStub
from fase95_outreach_email import (MotoreOutreachDurevole, StoreOptOut,
                                   StoreOptOutMemoria, adatta_invio_email,
                                   crea_motore_outreach_durevole)

C_US = Contatto(nome="Hotel Sun", email="info@hotelsun.com", paese="US",
                contatto_pubblico_business=True, base_legale="B2B_contatto_pubblico")


class ProviderFinto:
    def __init__(self, ok=True):
        self.inviate = []
        self._ok = ok

    def invia(self, dest, oggetto, corpo):
        self.inviate.append((dest, oggetto, corpo))
        return self._ok


class TestStoreOptOut(unittest.TestCase):
    def test_aggiungi_contiene_durevole(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "oo.json")
        s = StoreOptOut(p)
        self.assertFalse(s.contiene("a@b.com"))
        s.aggiungi("A@B.com")
        self.assertTrue(s.contiene("a@b.com"))                 # normalizzato
        self.assertTrue(StoreOptOut(p).contiene("a@b.com"))    # ricaricato da disco
        os.remove(p)
        os.rmdir(d)

    def test_idempotente_e_vuoto_ignorato(self):
        s = StoreOptOutMemoria()
        self.assertTrue(s.aggiungi("x@y.com"))
        self.assertTrue(s.aggiungi("x@y.com"))                 # due volte = ok
        self.assertFalse(s.aggiungi(""))
        self.assertEqual(s.tutti(), ["x@y.com"])

    def test_lettura_file_assente_vuoto(self):
        self.assertEqual(StoreOptOut("/percorso/che/non/esiste.json").tutti(), [])

    # -- la lista che C'E' ma NON SI LEGGE (variante della voce 345, 26/12) ----------------------
    # Letta come vuota, il primo «non scrivetemi» nuovo la riscriveva con un indirizzo solo:
    # spariti tutti gli altri, e la pagina diceva «Disiscritto».
    VECCHI = ["a@b.com", "c@d.com", "e@f.com"]

    def _lista_su_disco(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        p = os.path.join(d, "oo.json")
        for e in self.VECCHI:
            self.assertTrue(StoreOptOut(p).aggiungi(e))
        self.assertEqual(self.VECCHI, StoreOptOut(p).tutti(), "PREMESSA: lista scritta")
        return p

    @staticmethod
    def _legge_male(p):
        """Solo la LETTURA di quel file fallisce, come con un errore del disco."""
        vera = open

        def apri(percorso, modo="r", *a, **k):
            if percorso == p and "r" in modo:
                raise OSError(5, "Input/output error")
            return vera(percorso, modo, *a, **k)
        return mock.patch("builtins.open", side_effect=apri)

    def test_lista_ILLEGGIBILE_un_nuovo_disiscritto_non_cancella_gli_altri(self):
        p = self._lista_su_disco()
        with self._legge_male(p):
            try:
                StoreOptOut(p).aggiungi("nuovo@x.com")
            except OSError:
                pass                                       # dirlo va bene, cancellare no
        self.assertEqual([], sorted(set(self.VECCHI) - set(StoreOptOut(p).tutti())),
                         "questi avevano detto «non scrivetemi» e sono spariti dalla lista")

    def test_lista_ROTTA_non_si_riscrive_da_capo(self):
        p = self._lista_su_disco()
        with open(p, encoding="utf-8") as f:
            rotta = f.read()[:-5]
        with open(p, "w", encoding="utf-8") as f:
            f.write(rotta)
        try:
            StoreOptOut(p).aggiungi("nuovo@x.com")
        except ValueError:
            pass
        with open(p, encoding="utf-8") as f:
            resta = f.read()
        self.assertIn(rotta, resta,          # tale e quale: l'ultimo indirizzo era gia' tagliato
                      "la lista rotta si poteva recuperare a mano: e' stata sovrascritta")

    def test_lista_ILLEGGIBILE_non_si_scrive_a_nessuno(self):
        p = self._lista_su_disco()
        self.assertTrue(StoreOptOut(p).aggiungi(C_US.email))
        m = MotoreOutreachDurevole(StoreOptOut(p), giurisdizioni_permesse=["US"])
        self.assertIs(False, m.consentito(C_US)[0], "PREMESSA: a lista sana non gli si scrive")
        # il motore legge la lista UNA volta, quando nasce: e' li' che la lettura deve fallire
        with self._legge_male(p):
            try:
                m = MotoreOutreachDurevole(StoreOptOut(p), giurisdizioni_permesse=["US"])
                ok = m.consentito(C_US)[0]
            except OSError:
                ok = False                                 # non partire va bene
        self.assertIs(False, ok, "lista illeggibile: si scrive a chi ha detto di no")

    def test_se_la_scrittura_FALLISCE_non_si_dice_disiscritto(self):
        p = self._lista_su_disco()
        with mock.patch("fase95_outreach_email.os.replace", side_effect=OSError(28, "disco pieno")):
            try:
                fatto = StoreOptOut(p).aggiungi("nuovo@x.com")
            except OSError:
                fatto = False
        self.assertNotIn("nuovo@x.com", StoreOptOut(p).tutti(), "PREMESSA: non scritto")
        self.assertIs(False, fatto, "indirizzo NON salvato e la risposta e' «fatto»")


class TestMotoreOutreachDurevole(unittest.TestCase):
    def test_optout_persiste_tra_riavvii(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "oo.json")
        m1 = MotoreOutreachDurevole(StoreOptOut(p), giurisdizioni_permesse=["US"])
        m1.opt_out("info@hotelsun.com")
        # "riavvio": nuovo motore, stesso file -> l'opt-out è ancora attivo
        m2 = MotoreOutreachDurevole(StoreOptOut(p), giurisdizioni_permesse=["US"])
        ok, motivo = m2.consentito(C_US)
        self.assertFalse(ok)
        self.assertEqual(motivo, "opt_out")
        os.remove(p)
        os.rmdir(d)

    def test_preload_da_store(self):
        store = StoreOptOutMemoria(["info@hotelsun.com"])
        m = MotoreOutreachDurevole(store, giurisdizioni_permesse=["US"])
        ok, motivo = m.consentito(C_US)
        self.assertFalse(ok)
        self.assertEqual(motivo, "opt_out")

    def test_invio_reale_e_optout_bloccano(self):
        store = StoreOptOutMemoria()
        m = MotoreOutreachDurevole(store, giurisdizioni_permesse=["US"])
        prov = ProviderFinto()
        invia = adatta_invio_email(prov)
        rep = m.esegui(FonteStub([C_US]), paese="US", concorrenti_bps=[2500],
                       invia=invia)
        self.assertEqual(rep["inviati"], 1)
        self.assertEqual(len(prov.inviate), 1)
        # ora si disiscrive -> seconda campagna: zero invii
        m.opt_out("info@hotelsun.com")
        rep2 = m.esegui(FonteStub([C_US]), paese="US", concorrenti_bps=[2500],
                        invia=invia)
        self.assertEqual(rep2["inviati"], 0)
        self.assertEqual(rep2["motivi"].get("opt_out"), 1)


class TestAdattatoreEmail(unittest.TestCase):
    def test_gated_senza_provider(self):
        self.assertFalse(adatta_invio_email(None)("a@b.com", "o", "c", "en"))

    def test_email_invalida_false(self):
        self.assertFalse(adatta_invio_email(ProviderFinto())("nonvalida", "o", "c", "en"))

    def test_isolato_provider_esplode(self):
        class Boom:
            def invia(self, *a):
                raise RuntimeError("smtp giu")
        self.assertFalse(adatta_invio_email(Boom())("a@b.com", "o", "c", "en"))

    def test_factory_durevole(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "oo.json")
        m = crea_motore_outreach_durevole(percorso_optout=p, giurisdizioni_permesse=["US"])
        m.opt_out("x@y.com")
        self.assertTrue(StoreOptOut(p).contiene("x@y.com"))
        os.remove(p)
        os.rmdir(d)


if __name__ == "__main__":
    unittest.main()
