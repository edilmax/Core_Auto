# -*- coding: utf-8 -*-
"""⭐ L'ESAME DELLO ZERO AI PRIMI VENTI — chi ce l'ha, per quanto, e chi no (Blocco 4).

La casella: lo zero dei primi mesi ce l'hanno solo i primi host della regione aperta, contati da
quando mettono online una casa; gli altri pagano la tariffa d'avvio per gli stessi giorni; poi la
rampa e' uguale per tutti; la regione la apre il fondatore dal pannello; e ogni pagina, email e
contratto dice questa regola con la tariffa tecnica accanto.
Qui gli host si iscrivono e pubblicano su un server acceso davvero (HTTP, archivi su file), con la
configurazione che `main_casavip.py` da' alla produzione, e si guarda la commissione scritta nel
PREVENTIVO: e' quella firmata, che si addebita.

⛔ D18, perche' questo strumento MISURA:
  1. misura prima se stesso: se un host non si iscrive, non pubblica o non ha un preventivo la
     premessa manca e l'esame si ferma ROSSO («NON ESEGUITO»), senza scrivere la casella;
  2. nelle due direzioni: ogni voce di `GUASTI` rompe un pezzo in memoria e deve farlo gridare;
  3. dichiara cosa non ha esaminato (`NON_GUARDA`), a ogni giro;
  4. e' sotto guardia: `TestLEsameDelloZeroAiPrimiVentiNonPuoBARARE` in `test_pipeline_ci.py`.

COME SI USA
    python collaudi/esame_zero_venti.py
    python collaudi/esame_zero_venti.py --guasto zero-a-tutti     <- deve nominare quegli anelli
    python collaudi/esame_zero_venti.py --scrivi
Uscita 0 = tutti gli anelli tengono.  Uscita 1 = fermo, e c'e' scritto dove.
"""
import argparse
import dataclasses
import datetime
import io
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

QUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(QUI)
for _cartella in (REPO, QUI):
    if _cartella not in sys.path:
        sys.path.insert(0, _cartella)

import scheda  # noqa: E402
from esame_contatti import (PremessaMancante, Sito, _pretendi, _stripe_finto,  # noqa: E402
                            giudica)
from piano import BLOCCHI  # noqa: E402

BLOCCO = 4
MARCA = "solo i primi venti host della regione aperta"
COMANDO = "python collaudi/esame_zero_venti.py --scrivi"
PROVE_DEI_TESTI = "test_trasparenza_costi.TestLoZeroDiceSempreAQuantiEQuantoPaganoGliAltri"
PASSWORD_PANNELLO = "BancoVenti@1"

# scritti a mano dalla casella e dalla decisione del fondatore, NON presi dal motore che si giudica
POSTI = 20
PREZZO = 10000                                  # centesimi a notte
ZERO, AVVIO, FASE1, REGIME = 0, 300, 800, 1000  # centesimi di commissione su PREZZO
TECNICA = 525                                   # la tariffa tecnica su PREZZO, quota fissa compresa
ULTIMO_DI_LANCIO, ULTIMO_DI_FASE1 = 89, 364     # giorni dalla prima casa online
LOMBARDIA = "IT015146B4ABC1D%03d"               # Milano
LAZIO = "IT058091C2X5V0A%03d"                   # Roma

GUASTI = {
    "zero-a-tutti": "lo zero va a chiunque sia nei primi mesi, posto o non posto",
    "posti-senza-fine": "i posti a zero non finiscono dove dice la casella",
    "regione-non-guardata": "la casa conta anche se sta in un'altra regione",
    "giorni-dall-iscrizione": "i giorni si contano da quando l'host si iscrive",
    "la-seconda-casa-riparte": "ogni casa nuova fa ripartire i giorni",
    "zero-per-sempre": "chi ha il posto resta a zero anche dopo i primi mesi",
    "posto-perso": "aprire un'altra regione toglie il posto a chi l'aveva",
    "bozza-conta": "una bozza salvata si prende il posto",
    "posto-a-due": "un posto ereditato vale per chiunque lo eredita, anche se un altro lo tiene",
    "impronte-alla-fine": "la casa lascia la sua impronta solo quando l'host si cancella",
    "casa-di-un-altro": "la casa di un ex host cambia i giorni e il posto di chi la prende",
    "pannello-senza-porta": "la regione la cambia chiunque, senza la sessione del pannello",
    "posti-inventati": "il sito dice che i posti ci sono ancora tutti",
    "host-vede-altro": "l'host legge nel suo pannello una commissione diversa",
    "promozione-spenta": "la configurazione di produzione parte senza la promozione",
    "tecnica-regalata": "chi ha lo zero non paga nemmeno la tariffa tecnica",
    "contratto-monco": "il contratto promette lo zero e tace quanto pagano gli altri",
    "pagina-monca": "una pagina promette lo zero e tace a quanti",
}

NON_GUARDA = (
    "due host che pubblicano l'ultimo posto nello stesso istante "
    "(`test_due_host_nello_stesso_istante_non_prendono_lo_stesso_ultimo_posto`)",
    "chi torna riconosciuto da email, telefono, codice fiscale o partita IVA: qui si guarda solo "
    "la casa (`TestIPostiDelloZeroSonoContati`, `TestPrimiVentiDellaRegioneAperta`)",
    "chi torna con contatti, dati fiscali e casa tutti nuovi: per noi e' un host nuovo",
    "il pagamento e il bonifico: qui si legge il preventivo firmato, che e' quello che si addebita",
    "il link diretto dell'host, che ha una tariffa sua dal primo giorno",
    "se la regione e' stata aperta sul server vero: va aperta dal pannello appena messo online",
    "i filmati gia' pubblicati e le pagine disegnate: i testi si leggono, non si apre un browser",
    "se il CIN esiste davvero: la regione si legge dalle sue cifre",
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
    import fase88_registro_host
    import fase98_policy_commissione
    router, registro = fase83_server.RouterHTTP, fase88_registro_host.RegistroHost
    stato, online, apri = (fase98_policy_commissione.stato_scaglione, registro.prima_casa_online,
                           registro.apri_regione)

    def scrivi(reg, comando, *valori):
        con = reg._apri()
        try:
            with con:
                con.execute(comando, valori)
        finally:
            con.close()

    if guasto == "zero-a-tutti":
        dove, nome = fase98_policy_commissione, "stato_scaglione"
        rotto = lambda *a, **k: stato(*a, **{**k, "posto_zero": True})  # noqa: E731
    elif guasto == "zero-per-sempre":
        dove, nome = fase98_policy_commissione, "stato_scaglione"
        rotto = lambda g, **k: stato(0 if k.get("posto_zero") else g, **k)  # noqa: E731
    elif guasto == "posti-senza-fine":
        dove, nome, rotto = fase88_registro_host, "LANCIO_POSTI_ZERO", 10 * POSTI
    elif guasto == "regione-non-guardata":
        dove, nome, rotto = fase88_registro_host, "regione_da_cin", lambda _cin: "Lombardia"
    elif guasto == "giorni-dall-iscrizione":
        dove, nome = registro, "prima_casa_online"

        def rotto(s, host_id, cin=""):
            online(s, host_id, cin)
            scrivi(s, "UPDATE lancio_host SET inizio_ts=(SELECT creato_ts FROM host WHERE "
                      "host.host_id=lancio_host.host_id) WHERE host_id=?", host_id)
            return s.lancio_di(host_id)
    elif guasto == "la-seconda-casa-riparte":
        dove, nome = registro, "prima_casa_online"

        def rotto(s, host_id, cin=""):
            online(s, host_id, cin)
            scrivi(s, "UPDATE lancio_host SET inizio_ts=? WHERE host_id=?", s._now(), host_id)
            return s.lancio_di(host_id)
    elif guasto in ("posto-a-due", "casa-di-un-altro"):
        dove, nome = registro, "prima_casa_online"

        def rotto(s, host_id, cin=""):
            online(s, host_id, cin)
            con = s._apri()
            try:
                casa = s._storia_di(con, s._impronte_di({}, (cin,)))
            finally:
                con.close()
            scrivi(s, "UPDATE lancio_host SET posto=? WHERE host_id=?", casa["posto"], host_id)
            if guasto == "casa-di-un-altro":
                scrivi(s, "UPDATE lancio_host SET inizio_ts=? WHERE host_id=?", casa["inizio_ts"],
                       host_id)
            return s.lancio_di(host_id)
    elif guasto == "impronte-alla-fine":
        dove, nome = registro, "prima_casa_online"

        def rotto(s, host_id, cin=""):
            with mock.patch.object(s, "_scrivi_impronte", lambda *_a: None):
                return online(s, host_id, cin)
    elif guasto == "posto-perso":
        dove, nome = registro, "apri_regione"

        def rotto(s, regione):
            scrivi(s, "UPDATE lancio_host SET posto=0")
            return apri(s, regione)
    elif guasto == "bozza-conta":
        dove, nome = router, "_prima_casa_online"

        def rotto(s, slug):
            s._sys.registro_host.prima_casa_online(s._sys.catalogo.host_di_alloggio(slug),
                                                   LOMBARDIA % 999)
    elif guasto == "pannello-senza-porta":
        dove, nome, rotto = router, "_bunker_auth", lambda *_a, **_k: True
    elif guasto == "posti-inventati":
        dove, nome, pubblico = router, "_lancio_pubblico", router._lancio_pubblico

        def rotto(s):
            codice, r = pubblico(s)
            return codice, {**r, "liberi": r.get("posti")}
    elif guasto == "host-vede-altro":
        dove, nome, rotto = router, "_commissione_bps_display", lambda *_a: 1000
    elif guasto in ("promozione-spenta", "tecnica-regalata"):
        import main_casavip
        dove, nome, vera = main_casavip, "config_da_ambiente", main_casavip.config_da_ambiente
        cambia = ({"promo_lancio_attiva": False} if guasto == "promozione-spenta"
                  else {"psp_bps": 0, "psp_fisso_cents": 0})
        rotto = lambda: dataclasses.replace(vera(), **cambia)  # noqa: E731
    elif guasto == "contratto-monco":
        from fase163_accettazioni import CONTRATTO_HOST
        intero = CONTRATTO_HOST["it"]
        CONTRATTO_HOST["it"] = re.sub(r"\be 3% \(tre per cento\) per\b", "e un'altra per", intero)
        _pretendi(CONTRATTO_HOST["it"] != intero, "il guasto non trova la frase nel contratto")
        return lambda: CONTRATTO_HOST.__setitem__("it", intero)
    elif guasto == "pagina-monca":
        import test_trasparenza_costi
        dove, nome, leggi = test_trasparenza_costi, "_leggi", test_trasparenza_costi._leggi
        rotto = lambda file: (re.sub(r"(?<!\d)%d(?!\d)" % POSTI, "", leggi(file))  # noqa: E731
                              if file == "deploy/diventa-host.html" else leggi(file))
    else:
        return lambda: None
    originale = dove.__dict__[nome]
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def _sistema(cartella):
    """Il sistema con la configurazione di PRODUZIONE (ambiente vuoto = i valori di serie), gli
    archivi nella cartella del banco e niente che esca dal computer."""
    import main_casavip
    from fase81_bootstrap_casavip import crea_sistema
    with mock.patch.dict(os.environ, {}, clear=True):
        config = main_casavip.config_da_ambiente()
    archivi = {f.name: os.path.join(cartella, f.name[3:] + ".db")
               for f in dataclasses.fields(config) if f.name.startswith("db_")}
    return crea_sistema(dataclasses.replace(
        config, segreto_hmac=b"S" * 32, bunker_password=PASSWORD_PANNELLO, con_geocoding=False,
        con_poi=False, file_referral=os.path.join(cartella, "referral.json"), **archivi))


class Banco:
    """Gli host che si iscrivono e pubblicano, il fondatore che apre le regioni, e l'ospite che
    chiede il prezzo."""

    def __init__(self, cartella):
        self.sistema = _sistema(cartella)
        self.sito = Sito(self.sistema)
        self.archivio = os.path.join(cartella, "registro_host.db")
        self.quante, self.tecniche, self.conti = 0, set(), set()

    def iscrivi(self, nome):
        from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256
        codice, c = self.sito.json("/api/host/registrazione", {
            "email": nome + "@banco.local", "password": "passwordlunga1", "accetta_termini": True,
            "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
            "versione": CONTRATTO_HOST_VERSIONE})
        _pretendi(codice == 201, "l'host non si iscrive: %s %s" % (codice, c))
        return c["host_id"], {"X-Host-Token": c["token"]}

    def pubblica(self, chi, cin, stato="pubblicato"):
        self.quante += 1
        slug, oggi = "casa-venti-%d" % self.quante, datetime.date.today()
        codice, c = self.sito.json("/api/host/pubblica", {
            "slug": slug, "titolo": "Casa dei venti", "citta": "Milano", "paese": "IT",
            "cin": cin % self.quante if "%" in cin else cin,        # intero = una casa gia' vista
            "prezzo_notte_cents": PREZZO, "capacita": 2,
            "paga_in_struttura": True, "stato": stato}, chi)    # senza partita IVA si incassa li'
        _pretendi(codice == 201, "la casa non si salva: %s %s" % (codice, c))
        codice, c = self.sito.json("/api/host/disponibilita_range", {
            "alloggio_id": slug, "da": oggi.isoformat(),
            "a": (oggi + datetime.timedelta(days=20)).isoformat(),
            "unita_totali": 5, "prezzo_netto_cents": PREZZO}, chi)
        _pretendi(codice == 200, "le date non si aprono: %s %s" % (codice, c))
        return slug

    def nuovo(self, nome, cin):
        """Un host appena iscritto con la sua prima casa online: (host_id, chi, slug)."""
        host_id, chi = self.iscrivi(nome)
        return host_id, chi, self.pubblica(chi, cin)

    def paga(self, slug):
        """La commissione nel preventivo di una notte; la tariffa tecnica e il conto si segnano."""
        oggi = datetime.date.today()
        codice, q = self.sito.json("/api/concierge/quote", {
            "alloggio_id": slug, "check_in": (oggi + datetime.timedelta(days=3)).isoformat(),
            "check_out": (oggi + datetime.timedelta(days=4)).isoformat(), "party": 2,
            "fonte": "marketplace"})
        _pretendi(codice == 200 and "commissione_cents" in q,
                  "il preventivo non arriva: %s %s" % (codice, q))
        self.tecniche.add(q["costo_pagamento_cents"])
        self.conti.add(q["prezzo_guest_cents"] - q["netto_host_cents"] - q["commissione_cents"]
                       - q["costo_pagamento_cents"])
        return q["commissione_cents"]

    def vede(self, chi):
        codice, c = self.sito.json("/api/trasparenza?ota=booking&prezzo_cents=%d" % PREZZO,
                                   None, chi)
        _pretendi(codice == 200, "il confronto dell'host non si apre: %s" % codice)
        return c["scenario_nostro"]["commissione_cents"]

    def scrivi(self, comando, *valori, puo_mancare=False):
        con = sqlite3.connect(self.archivio)
        try:
            with con:
                righe = con.execute(comando, valori).rowcount
        finally:
            con.close()
        _pretendi(righe == 1 or puo_mancare and righe == 0,
                  "nell'archivio degli host le righe toccate sono %d, non 1" % righe)

    def online_da(self, host_id, giorni, cin=""):
        """Sposta indietro la prima casa online; con `cin` anche l'impronta che ha lasciato (se
        non c'e' lo dice l'anello, non la premessa)."""
        self.scrivi("UPDATE lancio_host SET inizio_ts=CAST(strftime('%s','now') AS INTEGER)-? "
                    "WHERE host_id=?", giorni * 86400, host_id)
        if cin:
            self.scrivi("UPDATE host_impronte SET inizio_ts=(SELECT inizio_ts FROM lancio_host "
                        "WHERE host_id=?) WHERE impronta=?", host_id,
                        *self.sistema.registro_host._impronte_di({}, (cin,)), puo_mancare=True)

    def cin(self, slug):
        return self.sistema.catalogo.dettaglio(slug)["cin"]

    def se_ne_va(self, host_id):
        from fase156_erasure import cancella_attivita_host
        cancella_attivita_host(self.sistema, host_id, forza=True)
        _pretendi(not self.sistema.registro_host.esiste_host(host_id), "l'host non si cancella")

    def in_archivio(self):
        """Quanti host hanno una prima casa online segnata, contati nel file."""
        con = sqlite3.connect(self.archivio)
        try:
            return con.execute("SELECT COUNT(*) FROM lancio_host").fetchone()[0]
        finally:
            con.close()

    def lancio(self):
        codice, r = self.sito.json("/api/lancio")
        _pretendi(codice == 200, "il sito non dice la regione aperta: %s" % codice)
        return r["regione"], r["posti"], r["liberi"]

    def apri(self, regione, chi):
        return self.sito.json("/api/bunker/regione_lancio", {"regione": regione}, chi)[0]


def _entra_nel_pannello(sito):
    codice, c = sito.json("/api/bunker/login", {"codice": PASSWORD_PANNELLO}, {"X-Admin-Key": "ak"})
    _pretendi(codice == 200 and c.get("sessione"), "il pannello del fondatore non si apre: %s" % codice)
    return {"X-Admin-Key": "ak", "X-Bunker-Session": c["sessione"]}


def _i_testi(anello):
    """Le prove che leggono OGNI pagina, email, contratto, post e risposta della chat."""
    prove = unittest.TestLoader().loadTestsFromName(PROVE_DEI_TESTI)
    _pretendi(prove.countTestCases() >= 3, "le prove dei testi non si caricano")
    esito = unittest.TextTestRunner(stream=io.StringIO()).run(prove)
    rosse = sorted(t.id().rsplit(".", 1)[-1] for t, _ in esito.failures + esito.errors)
    anello("pagine, email e contratto dicono a quanti va lo zero, quanto pagano gli altri e la "
           "tariffa tecnica", (sorted(set(rosse)), len(esito.skipped)), ([], 0))


def misura(cartella):
    """[(anello, tiene, dettaglio)]. Solleva `PremessaMancante` se il banco non regge."""
    b = Banco(cartella)
    anelli = []

    def anello(nome, visto, atteso):
        anelli.append((nome, visto == atteso, "visto %s, atteso %s" % (visto, atteso)))

    # nessuna regione aperta, e chi puo' aprirla
    _, _, presto = b.nuovo("presto", LOMBARDIA)
    anello("senza una regione aperta nessuno ha lo zero",
           (b.lancio(), b.paga(presto)), (("", POSTI, 0), AVVIO))
    fuori = [b.apri("Lombardia", chi) for chi in ({}, {"X-Admin-Key": "ak"},
                                                  {"X-Admin-Key": "ak", "X-Bunker-Session": "x"})]
    chiusa = b.lancio()[0]
    fondatore = _entra_nel_pannello(b.sito)
    anello("la regione la apre solo il fondatore dal pannello",
           (fuori, chiusa, b.apri("Lombardia", fondatore), b.lancio()),
           ([403] * 3, "", 200, ("Lombardia", POSTI, POSTI)))

    # il posto lo prende la prima casa online, non l'iscrizione e non la bozza
    primo, chi_primo = b.iscrivi("primo")
    b.scrivi("UPDATE host SET creato_ts=creato_ts-? WHERE host_id=?", 100 * 86400, primo)
    casa = b.pubblica(chi_primo, LOMBARDIA, "bozza")
    con_la_bozza = b.lancio()[2]
    codice, _ = b.sito.json("/api/host/stato", {"slug": casa, "stato": "pubblicato"}, chi_primo)
    _pretendi(codice == 200, "la bozza non va online: %s" % codice)
    anello("una bozza non prende il posto, la casa online si'",
           (con_la_bozza, b.lancio()[2]), (POSTI, POSTI - 1))
    anello("i giorni partono dalla prima casa online, non dall'iscrizione", b.paga(casa), ZERO)
    _, _, roma = b.nuovo("roma", LAZIO)
    anello("una casa fuori dalla regione aperta paga la tariffa d'avvio e non prende il posto",
           (b.paga(roma), b.lancio()[2]), (AVVIO, POSTI - 1))
    b.online_da(primo, 200)
    seconda = b.pubblica(chi_primo, LOMBARDIA)
    anello("una seconda casa non fa ripartire i giorni e non prende un altro posto",
           (b.paga(casa), b.paga(seconda), b.lancio()[2]), (FASE1, FASE1, POSTI - 1))

    # il ventesimo e il ventunesimo
    registro, prima = b.sistema.registro_host, b.in_archivio()
    for n in range(POSTI - 2):
        e = registro.registra("riempie%d@banco.local" % n, "passwordlunga1", accetta_termini=True)
        registro.prima_casa_online(e.host_id, "IT015146B4RIEMP%03d" % n)
    # si conta nell'archivio, non col numero del sito: quello e' cio' che gli anelli giudicano
    _pretendi(b.in_archivio() - prima == POSTI - 2,
              "gli host che riempiono i posti non sono nell'archivio: %d" % (b.in_archivio() - prima))
    ventesimo, chi_20, casa_20 = b.nuovo("ventesimo", LOMBARDIA)
    ventunesimo, chi_21, casa_21 = b.nuovo("ventunesimo", LOMBARDIA)
    anello("il ventesimo host ha lo zero e il ventunesimo paga la tariffa d'avvio",
           (b.paga(casa_20), b.paga(casa_21)), (ZERO, AVVIO))
    anello("il sito dice quanti posti restano davvero", b.lancio(), ("Lombardia", POSTI, 0))

    # la rampa: diversa solo nei primi mesi, poi uguale per tutti
    pagato, mostrato = [], []
    giorni = (0, ULTIMO_DI_LANCIO, ULTIMO_DI_LANCIO + 1, ULTIMO_DI_FASE1, ULTIMO_DI_FASE1 + 1, 900)
    for g in giorni:
        for host_id, chi, slug in ((ventesimo, chi_20, casa_20), (ventunesimo, chi_21, casa_21)):
            b.online_da(host_id, g)
            pagato.append(b.paga(slug))
            mostrato.append(b.vede(chi))
    anello("finiti i primi mesi la rampa e' uguale per tutti", pagato,
           [ZERO, AVVIO] * 2 + [FASE1] * 4 + [REGIME] * 4)
    anello("l'host legge nel suo pannello la commissione che paga davvero", mostrato, pagato)

    # la regione dopo
    b.online_da(ventesimo, 0)
    aperta = b.apri("Lazio", fondatore)
    _, _, tardi = b.nuovo("tardi", LOMBARDIA)
    _, chi_nuova, nuova = b.nuovo("nuova", LAZIO)
    anello("aperta la regione dopo, chi ha il posto lo tiene e i posti nuovi sono li'",
           (aperta, b.paga(casa_20), b.paga(tardi), b.paga(nuova), b.lancio()),
           (200, ZERO, AVVIO, ZERO, ("Lazio", POSTI, POSTI - 1)))

    # un posto e' di un host solo: il secondo account, chi eredita, la casa di un altro
    _, _, doppia = b.nuovo("doppio", b.cin(nuova))
    anello("un secondo account sulla stessa casa non ha un altro zero e non prende un posto",
           (b.paga(doppia), b.paga(nuova), b.lancio()[2]), (AVVIO, ZERO, POSTI - 1))
    va_via, _, casa_ex = b.nuovo("va-via", LAZIO)
    cin_ex = b.cin(casa_ex)
    b.se_ne_va(va_via)
    eredi = [b.nuovo("erede%d" % n, cin_ex)[2] for n in range(2)]
    anello("il posto di chi se n'e' andato vale per uno solo di quelli che prendono la sua casa",
           ([b.paga(casa) for casa in eredi], b.lancio()[2]), ([ZERO, AVVIO], POSTI - 2))
    vecchio, _, casa_ex = b.nuovo("vecchio", LAZIO)
    cin_ex = b.cin(casa_ex)
    b.online_da(vecchio, 200, cin_ex)
    b.se_ne_va(vecchio)
    presa = b.pubblica(chi_nuova, cin_ex)
    anello("chi prende la casa di un ex host tiene i giorni e il posto suoi",
           (b.paga(nuova), b.paga(presa), b.lancio()[2]), (ZERO, ZERO, POSTI - 3))
    sospende, chi_sospende, casa_ex = b.nuovo("sospende", LAZIO)
    cin_ex = b.cin(casa_ex)
    b.online_da(sospende, 200, cin_ex)
    codice, _ = b.sito.json("/api/host/stato", {"slug": casa_ex, "stato": "sospeso"}, chi_sospende)
    _pretendi(codice == 200, "la casa non si sospende: %s" % codice)
    b.se_ne_va(sospende)
    _, _, torna = b.nuovo("torna", cin_ex)
    anello("sospendere la casa prima di cancellarsi non fa ripartire i giorni",
           b.paga(torna), FASE1)

    anello("la tariffa tecnica si paga sempre, anche con la commissione a zero",
           (sorted(b.tecniche), sorted(b.conti)), ([TECNICA], [0]))
    _i_testi(anello)
    return anelli


def principale(argomenti=None):
    p = argparse.ArgumentParser()
    p.add_argument("--guasto", default="", choices=[""] + sorted(GUASTI),
                   help="rompe un pezzo in memoria: l'esame deve nominare quell'anello")
    p.add_argument("--scrivi", action="store_true",
                   help="registra l'esito nella scheda (blocco 4). Mai a mano.")
    args = p.parse_args(argomenti)
    if args.scrivi and args.guasto:
        print("⛔ FERMO: `--guasto` non scrive: quel rosso e' costruito apposta.")
        return 1
    logging.disable(logging.CRITICAL)
    from fase85_pagamenti_stripe import ProviderStripe
    cartella = tempfile.mkdtemp(prefix="esame_zero_venti_")
    rimetti = _applica(args.guasto)
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0",
                                             "PAGA_STRUTTURA_ATTIVO": "1"}):    # come in produzione
            anelli = misura(cartella)
    except PremessaMancante as e:
        print("⛔ PREMESSA MANCANTE: %s" % e)
        print("   Senza il banco non si misura niente: NON ESEGUITO, mai verde.")
        return 1
    finally:
        rimetti()
        shutil.rmtree(cartella, ignore_errors=True)
        logging.disable(logging.NOTSET)

    print("⭐ L'ESAME DELLO ZERO AI PRIMI VENTI — chi ce l'ha, per quanto, e chi no")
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
