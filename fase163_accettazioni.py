"""
fase163 — CONTRATTO HOST + REGISTRO D'ACCETTAZIONE a prova di manomissione.

Perche' esiste (piu' avanti dei colossi):
  Il testo dei termini, da solo, in causa vale poco: serve la PROVA di CHI ha accettato
  QUALE versione ESATTA, QUANDO e DA DOVE. Questo modulo tiene un registro APPEND-ONLY,
  ogni riga firmata HMAC col segreto di sistema -> se qualcuno altera la riga nel DB, la
  firma non torna e noi lo dimostriamo. Cattura: versione, HASH del testo accettato (cosi'
  proviamo il contenuto esatto, non la loro parola), lingua mostrata, IP, dispositivo,
  e la SPECIFICA approvazione delle clausole vessatorie (art. 1341-1342 c.c.) che rende
  valide in Italia manleva, limitazione di responsabilita', foro e penali.

Onesta': il TESTO e' una bozza robusta ispirata ai leader di settore; prima del lancio con
denaro reale va fatto revisionare da un legale per le giurisdizioni target. La MACCHINA
(clickwrap versionato + prova firmata + doppia spunta vessatorie) e' cio' che rende
l'accettazione realmente opponibile, ed e' completa e testata.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import sqlite3
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Bump questa versione a OGNI modifica sostanziale del testo -> gli host dovranno ri-accettare.
CONTRATTO_HOST_VERSIONE = "2026-12-29"   # art. 6-BIS: lo zero dei primi mesi e' a posti contati (voce 322)

# ── TESTO DEL CONTRATTO (it = lingua che fa fede) ─────────────────────────────
_IT = """CONTRATTO HOST BOOKINVIP — Versione {VER}

PREMESSA — Ruolo di BookinVIP.
BookinVIP e' una piattaforma tecnologica di intermediazione che mette in contatto chi
offre un alloggio ("Host") con chi lo prenota ("Ospite"). BookinVIP NON e' proprietaria,
gestore, locatore ne' fornitrice degli alloggi, NON e' parte del contratto di ospitalita'
tra Host e Ospite e non presta servizi di alloggio. L'Host offre e gestisce il proprio
alloggio in piena autonomia e sotto la propria esclusiva responsabilita'. Per la riscossione dei
corrispettivi BookinVIP agisce come mandataria con rappresentanza dell'Host (art. 2).

ART. 1 — DEFINIZIONI.
"Piattaforma": il sito, le app e le API di BookinVIP. "Annuncio": la scheda dell'alloggio
pubblicata dall'Host. "Commissione": il corrispettivo dovuto a BookinVIP per il servizio
di intermediazione. "Payout": la somma spettante all'Host per un soggiorno, incassata da
BookinVIP in nome e per conto dell'Host.

ART. 2 — OGGETTO E MANDATO CON RAPPRESENTANZA.
Il presente contratto disciplina l'uso della Piattaforma da parte dell'Host per pubblicare
annunci e ricevere prenotazioni. L'Host conferisce a BookinVIP mandato con rappresentanza
(artt. 1703-1704 c.c.) di incassare in nome e per conto dell'Host i corrispettivi dei soggiorni
prenotati tramite la Piattaforma, comprese, ove previste, la tassa di soggiorno e le somme a
titolo di penale o rimborso secondo le politiche applicate. I pagamenti sono eseguiti tramite un
prestatore di servizi di pagamento autorizzato (il «Prestatore Autorizzato»), in nome e per conto
dell'Host. L'incasso in nome e per conto dell'Host non rende BookinVIP fornitrice degli alloggi
ne' parte del contratto di ospitalita'. L'accettazione e' condizione necessaria per usare la
Piattaforma come Host.

ART. 3 — REQUISITI E GARANZIE DELL'HOST (LEGALITA' NEL PROPRIO PAESE).
L'Host dichiara e garantisce, sotto la propria esclusiva responsabilita', che:
 (a) ha il pieno diritto e titolo di offrire in locazione/ospitalita' l'alloggio (proprieta'
     o autorizzazione scritta del proprietario, del condominio e di ogni avente diritto);
 (b) rispetta TUTTE le leggi e i regolamenti del proprio Paese e localita', incluse a titolo
     esemplificativo: licenze e autorizzazioni per l'affitto breve/turistico (es. in Italia il
     Codice Identificativo Nazionale-CIN e ove previsto la SCIA), la comunicazione degli
     alloggiati alle autorita' di pubblica sicurezza (es. Alloggiati Web), i regolamenti
     condominiali e la destinazione d'uso, le norme di sicurezza (rilevatori di fumo/gas,
     estintori, impianti a norma) e gli obblighi assicurativi di responsabilita' civile;
 (c) e' l'unico responsabile della veridicita' dell'Annuncio: foto reali e attuali del
     medesimo alloggio, servizi realmente presenti, capienza, posizione e prezzo corretti;
 (d) manterra' validi nel tempo i suddetti titoli, licenze e requisiti per tutta la durata.
L'Host esibira' a BookinVIP, su richiesta, la documentazione comprovante quanto sopra.

ART. 4 — FISCALITA'.
L'Host e' l'unico responsabile di tutti gli obblighi fiscali derivanti dalla propria attivita':
imposte sui redditi, IVA ove dovuta, eventuale cedolare secca, e in particolare la RACCOLTA e
il VERSAMENTO della tassa/imposta di soggiorno al Comune competente. RITENUTA SULLE LOCAZIONI
BREVI. Ove una legge imperativa lo imponga — in Italia, per gli alloggi di Host privati con
soggiorni fino a 30 (trenta) notti, ai sensi dell'art. 4, comma 5, D.L. 50/2017 — BookinVIP, in
qualita' di soggetto che incassa o interviene nel pagamento in nome e per conto dell'Host,
trattiene a titolo d'acconto il 21% (ventun per cento) del corrispettivo lordo incassato per
conto dell'Host, lo versa all'Erario nelle forme e nei tempi di legge e rilascia all'Host la
certificazione delle somme trattenute. La ritenuta non si applica dove l'Host fornisca la prova
d'esenzione prevista dalla legge (tra cui la partita IVA della societa' validata presso il
sistema comunitario); in mancanza, si applica. Restano fermi gli adempimenti di comunicazione
richiesti dalla legge (es. DAC7 UE), che BookinVIP adempira' richiedendo all'Host i dati
necessari; la mancata fornitura di tali dati e' a rischio dell'Host.

ART. 5 — OBBLIGHI OPERATIVI.
L'Host si impegna a: mantenere il calendario aggiornato ed evitare l'overbooking; onorare ogni
prenotazione confermata; applicare in modo leale la politica di cancellazione dichiarata;
comunicare con l'Ospite tramite la Piattaforma; consegnare l'alloggio conforme all'Annuncio.

ART. 6 — COMMISSIONI E PAGAMENTI.
All'Host e' dovuta la Commissione secondo il tariffario vigente pubblicato in Piattaforma.
BookinVIP applica il modello a costo zero per l'Ospite: la Commissione e' trattenuta dal Payout
dell'Host. Il Payout matura a soggiorno regolarmente avvenuto. BookinVIP ha diritto di
TRATTENERE, COMPENSARE o RECUPERARE dai Payout presenti o futuri dell'Host ogni importo a
qualunque titolo dovuto dall'Host (penali, rimborsi all'Ospite, storni/chargeback, costi,
sanzioni), anche senza preventivo consenso ulteriore.
Custodia e proprieta' delle somme. Le somme incassate in nome e per conto dell'Host restano di
proprieta' dell'Host e non costituiscono ricavi di BookinVIP. BookinVIP trattiene soltanto la
Commissione, la tariffa tecnica di cui all'art. 6-BIS (o, se l'Ospite paga di persona, gli importi
di cui all'art. 6-QUATER) e, quando una legge imperativa lo impone,
la ritenuta d'acconto da versare all'Erario di cui all'art. 4. Le somme restano custodite presso
il Prestatore Autorizzato fino al Payout, che matura a soggiorno regolarmente avvenuto, a
rimborso all'Ospite o alla divisione successiva alla controversia (artt. 6 e 6-TER).

ART. 6-BIS — TARIFFA TECNICA DI ELABORAZIONE DEI PAGAMENTI (SEMPRE DOVUTA).
Oltre alla Commissione, resta a carico esclusivo dell'Host una TARIFFA TECNICA pari al
5% (cinque per cento) dell'importo della transazione PIU' 0,25 EUR (venticinque centesimi)
per ogni transazione, a copertura dei costi di incasso e di pagamento (oneri del gateway
Stripe sull'addebito all'Ospite e sul bonifico all'Host), trattenuta automaticamente al
momento del pagamento. Per gli Annunci prezzati in valuta diversa dall'euro la tariffa e'
pari al 7% (sette per cento) piu' 0,25 EUR, poiche' il gateway applica un onere aggiuntivo di
conversione valutaria. Tale tariffa e' SEMPRE dovuta, per l'intero ciclo di vita dell'Host
sulla Piattaforma, e si applica anche nei periodi in cui la Commissione di piattaforma e'
pari allo 0%. Riepilogo del tariffario vigente:
 (a) prenotazioni provenienti dal marketplace BookinVIP, contando i giorni dalla pubblicazione
     del primo alloggio dell'Host: nei primi 90 (novanta) giorni Commissione 0% per i primi 20
     (venti) Host della regione aperta in quel momento da BookinVIP e 3% (tre per cento) per
     tutti gli altri Host; poi, per tutti, 8% fino a 1 (un) anno e 10% a regime oltre 1 (un)
     anno — in ogni caso OLTRE alla tariffa tecnica;
 (b) prenotazioni provenienti dal link diretto dell'Host: Commissione 5%, OLTRE alla tariffa
     tecnica.
Regione aperta e posti. La regione aperta e i posti rimasti sono indicati sul sito. Il posto e'
assegnato una sola volta, quando l'Host pubblica il primo alloggio, in base alla regione
risultante dal CIN di quell'alloggio, e resta suo anche se BookinVIP apre poi un'altra regione.
Chi si registra di nuovo dopo aver cancellato l'account, apre un altro account o pubblica come
primo alloggio uno gia' pubblicato da un altro account conserva i giorni gia' trascorsi e il
posto, o il fatto di non averlo; vale anche se il codice fiscale o la partita IVA vengono
comunicati dopo. Ogni posto e' di un solo account alla volta: se un altro account lo tiene
ancora, restano i giorni ma non il posto.
La tariffa tecnica e' destinata a coprire i costi del servizio di pagamento; a seconda del
circuito della carta utilizzata dall'Ospite e dell'importo della transazione, il costo
effettivamente sostenuto da BookinVIP puo' risultare inferiore o superiore alla tariffa.
L'Ospite non sostiene alcuna commissione (modello 0% Ospite).

ART. 6-TER — CANCELLAZIONE DELL'OSPITE: CHI PAGA COSA.
Se l'Ospite che ha pagato online cancella, gli si restituisce la parte del prezzo prevista dalla
politica di cancellazione dell'Annuncio e la tassa di soggiorno per intero, senza trattenute a suo
carico. All'Host spetta la parte del Payout proporzionale alla quota trattenuta: su quella quota la
Commissione e la tariffa tecnica restano dovute pro quota. Il costo applicato dal gestore di
pagamento sull'incasso non viene restituito dal gestore in caso di rimborso e non torna a
nessuna delle parti. Se l'Ospite paga di persona vale l'art. 6-QUATER.

ART. 6-QUATER — PAGA IN STRUTTURA (FACOLTATIVO).
L'Host sceglie, per ogni Annuncio, se accettare che l'Ospite paghi in struttura. In tal caso
l'Ospite versa online soltanto un anticipo e paga il saldo, tassa di soggiorno compresa,
direttamente all'Host all'arrivo; il prezzo per l'Ospite e' lo stesso del pagamento online.
L'anticipo e' parte del prezzo del soggiorno e BookinVIP lo trattiene per intero, a carico
dell'Host, a titolo di:
 (a) Commissione, secondo il tariffario dell'art. 6-BIS;
 (b) servizio «Paga in struttura», pari al 3% (tre per cento) del prezzo del soggiorno, tassa di
     soggiorno esclusa;
 (c) copertura del costo della carta sul solo anticipo, pari al maggiore fra il 5% dell'anticipo e
     il 3,25% dell'anticipo piu' 0,55 EUR (5,25% piu' 0,55 EUR per gli Annunci prezzati in valuta
     diversa dall'euro).
Su queste prenotazioni gli importi (b) e (c) sostituiscono la tariffa tecnica dell'art. 6-BIS.
Se l'Ospite cancella, l'anticipo non gli viene restituito e gli e' addebitata, sulla carta usata
per l'anticipo, la penale prevista dalla politica di cancellazione dell'Annuncio, mai superiore al
prezzo di una notte. La penale spetta all'Host, tolta la tariffa tecnica dell'art. 6-BIS, ed e'
pagata non prima di 7 (sette) giorni dall'addebito; nulla e' dovuto all'Host se l'addebito non
riesce o se la banca dell'Ospite lo storna. Se l'Ospite cancella entro 48 ore dalla prenotazione e
mancano almeno 3 giorni all'arrivo, qualunque sia la politica, l'anticipo gli e' restituito per
intero e non e' dovuta alcuna penale.
Il saldo e la tassa di soggiorno pagati di persona non sono incassati da BookinVIP: ricevuta,
versamento della tassa ed eventuali restituzioni all'Ospite sono a cura dell'Host.
Finche' BookinVIP non opera la ritenuta di cui all'art. 4, gli Annunci di un Host che non sia
un'impresa con partita IVA validata presso il sistema comunitario si prenotano soltanto con
pagamento in struttura: se tale Host non lo accetta, o chiede di approvare ogni prenotazione, i
suoi Annunci non sono prenotabili. Se la partita IVA cessa di essere valida dopo una prenotazione
pagata online, il relativo Payout e' sospeso finche' l'Host non ne fornisce una valida o BookinVIP
non opera la ritenuta.

ART. 7 — DIVIETO DI DISINTERMEDIAZIONE (ANTI-CIRCONVENZIONE).
E' vietato all'Host dirottare fuori dalla Piattaforma prenotazioni originate su di essa, o
sollecitare l'Ospite a prenotare altrove, o scambiare contatti/pagamenti allo scopo di evitare
la Commissione. La violazione comporta una penale pari alla Commissione elusa maggiorata del
50%, oltre alla sospensione o risoluzione, fatto salvo il maggior danno.

ART. 8 — ANTIFRODE E PENALI ("CHI SBAGLIA PAGA").
Costituiscono grave inadempimento, sanzionabili con penali, storno del Payout, sospensione o
risoluzione e RIVALSA per i costi e i danni: annunci o foto non veritieri, alloggi inesistenti
o difformi, doppie prenotazioni o no-show imputabili all'Host, recensioni o identita' false,
qualsiasi condotta ingannevole verso l'Ospite o BookinVIP. L'Host risponde inoltre dei
chargeback e delle contestazioni di pagamento causati da una propria inadempienza.

ART. 9 — MANLEVA E INDENNIZZO.
L'Host TIENE INDENNE e MANLEVA BookinVIP, i suoi amministratori e collaboratori, da qualsiasi
pretesa, azione, danno, perdita, sanzione, tributo, costo e spesa (incluse spese legali)
derivanti da o connessi a: (i) violazione da parte dell'Host di legge, regolamento o del presente
contratto; (ii) l'alloggio e il soggiorno, inclusi danni o lesioni a Ospiti o terzi; (iii) pretese
di autorita' fiscali, comunali o amministrative relative all'Host; (iv) violazione di diritti di
terzi. Chi sbaglia paga: le conseguenze economiche delle violazioni dell'Host restano a suo carico.

ART. 10 — LIMITAZIONE DI RESPONSABILITA' DI BOOKINVIP.
BookinVIP fornisce un servizio di sola intermediazione e non garantisce l'idoneita', la
sicurezza o la legalita' degli alloggi ne' la condotta di Host e Ospiti. Nei limiti massimi
consentiti dalla legge, la responsabilita' complessiva di BookinVIP verso l'Host per qualsiasi
titolo e' limitata all'importo delle Commissioni effettivamente trattenute da BookinVIP per la
prenotazione da cui deriva la pretesa; e' esclusa ogni responsabilita' per danni indiretti,
consequenziali o da lucro cessante. Nulla esclude responsabilita' non escludibili per legge.

ART. 11 — SOSPENSIONE E RISOLUZIONE.
BookinVIP puo' sospendere o rimuovere un Annuncio e sospendere o risolvere l'account dell'Host
in caso di violazione del presente contratto o di rischio per Ospiti, terzi o per la Piattaforma,
con preavviso proporzionato o, in caso di frode o rischio grave e imminente, con effetto immediato.
Restano dovute all'Host le somme maturate e non contestate, al netto di quanto BookinVIP ha diritto
di trattenere ai sensi dell'art. 6 e 8.

ART. 12 — DATI PERSONALI E PROVA D'ACCETTAZIONE.
L'Host acconsente a che BookinVIP registri e CONSERVI la prova della presente accettazione
(versione del documento, impronta informatica-hash del testo, data e ora, indirizzo IP,
dispositivo e specifica approvazione delle clausole vessatorie) per finalita' di prova, per la
durata dei termini di prescrizione applicabili. I dati sono trattati secondo l'informativa privacy.

ART. 13 — MODIFICHE.
BookinVIP puo' aggiornare il presente contratto dandone avviso. La pubblicazione di una nuova
versione richiede una nuova accettazione per continuare a operare come Host; l'uso della
Piattaforma dopo l'avviso, ove consentito dalla legge, vale come accettazione della nuova versione.

ART. 14 — LEGGE APPLICABILE E FORO.
Il presente contratto e' regolato dalla legge italiana. Per le controversie e' competente in via
esclusiva il foro della sede di BookinVIP, salve le tutele inderogabili spettanti all'Host ove
qualificabile come consumatore o in base a norme imperative del suo Paese di residenza.

ART. 15 — CLAUSOLE VESSATORIE (approvazione specifica ex artt. 1341-1342 c.c.).
Con la spunta specifica di approvazione, l'Host dichiara di aver letto e di APPROVARE
espressamente le seguenti clausole: Art. 6 (trattenuta e compensazione sui Payout),
Art. 7 (penale per disintermediazione), Art. 8 (penali, storno e rivalsa), Art. 9 (manleva e
indennizzo), Art. 10 (limitazione di responsabilita' di BookinVIP), Art. 11 (sospensione e
risoluzione), Art. 13 (modifiche unilaterali con nuova accettazione), Art. 14 (foro competente).

ART. 16 — LINGUA.
Il presente Contratto e' fornito in piu' lingue per comodita' dell'Host. In caso di divergenza
fra le versioni FA FEDE la versione ITALIANA, che e' il testo su cui e' calcolata l'impronta del
documento sottoscritto.

Accettando, l'Host dichiara di aver letto e compreso l'intero contratto e di accettarlo.
"""

_EN = """BOOKINVIP HOST AGREEMENT — Version {VER}

PREAMBLE — Role of BookinVIP.
BookinVIP is a technology intermediation platform connecting those who offer accommodation
("Host") with those who book it ("Guest"). BookinVIP is NOT the owner, manager, landlord or
provider of the accommodations, is NOT a party to the hospitality contract between Host and
Guest, and does not provide accommodation services. The Host offers and manages the
accommodation independently and under its sole responsibility. For the collection of the amounts
BookinVIP acts as the Host's representative mandate holder (Art. 2).

ART. 1 — DEFINITIONS. "Platform": BookinVIP's site, apps and APIs. "Listing": the Host's
published accommodation. "Commission": the fee due to BookinVIP for intermediation.
"Payout": the amount due to the Host for a stay, collected by BookinVIP in the name and on
behalf of the Host.

ART. 2 — SUBJECT AND REPRESENTATIVE COLLECTION MANDATE.
This agreement governs the Host's use of the Platform to publish listings and receive bookings.
The Host grants BookinVIP a mandate with power of representation (Italian Civil Code arts.
1703-1704) to collect in the name and on behalf of the Host the amounts due for stays booked
through the Platform, including, where applicable, the tourist tax and any amounts due as
penalties or refunds under the applicable policies. Payments are processed by an authorised
payment service provider (the «Authorised Provider»), in the name and on behalf of the Host.
Collecting in the Host's name and on its behalf does not make BookinVIP an accommodation provider
or a party to the hospitality contract. Acceptance is required to use the Platform as a Host.

ART. 3 — HOST REQUIREMENTS AND WARRANTIES (LEGAL COMPLIANCE IN ITS COUNTRY).
The Host represents and warrants, under its sole responsibility, that: (a) it has full right and
title to offer the accommodation (ownership or written authorization of owner/condominium/rights
holders); (b) it complies with ALL laws and regulations of its country and locality, including
by way of example: short-term/tourist rental licenses and permits (e.g. in Italy the National
Identification Code-CIN and, where required, the SCIA), guest reporting to public-security
authorities, condominium rules and permitted use, safety rules (smoke/gas detectors, fire
extinguishers, compliant systems) and civil-liability insurance obligations; (c) it is solely
responsible for the truthfulness of the Listing: real and current photos of the same
accommodation, actually available amenities, correct capacity, location and price; (d) it will
keep such titles, licenses and requirements valid throughout. The Host shall provide supporting
documentation upon request.

ART. 4 — TAXES.
The Host is solely responsible for all tax obligations arising from its activity: income taxes,
VAT where due, and in particular the COLLECTION and PAYMENT of the tourist tax to the competent
municipality. SHORT-TERM RENTAL WITHHOLDING. Where mandatory law so provides — in Italy, for
accommodations of private Hosts with stays of up to 30 (thirty) nights, under Art. 4(5)
Legislative Decree 50/2017 — BookinVIP, as the party collecting or intervening in the payment in
the name and on behalf of the Host, withholds on account 21% (twenty-one per cent) of the gross
consideration collected on the Host's behalf, pays it to the tax authorities as prescribed by
law, and issues the Host a certificate of the amounts withheld. The withholding does not apply
where the Host provides the exemption proof required by law (including a company VAT number
validated through the EU system); failing that, it applies. Reporting duties required by law
(e.g. EU DAC7) are unaffected: BookinVIP will fulfil them by requesting the necessary data from
the Host, whose failure to provide them is at the Host's risk.

ART. 5 — OPERATIONAL OBLIGATIONS. The Host shall: keep the calendar up to date and avoid
overbooking; honour every confirmed booking; fairly apply the declared cancellation policy;
communicate with the Guest via the Platform; deliver the accommodation as described.

ART. 6 — COMMISSIONS AND PAYMENTS. The Commission is due per the published fee schedule.
BookinVIP applies a zero-cost model for the Guest: the Commission is withheld from the Host's
Payout. Payout accrues once the stay has duly taken place. BookinVIP may WITHHOLD, SET OFF or
RECOVER from present or future Payouts any amount owed by the Host on any basis (penalties,
Guest refunds, chargebacks, costs, sanctions). Custody and ownership of funds. Amounts collected
in the name and on behalf of the Host remain the Host's property and do not constitute revenue
of BookinVIP. BookinVIP withholds only the Commission, the technical fee under Art. 6-BIS (or, if
the Guest pays in person, the amounts under Art. 6-QUATER) and, where mandatory law so requires,
the withholding tax payable to the tax authorities under Art. 4.
The funds are held with the Authorised Provider until the Payout, which accrues once the stay has
duly taken place, upon a Guest refund or upon the division following a dispute (Arts. 6 and 6-TER).

ART. 6-BIS — PAYMENT PROCESSING TECHNICAL FEE (ALWAYS DUE). In addition to the Commission, a
TECHNICAL FEE of 5% (five per cent) of the transaction amount PLUS EUR 0.25 (twenty-five cents)
per transaction remains solely payable by the Host, covering collection and payout costs
(Stripe gateway charges on the Guest payment and on the transfer to the Host), withheld
automatically at the time of payment. For Listings priced in a currency other than the euro
the fee is 7% (seven per cent) plus EUR 0.25, as the gateway applies an additional currency
conversion charge. This fee is ALWAYS due, for the Host's entire lifecycle on the Platform, and
applies also during periods in which the platform Commission is 0%. Current fee schedule:
 (a) bookings from the BookinVIP marketplace, counting the days from the publication of the
     Host's first listing: for the first 90 (ninety) days, Commission 0% for the first 20 (twenty)
     Hosts of the region opened by BookinVIP at that time and 3% (three per cent) for all other
     Hosts; then, for everyone, 8% up to 1 (one) year and 10% thereafter — in each case IN
     ADDITION TO the technical fee;
 (b) bookings from the Host's direct link: Commission 5%, IN ADDITION TO the technical fee.
Open region and places. The open region and the places left are shown on the site. The place is
assigned once only, when the Host publishes the first listing, according to the region resulting
from that listing's CIN, and is kept even if BookinVIP later opens another region. A Host who
registers again after deleting the account, opens another account, or publishes as first listing
one already published by another account keeps the days already elapsed and the place, or the fact
of not having one; this also applies if the tax code or VAT number is provided later. Each place
belongs to one account at a time: if another account still holds it, the days remain but not the
place.
The technical fee is intended to cover payment-service costs; depending on the card scheme used
by the Guest and on the transaction amount, the cost actually borne by BookinVIP may be lower
or higher than the fee. The Guest bears no commission (0% Guest model).

ART. 6-TER — GUEST CANCELLATION: WHO PAYS WHAT. If a Guest who paid online cancels, they are
refunded the part of the price set by the Listing's cancellation policy and the tourist tax in
full, with no deduction charged to them. The Host is entitled to the part of the Payout
proportional to the retained share: on that share the Commission and the technical fee remain due
pro rata. The cost charged by the payment processor on the collection is not refunded by the
processor in case of a refund and is not returned to either party. If the Guest pays in person,
Art. 6-QUATER applies.

ART. 6-QUATER — PAY AT THE PROPERTY (OPTIONAL). The Host chooses, for each Listing, whether to
let the Guest pay at the property. In that case the Guest pays only a deposit online and pays the
balance, tourist tax included, directly to the Host on arrival; the price for the Guest is the
same as when paying online. The deposit is part of the price of the stay and BookinVIP retains it
in full, at the Host's expense, as:
 (a) the Commission, per the fee schedule in Art. 6-BIS;
 (b) the «Pay at the property» service, equal to 3% (three per cent) of the price of the stay,
     tourist tax excluded;
 (c) the coverage of the card cost on the deposit only, equal to the greater of 5% of the deposit
     and 3.25% of the deposit plus EUR 0.55 (5.25% plus EUR 0.55 for Listings priced in a currency
     other than the euro).
On these bookings amounts (b) and (c) replace the technical fee under Art. 6-BIS. If the Guest
cancels, the deposit is not returned to them and the penalty set by the Listing's cancellation
policy, never more than the price of one night, is charged to the card used for the deposit. The
penalty is due to the Host, less the technical fee under Art. 6-BIS, and is paid no earlier than 7
(seven) days after the charge; nothing is due to the Host if the charge fails or if the Guest's
bank reverses it. If the Guest cancels within 48 hours of booking and at least 3 days before
arrival, whatever the policy, the deposit is returned to them in full and no penalty is due. The
balance and the tourist tax paid in person are not collected by BookinVIP: the receipt, the
payment of the tax and any refund of those amounts to the Guest are the Host's responsibility.
Until BookinVIP operates the withholding under Art. 4, the Listings of a Host that is not a business
with a VAT number validated by the EU system can be booked only with payment at the property: if
that Host does not accept it, or asks to approve each booking, their Listings cannot be booked. If
the VAT number ceases to be valid after a booking paid online, the related Payout is suspended
until the Host provides a valid one or BookinVIP operates the withholding.

ART. 7 — ANTI-CIRCUMVENTION. The Host may not divert off-Platform any booking originated on it,
solicit the Guest to book elsewhere, or exchange contacts/payments to avoid the Commission.
Breach entails a penalty equal to the avoided Commission plus 50%, plus suspension or termination,
without prejudice to greater damages.

ART. 8 — ANTI-FRAUD AND PENALTIES ("WHOEVER ERRS, PAYS"). The following are material breaches,
subject to penalties, Payout reversal, suspension or termination and recourse for costs and
damages: untruthful listings or photos, non-existent or non-conforming accommodations, double
bookings or Host-attributable no-shows, false reviews or identity, any deceptive conduct toward
the Guest or BookinVIP. The Host is also liable for chargebacks caused by its own breach.

ART. 9 — INDEMNIFICATION. The Host shall INDEMNIFY and HOLD HARMLESS BookinVIP from any claim,
action, damage, loss, sanction, tax, cost and expense (including legal fees) arising from or
connected to: (i) the Host's breach of law or of this agreement; (ii) the accommodation and the
stay, including harm to Guests or third parties; (iii) claims by tax or administrative authorities
relating to the Host; (iv) infringement of third-party rights.

ART. 10 — LIMITATION OF BOOKINVIP'S LIABILITY. BookinVIP provides intermediation only and does not
warrant the suitability, safety or legality of accommodations nor the conduct of Hosts and Guests.
To the maximum extent permitted by law, BookinVIP's total liability to the Host is limited to the
Commissions actually withheld by BookinVIP for the booking giving rise to the claim; indirect, consequential
or lost-profit damages are excluded. Liabilities that cannot be excluded by law are unaffected.

ART. 11 — SUSPENSION AND TERMINATION. BookinVIP may suspend or remove a Listing and suspend or
terminate the Host's account upon breach or risk to Guests, third parties or the Platform, with
proportionate notice or, in case of fraud or serious imminent risk, with immediate effect.

ART. 12 — PERSONAL DATA AND PROOF OF ACCEPTANCE. The Host consents to BookinVIP recording and
RETAINING proof of this acceptance (document version, text hash, date and time, IP address, device
and specific approval of onerous clauses) for evidentiary purposes for the applicable limitation
period, processed per the privacy notice.

ART. 13 — CHANGES. BookinVIP may update this agreement upon notice. A new version requires a new
acceptance to keep operating as a Host.

ART. 14 — GOVERNING LAW AND JURISDICTION. This agreement is governed by Italian law; the courts of
BookinVIP's registered office have exclusive jurisdiction, save mandatory protections available to
the Host as a consumer or under mandatory rules of its country of residence.

ART. 15 — ONEROUS CLAUSES (specific approval under Italian Civil Code arts. 1341-1342). By the
specific approval checkbox, the Host expressly approves: Art. 6 (withholding/set-off), Art. 7
(anti-circumvention penalty), Art. 8 (penalties, reversal, recourse), Art. 9 (indemnification),
Art. 10 (limitation of liability), Art. 11 (suspension and termination), Art. 13 (unilateral
changes), Art. 14 (jurisdiction).

ART. 16 — LANGUAGE.
This Agreement is provided in several languages for the Host's convenience. In case of any
discrepancy the ITALIAN version PREVAILS, and it is the text on which the fingerprint of the
signed document is computed.

By accepting, the Host declares having read and understood the entire agreement and accepts it.
"""

CONTRATTO_HOST: Dict[str, str] = {
    "it": _IT.replace("{VER}", CONTRATTO_HOST_VERSIONE),
    "en": _EN.replace("{VER}", CONTRATTO_HOST_VERSIONE),
}
LINGUE_CONTRATTO = tuple(CONTRATTO_HOST.keys())
DOCUMENTO_HOST = "contratto_host"

# ── FONTE UNICA DEL LEGAME ETICHETTA ↔ LINK ↔ DOCUMENTO FIRMATO (A1) ─────────
# Il gate di registrazione mostrava "Contratto Host" su un link a /termini.html
# (documento DIVERSO da quello di cui si firmava l'impronta), e host.html faceva
# l'errore speculare: etichetta i18n "Termini" su un link a /contratto-host.html.
# Da qui in avanti chi disegna una casella d'accettazione prende ETICHETTA e LINK
# dallo stesso posto da cui esce doc_sha256(): tre cose, una sola fonte.
PAGINA_CONTRATTO = "/contratto-host.html"
ETICHETTA_CONTRATTO: Dict[str, str] = {
    "it": "Contratto Host", "en": "Host Agreement", "es": "Contrato de Anfitrion",
    "fr": "Contrat Hote", "de": "Gastgeber-Vertrag", "pt": "Contrato de Anfitriao",
    "ja": "ホスト契約", "zh": "房东合同",
}


def etichetta_contratto(lang: Any = "it") -> str:
    """Il NOME del documento che si sta firmando, nella lingua dell'utente."""
    scelta = str(lang or "").lower().replace("_", "-").split("-", 1)[0][:2]
    return ETICHETTA_CONTRATTO.get(scelta, ETICHETTA_CONTRATTO["en"])


def link_contratto(lang: Any = "it") -> str:
    """L'indirizzo del documento la cui impronta viene firmata, con la lingua
    REALMENTE servita gia' dentro: cosi' il testo letto e la lingua registrata
    nella prova non possono divergere (referto 6, voce 6)."""
    return "%s?lang=%s" % (PAGINA_CONTRATTO, lingua_contratto_servita(lang))

# ── CONSENSO PRIVACY/GDPR come DOCUMENTO DISTINTO (2026-07-20) ────────────────
# Il GDPR vuole un consenso SPECIFICO e separato: prima stava nella stessa spunta del
# contratto. Si registra come RIGA A PARTE (documento diverso) e NON come colonna nuova:
# cosi' la stringa firmata resta identica e le prove gia' archiviate restano INTEGRE.
DOCUMENTO_PRIVACY = "privacy_gdpr"

# ⛔ LA VERSIONE DELLA PROVA E' QUELLA STAMPATA NELL'INFORMATIVA, E VIENE DA LI'.
# Fino al 2026-09-12 erano due numeri indipendenti: qui 2026-07-20, nell'informativa che la
# persona legge 2026-09-12. Chi si registrava leggeva una versione e firmava l'altra, e
# nessuno dei due era rotto -- erano d'accordo con se stessi e in disaccordo fra loro
# (famiglia 20.2 del METODO). Il ripiego qui sotto esiste solo perche' un'informativa
# illeggibile non deve impedire una registrazione, e una guardia pretende che combaci.
_PRIVACY_VERSIONE_RIPIEGO = "2026-12-29"
try:
    from fase185_testi_legali import PRIVACY_VERSIONE
except Exception:          # pragma: no cover - il motore dei testi non si importa
    PRIVACY_VERSIONE = _PRIVACY_VERSIONE_RIPIEGO

# ── LEGAME IDENTITA' VERIFICATA ↔ FIRMA DEL CONTRATTO (2026-07-21) ────────────
# Senza questo, la prova dice "qualcuno da questo IP ha accettato quel testo": NON dice
# CHI. Con Stripe Identity il documento e' verificato da un TERZO indipendente (i documenti
# restano da Stripe, noi mai) e qui si registra il legame: sessione di verifica + impronta
# che unisce quella sessione al contratto ESATTO firmato. La difesa "non ero io" cade.
DOCUMENTO_IDENTITA = "identita_stripe"


def impronta_identita(session_ref: Any, doc_hash: Optional[str] = None) -> str:
    """Impronta che LEGA la sessione di verifica identita' al testo esatto del contratto.
    Ricalcolabile da chiunque abbia i due dati -> il legame e' verificabile, non asserito."""
    base = "%s|%s" % (str(session_ref or ""), doc_hash or doc_sha256())
    return hashlib.sha256(base.encode("utf-8")).hexdigest()
_PRIVACY_FALLBACK = ("Informativa privacy BookinVIP: titolare, finalita', base giuridica, "
                     "conservazione, diritti dell'interessato e contatti sono pubblicati "
                     "alla pagina /privacy.html della Piattaforma.")
_privacy_cache: Dict[str, str] = {}


def testo_privacy() -> str:
    """Testo su cui si calcola l'impronta del consenso: il DOCUMENTO SERVITO nella lingua
    che fa fede, cioe' le PAROLE CHE LA PERSONA LEGGE.

    ⛔ PRIMA ERA `deploy/privacy.html`, e quella scelta era diventata falsa senza che
    niente si rompesse: dal giorno in cui le pagine legali sono diventate GUSCI quel file
    non contiene piu' il testo — le parole arrivano da `/api/legale/documento`. L'impronta
    legava la CORNICE, quindi due informative diverse servite dalla stessa cornice avevano
    la STESSA impronta. Misurato il 2026-09-12: aggiunta una clausola all'informativa,
    l'impronta del consenso non e' cambiata di un carattere — mentre il documento promette
    che quell'impronta dimostri COSA e' stato accettato. E' la famiglia 20.3 del METODO,
    la misura che invecchia: non e' diventata rossa, e' diventata MUTA.

    Ripiego, in ordine: la pagina, poi il testo di riserva — cosi' il consenso si registra
    comunque, perche' un file illeggibile non deve impedire una registrazione."""
    if "t" not in _privacy_cache:
        testo = ""
        try:
            from fase185_testi_legali import LINGUA_CHE_FA_FEDE
            from fase185_testi_legali import testo_privacy as _servito
            testo = _servito(LINGUA_CHE_FA_FEDE) or ""
        except Exception:
            logger.warning("informativa non leggibile dal motore dei testi", exc_info=True)
        if not testo:
            try:
                import os
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "deploy", "privacy.html")
                with open(p, encoding="utf-8") as f:
                    testo = f.read()
            except Exception:
                logger.warning("privacy.html non leggibile: uso il testo di riserva")
                testo = _PRIVACY_FALLBACK
        _privacy_cache["t"] = testo
    return _privacy_cache["t"]


def privacy_sha256() -> str:
    """Impronta VINCOLANTE dell'informativa privacy accettata (versione + testo)."""
    return hashlib.sha256(
        (PRIVACY_VERSIONE + "\n" + testo_privacy()).encode("utf-8")).hexdigest()


def versione_di(documento: str) -> str:
    return PRIVACY_VERSIONE if documento == DOCUMENTO_PRIVACY else CONTRATTO_HOST_VERSIONE


def hash_di(documento: str) -> str:
    return privacy_sha256() if documento == DOCUMENTO_PRIVACY else doc_sha256()


def lingua_contratto_servita(lang: Any) -> str:
    """La lingua in cui il contratto viene REALMENTE mostrato.

    Il contratto esiste in it/en. Per ogni altra lingua si ripiegava sull'ITALIANO:
    un host tedesco, francese, spagnolo, portoghese, giapponese o cinese apriva il
    documento che deve firmare e lo leggeva in italiano. Il ripiego giusto e'
    l'INGLESE (lingua franca); l'italiano resta la lingua che FA FEDE — cosa dichiarata
    nella risposta e provata dall'impronta vincolante, che e' sempre quella italiana e
    non cambia con la lingua mostrata."""
    scelta = str(lang or "").lower().replace("_", "-").split("-", 1)[0][:2]
    return scelta if scelta in CONTRATTO_HOST else "en"


def testo_contratto(lang: str = "it") -> str:
    return CONTRATTO_HOST[lingua_contratto_servita(lang)]


def doc_sha256() -> str:
    """Impronta VINCOLANTE del contratto = hash della versione + testo che fa fede (it).
    Indipendente dalla lingua mostrata: prova UN contenuto per versione."""
    base = (CONTRATTO_HOST_VERSIONE + "\n" + CONTRATTO_HOST["it"]).encode("utf-8")
    return hashlib.sha256(base).hexdigest()


def documento_corrente(lang: str = "it") -> Dict[str, Any]:
    # `lang` = la lingua REALMENTE servita (mai una dichiarazione bugiarda), con ripiego
    # sull'inglese e non sull'italiano: vedi `lingua_contratto_servita`.
    lang = lingua_contratto_servita(lang)
    return {
        "documento": DOCUMENTO_HOST,
        "versione": CONTRATTO_HOST_VERSIONE,
        "doc_sha256": doc_sha256(),
        "lang": lang,
        "lingue": list(LINGUE_CONTRATTO),
        "testo": CONTRATTO_HOST[lang],
        "lingua_che_fa_fede": "it",
    }


class RegistroAccettazioni:
    """Registro APPEND-ONLY delle accettazioni, ogni riga firmata HMAC (a prova di manomissione)."""

    def __init__(self, db_path: str, segreto: bytes,
                 now: Optional[Any] = None) -> None:
        self._db = db_path
        self._seg = bytes(segreto)
        self._now = now or (lambda: int(time.time()))
        # :memory: = una SOLA connessione condivisa e persistente (altrimenti ogni connect
        # crea un DB vuoto separato e la tabella "sparisce"). Su file: connessione per-chiamata.
        self._mem = sqlite3.connect(":memory:", check_same_thread=False) \
            if db_path == ":memory:" else None

    def _apri(self) -> sqlite3.Connection:
        if self._mem is not None:
            return self._mem
        con = sqlite3.connect(self._db, timeout=30)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass
        return con

    def _chiudi(self, con: sqlite3.Connection) -> None:
        if con is not self._mem:      # la connessione :memory: condivisa resta aperta
            con.close()

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""
                    CREATE TABLE IF NOT EXISTS accettazioni (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        host_id TEXT NOT NULL,
                        documento TEXT NOT NULL,
                        versione TEXT NOT NULL,
                        doc_sha256 TEXT NOT NULL,
                        lang TEXT NOT NULL DEFAULT 'it',
                        ip TEXT NOT NULL DEFAULT '',
                        user_agent TEXT NOT NULL DEFAULT '',
                        vessatorie INTEGER NOT NULL DEFAULT 0,
                        accettato_ts INTEGER NOT NULL,
                        firma TEXT NOT NULL)""")
                # RIFERIMENTO ESTERNO (2026-07-21): la sessione di verifica identita' (vs_...).
                # Migrazione idempotente; entra nella firma SOLO quando valorizzato, cosi' le
                # prove gia' archiviate restano INTEGRE (stringa firmata invariata).
                try:
                    con.execute("ALTER TABLE accettazioni ADD COLUMN "
                                "riferimento TEXT NOT NULL DEFAULT ''")
                except sqlite3.OperationalError:
                    pass
                con.execute("CREATE INDEX IF NOT EXISTS idx_acc_host "
                            "ON accettazioni(host_id)")
        finally:
            self._chiudi(con)

    def _firma(self, host_id: str, documento: str, versione: str, doc_sha256_: str,
               lang: str, ip: str, user_agent: str, vessatorie: int, ts: int,
               riferimento: str = "") -> str:
        canonico = "|".join([
            host_id, documento, versione, doc_sha256_, lang, ip,
            user_agent, str(int(vessatorie)), str(int(ts))])
        # RETROCOMPATIBILITA' VOLUTA: il riferimento entra nella stringa firmata SOLO se
        # presente. Le prove scritte prima (riferimento vuoto) restano verificabili con la
        # firma originale -> nessun falso allarme di manomissione sullo storico.
        if riferimento:
            canonico += "|" + str(riferimento)
        return hmac.new(self._seg, canonico.encode("utf-8"), hashlib.sha256).hexdigest()

    def registra(self, host_id: Any, *, documento: str = DOCUMENTO_HOST,
                 versione: str = CONTRATTO_HOST_VERSIONE,
                 doc_sha256_: Optional[str] = None, lang: str = "it",
                 ip: str = "", user_agent: str = "", vessatorie: bool = False,
                 ts: Optional[int] = None, riferimento: str = "") -> Dict[str, Any]:
        """Scrive UNA prova d'accettazione firmata. Ritorna {ok, id, firma, ...}.
        `riferimento`: identificativo esterno (es. sessione Stripe Identity `vs_...`)."""
        if not (isinstance(host_id, str) and host_id):
            return {"ok": False, "errore": "host_id_mancante"}
        doc_hash = doc_sha256_ or doc_sha256()
        lang = (str(lang or "it").lower())[:8]
        ip = str(ip or "")[:64]
        ua = str(user_agent or "")[:400]
        rif = str(riferimento or "")[:128]
        vex = 1 if vessatorie else 0
        t = int(ts if ts is not None else self._now())
        firma = self._firma(host_id, documento, versione, doc_hash, lang, ip, ua, vex, t, rif)
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    "INSERT INTO accettazioni (host_id, documento, versione, doc_sha256, "
                    "lang, ip, user_agent, vessatorie, accettato_ts, firma, riferimento) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (host_id, documento, versione, doc_hash, lang, ip, ua, vex, t, firma, rif))
            return {"ok": True, "id": cur.lastrowid, "host_id": host_id,
                    "documento": documento, "versione": versione, "doc_sha256": doc_hash,
                    "lang": lang, "vessatorie": bool(vex), "accettato_ts": t, "firma": firma,
                    "riferimento": rif}
        except Exception:
            logger.error("registra accettazione fallita (ISOLATA)", exc_info=True)
            return {"ok": False, "errore": "errore_interno"}
        finally:
            self._chiudi(con)

    def _riga_dict(self, r: sqlite3.Row) -> Dict[str, Any]:
        (id_, host_id, documento, versione, doc_hash, lang, ip, ua, vex, ts, firma,
         rif) = tuple(r) + (("",) if len(tuple(r)) == 11 else ())
        atteso = self._firma(host_id, documento, versione, doc_hash, lang, ip, ua, vex, ts,
                             rif or "")
        valida = hmac.compare_digest(atteso, firma)
        return {"id": id_, "host_id": host_id, "documento": documento, "versione": versione,
                "doc_sha256": doc_hash, "lang": lang, "ip": ip, "user_agent": ua,
                "vessatorie": bool(vex), "accettato_ts": ts, "firma": firma,
                "riferimento": rif or "",
                "integra": valida}     # integra=False -> riga MANOMESSA

    def elenco(self, host_id: Any, documento: Optional[str] = None) -> List[Dict[str, Any]]:
        if not (isinstance(host_id, str) and host_id):
            return []
        con = self._apri()
        try:
            if documento:
                cur = con.execute(
                    "SELECT id,host_id,documento,versione,doc_sha256,lang,ip,user_agent,"
                    "vessatorie,accettato_ts,firma,riferimento FROM accettazioni "
                    "WHERE host_id=? AND documento=? ORDER BY id",
                    (host_id, documento))
            else:
                cur = con.execute(
                    "SELECT id,host_id,documento,versione,doc_sha256,lang,ip,user_agent,"
                    "vessatorie,accettato_ts,firma,riferimento FROM accettazioni "
                    "WHERE host_id=? ORDER BY id", (host_id,))
            return [self._riga_dict(r) for r in cur.fetchall()]
        except Exception:
            logger.error("elenco accettazioni fallito (ISOLATO)", exc_info=True)
            return []
        finally:
            self._chiudi(con)

    def lega_identita(self, host_id: Any, session_ref: Any, stato_kyc: Any = "", *,
                      ip: str = "", user_agent: str = "", lang: str = "it",
                      doc_hash: Optional[str] = None,
                      ts: Optional[int] = None) -> Dict[str, Any]:
        """LEGA l'identita' verificata (Stripe Identity) alla firma del contratto.

        Scrive una riga `identita_stripe` FIRMATA che contiene: il riferimento della sessione
        di verifica (`vs_...`), lo stato della verifica in quel momento, la versione del
        contratto e un'impronta che unisce sessione + testo del contratto. Da quel momento la
        prova non dice piu' solo "qualcuno da questo IP ha accettato": dice CHI, con documento
        verificato da un terzo indipendente.

        Idempotente: se esiste gia' un legame INTEGRO con la stessa sessione per la versione
        corrente, non ne scrive un altro (nessun doppione al ri-login o al retry del webhook).
        """
        if not (isinstance(host_id, str) and host_id):
            return {"ok": False, "errore": "host_id_mancante"}
        ref = str(session_ref or "").strip()
        if not ref:
            return {"ok": False, "errore": "sessione_identita_mancante"}
        dh = doc_hash or doc_sha256()
        for r in self.elenco(host_id, DOCUMENTO_IDENTITA):
            if (r.get("riferimento") == ref and r.get("versione") == CONTRATTO_HOST_VERSIONE
                    and r.get("integra")):
                return {"ok": True, "gia_presente": True, "riferimento": ref,
                        "documento": DOCUMENTO_IDENTITA, "versione": CONTRATTO_HOST_VERSIONE}
        out = self.registra(host_id, documento=DOCUMENTO_IDENTITA,
                            versione=CONTRATTO_HOST_VERSIONE,
                            doc_sha256_=impronta_identita(ref, dh),
                            lang=lang, ip=ip, user_agent=user_agent,
                            riferimento=ref, ts=ts)
        if out.get("ok"):
            out["stato_kyc"] = str(stato_kyc or "")
            out["impronta_legame"] = out.get("doc_sha256")
            logger.info("LEGAME IDENTITA-CONTRATTO scritto | HOST: %s | SESSIONE: %s | "
                        "VERSIONE: %s",
                        str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                        .replace("\r", "\\r"), ref, CONTRATTO_HOST_VERSIONE)
        return out

    def identita_legata(self, host_id: Any) -> Dict[str, Any]:
        """Il legame identita↔contratto per la versione CORRENTE (per Bunker e dossier).
        `verificabile` = l'impronta si ricalcola dai due dati -> il legame non e' asserito."""
        for r in self.elenco(host_id, DOCUMENTO_IDENTITA):
            if r.get("versione") == CONTRATTO_HOST_VERSIONE:
                ref = r.get("riferimento") or ""
                atteso = impronta_identita(ref)
                return {"legata": True, "session_ref": ref,
                        "impronta_legame": r.get("doc_sha256"),
                        "verificabile": (r.get("doc_sha256") == atteso),
                        "integra": bool(r.get("integra")),
                        "accettato_ts": r.get("accettato_ts"), "ip": r.get("ip", "")}
        return {"legata": False, "session_ref": "", "impronta_legame": "",
                "verificabile": False, "integra": None, "accettato_ts": None, "ip": ""}

    def ha_accettato_corrente(self, host_id: Any,
                              documento: str = DOCUMENTO_HOST,
                              versione: Optional[str] = None) -> bool:
        """True se l'host ha una accettazione INTEGRA della versione corrente del documento.
        `versione` esplicita per i documenti diversi dal contratto (es. privacy)."""
        attesa = versione or versione_di(documento)
        for r in self.elenco(host_id, documento):
            if r["versione"] == attesa and r["integra"]:
                return True
        return False

    def stato_consensi(self, host_id: Any) -> Dict[str, Any]:
        """Fotografia dei consensi per la schermata di RI-ACCETTAZIONE: cosa manca e perche'.
        `deve_riaccettare` = manca il contratto corrente, le clausole vessatorie o la privacy."""
        contratto = self.ha_accettato_corrente(host_id, DOCUMENTO_HOST)
        privacy = self.ha_accettato_corrente(host_id, DOCUMENTO_PRIVACY)
        vess = False
        ultima = ""
        for r in self.elenco(host_id, DOCUMENTO_HOST):
            if r["integra"]:
                ultima = r["versione"]
                if r["versione"] == CONTRATTO_HOST_VERSIONE and r["vessatorie"]:
                    vess = True
        return {"contratto_corrente": contratto, "clausole_vessatorie": vess,
                "privacy_corrente": privacy,
                "versione_corrente": CONTRATTO_HOST_VERSIONE,
                "versione_accettata": ultima,
                "privacy_versione": PRIVACY_VERSIONE,
                "deve_riaccettare": not (contratto and vess and privacy)}

    def conta(self) -> int:
        con = self._apri()
        try:
            return int(con.execute("SELECT COUNT(*) FROM accettazioni").fetchone()[0])
        except Exception:
            return 0
        finally:
            self._chiudi(con)

    def sigillo(self) -> Dict[str, Any]:
        """Riduce TUTTO il registro a UNA impronta (per la MARCA TEMPORALE, fase184).

        Concatena in ordine di id `id:firma` di ogni riga e ne fa lo SHA-256: cambiare,
        togliere o aggiungere anche una sola prova cambia il sigillo. Marcando questo
        sigillo presso un'Autorita' terza si prova che a quell'ora esistevano GIA'
        esattamente quelle prove — cosa che la sola firma HMAC, fatta da noi, non puo'
        dimostrare (il nostro orologio lo regoliamo noi).

        Usa le FIRME, non i dati grezzi: nessun dato personale entra nel calcolo, e il
        sigillo resta ricalcolabile da chiunque abbia il database."""
        con = self._apri()
        try:
            h = hashlib.sha256()
            righe = 0
            # colonne per POSIZIONE: qui le connessioni non usano row_factory
            for r in con.execute("SELECT id, firma FROM accettazioni ORDER BY id"):
                h.update(("%d:%s\n" % (int(r[0]), r[1])).encode("utf-8"))
                righe += 1
            return {"sigillo": h.hexdigest(), "righe": righe}
        except Exception:
            logger.error("sigillo accettazioni: eccezione ISOLATA", exc_info=True)
            return {"sigillo": "errore", "righe": 0}
        finally:
            self._chiudi(con)


def crea_registro_accettazioni(db_path: str, segreto: bytes,
                               now: Optional[Any] = None) -> RegistroAccettazioni:
    reg = RegistroAccettazioni(db_path, segreto, now=now)
    reg.inizializza_schema()
    return reg
