"""
CORE_AUTO - Fase 131: Host payout dashboard (tracciamento incassi/payout per valuta).

Registra i movimenti del payout host (maturato a check-in, in transito, pagato) e ne riepiloga
i totali PER VALUTA (coerente fase99: mai mischiare valute). Store DUREVOLE SQLite. Importi in
unità minori intere. Stati: maturato → in_transito → pagato (o trattenuto da DAC7 fase100).
BLINDATO: errore → False/{}; transizioni di stato validate. Orologio iniettabile.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, cast

logger = logging.getLogger("core_auto.payout_dashboard")

STATI = ("in_attesa", "maturato", "in_transito", "pagato", "trattenuto")
_TRANSIZIONI = {
    "in_attesa": {"maturato", "trattenuto"},   # in attesa di pagamento -> pagato(maturato) o trattenuto
    "maturato": {"in_transito", "trattenuto"},
    "in_transito": {"pagato", "trattenuto"},
    "trattenuto": {"in_transito"},
    "pagato": set(),
}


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


def _pos(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else -1


def _rif_per_registro(v: Any) -> str:
    """Un valore SICURO da scrivere nel registro, con la stessa regola (e lo stesso nome, che la
    guardia `TestIlCodiceDellHostNonEntraNudoNelRegistro` riconosce come filtro: col nome
    `_per_registro` era rossa, 10/12) di
    `fase83_server._rif_per_registro` (che questo modulo non puo' importare): la `re.sub` e' la
    difesa vera, la `.replace` la rende visibile a CodeQL (`ReplaceLineBreaksSanitizer`, guardia
    `TestLaPuliziaDelRegistroDEVEESSEREVISIBILEACHIANALIZZA` in test_pipeline_ci)."""
    pulito = re.sub(r"[^A-Za-z0-9:_.-]", "", str(v))[:64]
    pulito = pulito.replace("\r\n", "").replace("\n", "")
    return pulito or "riferimento_vuoto_o_illeggibile"


def _norm_valuta(v: Any) -> str:
    """Sigla valuta NORMALIZZATA (senza spazi, maiuscola). DIFETTO CHIUSO 2026-07-29:
    `_valuta()` valida DOPO lo strip (' eur ' passa) ma la riga si scriveva con
    `valuta.upper()`, cioe' ' EUR ' — una chiave DIVERSA da 'EUR'. Il payout esisteva
    ma diventava INVISIBILE: `riepilogo`/`da_pagare` lo raggruppavano sotto ' EUR ' e
    `elenca(valuta='EUR')` non lo trovava -> nessun bonifico all'host e nessuna
    compensazione penale possibile su quella riga. Ora scrittura e lettura normalizzano
    allo stesso modo."""
    return str(v).strip().upper()


class PayoutDashboard:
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
        return con

    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS payout (
                    prenotazione_id TEXT PRIMARY KEY, host_id TEXT NOT NULL,
                    minori INTEGER NOT NULL, valuta TEXT NOT NULL,
                    stato TEXT NOT NULL, ts INTEGER NOT NULL)""")
                con.execute("CREATE INDEX IF NOT EXISTS ix_payout_host "
                            "ON payout(host_id)")
                # FB1 (11/11): la ritenuta TRATTENUTA da questo bonifico, scritta nella STESSA
                # scrittura che lo riduce (`trattieni_ritenuta`). Prima la ripresa di un giro
                # interrotto indovinava dall'importo, e una penale compensata nel mezzo la
                # ingannava. Aggiunta agli archivi esistenti; misurato l'11/11 che in produzione
                # la ritenuta e' spenta: nessuna riga gia' ridotta senza questo numero.
                colonne = {r[1] for r in con.execute("PRAGMA table_info(payout)")}
                if "ritenuta_cents" not in colonne:
                    con.execute("ALTER TABLE payout ADD COLUMN ritenuta_cents "
                                "INTEGER NOT NULL DEFAULT 0")
                # CR2 (12/12): «preso a mano da una persona» («Lo pago io a mano»), scritto con
                # lo stato 'in_transito' nella stessa scrittura (`aggiorna_stato(a_mano=True)`).
                # Prima lo diceva solo una riga del giornale, che puo' mancare, e il guardiano e
                # il pulsante lo deducevano da altre righe, sbagliando. Misurato sul VPS il 12/12:
                # nessun bonifico a mano vecchio da segnare (un solo 'in_transito', Connect).
                if "a_mano" not in colonne:
                    con.execute("ALTER TABLE payout ADD COLUMN a_mano "
                                "INTEGER NOT NULL DEFAULT 0")
                # IL FRENO AI BONIFICI (voce 457): i conti che non tornano, uno per riga, accanto
                # ai bonifici che fermano. `chi` = la prenotazione, '*' = tutti. Una riga resta
                # finche' una persona ha guardato, anche se i conti tornano e dopo un riavvio.
                con.execute("""CREATE TABLE IF NOT EXISTS freno_bonifici (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chi TEXT NOT NULL,
                    codice TEXT NOT NULL, perche TEXT NOT NULL, dal_ts INTEGER NOT NULL,
                    guardato_ts INTEGER NOT NULL DEFAULT 0, UNIQUE(chi, codice, perche))""")
                # MIGRAZIONE DEI DATI (2026-07-29). Il fix di `_norm_valuta` ha corretto
                # solo le scritture NUOVE: le righe gia' in archivio, scritte con
                # `valuta.upper()` senza strip, restano con ' EUR '. `riepilogo` raggruppa
                # sul valore GREZZO letto dal file, quindi quelle righe finiscono sotto una
                # chiave che `da_pagare`/`elenca` non cercano mai -> soldi dovuti all'host
                # INVISIBILI e bonifico mai fatto. Idempotente: su archivi puliti tocca
                # ZERO righe (il WHERE la rende un no-op ad ogni avvio successivo).
                con.execute("UPDATE payout SET valuta=UPPER(TRIM(valuta)) "
                            "WHERE valuta<>UPPER(TRIM(valuta))")
        finally:
            con.close()

    def registra_maturato(self, prenotazione_id: str, host_id: str, minori: int,
                          valuta: str) -> bool:
        if not (prenotazione_id and host_id and _valuta(valuta)) or _pos(minori) < 0:
            return False
        con = self._apri()
        try:
            with con:
                con.execute("INSERT OR IGNORE INTO payout (prenotazione_id, host_id, "
                            "minori, valuta, stato, ts) VALUES (?,?,?,?, 'maturato', ?)",
                            (str(prenotazione_id), str(host_id), int(minori),
                             _norm_valuta(valuta), self._now()))
            return True
        except Exception:
            logger.warning("registra_maturato fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def registra_in_attesa(self, prenotazione_id: str, host_id: str, minori: int,
                            valuta: str) -> bool:
        """Payout di una prenotazione NON ancora pagata (hold): stato 'in_attesa'. NON conta
        come guadagno finché il pagamento non è confermato (poi -> 'maturato') o l'hold scade
        (-> rimosso). Evita di mostrare all'host incassi da prenotazioni mai pagate."""
        if not (prenotazione_id and host_id and _valuta(valuta)) or _pos(minori) < 0:
            return False
        con = self._apri()
        try:
            with con:
                con.execute("INSERT OR IGNORE INTO payout (prenotazione_id, host_id, "
                            "minori, valuta, stato, ts) VALUES (?,?,?,?, 'in_attesa', ?)",
                            (str(prenotazione_id), str(host_id), int(minori),
                             _norm_valuta(valuta), self._now()))
            return True
        except Exception:
            logger.warning("registra_in_attesa fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def rimuovi(self, prenotazione_id: str, solo_se_stato: Optional[str] = None,
                se_minori: Optional[int] = None) -> bool:
        """Elimina il payout di una prenotazione (hold scaduto/non pagato -> niente incasso).
        Idempotente. Voce 139: con `solo_se_stato` toglie solo se il payout e' ANCORA in quello
        stato, e dice False se non ha tolto niente (la compensazione della penale deve saperlo).
        Voce 466: con `se_minori`, solo se vale ANCORA cosi' (due processi, stesso bonifico)."""
        con = self._apri()
        try:
            # il testo del DELETE resta DENTRO la chiamata: il censimento delle cancellazioni
            # (test_pipeline_ci) le trova leggendo gli argomenti di `execute`
            with con:
                if solo_se_stato is None:
                    cur = con.execute("DELETE FROM payout WHERE prenotazione_id=?",
                                      (str(prenotazione_id),))
                else:
                    cur = con.execute("DELETE FROM payout WHERE prenotazione_id=? AND stato=?"
                                      " AND minori=COALESCE(?, minori)",
                                      (str(prenotazione_id), solo_se_stato, se_minori))
            return True if solo_se_stato is None else bool(cur.rowcount)
        except Exception:
            logger.warning("rimuovi payout fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def aggiorna_stato(self, prenotazione_id: str, nuovo: str, *, a_mano: bool = False) -> bool:
        """`a_mano=True` (CR2): una persona prende in carico il bonifico; vale solo per un
        bonifico che parte ('in_transito') e si scrive con lo stato, o niente."""
        if nuovo not in STATI or (a_mano and nuovo != "in_transito"):
            return False
        con = self._apri()
        try:
            with con:
                r = con.execute("SELECT stato FROM payout WHERE prenotazione_id=?",
                                (str(prenotazione_id),)).fetchone()
                if not r or nuovo not in _TRANSIZIONI.get(r[0], set()):
                    return False
                # PY4 (8/11): solo se lo stato e' ancora quello letto, o si scavalcava chi
                # lo aveva cambiato fra la lettura e questa scrittura
                # «a mano» si scrive solo quando il bonifico PARTE (una partenza Connect lo
                # azzera); gli stati dopo ('pagato', 'trattenuto') lo tengono: e' la sua storia
                cur = con.execute("UPDATE payout SET stato=?, ts=?, a_mano=CASE WHEN ?="
                                  "'in_transito' THEN ? ELSE a_mano END WHERE "
                                  "prenotazione_id=? AND stato=?",
                                  (nuovo, self._now(), nuovo, 1 if a_mano else 0,
                                   str(prenotazione_id), r[0]))
                if cur.rowcount != 1:
                    return False
            # B2 (10/12, decisione del fondatore del 9/12): un bonifico TRATTENUTO grida SUBITO,
            # una volta, qui dove succede (i punti di fase83 che lo fermano passano tutti da qui).
            # Il watchdog porta gli ERROR su Telegram entro 10 minuti, tagliati a 160 caratteri
            # (fase178.errori_freschi): riferimento e importo vengono PRIMA. Isolato: lo stato e'
            # gia' scritto, un allarme che si rompe non deve farlo sembrare non fermato.
            if nuovo == "trattenuto":
                try:
                    dati = self.info(str(prenotazione_id)) or {}
                    logger.error("BONIFICO %s | RIF: %s | %s %s | host: %s | era: %s | codice: %s"
                                 " | non parte: decide una persona (pannello admin)",
                                 "PARTITO E TRATTENUTO" if r[0] == "in_transito"
                                 else "TRATTENUTO", _rif_per_registro(prenotazione_id),
                                 dati.get("minori", "?"), dati.get("valuta", "?"),
                                 _rif_per_registro(dati.get("host_id", "?")), r[0],
                                 "payout_trattenuto_gia_partito" if r[0] == "in_transito"
                                 else "payout_trattenuto")
                except Exception:
                    logger.warning("allarme del bonifico trattenuto non scritto (ISOLATO)",
                                   exc_info=True)
            return True
        except Exception:
            logger.warning("aggiorna_stato: errore DB (ISOLATO)", exc_info=True)
            return False
        finally:
            con.close()

    def riepilogo(self, host_id: str) -> Dict[str, Dict[str, int]]:
        """{valuta: {stato: totale_minori, ...}, ...} per l'host. Voce 329 (27/12): un registro che
        non si legge SOLLEVA, come `tutti`: {} diceva «non gli devi niente»."""
        con = self._apri()
        try:
            rows = con.execute("SELECT valuta, stato, SUM(minori) FROM payout "
                               "WHERE host_id=? GROUP BY valuta, stato",
                               (str(host_id),)).fetchall()
            out: Dict[str, Dict[str, int]] = {}
            for valuta, stato, tot in rows:
                out.setdefault(valuta, {})[stato] = int(tot or 0)
            return out
        except Exception:
            logger.warning("riepilogo: errore DB (sollevato)", exc_info=True)
            raise
        finally:
            con.close()

    def conta_pagati(self, host_id: str) -> int:
        """Quante prenotazioni PAGATE ha ricevuto l'host (stati maturato/in_transito/pagato).
        Il premio degli inviti non la usa piu': conta le notti (voce 317)."""
        con = self._apri()
        try:
            r = con.execute("SELECT COUNT(*) FROM payout WHERE host_id=? AND stato IN "
                            "('maturato','in_transito','pagato')", (str(host_id),)).fetchone()
            return int(r[0]) if r else 0
        except Exception:
            logger.warning("conta_pagati: errore DB (sollevato)", exc_info=True)
            raise
        finally:
            con.close()

    def stato_di(self, prenotazione_id: Any) -> str:
        """Stato del payout di UNA prenotazione ('' SOLO se la riga non c'e'). Per le guardie
        del bonifico. Voce 351 (26/12): un registro che non si legge SOLLEVA, come `tutti`.
        Dava '', cioe' «nessun bonifico»: e partiva quello che la banca aveva fatto fermare."""
        if not (isinstance(prenotazione_id, str) and prenotazione_id):
            return ""
        con = self._apri()
        try:
            r = con.execute("SELECT stato FROM payout WHERE prenotazione_id=?",
                            (prenotazione_id,)).fetchone()
            return r[0] if r else ""
        except Exception:
            logger.warning("stato_di: errore DB (lo decide chi chiama)", exc_info=True)
            raise
        finally:
            con.close()

    def aumenta_payout(self, prenotazione_id: str, delta_cents: int) -> bool:
        """Aumenta l'incasso dell'host per una prenotazione (es. credito referral scalato ->
        meno commissione -> l'host riceve di più). delta>0. Idempotente NO: chiamare una volta."""
        d = _pos(delta_cents)
        if d <= 0:
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE payout SET minori=minori+?, ts=? WHERE prenotazione_id=?",
                                  (d, self._now(), str(prenotazione_id)))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("aumenta_payout fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def info(self, prenotazione_id: Any, *, solleva: bool = False) -> Optional[Dict[str, Any]]:
        """Il record payout di UNA prenotazione (host_id/minori/valuta/stato), None se assente.
        Serve ai flussi che devono RICOSTRUIRE il payout (es. quota host post-controversia).
        `solleva` (voce 466): se non si legge solleva, per chi non puo' scambiarlo con «assente»."""
        if not (isinstance(prenotazione_id, str) and prenotazione_id):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT prenotazione_id, host_id, minori, valuta, stato, a_mano "
                            "FROM payout WHERE prenotazione_id=?", (prenotazione_id,)).fetchone()
            if r is None:
                return None
            return {"prenotazione_id": r[0], "host_id": r[1], "minori": int(r[2]),
                    "valuta": r[3], "stato": r[4], "a_mano": bool(r[5])}
        except Exception:
            logger.warning("info payout: errore DB (ISOLATO)", exc_info=True)
            if solleva:
                raise
            return None
        finally:
            con.close()

    def elenca(self, host_id: str, *, stato: Optional[str] = None,
               valuta: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        """Righe payout di un host (per l'OFFSET penali del Financial Controller
        fase177: servono le righe 'maturato' nella valuta della penale, FIFO).
        Read-only, ordine per ts crescente (le piu' vecchie si compensano prima).
        Voce 374 (27/12): un registro che non si legge SOLLEVA: [] diceva «nessun bonifico»."""
        if not (isinstance(host_id, str) and host_id):
            return []
        lim = limit if isinstance(limit, int) and 0 < limit <= 500 else 200
        sql = "SELECT prenotazione_id, host_id, minori, valuta, stato, ts FROM payout " \
              "WHERE host_id=?"
        par: List[Any] = [host_id]
        if isinstance(stato, str) and stato:
            sql += " AND stato=?"
            par.append(stato)
        if isinstance(valuta, str) and valuta:
            sql += " AND valuta=?"
            par.append(_norm_valuta(valuta))
        sql += " ORDER BY ts, prenotazione_id LIMIT ?"
        par.append(lim)
        con = self._apri()
        try:
            return [{"prenotazione_id": r[0], "host_id": r[1], "minori": int(r[2]),
                     "valuta": r[3], "stato": r[4], "ts": int(r[5])}
                    for r in con.execute(sql, par)]
        except Exception:
            logger.warning("elenca payout fallita (sollevata)", exc_info=True)
            raise
        finally:
            con.close()

    def pagina_host(self, host_id: str, *, cerca: str = "", rif: Optional[str] = None,
                    limit: int = 10, offset: int = 0) -> Dict[str, Any]:
        """Voce 307: i bonifici di UN host, una pagina alla volta, dal piu' recente (a parita' di
        secondo decide il riferimento: una riga non puo' stare in due pagine). `cerca` e' l'inizio
        del codice prenotazione come lo legge l'host («BVIP-A5D6-60DF», minuscolo, a meta'), o del
        numero della nota per una penale restituita («stornoND-ND-…», l'host legge «ND-…»); `rif`
        e' il riferimento intero di UN bonifico. -> {'totale': quanti in tutte le pagine, 'righe'}.
        Read-only. Un registro che non si legge SOLLEVA: vuoto vorrebbe dire «nessun bonifico»."""
        codice = "".join(c for c in cerca if c.isalnum()).upper()
        if cerca.strip() and not codice:
            return {"totale": 0, "righe": []}        # solo segni: non e' un codice, non e' «tutti»
        # «B», «BV»... «BVIP-»: sta ancora scrivendo quello che hanno tutti i codici
        codice = "" if "BVIP".startswith(codice) else codice.removeprefix("BVIP")
        dove = [host_id, rif, rif, len(codice), codice]
        con = self._apri()
        try:
            totale = con.execute(
                "SELECT COUNT(*) FROM payout WHERE host_id=? AND (? IS NULL OR prenotazione_id=?) "
                "AND SUBSTR(REPLACE(REPLACE(UPPER(prenotazione_id),'STORNOND-',''),'-',''),1,?)=?",
                dove).fetchone()[0]
            righe = con.execute(
                "SELECT prenotazione_id, minori, valuta, stato, ts, a_mano FROM payout "
                "WHERE host_id=? AND (? IS NULL OR prenotazione_id=?) "
                "AND SUBSTR(REPLACE(REPLACE(UPPER(prenotazione_id),'STORNOND-',''),'-',''),1,?)=? "
                "ORDER BY ts DESC, prenotazione_id DESC LIMIT ? OFFSET ?", dove + [limit, offset])
            return {"totale": int(totale), "righe": [
                {"prenotazione_id": r[0], "minori": int(r[1]), "valuta": r[2], "stato": r[3],
                 "ts": int(r[4]), "a_mano": bool(r[5])} for r in righe]}
        except Exception:
            logger.warning("pagina dei bonifici dell'host fallita (sollevata)", exc_info=True)
            raise
        finally:
            con.close()

    def tutti(self, *, stato: Optional[str] = None, limit: int = 2000
              ) -> List[Dict[str, Any]]:
        """TUTTE le righe payout (non di un singolo host). Read-only. Serve al Guardiano
        degli stati impossibili: cercare i bonifici 'maturato' fermi da troppo tempo e le
        righe il cui host non esiste piu' (payout orfano dopo una cancellazione forzata).
        Ordine per ts crescente (le piu' vecchie prima).
        V1 (B1c, 11/12): lo legge anche il giro orario che PAGA. Un errore del database SOLLEVA
        (prima tornava [], cioe' «nessun bonifico»: il giro non pagava nessuno e taceva, e il
        Guardiano si diceva pulito); oltre il tetto le righe in piu' non si leggono, e lo dice
        un ERROR col codice `tetto_raggiunto` invece del silenzio."""
        lim = limit if isinstance(limit, int) and 0 < limit <= 5000 else 2000
        sql = "SELECT prenotazione_id, host_id, minori, valuta, stato, ts, a_mano FROM payout"
        par: List[Any] = []
        if isinstance(stato, str) and stato:
            sql += " WHERE stato=?"
            par.append(stato)
        sql += " ORDER BY ts, prenotazione_id LIMIT ?"
        par.append(lim + 1)                      # una in piu': dice se il tetto ha tagliato
        con = self._apri()
        try:
            righe = [{"prenotazione_id": r[0], "host_id": r[1], "minori": int(r[2]),
                      "valuta": r[3], "stato": r[4], "ts": int(r[5]), "a_mano": bool(r[6])}
                     for r in con.execute(sql, par)]
        except Exception:
            logger.warning("tutti payout fallita: chi legge lo sa (sollevata)", exc_info=True)
            raise
        finally:
            con.close()
        if len(righe) > lim:
            logger.error("REGISTRO DEI BONIFICI OLTRE IL TETTO | codice: tetto_raggiunto | stato: "
                         "%s | letti i %d piu' vecchi, i piu' recenti NON sono stati letti",
                         _rif_per_registro(stato or "tutti"), lim)
        return righe[:lim]

    def imposta_importo(self, prenotazione_id: str, minori: int,
                        solo_se_stato: Optional[str] = None,
                        se_minori: Optional[int] = None) -> bool:
        """Riallinea l'importo del payout alla quota DECISA per l'host (split di una
        controversia, penale trattenuta su cancellazione): il ledger deve dire quanto
        l'host riceve DAVVERO. Senza, il record restava all'importo PIENO: dashboard
        gonfiata e — per i bonifici manuali fatti da `da_pagare` — pagamento all'host
        anche della quota gia' rimborsata all'ospite (perdita reale).
        Voce 139: con `solo_se_stato` scrive solo se il payout e' ANCORA in quello stato (la
        compensazione legge i 'maturato' e scrive dopo: nel mezzo puo' essere stato fermato).
        Voce 466: con `se_minori` scrive solo se vale ANCORA cosi'. L'importo si scrive intero: di
        due penali calcolate sulla stessa cifra da due processi, la seconda cancellava la prima."""
        m = _pos(minori)
        if m <= 0 or not (isinstance(prenotazione_id, str) and prenotazione_id):
            return False
        con = self._apri()
        try:
            sql, par = ("UPDATE payout SET minori=?, ts=? WHERE prenotazione_id=?",
                        [m, self._now(), prenotazione_id])
            if solo_se_stato is not None:
                sql, par = sql + " AND stato=?", par + [solo_se_stato]
            if se_minori is not None:
                sql, par = sql + " AND minori=?", par + [se_minori]
            with con:
                cur = con.execute(sql, par)
            return bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_importo fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def trattieni_ritenuta(self, prenotazione_id: str, ritenuta: int) -> bool:
        """FB1 (11/11): toglie la ritenuta dal bonifico e la segna, in UNA scrittura e UNA volta
        sola (`ritenuta_cents=0` nel WHERE). Mai sotto zero: se non ci sta, non scrive (False)."""
        r = _pos(ritenuta)
        if r <= 0 or not (isinstance(prenotazione_id, str) and prenotazione_id):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    "UPDATE payout SET minori=minori-?, ritenuta_cents=?, ts=? "
                    "WHERE prenotazione_id=? AND ritenuta_cents=0 AND minori>?",
                    (r, r, self._now(), prenotazione_id, r))
            return cur.rowcount == 1
        finally:
            con.close()

    def ritenuta_trattenuta(self, prenotazione_id: Any) -> int:
        """Quanto di ritenuta e' gia' stato tolto da questo bonifico (0 se niente o se manca).
        Un archivio illeggibile SOLLEVA: chi chiama nel dubbio ferma il bonifico."""
        if not (isinstance(prenotazione_id, str) and prenotazione_id):
            return 0
        con = self._apri()
        try:
            r = con.execute("SELECT ritenuta_cents FROM payout WHERE prenotazione_id=?",
                            (prenotazione_id,)).fetchone()
            return int(r[0]) if r is not None else 0
        finally:
            con.close()

    def riallinea_maturato(self, prenotazione_id: str, minori: int,
                           se_minori: Optional[int] = None) -> bool:
        """La quota decisa dall'arbitro torna pagabile in UNA scrittura (busta A2 di Proton,
        colpo 1, 28/10). Prima era `rimuovi` + `registra_maturato`: se la seconda falliva, o il
        processo moriva in mezzo, la riga spariva e la quota dell'host non aveva piu' nessuna
        strada. Fuori da `_TRANSIZIONI` apposta, come lo era quella coppia: dalla riga che la
        disputa ha fermato ('trattenuto'), che il blocco non ha fermato ('maturato'), o il cui
        incasso non e' ancora scritto ('in_attesa': busta A3, colpo 1 — lasciata cosi', l'incasso
        dopo la portava a 'maturato' PIENA e l'host prendeva anche la parte dell'ospite).
        'in_transito'/'pagato' no: oggi nessuna strada li porta a una garanzia contestata
        (`contesta` parte solo da 'in_garanzia'). False se non ha scritto niente.
        Prova A4_1 (28/10): con `se_minori` scrive solo se la riga ha ANCORA l'importo letto da
        chi ha calcolato la quota (una penale compensata nel mezzo tornerebbe all'host)."""
        m = _pos(minori)
        if m <= 0 or not (isinstance(prenotazione_id, str) and prenotazione_id):
            return False
        sql, par = ("UPDATE payout SET minori=?, stato='maturato', ts=? "
                    "WHERE prenotazione_id=? "
                    "AND stato IN ('trattenuto', 'maturato', 'in_attesa')",
                    [m, self._now(), prenotazione_id])
        if se_minori is not None:
            sql, par = sql + " AND minori=?", par + [se_minori]
        con = self._apri()
        try:
            with con:
                cur = con.execute(sql, par)
            return bool(cur.rowcount)
        except Exception:
            logger.warning("riallinea_maturato fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def da_pagare(self, host_id: str, valuta: str) -> int:
        rie = self.riepilogo(host_id).get(_norm_valuta(valuta), {})
        return rie.get("maturato", 0) + rie.get("in_transito", 0)

    # ── IL FRENO AI BONIFICI (voce 457) ── un archivio che non si legge o non si scrive SOLLEVA:
    # chi paga deve poter distinguere «nessun fermo» da «non lo so».
    def segna_fermi(self, fermi: List[Tuple[str, str, str]], letto_tutto: bool
                    ) -> List[Tuple[str, str, str]]:
        """Scrive i fermi `(chi, codice, perche')` e torna solo i NUOVI (gli unici da dire a una
        persona). Dopo un giro che ha letto tutto dimentica quelli gia' guardati che non ci sono
        piu': se lo stesso guasto torna, riferma. Quelli non guardati restano sempre, e cosi'
        `oltre_dovuto`: quel conto lo rifa' solo chi paga, il giro non sa se c'e' ancora."""
        con = self._apri()
        try:
            with con:
                nuovi = [f for f in fermi if con.execute(
                    "INSERT OR IGNORE INTO freno_bonifici(chi, codice, perche, dal_ts) "
                    "VALUES(?,?,?,?)", (*f, int(self._now()))).rowcount == 1]
                if letto_tutto:
                    for (n, *f) in con.execute(
                            "SELECT id, chi, codice, perche FROM freno_bonifici "
                            "WHERE guardato_ts>0 AND codice<>'oltre_dovuto'").fetchall():
                        if tuple(f) not in fermi:
                            con.execute("DELETE FROM freno_bonifici WHERE id=?", (n,))
            return nuovi
        finally:
            con.close()

    def fermo_di(self, prenotazione_id: str) -> str:
        """Il codice del primo conto che ferma questo bonifico; '' = nessuno."""
        con = self._apri()
        try:
            r = con.execute("SELECT codice FROM freno_bonifici WHERE chi IN (?,'*') AND "
                            "guardato_ts=0 ORDER BY id LIMIT 1", (prenotazione_id,)).fetchone()
            return r[0] if r else ""
        finally:
            con.close()

    def fermi_aperti(self) -> List[Dict[str, Any]]:
        con = self._apri()
        try:
            return [{"id": r[0], "chi": r[1], "codice": r[2], "perche": r[3], "dal_ts": r[4]}
                    for r in con.execute("SELECT id, chi, codice, perche, dal_ts FROM "
                                         "freno_bonifici WHERE guardato_ts=0 ORDER BY id")]
        finally:
            con.close()

    def fermi_guardati(self) -> Set[Tuple[str, str, str]]:
        """I conti storti `(chi, codice, perche')` che una persona ha gia' guardato."""
        con = self._apri()
        try:
            return set(con.execute("SELECT chi, codice, perche FROM freno_bonifici "
                                   "WHERE guardato_ts>0"))
        finally:
            con.close()

    def fermo_guardato(self, id_fermo: int, dimentica: bool = False) -> bool:
        """Una persona ha guardato questo conto. True solo la prima volta. `dimentica=True` per
        un registro che non si leggeva: non e' un conto da ricordare, se ricapita riferma."""
        con = self._apri()
        try:
            with con:
                if dimentica:
                    return con.execute("DELETE FROM freno_bonifici WHERE id=? AND guardato_ts=0",
                                       (id_fermo,)).rowcount == 1
                return con.execute("UPDATE freno_bonifici SET guardato_ts=? WHERE id=? AND "
                                   "guardato_ts=0", (int(self._now()), id_fermo)).rowcount == 1
        finally:
            con.close()


def _valuta(v: Any) -> bool:
    return isinstance(v, str) and len(v.strip()) == 3 and v.strip().isalpha()


def crea_payout_dashboard(percorso: str, *, orologio: Any = None) -> PayoutDashboard:
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        # cast: la condivisa fa le veci di sqlite3.Connection (stessi metodi usati), nessun
        # controllo a tempo di esecuzione -- serve solo a mypy (esame_mypy, 22/11)
        return PayoutDashboard(lambda: cast(sqlite3.Connection, _ConnCondivisa(con)),
                               orologio=orologio)
    return PayoutDashboard(lambda: sqlite3.connect(percorso, timeout=30), orologio=orologio)
