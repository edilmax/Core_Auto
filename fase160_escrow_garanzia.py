"""
CORE_AUTO - Fase 160: ESCROW DI GARANZIA (i soldi all'host solo se la struttura corrisponde).

Il differenziatore vs i colossi: alla prenotazione i fondi destinati all'host restano BLOCCATI
in garanzia. L'host li riceve SOLO se:
  - l'ospite entra e conferma "tutto come dichiarato", OPPURE
  - passa la finestra post check-in senza contestazioni (auto-rilascio).
Se l'ospite contesta (servizio dichiarato mancante / non conforme) -> i fondi NON vengono
rilasciati: si apre una risoluzione (rimborso totale/parziale all'ospite). Tutela ospite E noi.

Macchina a stati DETERMINISTICA, durevole (SQLite, conn-per-op), denaro SOLO in cents interi,
CONSERVAZIONE esatta (host_riceve + ospite_rimborso == importo). Il movimento reale di denaro
(payout/refund Stripe) e' DELEGATO/gated: qui si decide CHI prende COSA, mai si tocca il PSP.
Stati: in_garanzia -> rilasciato | contestato -> risolto(rilasciato|rimborsato|parziale).
"""
from __future__ import annotations

import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

FINESTRA_ORE_DEFAULT = 24          # ore dopo il check-in per l'auto-rilascio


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


def _cent(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


class EscrowGaranzia:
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
                con.execute("""CREATE TABLE IF NOT EXISTS garanzia (
                    prenotazione_id TEXT PRIMARY KEY,
                    alloggio_id TEXT NOT NULL DEFAULT '',
                    importo_host_cents INTEGER NOT NULL,
                    host_riceve_cents INTEGER NOT NULL DEFAULT 0,
                    ospite_rimborso_cents INTEGER NOT NULL DEFAULT 0,
                    stato TEXT NOT NULL DEFAULT 'in_garanzia',
                    motivo TEXT NOT NULL DEFAULT '',
                    sblocco_auto_ts INTEGER NOT NULL,
                    aperto_ts INTEGER NOT NULL,
                    aggiornato_ts INTEGER NOT NULL)""")
        finally:
            con.close()

    def apri(self, prenotazione_id: Any, importo_host_cents: Any, *,
             alloggio_id: str = "", ora_checkin_ts: Any = None,
             finestra_ore: int = FINESTRA_ORE_DEFAULT) -> bool:
        """Apre la garanzia alla prenotazione (idempotente per prenotazione_id)."""
        if not (isinstance(prenotazione_id, str) and prenotazione_id):
            return False
        imp = _cent(importo_host_cents)
        if imp <= 0:
            return False
        now = self._now()
        base = ora_checkin_ts if isinstance(ora_checkin_ts, int) and not isinstance(
            ora_checkin_ts, bool) else now
        sblocco = base + max(1, int(finestra_ore)) * 3600
        con = self._apri()
        try:
            with con:
                con.execute(
                    "INSERT INTO garanzia (prenotazione_id, alloggio_id, importo_host_cents, "
                    "stato, sblocco_auto_ts, aperto_ts, aggiornato_ts) "
                    "VALUES (?,?,?, 'in_garanzia', ?,?,?) "
                    "ON CONFLICT(prenotazione_id) DO NOTHING",
                    (prenotazione_id, str(alloggio_id or ""), imp, sblocco, now, now))
                # REVIVE (CAS, SOLO da 'annullato'): un pagamento TARDIVO ri-apre una
                # garanzia che lo sweeper aveva annullato con l'hold scaduto. BUG PROVATO:
                # l'INSERT DO NOTHING non poteva resuscitarla -> booking 'pagato' con
                # escrow MORTO (conferma/contesta dell'ospite in 409, auto-rilascio mai,
                # host mai pagato in automatico). Stati decisi (rilasciato/risolto/
                # contestato) NON si toccano: la storia di una garanzia chiusa e' chiusa.
                con.execute(
                    "UPDATE garanzia SET importo_host_cents=?, host_riceve_cents=0, "
                    "ospite_rimborso_cents=0, stato='in_garanzia', motivo='', "
                    "sblocco_auto_ts=?, aggiornato_ts=? "
                    "WHERE prenotazione_id=? AND stato='annullato'",
                    (imp, sblocco, now, prenotazione_id))
            return True
        finally:
            con.close()

    def _muta(self, pren_id: str, attesi: tuple, nuovo: str, *,
              host: int = 0, rimborso: int = 0, motivo: str = "") -> Dict[str, Any]:
        con = self._apri()
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT stato, importo_host_cents FROM garanzia "
                                "WHERE prenotazione_id=?", (pren_id,)).fetchone()
                if r is None:
                    return {"ok": False, "motivo": "non_trovata"}
                if r["stato"] not in attesi:
                    return {"ok": False, "motivo": "stato_non_valido", "stato": r["stato"]}
                con.execute("UPDATE garanzia SET stato=?, host_riceve_cents=?, "
                            "ospite_rimborso_cents=?, motivo=?, aggiornato_ts=? "
                            "WHERE prenotazione_id=?",
                            (nuovo, host, rimborso, motivo or "", self._now(), pren_id))
            return {"ok": True, "stato": nuovo, "host_riceve_cents": host,
                    "ospite_rimborso_cents": rimborso}
        finally:
            con.close()

    def conferma_ospite(self, prenotazione_id: Any) -> Dict[str, Any]:
        """L'ospite e' entrato e conferma 'tutto ok' -> rilascia TUTTO all'host."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        imp = self._importo(prenotazione_id)
        return self._muta(prenotazione_id, ("in_garanzia",), "rilasciato", host=imp)

    def contesta(self, prenotazione_id: Any, motivo: str = "") -> Dict[str, Any]:
        """L'ospite contesta (servizio mancante / non conforme) -> blocca l'auto-rilascio."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        return self._muta(prenotazione_id, ("in_garanzia",), "contestato", motivo=str(motivo))

    def annulla(self, prenotazione_id: Any) -> Dict[str, Any]:
        """Prenotazione cancellata SENZA penale (rimborso pieno): host 0, niente auto-rilascio."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        return self._muta(prenotazione_id, ("in_garanzia", "contestato"), "annullato")

    def chiudi_proporzionale(self, prenotazione_id: Any, host_tiene_cents: Any,
                             motivo: str = "") -> Dict[str, Any]:
        """Cancellazione CON penale: l'host TIENE la sua quota (tutela host), il resto torna
        all'ospite. Conservazione esatta. Dal solo stato 'in_garanzia'. FB2 (11/11): `motivo`
        dice CHI l'ha divisa (la cancellazione scrive `cancellazione:<rif>`), cosi' una
        cancellazione morta a meta' si riconosce e si finisce."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        imp = self._importo(prenotazione_id)
        if imp <= 0:
            return {"ok": False, "motivo": "non_trovata"}
        host = max(0, min(_cent(host_tiene_cents), imp))
        return self._muta(prenotazione_id, ("in_garanzia",), "risolto",
                          host=host, rimborso=imp - host, motivo=str(motivo or ""))

    def risolvi(self, prenotazione_id: Any, *, rimborso_ospite_cents: Any) -> Dict[str, Any]:
        """Risoluzione (admin/giudice): rimborsa N all'ospite, il resto all'host. Conservazione
        esatta. Dal solo stato 'contestato'."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        imp = self._importo(prenotazione_id)
        if imp <= 0:
            return {"ok": False, "motivo": "non_trovata"}
        rimb = min(_cent(rimborso_ospite_cents), imp)
        return self._muta(prenotazione_id, ("contestato",), "risolto",
                          host=imp - rimb, rimborso=rimb)

    def segna_contestazione_banca(self, prenotazione_id: Any, *,
                                  motivo: str) -> Dict[str, Any]:
        """La banca contesta una garanzia GIA' 'contestato' dalla segnalazione dell'ospite:
        `contesta` non riparte da 'contestato', e il motivo restava quello dell'ospite, cosi'
        l'arbitro (che della banca sa solo dal motivo) divideva con la contestazione aperta
        (variant-analysis, 23/11). Qui il motivo diventa quello della banca
        (`chargeback:<contestazione>`, seguito da «|ospite:<testo di prima>»); lo stato resta
        'contestato'. Dal solo 'contestato', e
        MAI sopra un'altra contestazione della banca (`gia_della_banca`): riscritto, il motivo
        avrebbe fatto guardare all'arbitro solo la seconda, e una prima PERSA sarebbe sparita
        (silent-failure-hunter, 23/11). Lo stesso CAS di `_muta`, con il motivo nella guardia."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        con = self._apri()
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                r = con.execute("SELECT stato, motivo FROM garanzia WHERE prenotazione_id=?",
                                (prenotazione_id,)).fetchone()
                if r is None:
                    return {"ok": False, "motivo": "non_trovata"}
                if r["stato"] != "contestato":
                    return {"ok": False, "motivo": "stato_non_valido", "stato": r["stato"]}
                vecchio = str(r["motivo"] or "")
                if vecchio.startswith("chargeback:"):
                    return {"ok": False, "motivo": "gia_della_banca", "stato": "contestato"}
                # il testo dell'ospite RESTA, dopo «|»: con la banca vinta l'arbitro decide
                # proprio quella segnalazione (code-review, 23/11)
                nuovo = str(motivo or "")
                if vecchio:
                    nuovo += "|" + ("" if vecchio.startswith("ospite:") else "ospite:") + vecchio
                con.execute("UPDATE garanzia SET motivo=?, aggiornato_ts=? "
                            "WHERE prenotazione_id=?", (nuovo, self._now(), prenotazione_id))
            return {"ok": True, "stato": "contestato"}
        finally:
            con.close()

    def chiudi_contestazione_persa(self, prenotazione_id: Any, *,
                                   motivo: str = "") -> Dict[str, Any]:
        """La banca ha dato ragione all'ospite (contestazione PERSA): i soldi glieli ha gia'
        ridati LEI, e Stripe li ha tolti a noi. Da questa garanzia non e' dovuto niente a
        nessuno: ZERO all'host e ZERO di rimborso (TLA+ 22/11, invariante «Soldi»: con
        `risolvi` uscivano fino a 190 su 100 incassati). Dal solo stato 'contestato'.
        ⛔ 'risolto' e NON 'annullato': `apri` resuscita gli 'annullato' su un pagamento
        tardivo e li rimette in rilascio all'host; questa storia e' chiusa. `motivo` dice
        perche' (fase83 scrive `chargeback_persa:<contestazione>`)."""
        if not isinstance(prenotazione_id, str):
            return {"ok": False, "motivo": "id_non_valido"}
        return self._muta(prenotazione_id, ("contestato",), "risolto", host=0, rimborso=0,
                          motivo=str(motivo or ""))

    def auto_rilascia(self, *, ora_ts: Any = None, dettagli: bool = False,
                      salta_se: Any = None, aspetta_se: Any = None) -> Any:
        """Rilascia all'host tutte le garanzie 'in_garanzia' con finestra scaduta e nessuna
        contestazione. Ritorna quante ne ha rilasciate; con dettagli=True la LISTA
        [{prenotazione_id, host_riceve_cents}] (per i bonifici automatici Connect).

        `aspetta_se` (voce 351, 26/12): callable(prenotazione_id, sblocco_auto_ts) -> bool. Se
        ritorna True questa garanzia per ORA non si tocca: resta 'in_garanzia' e si riguarda al
        giro dopo. Serve quando non si sa se host e ospite stanno litigando, e per una
        cancellazione dell'ospite rimasta a meta' (chiusa qui, l'host perderebbe la sua parte
        della penale): un giro di ritardo si recupera, un bonifico partito no. Se SOLLEVA il giro si ferma intero e niente si
        muove: il dubbio lo gestisce (e lo scrive) chi passa il controllo.

        `salta_se`: callable(prenotazione_id) -> bool. Se ritorna True (es. prenotazione
        RIMBORSATA/cancellata_host), quell'escrow NON viene versato all'host ma CHIUSO come
        'annullato' (host_riceve=0). E' la PREVENZIONE al momento del rilascio: se il passo
        che chiude l'escrow durante il rimborso e' saltato (crash isolato), qui non si paga
        comunque l'host per una prenotazione gia' rimborsata (mai in perdita). Il predicato
        deve essere FAIL-SAFE verso l'host: in dubbio/errore -> False (si rilascia normalmente),
        cosi' un host legittimo non resta mai NON pagato per colpa di una lettura fallita."""
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT prenotazione_id, importo_host_cents, sblocco_auto_ts FROM garanzia "
                "WHERE stato='in_garanzia' AND sblocco_auto_ts<=?", (ora,)).fetchall()
            # CAS per riga: si rilascia SOLO chi e' ANCORA 'in_garanzia'. La SELECT sopra
            # gira in autocommit (fuori transazione): senza la guardia di stato nell'UPDATE,
            # una contestazione committata tra la lettura e la scrittura veniva SOVRASCRITTA
            # ('contestato' -> 'rilasciato') e il rif finiva nella lista bonifici = host
            # PAGATO con la disputa aperta (violazione provata al collaudo: 3/300).
            vinte = []
            with con:
                for r in righe:
                    rif = r["prenotazione_id"]
                    salta = False
                    if salta_se is not None:
                        try:
                            salta = bool(salta_se(rif))
                        except Exception:
                            salta = False           # fail-safe verso l'host: in dubbio si rilascia
                    if salta:
                        # prenotazione rimborsata: chiudi l'escrow senza pagare l'host (CAS)
                        con.execute(
                            "UPDATE garanzia SET stato='annullato', host_riceve_cents=0, "
                            "aggiornato_ts=? WHERE prenotazione_id=? AND stato='in_garanzia'",
                            (ora, rif))
                        continue
                    if aspetta_se is not None and aspetta_se(rif, int(r["sblocco_auto_ts"])):
                        continue
                    cur = con.execute(
                        "UPDATE garanzia SET stato='rilasciato', host_riceve_cents=?, "
                        "aggiornato_ts=? WHERE prenotazione_id=? AND stato='in_garanzia'",
                        (r["importo_host_cents"], ora, rif))
                    if cur.rowcount:
                        vinte.append(r)
            if dettagli:
                return [{"prenotazione_id": r["prenotazione_id"],
                         "host_riceve_cents": int(r["importo_host_cents"])} for r in vinte]
            return len(vinte)
        finally:
            con.close()

    def _importo(self, pren_id: str) -> int:
        con = self._apri()
        try:
            r = con.execute("SELECT importo_host_cents FROM garanzia WHERE prenotazione_id=?",
                            (pren_id,)).fetchone()
            return int(r["importo_host_cents"]) if r else 0
        finally:
            con.close()

    def contestate(self, *, limit: int = 100) -> List[Dict[str, Any]]:
        """Elenco delle garanzie CONTESTATE (controversie aperte) per il pannello admin:
        l'operatore le vede e decide lo split del rimborso. Read-only."""
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 500 else 100
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT prenotazione_id, alloggio_id, importo_host_cents, motivo, aggiornato_ts "
                "FROM garanzia WHERE stato='contestato' ORDER BY aggiornato_ts DESC LIMIT ?",
                (lim,)).fetchall()
        finally:
            con.close()
        return [{"prenotazione_id": r["prenotazione_id"], "alloggio_id": r["alloggio_id"],
                 "importo_host_cents": int(r["importo_host_cents"]),
                 "motivo": r["motivo"], "ts": int(r["aggiornato_ts"]),
                 "money_unit": "cents_integer"} for r in righe]

    def aperte_per_alloggio(self, alloggio_id: Any) -> int:
        """Quanti escrow di QUESTO alloggio sono ancora aperti (soldi non ancora
        rilasciati ne' rimborsati): stato 'in_garanzia' o 'contestato'.

        Serve a impedire che si CANCELLI un alloggio mentre custodisce ancora i soldi di
        un ospite: sarebbe una riga di garanzia orfana, che punta a un alloggio che non
        esiste piu'. Read-only. 0 anche su input non valido o errore (fail-safe: chi
        chiama decide se bloccare, mai un falso 'tutto libero' che nasconde un errore DB
        -> qui in caso di errore si RILANCIA, cosi' il chiamante non elimina alla cieca)."""
        if not (isinstance(alloggio_id, str) and alloggio_id):
            return 0
        con = self._apri()
        try:
            r = con.execute(
                "SELECT COUNT(*) FROM garanzia WHERE alloggio_id=? "
                "AND stato IN ('in_garanzia','contestato')", (alloggio_id,)).fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    def aperte_scadute(self, *, ora_ts: Any = None, grazia_ore: int = 48,
                       limit: int = 500) -> List[Dict[str, Any]]:
        """Escrow ancora 'in_garanzia' il cui rilascio automatico e' passato da PIU' di
        `grazia_ore`. E' uno STATO IMPOSSIBILE: il giro orario avrebbe gia' dovuto
        rilasciarli e pagare l'host. Se sono ancora qui, quel giro ha fallito (o la riga
        e' orfana). Read-only: serve al Guardiano per accorgersene e gridare. La grazia
        larga (48h) evita falsi allarmi su ritardi normali."""
        now = self._now() if not (isinstance(ora_ts, int) and not isinstance(ora_ts, bool)) \
            else ora_ts
        soglia = now - max(0, int(grazia_ore)) * 3600
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 2000 else 500
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT prenotazione_id, alloggio_id, importo_host_cents, sblocco_auto_ts, "
                "aperto_ts FROM garanzia WHERE stato='in_garanzia' AND sblocco_auto_ts < ? "
                "ORDER BY sblocco_auto_ts ASC LIMIT ?", (soglia, lim)).fetchall()
        finally:
            con.close()
        return [{"prenotazione_id": r["prenotazione_id"], "alloggio_id": r["alloggio_id"],
                 "importo_host_cents": int(r["importo_host_cents"]),
                 "sblocco_auto_ts": int(r["sblocco_auto_ts"]),
                 "ore_di_ritardo": max(0, int((now - r["sblocco_auto_ts"]) / 3600))}
                for r in righe]

    def aperte(self, *, limit: int = 500) -> List[Dict[str, Any]]:
        """TUTTI gli escrow ancora 'in_garanzia' (rilascio passato O FUTURO). Read-only.
        Serve al Guardiano per segnalare IN ANTICIPO un'incoerenza (es. escrow ancora aperto
        su una prenotazione gia' rimborsata) PRIMA che scatti il rilascio: `aperte_scadute`
        vede solo il rilascio gia' passato, questo vede anche quello che scattera' fra giorni."""
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 2000 else 500
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT prenotazione_id, alloggio_id, importo_host_cents, sblocco_auto_ts, "
                "aperto_ts FROM garanzia WHERE stato='in_garanzia' "
                "ORDER BY sblocco_auto_ts ASC LIMIT ?", (lim,)).fetchall()
        finally:
            con.close()
        return [{"prenotazione_id": r["prenotazione_id"], "alloggio_id": r["alloggio_id"],
                 "importo_host_cents": int(r["importo_host_cents"]),
                 "sblocco_auto_ts": int(r["sblocco_auto_ts"])} for r in righe]

    def stato(self, prenotazione_id: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(prenotazione_id, str):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM garanzia WHERE prenotazione_id=?",
                            (prenotazione_id,)).fetchone()
        finally:
            con.close()
        if r is None:
            return None
        return {"prenotazione_id": r["prenotazione_id"], "stato": r["stato"],
                "importo_host_cents": int(r["importo_host_cents"]),
                "host_riceve_cents": int(r["host_riceve_cents"]),
                "ospite_rimborso_cents": int(r["ospite_rimborso_cents"]),
                "aperto_ts": int(r["aperto_ts"]),
                # quando la finestra di contestazione si chiude (ancorata all'ora locale
                # dell'alloggio dal 2026-07-22): utile all'ospite e al Guardiano
                "sblocco_auto_ts": int(r["sblocco_auto_ts"]),
                "motivo": r["motivo"], "money_unit": "cents_integer"}


def crea_escrow_garanzia(percorso: str, *, orologio: Any = None) -> EscrowGaranzia:
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.row_factory = sqlite3.Row
        return EscrowGaranzia(lambda: _ConnCondivisa(con), orologio=orologio)

    def cf() -> sqlite3.Connection:
        c = sqlite3.connect(percorso, timeout=30)
        c.row_factory = sqlite3.Row
        return c
    return EscrowGaranzia(cf, orologio=orologio)
