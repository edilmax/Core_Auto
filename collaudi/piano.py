"""IL PIANO DELLA MACCHINA — dieci blocchi, e a dire se sono finiti e' una MACCHINA.

⛔ PERCHE' ESISTE QUESTO FILE (2026-08-15, ordine del fondatore)
==============================================================================
*«Se non mettiamo a posto questo foglio, ogni chat fa quel che vuole.»*

Aveva ragione, e la prova sta nel codice, non nelle opinioni. Il guardiano che c'era
prima -- `collaudi/piano_dei_soldi.py` -- prova a capire il piano **leggendo la prosa**
scritta a mano dentro i documenti:

    _ANCORA_GIUDICATI = re.compile(r"passati dal giudice - (\\d+)")
    _CONTO_GIUDICATI  = re.compile(r"(\\d+) moduli dei soldi giudicati")

Cioe': una macchina che cerca di indovinare un tema. Cambia una parola e diventa cieca;
riscrivi il paragrafo e il piano e' un altro. **Il piano non puo' vivere in un racconto.**

Qui si gira al contrario, ed e' tutta la differenza:

    PRIMA:  la chat scrive il racconto  ->  la macchina prova a leggerlo
    ADESSO: la macchina tiene i DATI    ->  il racconto lo stampa lei

`BLOCCHI` qui sotto **e' il piano**. Non lo descrive: lo E'. Ogni blocco dichiara i suoi
moduli, gli strumenti d'ingegneria che DEVE aver superato (presi dalla ricerca del
2026-08-14, non inventati) e cosa vuol dire «finito» per quel mestiere. E ogni cosa che
si puo' misurare la misura questo file, non una frase.

==============================================================================
COSA GARANTISCE MECCANICAMENTE (e cosa no -- D18 punto 3)
==============================================================================
GARANTISCE:
  G1  ogni `fase*.py` del progetto sta in ESATTAMENTE UN blocco: un modulo nuovo che
      nessuno classifica fa diventare ROSSO questo controllo il giorno stesso. E' la
      difesa contro «costruito e dimenticato», che qui e' gia' costato decine di moduli
      dimenticati e una classifica di rischio tarata su numeri gonfiati.
      ⛔ QUI C'ERA UNA CIFRA (59), ED ERA SMENTITA. Veniva da un conto fatto partendo anche
      da `app.py`, che in produzione non ci va (misurato il 2026-08-18: nessuna immagine lo
      copia). Il numero vero lo produce `python collaudi/raggiungibilita.py`, e non si
      ricopia: un numero che descrive lo stato della macchina non si scrive, si PRODUCE.
      ⚠️ E notare DOVE si era nascosto: la voce 7 del foglio unico, che esiste apposta per
      stanare i numeri scritti a mano, legge solo i `.md` -- in un `.py` come questo non
      poteva vederlo. L'ha trovato una revisione indipendente, non uno strumento nostro.
  G2  nessun blocco nomina un modulo che non esiste (sbaglio S2: i nomi si leggono, non
      si inventano -- `fase186_guardiano_stati.py` fu inventato due volte).
  G3  nessun modulo sta in due blocchi (un modulo con due padroni non ha nessun padrone).
  G4  ogni strumento dichiarato obbligatorio esiste davvero in `collaudi/`.
  G5  un blocco NON puo' dichiararsi FINITO senza la prova: lo stato lo calcola questo
      file dalle misure, non lo digita una chat. E' il divieto B1 applicato ai giudizi.

NON GARANTISCE (dichiarato, perche' un taglio silenzioso fa sembrare «coperto» cio' che
nessuno ha guardato):
  N1  «modulo coperto» qui vuol dire **il suo nome compare in un file di test**. NON vuol
      dire che quel test lo esegua, ne' che lo esegua bene. E' un limite reale: un modulo
      puo' essere nominato e morto al 94% dentro (misurato su `fase133`).
  N2  non misura la mutazione, la copertura di riga, ne' gli esiti degli strumenti: quelli
      li scrivono gli strumenti stessi nella SCHEDA (il pezzo 5 del piano, «la scheda la
      scrive il Giudice»).
      ✅ DAL 2026-08-21 LA SCHEDA C'E': `collaudi/scheda.py`. Un blocco risulta finito solo
      quando **un attrezzo** ha spuntato tutte le sue caselle -- misurandole, su QUESTO
      commit, avendo guardato piu' di zero cose.
      ✅ E DAL 2026-08-21 SERA UN ATTREZZO LA SCRIVE: `mutazione_prodotto.scrivi_la_scheda`,
      chiamata a fine giro. ⚠️ Ma **scritta non vuol dire spuntata**: la casella si spunta
      solo se quel giro ha coperto TUTTO il blocco ed e' uscito pulito. Lo stato vero non si
      legge qui, si chiede: `python collaudi/scheda.py --blocco 1`.
      ⛔ Prima del 21/08 la casella era una COSTANTE e nessun blocco poteva risultare finito
      **per costruzione**; la mattina del 21/08 scadeva sul COMMIT, quindi sei esami passati
      in sei sessioni si svuotavano a vicenda -- irraggiungibile in un altro modo. Adesso
      scade sull'impronta del CODICE del blocco, che e' la sola cosa che quella misura guarda.
  N3  non legge i 5 documenti e non li giudica: quello lo fa `audit_millimetrico.py`.

==============================================================================
COME SI USA
==============================================================================
    python collaudi/piano.py            # stampa il piano misurato, esce 1 se c'e' una
                                        # contraddizione fra i dati e la macchina
    python collaudi/piano.py --breve    # solo il riepilogo per blocco

Lo stampa anche `collaudi/regole_avvio.py` a ogni inizio di sessione, cosi' nessuna chat
puo' dire «non sapevo cosa fare».
"""
import io
import os
import re
import sys

try:  # Windows: la console cp1252 non regge gli accenti -> uscita tollerante
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ==============================================================================
# LA CASSETTA DEGLI ATTREZZI — dalla ricerca industriale del 2026-08-14
# ==============================================================================
# Ogni voce dice: come si chiama qui da noi, e COSA dimostra. Un blocco elenca quali
# di questi gli si applicano: non tutti servono a tutto, ed e' il punto -- la ricerca
# dice che AWS non sceglie UN metodo, ne usa SEI, ognuno per cio' che sa vedere.
ATTREZZI = {
    "mutazione": (
        "collaudi/mutazione_prodotto.py",
        "rompe il motore di proposito: i test se ne accorgono? (Google, IEEE TSE 2021)"),
    "z3": (
        "test_fase199_invarianti.py",
        "dimostrazione matematica: le leggi dei soldi non si possono violare (Bornholt, SOSP 2021)"),
    "hypothesis": (
        "collaudi/fuzz_soldi.py",
        "test a proprieta': uccide ~50x i mutanti di un test normale (Ravi & Coblenz, OOPSLA 2025)"),
    "oracolo": (
        "collaudi/oracolo_tassa.py",
        "un secondo calcolo scritto separatamente ricalcola da zero e confronta"),
    "gare": (
        "collaudi/gare_estreme.py",
        "concorrenza: due che prenotano lo stesso letto nello stesso istante"),
    "orologio": (
        "collaudi/bombe_a_tempo.py",
        "il tempo che passa: scadenze, hold, finestre di penale"),
    "produzione": (
        "collaudi/verifica_produzione.py",
        "verifica a tempo di esecuzione sulla macchina VERA (AWS PObserve, 2023)"),
    "plausibilita": (
        "collaudi/plausibilita.py",
        "questo numero ha senso nel mondo vero? (1.800.000 yen a notte no)"),
    "occhio": (
        "collaudi/occhio_del_fondatore.py",
        "chi apre questa pagina, cosa legge davvero?"),
    "permessi": (
        "collaudi/mappa_scoperta.py",
        "matrice dei permessi: ogni rotta riservata x nessuna credenziale"),
    "finti_verdi": (
        "collaudi/caccia_finti_verdi.py",
        "test saltati, senza asserzioni, guardie che non possono fallire"),
    "stati_impossibili": (
        "collaudi/stati_impossibili.py",
        "lo stato che «non puo' capitare» si costruisce a mano, adesso (D19)"),
    "conti": (
        "collaudi/conti_stripe.py",
        "i conti col gestore veri: la tariffa copre il costo?"),
    "e2e": (
        "collaudi/percorso_e2e.py",
        "il percorso intero come lo fa una persona, dall'inizio alla fine"),
}

# ==============================================================================
# 💶 GIA' PROVATO CON SOLDI VERI — non si rifa' (voce 73 di RIPRENDI, chiesta dal 18/10)
# ==============================================================================
# Nato il 6/11/2026: una chat ha proposto al fondatore una «prova generale con soldi veri»
# che lui aveva gia' fatto piu' volte (fondatore: «abbiamo fatto prove come ospite e host piu'
# volte con prenotazioni vere in vari modi»). La fonte di ogni riga e' RIPRENDI: la voce 73 e
# la riga «RIMBORSI DELLE PROVE VERE, misurati su Stripe LIVE in sola lettura». Si rifa' una
# prova solo se cambia il codice che quella strada attraversa E una casella qui sotto lo chiede.
# ⛔ L'ultima riga dice cio' che NON e' ancora stato visto: senza, «provato sul vero» sembrerebbe tutto.
PROVATO_SUL_VERO = (
    "16/8/2026 · pagamento vero con la carta del fondatore e rimborso intero riuscito su Stripe",
    "29/9-2/10/2026 · pagamento vero e prova della controversia: «Restituisci» riuscito il 2/10",
    "3/10/2026 · prenotazione vera BVIP-7040 pagata con Link, cancellata dal voucher e rimborsata "
    "lo stesso giorno",
    "4/10/2026 · l'host (il fondatore) collegato a Stripe LIVE",
    # 6/12/2026: le righe qui sotto lette su Stripe LIVE in sola lettura (saldo e movimenti dal
    # server, chat 839688db). Fino a quel giorno l'ultima riga diceva «quota di a2c63fd8 ferma da
    # ottobre, saldo negativo»: era vecchia di un mese, e il fondatore l'ha corretta a memoria.
    # 6/12 sera (chat e4ebed04): la riga «MAI visto» diceva «arrivo in banca non riletto», ma il
    # conto Stripe dell'host, riletto in sola lettura, ha il versamento del 9/11 «paid».
    "4/11/2026 · pagamento vero di 5,02 EUR con la carta del fondatore (Stripe trattiene 0,33) e "
    "bonifico all'host di 4,12 EUR partito, non stornato",
    "9/11/2026 · i 4,12 EUR arrivati in banca all'host: versamento «paid» del 9/11 sul conto Stripe "
    "dell'host (riletto il 6/12) e visti arrivare dal fondatore sul suo conto il 9/11",
    "9/11/2026 · partita anche la quota ferma da ottobre (a2c63fd8, 0,11 EUR): il saldo dei "
    "pagamenti resta a +0,05 EUR",
    "MAI visto con soldi veri: gli 0,11 EUR del 9/11 arrivati in banca -- il 6/12 sono ancora nel "
    "saldo Stripe dell'host, che ha versamenti giornalieri, e il perche' non e' verificato. "
    "E da novembre Stripe addebita ogni mese costi fissi Connect e Radar (3,11 EUR per novembre, "
    "pagati il 2/12 coi 5 EUR della ricarica del 18/10: restano 1,94 EUR in «Rimborsi e contestazioni»)",
)

# ==============================================================================
# ⛔ I DIECI BLOCCHI — QUESTO E' IL PIANO
# ==============================================================================
# «ordine» = in che sequenza si lavorano. Non e' la grandezza a decidere: decide il
# danno che fa un guasto li' dentro. I soldi di una persona vera vengono prima di una
# pagina di marketing, sempre.
#
# «finito_quando» = le condizioni, in italiano, che rendono quel blocco chiuso. Sono
# scritte perche' le legga un essere umano, ma ognuna e' pensata per diventare una
# MISURA: quando lo strumento che la misura esiste, si aggancia qui.
BLOCCHI = (
    {
        "ordine": 1,
        "nome": "SOLDI E PAGAMENTI",
        "perche": "un guasto qui toglie soldi veri a una persona vera: e' l'unico blocco "
                  "dove un difetto non si puo' rimediare con una correzione",
        "moduli": (
            # 2026-09-08 (mezza casella 7, «autorizzato»): l'archivio degli eventi del webhook.
            # Un 2xx e' il punto di non ritorno -- Stripe non riprova mai piu' -- quindi
            # l'evento si scrive PRIMA di rispondere, e se non si riesce a scriverlo la
            # risposta NON e' 2xx. Entra qui, e l'impronta del blocco cambia: le caselle gia'
            # verdi si rimisurano coi loro attrezzi, non si riportano a mano.
            "fase204_eventi_stripe",
            "fase15_idempotency", "fase17_money", "fase35_pagamenti",
            "fase65_split_payment", "fase85_pagamenti_stripe", "fase87_stripe_webhook",
            "fase99_multicurrency", "fase101_stripe_connect", "fase102_motore_autonomo",
            "fase104_gateway_asia", "fase131_payout_dashboard", "fase133_split_quote_uguali",
            "fase149_deposito_cauzionale", "fase160_escrow_garanzia", "fase162_pagamenti_pendenti",
            "fase167_credito_single_use", "fase177_financial_controller", "fase181_audit_console",
            "fase182_riconciliazione", "fase183_carta_offsession", "fase186_guardiano",
            "fase188_paga_struttura", "fase191_blocco_globale", "fase199_invarianti",
            # 2026-09-04 (casella 6, «autorizzato»): il giro quotidiano dei cinque invarianti
            # sugli archivi veri. Entra qui, e l'impronta del blocco cambia: le caselle gia'
            # verdi si rimisurano coi loro attrezzi, non si riportano a mano.
            "fase202_invarianti_archivi",
        ),
        # ⛔ IL PERCORSO DEL DENARO — decisione del fondatore del 2026-08-22, e nasce da una
        #    misura. La casella della mutazione pretendeva zero punti scoperti su TUTTI i 24
        #    moduli qui sopra: col censimento sono **1.097 punti**, e a 84 secondi a punto
        #    (misurato su `fase87` il 2026-08-22: 15 punti in 21 minuti, commit 28c35c6) fanno
        #    **~25 ore di solo calcolo**, prima ancora di scrivere i test che mancheranno.
        #    Peggio: quel numero CRESCE quando si migliora il generatore -- da 6.012 a 7.566
        #    punti in due settimane, a codice fermo. Un traguardo che si allontana mentre
        #    cammini non e' severo: e' irraggiungibile, ed e' il motivo per cui questo blocco
        #    e' rimasto aperto dal 20 luglio al 22 agosto.
        # 💡 Lo dice anche la ricerca gia' in casa (appendice, Google): l'85% dei mutanti e'
        #    inutile e il punteggio di mutazione NON e' il numero da inseguire.
        # ⛔ NON e' un ammorbidimento: e' un bersaglio. Questi cinque sono i moduli che un
        #    euro attraversa DAVVERO -- entra (85), viene confermato (87), va sul conto
        #    dell'host (101), si divide fra ospiti (65), esce col bonifico (131). 246 punti,
        #    ~6 ore: una notte, non settimane. Gli altri 19 restano sorvegliati dalla guardia
        #    di mutazione in CI (60 mutanti scritti a mano su 17 file, a ogni push) e dal
        #    resto delle caselle di questo blocco.
        "moduli_mutazione": (
            "fase65_split_payment", "fase85_pagamenti_stripe", "fase87_stripe_webhook",
            "fase101_stripe_connect", "fase131_payout_dashboard",
        ),
        "attrezzi": ("z3", "hypothesis", "mutazione", "oracolo", "orologio", "conti",
                     "produzione", "stati_impossibili", "e2e"),
        "finito_quando": (
            "le dimostrazioni z3 sugli invarianti GIRANO in CI, e i test che le portano "
            "NON risultano saltati",
            # ⛔ CORRETTA IL 2026-08-17, e la correzione conta piu' del testo. Diceva: «il
            # rimborso all'ospite parte DA SOLO». Ma il 2026-08-16 il fondatore ha deciso
            # l'opposto -- a mano, con la lista e il pulsante: «se la macchina sbaglia ci
            # rimetto conti, fiducia, credibilita'». Una riga d'arrivo che descrive un
            # obiettivo ABBANDONATO non si spunta mai: chi arriva dopo lavora per far
            # sparire una casella che non doveva esserci, oppure dichiara «finito» a caso.
            # La riga d'arrivo vera non e' COME partono i soldi, e' SE arrivano.
            "i soldi tornano DAVVERO all'ospite da OGNI strada che porta a un rimborso, non "
            "solo da quella che qualcuno si e' ricordato di provare (il 2026-08-16 le strade "
            "erano due e ne funzionava una). ⛔ L'AUTOMATICO NON e' la riga d'arrivo di "
            "questo blocco: e' una decisione del fondatore, e si accende dopo -- prima si "
            "guadagna la fiducia, poi si toglie il dito",
            # ⛔ RISCRITTA IL 2026-09-04 col «fai la cosa giusta» del fondatore. Diceva: «gli
            #    orologi di prova Stripe hanno visto scadere hold, payout e penale davvero».
            #    Era IMPOSSIBILE come scritta, misurato sulla documentazione (3 e 4 settembre,
            #    7 pagine di docs.stripe.com): i test clock di Stripe si agganciano SOLO a
            #    Customer, abbonamenti, fatture e preventivi; nessun test helper fa scadere
            #    un'autorizzazione, maturare un bonifico o spostare un PaymentIntent/Transfer/
            #    Payout; in prova «le transazioni vengono regolate immediatamente». Le nostre
            #    tre scadenze sono timer NOSTRI (fase162 `scadenza_ts`, fase160
            #    `sblocco_auto_ts`, fase111 sui giorni all'arrivo). La riga d'arrivo tiene
            #    cio' che contava -- le tre finestre scadono DAVVERO e il giudice e' esterno --
            #    e cambia il meccanismo: l'orologio e' il nostro, Stripe di PROVA rilegge.
            #    Chiave = testo: la casella e' tornata vuota da sola, e la scrive solo
            #    `collaudi/esame_orologi.py`.
            "hold, payout e penale scadono davvero in un giro contro Stripe di PROVA con "
            "l'orologio NOSTRO spostato, e i tre esiti si rileggono da Stripe (rimborso "
            "dell'hold, bonifico all'host, penale addebitata)",
            "esistono le relazioni metamorfiche sull'aritmetica del denaro",
            # ⛔ RISTRETTA IL 2026-08-22, e il testo dice ORA su cosa si misura: una riga
            #    d'arrivo che nomina un insieme diverso da quello che l'attrezzo guarda e'
            #    una bugia scritta nel posto peggiore. I moduli stanno in `moduli_mutazione`
            #    qui sopra, col perche' e i numeri che l'hanno deciso.
            "zero punti di mutazione scoperti sul PERCORSO DEL DENARO -- i cinque moduli che "
            "un euro attraversa davvero: entra, viene confermato, va sul conto dell'host, si "
            "divide fra ospiti, esce col bonifico -- sul codice che la produzione ESEGUE",
            "gli invarianti sono verificati in PRODUZIONE, non solo nei test",
            # ⛔ LE OTTO RIGHE QUI SOTTO SONO ENTRATE IL 2026-09-05 col «fai la cosa giusta» del
            #    fondatore, dopo la sua domanda «in parte si', cosa vorresti dire con i numeri».
            #    La porta del METODO (collaudi/METODO_v4.md, PARTE 12) aveva SETTE righe NO sui
            #    soldi e una regola (7.4, «ogni ora») che NESSUNA delle sei caselle qui sopra
            #    misurava: finire quelle sei non chiudeva la porta dei soldi, e «finito» avrebbe
            #    mentito. Stanno IN CODA, mai in mezzo: gli attrezzi (esame_*.py) trovano la
            #    propria casella per INDICE. Ognuna nasce «mai misurata»: la scrive solo
            #    l'attrezzo che la misura, e quasi tutte chiedono prima una riga di produzione
            #    («autorizzato») per poter diventare verdi.
            #    ⚠️ Le tre caselle del webhook (7, 8, 9) sono state RISCRITTE la sera del 5/9
            #    dopo la ricerca D25 della chat A (docs Stripe «Receive events», «Fulfill
            #    orders», «Events», «Idempotent requests»; GitHub e Shopify «webhook best
            #    practices»; Hookdeck): «rispondi 200 subito» (7) e «se fallisce NON 200» (9)
            #    si contraddicevano alla lettera. La scelta (D12, nostra): l'evento si SALVA e
            #    si risponde 200 SEMPRE (finche' non e' salvato, non 200: Stripe ritenta fino a
            #    3 giorni); l'elaborazione viene DOPO e, se fallisce, il retry e' NOSTRO e il
            #    fallimento e' un'anomalia del Guardiano, non un codice HTTP.
            #    ⛔ RISCRITTA IL 2026-09-27 («la cosa giusta» del fondatore, D12). La casella
            #    diceva «risponde 200 subito ... e lo elabora DOPO, in un passo separato», dalla
            #    pagina GENERICA dei webhook (docs.stripe.com/webhooks: «Restituisci rapidamente
            #    una risposta 2xx», «Gestire gli eventi in modo asincrono»). Ma la guida di Stripe
            #    per il NOSTRO caso -- la consegna dopo il Checkout, docs.stripe.com/checkout/
            #    fulfillment, letta il 2026-09-27 -- consegna DENTRO il gestore e risponde 200
            #    dopo, e dice che Checkout aspetta fino a 10 secondi la risposta al
            #    `checkout.session.completed` prima di mandare il cliente alla pagina di
            #    conferma: rispondere prima di confermare lo farebbe atterrare su una stanza non
            #    ancora sua. Le due pagine tirano in versi opposti; per il Checkout vale la
            #    seconda. Cosa rendeva «piu' sicuro» lo schema attuale (verdetto del 21/9) e' lo
            #    stesso che la casella chiedeva al passo separato: nessun esito perso. Qui lo
            #    danno il NON-2xx su cio' che non e' applicato (Stripe ritenta fino a tre giorni)
            #    e lo sweeper (casella 9) sugli eventi rimasti indietro. ⚠️ Limite dichiarato,
            #    dalla stessa pagina generica: l'elaborazione sincrona non regge un'ondata di
            #    consegne; oggi non c'e', e la casella non lo misura.
            "il gestore dei webhook di Stripe verifica la firma sul corpo grezzo, SALVA "
            "l'evento con il suo identificativo prima di fare qualunque cosa, e risponde 2xx "
            "solo quando l'evento e' salvato E applicato: altrimenti NON-2xx, cosi' Stripe "
            "ritenta e l'evento resta allo sweeper. La consegna avviene dentro la risposta, "
            "come nella guida di Stripe per il Checkout",
            "un evento Stripe consegnato due volte entro 72 ore viene elaborato UNA volta "
            "sola: la memoria della deduplicazione degli eventi (evt_) dura almeno 3 giorni, "
            "e due Event diversi per lo stesso fatto (stesso oggetto e stesso tipo) contano "
            "come uno",
            "un'elaborazione fallita di un evento Stripe NON sparisce: l'evento resta «non "
            "elaborato» nell'archivio, viene ritentato da noi e dopo un'ora di tentativi e' "
            "un'anomalia del Guardiano con email -- anche sul ramo dell'identita' (KYC), non "
            "solo su quello del pagamento",
            "lo stato di un pagamento si rilegge dall'API di Stripe con l'identificativo "
            "(payment_status della sessione di Checkout, o status del PaymentIntent), non dal "
            "contenuto dell'evento: l'ordine di arrivo degli eventi non conta, e se la "
            "rilettura fallisce non si conferma niente (Stripe ritenta)",
            "la riconciliazione col registro di Stripe gira OGNI notte e manda una mail anche "
            "quando e' tutto a posto (la mail che non arriva e' un allarme), con URGENTE "
            "nell'oggetto se c'e' un accredito mancante o un'operazione sconosciuta",
            #    ⚠️ Riscritta la sera del 5/9 dopo la lettura del motore fatta dalla chat A
            #    (casella12_A.txt): l'ospite paga il prezzo pulito e il rimborso e' prezzo x
            #    politica + tassa intera, SENZA trattenute (fase59:322-357, fase83:6860/7034,
            #    fase111:74-77); «la nostra commissione torna, quella del gestore no» e' vero
            #    solo nei conti della piattaforma e nel pro-quota dell'host (fase83:6955).
            #    Scrivere quella frase all'ospite avrebbe detto il falso in 8 lingue.
            "chi paga cosa in un rimborso e' SCRITTO dove si legge, in tutte le lingue, e "
            "coincide col motore: all'ospite che gli torna il prezzo secondo la politica e la "
            "tassa di soggiorno per intero, senza trattenute; all'host, nel contratto, che "
            "sulla parte trattenuta commissione e tariffa tecnica restano dovute pro quota e "
            "che il costo del gestore di pagamento non torna a nessuno",
            "nessun numero con la virgola tocca un prezzo o un importo: l'ispettore statico "
            "conta ZERO rilievi money-float su tutto il codice, non solo sul percorso del "
            "pagamento",
            # L'ottava e' entrata in master per prima (6/9, PR #157, casella scritta la sera stessa
            # con la PR #158): il suo attrezzo (`esame_produzione.py --casella ogni-ora`) la trova
            # per TESTO («OGNI ORA»), non per indice, cosi' il posto in coda non cambia il verdetto.
            "gli invarianti sui dati veri girano in produzione almeno OGNI ORA, non una volta "
            "al giorno, e l'ultimo giro si legge dal registro del server con la sua ora",
            # In coda (2026-09-10, METODO_v4 PARTE 20.2). La famiglia l'ha nominata un difetto
            # vero: l'8 settembre il pannello dell'host mostrava fra i guadagni un hold che
            # nessuno aveva pagato, mentre il mastro dei payout era GIUSTO. Nessuna delle due
            # parti era rotta: erano in disaccordo fra loro, e nessun collaudo confrontava le
            # due letture dello stesso fatto.
            "lo stesso fatto sui soldi -- una prenotazione, un rimborso, un bonifico -- letto "
            "dal pannello dell'host, da quello dell'admin e dal bunker da' lo STESSO numero al "
            "centesimo, riga per riga e non solo nei totali (due errori che si compensano danno "
            "un totale giusto), e le letture si enumerano dal codice, non a memoria",
            # ⛔ LE OTTO RIGHE QUI SOTTO SONO ENTRATE IL 2026-11-22. Il 15/11 il fondatore ha
            #    incollato la sua mappa delle tecniche di prova per i pagamenti («max
            #    ingegneriatest.txt») e ha deciso: «tutti questi test bisogna farli girare sul
            #    blocco soldi». Misurate quel giorno e rimisurate il 22/11 con git grep su
            #    test_*.py, collaudi/ e .github/workflows: CrossHair, Locust, Toxiproxy e
            #    confronto delle schermate 0 usi nel progetto; TLA+ solo fuori dal progetto
            #    (strumenti_verifica\tla); mypy su 3 file e `|| true` (non blocca niente); la
            #    macchina a stati di Hypothesis guida prenotazioni e annunci, non i soldi;
            #    nessun confronto col formato pubblicato da Stripe. Finche' stavano solo in
            #    memoria il blocco risultava «15 su 15» mentre il fondatore aspettava altro:
            #    qui il blocco dice il vero. Stanno IN CODA: gli attrezzi trovano le caselle
            #    gia' esistenti per INDICE. Ognuna nasce «mai misurata» e la scrive solo
            #    l'attrezzo che la misura; una tecnica solo installata NON la spunta.
            "mypy controlla i tipi dei moduli che muovono soldi (i cinque del percorso del "
            "denaro e i tre motori di commissione, cancellazione e paga in struttura) e BLOCCA "
            "l'unione in CI se trova anche un solo errore: niente `|| true`, niente report-only",
            "il modello TLA+ degli stati del denaro (hold, cattura, rimborso, bonifico, "
            "controversia) gira in CI col model checker TLC a ogni unione: le proprieta' vere "
            "passano, e le varianti col difetto messo apposta vengono trovate (il controllo e' "
            "visto fallire, non solo passare)",
            "con la rete verso Stripe rallentata, tagliata o interrotta a meta' risposta "
            "(Toxiproxy fra il server e lo Stripe di prova), nessuna prenotazione si conferma "
            "senza pagamento e nessun pagamento riuscito si perde: tornata la rete, i conti "
            "tornano al centesimo",
            "sotto carico (Locust: molti ospiti che pagano e molti webhook nello stesso "
            "momento, numero e durata dichiarati) nessun pagamento si duplica o si perde, "
            "nessuna risposta e' un errore 5xx non gestito, e i conti tornano al centesimo",
            "CrossHair cerca controesempi sulle funzioni che calcolano gli importi "
            "(commissione, tariffa tecnica, divisione fra ospiti, rimborso, bonifico) contro "
            "le loro condizioni scritte, e non ne trova nessuno entro il tempo dichiarato",
            "le pagine dove si leggono i soldi (pagamento dell'ospite, guadagni dell'host, "
            "conti dell'admin) si confrontano con una schermata di riferimento in un browser "
            "vero: una cifra, una valuta o un pulsante cambiati fanno fallire la prova",
            "una macchina a stati di Hypothesis guida i soldi con sequenze casuali -- "
            "pagamento, webhook doppi, fuori ordine o malformati, rimborso, bonifico, "
            "controversia -- e dopo OGNI passo gli invarianti dei soldi reggono",
            "i campi degli oggetti di Stripe che il nostro codice legge (sessione di Checkout, "
            "PaymentIntent, evento, rimborso, trasferimento, bonifico, contestazione) esistono "
            "nella descrizione ufficiale pubblicata da Stripe (OpenAPI, alla versione API che "
            "usiamo): un campo che leggiamo e Stripe non manda piu' fa fallire la prova",
            # ⛔ IN CODA (29/12/2026). PROPOSTA DI CLAUDE, non una richiesta del fondatore: puo' toglierla.
            # Letto nel codice: il giro orario butta via l'esito degli invarianti (`_invarianti_orari`
            # in fase83), scrive l'allarme e i bonifici vanno avanti. Non e' un tetto in euro, che il
            # fondatore ha respinto.
            "se i conti dei soldi non tornano, o non si riescono a leggere, nessun bonifico parte da "
            "solo: un conto storto di una prenotazione ferma quella, uno che non si sa di chi e' li "
            "ferma tutti; il fondatore e' avvisato subito, i soldi restano dove sono e ripartono, una "
            "volta sola, quando una persona ha guardato e lo dice dal pannello, mai da soli",
        ),
    },
    {
        "ordine": 2,
        "nome": "PRENOTAZIONI E INVENTARIO",
        "perche": "il sovra-affitto e' il difetto che uccide la fiducia in un colpo solo: "
                  "una persona arriva e il letto non c'e'",
        "moduli": (
            "fase34_prenotazioni", "fase36_booking_api", "fase58_channel_manager",
            "fase59_concierge", "fase62_predictive_noshow", "fase67_coda_intelligente",
            "fase71_commitment", "fase82_ical_sync", "fase111_cancellazione",
            "fase135_ical_bidirezionale", "fase152_notifiche_prenotazione", "fase187_fuso_orario",
            # 2026-09-05 («autorizzato»): l'orologio dell'iCal, la difesa dal ritardo dei
            # calendari esterni (casella 3). Entra qui, e l'impronta del blocco cambia: le
            # caselle gia' verdi si rimisurano coi loro attrezzi, non si riportano a mano.
            "fase203_ical_orologio",
        ),
        "attrezzi": ("z3", "gare", "mutazione", "orologio", "hypothesis", "e2e", "produzione"),
        "finito_quando": (
            "la macchina a stati copre cancellazioni, modifiche, no-show e sovra-affitto",
            "il blocco atomico regge sotto gara (misurato: 10 giri x 24 agenti, 1 conferma)",
            "iCal ha una difesa dal RITARDO 15 min-2 ore (oggi: zero, e' la finestra "
            "delle prenotazioni fantasma)",
            "zero punti di mutazione scoperti sul codice che la produzione ESEGUE",
            #    ⚠️ Casella nata la sera del 5/9 dal rilievo A5 della revisione indipendente
            #    (chat A) e dalla sua ricerca D25 (Vrbo/Airbnb Help, Smoobu «non sblocchiamo
            #    cio' che non abbiamo bloccato noi», Operto «Airbnb (Not available)» = blocco,
            #    OwnerRez «never-ending loop», RFC 5545). IN CODA (gli esami trovano la
            #    propria casella per INDICE; qui niente parola «mutazione»). Oggi fase82 e'
            #    solo additiva: una notte chiusa da un feed non si riapre mai, e l'eco del
            #    nostro calendario riesportato dall'OTA chiude le notti dei nostri cancellati.
            "il feed esterno vale nei due versi: una notte chiusa da un feed si riapre quando "
            "sparisce da QUEL feed (e da nessun altro), con lo stato di prima, e solo se l'host "
            "non l'ha toccata nel frattempo; i blocchi esterni sono oggetti con origine, non "
            "sovrascritture dell'inventario; l'eco del nostro calendario riesportato dall'OTA "
            "non chiude le nostre notti; un feed che passa da N eventi a zero non riapre "
            "niente e diventa un'anomalia",
        ),
    },
    {
        "ordine": 3,
        "nome": "IDENTITA', ACCESSI E SICUREZZA",
        "perche": "una porta senza serratura non e' un difetto di collaudo: e' una porta "
                  "aperta, e chiunque puo' entrare oggi",
        "moduli": (
            "fase64_smartpass", "fase73_firma_agile", "fase80_sentinel", "fase105_identity_gate",
            "fase127_checkin_digitale", "fase143_kyc_host", "fase179_rate_limit",
            "fase180_bunker", "fase192_admin_accounts",
        ),
        "attrezzi": ("permessi", "produzione", "mutazione", "stati_impossibili", "finti_verdi"),
        "finito_quando": (
            # ⛔ Diceva «(oggi due: `_split_crea`, `_split_paga`)»: era vero fino al 2026-08-20,
            #    poi le due rotte hanno preteso il voucher firmato (fase83 `_split_crea`/`_split_paga`),
            #    e la casella e' rimasta a nominare un buco chiuso (misurato dalla chat A il 6/9
            #    sera, riletto nel codice da B). Una riga d'arrivo non nomina l'esemplare: nomina
            #    la FAMIGLIA, e la misura un attrezzo che enumera le rotte DAL CODICE.
            "nessuna rotta pubblica SCRIVE senza identita': l'elenco delle rotte che scrivono "
            "viene letto dal codice, e ognuna senza credenziali risponde 401/403/422, mai 200",
            "la matrice dei permessi e' verde su ogni rotta riservata, provata SUL SITO VERO",
            "ogni sonda negativa interroga un indirizzo che risponde diverso da 404",
            # In coda (2026-09-10, METODO_v4 PARTE 20.1). Le tre caselle sopra misurano CHI puo'
            # aprire una porta; nessuna misura che, aperta la porta, il lavoro si porti a termine.
            # I due ruoli stanno qui perche' qui stanno i loro moduli (fase180_bunker,
            # fase192_admin_accounts), e il giro dell'host e dell'ospite ce l'ha gia' il Blocco 7.
            "l'admin e il super admin portano a termine il loro giro INTERO, non solo l'accesso: "
            "l'admin legge le prenotazioni, risolve una controversia, rimborsa il dovuto e "
            "rilegge i conti; il super admin crea un admin, cambia uno scaglione e rilegge gli "
            "invarianti. Ogni anello lascia una traccia, e il verde misura la DIFFERENZA fra "
            "prima e dopo, mai la presenza di una pagina che mostra sempre qualcosa",
            # In coda (2026-09-10 sera, parole del fondatore: «fare gli incroci dall'inizio alla
            # fine e non lasciare fuori niente»). ⛔ La riga d'arrivo NON e' «coprire le 21 voci
            # di oggi»: e' che a contarle sia la MACCHINA. Un elenco scritto a mano copre tutto
            # oggi e domani non sa del bottone numero 22 -- e non sbaglia: TACE. Per ogni voce
            # servono TRE colonne (il bottone · i soldi · l'archivio), e la catena va PERCORSA:
            # «un collaudo la nomina» non e' «qualcuno la segue fino in fondo».
            "ogni gesto del pannello admin -- rotte, bottoni e campi CONTATI dalla pagina a ogni "
            "giro, non da un elenco scritto a mano -- ha le sue tre colonne dichiarate (cosa deve "
            "succedere e dove finisce il dato · quali importi si muovono e cosa deve coincidere al "
            "centesimo · in quale archivio si scrive, se ci resta, se si cancella e per quale legge) "
            "e la catena PERCORSA anello per anello, dove ogni anello e' una differenza fra prima e "
            "dopo; una voce nuova senza catena e' rossa lo stesso giorno",
            # In coda (2026-11-24, trovata leggendo le proposte di Dependabot). In produzione girava
            # nginx 1.31.8 sei giorni dopo la 1.31.9, che ripara due falle «major» sulla nostra
            # strada (HTTP/2 e TLS 1.3): Dependabot aveva proposto solo l'impronta nuova della 1.31.8.
            # La guardia in test_deploy_casavip impedisce di TORNARE indietro; nessuna macchina si
            # accorge di un avviso NUOVO. Questa riga e' quella macchina.
            "ogni immagine presa da fuori che il server esegue (oggi nginx) non sta in nessuna "
            "fascia «Vulnerable» degli avvisi ufficiali del suo progetto, letti OGNI GIORNO da una "
            "macchina: un avviso nuovo e' rosso lo stesso giorno, non quando Dependabot propone",
            # ⛔ IN CODA (29/12/2026): voce 313, «prima dei primi 10 host». CodeQL e semgrep leggono solo Python.
            "il JavaScript delle pagine lo legge a ogni richiesta di unione almeno un analizzatore di "
            "sicurezza di primo rango, e ogni rilievo e' curato o spiegato: nessuno resta da leggere",
        ),
    },
    {
        "ordine": 4,
        "nome": "PREZZI, COMMISSIONI E TASSE",
        "perche": "e' la cifra che l'host legge e su cui decide se fidarsi: se il sito dice "
                  "un numero e il motore ne fa un altro, l'abbiamo perso",
        "moduli": (
            "fase43_commissione", "fase44_prezzo", "fase45_pricing", "fase66_tassa_soggiorno",
            "fase69_trasparenza", "fase98_policy_commissione", "fase106_dynamic_pricing",
            "fase119_calendario_prezzi", "fase125_confronto_guest", "fase147_tassa_comunale",
            "fase189_price_alerts", "fase190_rate_parity",
        ),
        "attrezzi": ("oracolo", "plausibilita", "hypothesis", "mutazione", "occhio", "conti"),
        "finito_quando": (
            "ogni cifra pubblica coincide col motore (lo misura gia' `audit_millimetrico.py`)",
            # ⛔ RISCRITTA IL 2026-09-29 (decisione del fondatore, «autorizzato fai la cosa giusta»).
            #    Diceva «l'ordine degli sconti non cambia il totale»: FALSO sul motore vero per un
            #    centesimo (due divisioni intere), misurato da `esame_prezzi.py` il 2026-09-07. Si
            #    riscrive la frase, non il motore: il limite di 1 centesimo e' dimostrato, e la
            #    frase nuova dice anche COSA e' la «parte fissa» che raddoppia (il listino; la quota
            #    fissa della carta resta una sola) e le relazioni aggiunte sulla specifica di GML.
            "le relazioni metamorfiche reggono: raddoppiare le notti raddoppia il listino e la quota "
            "fissa della carta resta una sola, gli sconti seguono l'ordine dichiarato e l'inverso "
            "sposta al massimo un centesimo, la commissione tocca solo l'host, il credito viene per "
            "ultimo e non lo paga l'host, la tassa cresce esatta con paganti e notti e un esente in "
            "piu' non la cambia",
            # ⛔ RISCRITTA IL 23/12/2026 (fondatore: «autorizzato, togli le due frasi e riscrivi la
            #    casella»). Diceva «da noi costa SEMPRE meno che sulle OTA, e l'host non puo' mentire
            #    sul prezzo»: a parita' di prezzo dell'host costa UGUALE, e obbligarlo per contratto
            #    e' vietato (L. 124/2017 art. 1 c. 166, Reg. UE 2022/720 art. 5). Quello che si puo'
            #    fare e' non promettere numeri inventati e accorgersi di chi da noi mette di piu'.
            "il sito non mostra mai un risparmio sulle OTA che non venga da un prezzo visto davvero; "
            "chi paga online paga il prezzo dell'host e la tassa di soggiorno, niente altro; e nel "
            "pannello admin il controllo a campione sceglie annunci e date, confronta il nostro prezzo "
            "con quello che una persona ha visto sulle OTA, avvisa se da noi costa di piu' e non da' "
            "mai per a posto un annuncio non controllato",
            # ⛔ IN CODA (6/12/2026, chat e4ebed04): i costi fissi mensili di Stripe per host pagato
            # (Connect, Radar, versamento) visti sui movimenti veri del conto LIVE il 6/12 e assenti
            # dal conto dei costi. La scrive `collaudi/conti_stripe.py --scrivi`.
            "i costi fissi che Stripe prende ogni mese per ogni host pagato (conto attivo di "
            "Connect, Radar, versamento in banca) stanno nel conto dei costi, che rifa' al "
            "centesimo un mese vero letto da Stripe e dice, per ogni eta' dell'host, quante "
            "prenotazioni al mese servono perche' l'host non ci costi piu' di quanto rende",
            # ⛔ IN CODA (29/12/2026): decise dal fondatore a Natale (voci 315, 317, 319, 322), «prima dei
            # primi host», e nessuna casella le contava. La prima la misura `collaudi/esame_zero_venti.py`;
            # per la seconda il codice sblocca ancora i 40 euro dopo tre prenotazioni e regala il
            # Credito Viaggio.
            "lo 0% per 90 giorni ce l'hanno solo i primi venti host della regione aperta, contati da "
            "quando pubblicano una casa; tutti gli altri pagano il 3% per 90 giorni, poi vale per tutti "
            "la rampa di oggi; la regione dopo la apre il fondatore dal pannello, e ogni pagina, email "
            "e contratto dice questa regola con la tariffa tecnica accanto (voci 315 e 322)",
            "i regali sono quelli decisi e ci restiamo dentro coi conti: i 40 euro a chi invita "
            "arrivano dopo 40 giorni di soggiorno veri del nuovo host, i 10 euro al nuovo host si usano "
            "dal quarto mese, e il Credito Viaggio dopo una penale e' spento, senza una pagina o "
            "un'email che lo prometta ancora (voci 317 e 319)",
        ),
    },
    {
        "ordine": 5,
        "nome": "LEGALE E CONFORMITA'",
        "perche": "qui un difetto non si vede per mesi e poi arriva come una multa o una "
                  "causa: nessun test lo scopre, solo il confronto col testo di legge",
        "moduli": (
            "fase79_dichiarazione", "fase100_dac7", "fase103_reverse_charge",
            "fase145_contratto_pdf", "fase151_alloggiati_web", "fase154_giurisdizioni_marketing",
            "fase156_erasure", "fase163_accettazioni", "fase184_marca_temporale",
            "fase185_testi_legali", "fase205_segnalazioni",
        ),
        "attrezzi": ("occhio", "produzione", "finti_verdi", "e2e"),
        "finito_quando": (
            "le 3 spunte obbligatorie sono bloccate lato browser E rifiutate 422 lato server",
            "termini e privacy sono leggibili in tutte le lingue dichiarate",
            "un avvocato vero ha validato i testi (⛔ non lo puo' dire una macchina)",
            # ⛔ IN CODA, mai in mezzo: gli attrezzi trovano la propria casella per indice.
            # La scrive `collaudi/esame_oblio.py --scrivi`, che percorre il giro intero dalle
            # ROTTE e lo misura in DUE TEMPI (prima il dato c'e', dopo non c'e'): mai una
            # spunta a mano. Nata il 2026-09-12 dalla regola del fondatore «ogni lavoro deve
            # avere casella fatto, se no torniamo indietro a fare lavoro fatto».
            "il giro del CANCELLAMI e' percorso intero: ogni archivio che conteneva il dato "
            "e' pulito oppure DICHIARATO trattenuto per legge col suo perche', e il dato non "
            "si rilegge dai byte di quelli da pulire",
            # ⛔ IN CODA anche queste tre (6/11/2026, sessione f60770c9). Le ultime due le aveva
            # decise il fondatore il 22/10 (sull'invio dei dati: «segnala anche questo come
            # casella») ma erano rimaste solo in RIPRENDI (voci 108 e 129) e in una memoria di
            # sessione: questo piano non le contava, e il conto diceva «quasi finito». La prima
            # l'ha trovata il ricontrollo del 6/11 cercando cosa hanno i grandi e noi no: nel
            # prodotto la parola «fattura elettronica» non c'era (0 righe), e la ricevuta dice
            # «non costituisce fattura fiscale», mentre la tariffa tecnica si incassa dal primo giorno.
            "ogni commissione e ogni tariffa tecnica incassata da un host ha il suo documento "
            "fiscale -- di regola la fattura elettronica passata dallo SdI, che la legge chiede "
            "anche al regime forfettario -- e il modo di farlo, a mano dal portale gratuito "
            "dell'Agenzia delle Entrate o in automatico, l'ha deciso il commercialista (⛔ finche' "
            "un attrezzo non le conta, non lo puo' dire una macchina)",
            "l'invio dei dati delle notti che il Regolamento UE 2024/1028 chiede alle piattaforme "
            "(il CIN e' gia' obbligatorio e provato) e' DECISO sulla fonte ufficiale -- a quale "
            "sportello, ogni quanto, se vale per una piattaforma piccola come la nostra -- e, se "
            "e' dovuto, parte da solo e si rilegge cosa e' partito",
            "chiunque -- ospite, host, autorita' -- trova come contattarci e riceve una risposta: "
            "una pagina contatti col punto di contatto unico (DSA, artt. 11-12) e i dati del "
            "gestore (D.Lgs. 70/2003, art. 7), un modo per segnalare un contenuto illegale (DSA, "
            "art. 16), e un ospite in difficolta' all'arrivo sa a chi scrivere a ogni ora: prima "
            "un agente stretto sul suo compito, poi Claude, il fondatore solo nei casi estremi",
            # ⛔ IN CODA (19/11, sessione 8edc0c48). Il fondatore ha pubblicato tre annunci di
            # prova con un CIN INVENTATO e sono andati online: il motore guarda solo che il CIN
            # ci sia. Il Reg. UE 2024/1028 art. 7.1.c chiede alla piattaforma «ragionevoli
            # sforzi» per verificare a campione la validita' dei numeri, con lo sportello unico
            # dello Stato (art. 10.2.b), e art. 7.2 di avvisare autorita' e host. Per le
            # piattaforme private non si e' trovato un accesso pubblico alla BDSR (solo la
            # ricerca a mano per i cittadini, con anti-robot). Il fondatore: niente
            # registrazioni finche' il software non funziona -- la richiesta al Ministero e' DOPO.
            "un CIN inventato non va online: il pannello e il server accettano solo un codice con "
            "la forma del CIN, e la validita' si verifica a campione sullo sportello ufficiale "
            "dello Stato (Reg. UE 2024/1028 art. 7) con l'esito comunicato a host e autorita' -- "
            "l'accesso per la piattaforma chiesto al Ministero quando il software funziona",
            # ⛔ IN CODA (29/12/2026): costruita e SPENTA, e nessuna casella lo diceva. Sul sito vero la
            # accende solo il fondatore, col commercialista. Prima si chiudono le voci 425 e 430.
            "la ritenuta del 21% sugli affitti brevi e' pronta e provata sulla copia -- a chi si "
            "applica, quanto si trattiene, quando si versa, la certificazione all'host -- e il "
            "commercialista ha detto se va accesa e da quando (⛔ non lo puo' dire una macchina)",
        ),
    },
    {
        "ordine": 6,
        "nome": "ESPERIENZA DELL'OSPITE",
        "perche": "e' l'unica parte che il cliente vede: due dei difetti piu' cari li ha "
                  "trovati il fondatore GUARDANDO il sito, non un test",
        "moduli": (
            "fase26_ricerca", "fase57_vetrina", "fase61_localizzazione", "fase63_recensioni",
            "fase74_sensory_engine", "fase107_traduzione_annunci", "fase113_messaggistica",
            "fase117_wishlist", "fase121_geo_ricerca", "fase123_web_push",
            "fase129_traduzione_recensioni", "fase137_fedelta_guest", "fase139_chatbot_guest",
            "fase166_geocoder", "fase175_poi_osm",
        ),
        "attrezzi": ("occhio", "plausibilita", "e2e", "produzione"),
        "finito_quando": (
            # ⛔ Diceva «(restano ~1034 parole non tradotte)»: numero vecchio, mai rimisurato.
            #    Il 6/9 sera `collaudi/occhio_del_fondatore.py` ne conta 10, di cui 5 sui
            #    «gusci» che il server riempie in 8 lingue: le parole ferme vere sono 5 in 3
            #    pagine (chat C). Una riga d'arrivo non porta un numero: porta il criterio.
            "nessun testo resta congelato in italiano dove la pagina dichiara 8 lingue: "
            "l'occhio del fondatore conta ZERO parole ferme sulle pagine che non sono gusci "
            "riempiti dal server",
            "ogni numero mostrato ha senso nel mondo vero (modo di rompersi 10)",
            # ⛔ IN CODA (6/11/2026): decisa dal fondatore il 22/10 (voce 130 di RIPRENDI), mai
            # entrata in questo piano. La RISPOSTA dell'host alle recensioni e' una funzione nuova:
            # resta dopo il lancio, e per questo qui non c'e'.
            "una recensione la scrive solo chi ha soggiornato davvero -- una prenotazione pagata e "
            "conclusa -- e arriva fino alla pagina dell'annuncio, che dice come lo verifichiamo",
            # ⛔ IN CODA (29/12/2026): voce 306. Il fondatore, 23/12: «e' una prova se qualcosa va
            # storto e noi ci tuteliamo». La misura `esame_chat.py`.
            "ogni messaggio fra ospite e host mostra il giorno e l'ora in cui e' stato scritto, uguali "
            "nelle tre pagine (ospite, host, admin), e nessuna conversazione vecchia sparisce "
            "dall'elenco senza che la pagina lo dica",
        ),
    },
    {
        "ordine": 7,
        "nome": "HOST: PANNELLO E OPERATIVITA'",
        "perche": "senza host non c'e' prodotto: il primo host vero e' il prossimo passo "
                  "di business, e non deve trovare un pannello che lo confonde",
        "moduli": (
            "fase70_turnover", "fase72_digital_twin", "fase75_guardian_engine",
            "fase78_sleep_guarantee", "fase88_registro_host", "fase109_referral_host",
            "fase115_dashboard_metriche", "fase141_onboarding_wizard",
        ),
        "attrezzi": ("occhio", "e2e", "produzione", "finti_verdi"),
        "finito_quando": (
            "un host si iscrive, carica un annuncio e incassa SENZA che nessuno lo aiuti",
            "il pannello dice sempre la verita' sui suoi soldi (nessun saldo stimato)",
            # ⛔ IN CODA (29/12/2026). Il fondatore: «cerano altre caselle da cotruire era raggionamento
            # di cosa manca e ci siamo dimenticati». Erano voci di RIPRENDI (34, 303-307, 309, 321) e
            # questo piano non le contava. Si fanno prima dei primi dieci host.
            "i pannelli dell'host e dell'admin li capisce anche un bambino di dieci anni: davanti solo "
            "quello che c'e' da fare oggi, i soggiorni finiti in archivio, una ricerca sola, ogni "
            "avviso accanto al pulsante premuto; visto usare a una persona che non conosce il sito "
            "(⛔ non lo puo' dire una macchina)",
            "l'host legge ogni bonifico col suo dettaglio: quale prenotazione, quanto, quando e' "
            "partito, a che punto e', e gli stessi numeri li dice Stripe",
            "un host puo' cancellare la propria iscrizione da solo, e staccare il conto Stripe, dal suo "
            "pannello: non con soldi o soggiorni aperti, e chi torna viene riconosciuto anche con "
            "contatti e casa nuovi, col codice fiscale (voce 441)",
            "Telegram e' provato dal vero: l'host lo collega, il pannello dice se e' collegato, "
            "approva e rifiuta una richiesta dal telefono e il calendario si aggiorna da solo "
            "(⛔ non lo puo' dire una macchina)",
        ),
    },
    {
        "ordine": 8,
        "nome": "INFRASTRUTTURA E COMUNICAZIONI",
        "perche": "e' il pavimento: se cede, tutto il resto e' irraggiungibile e nessuno "
                  "dei blocchi sopra conta piu' niente",
        "moduli": (
            "fase13_protocollo_finale", "fase16_outbox", "fase23_datastore", "fase28_gateway",
            "fase29_backpressure", "fase37_notifiche", "fase38_backup", "fase39_whatsapp",
            "fase42_observability", "fase60_mcp_server", "fase81_bootstrap_casavip",
            "fase83_server", "fase86_email", "fase178_watchdog",
        ),
        "attrezzi": ("produzione", "gare", "finti_verdi", "stati_impossibili", "e2e"),
        "finito_quando": (
            "il salvataggio e' stato RIPRISTINATO e letto, non solo prodotto",
            "il deploy passa sempre dal protocollo D17, mai a mano",
            "una sentinella ESTERNA (non nostra) si accorge se il sito muore",
        ),
    },
    {
        "ordine": 9,
        "nome": "CRESCITA E MARKETING",
        "perche": "vale solo dopo che la macchina regge: portare gente su un prodotto "
                  "rotto moltiplica il danno invece del guadagno",
        "moduli": (
            "fase24_channels", "fase48_advertising", "fase68_niche_profiler", "fase76_viral_loop",
            "fase77_portability", "fase89_jurisdiction_outreach", "fase90_marketing",
            "fase91_canali_social", "fase92_canale_x", "fase93_canale_tiktok",
            "fase94_scheduler_campagna", "fase95_outreach_email", "fase96_fonte_osm",
            "fase97_inbound_seo", "fase158_domanda", "fase161_domanda_allarme",
            "fase169_indexnow", "fase171_cervello_seo", "fase173_motore_seo",
            "fase193_canale_mastodon", "fase194_canale_bluesky", "fase195_canale_reddit",
            "fase196_video_ai", "fase197_canale_nostr", "fase198_blog",
            "fase200_campagna_persuasiva", "fase201_partner",
        ),
        "attrezzi": ("occhio", "finti_verdi", "produzione"),
        "finito_quando": (
            "nessun canale pubblica senza che una persona possa fermarlo",
            "si pubblica SOLO dove e' lecito (le giurisdizioni le decide fase154)",
        ),
    },
    {
        "ordine": 10,
        "nome": "CORE LEGACY / MANGO",
        "perche": "e' il passato del progetto: qui la domanda giusta non e' «come lo "
                  "collaudo?» ma «perche' esiste ancora?» (DO-178C, terza uscita: il "
                  "codice estraneo si TOGLIE, la sua presenza e' un errore)",
        "moduli": (
            "fase25_brain", "fase27_proposte", "fase30_llm", "fase31_conversazione",
            "fase32_governatore", "fase33_persistenza", "fase40_agente_booking",
            "fase41_admin_panel", "fase46_esploratore", "fase47_venditore", "fase49_ponte_booking",
            "fase50_orchestratore", "fase51_scheduler", "fase52_persistenza_metriche",
            "fase53_healthguard", "fase54_loop", "fase55_bootstrap", "fase56_gateway_tavoli",
            "fase164_pool_ai", "fase165_adattatori_esterni",
        ),
        "attrezzi": ("finti_verdi",),
        "finito_quando": (
            "ogni modulo qui dentro ha UNA delle tre uscite: serve e si collauda · "
            "e' spento e si dice come si accende · e' estraneo e SI TOGLIE",
            "⛔ non si cancella niente prima di aver dimostrato che nulla di vivo lo usa",
        ),
    },
)


# ==============================================================================
# LE MISURE — da qui in giu' non ci sono opinioni, solo conteggi
# ==============================================================================
def moduli_sul_disco(radice=None):
    """I `fase*.py` che ESISTONO davvero. La verita' la dice il disco, non l'elenco."""
    base = radice or RADICE
    try:
        nomi = os.listdir(base)
    except OSError:
        return set()
    return set(
        n[:-3] for n in nomi
        if n.startswith("fase") and n.endswith(".py") and os.path.isfile(os.path.join(base, n))
    )


def moduli_nel_piano():
    """I moduli dichiarati nei blocchi, e quante volte ognuno compare (per G3)."""
    quante = {}
    for b in BLOCCHI:
        for m in b["moduli"]:
            quante[m] = quante.get(m, 0) + 1
    return quante


def moduli_nominati_dai_test(radice=None):
    """Quali moduli compaiono per nome in almeno un `test_*.py`.

    ⚠️ LIMITE DICHIARATO (N1): conta che il NOME compaia, non che il test lo esegua.
    Un modulo puo' essere nominato e restare morto al 94% dentro -- misurato su `fase133`,
    dove la produzione ne raggiunge ~9 righe su 142. Chi legge questo numero deve saperlo,
    altrimenti si costruisce una classifica di rischio su una cifra gonfiata (successo).
    """
    base = radice or RADICE
    try:
        test = [n for n in os.listdir(base) if n.startswith("test_") and n.endswith(".py")]
    except OSError:
        return set()
    visti = set()
    trova = re.compile(r"\bfase\d+\w*")
    for nome in test:
        try:
            with io.open(os.path.join(base, nome), "r", encoding="utf-8", errors="replace") as f:
                for pezzo in trova.findall(f.read()):
                    visti.add(pezzo)
        except OSError:
            continue
    return visti


def attrezzi_mancanti():
    """Strumenti dichiarati obbligatori da un blocco che NON esistono sul disco (G4)."""
    mancano = []
    for chiave, (percorso, _scopo) in sorted(ATTREZZI.items()):
        if not os.path.isfile(os.path.join(RADICE, percorso.replace("/", os.sep))):
            mancano.append((chiave, percorso))
    return mancano


def attrezzi_ignoti():
    """Un blocco che chiede un attrezzo non in cassetta: sbaglio S2 (nomi inventati)."""
    ignoti = []
    for b in BLOCCHI:
        for a in b["attrezzi"]:
            if a not in ATTREZZI:
                ignoti.append((b["nome"], a))
    return ignoti


def stato_del_blocco(b, sul_disco, nominati):
    """Le misure di UN blocco. Nessun giudizio scritto a mano entra qui dentro."""
    moduli = list(b["moduli"])
    esistono = [m for m in moduli if m in sul_disco]
    fantasmi = [m for m in moduli if m not in sul_disco]
    coperti = [m for m in esistono if m in nominati]
    scoperti = [m for m in esistono if m not in nominati]
    return {
        "moduli": len(moduli),
        "fantasmi": fantasmi,
        "coperti": len(coperti),
        "scoperti": scoperti,
    }


def contraddizioni(sul_disco=None):
    """Tutto cio' che rende il piano incoerente con la macchina. Vuoto = coerente.

    ⛔ D18 punto 1 — PRIMA misura se stesso: se sul disco non si vede NESSUN modulo, la
    misura non e' «tutto a posto», e' NON VALIDA, e si dice. Confrontare due elenchi vuoti
    e scrivere «uguali» e' lo sbaglio S1, ed e' gia' successo qui dentro.

    `sul_disco` si puo' passare da fuori per UNA sola ragione: perche' le guardie possano
    iniettare il guasto e vedere questa funzione ROSSA **senza toccare il disco vero**
    (D19: una difesa dev'essere provabile senza aspettare il disastro che la giustifica).
    In esercizio non lo passa nessuno e la verita' la dice il disco.
    """
    if sul_disco is None:
        sul_disco = moduli_sul_disco()
    if not sul_disco:
        return ["MISURA NON VALIDA: non vedo nessun fase*.py in %s. Non giudico." % RADICE]

    problemi = []
    nel_piano = moduli_nel_piano()

    non_classificati = sorted(sul_disco - set(nel_piano))
    if non_classificati:
        problemi.append(
            "MODULI FUORI DA OGNI BLOCCO: %d -> %s"
            % (len(non_classificati), ", ".join(non_classificati)))

    fantasmi = sorted(set(nel_piano) - sul_disco)
    if fantasmi:
        problemi.append(
            "MODULI DICHIARATI CHE NON ESISTONO: %d -> %s"
            % (len(fantasmi), ", ".join(fantasmi)))

    doppi = sorted(m for m, q in nel_piano.items() if q > 1)
    if doppi:
        problemi.append("MODULI IN PIU' DI UN BLOCCO: %s" % ", ".join(doppi))

    for chiave, percorso in attrezzi_mancanti():
        problemi.append("ATTREZZO DICHIARATO E ASSENTE: %s -> %s" % (chiave, percorso))

    for nome, a in attrezzi_ignoti():
        problemi.append("IL BLOCCO «%s» CHIEDE UN ATTREZZO CHE NON ESISTE IN CASSETTA: %s"
                        % (nome, a))

    ordini = [b["ordine"] for b in BLOCCHI]
    if sorted(ordini) != list(range(1, len(BLOCCHI) + 1)):
        problemi.append("L'ORDINE DEI BLOCCHI NON E' 1..%d: %s" % (len(BLOCCHI), ordini))

    return problemi


# ==============================================================================
# LA STAMPA — il racconto lo scrive la macchina, non la chat
# ==============================================================================
def _scheda_stato(condizione, ordine):
    """Lo stato di UNA casella DI UN BLOCCO, chiesto alla scheda (`collaudi/scheda.py`).

    ⛔ Se la scheda non c'e' o non si carica, la casella resta VUOTA e lo dice: un piano che
    desse per buona una casella senza saper leggere la scheda sarebbe un verde per assenza,
    cioe' il peggiore di tutti (sbaglio S7).

    ⛔ `ordine` e' obbligatorio dal 2026-08-21: la stessa frase in due blocchi e' due
    domande diverse, e chiedere lo stato senza dire di quale blocco si parla faceva
    condividere la casella (misurato: «zero punti di mutazione scoperti sul codice che la
    produzione ESEGUE» era la STESSA casella per i soldi e per le prenotazioni).
    ⚠️ E l'`except` qui sotto lo avrebbe NASCOSTO: chiamando la vecchia firma non si
    sarebbe visto un errore, si sarebbero viste caselle vuote per sempre col motivo
    sbagliato. Un'eccezione inghiottita e' un difetto che non grida mai."""
    import importlib.util
    try:
        percorso = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scheda.py")
        spec = importlib.util.spec_from_file_location("_scheda_dal_piano", percorso)
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        return modulo.stato(condizione, ordine)
    except Exception as errore:
        return (False, "la scheda non si legge (%r): senza, nessuna casella vale" % (errore,))


def stampa(breve=False):
    sul_disco = moduli_sul_disco()
    nominati = moduli_nominati_dai_test()

    print("=" * 78)
    print("🧭 IL PIANO DELLA MACCHINA — %d blocchi, %d moduli sul disco"
          % (len(BLOCCHI), len(sul_disco)))
    print("=" * 78)
    print("  I blocchi si lavorano IN ORDINE. Non decide la grandezza: decide il danno")
    print("  che fa un guasto li' dentro. ⛔ Un blocco risulta FINITO solo quando UN")
    print("  ATTREZZO ha spuntato tutte le sue caselle. La scheda c'e' dal 2026-08-21 e un")
    print("  attrezzo la scrive (`mutazione_prodotto`), ma SCRITTA non vuol dire SPUNTATA:")
    print("  lo stato vero -> python collaudi/scheda.py --blocco 1")
    print("")
    print("💶 GIA' PROVATO CON SOLDI VERI (non si rifa' se il codice di quella strada non cambia):")
    for riga in PROVATO_SUL_VERO:
        print("  💶 %s" % riga)
    print("")

    for b in sorted(BLOCCHI, key=lambda x: x["ordine"]):
        s = stato_del_blocco(b, sul_disco, nominati)
        print("-" * 78)
        print(" %2d. %s" % (b["ordine"], b["nome"]))
        print("     perche': %s" % b["perche"])
        print("     moduli: %d   ·   nominati da un test: %d   ·   MAI NOMINATI: %d"
              % (s["moduli"], s["coperti"], len(s["scoperti"])))
        if s["scoperti"]:
            print("     ⛔ nessun test li nomina: %s" % ", ".join(sorted(s["scoperti"])))
        if s["fantasmi"]:
            print("     ⛔ DICHIARATI E INESISTENTI: %s" % ", ".join(sorted(s["fantasmi"])))
        if not breve:
            print("     attrezzi obbligatori:")
            for a in b["attrezzi"]:
                percorso, scopo = ATTREZZI[a]
                print("       · %-18s %s" % (a, scopo))
            print("     e' FINITO quando:")
            # ⛔ LA CASELLA NON E' PIU' UNA COSTANTE. Fino al 2026-08-21 qui c'era
            # `print("       ☐ %s" % c)`: un quadratino VUOTO scritto nel codice, e in tutto
            # il progetto non esisteva nessun `☑`. Cioe' nessun blocco poteva risultare
            # finito **per costruzione**, e il fondatore ha passato settimane a chiedere «il
            # Blocco 1 e' finito?» a una macchina incapace di rispondere.
            # Adesso la spunta la SCHEDA, e solo se: qualcuno l'ha misurata · su QUESTO
            # commit · avendo esaminato piu' di zero cose. Il perche' e' stampato accanto.
            for c in b["finito_quando"]:
                ok, motivo = _scheda_stato(c, b["ordine"])
                print("       %s %s" % ("☑" if ok else "☐", c))
                print("         (%s)" % motivo)
        print("")

    print("=" * 78)
    print("⚠️  COSA QUESTO CONTROLLO **NON** GUARDA (dichiarato apposta, D18 punto 3)")
    print("=" * 78)
    print("  · «nominato da un test» NON vuol dire eseguito: conta che il nome compaia.")
    print("    Un modulo puo' essere nominato e morto al 94% dentro (misurato su fase133).")
    print("  · non misura mutazione, copertura di riga, ne' gli esiti degli strumenti.")
    print("  · non giudica i 5 documenti: quello lo fa collaudi/audit_millimetrico.py")
    print("")

    problemi = contraddizioni()
    print("=" * 78)
    if problemi:
        print("⛔ IL PIANO E LA MACCHINA NON COINCIDONO — %d contraddizioni" % len(problemi))
        print("=" * 78)
        for p in problemi:
            print("  · %s" % p)
        print("")
        print("  Non e' burocrazia: un modulo fuori da ogni blocco e' un pezzo di macchina")
        print("  che nessuno ha deciso chi collauda. E' cosi' che nascono i «costruiti e")
        print("  dimenticati» -- qui ne sono gia' stati contati decine.")
        return 1
    print("✅ PIANO COERENTE: ogni modulo sul disco sta in esattamente un blocco,")
    print("   ogni modulo dichiarato esiste, ogni attrezzo obbligatorio e' al suo posto.")
    print("=" * 78)
    return 0


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    return stampa(breve="--breve" in argv)


if __name__ == "__main__":
    sys.exit(main())
