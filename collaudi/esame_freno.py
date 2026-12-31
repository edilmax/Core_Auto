# -*- coding: utf-8 -*-
"""🛑 L'ESAME DEL FRENO AI BONIFICI — coi conti storti nessun host e' pagato da solo (Blocco 1).

La casella: se i conti dei soldi non tornano, o non si leggono, nessun bonifico parte da solo; un
conto storto di una prenotazione ferma quella, uno che non si sa di chi e' li ferma tutti; il
fondatore e' avvisato; i soldi restano dove sono e ripartono una volta sola, quando una persona ha
guardato e lo dice dal pannello.
Qui gli ospiti pagano e confermano su un sistema con gli archivi su FILE, i guasti si scrivono negli
archivi, il giro orario e' quello del sorgente vivo e Stripe e' un finto che si ricorda i bonifici:
si guarda quali bonifici partono.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se un ospite non paga o non conferma la premessa manca e l'esame si
     ferma ROSSO («NON ESEGUITO»), senza scrivere la casella;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDelFrenoNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_freno.py
    python collaudi/esame_freno.py --guasto paga-lo-stesso     <- deve nominare quegli anelli
    python collaudi/esame_freno.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import esame_percorso_ruoli as ruoli  # noqa: E402
import scheda  # noqa: E402
from esame_catene_admin import _PostaCheTiene, _StripeCheAccetta  # noqa: E402
from esame_contatti import PremessaMancante, _pretendi, giudica  # noqa: E402
from piano import BLOCCHI  # noqa: E402

BLOCCO = 1
MARCA = "se i conti dei soldi non tornano, o non si riescono a leggere"
COMANDO = "python collaudi/esame_freno.py --scrivi"
TUTTI = "*"
# scritti a mano dalla casella: in quale archivio del banco sta ogni registro dei soldi
REGISTRI = (("p.db", "pendenti"), ("g.db", "garanzia"), ("payout.db", "payout"),
            ("fin.db", "libro_giornale"))

GUASTI = {
    "ferma-i-sani": "il freno si tira anche quando i conti tornano",
    "senza-rilettura": "un conto visto storto una volta ferma, senza rileggerlo",
    "paga-lo-stesso": "la porta dei bonifici non chiede piu' se i conti tornano",
    "uno-ferma-tutti": "il conto storto di una prenotazione ferma anche le altre",
    "a-mano-passa": "«Lo pago io a mano» non guarda i conti",
    "solo-il-giro": "fra un giro e l'altro i conti non si rifanno",
    "avviso-muto": "l'email al fondatore non parte",
    "avviso-ogni-ora": "lo stesso fermo manda un'email a ogni giro",
    "riparte-da-solo": "un fermo sparisce quando il conto torna, senza una persona",
    "fermo-in-memoria": "un riavvio dimentica i fermi",
    "porta-aperta": "«Ho guardato» lo preme chiunque abbia la chiave, senza il secondo fattore",
    "non-riparte": "«Ho guardato» dice di si' e il bonifico resta fermo",
    "guardato-per-sempre": "un guasto guardato una volta non ferma mai piu'",
    "non-letto-vale-ok": "un registro che non si legge passa per un registro a posto",
    "sotto-zero-passa": "un importo sotto zero di cui non si sa il padrone non ferma nessuno",
    "freno-rotto-passa": "se il fermo non si riesce a scrivere i bonifici partono",
    "controllo-rotto-passa": "se il controllo dei conti si rompe i bonifici partono",
    "paga-piu-del-dovuto": "il bonifico non si confronta con quello che spetta all'host",
    "conti-di-tutti-vecchi": "fra un giro e l'altro i conti di tutti non si rileggono",
    "guardato-alla-cieca": "«Ho guardato» toglie anche un registro che ancora non si legge",
    "cieco-ricordato": "un registro illeggibile guardato una volta non ferma mai piu'",
    "giornale-spento-passa": "senza il giornale dei soldi il conto si salta e si paga",
    "garanzia-mai-nata-passa": "una garanzia che non c'e' vale come una chiusa a favore dell'host",
    "verifica-cieca-passa": "se la verifica dell'host non si legge si paga lo stesso",
    "debiti-ciechi-passano": "se i debiti dell'host non si leggono si paga intero",
}

NON_GUARDA = (
    "Stripe vero: qui e' un finto che accetta e si ricorda ogni bonifico",
    "i conti sbagliati che nessuno dei cinque invarianti conosce: il freno vede quelli che loro vedono",
    "tutte le sequenze di pagamenti, disdette e rimborsi (`test_macchina_dei_soldi`, col freno nel giro)",
    "le stanze vendute due volte: le grida il giro, non fermano un bonifico",
    "se il fondatore legge l'email, e il bonifico che fa lui dalla sua banca",
    "se l'host riceve troppo poco: il freno guarda che non riceva troppo",
    "un guasto nato nei secondi fra la lettura del giro e i suoi bonifici: lo vede il giro dopo",
    "una copia degli archivi lasciata accanto a quelli veri: si guarda la cartella prima di "
    "mettere online",
    "gli archivi veri: prima di mettere online il freno gli invarianti devono dare zero sul server",
    "il pulsante nella pagina (`TestIlRiquadroDelPannello`, `collaudi/esame_catene_admin.py`)",
)


def condizione(blocchi=None):
    """Il testo ESATTO della casella, trovato per MARCA. Se non e' una sola ci si ferma."""
    blocchi = BLOCCHI if blocchi is None else blocchi
    trovate = [c for b in blocchi if b["ordine"] == BLOCCO for c in b["finito_quando"]
               if MARCA in " ".join(str(c).split())]
    if len(trovate) != 1:
        raise LookupError("nel blocco %d le caselle che dicono «%s» sono %d, non 1: non si "
                          "indovina quale spuntare" % (BLOCCO, MARCA, len(trovate)))
    return trovate[0]


def _applica(guasto):
    """Rompe UN pezzo in memoria e torna la funzione che lo rimette com'era."""
    import fase83_server
    import fase131_payout_dashboard
    import fase202_invarianti_archivi as archivi
    router, registro = fase83_server.RouterHTTP, fase131_payout_dashboard.PayoutDashboard
    dai_conti, segna = archivi.fermi_dei_bonifici, registro.segna_fermi

    def solo(tiene):
        """Il freno che non vede piu' i fermi per cui `tiene(codice)` e' falso."""
        return archivi, "fermi_dei_bonifici", lambda rapporto: (
            [f for f in dai_conti(rapporto)[0] if tiene(f[1])], True)

    if guasto == "ferma-i-sani":
        dove, nome, rotto = archivi, "fermi_dei_bonifici", lambda rapporto: (
            dai_conti(rapporto)[0] + [(TUTTI, "I4", "sempre")], True)
    elif guasto == "uno-ferma-tutti":
        dove, nome, rotto = archivi, "fermi_dei_bonifici", lambda rapporto: (
            [(TUTTI,) + f[1:] for f in dai_conti(rapporto)[0]], dai_conti(rapporto)[1])
    elif guasto == "non-letto-vale-ok":
        dove, nome, rotto = solo(lambda codice: not codice.startswith("non_"))
    elif guasto == "sotto-zero-passa":
        dove, nome, rotto = solo(lambda codice: codice != "I4")
    elif guasto == "senza-rilettura":
        dove, nome = router, "_freno_ai_bonifici"

        def rotto(s, pausa=None):
            s._ferma_e_avvisa(*archivi.fermi_dei_bonifici(fase83_server._invarianti_orari(s._sys)))
    elif guasto == "paga-lo-stesso":
        dove, nome, rotto = router, "_conti_fermi", lambda *_a: ""
    elif guasto == "solo-il-giro":
        dove, nome, rotto = router, "_conti_fermi", lambda s, rif, *_a: s._sys.payout.fermo_di(rif)
    elif guasto == "a-mano-passa":
        dove, nome, paga = router, "_trasferisci_sotto_chiave", router._trasferisci_sotto_chiave

        def rotto(s, rif, importo_cents, penale, a_mano, *resto):
            if not a_mano:
                return paga(s, rif, importo_cents, penale, a_mano, *resto)
            with mock.patch.object(s, "_conti_fermi", lambda *_a: ""):
                return paga(s, rif, importo_cents, penale, a_mano, *resto)
    elif guasto == "avviso-muto":
        dove, nome, spedisci = fase83_server, "_spedisci_email", fase83_server._spedisci_email

        def rotto(prov, a, oggetto, corpo, template="", riferimento=""):
            if template != "allarme_bonifici_fermi":
                spedisci(prov, a, oggetto, corpo, template, riferimento)
    elif guasto == "avviso-ogni-ora":
        dove, nome = registro, "segna_fermi"

        def rotto(s, fermi, letto_tutto):
            segna(s, fermi, letto_tutto)
            return list(fermi)
    elif guasto == "riparte-da-solo":
        dove, nome = registro, "segna_fermi"

        def rotto(s, fermi, letto_tutto):
            nuovi = segna(s, fermi, letto_tutto)
            for f in s.fermi_aperti() if letto_tutto else ():
                if (f["chi"], f["codice"], f["perche"]) not in fermi:
                    s.fermo_guardato(f["id"])
            return nuovi
    elif guasto == "guardato-per-sempre":
        dove, nome, rotto = registro, "segna_fermi", lambda s, fermi, _tutto: segna(s, fermi, False)
    elif guasto == "fermo-in-memoria":
        dove, nome, prepara = registro, "inizializza_schema", registro.inizializza_schema

        def rotto(s):
            prepara(s)
            con = s._apri()
            try:
                with con:
                    con.execute("DELETE FROM freno_bonifici")
            finally:
                con.close()
    elif guasto == "porta-aperta":
        dove, nome, rotto = router, "_bunker_ok_o_field", lambda *_a, **_k: True
    elif guasto == "non-riparte":
        dove, nome, rotto = registro, "fermo_guardato", lambda *_a, **_k: True
    elif guasto == "freno-rotto-passa":
        dove, nome, rotto = router, "_freno_rotto", property(lambda _s: False, lambda _s, _v: None)
    elif guasto == "controllo-rotto-passa":
        dove, nome, freno = router, "_ferma_e_avvisa", router._ferma_e_avvisa

        def rotto(s, fermi, letto_tutto):
            freno(s, [f for f in fermi if f[1] != "controllo_fallito"], letto_tutto)
    elif guasto == "paga-piu-del-dovuto":
        dove, nome, di_una = archivi, "fermi_della_prenotazione", archivi.fermi_della_prenotazione

        def rotto(rec, movimenti, *_resto):
            return [f for f in di_una(rec, movimenti) if f[1] != "oltre_dovuto"]
    elif guasto == "conti-di-tutti-vecchi":
        dove, nome, fermi_di = router, "_conti_fermi", router._conti_fermi

        def rotto(s, rif, rec, *_letti):
            return fermi_di(s, rif, rec, True)
    elif guasto == "guardato-alla-cieca":
        dove, nome, preme = router, "_admin_fermo_guardato", router._admin_fermo_guardato

        def rotto(s, *richiesta):
            with mock.patch.object(s, "_conti_adesso", lambda: None):
                return preme(s, *richiesta)
    elif guasto == "cieco-ricordato":
        dove, nome, guardato = registro, "fermo_guardato", registro.fermo_guardato

        def rotto(s, numero, **_dimentica):
            return guardato(s, numero)
    elif guasto == "giornale-spento-passa":
        dove, nome, fermi_di = router, "_conti_fermi", router._conti_fermi

        def rotto(s, rif, *resto):
            return s._sys.finanza is not None and fermi_di(s, rif, *resto)
    elif guasto == "garanzia-mai-nata-passa":
        dove, nome, chiusa = router, "_garanzia_chiusa", router._garanzia_chiusa

        def rotto(s, rif):
            return s._sys.garanzia.stato(rif) is None or chiusa(s, rif)
    elif guasto == "verifica-cieca-passa":
        dove, nome = router, "_verifica_payout_bloccato"

        def rotto(s, host_id):
            try:
                return s._sys.registro_host.info_host(host_id)["verifica_stato"] == "revocato"
            except sqlite3.Error:
                return False
    elif guasto == "debiti-ciechi-passano":
        from fase177_financial_controller import FinancialController
        dove, nome, debiti = FinancialController, "debiti_host", FinancialController.debiti_host

        def rotto(s, *a, **k):
            try:
                return debiti(s, *a, **k)
            except sqlite3.Error:
                return []
    else:
        return lambda: None
    toppa = mock.patch.object(dove, nome, rotto, create=True)
    toppa.start()
    return toppa.stop


class Banco(ruoli.Banco):
    """Il banco dei percorsi (archivi su file), con l'host collegato a uno Stripe finto che i
    bonifici li fa partire e se li ricorda, la posta che si conserva e il giro orario vero."""

    def __init__(self, cartella):
        from fase101_stripe_connect import ProviderConnect
        os.makedirs(cartella)
        super().__init__(cartella)
        self.stripe, self.posta = _StripeCheAccetta(), _PostaCheTiene()
        self.sis.connect = ProviderConnect("sk_test_freno", fetch=self.stripe.post,
                                           fetch_get=self.stripe.get)
        self.sis.email_provider = self.posta
        self.sis.registro_host.imposta_stripe_account(self.host_id, "acct_FRENO")
        self.casa = self.alloggio("casa-del-freno", 30, "2027-07-01", "2027-07-31")
        codice, self.fondatore = self.bunker_headers()
        _pretendi(codice == 200, "il pannello del fondatore non si apre: %s" % codice)

    def paga_l_ospite(self):
        """Una prenotazione pagata: (riferimento, quanto spetta all'host, voucher)."""
        rif, voucher = self.pagata(self.casa, "2027-07-05", "2027-07-07")
        _pretendi(rif, "l'ospite non riesce a pagare")
        netto = int((self.sis.payout.info(rif) or {}).get("minori") or 0)
        _pretendi(netto > 0, "all'host non spetta niente: non c'e' un bonifico da fermare")
        return rif, netto, voucher

    def pronta(self):
        """Pagata e col soggiorno confermato: al prossimo giro il bonifico tocca."""
        rif, netto, _ = self.paga_l_ospite()
        _pretendi(self.sis.garanzia.conferma_ospite(rif).get("ok"), "la garanzia non si chiude")
        return rif, netto

    def sql(self, archivio, comando, *valori):
        con = sqlite3.connect(os.path.join(self.d, archivio))
        try:
            with con:
                return con.execute(comando, valori).fetchall()
        finally:
            con.close()

    def sposta_il_totale(self, rif, di):
        """Il guasto nell'archivio: il dovuto non e' piu' l'incassato (col meno si rimette)."""
        corpo = json.loads(self.sql("p.db", "SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                    rif)[0][0])
        corpo["totale_cents"] += di
        self.sql("p.db", "UPDATE pendenti SET corpo_json=? WHERE riferimento=?", json.dumps(corpo),
                 rif)

    def giro(self):
        import fase83_server
        from test_freno_bonifici import _passi_del_giro_vero
        exec(_passi_del_giro_vero(),  # noqa: S102 -- il sorgente nostro, dal primo passo in poi
             {"router": self.router, "sistema": self.sis,
              "logger": fase83_server.logger})  # nosec B102

    def riavvia(self):
        from fase83_server import crea_router
        from fase131_payout_dashboard import crea_payout_dashboard
        self.sis.payout = crea_payout_dashboard(self.db_payout)
        self.sis.payout.inizializza_schema()
        self.router = crea_router(self.sis, host_key="hk", admin_key="ak", base_url="https://x")
        _, self.fondatore = self.bunker_headers()

    def partiti(self, *rif):
        return [[t["amount"] for t in self.stripe.di(r)] for r in rif]

    def fermi(self):
        codice, c = self.g("GET", "/api/admin/bonifici_fermi", None, ruoli.ADMIN)
        return [(f["chi"], f["codice"]) for f in c["fermi"]] if codice == 200 else codice

    def ho_guardato(self, chi=None, h=None):
        """Preme «Ho guardato» su ogni fermo di `chi` (None = tutti): i codici delle risposte."""
        _, c = self.g("GET", "/api/admin/bonifici_fermi", None, ruoli.ADMIN)
        return [self.g("POST", "/api/admin/bonifici_fermi/guardato", {"id": f["id"]},
                       self.fondatore if h is None else h)[0]
                for f in c["fermi"] if chi in (None, f["chi"])]

    def avvisi(self, rif):
        """Le email che dicono al fondatore di questo fermo, dopo che la fila si e' svuotata."""
        import fase83_server
        fine = time.time() + 10
        while fase83_server._FILA_EMAIL and time.time() < fine:
            time.sleep(0.02)
        time.sleep(0.2)                      # l'ultima e' uscita dalla fila e sta arrivando
        return [a for a, oggetto, corpo in self.posta.lettere
                if "Bonifici fermati" in oggetto and rif in corpo]


def _una_prenotazione(b, anello):
    uno, due = b.pronta(), b.pronta()
    b.giro(), b.giro()
    anello("a conti sani ogni host e' pagato una volta, al centesimo, e nessuno si ferma",
           (b.partiti(uno[0], due[0]), b.fermi()), ([[uno[1]], [due[1]]], []))

    a_meta, netto = b.pronta()
    b.sposta_il_totale(a_meta, 100)
    b.router._freno_ai_bonifici(pausa=lambda _s: b.sposta_il_totale(a_meta, -100))
    visti = b.fermi()
    b.giro()
    anello("un pagamento letto a meta' si rilegge e non ferma nessuno",
           (visti, b.partiti(a_meta)), ([], [[netto]]))

    (storta, suo), (sana, netto) = b.pronta(), b.pronta()
    b.sposta_il_totale(storta, 100)
    b.giro()
    anello("un conto storto ferma quella prenotazione e non le altre, e i soldi restano dove sono",
           (b.partiti(storta, sana), b.fermi(), b.sis.payout.stato_di(storta),
            "payout_host" in [m.get("tipo") for m in b.sis.finanza.movimenti(storta)]),
           ([[], [netto]], [(storta, "I2")], "maturato", False))
    codice, c = b.g("POST", "/api/admin/payout/pagato_a_mano", {"riferimento": storta}, b.fondatore)
    anello("anche «Lo pago io a mano» si ferma, e dice perche'",
           (codice, (c or {}).get("errore"), b.sis.payout.stato_di(storta)),
           (409, "conti_non_tornano", "maturato"))

    fresca, _, voucher = b.paga_l_ospite()
    b.sql("g.db", "UPDATE garanzia SET sblocco_auto_ts=? WHERE prenotazione_id=?",
          int(time.time()) + 3600, fresca)                         # l'ospite e' dentro casa
    b.sposta_il_totale(fresca, 100)
    codice, c = b.g("POST", "/api/garanzia/conferma", {"voucher_token": voucher}, ruoli.IP)
    _pretendi(codice == 200, "l'ospite non riesce a confermare: %s %s" % (codice, c))
    anello("il «tutto bene» dell'ospite fra un giro e l'altro non paga un conto appena rotto",
           (b.partiti(fresca), (fresca, "I2") in b.fermi()), ([[]], True))

    for rif in (storta, fresca):
        b.sposta_il_totale(rif, -100)
    b.giro()
    b.riavvia()
    b.giro()
    anello("i conti tornati da soli e un riavvio non fanno ripartire niente",
           (b.partiti(storta, fresca), sorted(b.fermi())),
           ([[], []], sorted([(storta, "I2"), (fresca, "I2")])))

    anello("«Ho guardato» vuole la chiave e il secondo fattore",
           (b.ho_guardato(storta, {}), b.ho_guardato(storta, ruoli.ADMIN), (storta, "I2") in b.fermi()),
           ([401], [403], True))
    risposte, subito = b.ho_guardato(storta), b.partiti(storta)
    b.giro(), b.giro()
    anello("dopo «Ho guardato» quel bonifico riparte col giro, una volta sola e al centesimo",
           (risposte, subito, b.partiti(storta, fresca)), ([200], [[]], [[suo], []]))

    b.ho_guardato(fresca)
    b.router._freno_ai_bonifici(pausa=lambda _s: None)             # il giro che vede il conto a posto
    b.sposta_il_totale(fresca, 100)
    b.giro()
    anello("lo stesso guasto che torna ferma di nuovo",
           (b.partiti(fresca), b.fermi()), ([[]], [(fresca, "I2")]))
    capo = b.sis.config.email_alert or b.sis.config.email_mittente or "info@bookinvip.com"
    anello("il fondatore riceve una email per fermo, una sola, con la prenotazione dentro",
           b.avvisi(storta), [capo])


def _tutti(b, anello):
    visti, attesi = [], []
    for archivio, tabella in REGISTRI:
        rif, netto = b.pronta()
        b.sql(archivio, "ALTER TABLE %s RENAME TO sparita" % tabella)
        b.giro()
        b.sql(archivio, "ALTER TABLE sparita RENAME TO %s" % tabella)
        b.giro()
        prima, fermi = b.partiti(rif), b.fermi()
        b.ho_guardato()
        b.giro()
        visti.append((prima, (TUTTI, "non_letto") in fermi, b.partiti(rif)))
        attesi.append(([[]], True, [[netto]]))
    anello("un registro dei soldi che non si legge ferma tutti, anche quando torna leggibile",
           visti, attesi)

    (uno, primo), (due, secondo) = b.pronta(), b.pronta()
    b.sql("tc.db", "CREATE TABLE prova_segno (importo_cents INTEGER)")
    b.sql("tc.db", "INSERT INTO prova_segno VALUES (-1)")
    b.giro()
    fermi, partiti = b.fermi(), b.partiti(uno, due)
    b.sql("tc.db", "DELETE FROM prova_segno")
    b.ho_guardato()
    b.giro()
    anello("un importo sotto zero di cui non si sa il padrone ferma tutti",
           (partiti, fermi, b.partiti(uno, due)),
           ([[], []], [(TUTTI, "I4")], [[primo], [secondo]]))


def _dopo_la_terza_porta(b, anello):
    """I quattro modi trovati dalla seconda chat provando a rompere la prima stesura."""
    (troppo, netto), (giusta, suo) = b.pronta(), b.pronta()
    b.sql("payout.db", "UPDATE payout SET minori=? WHERE prenotazione_id=?", netto + 1, troppo)
    b.giro()
    anello("un bonifico piu' alto di quello che spetta all'host non parte, e quello giusto si'",
           (b.partiti(troppo, giusta), b.fermi()), ([[], [suo]], [(troppo, "oltre_dovuto")]))

    rif, _, voucher = b.paga_l_ospite()
    b.sql("g.db", "UPDATE garanzia SET sblocco_auto_ts=? WHERE prenotazione_id=?",
          int(time.time()) + 3600, rif)                            # l'ospite e' dentro casa
    b.giro()
    b.sql("tc.db", "CREATE TABLE prova_segno (importo_cents INTEGER)")
    b.sql("tc.db", "INSERT INTO prova_segno VALUES (-1)")
    codice, c = b.g("POST", "/api/garanzia/conferma", {"voucher_token": voucher}, ruoli.IP)
    _pretendi(codice == 200, "l'ospite non riesce a confermare: %s %s" % (codice, c))
    anello("un guasto di tutti nato fra due giri ferma anche il «tutto bene» dell'ospite",
           b.partiti(rif), [[]])

    b.sql("tc.db", "DELETE FROM prova_segno")
    b.sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparita")
    b.giro()
    alla_cieca = set(b.ho_guardato(TUTTI))
    anello("«Ho guardato» non toglie un registro che ancora non si legge",
           (alla_cieca, (TUTTI, "non_letto") in b.fermi()), ({409}, True))
    b.sql("fin.db", "ALTER TABLE sparita RENAME TO libro_giornale")
    b.ho_guardato(TUTTI)
    tolti = (TUTTI, "non_letto") in b.fermi()
    b.sql("fin.db", "ALTER TABLE libro_giornale RENAME TO sparita")
    b.giro()
    anello("un registro gia' guardato che torna illeggibile ferma di nuovo",
           (tolti, (TUTTI, "non_letto") in b.fermi()), (False, True))


def _i_conti_saltati(b, anello):
    """Quattro conti che si facevano solo se c'erano: chi non si leggeva si saltava, e si pagava."""
    rif, netto = b.pronta()
    with mock.patch.object(b.sis, "finanza", None):          # non si e' aperto all'avvio
        b.giro()
        fermi, senza = b.fermi(), b.partiti(rif)
        b.ho_guardato()
    b.giro()
    da_solo = b.partiti(rif)
    b.ho_guardato()
    b.giro()
    anello("senza il giornale dei soldi e' fermo per tutti finche' non torna e una persona ha guardato",
           (fermi, senza, da_solo, b.partiti(rif)),
           ([(TUTTI, "controllo_fallito")], [[]], [[]], [[netto]]))

    penale = b.sis.finanza.processa_penale(   # da nessun bonifico, nemmeno rimasto: resta debito
        riferimento="un-altra", host_id=b.host_id, penale_cents=1000, valuta="EUR",
        payout=b.sis.payout, salta_se=lambda _riga: True)
    _pretendi((penale or {}).get("residuo_cents") == 1000, "il debito non e' aperto: %s" % penale)
    rif, netto = b.pronta()                   # il solo bonifico da cui il debito si puo' riprendere
    b.sql("fin.db", "ALTER TABLE debiti RENAME TO spariti")
    b.giro()
    ciechi = b.partiti(rif)
    b.sql("fin.db", "ALTER TABLE spariti RENAME TO debiti")
    b.giro()
    anello("se i debiti dell'host non si leggono si aspetta, e poi si paga tolto il debito",
           (ciechi, b.partiti(rif)), ([[]], [[netto - 1000]]))

    visti, attesi = [], []
    for strada, corpo, chi in (
            ("/api/admin/verifica_stato", {"host_id": b.host_id, "stato": "verificato"}, b.fondatore),
            ("/api/host/dati_fiscali", {
                "codice_fiscale": "RSSMRA80A01H501U", "indirizzo_fiscale": "Via Roma 1",
                "paese": "IT", "iban": "IT60X0542811101000000123456",
                "tipo_soggetto": "individuo"}, b.tk)):
        mai_nata = b.paga_l_ospite()[0]
        b.sql("g.db", "DELETE FROM garanzia WHERE prenotazione_id=?", mai_nata)
        fatta, suo = b.pronta()
        codice, c = b.g("POST", strada, corpo, chi)
        _pretendi(codice == 200, "%s non risponde: %s %s" % (strada, codice, c))
        visti.append(b.partiti(mai_nata, fatta))
        attesi.append([[], [suo]])
    anello("i due sblocchi dell'host pagano solo i soggiorni con la garanzia chiusa", visti, attesi)

    def verifica(stato):
        codice, c = b.g("POST", "/api/admin/verifica_stato",
                        {"host_id": b.host_id, "stato": stato, "motivo": "esame"}, b.fondatore)
        _pretendi(codice == 200, "la verifica dell'host non cambia: %s %s" % (codice, c))
    rif, netto = b.pronta()
    verifica("revocato")
    vera = b.sis.registro_host.info_host
    for rotta in range(1, 5):                     # il registro si legge piu' volte lungo la strada
        letture = []

        def info(host_id, _rotta=rotta, _letture=letture):
            _letture.append(host_id)
            if len(_letture) == _rotta:
                raise sqlite3.OperationalError("database is locked")
            return vera(host_id)
        with mock.patch.object(b.sis.registro_host, "info_host", info):
            b.giro()
    revocato = b.partiti(rif)
    verifica("verificato")
    anello("un host con la verifica revocata non e' pagato nemmeno se la verifica non si legge",
           (revocato, b.partiti(rif)), ([[]], [[netto]]))


def _il_freno_stesso(b, anello):
    import fase202_invarianti_archivi as archivi
    rif, netto = b.pronta()
    b.sql("tc.db", "CREATE TABLE prova_segno (importo_cents INTEGER)")
    b.sql("tc.db", "INSERT INTO prova_segno VALUES (-1)")
    b.sql("payout.db", "CREATE TRIGGER non_si_scrive BEFORE INSERT ON freno_bonifici "
                       "BEGIN SELECT RAISE(ABORT, 'disco pieno'); END")
    b.giro()
    anello("se il fermo non si riesce a scrivere non parte niente", b.partiti(rif), [[]])
    b.sql("payout.db", "DROP TRIGGER non_si_scrive")
    b.sql("tc.db", "DELETE FROM prova_segno")
    b.ho_guardato()
    with mock.patch.object(archivi, "scansiona_archivi", side_effect=ValueError("rotto")):
        b.giro()
    fermi, partiti = b.fermi(), b.partiti(rif)
    b.ho_guardato()
    b.giro()
    anello("se il controllo dei conti si rompe non parte niente finche' una persona non ha guardato",
           (partiti, fermi, b.partiti(rif)), ([[]], [(TUTTI, "controllo_fallito")], [[netto]]))


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))
    for n, parte in enumerate((_una_prenotazione, _tutti, _dopo_la_terza_porta, _i_conti_saltati,
                               _il_freno_stesso)):
        parte(Banco(os.path.join(cartella, str(n))), anello)
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 1). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    import fase83_server
    cartella = tempfile.mkdtemp(prefix="esame_freno_")
    ambiente = ruoli._ambiente_salvato()
    rimetti = _applica(args.guasto)
    try:                      # la rilettura non aspetta, e niente esce dal computer
        with mock.patch.object(fase83_server, "_PAUSA_RILETTURA_S", 0), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0"}):
            anelli = misura(cartella)
    except PremessaMancante as e:
        print("⛔ PREMESSA MANCANTE: %s" % e)
        print("   Senza il banco non si misura niente: NON ESEGUITO, mai verde.")
        return 1
    finally:
        rimetti()
        ruoli._ambiente_ripristinato(ambiente)
        shutil.rmtree(cartella, ignore_errors=True)
        logging.disable(logging.NOTSET)

    print("🛑 L'ESAME DEL FRENO AI BONIFICI — coi conti storti nessun host e' pagato da solo")
    if args.guasto:
        print("  ⚠️  GUASTO INIETTATO: %s" % GUASTI[args.guasto])
    for nome, tiene, dettaglio in anelli:
        print("  %s  %s%s" % ("OK   " if tiene else "ROSSO", nome,
                              "" if tiene else "\n         " + dettaglio))
    print("⛔ COSA QUESTO ESAME NON HA ESAMINATO (D18 punto 3)")
    for voce in NON_GUARDA:
        print("   · " + voce)
    tiene, quanti, motivo = giudica(anelli)
    if args.scrivi:
        riga = scheda.registra(condizione(), esito=tiene, denominatore=quanti, comando=COMANDO,
                               ordine=BLOCCO, motivo=motivo[:600] or None)
        print("  SCRITTA nella scheda: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    if not tiene:
        print("VERDETTO: ⛔ ROSSO su %d anelli: %s" % (quanti, motivo))
        return 1
    print("VERDETTO: ✅ VERDE — anelli %d su %d" % (quanti, quanti))
    return 0


if __name__ == "__main__":
    sys.exit(principale())
