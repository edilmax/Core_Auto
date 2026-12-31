"""
CORE_AUTO - Fase 101: Stripe Connect split-all'origine (Modulo 3 - tutela forfettario).

Lo split avviene NEL gateway al checkout: il 90% (netto host) va DIRETTO al conto connesso
dell'host (destination charge), solo la nostra commissione (application_fee) resta a noi →
legalmente solo il 10% è nostro fatturato (intermediario puro, soglia 85k tutelata).
ZERO dipendenze (REST via urllib stdlib). GATED da STRIPE_SECRET_KEY + host_account.
`fetch` iniettabile → test senza rete. ISOLATO: errore → None, mai solleva.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

from fase85_pagamenti_stripe import (_e_non_partita, _esito_sconosciuto, _in_breve,
                                     _motivo_errore)

logger = logging.getLogger("core_auto.stripe_connect")

STRIPE_URL = "https://api.stripe.com/v1/checkout/sessions"


def _intero_pos(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _tornato_tutto(t: Dict[str, Any]) -> bool:
    """CR2b (13/12): il bonifico e' tornato indietro TUTTO. Stripe: `reversed` «Whether the
    transfer has been fully reversed. If the transfer is only partially reversed, this attribute
    will still be false» (docs.stripe.com/api/transfers/object, letta il 13/12/2026); e in piu'
    stornato quanto l'importo."""
    return bool(t.get("reversed") is True and _intero_pos(t.get("amount_reversed"))
                and t.get("amount_reversed") == t.get("amount"))


def _importo_per_registro(minori: int, valuta: str) -> str:
    """r2 (23/10/2026, «autorizzato»): il registro scrive «87.00 EUR», non «8700 eur» -- chi
    legge le unita' minori come euro paga cento volte tanto. Con l'esponente vero della valuta
    (fase99: JPY 0, BHD 3). Una riga d'errore non solleva mai: valuta illeggibile -> le unita'
    minori, dette per nome."""
    try:
        from fase99_multicurrency import Denaro
        return Denaro(minori, str(valuta).upper()).formatta()
    except (TypeError, ValueError):
        return "%r unita' minori di %r" % (minori, valuta)


def costruisci_params(prezzo_guest_cents: Any, application_fee_cents: Any,
                      host_account: str, *, valuta: str = "eur",
                      riferimento: str = "", success_url: str = "",
                      cancel_url: str = "") -> Optional[Dict[str, str]]:
    """Params Checkout con destination charge: il lordo va al conto host, l'application_fee
    (nostra commissione) resta a noi. None se importi invalidi o fee >= lordo."""
    if not (_intero_pos(prezzo_guest_cents) and host_account):
        return None
    fee = application_fee_cents if isinstance(application_fee_cents, int) and \
        not isinstance(application_fee_cents, bool) else -1
    if fee < 0 or fee >= prezzo_guest_cents:
        return None
    return {
        "mode": "payment",
        "success_url": success_url or "https://bookinvip.com/grazie.html",
        "cancel_url": cancel_url or "https://bookinvip.com/annullato.html",
        "line_items[0][price_data][currency]": (valuta or "eur").lower(),
        "line_items[0][price_data][product_data][name]": "BookinVIP %s" % (riferimento or ""),
        "line_items[0][price_data][unit_amount]": str(prezzo_guest_cents),
        "line_items[0][quantity]": "1",
        "payment_intent_data[application_fee_amount]": str(fee),
        "payment_intent_data[transfer_data][destination]": str(host_account),
        "client_reference_id": str(riferimento or ""),
    }


class ProviderStripeConnect:
    """Crea una Checkout Session con split-all'origine verso il conto connesso dell'host."""

    def __init__(self, secret_key: str, *, success_url: str = "", cancel_url: str = "",
                 valuta: str = "eur",
                 fetch: Optional[Callable[[str, bytes, Dict[str, str]], Dict[str, Any]]]
                 = None) -> None:
        self._key = secret_key or ""
        self._ok = success_url
        self._ko = cancel_url
        self._valuta = (valuta or "eur").lower()
        self._fetch = fetch or self._fetch_reale

    def crea_link(self, dati: Dict[str, Any]) -> Optional[str]:
        """dati: prezzo_guest_cents, commissione_cents, host_account, riferimento, valuta."""
        try:
            if not self._key or not isinstance(dati, dict):
                return None
            params = costruisci_params(
                dati.get("prezzo_guest_cents"), dati.get("commissione_cents"),
                str(dati.get("host_account", "")),
                valuta=dati.get("valuta", self._valuta),
                riferimento=str(dati.get("riferimento", "")),
                success_url=self._ok, cancel_url=self._ko)
            if params is None:
                return None
            body = urllib.parse.urlencode(params).encode()
            headers = {"Authorization": "Bearer " + self._key,
                       "Content-Type": "application/x-www-form-urlencoded"}
            r = self._fetch(STRIPE_URL, body, headers)
            return r.get("url") if isinstance(r, dict) else None
        except Exception:
            logger.warning("StripeConnect.crea_link fallita (ISOLATA)", exc_info=True)
            return None

    def _fetch_reale(self, url: str, body: bytes,
                     headers: Dict[str, str]) -> Dict[str, Any]:  # pragma: no cover
        import urllib.request
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())


def crea_provider_stripe_connect(secret_key: Optional[str], *, success_url: str = "",
                                 cancel_url: str = "", valuta: str = "eur",
                                 fetch: Any = None) -> Optional[ProviderStripeConnect]:
    if not secret_key:
        return None
    return ProviderStripeConnect(secret_key, success_url=success_url,
                                 cancel_url=cancel_url, valuta=valuta, fetch=fetch)


# ─────────────────────────────────────────────────────────────────────────────
# ProviderConnect — modello ESCROW del fondatore (charge alla piattaforma come oggi,
# TRANSFER all'host SOLO allo sblocco della garanzia: ok cliente / 24h di silenzio /
# esito controversia). Account Express con la piattaforma responsabile (vedi crea_account)
# + Account Link per l'onboarding. Transfer IDEMPOTENTE (Idempotency-Key per riferimento: mai doppi
# bonifici anche se il rilascio viene richiamato). GATED + fetch iniettabile + ISOLATO.
# ─────────────────────────────────────────────────────────────────────────────
class ProviderConnect:
    ACCOUNTS = "https://api.stripe.com/v1/accounts"
    LINKS = "https://api.stripe.com/v1/account_links"
    TRANSFERS = "https://api.stripe.com/v1/transfers"

    def __init__(self, secret_key: str, *,
                 fetch: Optional[Callable[[str, Optional[bytes], Dict[str, str]],
                                          Dict[str, Any]]]
                 = None, fetch_get: Optional[Callable[[str, Dict[str, str]],
                                                      Dict[str, Any]]] = None) -> None:
        self._key = secret_key or ""
        self._fetch = fetch or self._fetch_reale
        # Una rete FINTA iniettata serve anche le letture (senza corpo e' un GET, come in fase85):
        # altrimenti una prova che inietta solo `fetch` leggerebbe dalla rete VERA.
        self._fetch_get = fetch_get or (self._fetch_get_reale if fetch is None
                                        else (lambda url, headers: fetch(url, None, headers)))

    def _post(self, url: str, params: Dict[str, str], idem_key: str = "",
              esito: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            headers = {"Authorization": "Bearer " + self._key,
                       "Content-Type": "application/x-www-form-urlencoded"}
            if idem_key:
                headers["Idempotency-Key"] = idem_key
            body = urllib.parse.urlencode(params).encode()
            r = self._fetch(url, body, headers)
            return r if isinstance(r, dict) else None
        except Exception as e:
            # ⛔ IL MOTIVO STA NEL CORPO DELLA RISPOSTA, E LO BUTTAVAMO VIA (2026-08-08).
            #    Il fondatore premeva «Collega Stripe» e vedeva `stripe_non_disponibile`;
            #    nei registri restava solo «fallita». Stripe invece rispondeva:
            #    «You must complete your platform profile to use Connect...» -- cioe' ci
            #    diceva esattamente cosa fare. Costo del non leggerlo: 15 minuti per
            #    ritrovare una frase gia' scritta; per un host vero, che se ne va.
            #    REGOLA FERREA 9: di un servizio esterno si scrivono CODICE e MESSAGGIO.
            #    E il livello e' ERROR, non warning: `fase186:263` dichiara di leggere
            #    solo gli ERROR, quindi un warning qui e' un difetto invisibile.
            #    ⛔ E TUTTA LA LETTURA STA DENTRO UN `try`, COMPRESO IL `getattr`.
            #    Prima stava fuori, e il 2026-08-08 ha rotto l'isolamento: `getattr(e,
            #    "read", None)` NON protegge da un'eccezione sollevata dentro
            #    `__getattr__` (sopprime solo AttributeError), e su un HTTPError con
            #    `fp` chiuso e' uscito un `KeyError: 'file'`. Risultato: la diagnostica
            #    esplodeva MENTRE gestiva un'eccezione, e l'errore usciva da `_post`.
            #    L'ha preso `test_stripe_500_sul_transfer_non_solleva`, e a cascata la
            #    prova che il bonifico da fare a mano resti tracciato: un guasto di
            #    Stripe avrebbe potuto far perdere la traccia dei soldi dovuti a un host.
            #    UNA DIAGNOSTICA CHE PUO' SOLLEVARE E' PEGGIO DI NESSUNA DIAGNOSTICA.
            #    ⛔ DUE `try` SEPARATI, e nemmeno lo stato HTTP sta fuori. Alla prima
            #    correzione avevo protetto solo la lettura del corpo, e il
            #    `getattr(e, "code", "?")` dentro la riga di registro passava dallo
            #    STESSO `__getattr__` ostile: `KeyError: 'code'`, e l'errore usciva
            #    di nuovo. Qui NIENTE che tocchi l'oggetto dell'eccezione sta fuori
            #    da un `try`.
            if esito is not None:                 # PILASTRO ZERO: rifiuto, o esito sconosciuto?
                esito["sconosciuto"] = _esito_sconosciuto(e)
            tipo = codice = msg = ""
            stato = "?"
            try:
                stato = getattr(e, "code", stato)    # se manca resta "?", come prima
            except Exception:
                pass
            try:
                leggi = getattr(e, "read", None)
                if callable(leggi):
                    err = (json.loads(leggi().decode("utf-8", "replace") or "{}")
                           or {}).get("error", {})
                    tipo = str(err.get("type", ""))
                    codice = str(err.get("code", ""))
                    msg = str(err.get("message", ""))
            except Exception:
                pass                          # corpo illeggibile: resta il resto
            logger.error("Connect POST %s FALLITA: stato=%s tipo=%s codice=%s -- %s",
                         url, stato, tipo or "-", codice or "-",
                         msg or repr(e), exc_info=True)
            return None

    def crea_account(self, email: str = "") -> Optional[str]:
        """Crea l'account connesso dell'host: Dashboard Express, piattaforma responsabile delle
        perdite, capacita' di ricevere i bonifici. -> acct_... o None.
        ⛔ Niente `type` (busta 1, 2026-10-04): con la piattaforma responsabile Stripe rifiuta
        `custom` ed `express` col campo `type`, e lo `standard` (dashboard completa, perdite a
        Stripe) non e' compatibile con gli addebiti indiretti. Costi: REGISTRO, appendice R5."""
        if not self._key:
            return None
        params = {"controller[stripe_dashboard][type]": "express",
                  "controller[fees][payer]": "application",
                  "controller[losses][payments]": "application",
                  "capabilities[transfers][requested]": "true"}
        if isinstance(email, str) and "@" in email:
            params["email"] = email
        r = self._post(self.ACCOUNTS, params)
        acct = r.get("id") if r else None
        return acct if isinstance(acct, str) and acct.startswith("acct_") else None

    def link_onboarding(self, account_id: str, return_url: str,
                        refresh_url: str = "") -> Optional[str]:
        """Link (breve vita) dove l'host completa la registrazione Stripe."""
        if not (self._key and isinstance(account_id, str) and account_id):
            return None
        r = self._post(self.LINKS, {
            "account": account_id, "type": "account_onboarding",
            "return_url": return_url or "https://bookinvip.com/host.html",
            "refresh_url": refresh_url or return_url or "https://bookinvip.com/host.html"})
        url = r.get("url") if r else None
        return url if isinstance(url, str) and url.startswith("http") else None

    def stato_account(self, account_id: str) -> Dict[str, Any]:
        """{pronto: bool, ...}: pronto = puo' RICEVERE i bonifici (payouts_enabled)."""
        if not (self._key and isinstance(account_id, str) and account_id):
            return {"pronto": False}
        try:
            r = self._fetch_get(self.ACCOUNTS + "/" + urllib.parse.quote(account_id),
                                {"Authorization": "Bearer " + self._key})
            if not isinstance(r, dict):
                return {"pronto": False}
            return {"pronto": bool(r.get("payouts_enabled")),
                    "dettagli_inviati": bool(r.get("details_submitted"))}
        except Exception:
            logger.warning("Connect stato_account fallita (ISOLATA)", exc_info=True)
            return {"pronto": False}

    def _fetch_get_reale(self, url: str,
                         headers: Dict[str, str]) -> Dict[str, Any]:  # pragma: no cover
        import urllib.request
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())

    def trasferisci(self, account_id: str, amount_cents: Any, currency: str,
                    riferimento: str, source_transaction: str = "") -> Optional[str]:
        """Sposta il netto host sul suo conto. IDEMPOTENTE per riferimento (Stripe dedupa
        con la stessa Idempotency-Key: mai doppio bonifico).
        COMPITO 41: con l'ADDEBITO dell'ospite (`source_transaction`, ch_/py_) il bonifico non
        esce dal saldo DISPONIBILE (il 4/10 -0,27 EUR): Stripe lo accetta e lo esegue quando quei
        soldi sono disponibili. Col legame il gruppo lo crea Stripe (come nell'esempio ufficiale:
        mandarli insieme non e' documentato) e il riferimento resta nei metadata
        (docs.stripe.com/connect/separate-charges-and-transfers, letto l'11/10/2026).

        ⛔ PILASTRO ZERO (19/10/2026, «autorizzato»). Una risposta che non arriva (timeout,
        connessione caduta, 5xx) NON dice se il bonifico e' partito, e Stripe ricorda la chiave
        anti-doppio solo 24 ore (docs.stripe.com/error-low-level, letta il 19/10/2026): pagarlo a
        mano, o rifare il POST a chiave dimenticata, paga l'host DUE volte. Quindi, col
        riferimento, PRIMA si chiede a Stripe se il bonifico c'e' gia' (`bonifico_di`), e dopo un
        esito sconosciuto si rilegge SUBITO. Tre risposte, non due:
          'tr_...' = partito (adesso, o ritrovato su Stripe);
          None     = NON partito, con certezza (argomenti non validi, o un rifiuto 4xx): a mano;
          ""       = ESITO SCONOSCIUTO: niente bonifico nuovo e niente «a mano», il motivo e' nel
                     registro. Vuota e quindi falsa: chi sa solo «riuscito o no» non la scambia
                     mai per un bonifico partito."""
        if not (self._key and isinstance(account_id, str) and account_id.startswith("acct_")):
            return None
        if not (isinstance(amount_cents, int) and not isinstance(amount_cents, bool)
                and amount_cents > 0):
            return None
        rif = str(riferimento or "")
        params = {"amount": str(amount_cents),
                  "currency": (currency or "eur").lower(),
                  "destination": account_id,
                  "metadata[riferimento]": rif}
        if isinstance(source_transaction, str) and source_transaction.startswith(("ch_", "py_")):
            params["source_transaction"] = source_transaction
        else:
            params["transfer_group"] = rif
        if rif:
            gia = self._bonifico_esistente(account_id, rif, amount_cents, params["currency"])
            if gia is not None:                       # gia' partito ('tr_...'), o non si sa ("")
                return gia
        esito: Dict[str, Any] = {}
        # ST4 (9/11): con una chiave fissa Stripe ripete il vecchio rifiuto anche a soldi arrivati
        # (docs.stripe.com/api/idempotent_requests). Cambia ogni giorno: col riferimento, qui sopra
        # si e' appena riletto che il bonifico non c'e'. Senza riferimento quella rilettura non
        # c'e', e la chiave resta fissa.
        giorno = time.strftime("%Y%m%d", time.gmtime(time.time()))
        r = self._post(self.TRANSFERS, params,
                       idem_key="transfer_%s_%s" % (rif, giorno) if rif else "transfer_" + account_id,
                       esito=esito)
        tid = r.get("id") if r else None
        if isinstance(tid, str) and tid.startswith("tr_"):
            return tid
        if esito.get("sconosciuto") is False or (isinstance(r, dict)
                                                 and isinstance(r.get("error"), dict)):
            return None                               # rifiuto certo: non e' partito niente
        logger.error("Connect: bonifico con ESITO SCONOSCIUTO verso %s (riferimento %r, %s): "
                     "la risposta di Stripe non e' arrivata o non si legge, si rilegge Stripe",
                     account_id, rif, _importo_per_registro(amount_cents, params["currency"]))
        return (self._bonifico_esistente(account_id, rif, amount_cents, params["currency"])
                or "") if rif else ""

    def _bonifico_esistente(self, account_id: str, riferimento: str, amount_cents: int,
                            valuta: str) -> Optional[str]:
        """-> 'tr_...' il bonifico di questo riferimento c'e' gia' su Stripe ed e' quello giusto
        (stesso importo e valuta, non stornato) · None Stripe dice che non c'e' · "" non si sa, o
        c'e' ma non torna: lo dice il registro, e niente secondo bonifico."""
        letto = self.bonifico_di(account_id, riferimento)
        if not letto.get("ok"):
            logger.error("Connect: NON SO se il bonifico per %r verso %s e' gia' partito (%s): "
                         "non lo rifaccio alla cieca", riferimento, account_id,
                         letto.get("motivo"))
            return ""
        b = letto.get("bonifico")
        if b is None:
            return None
        if (_intero_pos(b["importo_cents"]) and b["importo_cents"] == amount_cents
                and b["valuta"] == valuta and not b["stornato"]):
            logger.warning("Connect: il bonifico %s per %r verso %s c'era gia' su Stripe: non se "
                           "ne fa un altro", b["id"], riferimento, account_id)
            return b["id"]
        logger.error("Connect: per %r verso %s Stripe ha GIA' il bonifico %s ma non torna (%r, "
                     "atteso %s): niente secondo bonifico, decide una persona",
                     riferimento, account_id, b["id"], b, _importo_per_registro(amount_cents, valuta))
        return ""

    # Pagine da 100 lette al massimo per ritrovare un bonifico: oltre, la risposta e' «non so».
    PAGINE_MASSIME = 10
    # PR5 (8/11): da quando cercare il bonifico di un riferimento (fase81 lo cabla col giorno
    # della prenotazione). Senza, si cerca dall'inizio, e con oltre PAGINE_MASSIME pagine di
    # bonifici all'host la risposta restava «non so» per sempre: soldi fermi.
    da_quando: Optional[Callable[[str], int]] = None

    def bonifico_di(self, account_id: str, riferimento: str) -> Dict[str, Any]:
        """IL BONIFICO DI QUESTA PRENOTAZIONE C'E' GIA' SU STRIPE? Solo lettura: GET
        /v1/transfers filtrato sul conto dell'host (`destination`, 100 per pagina, `has_more` e
        `starting_after`: docs.stripe.com/api/transfers/list, letta il 19/10/2026), cercando
        `metadata[riferimento]`, che `trasferisci` mette sempre (il gruppo no: col legame
        all'addebito lo sceglie Stripe).
        -> {'ok': True, 'bonifico': None} nessuno · {'ok': True, 'bonifico': {'id',
        'importo_cents', 'valuta', 'stornato', 'stornato_tutto'}} uno · {'ok': False, 'motivo'}
        NON LO SO (rete, risposta che non e' una lista di bonifici, oltre PAGINE_MASSIME, piu' di
        un bonifico per lo stesso riferimento, con i loro id in 'bonifici'): chi chiama non paga;
        con 'non_risponde': True solo quando Stripe non ha risposto (rete, 5xx, 409, 429). Mai
        solleva."""
        if not (self._key and isinstance(account_id, str) and account_id.startswith("acct_")
                and isinstance(riferimento, str) and riferimento):
            return {"ok": False, "motivo": "argomenti_non_validi"}
        trovati: List[Dict[str, Any]] = []
        dopo = ""
        try:
            dal = int(self.da_quando(riferimento) or 0) if self.da_quando else 0
        except Exception:
            dal = 0                                   # data non letta: si cerca dall'inizio
        try:
            for _ in range(self.PAGINE_MASSIME):
                q = {"destination": account_id, "limit": "100"}
                if dal > 0:
                    q["created[gte]"] = str(dal)
                if dopo:
                    q["starting_after"] = dopo
                r = self._fetch_get(self.TRANSFERS + "?" + urllib.parse.urlencode(q),
                                    {"Authorization": "Bearer " + self._key})
                dati = r.get("data") if isinstance(r, dict) else None
                if not (isinstance(dati, list) and all(
                        isinstance(t, dict) and str(t.get("id") or "").startswith("tr_")
                        for t in dati)):
                    # F18 (11/11): solo cosa e' arrivato, mai l'oggetto (dati dell'ospite)
                    return {"ok": False, "motivo": "risposta_inattesa: " + _in_breve(r)}
                trovati += [t for t in dati if isinstance(t.get("metadata"), dict)
                            and t["metadata"].get("riferimento") == riferimento]
                if r.get("has_more") is not True:
                    break
                if not dati:
                    return {"ok": False, "motivo": "risposta_inattesa: has_more senza bonifici"}
                dopo = dati[-1]["id"]
            else:
                return {"ok": False, "motivo": "oltre %d pagine di bonifici" % self.PAGINE_MASSIME}
        except Exception as exc:
            # CR2b (13/12): Stripe NON RISPONDE solo per la rete, un errore suo (5xx), 409 o 429;
            # un altro 4xx (chiave, permesso, conto scollegato) e gli altri «non so» sono
            # risposte vere, e riprovare non le cambia: chi chiama lo deve dire diverso
            try:
                # carico-4: una domanda senza posto verso Stripe non e' partita: riprovare serve
                muto = (_esito_sconosciuto(exc) or getattr(exc, "code", None) == 429
                        or _e_non_partita(exc))
            except Exception:
                muto = True
            return dict({"ok": False, "motivo": _motivo_errore(exc)},
                        **({"non_risponde": True} if muto else {}))
        # CR2b: uno tornato indietro TUTTO non paga l'host; con piu' bonifici contano gli altri
        # (stornare quello in piu' e' il rimedio a un doppio: senza, «doppio» per sempre)
        vivi = [t for t in trovati if not _tornato_tutto(t)]
        if len(vivi) > 1:
            return {"ok": False, "bonifici": [t["id"] for t in vivi],
                    "motivo": "%d bonifici per lo stesso riferimento: %s"
                    % (len(vivi), ", ".join(t["id"] for t in vivi))}
        if not trovati:
            return {"ok": True, "bonifico": None}
        t = (vivi or trovati)[0]
        stornato = not (t.get("reversed") is False and t.get("amount_reversed") == 0
                        and not isinstance(t.get("amount_reversed"), bool))
        return {"ok": True, "bonifico": {"id": t["id"], "importo_cents": t.get("amount"),
                                         "valuta": str(t.get("currency") or "").lower(),
                                         "stornato": stornato,
                                         "stornato_tutto": _tornato_tutto(t)}}

    PAYOUTS = "https://api.stripe.com/v1/payouts"
    MOVIMENTI = "https://api.stripe.com/v1/balance_transactions"
    # docs.stripe.com/api/payouts/object (letta il 9/12/2026): un versamento passa a `failed` o
    # `canceled` «within 5 business days», e «Some payouts that fail might initially show as
    # `paid`, then change to `failed`». Cinque giorni lavorativi con le feste fanno fino a nove di
    # calendario: prima di dieci un 'paid' e' ancora in viaggio.
    GIORNI_ESITO_PAYOUT = 10

    def _lista(self, url: str, q: Dict[str, str], conto: str = "") -> List[Dict[str, Any]]:
        """Tutte le pagine di una lista di Stripe (al massimo PAGINE_MASSIME), sul conto
        dell'host se `conto`. Solleva se la risposta non e' una lista: chi chiama dice «non so»."""
        h = {"Authorization": "Bearer " + self._key}
        if conto:
            h["Stripe-Account"] = conto
        tutti: List[Dict[str, Any]] = []
        dopo = ""
        for _ in range(self.PAGINE_MASSIME):
            r = self._fetch_get(url + "?" + urllib.parse.urlencode(
                dict(q, limit="100", **({"starting_after": dopo} if dopo else {}))), h)
            dati = r.get("data") if isinstance(r, dict) else None
            if not (isinstance(dati, list) and all(isinstance(x, dict) and x.get("id")
                                                   for x in dati)):
                raise ValueError("risposta_inattesa: " + _in_breve(r))
            tutti += dati
            if r.get("has_more") is not True:
                return tutti
            if not dati:
                raise ValueError("risposta_inattesa: has_more senza elementi")
            dopo = str(dati[-1]["id"])
        raise ValueError("oltre %d pagine" % self.PAGINE_MASSIME)

    def stato_versamento(self, account_id: str, riferimento: str,
                         ora: Optional[float] = None) -> Dict[str, Any]:
        """B1 (9/12/2026, «autorizzato»): IL BONIFICO ALL'HOST E' ARRIVATO IN BANCA? Solo GET.
        Il bonifico (transfer) arriva sul conto Stripe dell'host come pagamento
        (`destination_payment`: «the ID of the payment that the destination account received for
        the transfer», docs.stripe.com/api/transfers/object); il versamento dell'host alla sua
        banca (payout, sul suo conto: header Stripe-Account) lo contiene fra i suoi movimenti
        (`GET /v1/balance_transactions?payout=`, «For automatic Stripe payouts only», reference
        di balance_transactions, letta il 9/12/2026). Misurato su Stripe LIVE il 9/12: tr 412 ->
        py -> po 'paid'. -> {'stato', 'motivo', 'bonifico', 'payout'}, stato:
          'arrivato'   in un versamento 'paid' da almeno GIORNI_ESITO_PAYOUT giorni;
          'in_viaggio' in un versamento pending/in_transit/paid recente, o ancora nel saldo
                       dell'host (sotto il minimo dei versamenti: gli 0,11 del 9/11);
          'fallito'    solo in versamenti failed/canceled (il codice di Stripe nel motivo);
          'stornato'   il bonifico e' tornato indietro, anche in parte;
          ''           NON SO (Stripe non risponde, nessun bonifico su Stripe, un versamento che
                       non si puo' aprire): chi chiama non cambia niente; con piu' bonifici per
                       lo stesso riferimento 'bonifico' li elenca («tr_a, tr_b»). Mai solleva.
        Voce 307, per il pannello dell'host: 'importo_cents', 'valuta' e 'partito_ts' del bonifico,
        'arrivo_ts' del versamento che lo contiene. `arrival_date` e' «Date that you can expect the
        payout to arrive in the bank» (docs.stripe.com/api/payouts/object): una data PREVISTA, un
        giorno e non un'ora. Quello che Stripe non dice resta 0 o vuoto. 'forse_ripartito': un
        'fallito' con un altro versamento che non si puo' aprire (rifatto a mano, o appena partito),
        dove questi soldi possono essere ripartiti. Il giro orario lo grida lo stesso."""
        vuoto: Dict[str, Any] = {"stato": "", "motivo": "", "bonifico": "", "payout": "",
                                 "importo_cents": 0, "valuta": "", "partito_ts": 0, "arrivo_ts": 0,
                                 "forse_ripartito": False}
        # gli argomenti li controlla `bonifico_di` (motivo 'argomenti_non_validi', nessuna
        # chiamata): un secondo controllo uguale qui era invisibile alla mutazione (16/12)
        letto = self.bonifico_di(account_id, riferimento)
        if not letto.get("ok"):
            # CR2b (13/12): piu' bonifici per lo stesso riferimento = l'host pagato piu' volte;
            # i loro id vanno in 'bonifico' perche' il giro orario lo possa gridare
            return dict(vuoto, motivo=str(letto.get("motivo") or "bonifico illeggibile"),
                        bonifico=", ".join(letto.get("bonifici") or ()))
        b = letto.get("bonifico")
        if b is None:
            return dict(vuoto, motivo="nessun_bonifico_su_stripe")
        esito = dict(vuoto, bonifico=b["id"], valuta=b["valuta"].upper(),
                     importo_cents=b["importo_cents"] if _intero_pos(b["importo_cents"]) else 0)
        try:
            t = self._fetch_get(self.TRANSFERS + "/" + urllib.parse.quote(b["id"]),
                                {"Authorization": "Bearer " + self._key})
            t = t if isinstance(t, dict) else {}
            stornati = t.get("amount_reversed")
            if b["stornato"] or t.get("reversed") is True or _intero_pos(stornati):
                return dict(esito, stato="stornato", motivo="bonifico stornato da Stripe: %s su %s"
                            % (stornati, t.get("amount")))
            py, creato = t.get("destination_payment"), t.get("created")
            if not (isinstance(py, str) and py.startswith("py_") and _intero_pos(creato)):
                return dict(esito, motivo="bonifico senza pagamento sul conto dell'host: "
                            + _in_breve(t))
            esito["partito_ts"] = creato
            fallito, ritorni = None, []
            chiusi: List[Dict[str, Any]] = []
            falliti_ciechi: List[Dict[str, Any]] = []
            adesso = int(time.time() if ora is None else ora)
            # Stripe elenca dal piu' recente, e il bonifico sta in uno dei primi dopo la partenza:
            # si legge dal piu' vecchio e ci si ferma li', se no le domande crescono coi giorni.
            # Se quel versamento fallisce, i soldi tornano nel saldo con un movimento loro
            # (`failure_balance_transaction`) e ripartono in uno dei versamenti dopo.
            for p in reversed(self._lista(self.PAYOUTS, {"created[gte]": str(creato)}, account_id)):
                tornato = p.get("status") in ("failed", "canceled")
                if p.get("reconciliation_status") != "completed":
                    # i suoi movimenti non si leggono (ancora)
                    (falliti_ciechi if tornato else chiusi).append(p)
                    continue
                if not any(m.get("source") == py or m["id"] in ritorni for m in self._lista(
                        self.MOVIMENTI, {"payout": str(p["id"])}, account_id)):
                    continue
                if tornato:
                    fallito, r = p, p.get("failure_balance_transaction")
                    ritorni.append(r.get("id") if isinstance(r, dict) else r)
                    chiusi.clear()          # quelli di prima non possono averlo riportato in banca
                    continue
                arrivo = p["arrival_date"] if _intero_pos(p.get("arrival_date")) else 0
                if p.get("status") == "paid" and arrivo and (
                        adesso - arrivo >= self.GIORNI_ESITO_PAYOUT * 86400):
                    return dict(esito, stato="arrivato", payout=str(p["id"]), arrivo_ts=arrivo,
                                motivo="versamento in banca 'paid'")
                return dict(esito, stato="in_viaggio", payout=str(p["id"]), arrivo_ts=arrivo,
                            motivo="versamento %s" % p.get("status"))
        except Exception as exc:
            return dict(esito, motivo=_motivo_errore(exc))
        esito["forse_ripartito"] = bool(chiusi and (fallito or falliti_ciechi))
        if fallito:
            return dict(esito, stato="fallito", payout=str(fallito["id"]),
                        motivo="versamento %s, codice %s" % (fallito.get("status"),
                                                              fallito.get("failure_code") or "-"))
        if falliti_ciechi:
            return dict(esito, stato="fallito", payout=str(falliti_ciechi[0]["id"]),
                        motivo="versamento %s senza elenco dei movimenti, codice %s: forse "
                        "conteneva questo bonifico" % (", ".join(str(p["id"]) for p in falliti_ciechi),
                                                      falliti_ciechi[0].get("failure_code") or "-"))
        if chiusi:
            return dict(esito, motivo="versamenti senza elenco dei movimenti: "
                        + ", ".join(str(p["id"]) for p in chiusi))
        return dict(esito, stato="in_viaggio", motivo="nel saldo dell'host, in nessun versamento")

    def _fetch_reale(self, url: str, body: bytes,
                     headers: Dict[str, str]) -> Dict[str, Any]:  # pragma: no cover
        import urllib.request
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())


def crea_provider_connect(secret_key: Optional[str], *,
                          fetch: Any = None) -> Optional[ProviderConnect]:
    """Factory GATED: senza chiave -> None (tutto resta manuale, come oggi)."""
    if not secret_key:
        return None
    return ProviderConnect(secret_key, fetch=fetch)
