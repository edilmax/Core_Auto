"""
CORE_AUTO - Fase 158: DOMANDA / lista d'attesa + Credito Fondatore (cold-start).

Sito online ma vuoto = sembra morto. Quando un ospite cerca e NON trova nulla, invece della
pagina vuota: catturiamo email+citta ("ti avvisiamo appena apriamo") e gli diamo un CREDITO
FONDATORE (non-cashabile, floor-guarded) valido sulla prima prenotazione -> torna e prenota.
La domanda raccolta diventa l'ARMA per gli host: "N persone cercano gia' a <citta>".

Logica denaro coerente: il credito e' un TOKEN FIRMATO (non falsificabile), non-cashabile; al
checkout vale intero, solo nella sua citta' e solo da `MINIMO_CREDITO_CENTS` in su (fase59), e lo
paghiamo noi: mai l'host. Qui niente movimento denaro: solo domanda + emissione credito firmato.
Durevole SQLite (conn-per-op, dedup email+citta).
"""
from __future__ import annotations

import secrets
import sqlite3
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

CREDITO_FONDATORE_CENTS = 500          # 5,00 EUR di benvenuto (configurabile)
# voce 317 (c), deciso dal fondatore il 25/12/2026: il buono si da' INTERO dal minimo in su (prezzo
# del soggiorno senza la tassa del Comune) e niente sotto. Con l'host a commissione zero, sotto il
# minimo ci rimettiamo quasi con ogni carta.
MINIMO_CREDITO_CENTS = 20000
GIORNI_VALIDITA = 180
# chi si iscrive riceve il buono quando la citta' apre, anche dopo 180 giorni: con meno di questi
# giorni davanti si rinnova prima di darlo
GIORNI_RESIDUI_MIN = 30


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


def _velenoso(c: str) -> bool:
    """Carattere che NON puo' finire in archivio: surrogato isolato (categoria 'Cs': non
    codificabile in UTF-8 -> l'INSERT esplode e la rotta PUBBLICA risponde 500) o byte di
    controllo ('Cc': il NUL tronca la stringa in ogni consumatore a valle). Trovato dalla
    campagna adversarial 2026-07-27: stessa classe di difetto chiusa in fase201_partner.
    Helper duplicato di proposito: fase158 non deve dipendere da un altro compartimento."""
    return c not in "\t\n" and unicodedata.category(c) in ("Cc", "Cs")


def _pulisci(v: Any, maxlen: int = 254) -> str:
    return "".join(c for c in v if not _velenoso(c))[:maxlen] if isinstance(v, str) else ""


# nome PUBBLICO: il router (fase83) deve poter ripulire la citta' con LO STESSO metro del
# gestore, altrimenti archivio e risposta divergono (e la risposta grezza non si codifica).
pulisci_testo = _pulisci


def chiave_citta(citta: Any) -> str:
    """La citta' come sta scritta dentro il buono: chi lo spende la confronta con questa."""
    return _pulisci(citta, 120).strip().lower()


def nome_citta(citta: Any) -> str:
    """La citta' scritta da chi si iscrive, se ha la forma di un nome di luogo; altrimenti ''.
    Va in un'email che parte da noi verso un indirizzo scelto da chi scrive (voce 337): solo
    lettere e i segni dei nomi veri, mai cifre, mai un punto attaccato a una lettera (un link)."""
    s = citta.strip() if isinstance(citta, str) else ""
    if len(s) > 60 or not any(c.isalpha() for c in s):
        return ""
    for c, dopo in zip(s, s[1:] + " "):
        if not (unicodedata.category(c)[0] in "LM" or c in " '’-,()/"
                or (c == "." and dopo in " )")):
            return ""
    return s


def _email_ok(e: Any) -> bool:
    if not isinstance(e, str) or any(_velenoso(c) for c in e):
        return False
    return 3 <= len(e) <= 254 and "@" in e and "." in e.split("@")[-1]


class GestoreDomanda:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 firma: Any = None, orologio: Optional[Callable[[], int]] = None,
                 usati: Any = None) -> None:
        self._cf = conn_factory
        self._firma = firma
        self._usati = usati              # i buoni gia' spesi (fase167)
        self._now = orologio or (lambda: int(time.time()))

    def _apri(self) -> sqlite3.Connection:
        con = self._cf()
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        return con

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS domanda (
                    email TEXT NOT NULL, citta TEXT NOT NULL,
                    check_in TEXT DEFAULT '', check_out TEXT DEFAULT '',
                    party INTEGER DEFAULT 1, ts INTEGER NOT NULL,
                    PRIMARY KEY (email, citta))""")
                # la lingua di chi si iscrive: l'email dell'apertura parte mesi dopo
                colonne = [r[1] for r in con.execute("PRAGMA table_info(domanda)")]
                if "lang" not in colonne:
                    con.execute("ALTER TABLE domanda ADD COLUMN lang TEXT NOT NULL DEFAULT ''")
                # quando e' partita l'email dell'apertura; 0 = ancora da avvisare
                if "avvisato_ts" not in colonne:
                    con.execute("ALTER TABLE domanda ADD COLUMN avvisato_ts INTEGER NOT NULL "
                                "DEFAULT 0")
                # SERRATURA ANTI-ACCUMULO (2026-09-23, ordine del fondatore: "accumulare
                # crediti sulla stessa citta' da nessuna parte, solo una volta"): il token
                # emesso per (email, citta) si ARCHIVIA e si RESTITUISCE identico alle
                # chiamate successive -> N iscrizioni = 1 credito, non N.
                con.execute("""CREATE TABLE IF NOT EXISTS crediti_emessi (
                    email TEXT NOT NULL, citta TEXT NOT NULL, token TEXT NOT NULL,
                    ts INTEGER NOT NULL, PRIMARY KEY (email, citta))""")
        finally:
            con.close()

    def registra(self, email: Any, citta: Any, *, check_in: str = "", check_out: str = "",
                 party: Any = 1, lang: str = "") -> bool:
        """Registra una richiesta (dedup per email+citta). False se email/citta non validi."""
        if not _email_ok(email) or not (isinstance(citta, str) and citta.strip()):
            return False
        em = email.strip().lower()
        # la CITTA' arriva grezza dall'utente: ripulita dai caratteri non archiviabili prima
        # dell'INSERT (surrogati/NUL) -> mai un 500 sulla rotta pubblica di cold-start
        ci = _pulisci(citta, 120).strip().lower()
        if not ci:
            return False
        p = party if isinstance(party, int) and not isinstance(party, bool) and party > 0 else 1
        con = self._apri()
        try:
            with con:
                con.execute("INSERT INTO domanda (email, citta, check_in, check_out, party, ts, "
                            "lang) VALUES (?,?,?,?,?,?,?) ON CONFLICT(email, citta) DO UPDATE SET "
                            "check_in=excluded.check_in, check_out=excluded.check_out, "
                            "party=excluded.party, ts=excluded.ts, lang=excluded.lang, "
                            "avvisato_ts=0",          # lo richiede adesso: si avvisa di nuovo
                            (em, ci, str(check_in or ""), str(check_out or ""), p, self._now(),
                             _pulisci(lang, 5)))
            return True
        finally:
            con.close()

    def conta(self, citta: Any = None) -> int:
        """Quante persone cercano (totale o per citta). Prova sociale per gli host."""
        con = self._apri()
        try:
            if isinstance(citta, str) and citta.strip():
                r = con.execute("SELECT COUNT(*) FROM domanda WHERE citta=?",
                                (citta.strip().lower(),)).fetchone()
            else:
                r = con.execute("SELECT COUNT(*) FROM domanda").fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    def per_citta(self, *, limit: int = 50) -> List[Dict[str, Any]]:
        lim = limit if isinstance(limit, int) and 0 < limit <= 500 else 50
        con = self._apri()
        try:
            righe = con.execute("SELECT citta, COUNT(*) c FROM domanda GROUP BY citta "
                                "ORDER BY c DESC LIMIT ?", (lim,)).fetchall()
            return [{"citta": r[0], "richieste": int(r[1])} for r in righe]
        finally:
            con.close()

    def email_citta(self, citta: Any, *, limit: int = 1000) -> List[str]:
        """Email da avvisare quando un host pubblica in quella citta'."""
        return [em for em, _lang in self.da_avvisare(citta, limit=limit)]

    def da_avvisare(self, citta: Any, *, limit: int = 1000) -> List[Tuple[str, str]]:
        """(email, lingua) di chi aspetta quella citta' e non e' ancora stato avvisato; lingua '' =
        iscritto prima del 25/12/2026."""
        if not (isinstance(citta, str) and citta.strip()):
            return []
        lim = limit if isinstance(limit, int) and 0 < limit <= 5000 else 1000
        con = self._apri()
        try:
            righe = con.execute("SELECT email, lang FROM domanda WHERE citta=? AND avvisato_ts=0 "
                                "LIMIT ?", (citta.strip().lower(), lim)).fetchall()
            return [(r[0], r[1]) for r in righe]
        finally:
            con.close()

    def segna_avvisato(self, email: str, citta: str, fatto: bool = True) -> bool:
        """Da chiamare PRIMA di spedire: True a uno solo, anche se due salvataggi dell'host
        avvisano la lista nello stesso momento. `fatto=False`: l'email non e' partita, la persona
        torna da avvisare."""
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE domanda SET avvisato_ts=? WHERE email=? AND citta=? "
                                  "AND (avvisato_ts=0)=?",
                                  (self._now() if fatto else 0, email.strip().lower(),
                                   citta.strip().lower(), int(fatto)))
            return cur.rowcount == 1
        finally:
            con.close()

    def emette_credito_fondatore(self, email: Any, citta: Any, *,
                                 credito_cents: int = CREDITO_FONDATORE_CENTS,
                                 giorni: int = GIORNI_VALIDITA) -> Optional[str]:
        """Token FIRMATO del Credito Fondatore (non falsificabile). None se non c'e' firma, o se
        manca la citta': il buono vale solo li' (fase59), senza sarebbe spendibile ovunque.
        SERRATURA ANTI-ACCUMULO (2026-09-23): per (email, citta) il token viene emesso UNA
        volta sola e archiviato; le chiamate successive restituiscono lo STESSO token —
        N iscrizioni = 1 credito (ordine del fondatore). Speso -> None. Vicino alla scadenza si
        rinnova, e quello vecchio si brucia PRIMA: il buono resta uno."""
        ci = chiave_citta(citta)
        if self._firma is None or not _email_ok(email) or not ci:
            return None
        c = credito_cents if isinstance(credito_cents, int) and 0 < credito_cents <= 5000 else \
            CREDITO_FONDATORE_CENTS
        em = email.strip().lower()
        con = self._apri()
        try:
            r = con.execute("SELECT token FROM crediti_emessi WHERE email=? AND citta=?",
                            (em, ci)).fetchone()
        finally:
            con.close()
        vecchio = str(r[0] or "") if r else ""
        if vecchio:
            id_vecchio = vecchio.rsplit(".", 1)[-1]          # lo stesso id che usa fase59
            scade = int((self._firma.decodifica(vecchio) or {}).get("exp") or 0)
            if scade - self._now() >= GIORNI_RESIDUI_MIN * 86400:
                speso = self._usati is not None and self._usati.usato(id_vecchio)
                return None if speso else vecchio
            if self._usati is not None \
                    and self._usati.consuma(id_vecchio, "rinnovo:" + id_vecchio) == "diverso":
                return None
        token = self._firma.codifica({
            "tipo": "credito_fondatore", "email": em,
            "citta": ci,
            # VALUTA del credito: i "cents" senza valuta valevano 500 di QUALSIASI unita'
            # minore (¥500 ≈ €3 su un annuncio JPY; e un credito nato in valuta debole si
            # spendeva come €5 su un annuncio EUR). Il credito sconta SOLO annunci nella
            # sua stessa valuta (fase59._sconto_credito).
            "valuta": "EUR",
            "credito_cents": c, "exp": self._now() + max(1, int(giorni)) * 86400,
            "nonce": secrets.token_hex(8)})   # firma univoca -> single-use affidabile (fase167)
        con = self._apri()
        try:
            with con:
                con.execute("INSERT OR IGNORE INTO crediti_emessi (email, citta, token, ts) "
                            "VALUES (?,?,?,?)", (em, ci, token, self._now()))
                con.execute("UPDATE crediti_emessi SET token=?, ts=? WHERE email=? AND citta=? "
                            "AND token=?", (token, self._now(), em, ci, vecchio))
            # vale quello archiviato: fra due richieste insieme ne resta uno solo
            r = con.execute("SELECT token FROM crediti_emessi WHERE email=? AND citta=?",
                            (em, ci)).fetchone()
            return str(r[0]) if r else None
        finally:
            con.close()


def crea_gestore_domanda(percorso: str, *, firma: Any = None, orologio: Any = None,
                         usati: Any = None) -> GestoreDomanda:
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        return GestoreDomanda(lambda: _ConnCondivisa(con), firma=firma, orologio=orologio,
                              usati=usati)
    return GestoreDomanda(lambda: sqlite3.connect(percorso, timeout=30), firma=firma,
                          orologio=orologio, usati=usati)
