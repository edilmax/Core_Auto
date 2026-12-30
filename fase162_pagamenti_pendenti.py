"""
CORE_AUTO - Fase 162: Pagamenti PENDENTI (hold prima del pagamento) — chiude il buco logico
per cui una prenotazione non pagata bloccava la stanza per sempre.

Quando serve un pagamento (Stripe configurato), al book la stanza va in HOLD e qui si registra
la prenotazione 'in_attesa' con una SCADENZA. Il webhook Stripe (pagamento riuscito) la
'conferma'. Uno sweeper periodico LIBERA gli hold scaduti non pagati (fase58.rilascia +
garanzia.annulla). Conserva anche tassa+comune per registrarli nel ledger (fase147) al pagamento.

Durevole SQLite (conn-per-op, row_factory=Row), idempotente, denaro in cents interi.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from fase199_invarianti import transizioni_prenotazione as _transizioni_prenotazione
from fase85_pagamenti_stripe import _e_una_pagina

# BUG trovato da ruff (F821) 2026-07-23: i gestori `except` usavano `logger` senza definirlo ->
# in produzione un fail-safe che scatta andava in NameError invece di loggare-e-proseguire.
logger = logging.getLogger("core_auto.pagamenti_pendenti")


def _corpo_salvato(testo: Any, punto: str, riferimento: Any = "-", *,
                   scrive: bool = False) -> Any:
    """Il corpo salvato con una prenotazione in attesa (`corpo_json`), letto dall'archivio.

    F17 nell'archivio (11/11, variant-analysis): come `fase83._leggi_corpo`. Un corpo
    illeggibile si DICE (`corpo_illeggibile`, col punto e il riferimento) e l'eccezione
    PROSEGUE: ogni punto tiene il suo ripiego di prima. Prima era muto. Chi SCRIVE (`scrive`)
    col ripiego {} riscrive il record SENZA i suoi importi, e da li' sembra sano a tutti: per
    lui e' un ERROR, non un avviso (silent-failure-hunter, 11/11; l'alternativa, rifiutare la
    scrittura, la decide il fondatore). Un JSON valido che non e' un oggetto si dice e torna
    com'e'. Vuoto = {} e tace. Il riferimento si pulisce come `fase83._rif_per_registro`.
    Guardia: `test_fase162_hold_pagamento.TestF17IlCorpoIlleggibileNellArchivioSiDice`."""
    rif = re.sub(r"[^A-Za-z0-9:_.-]", "", str(riferimento))[:64]
    rif = rif.replace("\r", "").replace("\n", "")      # la barriera che CodeQL riconosce
    grida = logger.error if scrive else logger.warning
    # I9 (decisione A del fondatore, 12/11): chi scrive NON riscrive piu' un corpo rotto
    dopo = ("il record NON si riscrive, va sistemato a mano" if scrive else "si fa come prima")
    try:
        corpo = json.loads(testo or "{}")
    except Exception as exc:
        grida("ARCHIVIO | codice: corpo_illeggibile | sottocodice: %s | punto: %s | "
              "riferimento: %s | messaggio: il corpo salvato della prenotazione non si legge, %s",
              type(exc).__name__, punto, rif, dopo)
        raise
    if not isinstance(corpo, dict):
        grida("ARCHIVIO | codice: corpo_illeggibile | sottocodice: non_oggetto | punto: %s | "
              "riferimento: %s | messaggio: il corpo salvato della prenotazione non e' un "
              "oggetto, %s", punto, rif, dopo)
        raise ValueError("corpo_non_oggetto")     # I8 (12/11): vale come illeggibile
    return corpo

# ⛔ L'hold della stanza dura ALMENO quanto la pagina di pagamento di Stripe resta aperta
# (il minimo che Stripe accetta per `expires_at`: fase85_pagamenti_stripe.py). Prima era
# molto piu' corto («urgenza tipo Agoda»): fra le due scadenze la macchina liberava le date
# e mandava «nessun addebito, riprova» all'ospite che poteva ancora pagare sulla pagina
# aperta — un cliente che paga due volte e un rimborso a mano. Scelto dal fondatore il
# 2026-09-14 («la cosa giusta»); lo sorveglia `TestLHoldDuraAlmenoQuantoLaPaginaDiPagamento`.
HOLD_SECONDI_DEFAULT = 1800

# Gli stati da cui ogni evento puo' partire NON si scrivono a mano qui: si DERIVANO dalla
# macchina a stati di fase199, la stessa su cui i teoremi Z3 sono dimostrati. Prima erano
# quattro liste scritte a mano, e due di esse erano BLACKLIST (`stato NOT IN (...)`): una
# blacklist ammette di DEFAULT ogni stato nuovo, quindi bastava aggiungere uno stato al
# dominio perche' rimborso e cancellazione-host lo accettassero come sorgente legale, senza
# che nessun test diventasse rosso (i teoremi continuavano a passare, ma sul solo modello).


def _sorgenti_ammesse() -> Dict[str, tuple]:
    """{stato_target: (sorgenti ammesse, ...)} — la relazione di fase199 girata al contrario."""
    inv: Dict[str, set] = {}
    for sorgente, target in ((s, t) for s, ts in _transizioni_prenotazione().items() for t in ts):
        inv.setdefault(target, set()).add(sorgente)
    return {t: tuple(sorted(s)) for t, s in inv.items()}


_AMMESSI = _sorgenti_ammesse()

# IL BLOCCO SULLA CARTA (consegne 19, 2026-09-28): i campi del corpo_json che dicono se il
# pagamento di una prenotazione e' solo AUTORIZZATO sulla carta. Li scrive fase83 (webhook,
# cancellazioni, giro orario); li leggono il giornale, il bonifico e chi sorveglia (fase202,
# fase181) -- tutti attraverso `blocco_della_carta`, mai a mano.
# `blocco_rimborso_dovuto_cents` (voce 143): quanto spetta all'ospite che ha cancellato se il
# blocco risulta poi INCASSATO; lo scrive la cancellazione, lo legge il giro orario.
# `pagamento_tardivo` (PR6, 8/11) non riguarda la carta: e' il segno del giro di un pagamento
# tardivo (da_finire -> payout_scritto -> finito), scritto con lo stesso `segna_blocco`.
# `sconto_host_ts` (g3-v4a-r2, 3/12) nemmeno: il credito referral dell'host e' gia' scalato su questa
# prenotazione; scritto con `solo_se_assente` PRIMA di consumarlo, cosi' si consuma una volta sola.
# `blocco_sostituito_ts` (g3-v4a, 3/12) NON e' fra questi: lo scrive solo `salva_stripe_session`,
# nella transazione che salva il pagamento vero che sostituisce un blocco annullato, e
# `segna_blocco` lo rifiuta apposta (nessun altro puo' dire «i soldi sono entrati»).
# `penale_pi` (voce 316, 25/12): l'addebito della penale di un «paga in struttura» cancellato. E' un
# pagamento diverso dall'anticipo (`stripe_pi`): a lui si lega il bonifico all'host, e da lui si
# ritrova la prenotazione se la banca lo contesta.
# `anticipo_confermato` (voce 323): confermata col libro fermo (503, Stripe ritentera').
# `cancellazione_decisa` (voce 351, 26/12): {"giorni", "ripensamento"} del primo clic dell'ospite,
# scritti PRIMA di liberare le date: chi riprende una cancellazione a meta' decide come allora.
CAMPI_BLOCCO = ("blocco_pi", "blocco_incassa_dal_ts", "blocco_incassato_ts",
                "blocco_annullato_ts", "blocco_rimborso_dovuto_cents", "pagamento_tardivo",
                "sconto_host_ts", "penale_pi", "anticipo_confermato", "cancellazione_decisa")


def blocco_della_carta(corpo: Any, riferimento: Any = "-") -> Dict[str, Any]:
    """Lo stato del BLOCCO SULLA CARTA scritto nel corpo di una prenotazione (dict o testo JSON).
    Ritorna {'pi', 'stato', 'incassa_dal_ts'}, con `stato`:
      'nessuno'   pagamento incassato subito, o nessun pagamento, o un blocco annullato
                  SOSTITUITO da un pagamento vero (g3-v4a): il flusso di sempre;
      'aperto'    carta autorizzata, soldi NON incassati: niente incasso nel giornale, niente
                  bonifico all'host;
      'incassato' incassato (a fine finestra, o prima per una cancellazione con penale);
      'annullato' autorizzazione annullata (cancellazione) o scaduta: soldi mai entrati."""
    if isinstance(corpo, str):
        try:
            corpo = _corpo_salvato(corpo, "blocco_della_carta", riferimento)
        except (TypeError, ValueError):
            corpo = {}
    if not isinstance(corpo, dict):
        corpo = {}
    pi = corpo.get("blocco_pi")
    if not (isinstance(pi, str) and pi.startswith("pi_")):
        return {"pi": "", "stato": "nessuno", "incassa_dal_ts": 0}
    fine = corpo.get("blocco_incassa_dal_ts")
    fine = fine if isinstance(fine, int) and not isinstance(fine, bool) and fine > 0 else 0
    if corpo.get("blocco_incassato_ts"):
        stato = "incassato"
    elif corpo.get("blocco_annullato_ts"):
        sp = corpo.get("stripe_pi")
        if corpo.get("blocco_sostituito_ts") and isinstance(sp, str) and sp.startswith("pi_") \
                and sp != pi:
            # g3-v4a (3/12, «autorizzato»): il blocco annullato e' stato SOSTITUITO da un
            # pagamento vero (eccezione `dopo_blocco` del webhook, segno scritto da
            # `salva_stripe_session`): i soldi sono entrati come nel flusso di sempre. Detto
            # «annullato», nessuno li registrava e nessuna chiusura li restituiva all'ospite.
            # Senza il segno, un `stripe_pi` diverso puo' essere un altro BLOCCO non ancora
            # segnato: soldi mai entrati. Guardie: test_fase83_server `test_g3v4a_*`.
            return {"pi": "", "stato": "nessuno", "incassa_dal_ts": 0}
        stato = "annullato"
    else:
        stato = "aperto"
    return {"pi": pi, "stato": stato, "incassa_dal_ts": fine}


def pagamento_tenuto(corpo: Any, riferimento: Any = "-") -> str:
    """g12 (1/12, «autorizzato»): il pagamento che la prenotazione TIENE gia'. Un blocco sulla carta
    APERTO e' il pagamento (e' quello che il giro orario incassera'): il webhook lo segna anche
    quando il salvataggio della sessione non riesce (503, Stripe ritenta), e allora `stripe_pi` e'
    vuoto o nomina ancora il blocco annullato che ha sostituito (g9). Se no e' `stripe_pi`, e
    senza `stripe_pi` il blocco finito (annullato o incassato). "" = nessuno. Lo leggono con la
    STESSA regola il controllo del secondo pagamento (fase83), il confronto `pi_letto` di
    `salva_stripe_session` e la rilettura del webhook: con due regole diverse un pagamento vero da
    un'altra pagina passava fra la lettura e il salvataggio e il giro orario incassava anche il
    blocco (due addebiti). Guardie: test_fase83_server `test_g12_*`, test_fase162_hold_pagamento."""
    if isinstance(corpo, str):
        try:
            corpo = _corpo_salvato(corpo, "pagamento_tenuto", riferimento)
        except (TypeError, ValueError):
            corpo = {}
    if not isinstance(corpo, dict):
        corpo = {}
    blocco = blocco_della_carta(corpo)
    if blocco["stato"] == "aperto":
        return blocco["pi"]
    return str(corpo.get("stripe_pi") or "") or blocco["pi"]


class _ConnCondivisa:
    def __init__(self, con: sqlite3.Connection) -> None:
        object.__setattr__(self, "_con", con)

    def close(self) -> None:
        pass

    def __enter__(self):
        return self._con.__enter__()

    def __exit__(self, *a):
        return self._con.__exit__(*a)

    def __getattr__(self, n):
        return getattr(self._con, n)


class PagamentiPendenti:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 orologio: Optional[Callable[[], int]] = None) -> None:
        self._cf = conn_factory
        self._now = orologio or (lambda: int(time.time()))

    def _apri(self) -> sqlite3.Connection:
        con = self._cf()
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        try:
            # ⛔ Qui dentro c'e' l'email di chi prenota e il corpo della prenotazione, e un
            # `DELETE` di SQLite li lascia LEGGIBILI nelle pagine libere del file. Il pragma
            # sta sulla CONNESSIONE, non dentro le singole cancellazioni: cosi' vale anche
            # per quelle che nasceranno domani. Una lista di funzioni da ricordare
            # invecchia; una connessione no.
            con.execute("PRAGMA secure_delete=ON")
        except sqlite3.Error:
            pass
        return con

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS pendenti (
                    riferimento TEXT PRIMARY KEY,
                    alloggio_id TEXT NOT NULL, check_in TEXT NOT NULL, check_out TEXT NOT NULL,
                    idem_key TEXT NOT NULL DEFAULT '',
                    tassa_cents INTEGER NOT NULL DEFAULT 0, comune TEXT NOT NULL DEFAULT '',
                    host_id TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
                    quote_token TEXT NOT NULL DEFAULT '', corpo_json TEXT NOT NULL DEFAULT '',
                    scadenza_ts INTEGER NOT NULL, stato TEXT NOT NULL DEFAULT 'in_attesa',
                    promemoria_ts INTEGER NOT NULL DEFAULT 0,
                    creato_ts INTEGER NOT NULL)""")
                for _c in ("host_id", "email", "quote_token", "corpo_json"):
                    try:
                        con.execute("ALTER TABLE pendenti ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % _c)
                    except sqlite3.OperationalError:
                        pass
                # colonne INTEGER separate (promemoria check-in / invito recensione inviati;
                # `cancellata_ts`: quando l'host ha cancellato, l'ordine di `cancellate_host`)
                # `scadenza_da_finire` (V-e, 10/11): 1 dal CAS 'scaduto' fino a quando lo
                # sweeper ha finito i passi (date, garanzia, payout, credito, email)
                for _c in ("promemoria_ts", "invito_recensione_ts", "cancellata_ts",
                           "scadenza_da_finire"):
                    try:
                        con.execute("ALTER TABLE pendenti ADD COLUMN %s INTEGER NOT NULL DEFAULT 0" % _c)
                    except sqlite3.OperationalError:
                        pass
        finally:
            con.close()

    def _riga(self, r: sqlite3.Row) -> Dict[str, Any]:
        k = r.keys()
        g = lambda n, d="": (r[n] if n in k else d)
        return {"riferimento": r["riferimento"], "alloggio_id": r["alloggio_id"],
                "check_in": r["check_in"], "check_out": r["check_out"],
                "idem_key": r["idem_key"], "tassa_cents": int(r["tassa_cents"]),
                "comune": r["comune"], "stato": r["stato"], "scadenza_ts": int(r["scadenza_ts"]),
                "host_id": g("host_id"), "email": g("email"),
                "quote_token": g("quote_token"), "corpo_json": g("corpo_json"),
                "creato_ts": int(g("creato_ts", 0) or 0)}

    def registra(self, riferimento: Any, *, alloggio_id: str, check_in: str, check_out: str,
                 idem_key: str = "", tassa_cents: int = 0, comune: str = "",
                 host_id: str = "", email: str = "", quote_token: str = "",
                 corpo_json: str = "", stato: str = "in_attesa",
                 scadenza_ts: Optional[int] = None) -> bool:
        if not (isinstance(riferimento, str) and riferimento and alloggio_id):
            return False
        now = self._now()
        sca = scadenza_ts if isinstance(scadenza_ts, int) and not isinstance(scadenza_ts, bool) \
            else now + HOLD_SECONDI_DEFAULT
        t = tassa_cents if isinstance(tassa_cents, int) and not isinstance(tassa_cents, bool) \
            and tassa_cents > 0 else 0
        st = stato if stato in ("in_attesa", "in_attesa_host") else "in_attesa"
        con = self._apri()
        try:
            with con:
                con.execute(
                    "INSERT INTO pendenti (riferimento, alloggio_id, check_in, check_out, "
                    "idem_key, tassa_cents, comune, host_id, email, quote_token, corpo_json, "
                    "scadenza_ts, stato, creato_ts) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(riferimento) DO NOTHING",
                    (riferimento, alloggio_id, check_in, check_out, str(idem_key or ""),
                     t, str(comune or ""), str(host_id or ""), str(email or ""),
                     str(quote_token or ""), str(corpo_json or ""), sca, st, now))
            return True
        finally:
            con.close()

    def da_approvare(self, host_id: Any, *, limit: int = 100) -> List[Dict[str, Any]]:
        """Richieste 'in_attesa_host' per il pannello dell'host."""
        if not (isinstance(host_id, str) and host_id):
            return []
        lim = limit if isinstance(limit, int) and 0 < limit <= 500 else 100
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE stato='in_attesa_host' AND "
                                "host_id=? ORDER BY creato_ts LIMIT ?", (host_id, lim)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def salva_stripe_session(self, riferimento: Any, cs_id: Any,
                             payment_intent: Any = None, *,
                             pi_letto: Optional[str] = None,
                             pagamento_vero: bool = False) -> bool:
        """AUDIT CONSOLE (prerequisito): salva l'id sessione Stripe (cs_...) arrivato col
        webhook, dentro corpo_json (merge, MAI sovrascrive il resto). Da qui in poi lo
        shadow-check Stripe della scheda contabile puo' verificare il pagamento alla fonte.
        Idempotente e ISOLATO (un fallimento qui non tocca la conferma del pagamento).

        ⛔ E SALVA ANCHE `payment_intent` (pi_...), che serve a RESTITUIRE i soldi. Fino al
        2026-08-16 non lo conservava nessuno: `grep v1/refunds` su tutto il progetto dava
        **zero**, e il rimborso all'ospite andava fatto a mano dal pannello Stripe. Senza
        questo identificativo non c'e' modo di dire a Stripe QUALE pagamento restituire.
        Arriva gratis nello stesso evento `checkout.session.completed`: la documentazione
        Stripe lo dichiara presente sulla Checkout Session in `mode=payment` (che e' la
        nostra). Parametro OPZIONALE: i chiamanti vecchi continuano a funzionare, e una
        prenotazione senza `pi_` semplicemente non si rimborsa da sola (non si indovina).

        ⛔ `pi_letto` (g3, 29/11): il `stripe_pi` che il chiamante ha letto PRIMA per decidere
        (il webhook: «c'e' gia' un altro pagamento?»). Se dentro questa transazione non e' piu'
        quello, un altro webhook ha scritto in mezzo: non si scrive niente e si dice False, cosi'
        chi chiama decide di nuovo sul dato fresco. Senza, due pagamenti diversi nello stesso
        istante leggevano tutti e due «nessuno» e il secondo cancellava il primo (misurato: 19
        su 20 spariti). None = nessun confronto (i chiamanti di prima)."""
        if not (isinstance(riferimento, str) and riferimento
                and _e_una_pagina(cs_id)):
            return False
        pi = payment_intent if (isinstance(payment_intent, str)
                                and payment_intent.startswith("pi_")) else None
        import json as _j
        con = self._apri()
        try:
            with con:
                # C53-B1-7: si legge corpo_json per riscriverlo INTERO, quindi il lucchetto di
                # scrittura si prende PRIMA della lettura (SQLite: BEGIN IMMEDIATE). Il modulo
                # sqlite3 apre la transazione solo alla prima scrittura: due scritture
                # leggevano la stessa copia e l'ultima cancellava i campi dell'altra. Una
                # connessione gia' in transazione (la condivisa di `:memory:`, solo dei test)
                # non ne apre una seconda: SQLite la rifiuterebbe.
                if not con.in_transaction:
                    con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT corpo_json, stato FROM pendenti WHERE riferimento=?",
                                (riferimento,)).fetchone()
                if r is None:
                    return False
                try:
                    dj = _corpo_salvato(r["corpo_json"], "salva_stripe_session", riferimento,
                                        scrive=True)
                except Exception:
                    return False                      # I9: un corpo rotto non si riscrive
                # g3-v4a-n7 (6/12, «autorizzato»): gia' salvato, ma senza il segno (codice di prima)
                # un pagamento vero su un blocco annullato restava «mai entrato»: si scrive il segno
                manca_segno = (pagamento_vero and pi is not None and not dj.get("blocco_sostituito_ts")
                               and blocco_della_carta(dj)["stato"] == "annullato"
                               and dj.get("blocco_pi") != pi)
                if (dj.get("stripe_cs") == cs_id and (pi is None or dj.get("stripe_pi") == pi)
                        and not manca_segno):
                    return True                       # gia' salvato (retry webhook)
                if pi_letto is not None and pagamento_tenuto(dj) != pi_letto:
                    return False                      # g3/g12: un altro ha scritto dopo la lettura
                dj["stripe_cs"] = cs_id
                if pi is not None:
                    dj["stripe_pi"] = pi
                    if (pagamento_vero and blocco_della_carta(dj)["stato"] == "annullato"
                            and dj.get("blocco_pi") != pi):
                        # g3-v4a: un pagamento VERO prende il posto di un blocco annullato, nella
                        # stessa transazione che lo salva (niente stati a meta')
                        dj["blocco_sostituito_ts"] = int(self._now()) or 1   # mai un segno falso
                        # g3-v4a-r1: lo stato in questo istante. Chi chiude la prenotazione DOPO
                        # vede il segno e rende lui i soldi: la conferma lo sa da qui e non li
                        # rende una seconda volta (chi l'ha chiusa PRIMA non ha reso niente)
                        dj["blocco_sostituito_stato"] = r["stato"]
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (_j.dumps(dj, ensure_ascii=False), riferimento))
                return True
        except Exception:
            logger.warning("salva_stripe_session fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def salva_costo_gateway(self, riferimento: Any, fee_cents: Any) -> bool:
        """Scrive sul record quanto si e' preso il GESTORE davvero (`balance_transaction.fee`).

        ⛔ NON E' `costo_pagamento_cents`, ed e' tutta la differenza: quello e' la NOSTRA
        tariffa tecnica (5% + 0,25), un RICAVO che tratteniamo all'host. Questo e' il COSTO che
        Stripe trattiene a noi, e su un rimborso **non torna indietro**. Finche' la tariffa era
        «3% a margine zero» i due numeri quasi coincidevano e chiamare l'uno con l'altro non
        faceva danno; dal 2026-08-09 (5% + 0,25) si sono separati, e il prospetto per il
        commercialista ha cominciato a dichiarare un costo che non era mai stato sostenuto.
        Misurato sul primo pagamento vero: noi 30, Stripe 27. Su 200 EUR: 10,25 contro ~3,25.

        ⛔ Nessun ripiego: chi non ha il dato NON chiama questa funzione. Un campo assente il
        prospetto lo conta fra gli **sconosciuti**; un campo riempito con una stima sarebbe una
        bugia che sembra una misura.
        Idempotente. Isolata: qualunque errore -> False, record invariato.
        """
        if not (isinstance(riferimento, str) and riferimento):
            return False
        if not (isinstance(fee_cents, int) and not isinstance(fee_cents, bool)
                and fee_cents >= 0):
            return False
        import json as _j
        con = self._apri()
        try:
            with con:
                if not con.in_transaction:          # C53-B1-7: vedi salva_stripe_session
                    con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                (riferimento,)).fetchone()
                if r is None:
                    return False
                try:
                    dj = _corpo_salvato(r["corpo_json"], "salva_costo_gateway", riferimento,
                                        scrive=True)
                except Exception:
                    return False                      # I9: un corpo rotto non si riscrive
                if dj.get("costo_stripe_reale_cents") == fee_cents:
                    return True                       # gia' salvato (retry webhook)
                dj["costo_stripe_reale_cents"] = fee_cents
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (_j.dumps(dj, ensure_ascii=False), riferimento))
                return True
        except Exception:
            logger.warning("salva_costo_gateway fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def segna_blocco(self, riferimento: Any, *, pi_atteso: Any = None,
                     solo_se_assente: bool = False, **campi: Any) -> bool:
        """Scrive i campi del BLOCCO SULLA CARTA nel corpo_json (merge, MAI sovrascrive il
        resto). Solo i nomi di `CAMPI_BLOCCO`: un nome sbagliato e' un errore del chiamante e
        non scrive niente, invece di lasciare un campo che nessuno legge. Idempotente.
        g9 (30/11): un `blocco_pi` NUOVO dopo un blocco annullato e mai incassato toglie i segni
        del vecchio (annullo, rimborso dovuto). `pi_atteso`: il pagamento a cui il segno si
        riferisce; se nel frattempo sulla prenotazione c'e' un altro blocco non si scrive niente.
        `solo_se_assente` (g3-v4a-r2): se uno dei campi c'e' gia' non si scrive niente e si dice
        False -- chi arriva secondo lo sa nella stessa transazione.
        False se il riferimento non esiste, il blocco non e' quello atteso o la scrittura non
        riesce (ISOLATA)."""
        if not (isinstance(riferimento, str) and riferimento):
            return False
        nuovi = {k: v for k, v in campi.items() if k in CAMPI_BLOCCO and v not in (None, "")}
        if not nuovi or len(nuovi) != len(campi):
            return False
        con = self._apri()
        try:
            with con:
                if not con.in_transaction:          # C53-B1-7: vedi salva_stripe_session
                    con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                (riferimento,)).fetchone()
                if r is None:
                    return False
                try:
                    dj = _corpo_salvato(r["corpo_json"], "segna_blocco", riferimento,
                                        scrive=True)
                except Exception:
                    return False                      # I9: un corpo rotto non si riscrive
                if pi_atteso is not None and dj.get("blocco_pi") != pi_atteso:
                    return False                      # g9: il segno e' di un blocco superato
                if solo_se_assente and any(k in dj for k in nuovi):
                    return False                      # g3-v4a-r2: l'ha gia' scritto un altro
                if "blocco_pi" in nuovi:
                    # g12 (1/12, «autorizzato»): la prenotazione tiene gia' un ALTRO pagamento (salvato
                    # da un altro webhook mentre questo decideva, o un blocco ancora aperto). Segnato,
                    # il blocco lo incasserebbe il giro orario: l'ospite pagherebbe due volte. Non si
                    # scrive: il webhook risponde 503 e al ritentativo lo vede come secondo pagamento.
                    # Si scrive se non tiene niente, se tiene questo, o se tiene il blocco ANNULLATO
                    # che il nuovo sostituisce (g9).
                    _tenuto, _vecchio = pagamento_tenuto(dj), blocco_della_carta(dj)
                    if not (_tenuto in ("", nuovi["blocco_pi"])
                            or (_vecchio["stato"] == "annullato" and _tenuto == _vecchio["pi"])):
                        return False
                if (dj.get("blocco_annullato_ts") and not dj.get("blocco_incassato_ts")
                        and dj.get("blocco_pi") != nuovi.get("blocco_pi", dj.get("blocco_pi"))):
                    # g9 (30/11, «autorizzato»): un blocco NUOVO dopo uno ANNULLATO e mai incassato
                    # (soldi mai entrati) non eredita i suoi segni. Fondendo, il segno «annullato» del
                    # vecchio restava sul nuovo e il giro orario non lo incassava mai. Sopra un
                    # blocco INCASSATO non si tocca niente (silent-failure-hunter 30/11: il giro
                    # incasserebbe anche il nuovo, l'ospite pagherebbe due volte). Guardia: test_fase83_server `test_g9_*`, test_fase162_hold_pagamento.
                    # la finestra resta: senza, il nuovo si incasserebbe al primo giro (code-review)
                    for k in ("blocco_annullato_ts", "blocco_rimborso_dovuto_cents"):
                        dj.pop(k, None)
                if all(dj.get(k) == v for k, v in nuovi.items()):
                    return True                       # gia' scritto (ritentativo)
                dj.update(nuovi)
                con.execute("UPDATE pendenti SET corpo_json=? WHERE riferimento=?",
                            (json.dumps(dj, ensure_ascii=False), riferimento))
                return True
        except Exception:
            logger.warning("segna_blocco fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def blocchi_aperti(self, *, limit: int = 500) -> List[Dict[str, Any]]:
        """Le prenotazioni con un BLOCCO SULLA CARTA ancora aperto (autorizzato, ne' incassato ne'
        annullato), in QUALUNQUE stato: il giro orario di fase83 le incassa se sono 'pagato' e la
        finestra e' finita, le annulla se sono state chiuse. Le chiuse si escludono GIA' nella
        query, cosi' il tetto non si riempie di righe finite e non lascia fuori quelle aperte."""
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 5000 else 500
        con = self._apri()
        try:
            # ⛔ le CHIAVI del JSON (virgolette e due punti), non la parola nuda: il corpo
            #    contiene anche il titolo scelto dall'host, e un titolo con «blocco_incassato_ts»
            #    toglieva la prenotazione dal giro che incassa (sharp-edges 19/11 sera). Dentro
            #    un valore le virgolette sono sempre precedute da «\»: non si possono imitare.
            righe = con.execute(
                "SELECT * FROM pendenti WHERE corpo_json LIKE '%\"blocco_pi\":%' "
                "AND corpo_json NOT LIKE '%\"blocco_incassato_ts\":%' "
                "AND corpo_json NOT LIKE '%\"blocco_annullato_ts\":%' "
                "ORDER BY creato_ts LIMIT ?", (lim,)).fetchall()
        finally:
            con.close()
        aperti = []
        for r in righe:
            try:
                corpo = _corpo_salvato(r["corpo_json"], "blocchi_aperti", r["riferimento"])
            except (TypeError, ValueError):
                # I9 (decisione A, 12/11): la query l'ha scelto perche' nel testo c'e' un blocco, e
                # il corpo non si legge. Prima usciva dal giro con un avviso: nessuno lo incassava
                # ne' lo annullava. Si salta lo stesso (non si decide su un dato rotto) ma GRIDANDO,
                # col numero del pagamento se si vede nel testo (revisore Stripe R8). Un corpo SANO
                # che non e' un blocco aperto esce in silenzio (regola ferrea 10).
                trovato = re.search(r"pi_[A-Za-z0-9_]{1,64}", str(r["corpo_json"] or ""))
                logger.error("BLOCCO SULLA CARTA FERMO | codice: blocco_illeggibile | riferimento: "
                             "%s | pi: %s | messaggio: il giro orario NON lo incassa ne' lo "
                             "annulla: verificare a mano su Stripe (l'autorizzazione scade da "
                             "sola)", re.sub(r"[^A-Za-z0-9:_.-]", "", str(r["riferimento"]))[:64]
                             .replace("\r", "").replace("\n", ""),
                             trovato.group(0) if trovato else "-")
                continue
            if blocco_della_carta(corpo)["stato"] == "aperto":
                aperti.append(self._riga(r))
        return aperti

    def cancellazioni_da_finire(self, *, limit: int = 500) -> List[Dict[str, Any]]:
        """Voce 351 (26/12): le 'pagato' su cui l'ospite ha gia' premuto «cancella» (la decisione
        e' scritta), le piu' vecchie prima. Finita, una cancellazione e' 'rimborsato' e non torna
        qui. Se le date sono davvero libere lo guarda chi chiama (fase83). La CHIAVE del JSON, non
        la parola: vedi `blocchi_aperti`."""
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT * FROM pendenti WHERE stato='pagato' "
                "AND corpo_json LIKE '%\"cancellazione_decisa\":%' "
                "ORDER BY creato_ts LIMIT ?", (limit,)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def cerca_prenotazioni(self, termine: Any, *, limit: int = 10, offset: int = 0
                           ) -> Dict[str, Any]:
        """RICERCA OPERATIVA (Field, Incremento 7): prenotazioni per RIFERIMENTO (prefisso,
        usa l'indice PK) o EMAIL ospite (LIKE). Wildcard dell'utente neutralizzate.
        Read-only, SOLO campi operativi (mai corpo_json/idem_key). {'prenotazioni', 'totale'}."""
        if not (isinstance(termine, str) and len(termine.strip()) >= 2):
            return {"prenotazioni": [], "totale": 0}
        lim = limit if isinstance(limit, int) and 0 < limit <= 50 else 10
        off = offset if isinstance(offset, int) and 0 <= offset <= 10 ** 6 else 0
        t = termine.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = ("WHERE riferimento LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\'")
        par = (t + "%", "%" + t + "%")               # rif = prefisso (indice), email = contiene
        con = self._apri()
        try:
            tot = con.execute("SELECT COUNT(*) FROM pendenti " + where, par).fetchone()[0]
            righe = con.execute(
                "SELECT riferimento, alloggio_id, check_in, check_out, stato, host_id, email"
                " FROM pendenti " + where + " ORDER BY creato_ts DESC LIMIT ? OFFSET ?",
                par + (lim, off)).fetchall()
        except Exception:
            logger.warning("cerca_prenotazioni fallita (ISOLATA)", exc_info=True)
            return {"prenotazioni": [], "totale": 0}
        finally:
            con.close()
        return {"prenotazioni": [{"riferimento": r["riferimento"],
                                  "alloggio_id": r["alloggio_id"],
                                  "check_in": r["check_in"], "check_out": r["check_out"],
                                  "stato": r["stato"],
                                  "host_id": (r["host_id"] if "host_id" in r.keys() else "") or "",
                                  "email": (r["email"] if "email" in r.keys() else "") or ""}
                                 for r in righe],
                "totale": int(tot)}

    def notti_per_alloggio(self, host_id: Any, anno: int) -> Dict[str, Dict[str, int]]:
        """DAC7 ('giorni-affitto per immobile'): notti LOCATE per alloggio nell'anno.
        Conta SOLO le prenotazioni PAGATE (le rimborsate/cancellate non sono locazione)
        e attribuisce le notti all'anno del SOGGIORNO: un soggiorno a cavallo d'anno si
        divide (notti di dicembre all'anno vecchio, di gennaio al nuovo). Read-only,
        a prova di data malformata (una riga rotta non rompe mai il report).
        Ritorna {alloggio_id: {'notti': n, 'pren': m}}."""
        import datetime as _dt
        if not (isinstance(host_id, str) and host_id
                and isinstance(anno, int) and not isinstance(anno, bool)):
            return {}
        try:
            ini, fine = _dt.date(anno, 1, 1), _dt.date(anno + 1, 1, 1)
        except (ValueError, OverflowError):
            return {}
        con = self._apri()
        try:
            righe = con.execute("SELECT alloggio_id, check_in, check_out FROM pendenti "
                                "WHERE host_id=? AND stato='pagato'", (host_id,)).fetchall()
        except Exception:
            logger.warning("notti_per_alloggio fallita (ISOLATA)", exc_info=True)
            return {}
        finally:
            con.close()
        out: Dict[str, Dict[str, int]] = {}
        for r in righe:
            try:
                ci = _dt.date.fromisoformat(str(r["check_in"]))
                co = _dt.date.fromisoformat(str(r["check_out"]))
            except (ValueError, TypeError):
                continue                     # data rotta: si salta la riga, non il report
            n = (min(co, fine) - max(ci, ini)).days   # overlap [check_in, check_out) ∩ anno
            if n <= 0:
                continue
            d = out.setdefault(str(r["alloggio_id"]), {"notti": 0, "pren": 0})
            d["notti"] += n
            d["pren"] += 1
        return out

    def notti_concluse(self, host_id: Any, oggi: Any,
                       vale: Callable[[str, Dict[str, Any]], bool]) -> int:
        """Voce 317: i giorni di soggiorno VERI di un host (una notte = un giorno), sommati su
        tutte le sue case: soggiorni pagati e finiti entro `oggi`. Fuori i cancellati e i blocchi
        sulla carta non incassati (la riga e' gia' «pagato», i soldi no), e quelli per cui
        `vale(riferimento, corpo)` dice di no: se i soldi sono rimasti lo sanno altri archivi.
        Una data rotta non conta; un corpo o un archivio illeggibile SOLLEVA: «zero giorni»
        sarebbe una bugia."""
        import datetime as _dt
        if not (isinstance(host_id, str) and host_id):
            return 0
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT riferimento, check_in, check_out, corpo_json FROM pendenti "
                "WHERE host_id=? AND stato='pagato'", (host_id,)).fetchall()
        finally:
            con.close()
        notti = 0
        for r in righe:
            try:
                entra = _dt.date.fromisoformat(str(r["check_in"]))
                esce = _dt.date.fromisoformat(str(r["check_out"]))
            except (ValueError, TypeError):
                continue
            if not entra < esce <= oggi:
                continue
            corpo = _corpo_salvato(r["corpo_json"], "notti_concluse", r["riferimento"])
            if (blocco_della_carta(corpo, r["riferimento"])["stato"] in ("nessuno", "incassato")
                    and vale(r["riferimento"], corpo)):
                notti += (esce - entra).days
        return notti

    def conferma(self, riferimento: Any) -> Optional[Dict[str, Any]]:
        """Pagamento riuscito -> 'pagato', ma SOLO da 'in_attesa' o 'scaduto' (CAS in
        BEGIN IMMEDIATE: chiude la GARA con lo sweeper che nello stesso istante può
        star liberando le date). Ritorna il record con lo stato PRECEDENTE: il
        chiamante decide il ramo DOPO l'acquisizione atomica ('in_attesa' = stanza
        ancora bloccata; 'scaduto' = serve re-block; 'pagato' = webhook duplicato;
        altri stati = NON confermata, rimborsare). None se il riferimento non esiste.
        Prima era read-then-write in due tempi: un webhook con lettura 'in_attesa'
        appena stantia sovrascriveva 'pagato' su date già liberate dallo sweeper ->
        cliente pagato senza stanza garantita (doppia prenotazione possibile)."""
        if not (isinstance(riferimento, str) and riferimento):
            return None
        con = self._apri()
        try:
            r = None
            for _ in range(8):
                r = con.execute("SELECT * FROM pendenti WHERE riferimento=?",
                                (riferimento,)).fetchone()
                if r is None:
                    return None
                if r["stato"] not in _AMMESSI["pagato"]:
                    return self._riga(r)      # pagato/cancellata/...: nessuna scrittura
                if r["stato"] == "scaduto" and "scadenza_da_finire" in r.keys() \
                        and int(r["scadenza_da_finire"] or 0) == 1:
                    # FB5 (10/11): lo sweeper sta ancora facendo i passi della scadenza (annulla
                    # garanzia, toglie il bonifico): confermare adesso glieli farebbe cancellare
                    # al pagamento appena arrivato. Nessuna scrittura: il chiamante risponde 503
                    # e Stripe ritenta a passi finiti. Modello TLA+ ScadenzaFB5.
                    fuori = self._riga(r)
                    fuori["attendi_sweeper"] = True
                    return fuori
                corpo = r["corpo_json"]
                if r["stato"] == "scaduto":
                    # PR6 (8/11): pagamento TARDIVO. Il segno nasce nella STESSA scrittura di
                    # 'pagato': se il processo muore prima del riblocco, il ritentativo di
                    # Stripe lo legge e rifa' il giro (fase83). Il CAS confronta anche il corpo:
                    # un'altra scrittura nel mezzo fa rileggere, non si perde.
                    try:
                        dj = _corpo_salvato(corpo, "conferma_tardivo", riferimento, scrive=True)
                    except Exception:
                        # I9 (decisione A): niente 'pagato' senza importi; fase83 risponde 503
                        return dict(self._riga(r), corpo_illeggibile=True)
                    dj["pagamento_tardivo"] = "da_finire"
                    corpo = json.dumps(dj, ensure_ascii=False)
                with con:
                    cur = con.execute(
                        "UPDATE pendenti SET stato='pagato', corpo_json=? WHERE riferimento=? "
                        "AND stato=? AND corpo_json IS ?",
                        (corpo, riferimento, r["stato"], r["corpo_json"]))
                if cur.rowcount:
                    return self._riga(r)      # CAS vinto: r = lo stato PRECEDENTE, esatto
                # CAS perso: lo stato è cambiato tra lettura e scrittura (es. lo sweeper
                # ha appena marcato 'scaduto') -> rileggi e rigioca. Il loop converge:
                # gli stati confermabili sono 2 e le transizioni finiscono su stati fermi.
            # ⛔ OTTO GARE PERSE (sharp-edges 19/11 sera): niente e' stato scritto, e la riga con
            #    lo stato di prima sembrerebbe una conferma RIUSCITA. Lo si dice: il chiamante
            #    risponde 503 e Stripe ritenta.
            return dict(self._riga(r), contesa=True)
        finally:
            con.close()

    def aggiorna_idem(self, riferimento: Any, idem_key: Any) -> bool:
        """Aggiorna la idem_key del record (dopo un RE-BLOCK con chiave fresca: i flussi
        futuri — cancellazione/rimborso — devono accoppiarsi al blocco ATTIVO, non a
        quello originale già rilasciato, o il rilascio sarebbe un replay a vuoto)."""
        if not (isinstance(riferimento, str) and riferimento
                and isinstance(idem_key, str) and idem_key):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE pendenti SET idem_key=? WHERE riferimento=?",
                                  (idem_key, riferimento))
            return bool(cur.rowcount)
        finally:
            con.close()

    def scaduti(self, *, ora_ts: Optional[int] = None) -> List[Dict[str, Any]]:
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE stato IN "
                                "('in_attesa','in_attesa_host') AND scadenza_ts<=?",
                                (ora,)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def idem_keys(self) -> set:
        """Insieme di tutti gli idem_key che HANNO un pendente (qualsiasi stato). Serve alla
        caccia delle STANZE FANTASMA (fase58.libera_orfani): un blocco inventario il cui idem_key
        NON e' qui e' orfano (la prenotazione non e' mai stata registrata / e' stata purgata).
        Un archivio che non si legge SOLLEVA (voce 345): col vuoto al suo posto ogni stanza,
        pagate comprese, risultava fantasma e tornava in vendita."""
        con = self._apri()
        try:
            righe = con.execute("SELECT idem_key FROM pendenti WHERE idem_key<>''").fetchall()
        finally:
            con.close()
        return {r["idem_key"] for r in righe}

    def rimuovi(self, riferimento: Any) -> bool:
        if not (isinstance(riferimento, str) and riferimento):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("DELETE FROM pendenti WHERE riferimento=?", (riferimento,))
            return bool(cur.rowcount)
        finally:
            con.close()

    def rimuovi_se_stato(self, riferimento: Any, stato: Any) -> bool:
        """Rimozione CONDIZIONATA (CAS): elimina il record SOLO se e' ancora nello stato
        atteso. E' l'acquisizione atomica della decisione approva/rifiuta: due decisioni
        concorrenti (doppio click, approva vs rifiuta, approva vs sweeper che scade) ne
        vincono UNA sola; il perdente vede False e non tocca date/escrow/pagamenti.
        Prima era rimuovi() incondizionato: approva+rifiuta simultanei confermavano una
        prenotazione su date gia' liberate (overbooking + cliente invitato a pagare)."""
        if not (isinstance(riferimento, str) and riferimento
                and isinstance(stato, str) and stato):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("DELETE FROM pendenti WHERE riferimento=? AND stato=?",
                                  (riferimento, stato))
            return bool(cur.rowcount)
        finally:
            con.close()

    def scadi(self, riferimento: Any) -> bool:
        """Hold scaduto (non pagato entro i 2 min): NON cancella il record, lo marca 'scaduto'
        conservando i dati. Serve a gestire un eventuale pagamento TARDIVO (link Stripe ancora
        vivo): al pagamento si ri-tenta il blocco stanza; se libera -> ancora sua, se presa da
        chi ha pagato prima -> rimborso. Evita 'soldi senza stanza'."""
        if not (isinstance(riferimento, str) and riferimento):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    # noqa qui sotto: cio' che si interpola sono SOLO segnaposto `?,?`,
                    # generati da `len()` di una tupla del modello -- nessun dato dell'utente
                    # entra nel testo della query, i valori viaggiano come parametri nella
                    # riga dopo. `ruff.toml` prescrive di guardare gli S608 uno per uno
                    # invece di ignorarli in blocco: questo e' stato guardato.
                    "UPDATE pendenti SET stato='scaduto', scadenza_da_finire=1 "  # nosec B608  # noqa: S608
                    "WHERE riferimento=? AND "
                    "stato IN (%s)" % ",".join("?" * len(_AMMESSI["scaduto"])),
                    (riferimento,) + _AMMESSI["scaduto"])
            return bool(cur.rowcount)
        finally:
            con.close()

    def scaduti_da_finire(self) -> List[Dict[str, Any]]:
        """V-e (10/11): 'scaduto' col segno ancora acceso = lo sweeper e' morto dopo il CAS e
        prima dei passi. Il giro dopo li finisce."""
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE stato='scaduto' AND "
                                "scadenza_da_finire=1").fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def scadenza_finita(self, riferimento: Any) -> bool:
        if not (isinstance(riferimento, str) and riferimento):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE pendenti SET scadenza_da_finire=0 WHERE riferimento=?",
                                  (riferimento,))
            return bool(cur.rowcount)
        finally:
            con.close()

    def marca_da_rimborsare(self, riferimento: Any) -> bool:
        """Pagamento tardivo su stanza già presa: marca 'rimborsato' (il cliente va rimborsato).
        Non riappare negli scaduti; verrà ripulito da pulisci_vecchi.
        CONDIZIONATA (anti-gara admin∥host, BUG provato): NON retrocede mai un record già
        'cancellata_host' — quello stato porta la PENALE dell'host nel corpo_json e riscriverlo
        creava il mostro "stato rimborsato + penale registrata" (multa incoerente). Il transfer
        è comunque bloccato in entrambi gli stati. Idempotente: replay su 'rimborsato' = no-op."""
        if not (isinstance(riferimento, str) and riferimento):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    # noqa: vedi la nota su `scaduto` -- si interpolano solo segnaposto `?`
                    "UPDATE pendenti SET stato='rimborsato' WHERE riferimento=? "  # nosec B608  # noqa: S608
                    "AND stato IN (%s)" % ",".join("?" * len(_AMMESSI["rimborsato"])),
                    (riferimento,) + _AMMESSI["rimborsato"])
            return bool(cur.rowcount)
        finally:
            con.close()

    def marca_cancellata_host(self, riferimento: Any, penale_cents: int = 0,
                              da_stato: Optional[str] = None) -> bool:
        """L'host ha annullato: marca 'cancellata_host' e registra la penale nel corpo_json.
        CAS (acquisizione atomica della decisione, pattern #16/#31): scrive SOLO se il record
        non è già chiuso ('cancellata_host'/'rimborsato'). Chi perde la gara (doppio click,
        admin rimborso nello stesso istante) vede False e NON deve applicare penale/effetti.
        F1 (pacco 4, parte B, 29/10): con `da_stato` scrive SOLO se lo stato e' ancora quello
        letto da chi ha deciso penale e rimborso (un pagamento arrivato nel mezzo fa perdere)."""
        if not (isinstance(riferimento, str) and riferimento):
            return False
        ammessi = _AMMESSI["cancellata_host"]
        if da_stato is not None:
            if da_stato not in ammessi:
                return False
            ammessi = (da_stato,)
        con = self._apri()
        try:
            with con:
                if not con.in_transaction:          # C53-B1-7: vedi salva_stripe_session
                    con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT corpo_json FROM pendenti WHERE riferimento=?",
                                (riferimento,)).fetchone()
                cj = {}
                if r and r["corpo_json"]:
                    try:
                        cj = _corpo_salvato(r["corpo_json"], "marca_cancellata_host",
                                            riferimento, scrive=True)
                    except Exception:
                        return False                  # I9: un corpo rotto non si riscrive
                cj["penale_host_cents"] = int(penale_cents) if isinstance(penale_cents, int) else 0
                import json as _j2
                cur = con.execute(
                    # noqa: vedi la nota su `scaduto` -- si interpolano solo segnaposto `?`
                    "UPDATE pendenti SET stato='cancellata_host', corpo_json=?, cancellata_ts=? "  # nosec B608  # noqa: S608
                    "WHERE riferimento=? AND stato IN (%s)"
                    % ",".join("?" * len(ammessi)),
                    (_j2.dumps(cj), self._now(), riferimento) + ammessi)
            return bool(cur.rowcount)
        finally:
            con.close()

    def cancellate_host(self, *, limit: int = 50) -> List[Dict[str, Any]]:
        """Le cancellazioni-host piu' recenti (per la RIASSERZIONE penali del Financial
        Controller fase177: un crash tra il CAS e il giornale lascia la penale annotata
        qui ma senza Nota di Debito -> lo sweeper la sana, pattern #32).
        ⛔ Recenti per ora di CANCELLAZIONE, non di prenotazione (voce 137, PROTON P1-SEXIES):
        'cancellata_host' non si purga mai, e una prenotazione di mesi fa cancellata oggi a
        meta' restava fuori dalle 50. Le righe di prima della colonna hanno 0: vanno in fondo."""
        lim = limit if isinstance(limit, int) and 0 < limit <= 500 else 50
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE stato='cancellata_host' "
                                "ORDER BY cancellata_ts DESC, creato_ts DESC LIMIT ?",
                                (lim,)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def pagati_recenti(self, *, limit: int = 50) -> List[Dict[str, Any]]:
        """Le prenotazioni PAGATE piu' recenti, per la riconciliazione con Stripe.

        Serve alla domanda INVERSA, quella che nessuno faceva: *«Stripe ha restituito dei
        soldi su una prenotazione che per noi e' ancora viva?»*. Senza, il confronto coi conti
        di chi muove il denaro varrebbe in un senso solo — e una divergenza a nostro sfavore
        resterebbe invisibile finche' non la trova un commercialista.

        Bounded di proposito: chi chiama dichiara quante ne ha guardate e quante no."""
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 500 else 50
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE stato='pagato' "
                                "ORDER BY creato_ts DESC LIMIT ?", (lim,)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def attivi_per_alloggio(self, alloggio_id: Any, *,
                            ora_ts: Optional[int] = None) -> List[Dict[str, Any]]:
        """Hold/richieste ANCORA VIVI per un alloggio ('in_attesa' = in attesa di pagamento,
        'in_attesa_host' = in attesa di approvazione). Per il calendario host: quei giorni
        sono 'in trattativa' (arancione), non prenotazioni confermate."""
        if not (isinstance(alloggio_id, str) and alloggio_id):
            return []
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT * FROM pendenti WHERE alloggio_id=? AND stato IN "
                "('in_attesa','in_attesa_host') AND scadenza_ts>?",
                (alloggio_id, ora)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def attivi_multi(self, slugs: Any, *,
                     ora_ts: Optional[int] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Hold vivi per PIU' alloggi in UNA sola query -> {slug: [record, ...]}.
        Evita l'N+1 della vista calendario multi-alloggio (prima: 1 connessione+query
        PER slug). Stessa semantica di attivi_per_alloggio, batch: stati vivi
        ('in_attesa'/'in_attesa_host') e scadenza non passata. Slug non-str ignorati."""
        lista = [s for s in (slugs or []) if isinstance(s, str) and s]
        if not lista:
            return {}
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        ph = ",".join("?" * len(lista))
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT * FROM pendenti WHERE alloggio_id IN (%s) AND stato IN "
                "('in_attesa','in_attesa_host') AND scadenza_ts>?" % ph,
                (*lista, ora)).fetchall()
        finally:
            con.close()
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in righe:
            d = self._riga(r)
            out.setdefault(d.get("alloggio_id"), []).append(d)
        return out

    def stati_di(self, slugs: Any) -> Dict[str, Dict[str, Any]]:
        """{riferimento: {stato, idem_key}} di TUTTI i record di questi alloggi, in una query sola
        (voci 344 e 348: il guadagno dell'host chiede «e' stata pagata?» per ogni prenotazione).
        Un archivio che non si legge SOLLEVA."""
        lista = [s for s in (slugs or []) if isinstance(s, str) and s]
        con = self._apri()
        try:
            # si interpolano solo segnaposto `?`: gli alloggi viaggiano a parte, in `lista`
            righe = con.execute("SELECT riferimento, stato, idem_key FROM pendenti WHERE alloggio_id "  # nosec B608  # noqa: S608
                                "IN (%s)" % ",".join("?" * len(lista)), lista).fetchall()
        finally:
            con.close()
        return {r["riferimento"]: {"stato": r["stato"], "idem_key": r["idem_key"]} for r in righe}

    def pulisci_vecchi(self, *, eta_sec: int = 93600, ora_ts: Optional[int] = None) -> int:
        """Elimina i record 'scaduto' più vecchi di eta_sec (default 26h: una sessione Stripe
        può vivere fino a 24h — su-richiesta approvata — e finché il link è vivo il record
        DEVE esistere, così un pagamento su una prenotazione cancellata/scaduta viene
        riconosciuto e mai confermato alla cieca). Ritorna quanti rimossi.

        ⛔ 'rimborsato' NON si purga, e non è una dimenticanza (difetto misurato il
        2026-08-17). Quel record è l'UNICO posto dove vive lo `stripe_pi` del pagamento,
        cioè l'unico modo di restituire i soldi: senza di lui la riga resta nella lista dei
        rimborsi dovuti ma dichiara `manca: payment_intent` e il pulsante non c'è più. E la
        soglia si misura su `creato_ts`, che si scrive alla PRENOTAZIONE e non si aggiorna
        mai: chi cancellava giorni dopo aver prenotato era GIÀ oltre la soglia e perdeva il
        pulsante alla PRIMA pulizia — cioè nel caso normale, non in un caso raro. Lo stato
        gemello 'cancellata_host' non è mai stato purgato: ora i due si comportano uguale.
        Guardia: `test_LA_PURGA_NON_PUO_PORTARE_VIA_CHI_DEVE_RICEVERE_SOLDI`."""
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    "DELETE FROM pendenti WHERE stato='scaduto' AND creato_ts<?",
                    (ora - max(60, int(eta_sec)),))
            return cur.rowcount
        finally:
            con.close()

    def da_promemoriare(self, *, oggi: str, limit: int = 200) -> List[Dict[str, Any]]:
        """Prenotazioni PAGATE il cui check-in è arrivato (check_in <= oggi) e a cui non è
        ancora stato inviato il promemoria (promemoria_ts=0) e con email presente. Per il
        promemoria post-check-in ('tutto ok? / segnala un problema entro 24h')."""
        if not (isinstance(oggi, str) and oggi):
            return []
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 500 else 200
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT * FROM pendenti WHERE stato='pagato' AND check_in<=? "
                "AND promemoria_ts=0 AND email!='' ORDER BY check_in LIMIT ?",
                (oggi, lim)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def da_invitare_recensione(self, *, oggi: str, limit: int = 200) -> List[Dict[str, Any]]:
        """Prenotazioni PAGATE con soggiorno CONCLUSO (check_out < oggi) mai invitate a
        recensire e con email presente. Per l'email post-checkout stile Booking (C3
        2026-07-20): senza invito, il motore recensioni resta a secco."""
        if not (isinstance(oggi, str) and oggi):
            return []
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 500 else 200
        # finestra 14 giorni: al primo avvio NON si spammano i soggiorni antichi
        try:
            import datetime as _dt
            da = (_dt.date.fromisoformat(oggi) - _dt.timedelta(days=14)).isoformat()
        except Exception:
            return []
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT * FROM pendenti WHERE stato='pagato' AND check_out<? "
                "AND check_out>=? AND invito_recensione_ts=0 AND email!='' "
                "ORDER BY check_out LIMIT ?",
                (oggi, da, lim)).fetchall()
            return [self._riga(r) for r in righe]
        finally:
            con.close()

    def segna_invito_recensione(self, riferimento: Any, ts: Optional[int] = None) -> bool:
        if not (isinstance(riferimento, str) and riferimento):
            return False
        t = ts if isinstance(ts, int) and not isinstance(ts, bool) else self._now()
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE pendenti SET invito_recensione_ts=? "
                                  "WHERE riferimento=?", (t, riferimento))
            return bool(cur.rowcount)
        finally:
            con.close()

    def segna_promemoria(self, riferimento: Any, ts: Optional[int] = None) -> bool:
        if not (isinstance(riferimento, str) and riferimento):
            return False
        t = ts if isinstance(ts, int) and not isinstance(ts, bool) else self._now()
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE pendenti SET promemoria_ts=? WHERE riferimento=?",
                                  (t, riferimento))
            return bool(cur.rowcount)
        finally:
            con.close()

    def aggrega_costi_tecnici(self, *, limit: int = 20000) -> Dict[str, Any]:
        """PROSPETTO DELLA TARIFFA TECNICA (5% + 0,25 EUR; 7% se l'annuncio non e' in euro)
    — per il super-admin e il commercialista.

        Perche' esiste (buco trovato nell'audit del 2026-07-20): la tariffa tecnica finisce
        dentro la riga 'commissione' del giornale e NON viene mai stornata quando si rimborsa.
        Ma Stripe la sua fetta **non la restituisce**: su ogni prenotazione rimborsata quel
        costo resta a carico della piattaforma ed e' una PERDITA TECNICA reale, che prima non
        compariva da nessuna parte.

        Legge (sola lettura) i record dei pagamenti e separa:
          - `incassate`  : prenotazioni pagate e non rimborsate -> tariffa effettivamente coperta
          - `perdite`    : pagate e poi rimborsate/cancellate -> costo Stripe NON recuperato
        Il netto (`coperto_cents`) e' quanto la tariffa tecnica ha davvero coperto.
        Raggruppa anche per valuta: non si sommano mai valute diverse.
        """
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 100000 else 20000
        vuoto = {"conteggio": 0, "cents": 0}
        out: Dict[str, Any] = {"incassate": dict(vuoto), "perdite": dict(vuoto),
                               # ⛔ DUE VOCI NUOVE, 2026-08-17, e sono la riparazione di un
                               # errore che scalava: quello che Stripe TRATTIENE davvero, e
                               # quante prenotazioni non lo sanno. Vedi `salva_costo_gateway`.
                               "costo_stripe_irrecuperabile": dict(vuoto),
                               "costo_stripe_sconosciuto": dict(vuoto),
                               "coperto_cents": 0, "per_valuta": {}, "letti": 0}
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT stato, corpo_json FROM pendenti "
                "WHERE stato IN ('pagato','rimborsato','cancellata_host') "
                "ORDER BY rowid DESC LIMIT ?", (lim,)).fetchall()
        except Exception:
            logger.warning("aggrega_costi_tecnici fallita (ISOLATA)", exc_info=True)
            return out
        finally:
            con.close()
        for r in righe:
            out["letti"] += 1
            try:
                dj = _corpo_salvato(r["corpo_json"], "aggrega_costi_tecnici")
            except Exception:
                continue
            costo = dj.get("costo_pagamento_cents", 0)
            if not (isinstance(costo, int) and not isinstance(costo, bool) and costo > 0):
                continue
            valuta = str(dj.get("valuta") or "EUR")[:8].upper()
            persa = r["stato"] in ("rimborsato", "cancellata_host")
            chiave = "perdite" if persa else "incassate"
            if valuta == "EUR":             # DA4 (8/11): le altre monete stanno in `per_valuta`
                out[chiave]["conteggio"] += 1
                out[chiave]["cents"] += costo
            v = out["per_valuta"].setdefault(valuta, {"incassate_cents": 0, "perdite_cents": 0,
                                                      "conteggio": 0})
            v["conteggio"] += 1
            v["perdite_cents" if persa else "incassate_cents"] += costo
            # ⛔ LE DUE VOCI CHE MANCAVANO, e valgono solo sulle prenotazioni PERSE: e' li' che
            # il costo del gestore diventa irrecuperabile, perche' sul rimborso Stripe la sua
            # fetta NON la restituisce (misurato: `fee: 0` sulla riga di rimborso).
            if persa:
                reale = dj.get("costo_stripe_reale_cents")
                # IL BLOCCO SULLA CARTA ANNULLATO: Stripe non ha incassato niente, quindi non ha
                # trattenuto niente (misurato il 28/9: zero movimenti di saldo). E' un costo
                # NOTO, e vale zero -- non un dato che manca.
                if blocco_della_carta(dj)["stato"] == "annullato":
                    reale = 0
                if isinstance(reale, int) and not isinstance(reale, bool) and reale >= 0:
                    out["costo_stripe_irrecuperabile"]["conteggio"] += 1
                    out["costo_stripe_irrecuperabile"]["cents"] += reale
                else:
                    # ⛔ NIENTE RIPIEGO SULLA NOSTRA TARIFFA. Rimettere dentro `costo` sarebbe
                    # il difetto del 2026-08-17 rimesso al suo posto, con l'aria di essere
                    # stato verificato. Un buco DICHIARATO si colma; un buco riempito con una
                    # stima non lo trova piu' nessuno (sbaglio S7).
                    out["costo_stripe_sconosciuto"]["conteggio"] += 1
        out["coperto_cents"] = out["incassate"]["cents"] - out["perdite"]["cents"]
        # ETICHETTE FISCALI ESPLICITE (2026-07-21): il commercialista deve leggere la voce e
        # sapere subito cosa farne, senza interpretare.
        # ⛔ CORRETTE IL 2026-08-17, e non era un dettaglio di parole. `perdite` somma
        # `costo_pagamento_cents`, cioe' la NOSTRA tariffa: e' un RICAVO CHE NON ABBIAMO
        # INCASSATO, non un costo che abbiamo sostenuto. Chiamarla «commissione Stripe non
        # restituita» attribuiva a Stripe un numero che Stripe non ha mai visto, e gonfiava
        # una deduzione: su 200 EUR dichiarava 10,25 dove il costo vero e' ~3,25 (misurato sul
        # conto live). Le due voci ora sono separate e ognuna dice cosa e'.
        out["incassate"]["voce_fiscale"] = "Ricavo tecnico coperto (tariffa ribaltata all'host)"
        out["perdite"]["voce_fiscale"] = (
            "RICAVO TECNICO MANCATO — la tariffa tecnica non incassata su prenotazioni "
            "rimborsate/cancellate. NON e' un costo sostenuto: e' un mancato guadagno")
        out["costo_stripe_irrecuperabile"]["voce_fiscale"] = (
            "COSTO TECNICO IRRECUPERABILE — perdita deducibile (commissione del gestore di "
            "pagamento trattenuta e non restituita sul rimborso), letta dal gestore")
        out["costo_stripe_sconosciuto"]["voce_fiscale"] = (
            "NON DETERMINATO — prenotazioni rimborsate per cui la commissione effettiva del "
            "gestore non e' stata letta. NON e' zero: e' un dato che manca, e va recuperato "
            "prima di chiudere il periodo")
        return out

    def info(self, riferimento: Any) -> Optional[Dict[str, Any]]:
        if not (isinstance(riferimento, str) and riferimento):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM pendenti WHERE riferimento=?", (riferimento,)).fetchone()
        finally:
            con.close()
        return self._riga(r) if r is not None else None

    def per_payment_intent(self, pi: Any) -> Optional[Dict[str, Any]]:
        """La prenotazione pagata con `pi` (lo `stripe_pi` salvato dal webhook, il `blocco_pi`
        del blocco sulla carta, o il `penale_pi` della penale in struttura). C53-B1-4: le
        contestazioni della carta arrivano col solo
        payment_intent. None se nessuna. Sola lettura; un archivio illeggibile SOLLEVA (chi
        chiama risponde 503 e Stripe ritenta). `instr` restringe soltanto: decide il confronto
        esatto sui campi. Una riga rotta si salta; ma se contiene QUEL pagamento a parola intera
        e nessuna riga buona combacia, la ricerca SOLLEVA gridando (I9, decisione A, 12/11)."""
        if not (isinstance(pi, str) and pi.startswith("pi_")):
            return None
        con = self._apri()
        try:
            righe = con.execute("SELECT * FROM pendenti WHERE instr(corpo_json, ?) > 0",
                                (pi,)).fetchall()
        finally:
            con.close()
        rotta = None
        parola = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(pi) + r"(?![A-Za-z0-9_])")
        for r in righe:
            try:
                dj = _corpo_salvato(r["corpo_json"], "per_payment_intent", r["riferimento"])
            except json.JSONDecodeError:
                # I9 (decisione A): un corpo rotto che contiene QUESTO pagamento non si salta in
                # silenzio (la contestazione della banca non fermava i soldi), ma una riga buona
                # trovata dopo vince e la riga rotta di un ALTRO pagamento non ferma niente
                if rotta is None and parola.search(str(r["corpo_json"] or "")):
                    rotta = r["riferimento"]
                continue
            except ValueError:
                continue                  # JSON valido ma non un oggetto: non e' una prenotazione
            if pi in (dj.get("stripe_pi"), dj.get("blocco_pi"), dj.get("penale_pi")):
                return self._riga(r)
        if rotta is not None:
            logger.error("ARCHIVIO | codice: corpo_illeggibile | punto: per_payment_intent | "
                         "riferimento: %s | messaggio: il pagamento sta in una prenotazione dal "
                         "corpo rotto: niente si decide, va sistemato a mano",
                         re.sub(r"[^A-Za-z0-9:_.-]", "", str(rotta))[:64]
                         .replace("\r", "").replace("\n", ""))
            raise ValueError("corpo_illeggibile")
        return None


def crea_pagamenti_pendenti(percorso: str, *, orologio: Any = None) -> PagamentiPendenti:
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.row_factory = sqlite3.Row
        return PagamentiPendenti(lambda: _ConnCondivisa(con), orologio=orologio)

    def cf() -> sqlite3.Connection:
        c = sqlite3.connect(percorso, timeout=30)
        c.row_factory = sqlite3.Row
        return c
    return PagamentiPendenti(cf, orologio=orologio)
