"""
CORE_AUTO - Fase 139: Chatbot AI assistenza guest pre-prenotazione.

Router d'intento DETERMINISTICO sopra i dati reali: i FATTI (prezzo, disponibilità) vengono
SEMPRE dal CORE (concierge fase59 = quote firmate; catalogo fase57), MAI inventati dall'IA
(regola d'oro: il denaro non si delega all'IA). L'LLM è OPZIONALE/iniettato e serve solo a
rifrasare le risposte a domande libere — non tocca numeri/prezzi. Senza LLM funziona
identico (fallback canned). Multilingua leggero (IT/EN). BLINDATO: errore → risposta neutra.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("core_auto.chatbot_guest")

_INTENTI: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    # CHI E' IN DIFFICOLTA' (voce 416) viene prima di tutto: "voglio fare un reclamo" non
    # cerca casa e "chiuso fuori" non e' un saluto.
    ("contatto", ("non riesco a entrare", "non riesco ad entrare", "chiuso fuori",
                  "chiusa fuori", "chiusi fuori", "non rispond", "non funziona",
                  "non c'è nessuno", "non c'e' nessuno", "ho un problema",
                  "c'è un problema", "c'e' un problema", "reclamo", "emergenza",
                  "non apre", "non si apre", "bloccato fuori", "bloccata fuori",
                  "bloccati fuori", "parlare con una persona", "bisogno di aiuto", "truffat",
                  "fuga di gas",
                  "can't get in", "cannot get in", "locked out", "not answering",
                  "not responding", "not working", "isn't working", "doesn't work",
                  "does not work", "have a problem", "there is a problem", "complain",
                  "emergency", "gas leak")),
    # LA HOME DEL DESK (La Suite, 2026-09-20): senza slug il Concierge TROVA alloggi
    # (ricerca vera del catalogo), parla di FIDUCIA con le macchine reali e di GUADAGNI
    # con i numeri veri di fase98. Prima di tutto: queste domande battono quelle da scheda.
    ("cerca", ("trovami", "trova un", "trova una", "cerco", "cercare", "mostrami",
               "ho bisogno", "voglio", "casa a", "appartamento a", "search", "find me",
               "looking for")),
    ("host", ("sono un host", "sono host", "guadagn", "commission", "percentual",
              "pubblicar", "affitto la mia casa", "la mia struttura", "earning")),
    ("fiducia", ("sicur", "fiduc", "fidar", "mi fido", "garanzia", "truffa", "affidabil",
                 "safe", "trust", "scam", "verified", "regret")),
    ("prezzo", ("prezzo", "costo", "quanto costa", "price", "cost", "how much")),
    ("disponibilita", ("disponibil", "libero", "available", "free", "vacancy")),
    ("servizi", ("servizi", "wifi", "piscina", "parcheggio", "amenities", "pool", "parking")),
    ("posizione", ("dove", "posizione", "indirizzo", "where", "location", "address")),
    ("checkin", ("check-in", "checkin", "orario", "arrivo", "arrival", "key", "keys", "chiavi")),
    ("animali", ("animali", "cane", "gatto", "pet", "dog", "cat", "pets", "dogs", "cats")),
    ("cancellazione", ("cancell", "rimborso", "refund", "cancel")),
    # L'ASSISTENTE TOTALE (2026-09-22, ordine del fondatore: «la chat deve essere
    # assistente a tutte le domande del progetto: trovare alloggi e tutto»). Chi
    # siamo, come funziona prenotare e pagare, il contatto, la tassa. Vanno PRIMA
    # del saluto: "chi siete" contiene "hi" e il saluto, che matcha per sottostringa,
    # glielo ruberebbe (visto rosso dalla guardia test_il_desk_dice_chi_siamo).
    ("chisiamo", ("chi siete", "chi sei", "cos'e bookinvip", "cos'e bookin vip",
                  "cosa e' bookinvip", "cosa sei", "about", "what is bookinvip",
                  "who are you")),
    ("come_funziona", ("come funziona", "come prenot", "come si prenota", "prenotare",
                       "come pago", "pagament", "carta", "voucher",
                       "how does it work", "how to book", "how do i pay",
                       "how do i book", "payment")),
    ("contatto", ("contatt", "telefono", "assistenz", "un umano", "contact", "support",
                  "customer service")),
    ("tassa", ("tassa", "city tax", "tourist tax", "tasse")),
    ("saluto", ("ciao", "salve", "buongiorno", "hello", "hi")),
)
# Le parole corte stanno dentro le altre («hi» in chiave, «cat» in bloccato): solo intere.
_PAROLE_INTERE = ("hi", "key", "keys", "pet", "pets", "dog", "dogs", "cat", "cats")


def classifica_intento(testo: Any) -> str:
    if not isinstance(testo, str) or not testo.strip():
        return "fallback"
    t = testo.lower().replace("\u2019", "'")        # l'apostrofo dei telefoni
    parole = set(re.findall(r"\w+", t))
    for intento, chiavi in _INTENTI:
        if any(k in (parole if k in _PAROLE_INTERE else t) for k in chiavi):
            return intento
    return "fallback"


def _importo_chat(cents, valuta):
    """Importo con la valuta, secondo i suoi decimali veri.

    Questo modulo non ha chiamanti (costruito e mai collegato), ma il gesto sbagliato
    va tolto comunque: il giorno che venisse acceso, nessuno ricontrollerebbe come
    scrive i numeri.
    """
    c = cents if isinstance(cents, int) and not isinstance(cents, bool) else 0
    v = str(valuta or "EUR").strip().upper() or "EUR"
    try:
        from fase99_multicurrency import Denaro
        return Denaro(max(0, c), v).formatta()
    except Exception:
        return "%d %s" % (max(0, c), v)

class ChatbotGuest:
    def __init__(self, catalogo: Any = None, concierge: Any = None, *,
                 llm: Optional[Callable[[str], str]] = None, lingua: str = "it") -> None:
        self._cat = catalogo
        self._con = concierge
        self._llm = llm
        self._lng = lingua

    def _dett(self, slug: str) -> Dict[str, Any]:
        try:
            d = self._cat.dettaglio(slug) if self._cat else None
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def rispondi(self, slug: str, testo: str, *,
                 contesto: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # SENZA SLUG siamo sulla HOME: il desk esegue la ricerca vera, parla di fiducia
        # con le macchine reali e dei guadagni con i numeri di fase98 (La Suite).
        if not (isinstance(slug, str) and slug.strip()):
            return self.rispondi_home(testo, contesto)
        intento = classifica_intento(testo)
        ctx = contesto or {}
        it = self._lng == "it"
        try:
            if intento == "prezzo":
                return self._prezzo(slug, ctx, it)
            if intento == "disponibilita":
                return self._disponibilita(slug, ctx, it)
            if intento == "servizi":
                d = self._dett(slug)
                serv = d.get("servizi") or d.get("amenities") or []
                txt = (("Servizi: " if it else "Amenities: ") + ", ".join(map(str, serv))) \
                    if serv else ("Nessun servizio elencato." if it else "No amenities listed.")
                return self._out(intento, txt, "catalogo")
            if intento == "posizione":
                d = self._dett(slug)
                citta = d.get("citta") or d.get("city") or ""
                return self._out(intento, (("Si trova a " if it else "Located in ") + str(citta))
                                 if citta else ("Posizione non disponibile." if it else
                                                "Location unavailable."), "catalogo")
            if intento == "checkin":
                return self._out(intento, "Check-in dalle 15:00, check-out entro le 11:00. "
                                 "Self check-in con smart-pass." if it else
                                 "Check-in from 3pm, check-out by 11am. Self check-in.", "policy")
            if intento == "animali":
                d = self._dett(slug)
                # VOCABOLARIO VERO del catalogo (fase57.SERVIZI): il codice e'
                # 'animali_ammessi'. Cercare solo "pet" (parola che il catalogo non ha mai
                # usato) faceva rispondere "non ammessi" su una casa che LI AMMETTE: il
                # test unitario non lo vedeva perche' il suo catalogo finto diceva "pet".
                pet = bool({"animali_ammessi", "pet"}
                           & {str(s).lower() for s in (d.get("servizi") or [])})
                return self._out(intento, ("Animali ammessi." if pet else
                                 "Animali non ammessi salvo accordo con l'host.") if it else
                                 ("Pets allowed." if pet else "Pets not allowed."), "catalogo")
            if intento == "cancellazione":
                return self._out(intento, "La politica di cancellazione e il rimborso sono "
                                 "mostrati al checkout (vedi fase111)." if it else
                                 "Cancellation policy shown at checkout.", "policy")
            if intento == "contatto":
                return self._contatto_home(it)
            if intento == "saluto":
                return self._out(intento, "Ciao! Come posso aiutarti con questo alloggio?"
                                 if it else "Hi! How can I help with this place?", "canned")
            return self._fallback(testo, it)
        except Exception:
            logger.warning("rispondi fallita (ISOLATA)", exc_info=True)
            return self._out("fallback", "Riprova più tardi." if it else "Try again later.",
                             "errore")

    # ── LA HOME DEL DESK (La Suite, 2026-09-20): TROVA alloggi con la ricerca vera del
    #    catalogo, parla di FIDUCIA citando le macchine reali, e di GUADAGNI con i numeri
    #    veri di fase98. Ogni risposta e' generata dal motore: niente inventato.
    def rispondi_home(self, testo: str, contesto: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        ctx = contesto or {}
        it = self._lng == "it"
        intento = classifica_intento(testo)
        # LINGUAGGIO LIBERO (La Suite, 2026-09-21): "ROMA 2 PERSONE FINE MESE" non contiene
        # le parole-chiave ("cerco/trova") — ma se nella frase c'e' una CITTA' che il
        # catalogo conosce, l'ospite sta chiaramente chiedendo di cercare (provato dal
        # fondatore in produzione). Vale anche con la citta' dalla barra di ricerca.
        citta_nota = self._citta_nel_testo(testo)
        if intento == "host":
            return self._host_home(it)
        if intento == "fiducia":
            return self._fiducia_home(it)
        # L'ASSISTENTE TOTALE: chi siamo, come funziona, contatto, tassa e
        # cancellazione rispondono anche dalla HOME (prima era solo da scheda).
        if intento == "chisiamo":
            return self._chisiamo_home(it)
        if intento == "come_funziona":
            return self._come_funziona_home(it)
        if intento == "contatto":
            return self._contatto_home(it)
        if intento == "tassa":
            return self._tassa_home(it)
        if intento == "cancellazione":
            return self._cancellazione_home(it)
        if intento in ("cerca", "prezzo", "disponibilita"):
            return self._cerca_home(ctx, it, citta_nota, testo)
        if citta_nota or ctx.get("citta"):
            # nessuno ha chiesto una casa: puo' essere un guaio (voce 416), prima si dice dove scrivere
            d = self._cerca_home(ctx, it, citta_nota, testo)
            d["risposta"] = self._dove_scrivere(it) + "\n" + d["risposta"]
            return d
        if intento == "saluto":
            return self._out("saluto",
                             "Ciao! Posso TROVARTI un alloggio (dimmi la citta' nella barra "
                             "e quante persone), spiegarti come ci si fida, o parlarti dei "
                             "guadagni per gli host." if it else
                             "Hi! I can FIND you a stay (set the city and guests), explain "
                             "how trust works, or talk host earnings.", "canned")
        return self._out("fallback",
                         "Posso TROVARTI un alloggio (imposta la citta' nella barra e "
                         "quante persone), rispondere su SICUREZZA E PAGAMENTI, spiegarti "
                         "i GUADAGNI per gli host, COME FUNZIONA la prenotazione o CHI "
                         "SIAMO. Oppure apri la scheda di un alloggio e chiedimi i "
                         "dettagli. Per scrivere a noi: pagina Contatti, in fondo al "
                         "sito." if it else
                         "I can FIND you a stay (set the city and guests), answer about "
                         "SAFETY AND PAYMENTS, explain HOST earnings, HOW BOOKING WORKS "
                         "or WHO WE ARE. Or open a listing and ask for details. To write to "
                         "us: Contact page, at the bottom of the site.", "canned")

    def _citta_nel_testo(self, testo: str) -> Optional[str]:
        """Se nella frase dell'ospite compare una citta' PUBBLICATA dal catalogo, la
        torna (case-insensitive). Fonte dati: le citta' vere, non un dizionario a mano."""
        if not (isinstance(testo, str) and testo.strip() and self._cat is not None):
            return None
        try:
            citta_note = self._cat.citta_pubblicate()
        except Exception:
            return None
        tl = " " + " ".join(testo.lower().split()) + " "
        for c in citta_note:
            cl = str(c).lower().strip()
            if cl and (" " + cl + " " in tl or cl + "." in tl or cl + "," in tl):
                return str(c)
        return None

    def _cerca_home(self, ctx: Dict[str, Any], it: bool, citta_nota: Optional[str] = None,
                    testo: str = "") -> Dict[str, Any]:
        """La ricerca VERA del catalogo (fase57.CriteriRicerca) con i valori che l'ospite
        ha gia' impostato nella barra: citta', ospiti, tetto di prezzo, date (per la
        disponibilita'). Massimo 3: un desk elenca, non impila. La citta' puo' arrivare
        anche dal LINGUAGGIO LIBERO dell'ospite (citta_nota battere il baratto)."""
        if self._cat is None:
            return self._out("cerca", "Catalogo non disponibile ora." if it else
                             "Catalog unavailable.", "nessun_catalogo")
        citta = (citta_nota or str(ctx.get("citta") or "").strip() or None)
        if not citta:
            return self._out("cerca",
                             "Dimmi la citta': scrivila nella barra di ricerca e "
                             "ripeto la domanda." if it else
                             "Tell me the city: type it in the search bar and ask again.",
                             "richiesta_dati")
        from fase57_vetrina import CriteriRicerca
        criteri = CriteriRicerca(
            citta=citta,
            capacita_min=ctx.get("party") or None,
            prezzo_max_cents=ctx.get("prezzo_max_cents") or None,
            check_in=ctx.get("check_in") or None,
            check_out=ctx.get("check_out") or None,
            limit=3)
        try:
            res = self._cat.cerca(criteri)
        except Exception:
            # un catalogo che non risponde non e' una citta' vuota: niente buono promesso
            logger.warning("concierge cerca: ISOLATO", exc_info=True)
            return self._out("cerca", "Catalogo non disponibile ora." if it else
                             "Catalog unavailable.", "errore")
        risultati = (res or {}).get("risultati") or []
        if not risultati:
            # il minimo si dice PRIMA che lasci l'email (voce 317 c), con le cifre del motore
            from fase158_domanda import CREDITO_FONDATORE_CENTS, MINIMO_CREDITO_CENTS
            return self._out("cerca",
                             ("Ancora niente a %s: SCRIVIMI QUI la tua email (basta "
                              "l'indirizzo) e ti avviso appena apriamo, con un buono da %d € per "
                              "un soggiorno li' da %d € in su." if it else
                              "Nothing in %s yet: TYPE YOUR EMAIL HERE and I'll notify you as "
                              "soon as we open, with a %d € voucher for a stay there of %d € or "
                              "more.")
                             % (citta, CREDITO_FONDATORE_CENTS // 100,
                                MINIMO_CREDITO_CENTS // 100), "catalogo")
        righe, lista = [], []
        for i, r in enumerate(risultati[:3], 1):
            titolo = str(r.get("titolo") or "")[:60]
            pre = _importo_chat(r.get("prezzo_notte_cents"), r.get("valuta"))
            cin = str(r.get("cin") or "")       # obbligatorio in ogni annuncio (voce 427)
            righe.append("%d. %s - %s a notte%s" % (i, titolo, pre, cin and " - CIN: " + cin))
            lista.append({"slug": str(r.get("slug") or ""), "titolo": titolo, "prezzo": pre,
                          "cin": cin})
        risposta = (("Ecco cosa ho trovato a %s:\n" % citta) if it else "Here's what I found in %s:\n" % citta) \
            + "\n".join(righe) + ("\nApri quella che ti piace e chiedimi i dettagli."
                                  if it else "\nOpen the one you like and ask me details.")
        d = self._out("cerca", risposta, "catalogo")
        d["lista"] = lista
        return d

    def _host_home(self, it: bool) -> Dict[str, Any]:
        """I numeri VERI di fase98: la rampa di lancio e la tariffa di pagamento, con
        l'esempio calcolato DALLE COSTANTI (se qualcuno cambia i numeri, l'esempio segue)."""
        from fase98_policy_commissione import (LANCIO_GIORNI_GRATIS, LANCIO_BPS_FASE1,
                                               LANCIO_GIORNI_FASE1, LANCIO_BPS_REGIME,
                                               LANCIO_BPS_AVVIO, LANCIO_POSTI_ZERO)
        spesa = 10000 * 500 // 10000 + 25           # la tariffa di pagamento su 100 EUR
        netto = 10000 - spesa                       # chi ha uno dei posti a zero
        netto_avvio = netto - LANCIO_BPS_AVVIO      # tutti gli altri: 1 bps di 100 EUR = 1 cent
        dati = (LANCIO_GIORNI_GRATIS, LANCIO_POSTI_ZERO, LANCIO_BPS_AVVIO // 100,
                LANCIO_BPS_FASE1 // 100, LANCIO_GIORNI_FASE1, LANCIO_BPS_REGIME // 100,
                LANCIO_GIORNI_GRATIS, netto / 100, netto_avvio / 100)
        risposta = (
            "Commissioni HOST: per i primi %d giorni da quando pubblichi la prima casa paghi "
            "0%% se sei fra i primi %d host della regione aperta, %d%% altrimenti; poi per tutti "
            "%d%% fino a %d giorni; a regime %d%%. A questo si aggiunge la tariffa di "
            "pagamento: 5%% + 0,25 EUR per transazione (7%% se la valuta e' estera: il "
            "gateway converte). L'OSPITE che paga online paga 0%% di commissioni. Esempio: su "
            "100 EUR nei primi %d giorni ti restano %.2f EUR se hai uno di quei posti, %.2f EUR "
            "altrimenti." % dati) if it else (
            "HOST fees: for the first %d days from when you publish your first place you pay "
            "0%% if you are among the first %d hosts of the open region, %d%% otherwise; then "
            "for everyone %d%% up to %d days; %d%% at scale. Plus the payment fee: 5%% + 0.25 EUR "
            "per transaction (7%% for foreign currency). A GUEST who pays online pays 0%% "
            "commission. Example: on 100 EUR in your first %d days you keep %.2f EUR if you hold "
            "one of those places, %.2f EUR otherwise." % dati)
        return self._out("host", risposta, "fase98")

    def _fiducia_home(self, it: bool) -> Dict[str, Any]:
        # Voce 318: solo quello che la macchina fa davvero (il rimborso non torna come credito).
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        risposta = (
            "Perche' puoi fidarti: (1) se paghi online i soldi RESTANO IN GARANZIA: all'host "
            "partono %d ore dopo l'arrivo, e se segnali un problema prima di allora restano "
            "fermi; (2) il prezzo che vedi e' FIRMATO crittograficamente e non cambia; "
            "(3) le recensioni arrivano SOLO da chi ha pagato davvero; "
            "(4) il voucher con il PIN ti arriva firmato via email." if it else
            "Why you can trust us: (1) if you pay online the money stays in ESCROW: it leaves for "
            "the host %d hours after arrival, and if you report a problem before then it stays put; "
            "(2) the price you see is cryptographically signed and cannot change; "
            "(3) reviews come only from guests who actually paid; "
            "(4) your voucher with the PIN arrives signed by email.") % FINESTRA_ORE_DEFAULT
        return self._out("fiducia", risposta + " " + self._dove_scrivere(it), "motore")

    @staticmethod
    def _dove_scrivere(it: bool) -> str:
        return ("Hai un problema o vuoi una persona? Scrivi dalla pagina Contatti, in fondo al sito."
                if it else
                "Got a problem or need a person? Write from the Contact page, at the bottom of the "
                "site.")

    def _chisiamo_home(self, it: bool) -> Dict[str, Any]:
        risposta = (
            "Bookin VIP e' un portale di alloggi nato per una cosa sola: niente costi "
            "nascosti. L'OSPITE che paga online non paga commissioni (0%), il prezzo che "
            "vede e' garantito e il denaro resta protetto fino al check-in. Noi ci "
            "guadagniamo con commissioni piccole sugli host, non con sorprese su di te."
            if it else
            "Bookin VIP is a stay marketplace built around one thing: no hidden "
            "costs. GUESTS who pay online pay 0% commission, the price you see is guaranteed, "
            "and your money stays protected until check-in. We earn small host fees, "
            "not surprises on you.")
        return self._out("chisiamo", risposta, "motore")

    def _come_funziona_home(self, it: bool) -> Dict[str, Any]:
        risposta = (
            "Come funziona, in cinque passi: (1) scegli l'alloggio e le date, e il "
            "preventivo e' FIRMATO: quel prezzo non cambia piu'; (2) paghi con la "
            "carta; (3) ti arriva via email il voucher col PIN di check-in; (4) i "
            "soldi restano in GARANZIA e all'host arrivano solo se tutto va bene; "
            "(5) entri col self check-in digitale. Vuoi che ti trovi un alloggio? "
            "Dimmi la citta'." if it else
            "How it works, in five steps: (1) pick the stay and dates, and the quote "
            "is SIGNED: that price cannot change; (2) you pay by card; (3) your "
            "voucher with the check-in PIN arrives by email; (4) the money stays in "
            "ESCROW and reaches the host only if all goes well; (5) you check in "
            "digitally. Want me to find you a stay? Tell me the city.")
        return self._out("come_funziona", risposta, "motore")

    def _contatto_home(self, it: bool) -> Dict[str, Any]:
        # NESSUN indirizzo/telefono inventato (D8). La chat non registra e non avvisa
        # nessuno (voce 416): lo dice, e indica le strade che arrivano a una persona.
        from fase160_escrow_garanzia import FINESTRA_ORE_DEFAULT
        risposta = (
            "Sono l'assistente automatico: da questa chat non viene avvisata nessuna "
            "persona. Hai prenotato e qualcosa non va? Apri il voucher che hai ricevuto "
            "via email: da li' scrivi all'host e, se hai pagato online, nelle %d ore "
            "dall'arrivo puoi premere «Segnala un problema», che ferma il pagamento "
            "all'host e ci avvisa. Per tutto il resto scrivici dalla pagina Contatti, in "
            "fondo al sito. Se c'e' un pericolo chiama subito i soccorsi: in Europa il 112."
            if it else
            "I'm the automatic assistant: nobody is notified from this chat. You booked "
            "and something is wrong? Open the voucher you received by email: from there "
            "you can write to the host and, if you paid online, within %d hours of arrival "
            "you can press «Report a problem», which stops the payment to the host and "
            "notifies us. For anything else write to us from the Contact page, at the "
            "bottom of the site. If there is any danger call emergency services at once: "
            "112 in Europe.") % FINESTRA_ORE_DEFAULT
        return self._out("contatto", risposta, "motore")

    def _tassa_home(self, it: bool) -> Dict[str, Any]:
        risposta = (
            "La tassa di soggiorno, se il comune la prevede, la calcola il motore e "
            "la vedi SEMPRE nel totale prima di pagare: il totale include soggiorno "
            "+ tassa. Nessun extra a sorpresa dopo." if it else
            "The tourist tax, when the city requires it, is calculated by the engine "
            "and always shown in the total before you pay: the total includes stay "
            "+ tax. No surprise extras afterwards.")
        return self._out("tassa", risposta, "motore")

    def _cancellazione_home(self, it: bool) -> Dict[str, Any]:
        risposta = (
            "La politica di cancellazione e il rimborso sono mostrati al checkout, "
            "PRIMA di pagare, cosi' sai sempre a cosa vai incontro. Quello che ti "
            "spetta torna sul mezzo con cui hai pagato." if it else
            "The cancellation policy and refund are shown at checkout, BEFORE you "
            "pay, so you always know where you stand. What you are owed goes back "
            "to the method you paid with.")
        return self._out("cancellazione", risposta, "policy")

    def _prezzo(self, slug: str, ctx: Dict[str, Any], it: bool) -> Dict[str, Any]:
        ci, co = ctx.get("check_in"), ctx.get("check_out")
        if not (isinstance(slug, str) and slug.strip()):
            # SENZA ALLOGGIO il desk non INDOVINA: indica la strada (provato dalla Home,
            # 2026-09-19: rispondeva "non disponibile" a chi chiedeva un prezzo prima di
            # aprire una scheda -- un no falso al cliente che stava chiedendo).
            return self._out("prezzo",
                             "Apri la scheda di un alloggio e riprova: ti dico il prezzo "
                             "firmato per le tue date." if it else
                             "Open a listing first and ask again: I'll give you the signed "
                             "price for your dates.", "richiesta_dati")
        if not (ci and co):
            return self._out("prezzo", "Indica le date (check-in e check-out) per il prezzo."
                             if it else "Tell me your dates for a price.", "richiesta_dati")
        if self._con is None:
            return self._out("prezzo", "Prezzo non disponibile ora." if it else
                             "Price unavailable.", "nessun_concierge")
        r = self._con.quota({"alloggio_id": slug, "check_in": ci, "check_out": co,
                             "party": ctx.get("party", 1)})
        corpo = getattr(r, "corpo", {})
        if getattr(r, "status", 0) == 200 and isinstance(corpo, dict):
            cents = int(corpo.get("prezzo_guest_cents", 0))
            # "Totale" deve essere il totale VERO: soggiorno + tassa di soggiorno
            # (`totale_cents` di fase59). Mostrando `prezzo_guest_cents` il chatbot
            # annunciava un prezzo piu' BASSO di quello che l'ospite paga davvero
            # (300,00 invece di 310,00 su un annuncio con tassa): un testo che mente
            # sui soldi. Ripiego sul soggiorno se il campo manca (concierge vecchi).
            tot = corpo.get("totale_cents")
            tot = int(tot) if isinstance(tot, int) and not isinstance(tot, bool) else cents
            val = corpo.get("valuta", "EUR")
            # PREZZO DAL CORE (firmato), mai inventato dall'IA
            # ENTRAMBI i rami con un solo segnaposto: l'importo arriva gia' scritto
            # nella valuta giusta. (Avevo sostituito solo l'inglese: quello italiano
            # restava con tre segnaposto e sollevava TypeError.)
            txt = ("Totale %s (preventivo firmato)." if it else
                   "Total %s (signed quote).") % _importo_chat(tot, val)
            return {"intento": "prezzo", "risposta": txt, "fonte": "concierge",
                    "quote_token": corpo.get("quote_token"),
                    "prezzo_guest_cents": cents, "totale_cents": tot}
        return self._out("prezzo", "Non disponibile per quelle date." if it else
                         "Not available for those dates.", "concierge")

    def _disponibilita(self, slug: str, ctx: Dict[str, Any], it: bool) -> Dict[str, Any]:
        ci, co = ctx.get("check_in"), ctx.get("check_out")
        if not (ci and co and self._con is not None):
            return self._out("disponibilita", "Indica le date." if it else "Tell me the dates.",
                             "richiesta_dati")
        r = self._con.quota({"alloggio_id": slug, "check_in": ci, "check_out": co})
        ok = getattr(r, "status", 0) == 200
        return self._out("disponibilita", ("Disponibile! " if ok else "Non disponibile per "
                         "quelle date.") if it else ("Available!" if ok else "Not available."),
                         "concierge")

    def _fallback(self, testo: str, it: bool) -> Dict[str, Any]:
        if self._llm is not None:
            try:
                risp = self._llm(testo)
                if isinstance(risp, str) and risp.strip():
                    return self._out("fallback", risp.strip(), "llm")
            except Exception:
                logger.warning("llm fallito (ISOLATO)", exc_info=True)
        return self._out("fallback", "Posso aiutarti su prezzo, disponibilità, servizi, "
                         "posizione e check-in. Per scrivere a noi: pagina Contatti, in fondo "
                         "al sito." if it else
                         "I can help with price, availability, amenities, location, check-in. "
                         "To write to us: Contact page, at the bottom of the site.",
                         "canned")

    @staticmethod
    def _out(intento: str, risposta: str, fonte: str) -> Dict[str, Any]:
        return {"intento": intento, "risposta": risposta, "fonte": fonte}


def crea_chatbot_guest(catalogo: Any = None, concierge: Any = None, *,
                       llm: Any = None, lingua: str = "it") -> ChatbotGuest:
    return ChatbotGuest(catalogo, concierge, llm=llm, lingua=lingua)
