"""
CORE_AUTO - Fase 76: Viral Loop Engine (crescita virale a costo ZERO, anti-frode).

I colossi spendono ~$17.8B/anno in marketing. Noi spendiamo ZERO: la rete cresce da
sola con un loop virale host->host e guest->guest, e l'arma e' che i premi sono CREDITI
NON-CASHABILI -> sconto su commissione/prenotazione FUTURA, non denaro.

Perche' e' imbattibile (e anti-frode per costruzione):
  - non puoi incassare il credito -> creare account falsi per "ritirare" non serve a
    nulla; per usare il credito DEVI usare la piattaforma (host: piu' soggiorni; guest:
    piu' prenotazioni) -> il loop si auto-alimenta;
  - codice referral firmato HMAC (riusa fase59.FirmaQuote) -> non falsificabile, non
    indovinabile;
  - niente auto-referral, dedup del referee -> niente abuso.

Denaro: crediti in CENTESIMI interi, con scadenza; si applicano SOLO per ridurre un
importo dovuto (mai un pay-out). Compone con fase43 (commissione), fase69 (trasparenza:
"con noi guadagni di piu'"), fase57/58.

VINCITRICE DEL BENCHMARK (4 strategie di crescita):
  V3 'crediti NON-cashabili firmati + dedup + no-self'. Costo zero, anti-frode, auto-
  alimentante. Le altre perdono: V1 'bonus referral in CASH' = costoso e frodabile
  (account fantasma che incassano); V2 'marketing a pagamento' = i $17.8B delle OTA; V4
  'crediti cashabili con KYC' = attrito + costo + sportello frodi.

SOPRAVVIVENZA TOTALE: store durevole (conn-per-op, WAL, BEGIN IMMEDIATE, idem schema);
codice idempotente per (referente,tipo); registrazione atomica; firma verificata;
validatori BLINDATI; crediti scaduti esclusi; uso credito mai sotto zero ne' oltre il
dovuto; orologio iniettabile. Zero dipendenze esterne (HMAC da fase59).
"""
from __future__ import annotations

import datetime
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from fase59_concierge import FirmaQuote

logger = logging.getLogger("core_auto.viral_loop")

GIORNO = 86400
MOTIVO_BENVENUTO = "referral_referee"          # il credito di chi si iscrive con un invito
MOTIVO_PREMIO = "referral_qualifica:"          # + l'invitato: il credito di chi l'ha portato


def _intero_pos(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


@dataclass(frozen=True)
class EsitoReferral:
    ok: bool
    motivo: str = ""
    credito_referente_cents: int = 0
    credito_referee_cents: int = 0


class ViralLoopEngine:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], firma: FirmaQuote, *,
                 credito_referente_cents: int = 5000,
                 credito_referee_cents: int = 5000,
                 validita_giorni: int = 365,
                 orologio: Optional[Callable[[], int]] = None,
                 benvenuto_dal: Optional[Callable[[str], Optional[int]]] = None) -> None:
        # `benvenuto_dal` (voce 317): da quando un invitato spende il suo benvenuto, che vale
        # `validita_giorni` da li'. None dalla funzione = non ancora. Senza funzione: da subito.
        self._benvenuto_dal = benvenuto_dal
        self._conn_factory = conn_factory
        self._firma = firma
        self._cr_ref = max(0, int(credito_referente_cents))
        self._cr_ree = max(0, int(credito_referee_cents))
        self._validita = max(1, int(validita_giorni)) * GIORNO
        self._now = orologio or (lambda: int(time.time()))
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
                    CREATE TABLE IF NOT EXISTS referral_codici (
                        codice TEXT PRIMARY KEY,
                        referente_id TEXT NOT NULL,
                        tipo TEXT NOT NULL,
                        creato_ts TEXT NOT NULL,
                        UNIQUE (referente_id, tipo))""")
                con.execute("""
                    CREATE TABLE IF NOT EXISTS referral_eventi (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        codice TEXT NOT NULL,
                        referee_id TEXT NOT NULL,
                        tipo TEXT NOT NULL,
                        ts INTEGER NOT NULL,
                        UNIQUE (referee_id, tipo))""")
                con.execute("""
                    CREATE TABLE IF NOT EXISTS crediti (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        utente_id TEXT NOT NULL,
                        importo_cents INTEGER NOT NULL,
                        residuo_cents INTEGER NOT NULL,
                        scadenza INTEGER NOT NULL,
                        motivo TEXT NOT NULL DEFAULT '',
                        creato_ts INTEGER NOT NULL)""")
                con.execute("CREATE INDEX IF NOT EXISTS idx_crediti_utente "
                            "ON crediti(utente_id, scadenza)")
        finally:
            con.close()

    # ── codice referral (idempotente per referente+tipo) ───────────────────────
    def genera_codice(self, referente_id: str, *, tipo: str = "host") -> Optional[str]:
        if not (isinstance(referente_id, str) and referente_id.strip()):
            return None
        if tipo not in ("host", "guest"):
            return None
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            esistente = con.execute("SELECT codice FROM referral_codici WHERE "
                                    "referente_id=? AND tipo=?",
                                    (str(referente_id), tipo)).fetchone()
            if esistente is not None:
                con.execute("COMMIT")
                return esistente["codice"]
            codice = self._firma.codifica({"ref": str(referente_id), "tipo": tipo,
                                           "n": secrets.token_hex(6)})
            con.execute("INSERT INTO referral_codici (codice, referente_id, tipo, "
                        "creato_ts) VALUES (?,?,?,?)",
                        (codice, str(referente_id), tipo,
                         datetime.datetime.now().isoformat(timespec="seconds")))
            con.execute("COMMIT")
            return codice
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    # ── registrazione referee -> crediti per entrambi ──────────────────────────
    def registra_referee(self, codice: Any, referee_id: str) -> EsitoReferral:
        if self._firma.decodifica(codice) is None:
            return EsitoReferral(False, "firma_invalida")     # codice falsificato
        if not (isinstance(referee_id, str) and referee_id.strip()):
            return EsitoReferral(False, "referee_non_valido")
        ora = self._now()
        scad = ora + self._validita
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            rec = con.execute("SELECT referente_id, tipo FROM referral_codici WHERE "
                              "codice=?", (codice,)).fetchone()
            if rec is None:
                con.execute("ROLLBACK")
                return EsitoReferral(False, "codice_inesistente")
            referente, tipo = rec["referente_id"], rec["tipo"]
            if str(referee_id) == referente:
                con.execute("ROLLBACK")
                return EsitoReferral(False, "auto_referral")
            gia = con.execute("SELECT 1 FROM referral_eventi WHERE referee_id=? AND "
                              "tipo=?", (str(referee_id), tipo)).fetchone()
            if gia is not None:
                con.execute("ROLLBACK")
                return EsitoReferral(False, "gia_referito")
            con.execute("INSERT INTO referral_eventi (codice, referee_id, tipo, ts) "
                        "VALUES (?,?,?,?)", (codice, str(referee_id), tipo, ora))
            self._accredita(con, referente, self._cr_ref, scad, ora, "referral_referente")
            self._accredita(con, str(referee_id), self._cr_ree, scad, ora,
                            MOTIVO_BENVENUTO)
            con.execute("COMMIT")
            return EsitoReferral(True, "", self._cr_ref, self._cr_ree)
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def qualifica_referee(self, referee_id: Any, *, premio_cents: int,
                          tipo: str = "host") -> Dict[str, Any]:
        """L'invitato (referee) ha fatto i giorni di soggiorno richiesti -> premia il REFERENTE
        con `premio_cents`, UNA SOLA VOLTA. I giorni li conta chi chiama
        (`fase83_server.premi_invito_una_passata`)."""
        if not (isinstance(referee_id, str) and referee_id.strip()) or \
                not _intero_pos(premio_cents):
            return {"ok": False, "motivo": "input_non_valido"}
        motivo = MOTIVO_PREMIO + str(referee_id)
        ora = self._now()
        scad = ora + self._validita
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            ev = con.execute("SELECT codice FROM referral_eventi WHERE referee_id=? AND tipo=?",
                             (str(referee_id), tipo)).fetchone()
            if ev is None:
                con.execute("ROLLBACK")
                return {"ok": False, "motivo": "non_referito"}      # non arrivato da un invito
            gia = con.execute("SELECT 1 FROM crediti WHERE motivo=?", (motivo,)).fetchone()
            if gia is not None:
                con.execute("ROLLBACK")
                return {"ok": False, "motivo": "gia_qualificato"}    # premio già dato (dedup)
            rec = con.execute("SELECT referente_id FROM referral_codici WHERE codice=?",
                              (ev["codice"],)).fetchone()
            referente = rec["referente_id"] if rec is not None else ""
            if not referente:
                con.execute("ROLLBACK")
                return {"ok": False, "motivo": "referente_ignoto"}
            self._accredita(con, referente, int(premio_cents), scad, ora, motivo)
            con.execute("COMMIT")
            return {"ok": True, "referente_id": referente, "premio_cents": int(premio_cents)}
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    def invitati_senza_premio(self, tipo: str = "host") -> List[str]:
        """Chi e' arrivato da un invito e non ha ancora fatto premiare chi l'ha portato."""
        con = self._apri()
        try:
            return [r["referee_id"] for r in con.execute(
                "SELECT referee_id FROM referral_eventi WHERE tipo=? AND NOT EXISTS "
                "(SELECT 1 FROM crediti WHERE motivo = ? || referral_eventi.referee_id) "
                "ORDER BY ts, id", (tipo, MOTIVO_PREMIO))]
        finally:
            con.close()

    @staticmethod
    def _accredita(con: sqlite3.Connection, utente: str, importo: int, scad: int,
                   ora: int, motivo: str) -> None:
        if importo <= 0:
            return
        con.execute("INSERT INTO crediti (utente_id, importo_cents, residuo_cents, "
                    "scadenza, motivo, creato_ts) VALUES (?,?,?,?,?,?)",
                    (utente, importo, importo, scad, motivo, ora))

    # ── credito: disponibile + uso (non-cashabile, solo riduzione del dovuto) ──
    def _dal(self, utente_id: str) -> Optional[int]:
        """Da quando si spende il benvenuto. Si chiede PRIMA di aprire il nostro archivio, mai
        con la scrittura in corso: legge un altro archivio, e se quello non si legge grida."""
        return self._benvenuto_dal(str(utente_id)) if self._benvenuto_dal is not None else None

    def _spendibili(self, con: sqlite3.Connection, utente_id: str, dal: Optional[int],
                    ora: int) -> List[Tuple[int, int, int]]:
        """I crediti che si possono spendere adesso: (scadenza, id, residuo), prima quelli che
        scadono prima. Il benvenuto si apre a `dal` e scade contando da li'."""
        fuori = []
        for r in con.execute("SELECT id, residuo_cents, scadenza, motivo FROM crediti "
                             "WHERE utente_id=? AND residuo_cents>0", (str(utente_id),)):
            scade = r["scadenza"]
            if self._benvenuto_dal is not None and r["motivo"] == MOTIVO_BENVENUTO:
                if dal is None or ora < dal:
                    continue
                scade = dal + self._validita
            if scade > ora:
                fuori.append((scade, r["id"], r["residuo_cents"]))
        return sorted(fuori)

    def credito_disponibile(self, utente_id: str) -> int:
        ora, dal = self._now(), self._dal(utente_id)
        con = self._apri()
        try:
            return sum(residuo for _scade, _id, residuo in
                       self._spendibili(con, utente_id, dal, ora))
        finally:
            con.close()

    def benvenuto_in_attesa(self, utente_id: str) -> Tuple[int, Optional[int]]:
        """Per il pannello: (centesimi di benvenuto non ancora spendibili, da quando lo sono).
        La data e' None finche' non c'e'; i centesimi sono 0 da quando il benvenuto e' aperto."""
        ora, dal = self._now(), self._dal(utente_id)
        con = self._apri()
        try:
            r = con.execute("SELECT residuo_cents FROM crediti WHERE utente_id=? AND motivo=?",
                            (str(utente_id), MOTIVO_BENVENUTO)).fetchone()
        finally:
            con.close()
        if r is None or self._benvenuto_dal is None:
            return 0, None
        return (r["residuo_cents"] if dal is None or ora < dal else 0), dal

    def rendi_credito(self, utente_id: str, importo_cents: int, motivo: str) -> bool:
        """Rende un credito gia' consumato su una prenotazione poi rimborsata tutta. Una volta
        sola per `motivo`: un retry non raddoppia. True = accreditato adesso."""
        if not _intero_pos(importo_cents):
            return False
        ora = self._now()
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT 1 FROM crediti WHERE motivo=?", (motivo,)).fetchone() is not None:
                con.execute("ROLLBACK")
                return False
            self._accredita(con, str(utente_id), importo_cents, ora + self._validita, ora, motivo)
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

    def usa_credito(self, utente_id: str, dovuto_cents: int) -> Dict[str, int]:
        """Applica i crediti NON SCADUTI (prima quelli che scadono prima) per ridurre il
        dovuto. Mai sotto zero, mai oltre il dovuto. Ritorna {scontato, da_pagare}."""
        if not _intero_pos(dovuto_cents):
            return {"scontato_cents": 0, "da_pagare_cents": 0}
        ora, dal = self._now(), self._dal(utente_id)
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            scontato = 0
            for _scade, id_credito, residuo in self._spendibili(con, utente_id, dal, ora):
                if scontato >= dovuto_cents:
                    break
                applica = min(residuo, dovuto_cents - scontato)
                con.execute("UPDATE crediti SET residuo_cents=residuo_cents-? WHERE id=?",
                            (applica, id_credito))
                scontato += applica
            con.execute("COMMIT")
            return {"scontato_cents": scontato,
                    "da_pagare_cents": dovuto_cents - scontato}
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()


# ─────────────────────────────────────────────────────────────────────────────
# Connessione condivisa per :memory:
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


def crea_viral_loop(percorso: str, segreto: bytes, **kw: Any) -> ViralLoopEngine:
    firma = FirmaQuote(segreto)
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        return ViralLoopEngine(lambda: _ConnCondivisa(con), firma, **kw)
    return ViralLoopEngine(lambda: sqlite3.connect(percorso, timeout=30), firma, **kw)
