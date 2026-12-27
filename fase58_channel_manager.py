"""
CORE_AUTO - Fase 58: Channel Manager / Inventario host in TEMPO REALE (anti-overbooking).

Il vero tallone d'Achille dei colossi (Booking/Agoda): l'inventario va aggiornato a
mano dall'host; se arriva una prenotazione da un'altra fonte (telefono, altra OTA,
walk-in) e l'host non aggiorna l'extranet, la stessa camera/tavolo risulta ancora
libera -> OVERBOOKING. Loro lo "risolvono" con penali contrattuali e migliaia di
persone. Noi lo risolviamo in AUTOMATICO, a costo zero di personale:

  1. INVENTARIO AUTORITATIVO unico (il NOSTRO database centrale): disponibilita' e
     prezzi netti per-giorno, per-alloggio. La vetrina (fase57) e il booking (fase34)
     LEGGONO questo, non interrogano l'host in tempo reale.
  2. PRENOTAZIONE ATOMICA anti-overbooking: bloccare l'inventario e' una transazione
     atomica che ricontrolla la capienza notte-per-notte; se anche una notte e' piena
     o chiusa, l'intera prenotazione e' rifiutata. Mai una camera venduta due volte.
  3. SINCRONIZZAZIONE MULTI-SORGENTE: ogni prenotazione/chiusura proveniente da una
     fonte esterna (altra OTA, iCal/PMS, walk-in) e' un EVENTO IDEMPOTENTE (chiave di
     dedup): l'at-least-once dei canali non scala mai due volte lo stesso evento ->
     l'inventario resta coerente automaticamente, azzerando l'overbooking senza sforzo.
  4. COMANDI MESSAGGISTICA "in due tap": l'host aggiorna la disponibilita' da WhatsApp/
     Telegram con un testo ("CHIUDI casa-mare 2026-07-01"); il parser e' BLINDATO
     (non solleva mai). Le NOTIFICHE istantanee al host sono un hook iniettabile e
     ISOLATO (se la notifica fallisce, la prenotazione resta valida).

Integrazione: `disponibile(alloggio_id, check_in, check_out)` ha ESATTAMENTE la firma
del provider che la Vetrina (fase57) inietta -> il Channel Manager E' la sorgente di
verita' della disponibilita' mostrata in vetrina, in tempo reale.

ANTI-OVERBOOKING - VINCITRICE DEL BENCHMARK (4 varianti x 10 stress concorrenti):
  V3 'transazione atomica per-notte (BEGIN IMMEDIATE) + re-check + idempotency-key'.
  Sotto N worker che prenotano la STESSA notte con 1 sola unita', esattamente UNO
  vince, gli altri sono rifiutati 'pieno'; zero doppie vendite. Le altre 3 perdono:
    - V1 read-then-write senza lock: TOCTOU -> vende due volte sotto concorrenza;
    - V2 lock globale di processo: corretto ma serializza TUTTO il throughput;
    - V4 compare-and-swap ottimistico: corretto ma storm di retry sotto alta contesa.
  L'idempotency-key rende l'evento exactly-once: un retry/duplicato (rete, webhook
  ripetuto, channel manager esterno) restituisce lo stesso esito senza riscalare.

DENARO: prezzi netti SOLO in centesimi INTERI. Float/bool/stringhe RIFIUTATI (fase56).
DUREVOLEZZA/CONCORRENZA come fase34/52: conn-per-operazione, WAL, BEGIN IMMEDIATE,
schema idempotente. SOPRAVVIVENZA TOTALE: input corrotti -> fail-closed; giorno non
caricato -> NON prenotabile (fail-closed, come le OTA); notifica giu' -> isolata.
"""
from __future__ import annotations

import datetime
import logging
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("core_auto.channel_manager")

MAX_CENTS = 1_000_000_00
MAX_UNITA = 100_000
MAX_NOTTI = 366            # tetto sul range di una singola prenotazione (anti-abuso)


def _intero(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _data_iso(s: Any) -> Optional[datetime.date]:
    if not isinstance(s, str):
        return None
    try:
        d = datetime.date.fromisoformat(s)
    except (ValueError, TypeError):
        return None
    # ⛔ SOLO AAAA-MM-GG (19/11 sera, sharp-edges): dal Python 3.11 -- la produzione --
    #    passano anche «20270905» e «2027-W36-1»; il resto del programma (l'ora d'arrivo della
    #    garanzia, i confronti fra date scritte) non le capisce e la tutela dell'ospite partiva
    #    dal pagamento invece che dall'arrivo.
    return d if d.isoformat() == s else None


def notti(check_in: Any, check_out: Any) -> Optional[List[str]]:
    """Notti [check_in, check_out) come liste di stringhe ISO (intervallo semi-aperto,
    come fase34). None se date invalide/incoerenti o range fuori tetto."""
    ci, co = _data_iso(check_in), _data_iso(check_out)
    if ci is None or co is None:
        return None
    n = (co - ci).days
    # ⛔ UNA condizione, `n < 1` (2026-09-05, «autorizzato» del fondatore): prima c'erano
    #    `ci >= co` qui sopra e `n <= 0` qui, che si coprivano a vicenda -- ogni guasto
    #    dell'una era mascherato dall'altra (mutanti equivalenti per costruzione), cioe'
    #    un pezzo di questa riga non lo guardava nessun test. Cosi' zero notti -> None.
    if n < 1 or n > MAX_NOTTI:
        return None
    return [(ci + datetime.timedelta(days=i)).isoformat() for i in range(n)]


# ─────────────────────────────────────────────────────────────────────────────
# Esiti
# ─────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class EsitoPrenotazione:
    ok: bool
    motivo: str                # '' se ok, altrimenti 'pieno'/'chiuso'/'min_notti'/...
    idempotente: bool = False  # True se replay di una idem-key gia' vista
    notti: int = 0


@dataclass(frozen=True)
class EsitoComando:
    ok: bool
    azione: str
    motivo: str = ""


@dataclass(frozen=True)
class ComandoHost:
    azione: str                # 'chiudi'|'apri'|'dispo'|'prezzo'
    alloggio_id: str
    giorno: str
    valore: Optional[int] = None


# ─────────────────────────────────────────────────────────────────────────────
# Channel Manager
# ─────────────────────────────────────────────────────────────────────────────
class ChannelManager:
    """Inventario host autoritativo + prenotazione atomica anti-overbooking +
    ingest multi-sorgente idempotente + comandi messaggistica.

    `notificatore`: callable iniettabile e ISOLATO invocato (best-effort) su ogni
    NUOVO blocco riuscito, con il payload-notifica per l'host."""

    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 notificatore: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self._conn_factory = conn_factory
        self._notifica = notificatore
        # Chi mostra il prezzo va avvisato quando il calendario cambia (vedi
        # `collega_specchio`). Nasce SPENTO: un inventario senza vetrina resta valido.
        self._specchio: Optional[Callable[[str], None]] = None
        self.inizializza_schema()

    def _apri(self) -> sqlite3.Connection:
        con = self._conn_factory()
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        return con

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""
                    CREATE TABLE IF NOT EXISTS inventario (
                        alloggio_id TEXT NOT NULL,
                        giorno TEXT NOT NULL,
                        unita_totali INTEGER NOT NULL DEFAULT 0,
                        unita_occupate INTEGER NOT NULL DEFAULT 0,
                        prezzo_netto_cents INTEGER NOT NULL DEFAULT 0,
                        chiuso INTEGER NOT NULL DEFAULT 0,
                        min_notti INTEGER NOT NULL DEFAULT 1,
                        aggiornato_ts TEXT NOT NULL,
                        PRIMARY KEY (alloggio_id, giorno))""")
                con.execute("""
                    CREATE TABLE IF NOT EXISTS movimenti (
                        idem_key TEXT PRIMARY KEY,
                        alloggio_id TEXT NOT NULL,
                        tipo TEXT NOT NULL,        -- 'blocco' | 'rilascio'
                        esito TEXT NOT NULL,
                        check_in TEXT,
                        check_out TEXT,
                        origine TEXT DEFAULT '',
                        ts TEXT NOT NULL)""")
                # per la lista paginata della dashboard host (filtro per alloggi
                # dell'host + ordine per data): senza, ogni pagina = scan completo
                # dei movimenti. idem_key e' gia' PK -> il check "rilasciato" resta O(1).
                con.execute("CREATE INDEX IF NOT EXISTS ix_movimenti_blocchi ON "
                            "movimenti(alloggio_id, tipo, esito, check_in)")
                # ── IL FEED ESTERNO NEI DUE VERSI (Blocco 2, casella 5) ──────────────
                # ⛔ UNA RIGA PER (giorno, FEED), non per giorno: senza il feed nella
                # chiave, «si riapre quando sparisce da QUEL feed e da NESSUN ALTRO» non
                # e' nemmeno esprimibile -- due calendari possono chiudere la stessa
                # notte, e chi sparisce per primo non deve riaprirla.
                con.execute("""
                    CREATE TABLE IF NOT EXISTS blocchi_esterni (
                        alloggio_id TEXT NOT NULL,
                        giorno TEXT NOT NULL,
                        feed_id TEXT NOT NULL,
                        visto_ts TEXT NOT NULL,
                        PRIMARY KEY (alloggio_id, giorno, feed_id))""")
                # ⛔ LO STATO DELL'HOST PRIMA DEL PRIMO BLOCCO ESTERNO. Fino al
                # 2026-09-07 il blocco esterno scriveva `unita_totali=0,
                # prezzo_netto_cents=0` SOPRA la riga dell'inventario: il prezzo
                # dell'host spariva, e con lui l'unica cosa a cui si sarebbe potuto
                # tornare. Riaprire non era «non implementato»: era IMPOSSIBILE per
                # costruzione. Qui la riga di prima si mette da parte, una volta sola,
                # e si rimette quando l'ultimo feed molla la notte.
                con.execute("""
                    CREATE TABLE IF NOT EXISTS inventario_prima_del_blocco (
                        alloggio_id TEXT NOT NULL,
                        giorno TEXT NOT NULL,
                        unita_totali INTEGER NOT NULL,
                        prezzo_netto_cents INTEGER NOT NULL,
                        chiuso INTEGER NOT NULL,
                        min_notti INTEGER NOT NULL,
                        salvato_ts TEXT NOT NULL,
                        PRIMARY KEY (alloggio_id, giorno))""")
        finally:
            con.close()

    def cancella_alloggio(self, alloggio_id: Any) -> int:
        """CANCELLAZIONE TOTALE di un alloggio (oblio/pulizia): inventario, movimenti, e
        anche i BLOCCHI ESTERNI con il loro stato messo da parte -- se restassero, un
        alloggio ricreato con lo stesso identificativo si troverebbe addosso le notti
        chiuse da un calendario di prima e nessuno saprebbe da dove vengono."""
        if not (isinstance(alloggio_id, str) and alloggio_id):
            return 0
        con = self._apri()
        try:
            with con:
                cur = con.execute("DELETE FROM inventario WHERE alloggio_id=?", (alloggio_id,))
                con.execute("DELETE FROM movimenti WHERE alloggio_id=?", (alloggio_id,))
                con.execute("DELETE FROM blocchi_esterni WHERE alloggio_id=?", (alloggio_id,))
                con.execute("DELETE FROM inventario_prima_del_blocco WHERE alloggio_id=?",
                            (alloggio_id,))
            # `max`, non `rowcount and rowcount > 0` (2026-09-05, «autorizzato»): -1 («non so»
            # di sqlite) e 0 valgono 0, e non c'e' un confronto che un altro mascheri.
            return max(0, cur.rowcount)
        finally:
            con.close()

    def svuota_calendario(self, alloggio_id: Any) -> int:
        """Toglie il CALENDARIO di un alloggio — giorni, blocchi esterni e lo stato messo da
        parte — e NON tocca `movimenti`: quello e' lo storico delle prenotazioni, che l'host
        legge dal suo pannello (`elenco_prenotazioni`) e che resta anche quando l'annuncio
        non c'e' piu'.

        ⛔ Nasce il 2026-09-15 («autorizzato» del fondatore): eliminare un annuncio lasciava
        i suoi giorni in archivio, e un annuncio ricreato con lo STESSO nome se li trovava
        addosso — `rispecchia_prezzo` ci leggeva la notte prenotabile piu' economica e la
        vetrina mostrava il prezzo di quello morto. In produzione erano rimasti due calendari
        orfani. Guardia: `test_elimina_annuncio.TestUnAnnuncioCANCELLATOSPARISCEDAVVERO`
        (vista ROSSA prima: `10 != 0` e `9000 != 100`).
        ⛔ NON e' `cancella_alloggio`: quella porta via anche i movimenti ed e' giusta per
        l'oblio (fase156), non per un host che cancella un annuncio sbagliato."""
        if not (isinstance(alloggio_id, str) and alloggio_id):
            return 0
        con = self._apri()
        try:
            with con:
                cur = con.execute("DELETE FROM inventario WHERE alloggio_id=?", (alloggio_id,))
                con.execute("DELETE FROM blocchi_esterni WHERE alloggio_id=?", (alloggio_id,))
                con.execute("DELETE FROM inventario_prima_del_blocco WHERE alloggio_id=?",
                            (alloggio_id,))
            return max(0, cur.rowcount)
        finally:
            con.close()

    def conta_alloggio(self, alloggio_id: Any) -> int:
        if not (isinstance(alloggio_id, str) and alloggio_id):
            return 0
        con = self._apri()
        try:
            r = con.execute("SELECT COUNT(*) FROM inventario WHERE alloggio_id=?",
                            (alloggio_id,)).fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    # ── WRITE host: set completo di un giorno ──────────────────────────────────
    def imposta_disponibilita(self, alloggio_id: str, giorno: str, *,
                              unita_totali: int, prezzo_netto_cents: int,
                              chiuso: bool = False, min_notti: int = 1) -> bool:
        """Imposta/aggiorna un giorno (fail-closed su input invalidi o se si tenta di
        scendere sotto le unita' gia' occupate)."""
        if not isinstance(alloggio_id, str) or not alloggio_id.strip():
            return False
        if _data_iso(giorno) is None:
            return False
        if not (_intero(unita_totali) and 0 <= unita_totali <= MAX_UNITA):
            return False
        if not (_intero(prezzo_netto_cents) and 0 <= prezzo_netto_cents <= MAX_CENTS):
            return False
        if not (_intero(min_notti) and 1 <= min_notti <= MAX_NOTTI):
            return False
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT unita_occupate FROM inventario WHERE alloggio_id=? AND giorno=?",
                (alloggio_id, giorno)).fetchone()
            occupate = row["unita_occupate"] if row else 0
            if unita_totali < occupate:           # mai sotto l'occupato reale
                con.execute("ROLLBACK")
                return False
            con.execute(
                "INSERT INTO inventario (alloggio_id, giorno, unita_totali, "
                "unita_occupate, prezzo_netto_cents, chiuso, min_notti, aggiornato_ts) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(alloggio_id, giorno) DO UPDATE SET "
                "unita_totali=excluded.unita_totali, "
                "prezzo_netto_cents=excluded.prezzo_netto_cents, "
                "chiuso=excluded.chiuso, min_notti=excluded.min_notti, "
                "aggiornato_ts=excluded.aggiornato_ts",
                (alloggio_id, giorno, unita_totali, occupate, prezzo_netto_cents,
                 int(bool(chiuso)), min_notti, ora))
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        # ⛔ QUI, E NON SUI PULSANTI DEL PANNELLO. Misurato il 2026-08-22: i posti che
        # scrivono l'inventario sono CINQUE (fase83 x3, fase82_ical_sync, fase62,
        # fase77_portability), e agganciare l'avviso a quelli visibili avrebbe lasciato
        # scoperto proprio il piu' pericoloso -- l'iCal, che scrive DA SOLO.
        # Lo scenario, con numeri: l'host ha la notte piu' economica a 80 EUR; un
        # calendario esterno gliela occupa; l'iCal la blocca (`unita_totali=0`); la notte
        # prenotabile piu' economica diventa 120 -- e la vetrina continuerebbe a dire 80.
        # La bugia tornerebbe DA SOLA, senza che nessuno abbia sbagliato niente. Sul
        # confine dei dati non si puo' dimenticare, nemmeno da chi scrivera' il sesto.
        # ⛔ E sta DOPO il `finally`, fuori dalla transazione: un avviso dentro il `try`
        # verrebbe intercettato dall'`except` qui sopra, che tenterebbe un ROLLBACK su una
        # transazione gia' COMMITtata e rilancerebbe -- l'host si vedrebbe fallire un
        # salvataggio che invece era riuscito.
        self._avvisa_lo_specchio(alloggio_id)
        return True

    def collega_specchio(self, callback: Optional[Callable[[str], None]]) -> None:
        """Collega CHI MOSTRA IL PREZZO, avvisato dopo ogni scrittura andata a buon fine.

        Sta qui e non nel costruttore per una ragione precisa: la vetrina ha bisogno
        dell'inventario (per sapere il prezzo minimo) e l'inventario ha bisogno della
        vetrina (per aggiornarla). Nel costruttore sarebbe un uovo-e-gallina; cablato
        dopo, in `fase81`, ognuno dei due esiste gia' quando serve all'altro.
        """
        self._specchio = callback

    def _avvisa_lo_specchio(self, alloggio_id: str) -> None:
        """⛔ ISOLATO, e la scelta e' deliberata: se il ricalcolo del prezzo esplode, la
        scrittura del calendario resta BUONA. Meglio una vetrina con un prezzo vecchio --
        che la guardia `collaudi/prezzi_coerenti.py` trovera' e dira' -- che un host
        che non riesce piu' a salvare le sue date.

        ⛔ MA NON TACE: `error`, non `warning`. Un ricalcolo che fallisce in silenzio
        riporta la vetrina a mentire senza che nessuno lo sappia.
        """
        if self._specchio is None:
            return
        try:
            self._specchio(str(alloggio_id))
        except Exception:
            # `alloggio_id` arriva dall'esterno: le andate a capo si tolgono PRIMA di
            # scrivere nel registro, se no una riga sola puo' fingersene due (CodeQL
            # log-injection: e' la forma che riconosce).
            logger.error(
                "specchio del prezzo fallito per l'alloggio %s: la vetrina puo' essere "
                "rimasta a un prezzo vecchio (scrittura del calendario INVARIATA)",
                str(alloggio_id).replace("\n", " ").replace("\r", " "), exc_info=True)

    def prezzo_minimo_prenotabile(self, alloggio_id: Any, da: Any, a: Any) -> Optional[int]:
        """Il prezzo della notte PRENOTABILE piu' economica in [da, a], estremi inclusi.
        `None` se non ce n'e' NEMMENO UNA -- e `None` non e' zero: vuol dire «non ho un
        numero onesto da mostrare», e chi chiama deve lasciare le cose come stanno invece
        di inventarne uno.

        ⛔ PRENOTABILE, non «presente»: si scartano i giorni chiusi dall'host, quelli
        senza unita' libere e quelli a prezzo zero (che `fase59_concierge` rifiuta con
        `non_quotabile`). Un giorno che l'ospite non puo' comprare non puo' fare da
        prezzo in vetrina -- e' la trappola vista sui dati veri il 2026-08-22, dove una
        notte a 1,00 EUR gia' PASSATA avrebbe fatto sembrare onesta una vetrina che
        mentiva di 90 volte.

        ⚠️ Il soggiorno minimo (`min_notti`) NON entra: una notte puo' risultare
        prenotabile da sola e non esserlo davvero se l'host chiede almeno 3 notti. Il
        numero e' quindi una stima OTTIMISTA, e la cassa puo' solo costare di piu'. Sta
        scritto anche in `collaudi/prezzi_coerenti.py`, che misura la stessa cosa per
        conto suo.
        """
        prezzi = []
        for g in self.stato_range(str(alloggio_id), str(da), str(a)).values():
            if int(g.get("chiuso", 0) or 0):
                continue
            if int(g.get("unita_totali", 0) or 0) - int(g.get("unita_occupate", 0) or 0) <= 0:
                continue
            p = g.get("prezzo_netto_cents")
            if not _intero(p) or p <= 0:
                continue
            prezzi.append(int(p))
        return min(prezzi) if prezzi else None

    def prezzo_piu_comune(self, alloggio_id: Any, da: Any) -> Optional[int]:
        """Il prezzo che hanno piu' giorni da `da` in poi (a parita', il piu' alto): e' il base
        degli annunci nati prima che il base avesse una colonna sua (fase57). Il minimo no: e'
        il giorno speciale piu' economico. None se non c'e' calendario."""
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()) or _data_iso(da) is None:
            return None
        con = self._apri()
        try:
            r = con.execute(
                "SELECT prezzo_netto_cents FROM inventario WHERE alloggio_id=? AND giorno>=? "
                "AND prezzo_netto_cents>0 GROUP BY prezzo_netto_cents "
                "ORDER BY COUNT(*) DESC, prezzo_netto_cents DESC LIMIT 1",
                (alloggio_id, da)).fetchone()
        finally:
            con.close()
        return int(r[0]) if r else None

    def segui_prezzo_base(self, alloggio_id: Any, da: Any, vecchio_cents: Any,
                          nuovo_cents: Any) -> Dict[str, int]:
        """IL PREZZO DELL'ANNUNCIO E' IL PREZZO BASE: i giorni da `da` in poi che avevano il
        base vecchio passano al nuovo, in una transazione sola.

        ⛔ Nasce dal giro dell'host vero del 30/10 (il fondatore: «clicco modifica, cambio la
        cifra, salvo e risulta ancora quello vecchio»): `rispecchia_prezzo` ricopiava sopra il
        prezzo nuovo il minimo del calendario, cioe' il vecchio. Come su Airbnb (aiuto 37 e
        474): cambiare il base sposta i giorni che lo avevano e lascia stare gli altri, che si
        contano per dirlo all'host:
          speciali   giorni ancora in vendita con un prezzo DIVERSO dal base vecchio: l'host
                     l'ha scelto apposta;
          prenotati  giorni TUTTI venduti (a qualunque prezzo): non c'e' piu' niente da vendere.
        Un giorno con una camera venduta e altre libere SEGUE: e' ancora in vendita, e al prezzo
        vecchio l'ospite pagherebbe di nuovo quello che l'host ha appena cambiato.
        ⚠️ LIMITE NOTO, non nato qui: il cruscotto ricalcola l'incasso di una prenotazione dai
        prezzi dei suoi giorni (fase83 `_revenue_prenotazione`), quindi su quel giorno mostra il
        prezzo nuovo anche per la camera gia' venduta. I soldi veri non cambiano (li fissa il
        preventivo); e' scritto in RIPRENDI_QUI.md.
        ⛔ Segue anche il prezzo MESSO DA PARTE da un blocco del calendario esterno: e' quello
        che torna quando la notte si libera, e se restasse il vecchio il vecchio tornerebbe da
        solo.
        Ritorna {"aggiornati", "speciali", "prenotati"}: tutto zero se non c'e' niente da fare."""
        esito = {"aggiornati": 0, "speciali": 0, "prenotati": 0}
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()) or _data_iso(da) is None:
            return esito
        if not (_intero(vecchio_cents) and _intero(nuovo_cents)
                and 0 < vecchio_cents <= MAX_CENTS and 0 < nuovo_cents <= MAX_CENTS):
            return esito
        if vecchio_cents == nuovo_cents:
            return esito
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            # «tutto venduto» = unita_occupate>0 AND unita_occupate>=unita_totali
            esito["speciali"] = con.execute(
                "SELECT COUNT(*) FROM inventario WHERE alloggio_id=? AND giorno>=? "
                "AND prezzo_netto_cents>0 AND prezzo_netto_cents<>? "
                "AND NOT (unita_occupate>0 AND unita_occupate>=unita_totali)",
                (alloggio_id, da, vecchio_cents)).fetchone()[0]
            esito["prenotati"] = con.execute(
                "SELECT COUNT(*) FROM inventario WHERE alloggio_id=? AND giorno>=? "
                "AND unita_occupate>0 AND unita_occupate>=unita_totali",
                (alloggio_id, da)).fetchone()[0]
            cur = con.execute(
                "UPDATE inventario SET prezzo_netto_cents=?, aggiornato_ts=? "
                "WHERE alloggio_id=? AND giorno>=? AND prezzo_netto_cents=? "
                "AND NOT (unita_occupate>0 AND unita_occupate>=unita_totali)",
                (nuovo_cents, ora, alloggio_id, da, vecchio_cents))
            esito["aggiornati"] = max(0, cur.rowcount)
            cur = con.execute(
                "UPDATE inventario_prima_del_blocco SET prezzo_netto_cents=? "
                "WHERE alloggio_id=? AND giorno>=? AND prezzo_netto_cents=?",
                (nuovo_cents, alloggio_id, da, vecchio_cents))
            esito["aggiornati"] += max(0, cur.rowcount)
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
        # DOPO il COMMIT, come in `imposta_disponibilita`: la vetrina rilegge il minimo vero
        if esito["aggiornati"]:
            self._avvisa_lo_specchio(alloggio_id)
        return esito

    def _muta_giorno(self, alloggio_id: str, giorno: str, **campi: Any) -> bool:
        """Aggiornamento parziale (per i comandi). Crea la riga se assente."""
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM inventario WHERE alloggio_id=? AND giorno=?",
                (alloggio_id, giorno)).fetchone()
            cur = {
                "unita_totali": row["unita_totali"] if row else 0,
                "unita_occupate": row["unita_occupate"] if row else 0,
                "prezzo_netto_cents": row["prezzo_netto_cents"] if row else 0,
                "chiuso": row["chiuso"] if row else 0,
                "min_notti": row["min_notti"] if row else 1,
            }
            cur.update({k: v for k, v in campi.items() if v is not None})
            if cur["unita_totali"] < cur["unita_occupate"]:
                con.execute("ROLLBACK")
                return False
            con.execute(
                "INSERT INTO inventario (alloggio_id, giorno, unita_totali, "
                "unita_occupate, prezzo_netto_cents, chiuso, min_notti, aggiornato_ts) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(alloggio_id, giorno) DO UPDATE SET "
                "unita_totali=excluded.unita_totali, "
                "prezzo_netto_cents=excluded.prezzo_netto_cents, "
                "chiuso=excluded.chiuso, min_notti=excluded.min_notti, "
                "aggiornato_ts=excluded.aggiornato_ts",
                (alloggio_id, giorno, cur["unita_totali"], cur["unita_occupate"],
                 cur["prezzo_netto_cents"], int(cur["chiuso"]), cur["min_notti"], ora))
            con.execute("COMMIT")
            return True
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    # ── READ: disponibilita' (firma compatibile col provider della Vetrina fase57) ──
    def disponibile(self, alloggio_id: int, check_in: str, check_out: str) -> Optional[bool]:
        notti_list = notti(check_in, check_out)
        if notti_list is None:
            return None
        aid = str(alloggio_id)
        con = self._apri()
        try:
            for i, g in enumerate(notti_list):
                row = con.execute(
                    "SELECT unita_totali, unita_occupate, chiuso, min_notti FROM inventario "
                    "WHERE alloggio_id=? AND giorno=?", (aid, g)).fetchone()
                if row is None or row["chiuso"] or row["unita_occupate"] >= row["unita_totali"]:
                    return False
                # COERENZA col book (blocca, STESSA riga): un soggiorno piu' corto del minimo
                # NON e' prenotabile -> non e' "disponibile". Senza, ricerca/quote diceva LIBERO
                # e poi il book rifiutava con 409 min_notti (preventivo fantasma).
                if i == 0 and len(notti_list) < row["min_notti"]:
                    return False
            return True
        finally:
            con.close()

    def prima_finestra(self, alloggio_id: Any, da: Any, a: Any,
                       n_notti: Any) -> Optional[Tuple[str, str]]:
        """DATE FLESSIBILI: prima finestra di `n_notti` notti consecutive DISPONIBILE dentro
        [da, a). Ritorna (check_in, check_out) ISO oppure None. BLINDATO: input invalido/
        intervallo troppo largo -> None. Una query O(giorni) per finestra, cache-friendly."""
        d0, d1 = _data_iso(da), _data_iso(a)
        try:
            n = int(n_notti)
        except (TypeError, ValueError):
            return None
        # ⛔ Quattro controlli SEPARATI e ognuno visibile (2026-09-05, «autorizzato»): prima
        #    `n <= 0`, `n > MAX_NOTTI` e `span <= 0` stavano in due `or` e ogni loro guasto
        #    era mascherato da `disponibile` (una finestra di zero notti, o piu' larga del
        #    periodo, non risulta mai disponibile) -- mutanti equivalenti per costruzione.
        #    `n > span` dice la cosa vera: una finestra piu' larga del periodo non ci sta,
        #    e con span <= 120 il vecchio tetto MAX_NOTTI non poteva mai scattare.
        if d0 is None or d1 is None:
            return None
        if n < 1:
            return None
        span = (d1 - d0).days
        if span < 1 or span > 120:                  # tetto anti-abuso sull'ampiezza
            return None
        if n > span:
            return None
        ultimo = d1 - datetime.timedelta(days=n)    # co = inizio+n deve stare dentro [da, a)
        d = d0
        while d <= ultimo:
            ci = d.isoformat()
            co = (d + datetime.timedelta(days=n)).isoformat()
            if self.disponibile(alloggio_id, ci, co) is True:
                return (ci, co)
            d += datetime.timedelta(days=1)
        return None

    def stato_giorno(self, alloggio_id: str, giorno: str) -> Optional[Dict[str, Any]]:
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM inventario WHERE alloggio_id=? AND giorno=?",
                            (str(alloggio_id), giorno)).fetchone()
            return dict(r) if r else None
        finally:
            con.close()

    def stato_range(self, alloggio_id: str, da: str, a: str) -> Dict[str, Dict[str, Any]]:
        """Tutte le righe inventario [da, a] (estremi INCLUSI) in UNA connessione e UNA
        query: {giorno: riga}, stessa forma di stato_giorno. VINCITRICE del benchmark
        (query unica BETWEEN vs conn-per-giorno vs conn-unica-N-SELECT): 1.7ms contro
        362ms per una vista di 366 giorni, 21ms contro 2400ms sotto scrittore
        concorrente. Read-only; input non-data -> {} (fail-closed)."""
        if _data_iso(da) is None or _data_iso(a) is None:
            return {}
        con = self._apri()
        try:
            rows = con.execute(
                "SELECT * FROM inventario WHERE alloggio_id=? AND giorno BETWEEN ? AND ?",
                (str(alloggio_id), da, a)).fetchall()
            return {r["giorno"]: dict(r) for r in rows}
        finally:
            con.close()

    # ── IL FEED ESTERNO NEI DUE VERSI (Blocco 2, casella 5) ────────────────────────
    # Un blocco esterno NON e' una sovrascrittura dell'inventario: e' un OGGETTO con
    # un'origine (quale feed) che vive in `blocchi_esterni`. La riga dell'inventario
    # resta la PROIEZIONE di quegli oggetti sullo stato dell'host -- e la proiezione si
    # puo' disfare, la sovrascrittura no. Il percorso che decide se una notte e'
    # prenotabile (`disponibile`, `blocca`, `calendario`) NON cambia di una riga: legge
    # l'inventario come ha sempre fatto.

    def feed_giorni(self, alloggio_id: Any, feed_id: Any) -> List[str]:
        """I giorni che QUESTO feed tiene chiusi adesso. Lista vuota su input invalido."""
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()):
            return []
        if not (isinstance(feed_id, str) and feed_id.strip()):
            return []
        con = self._apri()
        try:
            rows = con.execute(
                "SELECT giorno FROM blocchi_esterni WHERE alloggio_id=? AND feed_id=? "
                "ORDER BY giorno", (alloggio_id, feed_id)).fetchall()
            return [r["giorno"] for r in rows]
        finally:
            con.close()

    def stato_prima_del_blocco(self, alloggio_id: Any,
                               giorno: Any) -> Optional[Dict[str, Any]]:
        """Lo stato che l'host aveva su quella notte PRIMA che un feed la chiudesse, o
        `None` se nessun feed la tiene chiusa.

        ⛔ NON e' diagnostica ornamentale (D19): una difesa che non si puo' interrogare e'
        indistinguibile da una difesa rotta, e questa si accorgerebbe del guasto solo il
        giorno in cui una notte torna libera al prezzo sbagliato. Da qui un collaudo -- e
        una persona -- vedono che lo stato di prima esiste davvero, mentre la notte e'
        ancora chiusa."""
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()):
            return None
        if _data_iso(giorno) is None:
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM inventario_prima_del_blocco WHERE "
                            "alloggio_id=? AND giorno=?",
                            (alloggio_id, giorno)).fetchone()
            return dict(r) if r else None
        finally:
            con.close()

    def chi_chiude(self, alloggio_id: Any, giorno: Any) -> List[str]:
        """Quali feed tengono chiusa QUESTA notte, adesso. Vuota se nessuno.

        E' la domanda «un blocco esterno e' un oggetto con un'origine?» fatta alla
        macchina invece che a una colonna: chi legge non deve sapere dove sono scritti."""
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()):
            return []
        if _data_iso(giorno) is None:
            return []
        con = self._apri()
        try:
            rows = con.execute("SELECT feed_id FROM blocchi_esterni WHERE alloggio_id=? "
                               "AND giorno=? ORDER BY feed_id",
                               (alloggio_id, giorno)).fetchall()
            return [r["feed_id"] for r in rows]
        finally:
            con.close()

    def feed_applica(self, alloggio_id: Any, feed_id: Any,
                     giorni: Any) -> Dict[str, Any]:
        """Sostituisce l'insieme dei giorni chiusi da QUESTO feed e proietta il risultato.

        Ritorna, e ogni voce e' un numero che si puo' controllare:
          chiusi           notti chiuse adesso da questo feed
          riaperte         notti tornate allo stato di PRIMA (nessun altro feed le teneva)
          tenute_da_altri  sparite da questo feed ma chiuse da un altro -> restano chiuse
          mano_dell_host   sparite da questo feed, ma l'host le aveva toccate -> non tocco
          occupate         non chiudibili: c'e' gia' un'occupazione vera (fail-safe fase58)

        ⛔ TUTTO IN UNA TRANSAZIONE SOLA: fra il «togli il blocco» e il «rimetti lo stato
        di prima» non deve poter passare nessuno, altrimenti esiste un istante in cui la
        notte e' libera al prezzo sbagliato -- e quello e' l'istante in cui qualcuno
        prenota.
        """
        vuoto = {"chiusi": 0, "riaperte": 0, "tenute_da_altri": 0,
                 "mano_dell_host": 0, "occupate": 0}
        if not (isinstance(alloggio_id, str) and alloggio_id.strip()):
            return vuoto
        if not (isinstance(feed_id, str) and feed_id.strip()):
            return vuoto
        if not isinstance(giorni, (list, tuple, set, frozenset)):
            return vuoto
        voluti = sorted({g for g in giorni
                         if isinstance(g, str) and _data_iso(g) is not None})
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        esito = dict(vuoto)
        con = self._apri()
        try:
            # ⛔ LE TABELLE SI ASSICURANO QUI, e non e' ridondanza con `inizializza_schema`.
            # Una base dati NATA PRIMA del 2026-09-07 non le ha, e chi la usa non rilancia
            # `inizializza_schema` per forza. Senza questa riga il primo feed su un database
            # vecchio solleverebbe «no such table», il sincronizzatore lo isolerebbe, e le
            # notti occupate su un'OTA smetterebbero di chiudersi **in silenzio**: cioe' la
            # stessa notte venduta due volte. Costa una CREATE IF NOT EXISTS.
            con.execute("CREATE TABLE IF NOT EXISTS blocchi_esterni ("
                        "alloggio_id TEXT NOT NULL, giorno TEXT NOT NULL, "
                        "feed_id TEXT NOT NULL, visto_ts TEXT NOT NULL, "
                        "PRIMARY KEY (alloggio_id, giorno, feed_id))")
            con.execute("CREATE TABLE IF NOT EXISTS inventario_prima_del_blocco ("
                        "alloggio_id TEXT NOT NULL, giorno TEXT NOT NULL, "
                        "unita_totali INTEGER NOT NULL, prezzo_netto_cents INTEGER NOT NULL, "
                        "chiuso INTEGER NOT NULL, min_notti INTEGER NOT NULL, "
                        "salvato_ts TEXT NOT NULL, PRIMARY KEY (alloggio_id, giorno))")
            con.execute("BEGIN IMMEDIATE")
            prima = {r["giorno"] for r in con.execute(
                "SELECT giorno FROM blocchi_esterni WHERE alloggio_id=? AND feed_id=?",
                (alloggio_id, feed_id)).fetchall()}
            spariti = sorted(prima - set(voluti))
            for g in voluti:
                con.execute(
                    "INSERT INTO blocchi_esterni (alloggio_id, giorno, feed_id, visto_ts) "
                    "VALUES (?,?,?,?) ON CONFLICT(alloggio_id, giorno, feed_id) "
                    "DO UPDATE SET visto_ts=excluded.visto_ts",
                    (alloggio_id, g, feed_id, ora))
            for g in spariti:
                con.execute("DELETE FROM blocchi_esterni WHERE alloggio_id=? AND "
                            "giorno=? AND feed_id=?", (alloggio_id, g, feed_id))

            for g in sorted(set(voluti) | set(spariti)):
                restano = con.execute(
                    "SELECT COUNT(*) AS n FROM blocchi_esterni WHERE alloggio_id=? AND "
                    "giorno=?", (alloggio_id, g)).fetchone()["n"]
                riga = con.execute(
                    "SELECT * FROM inventario WHERE alloggio_id=? AND giorno=?",
                    (alloggio_id, g)).fetchone()
                if restano:
                    if riga is not None and riga["unita_occupate"] > 0:
                        # FAIL-SAFE storico di fase58: non si scende MAI sotto l'occupato
                        # vero. Una notte gia' venduta da noi non la chiude un calendario.
                        esito["occupate"] += 1
                        continue
                    if riga is not None and riga["unita_totali"] == 0 \
                            and riga["prezzo_netto_cents"] == 0:
                        continue                       # gia' chiusa: niente da fare
                    stato = {
                        "unita_totali": riga["unita_totali"] if riga else 0,
                        "prezzo_netto_cents": riga["prezzo_netto_cents"] if riga else 0,
                        "chiuso": riga["chiuso"] if riga else 0,
                        "min_notti": riga["min_notti"] if riga else 1,
                    }
                    con.execute(
                        "INSERT INTO inventario_prima_del_blocco (alloggio_id, giorno, "
                        "unita_totali, prezzo_netto_cents, chiuso, min_notti, salvato_ts) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(alloggio_id, giorno) DO NOTHING",
                        (alloggio_id, g, stato["unita_totali"],
                         stato["prezzo_netto_cents"], int(stato["chiuso"]),
                         stato["min_notti"], ora))
                    con.execute(
                        "INSERT INTO inventario (alloggio_id, giorno, unita_totali, "
                        "unita_occupate, prezzo_netto_cents, chiuso, min_notti, "
                        "aggiornato_ts) VALUES (?,?,0,?,0,?,?,?) "
                        "ON CONFLICT(alloggio_id, giorno) DO UPDATE SET "
                        "unita_totali=0, prezzo_netto_cents=0, aggiornato_ts=excluded.aggiornato_ts",
                        (alloggio_id, g, riga["unita_occupate"] if riga else 0,
                         int(stato["chiuso"]), stato["min_notti"], ora))
                    esito["chiusi"] += 1
                    continue

                salvato = con.execute(
                    "SELECT * FROM inventario_prima_del_blocco WHERE alloggio_id=? AND "
                    "giorno=?", (alloggio_id, g)).fetchone()
                if salvato is None:
                    continue
                # ⛔ «...e solo se l'host non l'ha toccata nel frattempo». Come lo si sa
                # senza chiedere all'host: la riga deve essere ANCORA quella che abbiamo
                # scritto noi (0 unita', 0 prezzo). Se e' diversa, l'ha cambiata lui dopo
                # il blocco, e la sua mano vince sempre sul nostro ripristino.
                if riga is None or riga["unita_totali"] != 0 \
                        or riga["prezzo_netto_cents"] != 0:
                    esito["mano_dell_host"] += 1
                else:
                    con.execute(
                        "UPDATE inventario SET unita_totali=?, prezzo_netto_cents=?, "
                        "chiuso=?, min_notti=?, aggiornato_ts=? WHERE alloggio_id=? AND "
                        "giorno=?",
                        (salvato["unita_totali"], salvato["prezzo_netto_cents"],
                         int(salvato["chiuso"]), salvato["min_notti"], ora,
                         alloggio_id, g))
                    esito["riaperte"] += 1
                con.execute("DELETE FROM inventario_prima_del_blocco WHERE alloggio_id=? "
                            "AND giorno=?", (alloggio_id, g))

            for g in spariti:
                restano = con.execute(
                    "SELECT COUNT(*) AS n FROM blocchi_esterni WHERE alloggio_id=? AND "
                    "giorno=?", (alloggio_id, g)).fetchone()["n"]
                if restano:
                    esito["tenute_da_altri"] += 1
            con.execute("COMMIT")
            # ⛔ LO SPECCHIO VA AVVISATO, e me l'ha insegnato un collaudo che esisteva gia'.
            # Chiudere una notte scrivendo diretto nel database e non dirlo alla vetrina e'
            # il modo di rompersi numero 2 -- «il pezzo e' perfetto e non e' collegato»:
            # l'inventario diceva il vero e il sito continuava ad attirare con «da 80 EUR»
            # su una notte che non si comprava piu'. L'ha preso
            # `test_prezzo_vetrina_e_cassa.test_L_ICAL_CHE_BLOCCA_LA_NOTTE_ECONOMICA_ALZA_LA_VETRINA`.
            # DOPO il COMMIT e solo se qualcosa e' cambiato: dentro la transazione il
            # ricalcolo leggerebbe uno stato non ancora scritto.
            if esito["chiusi"] or esito["riaperte"]:
                self._avvisa_lo_specchio(alloggio_id)
            return esito
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def elenco_prenotazioni(self, *, alloggio_id: Optional[str] = None,
                            limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """Prenotazioni attive (blocco occupato) per la dashboard admin, con lo stato di
        rilascio (rimborso). Read-only. `offset` salta le prime righe: e' la pagina del
        pannello admin (D16 della prova vera del 29/9: senza, dalla 101esima sparivano)."""
        limit = limit if (isinstance(limit, int) and not isinstance(limit, bool)
                          and 0 < limit <= 500) else 50
        # `max(offset, 0)` e non `offset > 0` nella condizione: su 0 «>» e «>=» davano lo
        # stesso risultato, e il mutante del confine era vivo per costruzione (giro 2, 22/10).
        offset = max(offset, 0) if (isinstance(offset, int)
                                    and not isinstance(offset, bool)) else 0
        sql = ("SELECT m.idem_key, m.alloggio_id, m.check_in, m.check_out, m.origine, "
               "m.ts, (SELECT COUNT(*) FROM movimenti r WHERE r.idem_key = "
               "'rilascio:' || m.idem_key) AS rilasciato "
               "FROM movimenti m WHERE m.tipo='blocco' AND m.esito='occupato'")
        par: List[Any] = []
        if isinstance(alloggio_id, str) and alloggio_id:
            sql += " AND m.alloggio_id=?"
            par.append(alloggio_id)
        sql += " ORDER BY m.ts DESC, m.rowid DESC LIMIT ? OFFSET ?"
        par.extend((limit, offset))
        con = self._apri()
        try:
            righe = con.execute(sql, par).fetchall()
        finally:
            con.close()
        return [{"idem_key": r["idem_key"], "alloggio_id": r["alloggio_id"],
                 "check_in": r["check_in"], "check_out": r["check_out"],
                 "origine": r["origine"], "ts": r["ts"],
                 "rimborsato": bool(r["rilasciato"])} for r in righe]

    def conta_elenco_prenotazioni(self, *, alloggio_id: Optional[str] = None) -> int:
        """Quante righe ha `elenco_prenotazioni` in tutto, contate dal database: e' il totale
        delle pagine del pannello admin."""
        sql = "SELECT COUNT(*) FROM movimenti WHERE tipo='blocco' AND esito='occupato'"
        par: List[Any] = []
        if isinstance(alloggio_id, str) and alloggio_id:
            sql += " AND alloggio_id=?"
            par.append(alloggio_id)
        con = self._apri()
        try:
            r = con.execute(sql, par).fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    @staticmethod
    def _dove_lista(alloggi: List[str], vista: str, escludi_idem: List[str]) -> str:
        """WHERE condiviso di lista+conteggio paginati: blocchi occupati degli alloggi
        dati, spaccati per vista. 'attive' = nessun rilascio registrato (prenotazione
        viva); 'archivio' = rilasciata (rimborso/cancellazione). Il rilascio si legge
        dal movimento gemello 'rilascio:<idem>' -> lookup su PK, O(1) per riga.
        `escludi_idem`: blocchi da NON considerare (le richieste 'su richiesta' ancora
        da approvare tengono la stanza ma NON sono prenotazioni: sono uno STATO del
        flusso, mostrato a parte -> senza esclusione comparirebbero DOPPIE). Filtro in
        SQL: pagine e conteggi restano ESATTI."""
        segnaposti = ",".join("?" for _ in alloggi)
        esiste = ("EXISTS (SELECT 1 FROM movimenti r WHERE r.idem_key = "
                  "'rilascio:' || m.idem_key)")
        sql = ("FROM movimenti m WHERE m.tipo='blocco' AND m.esito='occupato' "
               "AND m.alloggio_id IN (%s) AND %s%s"
               % (segnaposti, "NOT " if vista == "attive" else "", esiste))
        if escludi_idem:
            sql += " AND m.idem_key NOT IN (%s)" % ",".join("?" for _ in escludi_idem)
        return sql

    @staticmethod
    def _alloggi_puliti(alloggi: Any) -> List[str]:
        if not isinstance(alloggi, (list, tuple)):
            return []
        return [a for a in alloggi if isinstance(a, str) and a][:200]

    @staticmethod
    def _idem_puliti(escludi_idem: Any) -> List[str]:
        if not isinstance(escludi_idem, (list, tuple)):
            return []
        return [x for x in escludi_idem if isinstance(x, str) and x][:200]

    def conta_prenotazioni(self, *, alloggi: Any, vista: str = "attive",
                           escludi_idem: Any = None) -> int:
        """Quante prenotazioni ha la vista (per il pager e i contatori dei tab).
        COUNT eseguito DAL database: al client non viaggia mai la lista intera."""
        alloggi = self._alloggi_puliti(alloggi)
        if not alloggi:
            return 0
        if vista not in ("attive", "archivio"):
            vista = "attive"
        escl = self._idem_puliti(escludi_idem)
        con = self._apri()
        try:
            r = con.execute("SELECT COUNT(*) " + self._dove_lista(alloggi, vista, escl),
                            alloggi + escl).fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    def elenco_prenotazioni_pagina(self, *, alloggi: Any, vista: str = "attive",
                                   limit: int = 10, offset: int = 0,
                                   escludi_idem: Any = None
                                   ) -> List[Dict[str, Any]]:
        """PAGINA di prenotazioni per la dashboard host: filtro (alloggi dell'host +
        vista attive/archivio), ordine e TAGLIO fatti dal DATABASE (LIMIT ? OFFSET ?).
        Restituisce ESATTAMENTE al massimo `limit` righe: il carico trasmesso e'
        proporzionale alla pagina, mai alla storia. Ordine stabile e deterministico
        (check_in DESC, rowid DESC come spareggio) -> pagine senza doppioni ne' buchi
        a dati fermi. limit e' CLAMPATO 1..50 (un valore ostile non scarica il mondo)."""
        alloggi = self._alloggi_puliti(alloggi)
        if not alloggi:
            return []
        if vista not in ("attive", "archivio"):
            vista = "attive"
        lim = limit if (isinstance(limit, int) and not isinstance(limit, bool)) else 10
        lim = max(1, min(50, lim))
        off = offset if (isinstance(offset, int) and not isinstance(offset, bool)) else 0
        off = max(0, min(10**9, off))
        escl = self._idem_puliti(escludi_idem)
        sql = ("SELECT m.idem_key, m.alloggio_id, m.check_in, m.check_out, "
               "m.origine, m.ts " + self._dove_lista(alloggi, vista, escl) +
               " ORDER BY m.check_in DESC, m.rowid DESC LIMIT ? OFFSET ?")
        con = self._apri()
        try:
            righe = con.execute(sql, alloggi + escl + [lim, off]).fetchall()
        finally:
            con.close()
        return [{"idem_key": r["idem_key"], "alloggio_id": r["alloggio_id"],
                 "check_in": r["check_in"], "check_out": r["check_out"],
                 "origine": r["origine"], "ts": r["ts"],
                 "rimborsato": vista == "archivio"} for r in righe]

    def metriche(self, *, alloggio_id: Optional[str] = None,
                 da: Optional[str] = None, a: Optional[str] = None) -> Dict[str, int]:
        """Metriche per la dashboard host (aggregati SQL O(1)): revenue (occupate x
        prezzo), occupazione, notti. Denaro in CENTESIMI interi. Periodo [da, a)."""
        where: List[str] = []
        par: List[Any] = []
        if isinstance(alloggio_id, str) and alloggio_id:
            where.append("alloggio_id=?")
            par.append(alloggio_id)
        if isinstance(da, str) and da:
            where.append("giorno>=?")
            par.append(da)
        if isinstance(a, str) and a:
            where.append("giorno<?")          # semi-aperto, coerente con le notti
            par.append(a)
        clausola = (" WHERE " + " AND ".join(where)) if where else ""
        con = self._apri()
        try:
            r = con.execute(
                "SELECT COUNT(*) AS giorni, COALESCE(SUM(unita_totali),0) AS tot, "
                "COALESCE(SUM(unita_occupate),0) AS occ, "
                "COALESCE(SUM(unita_occupate*prezzo_netto_cents),0) AS revenue "
                "FROM inventario" + clausola, par).fetchone()
        finally:
            con.close()
        tot = r["tot"]
        occ = r["occ"]
        return {
            "giorni": int(r["giorni"]),
            "notti_totali": int(tot),
            "notti_occupate": int(occ),
            "occupazione_bps": (occ * 10000 // tot) if tot else 0,
            "revenue_cents": int(r["revenue"]),
        }

    def calendario(self, alloggio_id: str, da: str, a: str) -> List[Dict[str, Any]]:
        """Stato giorno-per-giorno [da, a) per la vista calendario dell'host:
        libero | pieno | chiuso | non_caricato. Read-only."""
        elenco_notti = notti(da, a)
        if elenco_notti is None:
            return []
        out: List[Dict[str, Any]] = []
        con = self._apri()
        try:
            for g in elenco_notti:
                row = con.execute(
                    "SELECT unita_totali, unita_occupate, chiuso, prezzo_netto_cents "
                    "FROM inventario WHERE alloggio_id=? AND giorno=?",
                    (str(alloggio_id), g)).fetchone()
                if row is None:
                    out.append({"giorno": g, "stato": "non_caricato"})
                    continue
                # VENDUTA vince su CHIUSA: se il giorno e' sold-out, la vista non
                # deve mai nascondere la prenotazione viva dietro un 'chiuso'
                # posato dall'host dopo la vendita (bug #35, bombardamento
                # concorrente vista multi-alloggio).
                if row["unita_totali"] > 0 and \
                        row["unita_occupate"] >= row["unita_totali"]:
                    stato = "pieno"
                elif row["chiuso"]:
                    stato = "chiuso"
                elif row["unita_occupate"] >= row["unita_totali"]:
                    stato = "pieno"                    # unita_totali == 0
                else:
                    stato = "libero"
                out.append({
                    "giorno": g, "stato": stato,
                    "unita_totali": int(row["unita_totali"]),
                    "unita_occupate": int(row["unita_occupate"]),
                    "prezzo_netto_cents": int(row["prezzo_netto_cents"]),
                })
        finally:
            con.close()
        return out

    # ── BLOCCO atomico anti-overbooking (idempotente) ──────────────────────────
    def blocca(self, alloggio_id: str, check_in: str, check_out: str, *,
               idem_key: str, origine: str = "centrale") -> EsitoPrenotazione:
        """Riserva 1 unita' per ogni notte [check_in, check_out), ATOMICAMENTE.
        Idempotente sulla `idem_key`: un replay restituisce lo stesso esito."""
        notti_list = notti(check_in, check_out)
        if notti_list is None:
            return EsitoPrenotazione(False, "date_non_valide")
        if not isinstance(idem_key, str) or not idem_key.strip():
            return EsitoPrenotazione(False, "idem_key_mancante")
        aid = str(alloggio_id)
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        nuovo_ok = False
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            prec = con.execute("SELECT esito FROM movimenti WHERE idem_key=?",
                               (idem_key,)).fetchone()
            if prec is not None:                       # replay: stesso esito, niente scala
                con.execute("COMMIT")
                ok = prec["esito"] == "occupato"
                return EsitoPrenotazione(ok, "" if ok else "rifiutato",
                                         idempotente=True, notti=len(notti_list))
            # re-check capienza notte-per-notte (anti-TOCTOU)
            motivo = ""
            for i, g in enumerate(notti_list):
                row = con.execute(
                    "SELECT unita_totali, unita_occupate, chiuso, min_notti "
                    "FROM inventario WHERE alloggio_id=? AND giorno=?",
                    (aid, g)).fetchone()
                if row is None:
                    motivo = "giorno_non_caricato"
                    break
                if row["chiuso"]:
                    motivo = "chiuso"
                    break
                if i == 0 and len(notti_list) < row["min_notti"]:
                    motivo = "min_notti"
                    break
                if row["unita_occupate"] >= row["unita_totali"]:
                    motivo = "pieno"
                    break
            if motivo:
                con.execute(
                    "INSERT INTO movimenti (idem_key, alloggio_id, tipo, esito, "
                    "check_in, check_out, origine, ts) VALUES (?,?,?,?,?,?,?,?)",
                    (idem_key, aid, "blocco", "rifiutato:" + motivo,
                     check_in, check_out, origine, ora))
                con.execute("COMMIT")
                return EsitoPrenotazione(False, motivo, notti=len(notti_list))
            # tutte le notti ok -> scala
            con.executemany(
                "UPDATE inventario SET unita_occupate = unita_occupate + 1 "
                "WHERE alloggio_id=? AND giorno=?", [(aid, g) for g in notti_list])
            con.execute(
                "INSERT INTO movimenti (idem_key, alloggio_id, tipo, esito, "
                "check_in, check_out, origine, ts) VALUES (?,?,?,?,?,?,?,?)",
                (idem_key, aid, "blocco", "occupato", check_in, check_out, origine, ora))
            con.execute("COMMIT")
            nuovo_ok = True
            return EsitoPrenotazione(True, "", notti=len(notti_list))
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()
            if nuovo_ok:
                self._notifica_isolata(aid, check_in, check_out, origine)

    def stato_blocco(self, idem_key: str) -> str:
        """VA2 (8/11): 'occupato', 'rilasciato' o 'assente' (nessun blocco con questa chiave)."""
        chiave = str(idem_key)
        con = self._apri()
        try:
            if con.execute("SELECT 1 FROM movimenti WHERE idem_key=?",
                           ("rilascio:" + chiave,)).fetchone() is not None:
                return "rilasciato"
            r = con.execute("SELECT esito FROM movimenti WHERE idem_key=?", (chiave,)).fetchone()
            return "occupato" if r is not None and r["esito"] == "occupato" else "assente"
        finally:
            con.close()

    def rilascia(self, alloggio_id: str, check_in: str, check_out: str, *,
                 idem_key: str) -> EsitoPrenotazione:
        """Libera le notti di un blocco precedente (cancellazione/rimborso). Idempotente:
        rilasciare due volte non scende sotto zero."""
        notti_list = notti(check_in, check_out)
        if notti_list is None:
            return EsitoPrenotazione(False, "date_non_valide")
        aid = str(alloggio_id)
        ril_key = "rilascio:" + str(idem_key)
        ora = datetime.datetime.now().isoformat(timespec="seconds")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT 1 FROM movimenti WHERE idem_key=?",
                           (ril_key,)).fetchone() is not None:
                con.execute("COMMIT")
                return EsitoPrenotazione(True, "", idempotente=True, notti=len(notti_list))
            blocco = con.execute(
                "SELECT esito FROM movimenti WHERE idem_key=?", (str(idem_key),)).fetchone()
            if blocco is None or blocco["esito"] != "occupato":
                con.execute("ROLLBACK")
                return EsitoPrenotazione(False, "blocco_inesistente")
            con.executemany(
                "UPDATE inventario SET unita_occupate = MAX(0, unita_occupate - 1) "
                "WHERE alloggio_id=? AND giorno=?", [(aid, g) for g in notti_list])
            con.execute(
                "INSERT INTO movimenti (idem_key, alloggio_id, tipo, esito, "
                "check_in, check_out, origine, ts) VALUES (?,?,?,?,?,?,?,?)",
                (ril_key, aid, "rilascio", "rilasciato", check_in, check_out, "", ora))
            con.execute("COMMIT")
            return EsitoPrenotazione(True, "", notti=len(notti_list))
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def orfani(self, idem_validi: Any, *, ora_ts: Any = None,
               grazia_sec: int = 3600) -> List[Dict[str, Any]]:
        """STANZA FANTASMA (read-only): blocchi 'occupato' NON rilasciati il cui idem_key NON ha
        un pendente (non e' in `idem_validi`) e piu' vecchi della finestra di grazia. Nascono da
        un crash fra il blocco-inventario e la registrazione della prenotazione: la notte resta
        occupata per sempre, perche' non c'e' NESSUN pendente da far scadere -> lo sweeper degli
        hold scaduti non la vede. `idem_validi`: gli idem_key che HANNO un pendente (legittimi).
        La grazia evita di toccare un blocco la cui prenotazione si sta registrando in questo istante.
        Un elenco che non si scorre solleva (voce 345): vuoto vorrebbe dire «sono tutte orfane»."""
        import time as _t
        validi = set(idem_validi)
        base = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else int(_t.time())
        soglia = datetime.datetime.fromtimestamp(
            base - max(0, int(grazia_sec))).isoformat(timespec="seconds")
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT m.idem_key, m.alloggio_id, m.check_in, m.check_out, m.ts "
                "FROM movimenti m WHERE m.tipo='blocco' AND m.esito='occupato' AND m.ts < ? "
                "AND NOT EXISTS (SELECT 1 FROM movimenti r "
                "WHERE r.idem_key='rilascio:' || m.idem_key)", (soglia,)).fetchall()
        finally:
            con.close()
        return [{"idem_key": r["idem_key"], "alloggio_id": r["alloggio_id"],
                 "check_in": r["check_in"], "check_out": r["check_out"], "ts": r["ts"]}
                for r in righe
                if r["idem_key"] not in validi and r["check_in"] and r["check_out"]]

    def libera_orfani(self, idem_validi: Any, *, ora_ts: Any = None,
                      grazia_sec: int = 3600) -> List[Dict[str, Any]]:
        """CHIUDE le stanze fantasma: rilascia le notti dei blocchi orfani (vedi orfani()).
        `rilascia` e' idempotente. Ritorna la lista dei blocchi effettivamente liberati."""
        liberati = []
        for o in self.orfani(idem_validi, ora_ts=ora_ts, grazia_sec=grazia_sec):
            try:
                e = self.rilascia(o["alloggio_id"], o["check_in"], o["check_out"],
                                  idem_key=o["idem_key"])
                if getattr(e, "ok", False):
                    liberati.append(o)
            except Exception:
                logger.warning("libera_orfani: rilascio fallito (ISOLATO) idem=%s",
                               o.get("idem_key"), exc_info=True)
        return liberati

    def registra_evento_esterno(self, alloggio_id: str, check_in: str, check_out: str, *,
                                idem_key: str, fonte: str) -> EsitoPrenotazione:
        """Ingest di una prenotazione da fonte ESTERNA (altra OTA, iCal/PMS, walk-in):
        scala l'inventario in modo idempotente -> azzera l'overbooking cross-canale.
        Namespacata sulla fonte per evitare collisioni di chiave tra canali."""
        return self.blocca(alloggio_id, check_in, check_out,
                            idem_key=f"ext:{fonte}:{idem_key}", origine=f"esterno:{fonte}")

    # ── COMANDI messaggistica (WhatsApp/Telegram), parser BLINDATO ─────────────
    def applica_comando(self, testo: Any) -> EsitoComando:
        """Interpreta ed esegue un comando host da messaggistica. NON solleva mai."""
        cmd = interpreta_comando(testo)
        if cmd is None:
            return EsitoComando(False, "ignoto", "comando_non_riconosciuto")
        try:
            if cmd.azione == "chiudi":
                ok = self._muta_giorno(cmd.alloggio_id, cmd.giorno, chiuso=1)
            elif cmd.azione == "apri":
                ok = self._muta_giorno(cmd.alloggio_id, cmd.giorno, chiuso=0)
            elif cmd.azione == "dispo":
                ok = self._muta_giorno(cmd.alloggio_id, cmd.giorno, unita_totali=cmd.valore)
            elif cmd.azione == "prezzo":
                ok = self._muta_giorno(cmd.alloggio_id, cmd.giorno,
                                       prezzo_netto_cents=cmd.valore)
            else:
                return EsitoComando(False, cmd.azione, "azione_non_supportata")
            return EsitoComando(ok, cmd.azione, "" if ok else "rifiutato")
        except Exception:
            logger.error("applica_comando: eccezione ISOLATA", exc_info=True)
            return EsitoComando(False, cmd.azione, "errore_interno")

    # ── notifica host best-effort, ISOLATA ─────────────────────────────────────
    def _notifica_isolata(self, alloggio_id: str, check_in: str, check_out: str,
                          origine: str) -> None:
        if self._notifica is None:
            return
        try:
            self._notifica({
                "tipo": "nuova_prenotazione",
                "alloggio_id": alloggio_id,
                "check_in": check_in,
                "check_out": check_out,
                "origine": origine,
                "testo": (f"Nuova prenotazione: {alloggio_id} "
                          f"dal {check_in} al {check_out} (fonte: {origine})."),
            })
        except Exception:
            logger.warning("Notifica host fallita (ignorata)", exc_info=True)


def interpreta_comando(testo: Any) -> Optional[ComandoHost]:
    """Parser tollerante e BLINDATO. Grammatica (case-insensitive):
        CHIUDI <alloggio> <YYYY-MM-DD>
        APRI   <alloggio> <YYYY-MM-DD>
        DISPO  <alloggio> <YYYY-MM-DD> <n>
        PREZZO <alloggio> <YYYY-MM-DD> <centesimi>
    Ritorna None se non riconosciuto (mai un'eccezione)."""
    if not isinstance(testo, str):
        return None
    parti = testo.strip().split()
    if len(parti) < 3:
        return None
    azione = parti[0].lower()
    alloggio = parti[1]
    giorno = parti[2]
    if _data_iso(giorno) is None or not alloggio:
        return None
    if azione in ("chiudi", "apri") and len(parti) == 3:
        return ComandoHost(azione, alloggio, giorno)
    if azione in ("dispo", "prezzo") and len(parti) == 4:
        try:
            valore = int(parti[3])
        except (ValueError, TypeError):
            return None
        if valore < 0 or valore > (MAX_UNITA if azione == "dispo" else MAX_CENTS):
            return None
        return ComandoHost(azione, alloggio, giorno, valore)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Connessione condivisa per :memory: (idioma fase52/57)
# ─────────────────────────────────────────────────────────────────────────────
class _ConnCondivisa:
    def __init__(self, con: sqlite3.Connection) -> None:
        object.__setattr__(self, "_con", con)

    def close(self) -> None:
        pass

    def __enter__(self):
        return self._con.__enter__()

    def __exit__(self, *a):
        return self._con.__exit__(*a)

    def __getattr__(self, name):
        return getattr(self._con, name)

    def __setattr__(self, name, value):
        setattr(self._con, name, value)


def crea_channel_manager(percorso: str = ":memory:", *,
                         notificatore: Optional[Callable[[Dict[str, Any]], None]] = None
                         ) -> ChannelManager:
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        return ChannelManager(lambda: _ConnCondivisa(con), notificatore=notificatore)
    return ChannelManager(lambda: sqlite3.connect(percorso, timeout=30), notificatore=notificatore)
