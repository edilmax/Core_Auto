"""
CORE_AUTO - Fase 190: IL CONTROLLO A CAMPIONE DEI PREZZI SU BOOKING E AIRBNB (voce 314).

Deciso dal fondatore (30/9 e 23/12/2026): nessun obbligo di parita' per contratto, nessun robot
sulle pagine degli altri siti. Il pannello admin sceglie case online e notti libere e calcola il
NOSTRO prezzo; una PERSONA guarda la stessa casa sull'altro sito e scrive il prezzo che vede; se da
noi costa di piu' il fondatore lo sa e chiama l'host. Una casa mai guardata, o guardata da piu' di
`GIORNI_VALIDITA`, e' «da controllare», mai a posto. Lo usano GET e POST `/api/admin/parita`
(fase83).

⛔ `punteggio_visibilita` e' SPENTO e non si accende: far scendere nei risultati chi altrove costa
meno e' un obbligo di parita' indiretto (Reg. UE 2022/720 art. 5; L. 124/2017 art. 1 c. 166).

STDLIB pura (sqlite3). Soldi: NESSUNO qui.
"""
from __future__ import annotations

import datetime as _dt
import sqlite3
import time as _time
import zlib
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlencode

# scostamento minimo perche' una segnalazione "sotto di poco" non penalizzi per rumore/valute
TOLLERANZA_BPS = 200                  # 2%: sotto questa differenza non e' una vera violazione
BONUS_BADGE_VIP = 15                  # spinta di ranking per chi garantisce la parita' (0 violazioni)
PENALITA_VIOLAZIONE = 40             # penalita' di ranking per violazioni aperte verificate

STATI = ("aperto", "verificato", "respinto", "risolto", "assente")
OTA = ("booking", "airbnb", "vrbo", "expedia", "agoda")     # ognuno col suo nome, mai «altri»
ESITI = ("costa_di_piu", "a_posto", "assente", "da_controllare")
GIORNI_VALIDITA = 30                  # un prezzo visto prima non dice piu' niente


def _i(v: Any, d: int = 0) -> int:
    try:
        if isinstance(v, bool):
            return d
        return int(v)
    except (TypeError, ValueError):
        return d


def _norm(s: Any) -> str:
    return str(s).strip().lower() if s is not None else ""


def e_violazione(nostro_prezzo_cents: Any, ota_prezzo_cents: Any, *,
                 tolleranza_bps: int = TOLLERANZA_BPS) -> bool:
    """PURO: c'e' violazione di parita' se il PREZZO NOSTRO supera quello OTA oltre la tolleranza.
    (Se da noi costa uguale o meno, nessuna violazione: e' quello che vogliamo.)"""
    n = _i(nostro_prezzo_cents, -1)
    o = _i(ota_prezzo_cents, -1)
    if n < 0 or o <= 0:
        return False
    soglia = o + o * max(0, _i(tolleranza_bps)) // 10000
    return n > soglia


def punteggio_visibilita(base: Any, stato: Dict[str, Any]) -> int:
    """PURO: aggiusta il punteggio di ranking di un annuncio in base allo stato di parita'.
    +bonus se ha il Badge VIP (0 violazioni verificate), -penalita' se ne ha di aperte/verificate.
    Non scende mai sotto 0 (un annuncio non sparisce, viene solo spinto in basso)."""
    b = _i(base, 0)
    if not isinstance(stato, dict):
        return max(0, b)
    if _i(stato.get("violazioni_verificate")) > 0:
        b -= PENALITA_VIOLAZIONE
    elif stato.get("badge_vip"):
        b += BONUS_BADGE_VIP
    return max(0, b)


def scegli_notti(righe: Dict[str, Dict[str, Any]], seme: str) -> Optional[Tuple[str, str]]:
    """PURO: (arrivo, partenza) fra i giorni liberi del calendario (`stato_range`), o None. Due
    notti, o il minimo chiesto dall'host; una se due di fila non ci sono. Il punto da cui si cerca
    cambia col `seme` (casa e giorno): notti sempre uguali si potrebbero abbassare apposta."""
    libere = sorted(g for g, r in righe.items()
                    if not r["chiuso"] and r["unita_occupate"] < r["unita_totali"]
                    and r["prezzo_netto_cents"] > 0)
    if not libere:
        return None
    da = zlib.crc32(seme.encode("utf-8")) % len(libere)
    insieme = set(libere)
    for quante in (2, 1):
        for g in libere[da:] + libere[:da]:
            arrivo, n = _dt.date.fromisoformat(g), max(quante, _i(righe[g]["min_notti"], 1))
            if all((arrivo + _dt.timedelta(k)).isoformat() in insieme for k in range(n)):
                return g, (arrivo + _dt.timedelta(n)).isoformat()
    return None


def link_di_ricerca(titolo: str, citta: str, check_in: str, check_out: str, ospiti: int,
                    valuta: str) -> Dict[str, str]:
    """PURO: per ogni sito la ricerca gia' pronta con casa, citta', notti e ospiti. La apre una
    persona: il nostro server quelle pagine non le legge mai."""
    cosa = "%s %s" % (titolo, citta)
    link = {sito: "https://www.google.com/search?" + urlencode({"q": "site:%s.com %s" % (sito, cosa)})
            for sito in OTA}
    link["booking"] = "https://www.booking.com/searchresults.html?" + urlencode({
        "ss": cosa, "checkin": check_in, "checkout": check_out, "group_adults": ospiti,
        "no_rooms": 1, "selected_currency": valuta})
    return link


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

    def __setattr__(self, n, v):
        setattr(self._con, n, v)


class GestoreRateParity:
    """Store delle segnalazioni di parita' + stato/segnale di visibilita' per annuncio."""

    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 orologio: Any = None) -> None:
        self._cf = conn_factory
        self._ora = orologio or (lambda: int(_time.time()))
        self.inizializza_schema()

    @contextmanager
    def _apri(self) -> Iterator[sqlite3.Connection]:
        con = self._cf()
        try:
            con.row_factory = sqlite3.Row
            with con:
                yield con
        finally:
            con.close()

    def inizializza_schema(self) -> None:
        with self._apri() as con:
            con.execute("PRAGMA journal_mode=WAL")      # chi legge l'elenco non ferma chi scrive
            con.execute("""CREATE TABLE IF NOT EXISTS parity_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alloggio_slug TEXT NOT NULL,
                ospite_email TEXT NOT NULL DEFAULT '',
                ota_nome TEXT NOT NULL DEFAULT '',
                ota_url TEXT NOT NULL DEFAULT '',
                nostro_prezzo_cents INTEGER NOT NULL DEFAULT 0,
                ota_prezzo_cents INTEGER NOT NULL DEFAULT 0,
                valuta TEXT NOT NULL DEFAULT 'EUR',
                stato TEXT NOT NULL DEFAULT 'aperto',
                creato_ts INTEGER NOT NULL,
                risolto_ts INTEGER NOT NULL DEFAULT 0,
                alloggio_num INTEGER NOT NULL DEFAULT 0,
                check_in TEXT NOT NULL DEFAULT '',
                check_out TEXT NOT NULL DEFAULT '',
                ospiti INTEGER NOT NULL DEFAULT 0)""")
            con.execute("CREATE INDEX IF NOT EXISTS ix_pr_slug "
                        "ON parity_reports(alloggio_slug, stato)")

    def segnala(self, *, alloggio_slug: Any, ota_nome: Any, ota_prezzo_cents: Any,
                nostro_prezzo_cents: Any, ospite_email: str = "", ota_url: str = "",
                valuta: str = "EUR", alloggio_num: Any = 0, check_in: str = "",
                check_out: str = "", ospiti: Any = 0, assente: bool = False) -> Optional[int]:
        """Registra un confronto. Il suo STATO iniziale dipende dai numeri: se il prezzo
        nostro supera davvero l'OTA (oltre tolleranza) nasce 'aperto', altrimenti 'respinto'
        (da noi non costa di piu'); 'assente' se la casa su quel sito non c'e'. Ritorna l'id o None.
        `alloggio_num` e' il numero della casa nel catalogo: non si riusa mai, l'indirizzo si'."""
        slug = str(alloggio_slug or "")     # com'e' scritto: il catalogo distingue le maiuscole
        if not slug or (_i(ota_prezzo_cents, 0) <= 0 and not assente):
            return None
        stato = ("assente" if assente else
                 "aperto" if e_violazione(nostro_prezzo_cents, ota_prezzo_cents) else "respinto")
        with self._apri() as con:
            cur = con.execute(
                "INSERT INTO parity_reports (alloggio_slug, ospite_email, ota_nome, ota_url, "
                "nostro_prezzo_cents, ota_prezzo_cents, valuta, stato, creato_ts, alloggio_num, "
                "check_in, check_out, ospiti) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (slug, _norm(ospite_email), str(ota_nome or "")[:80], str(ota_url or "")[:500],
                 _i(nostro_prezzo_cents), 0 if assente else _i(ota_prezzo_cents),
                 (valuta or "EUR").upper(), stato, int(self._ora()), _i(alloggio_num),
                 str(check_in), str(check_out), _i(ospiti)))
            return cur.lastrowid

    def controlli(self) -> Dict[int, List[Dict[str, Any]]]:
        """Per ogni casa (il suo numero) l'ULTIMO confronto fatto su ogni sito."""
        with self._apri() as con:
            righe = con.execute(
                "SELECT * FROM parity_reports WHERE id IN (SELECT MAX(id) FROM parity_reports "
                "GROUP BY alloggio_num, ota_nome) ORDER BY id").fetchall()
        fatti: Dict[int, List[Dict[str, Any]]] = {}
        for r in righe:
            fatti.setdefault(int(r["alloggio_num"]), []).append(dict(r))
        return fatti

    def esito(self, alloggio_num: Any,
              controlli: Dict[int, List[Dict[str, Any]]]) -> Dict[str, Any]:
        """Uno degli ESITI, dai `controlli()`. Su un sito dove costava meno la casa resta «costa di
        piu'» finche' quel sito non si riguarda; «a posto» vuole un prezzo visto da poco."""
        ultimi = controlli.get(_i(alloggio_num), [])
        piu_bassi = [c for c in ultimi if c["stato"] in ("aperto", "verificato")]
        limite = int(self._ora()) - GIORNI_VALIDITA * 86400
        freschi = {c["stato"] for c in ultimi if c["creato_ts"] >= limite}
        esito = ("costa_di_piu" if piu_bassi else "a_posto" if "respinto" in freschi else
                 "assente" if "assente" in freschi else "da_controllare")
        return {"esito": esito, "piu_bassi": piu_bassi,
                "ultimo_ts": max([c["creato_ts"] for c in ultimi], default=0)}

    def cancella_alloggio(self, alloggio_slug: Any) -> int:
        """Via tutti i confronti di una casa: la toglie l'host (fase83) o si cancella l'host
        (fase156). Si chiama PRIMA di togliere la casa: dopo, nessuno saprebbe piu' quali sono."""
        with self._apri() as con:
            con.execute("PRAGMA secure_delete=ON")      # via anche dai byte del file
            return con.execute("DELETE FROM parity_reports WHERE alloggio_slug=?",
                               (str(alloggio_slug),)).rowcount

    def risolvi(self, report_id: Any, esito: str) -> bool:
        """Admin: chiude una segnalazione. esito in {'verificato','respinto','risolto'}."""
        es = _norm(esito)
        if es not in ("verificato", "respinto", "risolto"):
            return False
        with self._apri() as con:
            cur = con.execute("UPDATE parity_reports SET stato=?, risolto_ts=? WHERE id=?",
                              (es, int(self._ora()), _i(report_id)))
            return cur.rowcount > 0

    def stato_parita(self, alloggio_slug: Any) -> Dict[str, Any]:
        """Segnale per il ranking: quante violazioni aperte/verificate ha l'annuncio, e se merita
        il Badge Prezzo VIP (nessuna violazione aperta ne' verificata)."""
        slug = str(alloggio_slug)
        with self._apri() as con:
            ap = con.execute("SELECT COUNT(*) c FROM parity_reports WHERE alloggio_slug=? "
                             "AND stato='aperto'", (slug,)).fetchone()["c"]
            ver = con.execute("SELECT COUNT(*) c FROM parity_reports WHERE alloggio_slug=? "
                              "AND stato='verificato'", (slug,)).fetchone()["c"]
        aperte, verificate = int(ap), int(ver)
        return {"alloggio_slug": slug, "violazioni_aperte": aperte,
                "violazioni_verificate": verificate,
                "badge_vip": (aperte == 0 and verificate == 0),
                "penalita": verificate > 0}

    def segnalazioni(self, *, stato: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        with self._apri() as con:
            if stato:
                rows = con.execute("SELECT * FROM parity_reports WHERE stato=? ORDER BY id DESC "
                                   "LIMIT ?", (_norm(stato), int(limit))).fetchall()
            else:
                rows = con.execute("SELECT * FROM parity_reports ORDER BY id DESC LIMIT ?",
                                   (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def crea_gestore_rate_parity(percorso: str, *, orologio: Any = None) -> GestoreRateParity:
    if percorso == ":memory:":
        # una connessione sola: ogni `connect(":memory:")` apre un archivio nuovo e vuoto
        unica = _ConnCondivisa(sqlite3.connect(":memory:", check_same_thread=False))
        return GestoreRateParity(lambda: unica, orologio=orologio)  # type: ignore[arg-type,return-value]

    def _cf() -> sqlite3.Connection:
        return sqlite3.connect(percorso, timeout=30)   # bug #36: aspetta il turno sotto contesa
    return GestoreRateParity(_cf, orologio=orologio)
