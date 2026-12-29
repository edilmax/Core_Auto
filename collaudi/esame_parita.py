"""L'ESAME DELLA CASELLA DEI PREZZI CONTRO LE OTA (Blocco 4): nessun risparmio inventato, nessuna
aggiunta al prezzo dell'host, e un controllo a campione che si accorge di chi da noi mette di piu'.

    python collaudi/esame_parita.py                 misura e MOSTRA
    python collaudi/esame_parita.py --scrivi        ...e SCRIVE nella scheda (un rosso, col suo motivo,
                                                    finche' manca un pezzo)
    python collaudi/esame_parita.py --casi N        casi generati per relazione (di serie 300)
    python collaudi/esame_parita.py --con-guasto    aggiunge un centesimo al prezzo dell'host: deve
                                                    gridare, e NON scrive mai
    python collaudi/esame_parita.py --guasto NOME   rompe un pezzo del controllo a campione, idem
    python collaudi/esame_parita.py --autoprova     si vede gridare e tacere su moduli finti (D18 punto 2)

⛔ IL TESTO DELLA CASELLA NON SI RICOPIA: si legge da `collaudi/piano.py` (Blocco 4) cercando la
   sottostringa stabile `MARCA`: una e una sola.

⛔ LA CASELLA E' STATA RISCRITTA IL 23/12/2026. Prima prometteva «SEMPRE meno che sulle OTA»: questo
   esame la dichiarava NON MISURABILE dal 2026-09-07, perche' il solo «prezzo OTA» del codice era la
   stima a percentuali fisse di `fase125`, mostrata a ogni ospite come un risparmio. Quel giorno la
   frase e' stata tolta dal sito e `fase125` e' rimasto senza chiamanti.

COSA MISURA (con Hypothesis; denominatore = casi):
  P1  il preventivo VERO (`fase59.quota`, lo stesso motore di `esame_prezzi`) non chiede mai all'ospite
      piu' del prezzo dell'host: senza sconti e' notte x notti esatto, con gli sconti e' di meno, e il
      totale e' quel prezzo piu' la tassa di soggiorno, senza altre voci;
  P2  `fase190.e_violazione` e' giusta ai confini: nostro <= OTA*(1+2%) -> nessuna violazione, un
      centesimo sopra -> violazione; ingressi non validi -> mai violazione;
  P3  il gestore fase190 (in memoria): una segnalazione con OTA piu' basso oltre tolleranza nasce
      «aperto», una infondata nasce «respinto»; l'annuncio con una violazione verificata perde il badge
      e la penalita' scatta, chi non ne ha prende il bonus; il punteggio non scende mai sotto 0;
  P4  tre fatti letti dai file: il sito non calcola ne' mostra un prezzo OTA stimato, la pagina
      dell'ospite non nomina gli altri siti (quindi non puo' dire di costare meno di loro), e il
      contratto dell'host non impone la parita' (sarebbe nulla: L. 124/2017 art. 1 c. 166);
  P5  il controllo a campione del pannello admin, sul server VERO acceso su questo computer: sceglie
      annunci e date, mostra il prezzo che pagherebbe l'ospite, confronta col prezzo che una persona ha
      visto, avvisa il fondatore, e un annuncio mai controllato (o controllato troppo tempo fa) non
      risulta a posto. `--guasto NOME` rompe un pezzo in memoria (`GUASTI_P5`): deve diventare rossa P5.

⛔ D18: precondizioni; --autoprova su moduli finti (sani e storti); NON_GUARDA; --con-guasto e --guasto
   non scrivono; guardia `TestLEsameDellaParitaNonPuoBARARE` in test_pipeline_ci.py.
"""
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
for _p in (RADICE, QUI):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import scheda  # noqa: E402
from piano import BLOCCHI  # noqa: E402

BLOCCO = 4
MARCA = "prezzo visto davvero"
COMANDO = "python collaudi/esame_parita.py --scrivi"
CASI_DI_SERIE = 300
FILE_DEL_SITO = ("fase83_server.py", "deploy/index.html", "deploy/commissioni.html")
FILE_CONTRATTO = ("fase163_accettazioni.py",)
RELAZIONI_RICHIESTE = ("P1", "P2", "P3", "P5")
GUASTI_P5 = {
    "mai-guardata-a-posto": "una casa che nessuno ha mai controllato risulta a posto",
    "vale-per-sempre": "un controllo vecchio non scade piu'",
    "prezzo-inventato": "il prezzo mostrato per il confronto non e' quello che paga l'ospite",
    "confronto-qualunque": "si salva anche un prezzo visto a condizioni diverse",
    "nessun-avviso": "da noi costa di piu' e nessuno lo sa",
    "un-altro-sito-copre": "un sito a posto fa sparire quello dove la casa costa meno",
    "punisce-l-host": "chi da noi costa di piu' viene tolto dalla vetrina",
    "chiunque-lo-legge": "il controllo lo apre anche chi non e' amministratore",
    "muore-col-riavvio": "i controlli fatti spariscono quando il server si riavvia",
}

NON_GUARDA = (
    "il pulsante del pannello: il controllo a campione si prova chiamando le stesse porte, il giro coi "
    "pulsanti lo fa `esame_catene_admin.py` (catena 15)",
    "se la persona ha letto bene il prezzo sull'altro sito: quel numero lo scrive lei",
    "il prezzo VERO sulle OTA: nessun modulo lo legge, quindi questo esame non dice se da noi costa meno; "
    "a parita' di prezzo dell'host, per l'ospite costa UGUALE",
    "«paga in struttura»: l'ospite spende la stessa cifra, il servizio e' a carico dell'host (lo guardano "
    "le prove di fase188 e `TestLaCasaDiUnPrivato` di fase190)",
    "la tassa di soggiorno: in P1 vale zero, i suoi conti li fa `esame_prezzi.py`",
    "il ranking: `punteggio_visibilita` e' un segnale puro che nessun motore di ricerca legge oggi, e "
    "penalizzare chi non fa la parita' sarebbe un obbligo indiretto (Reg. UE 2022/720 art. 5)",
    "le frasi che non nominano nessun sito («conviene», «meno caro») e le pagine per l'host, che parlano "
    "delle commissioni altrui: i testi li guardano test_fase83_server e audit_millimetrico",
)


# --------------------------------------------------------------------------------------
# 1. LE RELAZIONI (pure: ricevono i moduli, rendono [(nome, casi, contro_esempi)])
# --------------------------------------------------------------------------------------
def relazioni(quota, e_violazione, punteggio, crea_gestore, *, casi=CASI_DI_SERIE, seme=0):
    from hypothesis import given, settings, strategies as st, HealthCheck, seed
    S = settings(max_examples=casi, deadline=None, database=None, suppress_health_check=list(HealthCheck))
    N = st.integers(min_value=1, max_value=50_000_000)
    esiti = []

    def corri(nome, corpo):
        contati, contro = {"n": 0}, []

        def prova(**kw):
            contati["n"] += 1
            errore = corpo(**kw)
            if errore:
                contro.append("%s -> %s" % (kw, errore))
                raise AssertionError(errore)
        try:
            seed(seme)(S(given(**corpo.strategie)(prova)))()
        except AssertionError:
            pass
        esiti.append((nome, contati["n"], contro[:3]))

    def p1(notte, notti, sconto, nr):
        c = quota(notte, notti=notti, sconto_settimana_bps=sconto, sconto_mese_bps=sconto, non_rimborsabile=nr)
        pieno, chiesto = notte * notti, c["prezzo_guest_cents"]
        if chiesto > pieno:
            return "si chiede %d all'ospite, l'host ha messo %d" % (chiesto, pieno)
        if not sconto and not nr and chiesto != pieno:
            return "senza sconti si chiede %d e non %d" % (chiesto, pieno)
        if c["totale_cents"] != chiesto + c["tassa_soggiorno_cents"]:
            return "nel totale %d c'e' una voce oltre al prezzo %d e alla tassa %d" % (
                c["totale_cents"], chiesto, c["tassa_soggiorno_cents"])
        return ""
    p1.strategie = dict(notte=st.integers(min_value=100, max_value=300_000), notti=st.integers(min_value=1, max_value=40),
                        sconto=st.sampled_from([0, 0, 500, 2000]), nr=st.booleans())
    corri("P1 chi paga online paga il prezzo dell'host e la tassa, niente altro", p1)

    def p2(ota, delta):
        soglia = ota + ota * 200 // 10000
        if e_violazione(soglia, ota):
            return "nostro=%d (= OTA+2%%) segnato come violazione" % soglia
        if not e_violazione(soglia + 1, ota):
            return "nostro=%d (OTA+2%% + 1 cent) NON segnato" % (soglia + 1)
        if e_violazione(max(0, ota - delta), ota):
            return "nostro sotto l'OTA (%d < %d) segnato come violazione" % (max(0, ota - delta), ota)
        if e_violazione(None, ota) or e_violazione(ota + 10**9, 0) or e_violazione(ota, -5):
            return "un ingresso non valido ha dato violazione"
        return ""
    p2.strategie = dict(ota=N, delta=st.integers(min_value=0, max_value=50_000_000))
    corri("P2 e_violazione: giusta ai confini (tolleranza 2%), mai su ingressi non validi", p2)

    def p3(nostro, sotto, base):
        g = crea_gestore()
        ota_basso = max(1, nostro - nostro * sotto // 10000)            # sotto = quanto l'OTA e' piu' basso, in bps
        rid = g.segnala(alloggio_slug="casa", ota_nome="ota", ota_prezzo_cents=ota_basso, nostro_prezzo_cents=nostro)
        if rid is None:
            return "segnalazione valida rifiutata"
        attesa = "aperto" if e_violazione(nostro, ota_basso) else "respinto"
        stato = [r for r in g.segnalazioni() if r["id"] == rid][0]["stato"]
        if stato != attesa:
            return "segnalazione nata '%s', attesa '%s' (nostro=%d ota=%d)" % (stato, attesa, nostro, ota_basso)
        s0 = g.stato_parita("casa")
        if attesa == "respinto" and not s0["badge_vip"]:
            return "una segnalazione infondata toglie il badge"
        if attesa == "aperto":
            if s0["badge_vip"]:
                return "una violazione aperta lascia il badge"
            g.risolvi(rid, "verificato")
            s1 = g.stato_parita("casa")
            # la penalita' deve portare SOTTO la base (non solo sotto «base + bonus»)
            if not s1["penalita"] or (base > 0 and punteggio(base, s1) >= base):
                return "una violazione verificata non penalizza il ranking (base %d -> %d)" % (base, punteggio(base, s1))
        if punteggio(base, g.stato_parita("casa")) < 0:
            return "punteggio sotto zero"
        if g.segnala(alloggio_slug="casa", ota_nome="ota", ota_prezzo_cents=0, nostro_prezzo_cents=nostro) is not None:
            return "una segnalazione con OTA a 0 e' stata accettata"
        return ""
    p3.strategie = dict(nostro=N, sotto=st.integers(min_value=0, max_value=5000),
                        base=st.integers(min_value=0, max_value=100))
    corri("P3 fase190: la segnalazione nasce giusta, la violazione verificata penalizza, mai sotto zero", p3)
    return esiti


def _applica(guasto):
    """Rompe UN pezzo del controllo a campione in memoria; torna la funzione che lo rimette com'era."""
    import fase190_rate_parity as modulo
    from fase83_server import RouterHTTP as router
    gestore = modulo.GestoreRateParity
    if guasto == "mai-guardata-a-posto":
        dove, nome, vero = gestore, "esito", gestore.esito

        def rotto(s, *a):
            e = vero(s, *a)
            return dict(e, esito="a_posto") if e["esito"] == "da_controllare" else e
    elif guasto == "vale-per-sempre":
        dove, nome, rotto = modulo, "GIORNI_VALIDITA", 10 ** 6
    elif guasto == "prezzo-inventato":
        dove, nome, vero = router, "_casa_da_confrontare", router._casa_da_confrontare

        def rotto(s, *a):
            c = vero(s, *a)
            return c and dict(c, nostro_prezzo_cents=c["nostro_prezzo_cents"] - 1)
    elif guasto == "confronto-qualunque":
        dove, nome, vero = router, "_admin_parita_scrivi", router._admin_parita_scrivi

        def rotto(s, body, headers):
            return vero(s, json.dumps(dict(json.loads(body), alla_pari=True)), headers)
    elif guasto == "nessun-avviso":
        dove, nome, rotto = router, "_parita_avvisa", lambda *_a: True
    elif guasto == "un-altro-sito-copre":
        dove, nome, vero = gestore, "controlli", gestore.controlli

        def rotto(s):
            return {casa: visti[-1:] for casa, visti in vero(s).items()}
    elif guasto == "punisce-l-host":
        dove, nome, vero = router, "_parita_avvisa", router._parita_avvisa

        def rotto(s, casa, *a):
            s._sys.catalogo.imposta_stato(casa["slug"], "sospeso")
            return vero(s, casa, *a)
    elif guasto == "chiunque-lo-legge":
        dove, nome, vero = router, "_admin_parita", router._admin_parita

        def rotto(s, _headers):
            return vero(s, {"X-Admin-Key": "ak"})
    elif guasto == "muore-col-riavvio":
        dove, nome, vero = modulo, "crea_gestore_rate_parity", modulo.crea_gestore_rate_parity

        def rotto(percorso, **k):
            return vero(percorso + "-%d" % time.monotonic_ns(), **k)
    else:
        return lambda: None
    originale = getattr(dove, nome)
    setattr(dove, nome, rotto)
    return lambda: setattr(dove, nome, originale)


def _giro_a_campione(cartella):
    """[(che cosa si pretende, vero o falso)]: una casa vera, dal primo sguardo al riavvio."""
    import esame_contatti as banco
    admin, porta, passi = {"X-Admin-Key": "ak"}, "/api/admin/parita", []
    sistema = banco._sistema(cartella)
    posta = sistema.email_provider = banco.Posta()
    sito = banco.Sito(sistema)
    banco._pubblica(sito)

    def guarda(dal=None):
        stato, o = (dal or sito).json(porta, None, admin)
        banco._pretendi(stato == 200, "il controllo a campione non si apre: %s %s" % (stato, o))
        return o

    def scrivi(ota, prezzo, **altro):
        return sito.json(porta, {
            "slug": casa["slug"], "ota": ota, "ota_prezzo_cents": prezzo, "alla_pari": True,
            "check_in": casa["check_in"], "check_out": casa["check_out"], "ospiti": casa["ospiti"],
            "valuta": casa["valuta"], **altro}, admin)

    o = guarda()
    passi.append(("una casa mai controllata non risulta a posto",
                  (o["conta"]["da_controllare"], o["conta"]["a_posto"]) == (1, 0)))
    banco._pretendi([c["slug"] for c in o["campione"]] in ([], [banco.SLUG]), "campione strano")
    passi.append(("il campione propone la casa, le notti e dove guardare", bool(o["campione"])
                  and o["campione"][0]["check_in"] in o["campione"][0]["link"]["booking"]))
    if not o["campione"]:
        return passi
    casa = o["campione"][0]
    _s, q = sito.json("/api/concierge/quote", {
        "alloggio_id": casa["slug"], "check_in": casa["check_in"], "check_out": casa["check_out"],
        "party": casa["ospiti"]})
    nostro = q.get("totale_cents")
    banco._pretendi(nostro, "niente preventivo: %s" % q)
    passi.append(("il nostro prezzo e' quello del preventivo dell'ospite",
                  casa["nostro_prezzo_cents"] == nostro))
    vetrina = sito.json("/api/catalogo")
    banco._pretendi(vetrina[1].get("totale"), "la vetrina e' vuota: %s" % (vetrina,))
    passi.append(("solo chi e' amministratore lo apre e ci scrive",
                  [sito.json(porta, corpo, {"X-Admin-Key": "sbagliata"})[0]
                   for corpo in (None, {"slug": casa["slug"]})] == [401, 401]))
    passi.append(("un prezzo visto a condizioni diverse non si salva",
                  scrivi("airbnb", nostro - 3000, alla_pari=False)[0] == 422
                  and not sistema.parita.segnalazioni()))
    s, e = scrivi("airbnb", nostro - 3000)
    passi.append(("da noi costa di piu': lo dice, con la differenza",
                  (s, e.get("esito"), e.get("differenza_cents")) == (201, "costa_di_piu", 3000)))
    passi.append(("il fondatore riceve l'email con la casa e il sito",
                  posta.arrivata(banco.NOI, casa["slug"], "airbnb")))
    s, e = scrivi("booking", nostro)
    passi.append(("un altro sito a posto non copre quello dove costa meno",
                  (s, e.get("esito")) == (201, "costa_di_piu")
                  and [c["slug"] for c in guarda()["da_chiamare"]] == [casa["slug"]]))
    passi.append(("chi costa di piu' da noi resta in vetrina com'era", sito.json("/api/catalogo") == vetrina))
    riacceso = banco.Sito(banco._sistema(cartella))
    passi.append(("dopo un riavvio la casa e' ancora fra quelle da chiamare",
                  [c["slug"] for c in guarda(riacceso)["da_chiamare"]] == [casa["slug"]]))
    s, e = scrivi("airbnb", nostro)
    passi.append(("riguardato quel sito, la casa torna a posto", (s, e.get("esito")) == (201, "a_posto")))
    sistema.parita._ora = lambda: time.time() + 400 * 86400
    passi.append(("un controllo vecchio non vale piu'", guarda()["conta"]["da_controllare"] == 1))
    return passi


def controllo_a_campione(guasto=""):
    """P5 come le altre relazioni: (nome, casi, contro_esempi). Senza banco: zero casi, mai verde."""
    from unittest import mock
    import fase182_riconciliazione
    from esame_contatti import PremessaMancante, _stripe_finto
    from fase85_pagamenti_stripe import ProviderStripe
    nome = "P5 il controllo a campione del pannello, sul server vero"
    cartella, rimetti = tempfile.mkdtemp(prefix="esame_parita_"), _applica(guasto)
    logging.disable(logging.CRITICAL)
    try:                     # niente esce dal computer: ne' Stripe, ne' chi mette le marche temporali
        with mock.patch.object(ProviderStripe, "_fetch_reale", staticmethod(_stripe_finto)), \
                mock.patch.object(fase182_riconciliazione, "_fetch_reale",
                                  lambda *_a: {"data": [], "has_more": False}), \
                mock.patch.dict(os.environ, {"MARCA_TEMPORALE": "0"}):
            passi = _giro_a_campione(cartella)
    except PremessaMancante as e:
        return nome, 0, ["PREMESSA MANCANTE: %s" % e]
    finally:
        rimetti()
        logging.disable(logging.NOTSET)
        shutil.rmtree(cartella, ignore_errors=True)
    return nome, len(passi), [cosa for cosa, vero in passi if not vero]


def misurabilita(radice=RADICE):
    """P4: i tre fatti letti dai file, saltando i commenti. Un file che non si legge vale NO: zero
    trovati in un file mai aperto non e' «non c'e'» (sbaglio S1)."""
    def fatto(nome, files, pattern):
        trovati = 0
        for f in files:
            try:
                with io.open(os.path.join(radice, f), encoding="utf-8") as h:
                    testo = h.read()
            except (OSError, UnicodeDecodeError) as e:
                return nome, False, "non letto: %s (%s)" % (f, type(e).__name__)
            if not testo.strip():
                return nome, False, "vuoto: %s" % f
            trovati += len(re.findall(pattern, re.sub(r"(?m)^\s*//.*$", "", testo)))
        return nome, trovati == 0, "%d occorrenze in %s" % (trovati, ", ".join(files))
    return [fatto("il sito non calcola ne' mostra un prezzo OTA stimato", FILE_DEL_SITO,
                  r"(?i)confronta_guest|confronto_ota|ota_pre\b|€\s?1\d\d\s?[–〜~-]\s?1\d\d"),
            # nessun nome, nessun confronto: vale per qualunque giro di parole, in ogni lingua
            fatto("la pagina dell'ospite non nomina gli altri siti", FILE_DEL_SITO[1:2],
                  r"\bBooking\b|(?i:booking\.com|airbnb|vrbo|expedia|agoda)|\bOTAs?\b"),
            fatto("il contratto dell'host non impone la parita' (sarebbe nulla)", FILE_CONTRATTO,
                  r"(?i)parit[aà]\b")]


def giudica(esiti, misure):
    """(verde, passi, motivi, denominatore). Verde SOLO se ogni relazione richiesta e' stata ESEGUITA e
    regge, e i fatti sono SI': una relazione che manca e' NON ESEGUITA, non un successo (S7)."""
    passi, den = [], 0
    for nome, n, contro in esiti:
        den += n
        passi.append((nome + " (%d casi)" % n, n > 0 and not contro,
                      ("; ".join(contro)[:300]) if contro else ("" if n > 0 else "ZERO casi")))
    for r in RELAZIONI_RICHIESTE:
        if r not in [nome.split(" ")[0] for nome, _n, _c in esiti]:
            passi.append((r + " NON ESEGUITA", False, "la relazione manca dall'esame"))
    if not misure:
        passi.append(("P4 NON ESEGUITA", False, "nessun fatto letto"))
    for nome, ok, dett in misure:
        passi.append(("P4 " + nome, ok, dett))
    motivi = ["%s (%s)" % (n_, d) if d else n_ for n_, ok, d in passi if not ok]
    return not motivi, passi, motivi, den


def condizione():
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO]
    cond = blocco[0]["finito_quando"] if len(blocco) == 1 else ()
    trovate = [c for c in cond if MARCA in str(c)]
    if len(trovate) != 1:
        raise ValueError("il Blocco %d ha %d caselle con «%s», ne serve una sola" % (BLOCCO, len(trovate), MARCA))
    return trovate[0]


def moduli_veri():
    from esame_prezzi import motore_vero
    from fase190_rate_parity import (GestoreRateParity, _ConnCondivisa, e_violazione,
                                     punteggio_visibilita)

    def gestore_in_memoria():
        # ⛔ DIFETTO LATENTE TROVATO IL 2026-09-07 (scritto, non riparato): la fabbrica
        # `crea_gestore_rate_parity(":memory:")` apre una connessione NUOVA a ogni chiamata, e in
        # memoria ogni connessione e' un archivio vuoto -> «no such table: parity_reports» alla
        # prima segnalazione. Il modulo ha gia' `_ConnCondivisa` per questo caso, ma la fabbrica
        # non lo usa (fase190:183-185). Qui si usa l'involucro del modulo, direttamente.
        con = sqlite3.connect(":memory:", check_same_thread=False)
        return GestoreRateParity(lambda: _ConnCondivisa(con))
    return motore_vero, e_violazione, punteggio_visibilita, gestore_in_memoria


def precondizioni():
    fuori = []
    try:
        fuori.append(("la casella esiste nel piano, una sola", True, " ".join(str(condizione()).split())[:70]))
    except Exception as e:
        fuori.append(("la casella esiste nel piano, una sola", False, "%s: %s" % (type(e).__name__, e)))
    try:
        impronta = scheda.impronta_del_blocco(BLOCCO)
        fuori.append(("il blocco ha un'impronta", bool(impronta), impronta or "il piano non si legge"))
    except Exception as e:
        fuori.append(("il blocco ha un'impronta", False, str(e)))
    try:
        c, v, p, g = moduli_veri()
        r = c(10000, notti=3)
        fuori.append(("il preventivo vero e fase190 rispondono", r.get("prezzo_guest_cents") == 30000,
                      "3 notti da 10000 -> %s" % r.get("prezzo_guest_cents")))
        g().segnala(alloggio_slug="x", ota_nome="o", ota_prezzo_cents=1, nostro_prezzo_cents=1)
    except Exception as e:
        fuori.append(("il preventivo vero e fase190 rispondono", False, "%s: %s" % (type(e).__name__, e)))
    try:
        import hypothesis  # noqa: F401
        fuori.append(("hypothesis e' installata", True, hypothesis.__version__))
    except Exception as e:
        fuori.append(("hypothesis e' installata", False, str(e)))
    return all(ok for _, ok, _ in fuori), fuori


# --------------------------------------------------------------------------------------
# 2. L'AUTOPROVA (D18 punto 2): moduli finti, sani e storti
# --------------------------------------------------------------------------------------
def moduli_finti(guasto=None):
    def quota(notte, *, notti, sconto_settimana_bps=0, sconto_mese_bps=0, non_rimborsabile=False):
        prezzo = notte * notti
        prezzo -= prezzo * (sconto_settimana_bps if notti >= 7 else 0) // 10000
        if guasto == "prezzo_gonfiato":
            prezzo = notte * notti + 1
        return {"prezzo_guest_cents": prezzo, "tassa_soggiorno_cents": 0,
                "totale_cents": prezzo + (1 if guasto == "voce_in_piu" else 0)}

    def e_viol(n, o, *, tolleranza_bps=200):
        try:
            n, o = int(n), int(o)
        except (TypeError, ValueError):
            return False
        if isinstance(n, bool) or n < 0 or o <= 0:
            return False
        soglia = o + o * tolleranza_bps // 10000
        return n >= soglia if guasto == "confine_sbagliato" else n > soglia

    def punteggio(base, stato):
        b = int(base)
        if stato.get("violazioni_verificate", 0) > 0 and guasto != "niente_penalita":
            b -= 40
        elif stato.get("badge_vip"):
            b += 15
        return max(0, b)

    class _G:
        def __init__(self):
            self.r = []

        def segnala(self, *, alloggio_slug, ota_nome, ota_prezzo_cents, nostro_prezzo_cents, **k):
            if ota_prezzo_cents <= 0:
                return None
            st = "aperto" if e_viol(nostro_prezzo_cents, ota_prezzo_cents) else "respinto"
            self.r.append({"id": len(self.r) + 1, "stato": st})
            return len(self.r)

        def risolvi(self, rid, esito):
            self.r[rid - 1]["stato"] = esito
            return True

        def segnalazioni(self):
            return list(self.r)

        def stato_parita(self, slug):
            ap = sum(1 for x in self.r if x["stato"] == "aperto")
            ve = sum(1 for x in self.r if x["stato"] == "verificato")
            return {"violazioni_aperte": ap, "violazioni_verificate": ve,
                    "badge_vip": ap == 0 and ve == 0, "penalita": ve > 0}
    return quota, e_viol, punteggio, _G


def autoprova():
    si = [("a", True, ""), ("b", True, "")]
    pannello = [("P5 finto", 1, [])]
    casi = (("tutto sano, col controllo a campione", None, si, pannello, set()),
            ("manca il controllo a campione", None, si, [], {"P5"}),
            ("il sito mostra ancora un prezzo OTA stimato", None, [("a", False, "1"), ("b", True, "")], pannello, {"P4"}),
            ("nessun fatto letto dai file", None, [], pannello, {"P4"}),
            ("un centesimo sopra il prezzo dell'host", "prezzo_gonfiato", si, pannello, {"P1"}),
            ("una voce in piu' nel totale", "voce_in_piu", si, pannello, {"P1"}),
            ("la violazione scatta gia' sul confine (>=)", "confine_sbagliato", si, pannello, {"P2"}),
            ("la violazione verificata non penalizza", "niente_penalita", si, pannello, {"P3"}))
    righe, riuscita = [], True
    for nome, guasto, misure, in_piu, rosse_attese in casi:
        c, v, p, g = moduli_finti(guasto)
        verde, passi, motivi, den = giudica(relazioni(c, v, p, g, casi=40, seme=1) + in_piu, misure)
        rosse = set(m.split(" ")[0] for m in motivi)
        ok = (rosse == rosse_attese)
        riuscita = riuscita and ok
        righe.append("   %-48s -> rosse %-10s (attese %-10s) den %d%s" % (
            nome, ",".join(sorted(rosse)) or "-", ",".join(sorted(rosse_attese)) or "-", den,
            "" if ok else "   ⛔ NON E' QUELLO CHE DOVEVA DIRE: %s" % "; ".join(motivi)[:200]))
    return riuscita, righe


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    os.chdir(RADICE)
    casi = int(argv[argv.index("--casi") + 1]) if "--casi" in argv else CASI_DI_SERIE
    print("=" * 86)
    print("🧾 ESAME DEL BLOCCO 4 — casella «... %s ...» (preventivo vero + fase190, %d casi per relazione)" % (MARCA, casi))
    print("=" * 86)
    if "--autoprova" in argv:
        print("🔁 AUTOPROVA — l'esame si vede gridare e tacere su moduli finti (D18 punto 2)")
        riuscita, righe = autoprova()
        for r in righe:
            print(r)
        print("VERDETTO: %s" % ("✅ l'esame grida sui moduli storti e tace su quelli sani"
                                if riuscita else "⛔ L'ESAME NON E' AFFIDABILE"))
        return 0 if riuscita else 1
    guasto = argv[argv.index("--guasto") + 1] if "--guasto" in argv[:-1] else ""
    if "--guasto" in argv and guasto not in GUASTI_P5:
        print("⛔ FERMO: `--guasto` vuole uno di questi nomi: %s" % ", ".join(sorted(GUASTI_P5)))
        return 2
    if ("--con-guasto" in argv or guasto) and "--scrivi" in argv:
        print("⛔ FERMO: con un guasto dentro non si scrive.")
        return 2
    tutte_ok, righe = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, ok, motivo in righe:
        print("  %-9s %-62s %s" % ("OK" if ok else "⛔ NO", nome, motivo))
    if not tutte_ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge: NON misuro e NON scrivo.")
        return 2
    c, v, p, g = moduli_veri()
    if "--con-guasto" in argv:
        print("⚠️  PASSATA COL GUASTO DENTRO: all'ospite si chiede un centesimo piu' del prezzo dell'host")
        vero = c

        def c(notte, **kw):
            r = dict(vero(notte, **kw))
            r["prezzo_guest_cents"] += 1
            r["totale_cents"] += 1
            return r
    if guasto:
        print("⚠️  GUASTO INIETTATO: %s" % GUASTI_P5[guasto])
    esiti = relazioni(c, v, p, g, casi=casi) + [controllo_a_campione(guasto)]
    verde, passi, motivi, den = giudica(esiti, misurabilita())
    print("")
    for nome, ok, dettaglio in passi:
        print("  %s  %s%s" % ("OK  " if ok else "ROSSO", nome, ("  -> " + dettaglio[:300]) if dettaglio else ""))
    print("")
    print("VERDETTO: %s — %d passi su %d, denominatore %d (casi generati)"
          % ("✅ VERDE" if verde else "⛔ ROSSO", sum(1 for _n, ok, _d in passi if ok), len(passi), den))
    if motivi:
        print("   perche': %s" % "; ".join(motivi)[:700])
    if "--scrivi" in argv:
        riga = scheda.registra(condizione(), esito=verde, denominatore=den, comando=COMANDO,
                               ordine=BLOCCO, motivo="; ".join(motivi)[:900] or None)
        print("  SCRITTA nella scheda: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    else:
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    print("-" * 86)
    print("⛔ COSA QUESTO ESAME NON HA ESAMINATO (D18 punto 3)")
    for r in NON_GUARDA:
        print("   · %s" % r)
    print("=" * 86)
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main())
