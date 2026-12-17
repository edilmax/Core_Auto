"""L'ESAME DELLA CASELLA HYPOTHESIS DEL BLOCCO SOLDI — «una macchina a stati di Hypothesis guida i
soldi con sequenze casuali -- pagamento, webhook doppi, fuori ordine o malformati, rimborso,
bonifico, controversia -- e dopo OGNI passo gli invarianti dei soldi reggono».

    python collaudi/esame_hypothesis_soldi.py            misura e stampa, NON scrive
    python collaudi/esame_hypothesis_soldi.py --scrivi   misura e SCRIVE nella scheda (anche un rosso)

COSA FA. Non costruisce un prodotto finto: guida `Corsa` di `test_macchina_dei_soldi.py` (D10: il
server vero in un processo, la rete di Stripe finta che ricorda, l'orologio finto di
`bombe_a_tempo`) con una `RuleBasedStateMachine` di Hypothesis:
  · inizio   = una configurazione (arrivo, politica, host collegato, importo) + prenota e paga;
  · regole   = un gesto per regola (se la sua premessa vera regge adesso, dopo il tempo che
               avanza col giro orario; una regola per gesto perche' Hypothesis per ogni vita ne
               spegne alcune a caso, e cosi' due gesti rari si incontrano), un webhook gia'
               mandato RIMANDATO (doppio e fuori ordine, con un evento nuovo e una firma nuova), un webhook MALFORMATO (firma sbagliata, JSON rotto, metadati mancanti,
               tipo sconosciuto, prenotazione di un altro);
  · dopo OGNI passo: i conti di `conti()` tornano (le ESPOSIZIONI si contano a parte, come in
               `esplora`) e `fase202_invarianti_archivi.scansiona_archivi` non trova violazioni ne'
               archivi ciechi; un rimando o un malformato non cambiano nessun fatto e nessuna
               risposta e' 5xx;
  · alla fine: dopo la partenza, `conti(fine=True)`.
La macchina gira in un processo SUO (`--macchina`): l'orologio finto vale per tutto il processo, e
la scheda va scritta con l'ora vera.

Verde solo se: le precondizioni reggono (casella trovata, passo della CI bloccante, la macchina
dei soldi in condizione di misurare), l'AUTOPROVA vede cadere la macchina su OGNUNO dei guasti veri
di `_guasti()` col conto che quel guasto deve rompere, e il giro vero finisce senza controesempi.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
sys.path.insert(0, QUI)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BLOCCO_SOLDI = 1
PASSO_CI = "python collaudi/esame_hypothesis_soldi.py"
COMANDO = PASSO_CI + " --scrivi"
JOB_CI = "hypothesis-soldi"
CI_YML = os.path.join(RADICE, ".github", "workflows", "ci.yml")
SEGNO = "ESITO_JSON="
# I NUMERI, DICHIARATI. Esempi = vite intere di una prenotazione; passi = regole per vita.
# L'AUTOPROVA HA LE STESSE VITE DEL GIRO (ricontrollo del 17/12). Il guasto «garanzia gia'
# divisa» (rimborso dell'admin dopo che la garanzia e' passata all'host) con 60 vite usciva per
# caso: gesti in una regola sola, Hypothesis 6.177.1 (Python 3.11, la CI) 4 semi su 8 e col seme
# fisso no. Un gesto per regola: 8 semi su 8 sulla 6.177.1 e 8 su 8 sulla 6.141.1 (Python 3.9),
# ma col seme fisso la 6.141.1 ancora no; con 200 si' su tutte e due. Hypothesis si ferma al
# primo controesempio: le vite in piu' costano tempo solo quando un guasto sfugge.
ESEMPI = 200
PASSI = 10
ESEMPI_AUTOPROVA = ESEMPI
VERSIONE_MINIMA = (6, 100)        # l'interfaccia delle macchine a stati che l'esame usa
# UN GUASTO PUO' FAR CADERE PIU' DI UN CONTO, e Hypothesis si ferma al primo controesempio. Qui
# solo quelli MISURATI (chiave = il metodo del guasto in `_guasti()`). 17/12, secondo e terzo giro
# rosso della #415, rifatto su Linux con Python 3.11.18 e Hypothesis 6.177.1: col freno «garanzia
# gia' divisa» tolto la macchina trova ospite_cancella (giorno d'arrivo) -> admin_rimborso ->
# chargeback e cade sul conto HOST; la stessa sequenza col prodotto SANO e' verde (il rimborso
# dell'admin risponde 409), col guasto risponde 200 e mette in 'trattenuto' un bonifico gia'
# partito. E' il guasto visto da un altro conto, non un caso. Che il conto PIATTAFORMA veda
# ancora questo guasto lo sorveglia la suite, con la sequenza fissa di `_guasti()`:
# test_C_l_autoprova_vede_i_guasti_veri_e_tace_a_macchina_sana in test_macchina_dei_soldi.py.
ALTRI_CONTI = {"_garanzia_gia_divisa": ("HOST",)}
MALFORMATI = ("firma_sbagliata", "json_rotto", "metadati_mancanti", "tipo_sconosciuto",
              "prenotazione_di_un_altro", "senza_firma")

NON_GUARDA = (
    "i conti li giudica `conti()` di test_macchina_dei_soldi: un difetto che quei conti non "
    "sanno vedere, questa macchina non lo vede (si guarda anche il giudice degli archivi, fase202)",
    "la rete di Stripe e' finta: risponde come quella vera dove conta, non in ogni dettaglio; "
    "cadute di rete e risposte lente le guarda l'esame di Toxiproxy",
    "una prenotazione per vita, un ospite, due notti, gli importi e le configurazioni di "
    "test_macchina_dei_soldi; niente gare fra due richieste nello stesso istante",
    "%d vite per giro, al piu' %d passi ognuna, sequenze scelte da Hypothesis con seme fisso "
    "(derandomize): stesso codice e stessa versione di Hypothesis, stesse sequenze; un'altra "
    "versione sceglie sequenze diverse (il job della CI la inchioda; il job `caselle` e il PC "
    "su Python 3.9 hanno la 6.141.1), e l'autoprova regge solo se i guasti escono con margine, "
    "non per fortuna (misurato su 8 semi per versione, non su tutti); non e' una prova "
    "su tutte le sequenze (quella, fino a due gesti, la fa test_macchina_dei_soldi)" % (ESEMPI, PASSI),
    "fuori ordine alla prima consegna manda solo il pagamento differito e la chiusura di una "
    "contestazione (vinta o persa); un bonifico tornato indietro (transfer.reversed) no: la rete "
    "finta non da' l'id del bonifico",
    "le ESPOSIZIONI (contestazione della carta dopo il bonifico) si contano e si stampano, "
    "non fanno rosso: sono un rischio del mestiere che il prodotto grida da se'",
)


# --------------------------------------------------------------------------------------
# LA MACCHINA (solo nel processo figlio `--macchina`: sposta l'orologio di tutto il processo)
# --------------------------------------------------------------------------------------
class ContiRotti(AssertionError):
    """Un conto non torna. `conti` = i nomi dei conti rotti, per l'autoprova (confronto esatto,
    non una parola cercata nel testo: revisione del 17/12)."""

    def __init__(self, conti, testo):
        super().__init__(testo)
        self.conti = sorted(set(conti))


def conti_rotti_in(e):
    """I conti rotti di un'eccezione o di un gruppo di eccezioni di Hypothesis."""
    fuori = set(getattr(e, "conti", ()) or ())
    for sotto in getattr(e, "exceptions", ()) or ():
        fuori |= conti_rotti_in(sotto)
    return fuori


GIUDIZI_ARCHIVI = ("I1", "I2", "I3", "I4", "I5")
WEBHOOK_TARDIVI = ("checkout.session.async_payment_succeeded", "charge.dispute.closed_won",
                   "charge.dispute.closed_lost")


def costruisci(M, radice, configurazioni, contatori):
    """La classe della macchina a stati sopra `M.Corsa`. `contatori` conta i passi eseguiti."""
    from hypothesis import strategies as st
    from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule
    from fase202_invarianti_archivi import scansiona_archivi

    class CorsaRegistrata(M.Corsa):
        """Come `Corsa`, ma ricorda ogni webhook mandato, per poterlo rimandare."""

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.inviati = []

        def _webhook(self, tipo, oggetto):
            # Come `Corsa._webhook`, ma il corpo si costruisce UNA volta: si manda e si ricorda
            # quello, con lo stesso id, perche' Stripe ritenta proprio quello. (Ricostruito dopo,
            # col contatore della rete, l'id era un altro se il server intanto aveva chiesto un
            # bonifico o un rimborso: ricontrollo del 17/12.)
            self.rete.conta += 1
            corpo = json.dumps({"id": "evt_%d" % self.rete.conta, "type": tipo,
                                "data": {"object": oggetto}})
            esito = self.riconsegna(corpo)
            self.inviati.append((tipo, json.loads(json.dumps(oggetto)), corpo))
            return esito

        def riconsegna(self, corpo):
            """Manda `corpo` al webhook con una firma nuova: la prima consegna e la riconsegna di
            Stripe (lo STESSO evento, stesso id e stesso corpo)."""
            firma = M._P["firma_di_test"](corpo, M.SEGRETO_WEBHOOK, M._ora())
            return self.r.gestisci("POST", "/api/payments/webhook", {}, corpo,
                                   {"Stripe-Signature": firma})

    def _conta(nome):
        contatori[nome] = contatori.get(nome, 0) + 1

    class MacchinaDeiSoldi(RuleBasedStateMachine):
        def __init__(self):
            super().__init__()
            self.c = None
            self.a_meta = False          # True mentre un passo e' in corso: la fine non si giudica

        @initialize(config=st.sampled_from(configurazioni))
        def prenota_e_paga(self, config):
            self.a_meta = True
            _conta("vite_iniziate")
            self.c = CorsaRegistrata(config, radice)
            self.c.prenota_e_paga()
            self.a_meta = False

        def un_gesto(self, tempo, gesto):
            """Un momento e un gesto in quel momento, come le sequenze di `corri` ("subito" =
            adesso, senza far passare il tempo). Non e' una regola: ogni gesto ha la SUA (sotto,
            `gesto_<nome>`), perche' lo sciame di Hypothesis accende e spegne le regole."""
            # NIENTE regola «il tempo passa» a se' (17/12): Hypothesis sceglieva quella molto piu'
            # dei gesti (217 contro 39) e il guasto «garanzia gia' divisa» non usciva; il tempo
            # passa qui, e un gesto impossibile in quel momento resta un passo di solo tempo.
            self.a_meta = True
            if tempo != "subito":
                _conta("tempi")
                self._fino_a(tempo)
            if not self.c.possibile(gesto):
                # NON `assume`: in una macchina a stati butterebbe la vita intera, e le vite
                # lunghe sparirebbero (revisione del 17/12). Il tempo e' passato: e' un passo.
                _conta("gesti_impossibili")
                self.a_meta = False
                return
            _conta("gesti")
            s, corpo = self.c.fai(gesto)
            assert s < 500, "il gesto %s risponde %d: %r" % (gesto, s, M._riduci(corpo))
            self.a_meta = False

        def _fino_a(self, tempo):
            """Il tempo avanza fino a `tempo` passando per OGNI momento di `TEMPI` in mezzo, col
            giro orario su ognuno, come `corri`: in produzione il giro gira ogni minuto, e un salto
            di giorni senza giro farebbe scadere un blocco sulla carta che nessuno ha incassato
            (un difetto del modello, visto il 17/12 alla prima prova)."""
            meta = max(M._ora() + 1, self.c.istante(tempo))
            for t in M.TEMPI[1:]:
                ist = self.c.istante(t)
                if M._ora() < ist < meta:
                    M._vai(ist)
                    self.c.giro_orario()
            M._vai(meta)
            self.c.giro_orario()

        @precondition(lambda self: self.c is not None and self.c.inviati)
        @rule(scelta=st.integers(min_value=0, max_value=10 ** 6), identico=st.booleans())
        def rimanda_un_webhook(self, scelta, identico):
            """Doppio e fuori ordine: un evento gia' mandato torna. `identico`: la riconsegna vera
            di Stripe, STESSO evento e stesso id con firma nuova (revisione del 17/12: con un id
            nuovo si prova solo il controllo sul fatto, non quello sull'evento gia' elaborato);
            altrimenti lo stesso fatto in un evento nuovo."""
            self.a_meta = True
            _conta("riconsegne" if identico else "rimandati")
            tipo, oggetto, corpo_evento = self.c.inviati[scelta % len(self.c.inviati)]
            prima = self.c.fatti()
            M._vai(M._ora() + 1)
            if identico:
                s, corpo = self.c.riconsegna(corpo_evento)
            else:
                s, corpo = M.Corsa._webhook(self.c, tipo, oggetto)
            assert s < 500, "il webhook %s rimandato risponde %d: %r" % (tipo, s, corpo)
            dopo = self.c.fatti()
            prima["ora"] = dopo["ora"]
            assert prima == dopo, "il webhook %s rimandato ha cambiato i fatti: %s" % (
                tipo, _differenze(prima, dopo))
            self.a_meta = False

        @rule(tipo=st.sampled_from(MALFORMATI + WEBHOOK_TARDIVI))
        def webhook_strano(self, tipo):
            """Un MALFORMATO (non deve cambiare niente) o un TARDIVO: fuori ordine alla PRIMA
            consegna, un evento mai visto su questa prenotazione arriva dopo cancellazioni,
            rimborsi, bonifici. Il tardivo puo' cambiare i fatti; i conti li giudica l'invariante."""
            if tipo in MALFORMATI:
                return self._malformato(tipo)
            self.a_meta = True
            _conta("tardivi")
            M._vai(M._ora() + 1)
            rif = self.c.rif
            if tipo == "checkout.session.async_payment_succeeded":
                s, corpo = self.c._webhook(tipo, {"id": "cs_" + rif, "payment_intent": "pi_" + rif,
                                                  "metadata": {"riferimento": rif}})
            else:
                s, corpo = self.c._webhook("charge.dispute.closed", {
                    "id": "dp_" + rif, "payment_intent": "pi_" + rif, "currency": "eur",
                    "amount": self.c.rete.incassato(rif), "status": tipo.rsplit("_", 1)[1]})
            assert s < 500, "il webhook tardivo %s risponde %d: %r" % (tipo, s, corpo)
            self.a_meta = False

        def _malformato(self, tipo):
            self.a_meta = True
            _conta("malformati")
            prima = self.c.fatti()
            M._vai(M._ora() + 1)
            s, corpo = malformato(M, self.c, tipo)
            assert s < 500, "il webhook malformato %s risponde %d: %r" % (tipo, s, corpo)
            dopo = self.c.fatti()
            prima["ora"] = dopo["ora"]
            assert prima == dopo, "il webhook malformato %s ha cambiato i fatti: %s" % (
                tipo, _differenze(prima, dopo))
            self.a_meta = False

        @invariant()
        def i_conti_tornano(self):
            if self.c is None or self.a_meta:
                return
            # se un controllo cade, la fine corsa NON si giudica: il suo errore coprirebbe questo
            self.a_meta = True
            _conta("controlli")
            rossi, nomi = [], []
            for conto, codice, perche in M.conti(self.c.fatti()):
                if conto == "ESPOSIZIONE":
                    _conta("esposizioni")
                else:
                    rossi.append("%s/%s: %s" % (conto, codice, perche))
                    nomi.append(conto)
            if rossi:
                raise ContiRotti(nomi, "conti rotti: %s" % "; ".join(rossi))
            rap = scansiona_archivi(self.c.cartella, ora=M._ora)
            if rap.get("violazioni") or rap.get("ciechi"):
                raise ContiRotti(["ARCHIVI"], "giudice degli archivi: violazioni %r, archivi "
                                 "ciechi %r" % (rap.get("violazioni"), rap.get("ciechi")))
            # un giudice che non ha giudicato non e' verde (revisione del 17/12): tutti e cinque
            # i giudizi eseguiti, nessuno fallito, e la prenotazione letta davvero
            falliti = [n for n in rap.get("non_eseguiti") or []
                       if "giudizio e' fallito" in n or "manca il giornale" in n]
            mancano = set(GIUDIZI_ARCHIVI) - set(rap.get("verificati") or ())
            letti = (rap.get("letti") or {}).get("prenotazioni", 0)
            assert not falliti and not mancano and letti > 0, (
                "il giudice degli archivi non ha giudicato: falliti %r, mancano %s, prenotazioni "
                "lette %r" % (falliti, sorted(mancano), letti))
            self.a_meta = False

        def teardown(self):
            if self.c is None:
                return
            try:
                if not self.a_meta:
                    self._fino_a("dopo_partenza")
                    M._vai(M._ora() + 3600)
                    self.c.giro_orario()
                    fine = [r for r in M.conti(self.c.fatti(), fine=True) if r[0] != "ESPOSIZIONE"]
                    if fine:
                        raise ContiRotti([r[0] for r in fine], "a fine corsa: %s" % "; ".join(
                            "%s/%s: %s" % r for r in fine))
                    # la vita conta solo arrivata qui: quelle scartate o cadute no (revisione 17/12)
                    _conta("vite")
            finally:
                self.c.chiudi()

    # UN GESTO, UNA REGOLA (ricontrollo del 17/12). Hypothesis sceglie la regola fra quelle
    # accese e, per ogni vita, ne spegne alcune a caso («swarm testing», Groce et al., ISSTA
    # 2012: `FeatureStrategy` in hypothesis/stateful.py). Con gli 11 gesti dentro una regola sola
    # non poteva spegnerne nessuno, e due gesti rari in fila (giorno d'arrivo: «tutto ok», poi il
    # rimborso dell'admin) uscivano per caso: con la 6.141 si', con la 6.177 della CI no.
    # «subito» pesa di piu' (17/12): un gesto fatto prima che passi il tempo (l'ospite che
    # cancella appena pagato) e' dove stanno tre dei sei guasti dell'autoprova.
    momenti = st.one_of(st.just("subito"), st.sampled_from(M.TEMPI))

    def regola_del_gesto(gesto):
        def fai_il_gesto(self, tempo):
            self.un_gesto(tempo, gesto)
        fai_il_gesto.__name__ = "gesto_" + gesto      # lo sciame le distingue per nome
        return rule(tempo=momenti)(fai_il_gesto)

    for gesto in M.GESTI:
        setattr(MacchinaDeiSoldi, "gesto_" + gesto, regola_del_gesto(gesto))
    return MacchinaDeiSoldi


def _differenze(prima, dopo):
    return {k: (prima.get(k), dopo.get(k)) for k in sorted(set(prima) | set(dopo))
            if prima.get(k) != dopo.get(k)}


def malformato(M, c, tipo):
    """Un webhook che il server deve rifiutare o ignorare senza muovere niente."""
    c.rete.conta += 1
    evt = "evt_malformato_%d" % c.rete.conta
    altro = "BV-NON-ESISTE-%d" % c.rete.conta
    oggetti = {
        "metadati_mancanti": ("checkout.session.completed",
                              {"id": "cs_" + altro, "payment_intent": "pi_" + altro}),
        "tipo_sconosciuto": ("charge.qualcosa_di_nuovo", {"id": "ch_" + altro}),
        "prenotazione_di_un_altro": ("checkout.session.completed",
                                     {"id": "cs_" + altro, "payment_intent": "pi_" + altro,
                                      "metadata": {"riferimento": altro}}),
    }
    if tipo in ("firma_sbagliata", "json_rotto", "senza_firma"):
        t, o = "checkout.session.completed", {"id": "cs_" + c.rif, "payment_intent": "pi_" + c.rif,
                                              "metadata": {"riferimento": c.rif}}
    else:
        t, o = oggetti[tipo]
    corpo = json.dumps({"id": evt, "type": t, "data": {"object": o}})
    if tipo == "json_rotto":
        corpo = corpo[: len(corpo) // 2]
    segreto = "whsec_sbagliato" if tipo == "firma_sbagliata" else M.SEGRETO_WEBHOOK
    firma = {} if tipo == "senza_firma" else {
        "Stripe-Signature": M._P["firma_di_test"](corpo, segreto, M._ora())}
    return c.r.gestisci("POST", "/api/payments/webhook", {}, corpo, firma)


def gira(M, radice, configurazioni, esempi, passi):
    """-> (ok, testo del controesempio o "", contatori, secondi). In `contatori["conti_rotti"]`
    i conti rotti dei controesempi (vuoto se la macchina e' caduta per altro: un guasto della
    macchina, non un conto)."""
    from hypothesis import HealthCheck, settings
    from hypothesis.reporting import with_reporter
    from hypothesis.stateful import run_state_machine_as_test
    contatori = {}
    Macchina = costruisci(M, radice, configurazioni, contatori)
    regole = settings(max_examples=esempi, stateful_step_count=passi, deadline=None,
                      derandomize=True, database=None, print_blob=False,
                      suppress_health_check=list(HealthCheck))
    righe = []
    inizio = time.perf_counter()          # `time.time` e' l'orologio finto: il cronometro no
    try:
        with with_reporter(righe.append):
            run_state_machine_as_test(Macchina, settings=regole)
        ok, testo = True, ""
    except Exception as e:
        ok = False
        testo = "\n".join(str(r) for r in righe) + "\n" + _racconta(e)
        contatori["conti_rotti"] = sorted(conti_rotti_in(e))
    return ok, testo, contatori, int(time.perf_counter() - inizio)


def _racconta(e, livello=0):
    """Ogni controesempio per intero: Hypothesis ne raccoglie piu' d'uno in un gruppo, e i passi
    che lo riproducono li attacca come note all'eccezione."""
    rientro = "  " * livello
    righe = ["%s%s: %s" % (rientro, type(e).__name__, str(e).splitlines()[0] if str(e) else "")]
    righe.extend(rientro + "  " + str(n) for n in getattr(e, "__notes__", ()) or ())
    for sotto in getattr(e, "exceptions", ()) or ():
        righe.append(_racconta(sotto, livello + 1))
    return "\n".join(righe)


def figlio(argv):
    """Il processo della macchina. Stampa una riga SEGNO + JSON e basta."""
    sys.path.insert(0, RADICE)
    import test_macchina_dei_soldi as M
    M._accendi()
    radice = tempfile.mkdtemp(prefix="hypothesis_soldi_")
    fuori = {"problemi": [], "autoprova": [], "giro": None}
    try:
        problemi = M.precondizioni(radice)
        fuori["problemi"] = problemi
        if problemi:
            return fuori
        if "--autoprova" in argv:
            cls = M._P["server"].RouterHTTP
            prima = M._impronta_produzione()
            for nome, metodo, finto, config, _seq, conto in M._guasti():
                vero = getattr(cls, metodo)
                setattr(cls, metodo, finto)
                try:
                    ok, testo, cont, sec = gira(M, radice, (config,), ESEMPI_AUTOPROVA, PASSI)
                finally:
                    setattr(cls, metodo, vero)
                ammessi = (conto,) + ALTRI_CONTI.get(metodo, ())
                fuori["autoprova"].append({"guasto": nome, "conto": " o ".join(ammessi),
                                           "caduta": not ok,
                                           "conto_visto": bool(set(ammessi)
                                                               & set(cont.get("conti_rotti", ()))),
                                           "secondi": sec,
                                           "testo": testo, "contatori": cont})
            fuori["produzione_intatta"] = prima == M._impronta_produzione()
        else:
            ok, testo, cont, sec = gira(M, radice, M.CONFIGURAZIONI, ESEMPI, PASSI)
            fuori["giro"] = {"ok": ok, "testo": testo, "contatori": cont, "secondi": sec}
        return fuori
    finally:
        import shutil
        shutil.rmtree(radice, ignore_errors=True)


def lancia_figlio(*argomenti):
    """(esito figlio o None, coda dell'uscita). Uscita letta diretta, mai da un tubo."""
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--macchina"] + list(argomenti),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=RADICE, timeout=3 * 3600)
    for r in reversed(proc.stdout.splitlines()):
        if r.startswith(SEGNO):
            return json.loads(r[len(SEGNO):]), ""
    return None, "uscita %d senza esito: %s" % (proc.returncode, (proc.stdout + proc.stderr)[-2000:])


# --------------------------------------------------------------------------------------
# L'ESAME (processo con l'ora vera)
# --------------------------------------------------------------------------------------
def condizioni_blocco():
    from piano import BLOCCHI
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    return blocco[0]["finito_quando"] if len(blocco) == 1 else ()


def indice_casella():
    trovate = [i for i, t in enumerate(condizioni_blocco()) if "macchina a stati di Hypothesis" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def passo_ci_bloccante(testo_ci):
    """(ok, dettaglio): il job JOB_CI esegue PASSO_CI ESATTAMENTE una volta, senza `if` ne'
    `continue-on-error`, installa requirements.txt e Hypothesis a versione fissa, e il gate lo
    aspetta."""
    try:
        import yaml
    except Exception as e:
        return False, "PyYAML non si importa: il file della CI non si puo' leggere (%s)" % e
    try:
        doc = yaml.safe_load(testo_ci)
    except Exception as e:
        return False, "ci.yml illeggibile come YAML: %s" % e
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not isinstance(jobs.get(JOB_CI), dict):
        return False, "il job %r non c'e' in ci.yml" % JOB_CI
    job = jobs[JOB_CI]
    for chiave in ("if", "continue-on-error"):
        if chiave in job:
            return False, "il job %r ha %r: %r" % (JOB_CI, chiave, job[chiave])
    passi = [s for s in (job.get("steps") or []) if isinstance(s, dict)]
    eseguono = [s for s in passi if PASSO_CI in str(s.get("run", ""))]
    if len(eseguono) != 1:
        return False, "il job %r esegue %r %d volte, non una" % (JOB_CI, PASSO_CI, len(eseguono))
    passo = eseguono[0]
    if str(passo.get("run", "")).strip() != PASSO_CI:
        return False, "il comando del passo dev'essere esattamente %r, e' %r" % (
            PASSO_CI, passo.get("run"))
    for chiave in ("if", "continue-on-error", "shell", "working-directory"):
        if chiave in passo:
            return False, "il passo ha %r: %r" % (chiave, passo[chiave])
    installa = " ".join(str(s.get("run", "")) for s in passi[: passi.index(passo)])
    # `hypothesis==`: la versione INCHIODATA (17/12): con un'altra le sequenze cambiano e
    # l'autoprova misurata non vale piu'
    for serve in ("-r requirements.txt", "hypothesis=="):
        if "pip install" not in installa or serve not in installa:
            return False, "il job %r non installa %r prima dell'esame" % (JOB_CI, serve)
    gate = jobs.get("gate")
    needs = gate.get("needs") if isinstance(gate, dict) else None
    if isinstance(needs, str):
        needs = [needs]
    if not isinstance(needs, list) or JOB_CI not in needs:
        return False, "il job %r non e' fra quelli che il gate aspetta" % JOB_CI
    return True, "%s esegue %r, bloccante, aspettato dal gate" % (JOB_CI, PASSO_CI)


def versione_hypothesis():
    try:
        import hypothesis
        return tuple(int(x) for x in hypothesis.__version__.split(".")[:2]), hypothesis.__version__
    except Exception as e:
        return None, "non si importa: %s" % e


def precondizioni():
    fuori = []
    i = indice_casella()
    fuori.append(("UNA condizione del blocco nomina la macchina di Hypothesis", i is not None,
                  "indice %s" % i))
    v, testo = versione_hypothesis()
    fuori.append(("Hypothesis c'e' ed e' almeno %d.%d" % VERSIONE_MINIMA,
                  v is not None and v >= VERSIONE_MINIMA, testo))
    try:
        with open(CI_YML, encoding="utf-8") as f:
            ok_ci, dettaglio_ci = passo_ci_bloccante(f.read())
    except OSError as e:
        ok_ci, dettaglio_ci = False, "ci.yml non si legge: %s" % e
    fuori.append(("il passo della CI esiste e blocca", ok_ci, dettaglio_ci))
    return all(b for _, b, _ in fuori), fuori


def giudica_autoprova(esito):
    """(ok, righe): ogni guasto fa cadere la macchina col SUO conto, e la produzione e' intatta."""
    if esito is None:
        return False, ["la macchina dell'autoprova non ha dato un esito"]
    if esito.get("problemi"):
        return False, ["la macchina dei soldi non e' in condizione di misurare: %s" % esito["problemi"]]
    righe, ok = [], bool(esito.get("autoprova"))
    for a in esito.get("autoprova", []):
        buono = a["caduta"] and a["conto_visto"]
        ok = ok and buono
        righe.append("%s %s (conto %s, %d s)" % (
            "OK  " if buono else "NO  ", a["guasto"], a["conto"], a["secondi"]))
        if not buono:
            # un NO dice QUALI conti ha visto e tutto il racconto (17/12: tagliato a 300
            # caratteri, il secondo giro rosso della #415 non diceva quale conto era caduto)
            visti = (a.get("contatori") or {}).get("conti_rotti") or []
            righe.append("     conti visti: %s" % (", ".join(visti) if visti else "nessuno"))
            righe.extend("     | " + r for r in (a["testo"] or "la macchina NON e' caduta").splitlines())
    if not esito.get("produzione_intatta"):
        ok = False
        righe.append("NO   i file di produzione sono cambiati durante l'autoprova (sha256)")
    return ok, righe


def main(argv):
    if "--macchina" in argv:
        print(SEGNO + json.dumps(figlio(argv), default=str), flush=True)
        return 0
    print("=" * 86)
    print("ESAME HYPOTHESIS — la macchina a stati che guida i soldi")
    print("=" * 86)
    ok, pre = precondizioni()
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, buono, motivo in pre:
        print("  %-9s %-60s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
    if not ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        return 2
    esito_ap, guasto = lancia_figlio("--autoprova")
    ok_ap, righe_ap = giudica_autoprova(esito_ap)
    print("AUTOPROVA: ogni guasto vero di `_guasti()` deve far cadere la macchina (D18 punto 2)")
    for r in righe_ap + ([guasto] if guasto else []):
        print("  " + r)
    if not ok_ap:
        print("VERDETTO: ⛔ FERMO — l'autoprova non regge, quindi NON misuro e NON scrivo.")
        return 2
    esito, guasto = lancia_figlio()
    motivi = []
    if esito is None:
        motivi.append(guasto)
    elif esito.get("problemi"):
        motivi.append("la macchina dei soldi non e' in condizione di misurare: %s" % esito["problemi"])
    elif not esito["giro"]["ok"]:
        visti = (esito["giro"].get("contatori") or {}).get("conti_rotti") or []
        motivi.append("conti visti: %s\n%s" % (", ".join(visti) if visti else "nessuno",
                                                esito["giro"]["testo"]))
    giro = (esito or {}).get("giro") or {}
    cont = giro.get("contatori") or {}
    if giro and not cont.get("vite"):
        motivi.append("nessuna vita eseguita: un giro vuoto non e' un verde (S7)")
    verde = not motivi
    print("")
    print("GIRO: %d vite arrivate in fondo (%d iniziate), %d gesti (%d impossibili saltati), "
          "%d passaggi di tempo, %d webhook rimandati, %d riconsegne identiche, %d tardivi, "
          "%d malformati, %d controlli dei conti, %d esposizioni, %s s" % tuple(
              [cont.get(k, 0) for k in ("vite", "vite_iniziate", "gesti", "gesti_impossibili",
                                        "tempi", "rimandati", "riconsegne", "tardivi",
                                        "malformati", "controlli", "esposizioni")]
              + [giro.get("secondi")]))
    print("VERDETTO: %s" % ("✅ VERDE" if verde else "⛔ ROSSO"))
    for m in motivi:
        print("   perche': %s" % m)
    if "--scrivi" in argv:
        import scheda
        riga = scheda.registra(condizioni_blocco()[indice_casella()], esito=verde,
                               denominatore=int(cont.get("vite", 0)), comando=COMANDO,
                               ordine=BLOCCO_SOLDI, motivo="; ".join(motivi)[:500] or None)
        print("SCRITTA: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    else:
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    print("⛔ COSA QUESTO ESAME NON GUARDA (D18 punto 3)")
    for n in NON_GUARDA:
        print("   · %s" % n)
    print("=" * 86)
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
