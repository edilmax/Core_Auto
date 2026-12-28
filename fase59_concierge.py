"""
CORE_AUTO - Fase 59: Protocollo Concierge AI (booking AGENT-DISCOVERABLE).

La mossa che i colossi non hanno e, per struttura, non possono fare in fretta. Entro
il 2030 una quota enorme delle prenotazioni sara' fatta da AGENTI IA che agiscono per
conto del cliente (il cliente non naviga piu' un sito: dice "trovami una stanza a Roma
per 2 notti sotto 150€" e l'agente prenota). Le OTA espongono HTML pieno di dark-pattern,
pensato per occhi umani: ostile agli agenti. Noi esponiamo un PROTOCOLLO MACCHINA pulito,
deterministico, firmato. Questo e' il SEO del 2026-2030, ed e' a costo zero (e' contratto
sopra cio' che abbiamo gia': vetrina fase57 + inventario realtime fase58).

I 3 atti del protocollo (tutto JSON, niente HTML):
  1. SCOPRI  -> manifest delle capacita' + ricerca strutturata (l'agente "legge" cosa
     offriamo e con che regole; money_unit = centesimi interi).
  2. QUOTA   -> preventivo FERMO e FIRMATO: il CORE calcola il prezzo (in centesimi,
     netto host dall'inventario + commissione del CORE), lo firma HMAC con scadenza,
     e restituisce un TOKEN. L'agente NON puo' alterare il prezzo: e' dentro la firma.
  3. PRENOTA -> l'agente rimanda il token; il CORE ri-verifica firma+scadenza e blocca
     l'inventario in modo ATOMICO e IDEMPOTENTE (il token e' la idem-key).

PRINCIPIO FERREO (come fase17/40/45/49): il DENARO non si delega MAI all'IA. Qui e'
strutturale: l'agente puo' solo ECHEGGIARE un prezzo che il CORE ha gia' firmato; ogni
manomissione rompe l'HMAC -> rifiuto. La macchina dell'IA propone la ricerca; il CORE
decide, firma e incassa.

VINCITRICE DEL BENCHMARK (4 varianti x 10 stress, agenti ostili + concorrenza):
  V3 'quote firmata HMAC stateless + TTL + book che echo-verifica (token = idem-key)'.
    - corretta: il prezzo e' deciso dal CORE e immutabile (manomissione -> firma rotta);
    - sicura nel tempo: TTL -> un preventivo vecchio non e' onorato a un prezzo stantio;
    - idempotente: doppio book dello stesso token = una sola prenotazione;
    - STATELESS: nessuno stato server da potare, vale cross-worker (a differenza di V4
      'quote in tabella' che e' durevole ma stateful e va garbage-collected).
  Le altre perdono: V1 'agente passa il prezzo' viola la regola d'oro (IA tocca i soldi);
  V2 'ricalcola a book senza quote' espone una RACE (prezzo cambiato tra search e book ->
  l'agente conferma un prezzo diverso da quello mostrato al cliente).

DENARO: solo centesimi INTERI; float/bool/stringhe RIFIUTATI (fase56). Firma HMAC-SHA256
con stdlib (zero dipendenze). SOPRAVVIVENZA TOTALE: validatori BLINDATI (non sollevano
mai); inventario/pagamento iniettati e ISOLATI; giorno non caricato o prezzo 0 ->
non_quotabile (fail-closed); orologio iniettabile (test deterministici).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("core_auto.concierge")

MAX_CENTS = 1_000_000_00
PARTY_MAX = 50
PROTOCOLLO_VERSIONE = "1.0"


def _intero(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _stringa(v: Any, limite: int = 256) -> Optional[str]:
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or len(v) > limite:
        return None
    return v


@dataclass
class RispostaConcierge:
    status: int
    corpo: Dict[str, Any]


# ─────────────────────────────────────────────────────────────────────────────
def codice_prenotazione(riferimento: Any) -> str:
    """Codice prenotazione LEGGIBILE stile Booking, dal riferimento interno.
    Es. 'a5d660df6d99...' -> 'BVIP-A5D6-60DF'. Solo display (l'ID interno resta il riferimento);
    stesso codice per cliente e host. Fallback robusto se il riferimento è corto/strano."""
    pulito = "".join(c for c in str(riferimento) if c.isalnum()).upper()
    base = (pulito + "00000000")[:8]        # sempre almeno 8 caratteri
    return "BVIP-%s-%s" % (base[:4], base[4:8])


# Quote firmata (stateless): payload JSON -> base64url . HMAC
# ─────────────────────────────────────────────────────────────────────────────
class FirmaQuote:
    """Firma/verifica HMAC-SHA256 di un payload quote. Stateless e cross-worker."""

    def __init__(self, segreto: bytes) -> None:
        if not isinstance(segreto, (bytes, bytearray)) or len(segreto) < 16:
            raise ValueError("segreto HMAC troppo corto (>=16 byte)")
        self._segreto = bytes(segreto)

    def _mac(self, msg: bytes) -> str:
        return hmac.new(self._segreto, msg, hashlib.sha256).hexdigest()

    def impronta(self, valore: Any) -> str:
        """IMPRONTA IRREVERSIBILE e stabile di un valore (HMAC con la nostra chiave).
        Serve a RICONOSCERE un dato senza CONSERVARLO: dall'impronta non si risale al
        valore, e senza la chiave non se ne puo' nemmeno calcolare una uguale.
        Normalizza (spazi, maiuscole) perche' 'Mario@X.IT ' e 'mario@x.it' sono la stessa
        persona."""
        return self._mac(str(valore or "").strip().lower().encode("utf-8"))

    def pin_checkin(self, riferimento: Any) -> str:
        """PIN a 4 cifre per il check-in: deterministico (stesso per cliente e host) ma NON
        indovinabile (HMAC del riferimento col segreto di sistema). Come il PIN di Booking."""
        h = self._mac(("pin:" + str(riferimento)).encode("utf-8"))
        return str(int(h[:8], 16) % 10000).zfill(4)

    def codifica(self, dati: Dict[str, Any]) -> str:
        raw = json.dumps(dati, separators=(",", ":"), sort_keys=True).encode("utf-8")
        b64 = base64.urlsafe_b64encode(raw).decode("ascii")
        return b64 + "." + self._mac(b64.encode("ascii"))

    def decodifica(self, token: Any) -> Optional[Dict[str, Any]]:
        """Verifica la firma e ritorna il payload, o None se assente/manomesso."""
        if not isinstance(token, str) or token.count(".") != 1 or not token.isascii():
            return None                              # non ASCII: mai nostro (e qui sotto lancerebbe)
        b64, sig = token.split(".")
        atteso = self._mac(b64.encode("ascii"))
        if not hmac.compare_digest(sig, atteso):     # firma rotta -> manomissione
            return None
        try:
            raw = base64.urlsafe_b64decode(b64.encode("ascii"))
            dati = json.loads(raw.decode("utf-8"))
            return dati if isinstance(dati, dict) else None
        except (ValueError, TypeError, json.JSONDecodeError):
            return None


# ─────────────────────────────────────────────────────────────────────────────
# Protocollo
# ─────────────────────────────────────────────────────────────────────────────
class ProtocolloConcierge:
    """Composizione agent-first su vetrina (fase57) + inventario realtime (fase58).

    `inventario`: oggetto duck-typed con `disponibile(id,ci,co)`, `stato_giorno(id,g)`
    e `blocca(id,ci,co,idem_key=...)` (fase58 ChannelManager).
    `catalogo`: opzionale, con `cerca(criteri)`/`dettaglio(slug)` (fase57) per SCOPRI.
    `commissione`: callable iniettabile `netto_cents -> commissione_cents` (default 0).
    `link_pagamento`: callable opzionale e ISOLATO `dict -> url` (fase35/gateway)."""

    def __init__(self, inventario: Any, firma: FirmaQuote, *,
                 catalogo: Any = None,
                 commissione: Optional[Callable[[int], int]] = None,
                 commissione_alloggio: Optional[Callable[[int, str], int]] = None,
                 tassa_alloggio: Optional[Callable[..., int]] = None,
                 citta_alloggio: Optional[Callable[[str], Any]] = None,
                 tasso_cambio: Optional[Callable[[str, str], Any]] = None,
                 link_pagamento: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
                 ttl_quote_sec: int = 900, valuta: str = "EUR",
                 psp_bps: int = 0,
                 psp_bps_valuta_estera: int = 0,
                 psp_fisso_cents: int = 0,
                 credito_store: Any = None,
                 orologio: Optional[Callable[[], int]] = None) -> None:
        self._inv = inventario
        self._firma = firma
        self._cat = catalogo
        # SINGLE-USE del Credito Fondatore/Viaggio (fase167). None = nessun tracciamento
        # (comportamento storico). Con lo store: un credito gia' speso non sconta piu'.
        self._credito_store = credito_store
        self._commissione = commissione or (lambda netto: 0)
        self._commissione_all = commissione_alloggio   # host-aware: (netto, slug)->comm
        self._tassa_all = tassa_alloggio               # (slug, notti, ospiti, imponibile)->cents
        self._citta_all = citta_alloggio               # slug->citta' (il buono vale solo nella sua)
        # COSTO SERVIZIO PAGAMENTI (carta): a carico dell'HOST, dedotto dal suo incasso; l'ospite
        # paga sempre il prezzo pulito (0%). Copre la fee Stripe -> noi MAI in perdita. bps, cap 20%.
        self._psp_bps = max(0, min(2000, int(psp_bps))) if isinstance(psp_bps, int) \
            and not isinstance(psp_bps, bool) else 0
        # QUOTA FISSA per transazione. Stripe non prende una percentuale pura: prende
        # percentuale + 0,25 EUR a transazione. Senza questa riga eravamo SOTTO COSTO su
        # ogni prenotazione piccola con QUALUNQUE carta (sotto 16,66 EUR anche con la carta
        # europea piu' economica). Trovato dal fondatore il 2026-08-09 con un caso vero:
        # una stanza da 13 EUR. Misura e conti: `collaudi/conti_stripe.py`.
        self._psp_fisso = max(0, min(1000, int(psp_fisso_cents))) \
            if isinstance(psp_fisso_cents, int) and not isinstance(psp_fisso_cents, bool) else 0
        # VALUTA ESTERA. Il conto Stripe e' italiano e tiene SOLO euro (misurato il
        # 2026-08-09 sul conto vero: `country: IT`, `default_currency: eur`, nessun altro
        # saldo), quindi un annuncio prezzato in un'altra valuta viene per forza CONVERTITO
        # da Stripe, che aggiunge il 2%. Se non impostata si ricade sulla tariffa normale
        # (comportamento storico invariato per chi non la passa).
        _est = max(0, min(2000, int(psp_bps_valuta_estera))) \
            if isinstance(psp_bps_valuta_estera, int) \
            and not isinstance(psp_bps_valuta_estera, bool) else 0
        self._psp_bps_estera = _est or self._psp_bps
        self._tasso = tasso_cambio                     # (da, a)->tasso mid (solo display indicativo)
        self._link = link_pagamento
        self._ttl = max(60, int(ttl_quote_sec))
        self._valuta = valuta
        self._now = orologio or (lambda: int(time.time()))

    # ── ATTO 1: manifest (l'agente scopre le regole) ───────────────────────────
    def manifest(self) -> Dict[str, Any]:
        return {
            "protocollo": "core_auto.concierge",
            "versione": PROTOCOLLO_VERSIONE,
            "money_unit": "cents_integer",     # zero float: il denaro e' intero
            "valuta": self._valuta,
            "regole": {
                "il_prezzo_e_firmato_dal_core": True,
                "agente_non_puo_alterare_il_prezzo": True,
                "quote_ttl_sec": self._ttl,
                "idempotente": True,
            },
            "azioni": {
                "scopri": {"input": ["citta?", "prezzo_max_cents?", "capacita_min?",
                                     "servizi?", "check_in?", "check_out?"]},
                "quota": {"input": ["alloggio_id", "check_in", "check_out", "party?"],
                          "output": ["quote_token", "prezzo_guest_cents", "scade_a"]},
                "prenota": {"input": ["quote_token", "email", "ospite_nome?",
                                      "ospite_telefono?", "modo_pagamento?"],
                            "output": ["stato", "riferimento", "payment_url?"]},
            },
        }

    # ── ATTO 1: ricerca strutturata (machine-clean, niente HTML) ───────────────
    def scopri(self, criteri: Any) -> RispostaConcierge:
        if self._cat is None:
            return RispostaConcierge(501, {"errore": "discovery_non_disponibile"})
        if not isinstance(criteri, dict):
            return RispostaConcierge(400, {"errore": "payload_non_oggetto"})
        try:
            from fase57_vetrina import CriteriRicerca
            c = CriteriRicerca(
                citta=criteri.get("citta") or None,
                prezzo_min_cents=criteri.get("prezzo_min_cents")
                if _intero(criteri.get("prezzo_min_cents")) else None,
                prezzo_max_cents=criteri.get("prezzo_max_cents")
                if _intero(criteri.get("prezzo_max_cents")) else None,
                capacita_min=criteri.get("capacita_min")
                if _intero(criteri.get("capacita_min")) else None,
                servizi=tuple(s for s in (criteri.get("servizi") or ()) if isinstance(s, str)),
                ordine=criteri.get("ordine", "prezzo_asc"),
                limit=criteri.get("limit") if _intero(criteri.get("limit")) else 24,
                offset=criteri.get("offset") if _intero(criteri.get("offset")) else 0,
                check_in=criteri.get("check_in") or None,
                check_out=criteri.get("check_out") or None)
            res = self._cat.cerca(c)
            return RispostaConcierge(200, {"money_unit": "cents_integer", **res})
        except Exception:
            logger.error("scopri: eccezione ISOLATA", exc_info=True)
            return RispostaConcierge(503, {"errore": "service_unavailable"})

    # ── ATTO 2: preventivo firmato ─────────────────────────────────────────────
    def quota(self, richiesta: Any) -> RispostaConcierge:
        if not isinstance(richiesta, dict):
            return RispostaConcierge(400, {"errore": "payload_non_oggetto"})
        alloggio = _stringa(richiesta.get("alloggio_id"))
        if alloggio is None or "|" in alloggio:
            return RispostaConcierge(400, {"errore": "alloggio_id_non_valido"})
        ci = _stringa(richiesta.get("check_in"))
        co = _stringa(richiesta.get("check_out"))
        if ci is None or co is None:
            return RispostaConcierge(400, {"errore": "date_mancanti"})
        party = richiesta.get("party", 1)
        if not _intero(party) or not (1 <= party <= PARTY_MAX):
            return RispostaConcierge(400, {"errore": "party_non_valido"})
        # L'annuncio dev'essere PUBBLICATO: un annuncio sospeso/bozza NON e' vendibile (l'admin lo
        # sospende per frode/reclami/sicurezza). Senza questo controllo restava quotabile e
        # prenotabile con lo slug diretto (bug provato: la sospensione nascondeva dalla ricerca
        # ma non bloccava le vendite). `dettaglio` filtra stato='pubblicato' -> None = non vendibile.
        if not self._alloggio_vendibile(alloggio):
            return RispostaConcierge(404, {"errore": "alloggio_non_disponibile"})
        fonte = _stringa(richiesta.get("fonte")) or "marketplace"   # diretto | marketplace

        try:
            from fase58_channel_manager import notti
            elenco_notti = notti(ci, co)
            if elenco_notti is None:
                return RispostaConcierge(422, {"errore": "date_non_valide"})
            # IL PASSATO NON SI VENDE (2026-10-10, «autorizzato»): un arrivo si vende finche' il
            # suo giorno non e' finito NEL FUSO DELL'ALLOGGIO -- come Airbnb e i portali, passata
            # la mezzanotte il giorno prima non si prenota piu'. Prima un giorno passato rimasto
            # aperto a calendario si quotava e si prenotava. Guardie: `TestIlPassatoNonSiVende`.
            if self._now() >= self._fine_giorno_arrivo(alloggio, elenco_notti[0]):
                return RispostaConcierge(422, {"errore": "date_passate"})
            # Voce 408 (V6, 28/12): piu' persone dei posti della casa = niente prezzo. Prima si
            # pagava in cinque una casa da quattro, e lo si scopriva alla porta. Posti che non si
            # leggono: 503 come la valuta qui sotto, mai un preventivo a caso.
            posti = ((self._cat.dettaglio(alloggio) or {}).get("capacita")
                     if self._cat is not None else None)
            if _intero(posti) and party > posti:
                return RispostaConcierge(422, {"errore": "troppi_ospiti", "capacita": posti})
            if self._inv.disponibile(alloggio, ci, co) is not True:
                return RispostaConcierge(409, {"errore": "non_disponibile"})
            netto = 0
            for g in elenco_notti:
                stato = self._inv.stato_giorno(alloggio, g)
                p = stato.get("prezzo_netto_cents") if isinstance(stato, dict) else None
                if not _intero(p) or p <= 0:
                    return RispostaConcierge(422, {"errore": "non_quotabile"})
                netto += p
            # SCONTO NON-RIMBORSABILE (onesto, finanziato dall'HOST come Booking/Airbnb): se l'host
            # ha scelto 'non_rimborsabile', accetta -12% sul netto in cambio della CERTEZZA (nessun
            # rimborso) -> l'ospite paga meno; noi prendiamo comm sul netto scontato -> mai in perdita.
            netto_listino = netto
            # SCONTO SOGGIORNO LUNGO (l'HOST lo offre, come Airbnb/Booking): >=7 notti = sconto
            # settimana, >=28 = sconto mese (prevale). Applicato sul netto -> l'ospite paga meno,
            # l'host riempie più notti; la commissione è sul netto scontato (mai in perdita).
            # Moneta, sconto lungo, regola di cancellazione e tassa entrano nel PREZZO firmato: se
            # non si leggono l'errore sale e l'ospite riprova (503), mai un prezzo sbagliato (voci
            # 373, 375 e 377, «autorizzato» 27/12). La regola si legge UNA volta e viaggia nel
            # preventivo. LIKE-FOR-LIKE: si addebita nella valuta dell'host.
            valuta = self._valuta_alloggio(alloggio)
            sconto_lungo, politica = 0, ""
            if self._cat is not None:
                _ss, _sm = self._cat.sconto_lungo_di(alloggio)
                _nn = len(elenco_notti)
                # senza `_ss > 0` (2026-09-05, «autorizzato»): con lo sconto settimana a
                # zero `_bps` vale 0 e il ramo sotto non entra, come prima -- ma prima
                # quel confronto aveva un mutante che nessun test poteva distinguere.
                _bps = _sm if (_nn >= 28 and _sm > 0) else (_ss if _nn >= 7 else 0)
                # `max(_bps, 0)` e non `if _bps > 0` (2026-09-05, «autorizzato»): allo zero
                # i due rami davano lo stesso sconto (0) e un guasto nel confronto era
                # invisibile a ogni test; un bps negativo non alza mai il prezzo.
                sconto_lungo = netto_listino * max(_bps, 0) // 10000
                netto = netto_listino - sconto_lungo
                politica = self._cat.politica_cancellazione_di(alloggio)
            sconto_nr = 0
            if politica == "non_rimborsabile":
                sconto_nr = netto * 1200 // 10000        # 12% (sul netto già scontato lungo)
                netto = netto - sconto_nr
            try:
                comm = (self._commissione_all(netto, alloggio, fonte)
                        if self._commissione_all else self._commissione(netto))
            except Exception:
                comm = self._commissione(netto)
            if not _intero(comm) or comm < 0:
                comm = 0
            if comm > netto:
                comm = netto
            # MODELLO 0% OSPITE: l'ospite paga il PULITO; commissione DEDOTTA dall'host.
            netto_host = netto - comm
            # CREDITO DELL'OSPITE: lo paghiamo noi, l'host non ci rimette. Quanto vale lo decide
            # `_sconto_credito` (il buono di citta' anche oltre la commissione, voce 317 c).
            sconto, credito_id = self._sconto_credito(richiesta.get("credito_token"),
                                                      netto, comm, valuta, alloggio)
            guest = netto - sconto
            if guest <= 0 or guest > MAX_CENTS:
                return RispostaConcierge(422, {"errore": "prezzo_fuori_banda"})
            # TASSA DI SOGGIORNO (pass-through alla citta', mostrata PRIMA dell'acquisto).
            # Calcolata dalla regola dichiarata dall'host; nessuna regola -> 0 (mai inventare).
            tassa = 0
            if self._tassa_all:
                t = self._tassa_all(alloggio, notti=len(elenco_notti),
                                    ospiti=party, imponibile=netto)
                tassa = t if (_intero(t) and t >= 0) else 0
            totale = guest + tassa
            # COSTO SERVIZIO PAGAMENTI (carta): a carico dell'HOST, dedotto dal suo incasso.
            # Copre la fee Stripe sul TOTALE addebitato -> noi MAI in perdita. L'ospite paga
            # SEMPRE il prezzo pulito (0%): il totale non cambia, cambia solo il netto host.
            # La tariffa dipende dalla VALUTA DELL'ANNUNCIO: se non e' quella in cui
            # incassiamo, Stripe converte e aggiunge il 2%. E la quota fissa c'e' sempre.
            # (Prima era una percentuale SECCA: il perche' sta nel costruttore.)
            _psp = self._psp_bps if str(valuta).upper() == str(self._valuta).upper() \
                else self._psp_bps_estera
            costo_pagamento = (totale * _psp) // 10000 + (self._psp_fisso if totale > 0 else 0)
            # ⛔ VOCE 255 (4/11): la quota fissa e' in EURO (i testi legali: «piu' 0,25 EUR per
            # transazione»): su un annuncio in un'altra moneta si CONVERTE, e senza il tasso il
            # preventivo non si fa. La riga sopra resta IDENTICA (porta un'equivalenza dimostrata
            # in `collaudi/mutazione_prodotto.py`, ancorata al suo testo); qui la quota in euro si
            # sostituisce con quella convertita. A questa riga totale >= 1 (la stessa prova).
            fisso = self._fisso_nella_valuta(valuta)
            if fisso is None:
                return RispostaConcierge(503, {"errore": "cambio_non_disponibile",
                                               "riprova": True})
            costo_pagamento += fisso - self._psp_fisso
            # PREZZO NON SOSTENIBILE: se il costo carta supera quel che resta all'host
            # (prezzi da centesimi + tassa alta), NESSUNO deve rimetterci: il preventivo
            # viene rifiutato onestamente invece di far "sparire" la differenza a nostro
            # carico ("mai in perdita"). Con prezzi reali non scatta mai.
            if netto_host < costo_pagamento:
                return RispostaConcierge(422, {"errore": "prezzo_non_sostenibile"})
            netto_host = max(0, netto_host - costo_pagamento)
        except Exception:
            logger.error("quota: eccezione ISOLATA", exc_info=True)
            return RispostaConcierge(503, {"errore": "service_unavailable"})

        scade_a = self._now() + self._ttl
        payload = {
            "alloggio_id": alloggio, "check_in": ci, "check_out": co, "party": party,
            "prezzo_netto_cents": netto, "commissione_cents": comm,
            "prezzo_guest_cents": guest, "netto_host_cents": netto_host,
            "sconto_credito_cents": sconto,
            "credito_id": credito_id,        # firma del credito applicato: consumato al book (fase167)
            "sconto_non_rimborsabile_cents": sconto_nr, "prezzo_listino_cents": netto_listino,
            "sconto_soggiorno_lungo_cents": sconto_lungo,
            "tassa_soggiorno_cents": tassa, "totale_cents": totale,
            "costo_pagamento_cents": costo_pagamento,
            "fonte": fonte, "exp": scade_a, "valuta": valuta,
            "politica": politica,   # la regola con cui e' fatto QUESTO prezzo (voce 373)
            # nonce: ogni preventivo e' UNICO -> due clienti distinti per la stessa
            # stanza/date competono davvero (idem-key distinte); un retry dello stesso
            # token resta idempotente (stesso nonce -> stessa firma -> stessa idem-key).
            "nonce": secrets.token_hex(8),
        }
        token = self._firma.codifica(payload)
        # INDICATIVO (solo display): l'ospite vede ~la sua valuta, ma l'addebito resta in `valuta`
        v_osp = _stringa(richiesta.get("valuta_ospite"))
        tot_ind = self._converti_indicativo(valuta, v_osp, totale)
        return RispostaConcierge(200, {
            "quote_token": token,
            "alloggio_id": alloggio,
            "check_in": ci, "check_out": co, "party": party, "notti": len(elenco_notti),
            "prezzo_netto_cents": netto,        # prezzo di listino (lordo)
            "commissione_cents": comm,          # int (dedotta dall'host)
            "prezzo_guest_cents": guest,        # il soggiorno (pulito, 0% guest fee)
            "netto_host_cents": netto_host,     # l'host riceve QUESTO (gia' al netto del costo carta)
            "costo_pagamento_cents": costo_pagamento,  # costo carta a carico host (copre Stripe; ns 0 margine)
            "sconto_credito_cents": sconto,     # credito fondatore applicato (da nostra commissione)
            "sconto_non_rimborsabile_cents": sconto_nr,   # -12% se non-rimborsabile (finanziato host)
            "sconto_soggiorno_lungo_cents": sconto_lungo, # sconto settimana/mese (offerto dall'host)
            "prezzo_listino_cents": netto_listino,        # prezzo pieno (per mostrare il risparmio)
            "tassa_soggiorno_cents": tassa,     # tassa citta' (pass-through, voce separata visibile)
            "totale_cents": totale,             # quello che l'ospite paga DAVVERO = soggiorno + tassa
            "fonte": fonte,
            "politica_cancellazione": politica,  # la stessa firmata nel token: vale per il rimborso
            "valuta": valuta,                   # valuta dell'ADDEBITO (like-for-like)
            "valuta_indicativa": (v_osp if tot_ind else ""),
            "totale_indicativo_cents": tot_ind,  # display ~valuta ospite (la sua banca converte)
            "scade_a": scade_a,
            "money_unit": "cents_integer",
        })

    def _converti_indicativo(self, da: str, a: Any, importo: int) -> int:
        """Stima indicativa nella valuta dell'ospite (tasso MID, nessun markup occulto). Solo
        display: l'addebito resta in `da`. 0 se manca il tasso o la valuta e' la stessa.

        SCALA (bug corretto 2026-07-28, test_profondo_valute): `importo` e il valore
        restituito sono UNITA' MINORI di due valute che possono avere esponenti diversi,
        mentre il tasso mid e' espresso in unita' MAGGIORI (1 EUR = 160 JPY). Moltiplicare
        e basta produceva un errore di scala di 10/100/1000 volte sulla riga "≈ nella tua
        moneta": ¥36.800 mostrati come "2,30 EUR", 412,00 EUR mostrati come "¥6.592.000".
        Il fattore 10^(esponente_destinazione - esponente_origine) rimette la stima nelle
        unita' minori giuste (che sono quelle che il browser divide per 10^esponente).
        Decimal e HALF_UP: niente float sul denaro, nemmeno quando e' solo da mostrare."""
        if not (self._tasso and isinstance(a, str) and a and a != da and _intero(importo)):
            return 0
        try:
            tasso = self._tasso(da, a)
            if tasso is None:
                return 0
            from decimal import ROUND_HALF_UP, Decimal
            from fase99_multicurrency import esponente
            scala = Decimal(10) ** (esponente(a) - esponente(da))
            val = int((Decimal(importo) * Decimal(str(tasso)) * scala)
                      .quantize(Decimal(1), rounding=ROUND_HALF_UP))
            return val if 0 < val <= MAX_CENTS else 0
        except Exception:
            return 0

    def _fisso_nella_valuta(self, valuta: Any) -> Optional[int]:
        """La quota fissa (unita' minori della moneta della piattaforma, l'euro) nella moneta
        dell'annuncio, arrotondata IN SU: mai sotto il costo di Stripe. Stessa moneta o quota
        zero -> invariata. Senza fornitore di cambi (sviluppo e prove: chiave OXR assente) ->
        invariata; in produzione la chiave c'e' (letta il 4/11). Con il fornitore ma senza un
        tasso valido -> None, e il preventivo non si fa (voce 255). Stessa SCALA della stima
        qui sopra: il tasso e' in unita' MAGGIORI, la quota in unita' minori."""
        if not self._psp_fisso or str(valuta).upper() == str(self._valuta).upper():
            return self._psp_fisso
        if not self._tasso:
            return self._psp_fisso
        try:
            from decimal import ROUND_CEILING, Decimal
            from fase99_multicurrency import esponente
            tasso = Decimal(str(self._tasso(self._valuta, str(valuta).upper())))
            if not tasso > 0:
                return None
            scala = Decimal(10) ** (esponente(valuta) - esponente(self._valuta))
            # in su e con un tasso > 0: vale almeno 1. Una quota assurda (tasso sbagliato) la
            # ferma il controllo «prezzo_non_sostenibile» poco sotto, nel preventivo.
            return int((Decimal(self._psp_fisso) * tasso * scala)
                       .quantize(Decimal(1), rounding=ROUND_CEILING))
        except Exception:
            return None

    def _alloggio_vendibile(self, slug: Any) -> bool:
        """True se l'annuncio e' PUBBLICATO (vendibile). Sospeso/bozza/inesistente -> False.
        `dettaglio` filtra stato='pubblicato'. Senza catalogo (concierge stand-alone) -> True
        (nessuno stato da controllare); catalogo in errore -> True (fail-open, l'inventario resta
        la guardia: non bloccare TUTTE le prenotazioni per un errore transitorio del catalogo)."""
        if self._cat is None:
            return True
        try:
            return self._cat.dettaglio(slug) is not None
        except Exception:
            return True

    def _valuta_alloggio(self, slug: Any) -> str:
        """LIKE-FOR-LIKE: valuta dell'annuncio (l'host prezza in X -> ospite paga X -> host
        incassa X -> commissione X). Nessuna conversione forzata = ZERO rischio cambio per noi.
        Se l'annuncio non si legge l'errore sale e l'ospite riprova (voce 377, «autorizzato»
        27/12): prima usciva la moneta della piattaforma con lo stesso numero, yen come euro."""
        if self._cat is not None:
            v = self._cat.dettaglio(slug).get("valuta")
            if isinstance(v, str) and 1 <= len(v) <= 8:
                return v
        return self._valuta

    def _fine_giorno_arrivo(self, slug: Any, arrivo: str) -> int:
        """L'istante (secondi) in cui finisce il giorno d'arrivo nel fuso dell'alloggio. Fuso
        ignoto o inutilizzabile, o catalogo in avaria -> la mezzanotte UTC, lo stesso ripiego
        della cancellazione: il passato resta escluso, e un guasto del catalogo non ferma tutte
        le vendite (la stessa scelta di `_alloggio_vendibile`)."""
        import datetime as _dt
        from fase187_fuso_orario import mezzanotte_locale
        fuso = ""
        try:
            d = self._cat.dettaglio(slug) if self._cat is not None else None
            fuso = d.get("fuso", "") if isinstance(d, dict) else ""
        except Exception:
            logger.warning("fuso dell'alloggio non letto: ripiego sulla mezzanotte UTC",
                           exc_info=True)
        dopo = _dt.date.fromisoformat(arrivo) + _dt.timedelta(days=1)
        fine = mezzanotte_locale(dopo.isoformat(), fuso)
        if fine is None:
            fine = int(_dt.datetime(dopo.year, dopo.month, dopo.day,
                                    tzinfo=_dt.timezone.utc).timestamp())
        return fine

    def _sconto_credito(self, token: Any, netto: int, comm: int,
                        valuta: str = "EUR", alloggio: str = "") -> Tuple[int, str]:
        """Sconto dell'ospite, pagato da noi: verifica il token firmato. Il buono di una citta'
        (fase158) vale intero, solo li' e dal minimo in su; ogni altro credito vale al MASSIMO
        quanto la nostra commissione puo' assorbire restando sopra i costi (Stripe MISURATO il 2026-08-09
        sull'API vera: 3,25% + 0,25 EUR sulla carta peggiore, +2% se converte -- il vecchio
        commento diceva ~2,9% + 0,25, che era una stima e per difetto).
        Non falsificabile, non scaduto. Se non c'e' margine -> 0 (mai in perdita).
        SINGLE-USE (fase167): un credito GIA' SPESO non sconta piu' (`usato`). Ritorna
        (sconto, credito_id) dove credito_id = firma del token (per consumarlo al book)."""
        if not (isinstance(token, str) and token):
            return 0, ""
        try:
            v = self._firma.decodifica(token)
            if not isinstance(v, dict) or v.get("tipo") != "credito_fondatore":
                return 0, ""
            exp = v.get("exp")
            if not (isinstance(exp, int) and not isinstance(exp, bool) and exp >= self._now()):
                return 0, ""
            credito_id = token.rsplit(".", 1)[-1]        # firma HMAC = id univoco del credito
            # SINGLE-USE: se lo store dice "gia' usato", niente sconto (fail-open: un errore
            # dello store NON toglie lo sconto a un credito legittimo).
            if self._credito_store is not None:
                try:
                    if self._credito_store.usato(credito_id):
                        return 0, ""
                except Exception:
                    logger.warning("credito single-use: check ISOLATO fallito", exc_info=True)
            # LIKE-FOR-LIKE anche sul credito: i "cents" del credito sono unita' minori
            # della SUA valuta (legacy senza campo = EUR). Su un annuncio in ALTRA valuta
            # lo sconto e' 0: senza questa guardia €5 diventavano ¥500 (≈€3) e un credito
            # nato da una penale in valuta debole si spendeva come €50 su un annuncio EUR
            # (leak di valore cross-valuta, farmabile). Onesto e conservativo: mai FX.
            cv_val = str(v.get("valuta") or "EUR").upper()
            if cv_val != str(valuta or "EUR").upper():
                return 0, ""
            cr = v.get("credito_cents", 0)
            cr = cr if (_intero(cr) and cr > 0) else 0
            # IL BUONO DELLA LISTA D'ATTESA porta la sua citta' (fase158): voce 317 (c), deciso dal
            # fondatore il 25/12/2026. Intero dal minimo in su e solo li', anche se la commissione
            # dell'host e' zero: lo paga la tariffa tecnica. Mai piu' del buono di oggi, che e'
            # quello su cui il minimo e' calcolato. Il Credito Viaggio non ha citta' e resta
            # sotto il pavimento qui sotto.
            citta = v.get("citta")
            if citta:
                from fase158_domanda import (CREDITO_FONDATORE_CENTS, MINIMO_CREDITO_CENTS,
                                             chiave_citta)
                sua = self._citta_all(alloggio) if self._citta_all else ""
                if netto < MINIMO_CREDITO_CENTS or chiave_citta(sua) != citta:
                    return 0, credito_id
                return min(cr, CREDITO_FONDATORE_CENTS), credito_id
            # Costo Stripe MISURATO il 2026-08-09 sull'API vera (chiave di prova, 120
            # addebiti): 3,25% + 0,25 EUR sulla carta peggiore, +2% quando il conto deve
            # CONVERTIRE (e' italiano e tiene solo euro). Qui c'era `290` -- 2,9%, una
            # stima per difetto rimasta indietro mentre il commento della funzione, tre
            # righe sopra, dichiarava gia' la cifra giusta. Su 1000 EUR in valuta estera
            # il pavimento lasciava passare 21,50 EUR piu' del suo stesso limite.
            _bps = 325 if str(valuta or "EUR").upper() == str(self._valuta).upper() else 525
            costo = netto * _bps // 10000 + 25 + 200     # + buffer prudenziale di 2 EUR
            margine_disponibile = max(0, comm - costo)   # quanto possiamo regalare senza perdere
            return max(0, min(cr, margine_disponibile)), credito_id
        except Exception:
            logger.warning("BUONO | codice: sconto_non_calcolato | messaggio: preventivo senza "
                           "sconto, il buono resta spendibile (ISOLATO)", exc_info=True)
            return 0, ""

    # ── ATTO 3: prenotazione (verifica firma -> blocco atomico idempotente) ────
    def prenota(self, payload: Any) -> RispostaConcierge:
        if not isinstance(payload, dict):
            return RispostaConcierge(400, {"errore": "payload_non_oggetto"})
        token = payload.get("quote_token")
        dati = self._firma.decodifica(token)
        if dati is None:
            return RispostaConcierge(400, {"errore": "quote_non_valida"})  # firma rotta
        if not _intero(dati.get("exp")) or dati["exp"] < self._now():
            return RispostaConcierge(410, {"errore": "quote_scaduta"})
        email = _stringa(payload.get("email"))
        if email is None or "@" not in email:
            return RispostaConcierge(400, {"errore": "email_non_valida"})

        alloggio = dati.get("alloggio_id")
        ci, co = dati.get("check_in"), dati.get("check_out")
        guest = dati.get("prezzo_guest_cents")
        if not (isinstance(alloggio, str) and isinstance(ci, str) and isinstance(co, str)
                and _intero(guest)):
            return RispostaConcierge(400, {"errore": "quote_corrotta"})
        # difesa in profondita': se l'annuncio e' stato SOSPESO tra il preventivo e il book
        # (finestra TTL ~15min), non si prenota comunque un annuncio non vendibile.
        if not self._alloggio_vendibile(alloggio):
            return RispostaConcierge(404, {"errore": "alloggio_non_disponibile"})

        # idem-key = firma del token: doppio book dello stesso token -> una prenotazione
        idem = token.split(".")[-1]
        try:
            esito = self._inv.blocca(alloggio, ci, co, idem_key=idem, origine="concierge")
        except Exception:
            logger.error("prenota: blocco ISOLATO fallito", exc_info=True)
            return RispostaConcierge(503, {"errore": "service_unavailable"})

        if not getattr(esito, "ok", False):
            motivo = getattr(esito, "motivo", "errore")
            status = 409 if motivo in ("pieno", "chiuso", "min_notti",
                                       "giorno_non_caricato") else 422
            return RispostaConcierge(status, {"stato": "rifiutata", "motivo": motivo})

        riferimento = idem[:24]
        # l'ospite paga il TOTALE (soggiorno + tassa di soggiorno) -> la tassa viene incassata
        totale_charge = dati.get("totale_cents")
        totale_charge = totale_charge if _intero(totale_charge) and totale_charge > 0 else guest
        # g10 (30/11, «autorizzato»): al DOPPIO CLIC (stessa idem-key, `idempotente`) la pagina e'
        # quella del primo clic, salvata col blocco: fase83 ridà quella, o risponde 409, e la pagina
        # rifatta qui la chiudeva subito -- due chiamate a Stripe a ogni clic, fuori dal tetto
        # anti-abuso. Col pagamento configurato il doppio clic non ne chiede piu' e lo dice
        # (`pagina_non_rifatta`). Guardia: test_fase59_concierge.TestG10IlDoppioClicNonRifaLaPagina
        # e test_fase83_server.TestUnPreventivoDaUnaSolaPaginaDiPagamento (`test_g10_*`).
        non_rifare = self._link is not None and bool(getattr(esito, "idempotente", False))
        payment_url, stripe_cs = (None, "") if non_rifare else self._link_isolato({
            "alloggio_id": alloggio, "check_in": ci, "check_out": co, "email": email,
            "prezzo_guest_cents": guest, "totale_cents": totale_charge,
            "valuta": dati.get("valuta", self._valuta),   # like-for-like: si addebita nella valuta dell'annuncio
            "riferimento": riferimento})
        # 🔴 FAIL-SAFE «STRIPE GIU' = SOGGIORNO GRATIS» (difetto ALTO trovato 2026-07-29 dalla
        # campagna di livello 2 e PROVATO sul disco). Se il pagamento e' CONFIGURATO
        # (self._link is not None) ma il link NON e' stato creato, l'unica causa e' un guasto
        # del gateway: confermare lo stesso significava consegnare voucher + PIN validi, tenere
        # le date bloccate e NON chiedere mai un centesimo — con la tabella dei pendenti vuota,
        # quindi nessuno sweeper che liberi la stanza e nessun appiglio per la riconciliazione.
        # Camera fuori mercato + ospite con voucher valido + incasso zero + zero traccia.
        # Si RILASCIA il blocco appena preso e si risponde 503: e' esattamente il fail-safe che
        # il ramo su-richiesta (fase83 approvazione host) ha gia'. Il modo diretto SENZA Stripe
        # configurato (self._link is None) resta legittimo e invariato.
        if self._link is not None and not payment_url and not non_rifare:
            # F2 (11/11): al DOPPIO CLIC il blocco e' quello della PRIMA prenotazione, ancora in
            # attesa con la sua pagina pagabile: liberarlo rimetteva in vendita una stanza che
            # l'ospite puo' ancora pagare (doppia prenotazione). Si libera solo un blocco NUOVO,
            # e qui lo e' sempre: col pagamento configurato il doppio clic non arriva (g10).
            try:
                self._inv.rilascia(alloggio, ci, co, idem_key=idem)   # stanza subito vendibile
            except Exception:
                logger.error("prenota: rilascio dopo link fallito ISOLATO", exc_info=True)
            logger.error("PRENOTAZIONE RIFIUTATA: gateway di pagamento irraggiungibile "
                         "(riferimento %s, alloggio %s): nessuna conferma senza pagamento",
                         riferimento, alloggio)
            return RispostaConcierge(503, {"errore": "pagamento_non_disponibile",
                                           "riprova": True})
        corpo: Dict[str, Any] = {
            "stato": "confermata",
            "riferimento": riferimento,
            "alloggio_id": alloggio, "check_in": ci, "check_out": co,
            "prezzo_guest_cents": guest,         # int (quello firmato, immutabile)
            "netto_host_cents": dati.get("netto_host_cents", guest),   # l'host riceve QUESTO
            "commissione_cents": dati.get("commissione_cents", 0),     # per scalare il credito referral
            "tassa_soggiorno_cents": dati.get("tassa_soggiorno_cents", 0),
            "totale_cents": dati.get("totale_cents", guest),   # soggiorno + tassa
            # costo carta (Stripe) a carico host: SENZA questo nel record, il breakdown non torna
            # (totale != netto_host + comm + tassa) e la contabilita' non riconcilia. Il denaro era
            # gia' corretto nel flusso (dedotto dal netto host), ma il RECORD dev'essere completo.
            "costo_pagamento_cents": dati.get("costo_pagamento_cents", 0),
            "valuta": dati.get("valuta", self._valuta),
            "sconto_credito_cents": dati.get("sconto_credito_cents", 0),   # per il consumo fase167
            "credito_id": dati.get("credito_id", ""),          # credito da consumare alla finalizzazione
            "politica_cancellazione": dati.get("politica", ""),   # firmata nel preventivo (voce 373)
            "idempotente": bool(getattr(esito, "idempotente", False)),
            "money_unit": "cents_integer",
        }
        if payment_url:
            corpo["payment_url"] = payment_url
        if stripe_cs:
            corpo["stripe_cs"] = stripe_cs    # lo spazzino chiude QUESTA pagina (fase83)
        if non_rifare:
            # g10: la pagina e' quella del primo clic, e senza pagina non e' «confermata»
            corpo["pagina_non_rifatta"] = True
            corpo["stato"] = "gia_in_corso"
        return RispostaConcierge(201, corpo)

    # ── tool agent-facing aggiuntivi (read-only, deterministici) ───────────────
    def dettaglio(self, richiesta: Any) -> RispostaConcierge:
        """Scheda completa di un alloggio (per l'agente esterno). Read-only."""
        if not isinstance(richiesta, dict):
            return RispostaConcierge(400, {"errore": "payload_non_oggetto"})
        if self._cat is None:
            return RispostaConcierge(501, {"errore": "catalogo_non_disponibile"})
        slug = _stringa(richiesta.get("alloggio_id"))
        if slug is None:
            return RispostaConcierge(400, {"errore": "alloggio_id_non_valido"})
        try:
            d = self._cat.dettaglio(slug)
        except Exception:
            logger.error("dettaglio: eccezione ISOLATA", exc_info=True)
            return RispostaConcierge(503, {"errore": "service_unavailable"})
        if d is None:
            return RispostaConcierge(404, {"errore": "not_found"})
        return RispostaConcierge(200, {"money_unit": "cents_integer", **d})

    def lingue(self, richiesta: Any = None) -> RispostaConcierge:
        """Lingue supportate (l'agente sa che puo' localizzare l'offerta)."""
        from fase61_localizzazione import LINGUE_SUPPORTATE
        return RispostaConcierge(200, {"lingue": list(LINGUE_SUPPORTATE)})

    def confronto(self, richiesta: Any) -> RispostaConcierge:
        """Confronto noi-vs-OTA (fase69) per aiutare un agente a convincere un host.
        Read-only, denaro in centesimi interi, nessun effetto."""
        if not isinstance(richiesta, dict):
            return RispostaConcierge(400, {"errore": "payload_non_oggetto"})
        from fase69_trasparenza import confronta_piattaforma
        prezzo = richiesta.get("prezzo_cents")
        if not _intero(prezzo) or prezzo <= 0:
            return RispostaConcierge(400, {"errore": "prezzo_non_valido"})
        ota = richiesta.get("ota", "booking")
        ota = ota if isinstance(ota, str) else "booking"
        return RispostaConcierge(200, confronta_piattaforma(prezzo, ota).as_dict())

    def _link_isolato(self, dati: Dict[str, Any]) -> Tuple[Optional[str], str]:
        """(indirizzo, numero della pagina). Il link puo' tornare l'indirizzo da solo (gateway
        vecchi) o {'url', 'id'} (fase85 `crea_sessione`): il numero vuoto vuol dire «non so
        quale pagina chiudere»."""
        if self._link is None:
            return None, ""
        try:
            r = self._link(dati)
            url, cs = (r.get("url"), r.get("id")) if isinstance(r, dict) else (r, "")
            if not (isinstance(url, str) and url):
                return None, ""
            return url, cs if isinstance(cs, str) else ""
        except Exception:
            logger.warning("link pagamento fallito (ignorato)", exc_info=True)
            return None, ""


def crea_protocollo(inventario: Any, segreto: bytes, **kw: Any) -> ProtocolloConcierge:
    return ProtocolloConcierge(inventario, FirmaQuote(segreto), **kw)


# ─────────────────────────────────────────────────────────────────────────────
# Rotte agent-discoverable (import lazy)
# ─────────────────────────────────────────────────────────────────────────────
def registra_concierge(target: Any, proto: ProtocolloConcierge, *,
                       base: str = "/concierge") -> None:
    from flask import request, jsonify

    @target.route(base + "/manifest", methods=["GET"], endpoint="concierge_manifest")
    def _manifest() -> Any:
        return jsonify(proto.manifest()), 200

    @target.route(base + "/search", methods=["POST"], endpoint="concierge_search")
    def _search() -> Any:
        r = proto.scopri(request.get_json(silent=True))
        return jsonify(r.corpo), r.status

    @target.route(base + "/quote", methods=["POST"], endpoint="concierge_quote")
    def _quote() -> Any:
        r = proto.quota(request.get_json(silent=True))
        return jsonify(r.corpo), r.status

    @target.route(base + "/book", methods=["POST"], endpoint="concierge_book")
    def _book() -> Any:
        r = proto.prenota(request.get_json(silent=True))
        return jsonify(r.corpo), r.status
