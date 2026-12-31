"""
CORE_AUTO - Fase 177: FINANCIAL CONTROLLER (Scatto ①: Giornale + Note + Offset).

Il motore contabile di BookinVIP. Principio: il LIBRO GIORNALE e' l'UNICA verita';
note e debiti sono stato derivato, ricostruibile. Nessun movimento senza audit.

  ① LIBRO GIORNALE append-only:
     - immutabilita' FORZATA DAL DATABASE (trigger che abortiscono UPDATE/DELETE:
       nessun bug applicativo puo' alterare una riga);
     - CATENA DI HASH (ogni riga incorpora l'hash della precedente, precedente di
       casa: fase163): chi riscrivesse il file a mano — perfino droppando i trigger —
       rompe la catena e `verifica_catena()` lo urla. Limite onesto: root puo'
       distruggere tutto; contro quello valgono i backup orari + l'ancora esterna
       (hash di testa nel backup), non il codice;
     - IDEMPOTENZA per evento_id (UNIQUE): un replay non scrive due volte;
     - ZERO PII (solo id pseudonimi) -> l'erasure GDPR (fase156) non deve MAI
       toccare il libro contabile: niente conflitto legge-vs-immutabilita'.
  ② NOTE di credito/debito: documenti numerati ND-/NC-<anno>-<progressivo>, vincolate
     a [riferimento transazione, causale, timestamp, emittente]; correzione = STORNO
     (nota contraria), mai modifica.
  ③ OFFSET automatico (gerarchia penali, gradino a): la penale 15% si compensa dai
     payout 'maturato' dell'host (fase131), STESSA valuta, FIFO, anche parziale;
     il residuo apre un DEBITO (gradini b/c negli scatti successivi).

Soldi SEMPRE in centesimi interi. BEGIN IMMEDIATE sulle scritture. Connessione per
chiamata. Orologio iniettabile. Blindato: errore -> esito False/None, mai eccezioni
verso il chiamante del money-path.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("core_auto.financial_controller")

TIPI_GIORNALE = ("nota_debito", "nota_credito", "penale_offset", "penale_incassata",
                 "storno", "debt_on", "debt_off",
                 # movimenti di denaro "ordinari" (log immutabile di TUTTO, non solo penali):
                 "incasso", "payout_host", "payout_manuale", "rimborso",
                 "tassa_incassata", "tassa_stornata",
                 # commissione NETTA trattenuta all'host (comm + costo carta - credito): registrata
                 # al PAGAMENTO cosi' il report DAC7 e' corretto anche se il bonifico e' in hold
                 # (prima il netto DAC7 veniva letto solo dai bonifici COMPLETATI -> host reportabile
                 #  con payout trattenuto -> netto=0 -> commissioni=lordo pieno = misreport al Fisco).
                 "commissione",
                 "sconto_commissione",  # DA3: il credito referral abbassa la commissione trattenuta
                 "storno_sconto",       # voce 461: la parte di quello sconto che torna credito
                 # ── i tre movimenti nati il 2026-08-17, dopo il PRIMO pagamento vero ──
                 # Su una prova da 1,00 EUR incassata e poi rimborsata, il libro dichiarava
                 # cassa **0** e un **ricavo** di 30, mentre il saldo Stripe era **-0,27 EUR**
                 # (un ADDEBITO in arrivo, visto dal fondatore sulla dashboard). La partita
                 # doppia quadrava a zero -- ed e' per questo che nessuno aveva gridato: era
                 # formalmente giusta e sostanzialmente falsa. Mancavano tre fatti:
                 "costo_gateway",       # la fetta che il gestore trattiene: NON torna mai
                 "debito_all_ospite",   # cancellazione: cio' che dovevamo all'host ora e' dell'ospite
                 "storno_commissione",  # rimborso totale: la commissione non e' piu' dovuta
                 # 2026-09-30: la ritenuta sulle locazioni brevi (art. 4 c. 5 DL 50/2017),
                 # operata al bonifico SOLO con l'interruttore acceso (fase83 `_opera_ritenuta`)
                 "ritenuta",
                 # 25/11 (g1, «autorizzato»): un SECONDO pagamento sulla stessa prenotazione, da
                 # rendere tutto all'ospite (fase83 webhook, causale «restituire» o «annullare»)
                 "secondo_pagamento",
                 # (f) 13/12 («autorizzato»): un bonifico all'host stornato su Stripe
                 # (fase83 webhook `transfer.reversed`)
                 "bonifico_tornato",
                 # voce 316 (25/12, «autorizzato»): la penale di chi cancella un «paga in
                 # struttura», presa dalla carta dell'OSPITE (`penale_incassata` e' quella dell'host)
                 "penale_struttura")

# mappatura tipo -> (conto_dare, conto_avere) per i movimenti ordinari: partita doppia
# leggibile a colpo d'occhio nell'audit (cassa piattaforma vs debiti verso host/ospite/comune).
_CONTI_MOVIMENTO = {
    "incasso":         ("cassa_piattaforma", "debiti_vs_host"),      # entra denaro ospite
    "payout_host":     ("debiti_vs_host", "cassa_piattaforma"),      # esce verso l'host (auto)
    # ⛔ UN TRANSFER FALLITO NON MUOVE DENARO (Compito 38 di GML, verificato 2026-10-04).
    # Prima aveva lo STESSO paio di `payout_host`: il libro contava i soldi come USCITI anche
    # quando non si erano mossi, e al ritento riuscito il debito verso l'host si saldava DUE
    # volte (saldi() e aggrega_dac7). Resta la PROVA immutabile del tentativo -- la "scatola
    # nera", che un test e la console di audit pretendono -- ma a SALDO ZERO: paio promemoria
    # su se stesso, nessun conto dei soldi toccato. Il bonifico vero, quando riesce, e'
    # `payout_host`. Guardie: test_movimenti_giornale (viste rosse prima).
    "payout_manuale":  ("promemoria_bonifico_da_fare", "promemoria_bonifico_da_fare"),
    "rimborso":        ("debiti_vs_ospite", "cassa_piattaforma"),    # esce verso l'ospite
    # ── LA TASSA DI SOGGIORNO PASSA ALL'HOST (decisione del fondatore, 2026-08-19) ──────
    # Prima erano ("cassa_piattaforma", "debiti_vs_comune") e ("debiti_vs_comune",
    # "cassa_piattaforma"): DUE difetti in una riga sola, tutt'e due invisibili finche' la
    # tassa vale zero -- e vale zero perche' nessun host l'ha ancora impostata.
    #
    # ⛔ (1) DICHIARAVANO UN DEBITO VERSO IL COMUNE CHE NON E' NOSTRO. In Italia il
    # `DL 34/2020 art. 180` fa del **gestore della struttura** il «responsabile del
    # pagamento» dell'imposta di soggiorno. Ma la responsabilita' segue i soldi: tenendo la
    # tassa in cassa, il debitore diventavamo noi -- verso OGNI Comune del mondo in cui
    # abbiamo un alloggio. Ora la tassa viene versata all'host insieme al resto
    # (`fase83_server._da_versare_host`) e la versa lui al suo Comune: restiamo un tubo.
    #
    # ⛔ (2) CONTAVANO LA CASSA DUE VOLTE. La riga `incasso` scrive il **totale**, tassa
    # compresa; questa la riscriveva in cassa una seconda volta. Su un incasso di 100 con 20
    # di tassa il libro dichiarava **120 in cassa** mentre sul conto ne erano arrivati 100.
    #
    # Ora sono un movimento DENTRO cio' che dobbiamo all'host: lasciano la traccia -- quanto
    # di quell'incasso e' tassa, che e' esattamente cio' che il fondatore chiede di avere
    # registrato -- senza spostare un centesimo che non si e' mosso. Il prospetto fiscale
    # continua a funzionare: legge il TIPO del movimento (`tassa_incassata`) per togliere la
    # tassa dai nostri ricavi, non i conti.
    "tassa_incassata": ("debiti_vs_host", "debiti_vs_host"),   # memoria: e' denaro dell'host
    "tassa_stornata":  ("debiti_vs_host", "debiti_vs_host"),   # memoria: rimborsata con lui
    "commissione":     ("debiti_vs_host", "ricavi_commissioni"),     # cio' che tratteniamo all'host
    "sconto_commissione": ("ricavi_commissioni", "debiti_vs_host"),  # quella parte torna all'host
    "storno_sconto":      ("debiti_vs_host", "ricavi_commissioni"),  # il contrario: torna credito
    # ── 2026-08-17: i tre che mancavano, e senza i quali il libro dice il falso ──
    # `costo_gateway`: la commissione che il gestore TRATTIENE sull'incasso. Prima l'`incasso`
    # scriveva il LORDO in cassa mentre in cassa arrivava il netto: la differenza -- soldi veri
    # -- non stava in nessuna riga. E su un rimborso quella fetta NON torna indietro
    # (documentazione Stripe, `docs.stripe.com/refunds`, e misurato: `fee: 0` sulla riga di
    # rimborso), quindi resta un costo sostenuto per sempre.
    "costo_gateway":      ("costi_gateway", "cassa_piattaforma"),
    # `debito_all_ospite`: alla cancellazione, cio' che dovevamo all'HOST diventa dovuto
    # all'OSPITE. Senza questa riga il rimborso addebitava `debiti_vs_ospite` senza che nessuno
    # l'avesse mai accreditato: restavamo debitori verso l'host per un soggiorno mai avvenuto,
    # e l'ospite risultava debitore verso di noi. Due assurdita' che quadravano a zero.
    "debito_all_ospite":  ("debiti_vs_host", "debiti_vs_ospite"),
    # `storno_commissione`: su un rimborso TOTALE la commissione non e' piu' dovuta. Senza
    # questa riga restava un RICAVO su una prenotazione annullata -- su 200 EUR sarebbero
    # 10,25 EUR di guadagno mai avvenuto, dichiarati al commercialista.
    "storno_commissione": ("ricavi_commissioni", "debiti_vs_ospite"),
    # `ritenuta`: una parte di cio' che dovevamo all'host la dobbiamo ora allo STATO, per lui
    # (sostituto d'imposta). Resta in cassa finche' non si versa con l'F24: il bonifico
    # all'host cala, la cassa no -- e il saldo del gestore lo conferma.
    "ritenuta":           ("debiti_vs_host", "debiti_vs_erario"),
    # `secondo_pagamento` (25/11, g1): l'ospite ha pagato DUE volte la stessa prenotazione e il
    # secondo va reso tutto. A SALDO ZERO, come `payout_manuale`: entra e riesce intero, quindi non
    # e' cassa nostra ne' debito verso l'host; la riga e' la memoria immutabile del SUO pagamento
    # (evento_id `secondo_pagamento:<pi_>`), da cui la lista dei rimborsi dovuti lo ritrova.
    "secondo_pagamento":  ("promemoria_secondo_pagamento", "promemoria_secondo_pagamento"),
    # `bonifico_tornato` (13/12, f): il contrario di `payout_host`. Dopo una contestazione persa
    # il bonifico si storna (decisione del 22/11) e Stripe rimette i soldi nel NOSTRO saldo; senza
    # questa riga il libro diceva «host pagato» e la cassa non li aveva. Il DAC7 non lo legge:
    # se una contestazione persa cambia il reddito dell'host lo dice il commercialista.
    "bonifico_tornato":   ("cassa_piattaforma", "debiti_vs_host"),
    # `penale_struttura` (voce 316): entra dalla carta dell'ospite ed e' dell'host, come un
    # incasso; un tipo suo perche' non e' il soggiorno (DAC7, confronto delle sessioni di Stripe).
    "penale_struttura":   ("cassa_piattaforma", "debiti_vs_host"),
}


def _cent(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def sconto_in_vigore(movimenti: List[Dict[str, Any]]) -> int:
    """Voce 461: quanto credito dell'host vale ancora in SOLDI su una prenotazione, dalle sue righe del
    giornale. E' cio' che si somma alla quota della garanzia per avere il suo bonifico. Dopo un rimborso
    totale (`storna_prenotazione`) e' zero: lo sconto si e' annullato con la commissione."""
    somma = {"sconto_commissione": 0, "storno_sconto": 0}
    for m in movimenti:
        tipo = m.get("tipo")
        if tipo in ("storno_commissione", "debito_all_ospite"):
            return 0
        if tipo in somma:
            somma[tipo] += int(m.get("importo_cents") or 0)
    return max(0, somma["sconto_commissione"] - somma["storno_sconto"])


class FinancialController:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], *,
                 orologio: Optional[Callable[[], int]] = None) -> None:
        self._cf = conn_factory
        self._now = orologio or (lambda: int(time.time()))

    def _apri(self) -> sqlite3.Connection:
        con = self._cf()
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error:
            pass
        return con

    # ── schema ──────────────────────────────────────────────────────────────
    def inizializza_schema(self) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS libro_giornale (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    evento_id TEXT NOT NULL UNIQUE,
                    ts INTEGER NOT NULL,
                    tipo TEXT NOT NULL,
                    riferimento TEXT NOT NULL,
                    soggetto TEXT NOT NULL,
                    conto_dare TEXT NOT NULL,
                    conto_avere TEXT NOT NULL,
                    importo_cents INTEGER NOT NULL CHECK (importo_cents > 0),
                    valuta TEXT NOT NULL,
                    causale TEXT NOT NULL,
                    emittente TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    hash TEXT NOT NULL)""")
                # IMMUTABILITA' nel DB stesso: qualsiasi UPDATE/DELETE abortisce.
                con.execute("""CREATE TRIGGER IF NOT EXISTS lg_no_update
                    BEFORE UPDATE ON libro_giornale
                    BEGIN SELECT RAISE(ABORT, 'libro giornale: UPDATE vietato'); END""")
                con.execute("""CREATE TRIGGER IF NOT EXISTS lg_no_delete
                    BEFORE DELETE ON libro_giornale
                    BEGIN SELECT RAISE(ABORT, 'libro giornale: DELETE vietato'); END""")
                con.execute("CREATE INDEX IF NOT EXISTS ix_lg_rif "
                            "ON libro_giornale(riferimento)")
                con.execute("CREATE INDEX IF NOT EXISTS ix_lg_soggetto "
                            "ON libro_giornale(soggetto)")
                con.execute("""CREATE TABLE IF NOT EXISTS note (
                    nota_id TEXT PRIMARY KEY,
                    tipo TEXT NOT NULL CHECK (tipo IN ('credito','debito')),
                    riferimento TEXT NOT NULL,
                    causale TEXT NOT NULL,
                    ts INTEGER NOT NULL,
                    emittente TEXT NOT NULL,
                    soggetto TEXT NOT NULL,
                    importo_cents INTEGER NOT NULL CHECK (importo_cents > 0),
                    valuta TEXT NOT NULL,
                    stato TEXT NOT NULL DEFAULT 'emessa',
                    storno_di TEXT,
                    giornale_seq INTEGER NOT NULL)""")
                con.execute("CREATE INDEX IF NOT EXISTS ix_note_rif ON note(riferimento)")
                con.execute("""CREATE TABLE IF NOT EXISTS debiti (
                    debito_id TEXT PRIMARY KEY,
                    host_id TEXT NOT NULL,
                    riferimento TEXT NOT NULL,
                    residuo_cents INTEGER NOT NULL CHECK (residuo_cents >= 0),
                    valuta TEXT NOT NULL,
                    stato TEXT NOT NULL,
                    tentativi INTEGER NOT NULL DEFAULT 0,
                    prossimo_ts INTEGER,
                    aggiornato_ts INTEGER NOT NULL)""")
                con.execute("CREATE INDEX IF NOT EXISTS ix_debiti_host "
                            "ON debiti(host_id, stato)")
        finally:
            con.close()

    # ── giornale ────────────────────────────────────────────────────────────
    @staticmethod
    def _canonico(evento_id: str, ts: int, tipo: str, riferimento: str, soggetto: str,
                  dare: str, avere: str, importo: int, valuta: str, causale: str,
                  emittente: str, prev_hash: str) -> str:
        return "|".join([evento_id, str(ts), tipo, riferimento, soggetto, dare, avere,
                         str(importo), valuta, causale, emittente, prev_hash])

    def registra(self, *, evento_id: str, tipo: str, riferimento: str, soggetto: str,
                 conto_dare: str, conto_avere: str, importo_cents: int, valuta: str,
                 causale: str, emittente: str) -> Optional[Dict[str, Any]]:
        """Appende UNA riga al giornale (BEGIN IMMEDIATE: lettura dell'ultimo hash e
        scrittura sono atomiche -> la catena non si biforca nemmeno sotto gara).
        Idempotente su evento_id: un replay ritorna la riga gia' scritta."""
        imp = _cent(importo_cents)
        if not (evento_id and tipo in TIPI_GIORNALE and riferimento and soggetto
                and imp > 0 and isinstance(valuta, str) and len(valuta) == 3):
            return None
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            gia = con.execute("SELECT seq, hash, importo_cents FROM libro_giornale "
                              "WHERE evento_id=?", (evento_id,)).fetchone()
            if gia is not None:
                con.execute("ROLLBACK")
                return {"seq": int(gia["seq"]), "hash": gia["hash"],
                        "importo_cents": int(gia["importo_cents"]), "idempotente": True}
            ultimo = con.execute("SELECT hash FROM libro_giornale "
                                 "ORDER BY seq DESC LIMIT 1").fetchone()
            prev = ultimo["hash"] if ultimo else "GENESI"
            ts = self._now()
            h = hashlib.sha256(self._canonico(
                evento_id, ts, tipo, riferimento, soggetto, conto_dare, conto_avere,
                imp, valuta, causale, emittente, prev).encode("utf-8")).hexdigest()
            cur = con.execute(
                "INSERT INTO libro_giornale (evento_id, ts, tipo, riferimento, soggetto,"
                " conto_dare, conto_avere, importo_cents, valuta, causale, emittente,"
                " prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (evento_id, ts, tipo, riferimento, soggetto, conto_dare, conto_avere,
                 imp, valuta, causale, emittente, prev, h))
            con.execute("COMMIT")
            return {"seq": int(cur.lastrowid), "hash": h, "idempotente": False}
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            logger.error("giornale: registrazione fallita", exc_info=True)
            return None
        finally:
            con.close()

    def movimento(self, *, tipo: str, riferimento: str, soggetto: str,
                  importo_cents: int, valuta: str, causale: str,
                  evento_id: Optional[str] = None, emittente: str = "sistema"
                  ) -> Optional[Dict[str, Any]]:
        """Registra un MOVIMENTO DI DENARO ordinario nel giornale immutabile (incasso,
        bonifico host, rimborso, tassa). E' la scatola nera che NON si perde a un deploy:
        risponde a 'ma il bonifico e' partito?' con una riga hash-incatenata e datata.
        Idempotente su evento_id (default 'tipo:riferimento' -> un retract/retry non
        raddoppia). Best-effort per il chiamante: mai deve rompere il money-path, quindi
        chi lo chiama lo avvolge in try (qui ritorna None su input non valido)."""
        conti = _CONTI_MOVIMENTO.get(tipo)
        if conti is None:
            return None
        ev = evento_id or ("%s:%s" % (tipo, riferimento))
        return self.registra(evento_id=ev, tipo=tipo, riferimento=riferimento,
                             soggetto=soggetto, conto_dare=conti[0], conto_avere=conti[1],
                             importo_cents=importo_cents, valuta=valuta,
                             causale=causale, emittente=emittente)

    def verifica_catena(self) -> Dict[str, Any]:
        """Ricalcola TUTTA la catena: ogni manomissione (anche con i trigger droppati
        e il file riscritto a mano) rompe un anello e viene puntata per seq."""
        con = self._apri()
        try:
            prev = "GENESI"
            righe = 0
            for r in con.execute("SELECT * FROM libro_giornale ORDER BY seq"):
                atteso = hashlib.sha256(self._canonico(
                    r["evento_id"], int(r["ts"]), r["tipo"], r["riferimento"],
                    r["soggetto"], r["conto_dare"], r["conto_avere"],
                    int(r["importo_cents"]), r["valuta"], r["causale"], r["emittente"],
                    r["prev_hash"]).encode("utf-8")).hexdigest()
                if r["prev_hash"] != prev or r["hash"] != atteso:
                    return {"ok": False, "seq_rotta": int(r["seq"])}
                prev = r["hash"]
                righe += 1
            return {"ok": True, "seq_rotta": None, "testa": prev, "righe": righe}
        finally:
            con.close()

    def esiste_evento(self, evento_id: str) -> bool:
        """Lookup O(1) sull'UNIQUE (per la riasserzione dello sweeper: salta il lavoro
        gia' fatto senza rigiocare l'intero processa_penale)."""
        con = self._apri()
        try:
            r = con.execute("SELECT 1 FROM libro_giornale WHERE evento_id=?",
                            (evento_id,)).fetchone()
            return r is not None
        finally:
            con.close()

    @staticmethod
    def _grida_se_storno_mancato(esito: Any, nota_id: str, pid: Any) -> None:
        """VA7 (8/11): compensazione scritta, bonifico non ridotto e storno non scritto: il
        giornale dice che la quota e' stata presa e non e' vero."""
        if esito is None:
            logger.error("COMPENSAZIONE NON STORNATA | NOTA: %s | PAYOUT: %s | codice: "
                         "storno_offset_non_scritto | messaggio: correggere il giornale a mano",
                         nota_id, pid)

    def _storno_partito(self, nota_id: str) -> bool:
        """Lo storno di una nota e' partito se la sua nota di credito ESISTE. La riga di giornale
        non basta: si scrive prima della nota e, se la nota fallisce, la penale resterebbe aperta
        senza che nessuno la riscuota piu'."""
        con = self._apri()
        try:
            return con.execute("SELECT 1 FROM note WHERE storno_di=? AND tipo='credito'",
                               (nota_id,)).fetchone() is not None
        finally:
            con.close()

    # ── LA MACCHINA CHE SI SPEGNE MENTRE PRENDE UNA QUOTA (voce 466, 31/12) ── la quota si scrive
    # nel giornale, poi si toglie dal bonifico, poi si scrive il debito. Le tre cose stanno in
    # archivi diversi: spenta in mezzo, qualcuna manca. Il debito vero si rifa' dal giornale, e il
    # giornale si rimette a posto prima di crederci.
    @staticmethod
    def _com_era(r: Dict[str, Any]) -> str:
        """La coda della causale: quanto valeva il bonifico prima di togliere la quota. Se vale
        ancora cosi', la quota non e' uscita: anche se intanto e' partito o e' stato fermato."""
        from fase101_stripe_connect import _importo_per_registro
        return " (prima: %s)" % _importo_per_registro(r["minori"], r.get("valuta"))

    def _nel_debito(self, q: Dict[str, Any]) -> bool:
        """Il debito si scrive per ultimo: se conta gia' questa quota, chi la scriveva ha finito."""
        nota_id = q["evento_id"].split(":", 2)[1]
        manca = self.nota(nota_id)["importo_cents"] - self._gia_preso(nota_id, q["riferimento"])
        return any(d["debito_id"] == nota_id and d["residuo_cents"] == manca
                   for d in self.debiti_host(q["soggetto"].partition(":")[2]))

    def _quella_uscita(self, r: Dict[str, Any], vive: List[Dict[str, Any]],
                       bonifico: Dict[str, Any]) -> Dict[str, Any]:
        """Due processi possono scrivere una quota ciascuno partendo dalla stessa cifra dello stesso
        bonifico, ma il registro ne toglie una sola (`se_minori`): l'altra e' a meta' se chi la
        scriveva si e' spento. E' uscita quella che il debito conta gia', o quella che spiega
        quanto vale il bonifico adesso."""
        def firma(q: Dict[str, Any]) -> Any:
            return q["evento_id"].split(":", 2)[2], q["causale"].rpartition(" (prima: ")[2]
        return max((q for q in vive if firma(q) == firma(r)), key=lambda q: (
            self._nel_debito(q), q["causale"].endswith(self._com_era(
                {"minori": bonifico["minori"] + q["importo_cents"], "valuta": q["valuta"]}))))

    def ultima_quota_a_posto(self, payout: Any) -> bool:
        """L'ultima quota del giornale e' uscita davvero dal bonifico? Se no si storna. Con lei si
        guardano quelle dei dieci minuti prima: il giro dei 15 minuti e' un secondo processo, puo'
        aver passato questo controllo un attimo prima e avere scritto le sue SOPRA quella a meta'.
        Piu' indietro non serve: ogni strada che ne scrive una nuova passa prima di qui. False =
        non si sa, o la sta scrivendo adesso un altro: chi chiama non muove niente e ci riprova."""
        nota_id = pid = "-"
        try:
            con = self._apri()
            try:
                ultime = con.execute(
                    "SELECT * FROM libro_giornale WHERE tipo='penale_offset' AND ts >= (SELECT ts "
                    "FROM libro_giornale WHERE tipo='penale_offset' ORDER BY seq DESC LIMIT 1) - 600"
                ).fetchall()
            finally:
                con.close()
            # la penale che non puo' compensare riceve un registro vuoto: qui serve quello vero
            payout = getattr(payout, "registro_vero", payout)
            # le righe di prima della voce 466 non dicono quanto valeva il bonifico: non si giudicano
            vive = [dict(r) for r in ultime if payout is not None and " (prima: " in r["causale"]
                    and not self.esiste_evento("storno-" + r["evento_id"])]
            for r in list(vive):
                _, nota_id, pid = r["evento_id"].split(":", 2)
                bonifico = payout.info(pid, solleva=True) or {"minori": 0, "valuta": r["valuta"]}
                if self._nel_debito(r) or (not r["causale"].endswith(self._com_era(bonifico))
                                           and self._quella_uscita(r, vive, bonifico) is r):
                    continue
                if self._now() - r["ts"] < 120:
                    raise RuntimeError("scritta da meno di due minuti")
                if self.registra(evento_id="storno-" + r["evento_id"], tipo="storno",
                                 riferimento=r["riferimento"], soggetto=r["soggetto"],
                                 conto_dare="crediti_vs_host", conto_avere="debiti_vs_host_payout",
                                 importo_cents=r["importo_cents"], valuta=r["valuta"],
                                 causale="storno: la quota non era uscita dal payout %s" % pid,
                                 emittente="sistema") is None:
                    raise RuntimeError("storno non scritto")
                vive.remove(r)
                logger.warning("QUOTA A META' STORNATA | NOTA: %s | PAYOUT: %s | la macchina si era "
                               "fermata prima di toglierla dal bonifico", nota_id, pid)
            return True
        except Exception:
            logger.error("PENALI FERME | codice: compensazione_da_verificare | NOTA: %s | PAYOUT: %s "
                         "| messaggio: non si sa se l'ultima quota e' uscita dal bonifico: non si "
                         "prende e non si restituisce niente, ci si riprova", nota_id, pid,
                         exc_info=True)
            return False

    def _gia_preso(self, nota_id: str, riferimento: str) -> int:
        """Quanto la nota ha gia' preso, dal giornale: dai bonifici e dalla carta (FB4), meno gli
        storni."""
        tot = 0
        for m in self.movimenti(riferimento):
            ev = str(m["evento_id"])
            if ev.startswith(("offset:%s:" % nota_id, "carta:%s:" % nota_id)):
                tot += int(m["importo_cents"])
            elif ev.startswith("storno-offset:%s:" % nota_id):
                tot -= int(m["importo_cents"])
        return max(0, tot)

    def _da_prendere(self, nota_id: str, riferimento: str) -> Optional[int]:
        """Quanto manca a un debito: la nota meno il gia' preso. Mai dalla tabella dei debiti, che
        si scrive per ultima. None = non si legge: non si prende niente."""
        try:
            n = self.nota(nota_id) or {}
            return max(0, int(n["importo_cents"]) - self._gia_preso(nota_id, riferimento))
        except Exception:
            logger.error("DEBITO NON RISCOSSO | NOTA: %s | codice: debito_da_rileggere | "
                         "messaggio: nota o giornale non si leggono, ci si riprova", nota_id,
                         exc_info=True)
            return None

    def movimenti(self, riferimento: str) -> List[Dict[str, Any]]:
        con = self._apri()
        try:
            return [dict(r) for r in con.execute(
                "SELECT * FROM libro_giornale WHERE riferimento=? ORDER BY seq",
                (riferimento,))]
        finally:
            con.close()

    def compensato_su_payout(self, prenotazione_id: str) -> int:
        """Quanto le penali hanno preso dalla riga payout di `prenotazione_id` (compensazioni
        meno storni), dal giornale. Busta A4 di Proton (29/10), punto (a): la riga usata per
        intero il ledger non la ha piu' (`processa_penale` e `riscuoti_debiti` la tolgono), e
        chi la cerca la vede uguale a una riga mai scritta; il giornale invece la ricorda. Le
        righe stanno sotto il riferimento della PENALE, non di questa prenotazione: si
        riconoscono dall'evento_id ('offset:<nota>:<pid>' e 'storno-offset:<nota>:<pid>')."""
        con = self._apri()
        try:
            tot = 0
            for r in con.execute(
                    "SELECT tipo, evento_id, importo_cents FROM libro_giornale "
                    "WHERE (tipo='penale_offset' AND evento_id LIKE 'offset:%') "
                    "OR (tipo='storno' AND evento_id LIKE 'storno-offset:%')"):
                if str(r["evento_id"]).split(":", 2)[-1] == str(prenotazione_id):
                    tot += int(r["importo_cents"]) * (1 if r["tipo"] == "penale_offset" else -1)
            return max(0, tot)
        finally:
            con.close()

    # ══════════════════════════════════════════════════════════════════════════════════
    #  IL LIBRO DEVE DIRE IL VERO, NON SOLO QUADRARE — 2026-08-17
    # ══════════════════════════════════════════════════════════════════════════════════
    # Il primo pagamento vero (1,00 EUR, incassato e rimborsato 16 minuti dopo) ha lasciato
    # nel libro tre righe che quadravano a zero e dicevano tre cose false: cassa **0** mentre
    # il saldo Stripe era **-0,27 EUR**, un **ricavo** di 30 su una prenotazione annullata, e
    # un **debito verso l'host** di 70 per un soggiorno mai avvenuto. Nessuno se n'era accorto
    # perche' qui dentro non esisteva niente che guardasse i SALDI: `verifica_catena` dimostra
    # che il libro non e' stato MANOMESSO, non che dica il VERO. Sono due cose diverse.
    def saldi(self) -> Dict[str, int]:
        """I saldi per conto, dare positivo. La somma di TUTTI deve fare 0 (partita doppia).

        ⛔ Quadrare a zero NON vuol dire essere giusti: le tre righe sbagliate del 2026-08-17
        quadravano perfettamente. Serve a chi confronta il libro col mondo vero (il saldo del
        gestore, l'estratto conto), che e' l'unico giudizio che conta.
        """
        saldi: Dict[str, int] = {}
        for m in self.stream_giornale():
            importo = int(m.get("importo_cents") or 0)
            for conto, segno in ((m.get("conto_dare"), 1), (m.get("conto_avere"), -1)):
                if conto:
                    saldi[conto] = saldi.get(conto, 0) + segno * importo
        return saldi

    def costo_gateway(self, *, riferimento: str, soggetto: str, fee_cents: int,
                      valuta: str = "EUR", emittente: str = "sistema"
                      ) -> Optional[Dict[str, Any]]:
        """La fetta che il gestore TRATTIENE sull'incasso: un costo vero, che non torna mai.

        ⛔ `fee_cents` deve venire dal GESTORE (`balance_transaction.fee`), mai dalla nostra
        tariffa: sono due voci contabili diverse -- costo sostenuto contro ricavo. Se non si
        sa, **non si scrive niente**: una stima messa dove il commercialista legge un costo e'
        peggio di una casella vuota. Ritorna `None` anche in quel caso, e chi chiama lo dice.
        Idempotente sull'`evento_id`: il retry del webhook non la raddoppia.
        """
        if not (isinstance(fee_cents, int) and not isinstance(fee_cents, bool)
                and fee_cents > 0 and isinstance(riferimento, str) and riferimento):
            return None
        return self.movimento(tipo="costo_gateway", riferimento=riferimento,
                              soggetto=soggetto, importo_cents=fee_cents, valuta=valuta,
                              causale="commissione trattenuta dal gestore (non recuperabile)",
                              evento_id="costo_gateway:" + riferimento, emittente=emittente)

    def storna_prenotazione(self, *, riferimento: str, rimborso_cents: Optional[int] = None,
                            emittente: str = "sistema") -> Dict[str, Any]:
        """CANCELLAZIONE: cio' che dovevamo all'host passa all'ospite, e la commissione si
        storna. Da chiamare PRIMA della riga di `rimborso`.

        ⛔ GLI IMPORTI NON LI PASSA CHI CHIAMA: si LEGGONO dal giornale. E' lo stesso freno del
        pulsante dei rimborsi (*«una cifra che sceglie chi chiama la rotta e' una cifra scritta
        a mano su soldi veri»*): qui nessun parametro puo' far uscire un numero diverso da
        quello che il libro ha registrato davvero.

        Idempotente: gli `evento_id` sono fissi per riferimento, quindi un retry del webhook o
        un doppio clic non raddoppiano niente.
        Ritorna `{'debito_all_ospite', 'storno_commissione', 'gia_fatto'}` in cents.
        """
        fatto = {"debito_all_ospite": 0, "storno_commissione": 0, "gia_fatto": False,
                 "parziale": False}
        if not (isinstance(riferimento, str) and riferimento):
            return fatto
        incassato = commissione = 0
        soggetto_host = "host:?"
        valuta = "EUR"
        for m in self.movimenti(riferimento):
            tipo, importo = m.get("tipo"), int(m.get("importo_cents") or 0)
            if tipo == "incasso":
                incassato += importo
                soggetto_host = m.get("soggetto") or soggetto_host
                valuta = m.get("valuta") or valuta
            elif tipo in ("commissione", "storno_sconto"):
                commissione += importo
            elif tipo == "sconto_commissione":
                commissione -= importo
        # PY1 (8/11): gia' fatto solo se ci sono TUTTE le righe dovute: se il processo moriva
        # fra le due, la prima faceva da cancello e lo storno della commissione non nasceva piu'
        if (self.esiste_evento("debito_all_ospite:" + riferimento)
                and (not commissione or self.esiste_evento("storno_commissione:" + riferimento))):
            fatto["gia_fatto"] = True
            return fatto
        if incassato <= 0:
            return fatto                      # niente e' mai entrato: non c'e' nulla da girare
        # ⛔ LIMITE DICHIARATO (D18 punto 3): si storna solo il rimborso TOTALE.
        # Su un rimborso PARZIALE l'host trattiene una penale, quindi una parte della
        # commissione e' davvero guadagnata e stornarla tutta sarebbe un secondo errore al
        # posto del primo. Qui si preferisce **non fare** e dirlo, invece di fare la cosa
        # sbagliata in silenzio: il caso parziale resta aperto e va affrontato a parte.
        if (isinstance(rimborso_cents, int) and not isinstance(rimborso_cents, bool)
                and 0 < rimborso_cents < incassato):
            fatto["parziale"] = True
            # r2-bis: le cifre nella loro valuta (stesso attrezzo delle righe dei bonifici, r2)
            from fase101_stripe_connect import _importo_per_registro
            logger.info("storno prenotazione %s NON eseguito: rimborso parziale (%s di %s). "
                        "La quota trattenuta dall'host resta guadagnata: il caso parziale non "
                        "e' ancora coperto.", riferimento,
                        _importo_per_registro(rimborso_cents, valuta),
                        _importo_per_registro(incassato, valuta))
            return fatto
        # Il debito residuo verso l'host e' cio' che e' entrato meno cio' che gli abbiamo
        # gia' trattenuto. Non puo' essere negativo: se la commissione superasse l'incasso
        # (non deve mai) si gira zero invece di inventare un credito.
        residuo = max(0, incassato - commissione)
        if residuo:
            self.movimento(tipo="debito_all_ospite", riferimento=riferimento,
                           soggetto=soggetto_host, importo_cents=residuo, valuta=valuta,
                           causale="cancellazione: il dovuto all'host passa all'ospite",
                           evento_id="debito_all_ospite:" + riferimento, emittente=emittente)
            fatto["debito_all_ospite"] = residuo
        if commissione:
            self.movimento(tipo="storno_commissione", riferimento=riferimento,
                           soggetto=soggetto_host, importo_cents=commissione, valuta=valuta,
                           causale="rimborso: la commissione non e' piu' dovuta",
                           evento_id="storno_commissione:" + riferimento, emittente=emittente)
            fatto["storno_commissione"] = commissione
        return fatto

    def aggrega_dac7(self, anno: int) -> Dict[str, Dict[str, Any]]:
        """Aggrega il giornale per host per l'ANNO fiscale (DAC7). Raggruppa i movimenti
        per riferimento = ricostruisce l'economia di OGNI prenotazione (lordo alloggio,
        tassa, netto all'host, rimborsi), la attribuisce all'anno/trimestre dell'INCASSO,
        e somma per host. Fonte: il giornale immutabile (verita' contabile). Ritorna
        {host_id: {n, lordo, netto, commissioni, tasse, rimborsi, trim{1..4}, trim_n{1..4}}}."""
        try:
            anno = int(anno)
        except Exception:
            return {}
        per_rif: Dict[str, Dict[str, Any]] = {}
        for r in self.stream_giornale():
            # voce 323 (25/12): l'anticipo del «paga in struttura» e' il NOSTRO guadagno, non il
            # corrispettivo dell'host, che quello lo prende di persona. Senza questa riga di
            # incasso la prenotazione non ha una data, e qui sotto non si conta (voce 324: cosa
            # chiede la norma per i soldi presi di persona lo dice il professionista).
            if str(r["evento_id"]).startswith("anticipo_struttura:"):
                continue
            rif = r["riferimento"]
            tipo = r["tipo"]
            imp = int(r["importo_cents"] or 0)
            sog = r["soggetto"] or ""
            d = per_rif.setdefault(rif, {"host": "", "ts": None, "incasso": 0,
                                         "tassa": 0, "netto": 0, "rimborso": 0,
                                         "commissione": 0, "ha_comm": False})
            if tipo == "incasso":
                d["incasso"] += imp
                d["ts"] = r["ts"]
                if sog.startswith("host:"):
                    d["host"] = sog[5:]
            elif tipo == "tassa_incassata":
                d["tassa"] += imp
            elif tipo in ("payout_host", "ritenuta"):
                # ⛔ NON `payout_manuale`: un transfer fallito e' solo un TENTATIVO, non reddito
                # dell'host (Compito 38, 2026-10-04). La ritenuta SI': e' reddito dell'host
                # versato allo Stato per lui, non una nostra commissione -> conta nel suo netto.
                d["netto"] += imp
                if sog.startswith("host:") and not d["host"]:
                    d["host"] = sog[5:]
            elif tipo == "bonifico_tornato":
                # (f3) 13/12: un bonifico che Stripe ha ripreso non e' reddito dell'host
                d["netto"] -= imp
            elif tipo == "commissione":
                d["commissione"] += imp
                d["ha_comm"] = True
                if sog.startswith("host:") and not d["host"]:
                    d["host"] = sog[5:]
            elif tipo == "sconto_commissione":
                d["commissione"] -= imp
            elif tipo == "storno_sconto":      # voce 461: quello sconto e' tornato credito
                d["commissione"] += imp
            elif tipo == "rimborso":
                d["rimborso"] += imp
        agg: Dict[str, Dict[str, Any]] = {}
        for rif, d in per_rif.items():
            if not d["host"] or d["ts"] is None:
                continue
            try:
                dt = _data_fiscale(int(d["ts"]))
            except Exception:
                continue
            if dt.year != anno:
                continue
            q = (dt.month - 1) // 3 + 1
            lordo = max(0, int(d["incasso"]) - int(d["tassa"]))     # corrispettivo alloggio
            # NETTO all'host: se la commissione e' stata registrata al pagamento (fix 2026-07-19)
            # la usiamo -> il report e' CORRETTO anche col bonifico in HOLD (netto = lordo-comm).
            # Storico pre-fix (senza riga 'commissione'): retrocompat dal bonifico completato.
            if d.get("ha_comm"):
                commiss = min(int(d["commissione"]), lordo)
                netto = lordo - commiss
            else:
                netto = max(0, int(d["netto"]))
                commiss = max(0, lordo - netto)
            h = agg.setdefault(d["host"], {
                "n": 0, "lordo": 0, "netto": 0, "commissioni": 0, "tasse": 0,
                "rimborsi": 0, "trim": {1: 0, 2: 0, 3: 0, 4: 0},
                "trim_n": {1: 0, 2: 0, 3: 0, 4: 0}})
            h["n"] += 1
            h["lordo"] += lordo
            h["netto"] += netto
            h["commissioni"] += commiss
            h["tasse"] += int(d["tassa"])
            h["rimborsi"] += int(d["rimborso"])
            h["trim"][q] += lordo
            h["trim_n"][q] += 1
        return agg

    def ritenute_anno(self, anno: int) -> Dict[str, Any]:
        """Le ritenute operate nell'ANNO, per chi le versa e le certifica: il totale di ogni
        MESE (l'F24 si paga entro il 16 del mese dopo) e, per host, base e ritenuta (la
        Certificazione Unica). La base e' quella scritta nella causale al momento del
        bonifico (`base=<centesimi>`): si legge, non si ricalcola, perche' un rimborso
        arrivato dopo non cambia cio' che e' stato trattenuto allora.
        Ritorna {mesi: {'AAAA-MM': {valuta: cents}}, host: {host_id: {n, base, ritenuta}},
        righe: [{ts, riferimento, host_id, base, ritenuta, valuta}]}."""
        import re as _re
        out: Dict[str, Any] = {"mesi": {}, "host": {}, "righe": []}
        try:
            anno = int(anno)
        except Exception:
            return out
        for r in self.stream_giornale():
            if r["tipo"] != "ritenuta":
                continue
            dt = _data_fiscale(int(r["ts"]))
            if dt.year != anno:
                continue
            imp = int(r["importo_cents"])
            m = _re.search(r"\bbase=(\d+)", r["causale"] or "")
            base = int(m.group(1)) if m else 0
            sog = r["soggetto"] or ""
            hid = sog[5:] if sog.startswith("host:") else sog
            mese = dt.strftime("%Y-%m")
            per_valuta = out["mesi"].setdefault(mese, {})
            per_valuta[r["valuta"]] = per_valuta.get(r["valuta"], 0) + imp
            h = out["host"].setdefault(hid, {"n": 0, "base": 0, "ritenuta": 0})
            h["n"] += 1
            h["base"] += base
            h["ritenuta"] += imp
            out["righe"].append({"ts": int(r["ts"]), "riferimento": r["riferimento"],
                                 "host_id": hid, "base": base, "ritenuta": imp,
                                 "valuta": r["valuta"]})
        return out

    def conta_movimenti(self) -> int:
        con = self._apri()
        try:
            r = con.execute("SELECT COUNT(*) FROM libro_giornale").fetchone()
            return int(r[0]) if r else 0
        finally:
            con.close()

    def stream_giornale(self):
        """GENERATORE LAZY: legge il giornale RIGA PER RIGA dal cursore SQLite e la
        restituisce (yield) una alla volta -> ZERO caricamento in RAM, anche con milioni
        di movimenti (il cursore SQLite e' pigro per natura). Per l'estratto fiscale in
        streaming (Incremento 4.1). La connessione si chiude a fine iterazione."""
        con = self._apri()
        try:
            cur = con.execute(
                "SELECT seq, evento_id, ts, tipo, riferimento, soggetto, conto_dare, "
                "conto_avere, importo_cents, valuta, causale, emittente, prev_hash, hash "
                "FROM libro_giornale ORDER BY seq")
            for r in cur:
                yield dict(r)
        finally:
            con.close()

    def esporta_tutti(self, *, limit: int = 200000, offset: int = 0
                      ) -> List[Dict[str, Any]]:
        """TUTTO il giornale in ordine cronologico (seq) per l'estratto contabile
        certificato (Centro Fiscale). Read-only. `limit` alto ma bounded (un estratto
        enorme si pagina); di default copre l'intera storia realistica."""
        lim = limit if (isinstance(limit, int) and not isinstance(limit, bool)
                        and 0 < limit <= 500000) else 200000
        off = offset if (isinstance(offset, int) and not isinstance(offset, bool)
                         and offset >= 0) else 0
        con = self._apri()
        try:
            return [dict(r) for r in con.execute(
                "SELECT seq, evento_id, ts, tipo, riferimento, soggetto, conto_dare, "
                "conto_avere, importo_cents, valuta, causale, emittente, hash "
                "FROM libro_giornale ORDER BY seq LIMIT ? OFFSET ?", (lim, off))]
        finally:
            con.close()

    # ── note di credito/debito ──────────────────────────────────────────────
    def _prossimo_nota_id(self, con: sqlite3.Connection, tipo: str, anno: int) -> str:
        pref = ("ND" if tipo == "debito" else "NC") + "-%d-" % anno
        r = con.execute("SELECT nota_id FROM note WHERE nota_id LIKE ? "
                        "ORDER BY nota_id DESC LIMIT 1", (pref + "%",)).fetchone()
        n = int(r["nota_id"].rsplit("-", 1)[1]) + 1 if r else 1
        return pref + "%06d" % n

    def emetti_nota(self, *, tipo: str, riferimento: str, soggetto: str,
                    importo_cents: int, valuta: str, causale: str, emittente: str,
                    evento_id: Optional[str] = None,
                    storno_di: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Emette una nota di credito/debito: il documento nasce INSIEME alla sua riga
        di giornale (prima il giornale: se quello fallisce, la nota NON esiste).
        `evento_id` esplicito = idempotenza di flusso (es. 'penale:<rif>': il doppio
        click non emette due note). Correzione = storno (nota contraria), mai modifica."""
        imp = _cent(importo_cents)
        if tipo not in ("credito", "debito") or imp <= 0 or not (riferimento and soggetto
                                                                 and causale and emittente):
            return None
        anno = time.gmtime(self._now()).tm_year
        ev = evento_id or ("nota:%s:%s:%d" % (tipo, riferimento, self._now()))
        # prima il GIORNALE (verita'); ritorna anche in replay (idempotente)
        dare, avere = (("crediti_vs_host", "ricavi_penali") if tipo == "debito"
                       else ("costi_rimborsi", "debiti_vs_soggetto"))
        mv = self.registra(evento_id=ev, tipo="nota_" + tipo, riferimento=riferimento,
                           soggetto=soggetto, conto_dare=dare, conto_avere=avere,
                           importo_cents=imp, valuta=valuta,
                           causale=causale, emittente=emittente)
        if mv is None:
            return None
        con = self._apri()
        try:
            if mv.get("idempotente"):
                r = con.execute("SELECT * FROM note WHERE giornale_seq=?",
                                (mv["seq"],)).fetchone()
                if r is not None:
                    return dict(r)
                # riga di giornale senza nota (crash a meta'): la nota si RIASSERISCE
            con.execute("BEGIN IMMEDIATE")
            # DB6 (8/11): il doppio clic intrecciato ha visto la riga «idempotente» prima che il
            # primo clic scrivesse la sua nota. Dentro la transazione si guarda di nuovo.
            r = con.execute("SELECT * FROM note WHERE giornale_seq=?", (mv["seq"],)).fetchone()
            if r is not None:
                con.execute("ROLLBACK")
                return dict(r)
            nota_id = self._prossimo_nota_id(con, tipo, anno)
            con.execute("INSERT INTO note (nota_id, tipo, riferimento, causale, ts,"
                        " emittente, soggetto, importo_cents, valuta, stato, storno_di,"
                        " giornale_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (nota_id, tipo, riferimento, causale, self._now(), emittente,
                         soggetto, imp, valuta, "emessa", storno_di, mv["seq"]))
            con.execute("COMMIT")
            return {"nota_id": nota_id, "tipo": tipo, "riferimento": riferimento,
                    "importo_cents": imp, "valuta": valuta, "stato": "emessa",
                    "giornale_seq": mv["seq"]}
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            logger.error("nota: emissione fallita (giornale gia' scritto: seq=%s)",
                         mv.get("seq"), exc_info=True)
            return None
        finally:
            con.close()

    def storna_nota(self, nota_id: str, *, emittente: str,
                    causale: str) -> Optional[Dict[str, Any]]:
        """Annulla una nota con la CONTRARIA (credito<->debito). La nota originale resta
        (append-only); il suo stato diventa 'stornata'."""
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM note WHERE nota_id=?", (nota_id,)).fetchone()
        finally:
            con.close()
        if r is None or r["stato"] == "stornata":
            return None
        contraria = self.emetti_nota(
            tipo=("credito" if r["tipo"] == "debito" else "debito"),
            riferimento=r["riferimento"], soggetto=r["soggetto"],
            importo_cents=int(r["importo_cents"]), valuta=r["valuta"],
            causale="storno di %s: %s" % (nota_id, causale), emittente=emittente,
            evento_id="storno:%s" % nota_id, storno_di=nota_id)
        if contraria is None:
            return None
        con = self._apri()
        try:
            with con:
                con.execute("UPDATE note SET stato='stornata' WHERE nota_id=?", (nota_id,))
            return contraria
        finally:
            con.close()

    # NB: `nota()` sta piu' in basso, insieme agli altri strumenti di sola lettura
    # dell'Audit Console. Qui ce n'era una SECONDA definizione, piu' vecchia e senza
    # validazione dell'id: codice MORTO (Python tiene l'ultima definizione) rimosso il
    # 2026-07-29 — sembrava attivo a chi leggeva il file, ma non e' mai stato eseguito.

    # ── debiti ──────────────────────────────────────────────────────────────
    def _debito_scrivi(self, debito_id: str, host_id: str, riferimento: str,
                       residuo: int, valuta: str, stato: str) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("INSERT INTO debiti (debito_id, host_id, riferimento,"
                            " residuo_cents, valuta, stato, aggiornato_ts)"
                            " VALUES (?,?,?,?,?,?,?)"
                            " ON CONFLICT(debito_id) DO UPDATE SET residuo_cents=?,"
                            " stato=?, aggiornato_ts=?"
                            # DB1 (8/11): un debito stornato non torna mai aperto o saldato
                            " WHERE debiti.stato <> 'stornato'",
                            (debito_id, host_id, riferimento, residuo, valuta, stato,
                             self._now(), residuo, stato, self._now()))
        finally:
            con.close()

    def debiti_host(self, host_id: str, *, stato: Optional[str] = None
                    ) -> List[Dict[str, Any]]:
        con = self._apri()
        try:
            if stato:
                cur = con.execute("SELECT * FROM debiti WHERE host_id=? AND stato=?"
                                  " ORDER BY aggiornato_ts", (host_id, stato))
            else:
                cur = con.execute("SELECT * FROM debiti WHERE host_id=?"
                                  " ORDER BY aggiornato_ts", (host_id,))
            return [dict(r) for r in cur]
        finally:
            con.close()

    # ── MOTORE PENALI, Scatto ①: ND + OFFSET sui payout esistenti ───────────
    def processa_penale(self, *, riferimento: str, host_id: str, penale_cents: int,
                        valuta: str, payout: Any, emittente: str = "sistema",
                        salta_se: Any = None) -> Optional[Dict[str, Any]]:
        """Gerarchia penali, gradino (a). IDEMPOTENTE per riferimento:
          1) emette la ND 15% ('penale:<rif>': il giornale e' il vincolo atomico —
             senza questa riga la cancellazione NON riceve conferma);
          2) OFFSET: compensa dai payout 'maturato' dell'host (fase131), STESSA
             valuta, FIFO, mai il payout della prenotazione stessa; consumo pieno ->
             riga rimossa dal ledger (il giornale ne conserva la verita'), parziale ->
             importo riallineato;
          3) residuo -> debito 'aperto' (gradini b/c: scatti successivi).
        `salta_se` (voce 372, 27/12): callable(riga payout) -> bool, vero se la riga non sono soldi
        dell'host (prenotazione rimborsata): li' non si compensa. Lo passa fase83.
        Ritorna {nota_id, penale_cents, offset_cents, residuo_cents} o None se il
        giornale non e' scrivibile (il chiamante decide il 503 onesto)."""
        imp = _cent(penale_cents)
        if imp <= 0 or not (riferimento and host_id):
            return None
        if not self.ultima_quota_a_posto(payout):
            return None
        nota = self.emetti_nota(tipo="debito", riferimento=riferimento,
                                soggetto="host:" + host_id, importo_cents=imp,
                                valuta=valuta,
                                causale="penale 15% cancellazione host",
                                emittente=emittente, evento_id="penale:" + riferimento)
        if nota is None:
            return None
        # DB1 (8/11): con lo storno della nota GIA' INIZIATO (la sua nota di credito e' il primo
        # passo di `storna_penale`) la penale non si compensa piu' su nessun payout.
        if self._storno_partito(nota["nota_id"]):
            logger.warning("PENALE GIA' IN STORNO | NOTA: %s | nessuna compensazione",
                           nota["nota_id"])
            return {"nota_id": nota["nota_id"], "penale_cents": imp, "offset_cents": 0,
                    "residuo_cents": 0, "stornata": True}
        # RESIDUO DALLA VERITA' DEL GIORNALE (principio del modulo): in replay le righe
        # payout gia' consumate NON esistono piu' -> ricalcolare da quelle direbbe il
        # falso. Si somma quanto gia' compensato (offset - storni) e si riparte da li'.
        residuo = max(0, imp - self._gia_preso(nota["nota_id"], riferimento))
        righe = []
        if residuo > 0:
            try:
                righe = payout.elenca(host_id, stato="maturato", valuta=valuta) or []
            except Exception:
                logger.warning("offset: lettura payout fallita (ISOLATA)", exc_info=True)
        for r in righe:
            if residuo <= 0:
                break
            pid = r.get("prenotazione_id")
            disp = _cent(r.get("minori"))
            if not pid or pid == riferimento or disp <= 0:
                continue
            if salta_se and salta_se(r):
                continue
            if self._storno_partito(nota["nota_id"]):
                break                        # DB1 (8/11): storno entrato a meta' del giro
            quota = min(disp, residuo)
            mv = self.registra(evento_id="offset:%s:%s" % (nota["nota_id"], pid),
                               tipo="penale_offset", riferimento=riferimento,
                               soggetto="host:" + host_id,
                               conto_dare="debiti_vs_host_payout",
                               conto_avere="crediti_vs_host",
                               importo_cents=quota, valuta=valuta,
                               causale="compensazione penale su payout %s%s"
                                       % (pid, self._com_era(r)),
                               emittente=emittente)
            if mv is None:
                continue                     # giornale prima: senza riga, non si tocca
            if mv.get("idempotente"):
                continue                     # gia' contato nello storico dal giornale
            try:
                # voce 139: solo se e' ANCORA 'maturato' (nel mezzo una contestazione puo'
                # averlo fermato): se no `ok` e' False e segue lo storno
                # voce 466: e solo se vale ancora quanto letto (l'altro processo puo' averne preso)
                ok = (payout.imposta_importo(pid, disp - quota, solo_se_stato="maturato",
                                             se_minori=disp)
                      if disp - quota > 0
                      else payout.rimuovi(pid, solo_se_stato="maturato", se_minori=disp))
            except Exception:
                logger.warning("offset penale: ledger payout in errore (ISOLATO, "
                               "segue storno)", exc_info=True)
                ok = False
            if not ok:
                # ledger non allineato: STORNO immediato della riga di offset
                self._grida_se_storno_mancato(
                    self.registra(evento_id="storno-offset:%s:%s" % (nota["nota_id"], pid),
                                  tipo="storno", riferimento=riferimento,
                                  soggetto="host:" + host_id,
                                  conto_dare="crediti_vs_host",
                                  conto_avere="debiti_vs_host_payout",
                                  importo_cents=quota, valuta=valuta,
                                  causale="storno offset: ledger payout non aggiornabile",
                                  emittente="sistema"), nota["nota_id"], pid)
                continue
            residuo -= quota
        offset_tot = imp - residuo           # storico (dal giornale) + nuovi consumi
        stato_nota = "saldata" if residuo == 0 else "emessa"
        con = self._apri()
        try:
            with con:
                con.execute("UPDATE note SET stato=? WHERE nota_id=? AND stato <> 'stornata'",
                            (stato_nota, nota["nota_id"]))
        finally:
            con.close()
        if residuo > 0:
            self._debito_scrivi(nota["nota_id"], host_id, riferimento, residuo,
                                valuta, "aperto")
        else:
            self._debito_scrivi(nota["nota_id"], host_id, riferimento, 0,
                                valuta, "saldato")
        return {"nota_id": nota["nota_id"], "penale_cents": imp,
                "offset_cents": offset_tot, "residuo_cents": residuo}

    def nota(self, nota_id: Any) -> Optional[Dict[str, Any]]:
        """AUDIT CONSOLE: una nota per id (ND-/NC-anno-progressivo). Read-only."""
        if not (isinstance(nota_id, str) and nota_id):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT * FROM note WHERE nota_id=?",
                            (nota_id.strip().upper(),)).fetchone()
            return dict(r) if r is not None else None
        except Exception:
            logger.warning("nota lookup fallito (ISOLATO)", exc_info=True)
            return None
        finally:
            con.close()

    def note_per_riferimento(self, riferimento: Any) -> List[Dict[str, Any]]:
        """AUDIT CONSOLE: tutte le note (ND/NC) di una prenotazione. Read-only (ix_note_rif)."""
        if not (isinstance(riferimento, str) and riferimento):
            return []
        con = self._apri()
        try:
            cur = con.execute("SELECT * FROM note WHERE riferimento=? ORDER BY ts",
                              (riferimento,))
            return [dict(r) for r in cur]
        except Exception:
            logger.warning("note_per_riferimento fallito (ISOLATO)", exc_info=True)
            return []
        finally:
            con.close()

    def somme_periodo(self, da_ts: int, *, a_ts: Optional[int] = None
                      ) -> Dict[str, Dict[str, int]]:
        """RICONCILIAZIONE (fase182): somme del giornale per tipo e valuta nel periodo.
        Read-only. {tipo: {valuta: cents}}. (f4) 13/12: il bonifico pagato DALLA BANCA (fase83
        `_bonifico_a_mano`, causale «bonifico A MANO ...») e' un `payout_host` che su Stripe non
        c'e': esce come 'payout_host_a_mano', fuori dal confronto coi bonifici Stripe."""
        try:
            da = int(da_ts)
            fino = int(a_ts) if a_ts is not None else None
        except (TypeError, ValueError):
            return {}
        con = self._apri()
        try:
            sql = ("SELECT CASE WHEN tipo = 'payout_host' AND substr(causale, 1, 15) = "
                   "'bonifico A MANO' THEN 'payout_host_a_mano' ELSE tipo END AS t, valuta, "
                   "SUM(importo_cents) FROM libro_giornale WHERE ts >= ?")
            par: List[Any] = [da]
            if fino is not None:
                sql += " AND ts <= ?"
                par.append(fino)
            sql += " GROUP BY t, valuta"
            out: Dict[str, Dict[str, int]] = {}
            for tipo, val, tot in con.execute(sql, par):
                out.setdefault(str(tipo), {})[str(val)] = int(tot or 0)
            return out
        except Exception:
            logger.warning("somme_periodo fallita (ISOLATA)", exc_info=True)
            return {}
        finally:
            con.close()

    def incassi_periodo(self, da_ts: int, *, a_ts: Optional[int] = None
                        ) -> Dict[str, Dict[str, Any]]:
        """RICONCILIAZIONE: gli 'incasso' del periodo per riferimento (match con le
        sessioni Stripe pagate). Read-only. {riferimento: {'cents': n, 'valuta': v}}."""
        try:
            da = int(da_ts)
            fino = int(a_ts) if a_ts is not None else None
        except (TypeError, ValueError):
            return {}
        con = self._apri()
        try:
            sql = ("SELECT riferimento, valuta, SUM(importo_cents) FROM libro_giornale "
                   "WHERE tipo='incasso' AND ts >= ?")
            par: List[Any] = [da]
            if fino is not None:
                sql += " AND ts <= ?"
                par.append(fino)
            sql += " GROUP BY riferimento, valuta"
            out: Dict[str, Dict[str, Any]] = {}
            for rif, val, tot in con.execute(sql, par):
                out[str(rif)] = {"cents": int(tot or 0), "valuta": str(val)}
            return out
        except Exception:
            logger.warning("incassi_periodo fallita (ISOLATA)", exc_info=True)
            return {}
        finally:
            con.close()

    def debiti_aperti(self, *, limit: int = 500) -> List[Dict[str, Any]]:
        """TUTTI i debiti 'aperto' (sala controllo Bunker): quanto ci devono gli host."""
        lim = limit if isinstance(limit, int) and 0 < limit <= 2000 else 500
        con = self._apri()
        try:
            cur = con.execute("SELECT * FROM debiti WHERE stato='aperto'"
                              " ORDER BY aggiornato_ts LIMIT ?", (lim,))
            return [dict(r) for r in cur]
        except Exception:
            logger.warning("debiti_aperti fallita (ISOLATA)", exc_info=True)
            return []
        finally:
            con.close()

    # ── MOTORE PENALI, Scatto ②: RISCOSSIONE debiti aperti sui payout FUTURI ─
    def riscuoti_debiti(self, *, host_id: str, payout: Any, emittente: str = "sistema",
                        salta_se: Any = None) -> Dict[str, Any]:
        """Debt Status (gradino b): quando l'host ha debiti 'aperto' (penali non coperte
        al momento della cancellazione), i payout 'maturato' SUCCESSIVI li saldano ALLA
        FONTE, prima di ogni bonifico. FIFO sui debiti (il piu' vecchio prima) e FIFO sui
        payout, STESSA valuta, mai il payout della prenotazione del debito stesso.
        STESSO schema evento_id di processa_penale ('offset:<nota_id>:<pid>') -> replay e
        idempotenza gratis: un payout gia' consumato per una nota non si riconsuma MAI
        (il giornale rifiuta il doppione e qui si salta). Metodo AUTONOMO di proposito:
        non tocca processa_penale (money-path collaudato). Giornale prima del ledger,
        storno immediato se il ledger non si aggiorna (identico a Scatto ①).
        `salta_se` come in `processa_penale`: le righe che non sono soldi dell'host.
        Ritorna {'riscossi_cents': n, 'debiti_saldati': k, 'debiti_aperti': j}, e 'ferme': True se
        l'host deve o puo' dovere dei soldi e non si e' potuto guardare o scrivere (voce 466): chi
        manda i bonifici aspetta il giro dopo, o quell'host parte pagato intero."""
        esito = {"riscossi_cents": 0, "debiti_saldati": 0, "debiti_aperti": 0}
        if not (isinstance(host_id, str) and host_id) or payout is None:
            return esito
        try:
            aperti = self.debiti_host(host_id, stato="aperto")
        except Exception:
            logger.warning("riscuoti: lettura debiti fallita (ISOLATA)", exc_info=True)
            return dict(esito, ferme=True)
        if not aperti:
            return esito
        if not self.ultima_quota_a_posto(payout):
            return dict(esito, ferme=True)
        for deb in aperti:
            nota_id = str(deb.get("debito_id") or "")
            rif_deb = str(deb.get("riferimento") or "")
            valuta = str(deb.get("valuta") or "EUR")
            residuo = _cent(deb.get("residuo_cents"))
            if not nota_id or residuo <= 0:
                continue
            manca = self._da_prendere(nota_id, rif_deb)
            if manca is None:
                esito["ferme"] = True
                continue
            residuo = manca
            try:
                righe = payout.elenca(host_id, stato="maturato", valuta=valuta) or []
            except Exception:
                logger.warning("riscuoti: lettura payout fallita (ISOLATA)", exc_info=True)
                righe = []
                esito["ferme"] = True
            in_storno = False
            for r in righe:
                if residuo <= 0:
                    break
                pid = r.get("prenotazione_id")
                disp = _cent(r.get("minori"))
                if not pid or pid == rif_deb or disp <= 0:
                    continue
                if salta_se and salta_se(r):
                    continue
                # DB1 (8/11): i debiti si leggono UNA volta, in cima; se intanto e' partito lo
                # storno della nota, niente piu' compensazioni (il riscosso lo ha gia' contato)
                try:
                    _partito = self._storno_partito(nota_id)
                except Exception:
                    # si smette di compensare ma il residuo si scrive lo stesso qui sotto, o la
                    # quota appena presa verrebbe riscossa di nuovo al giro dopo
                    logger.error("RISCOSSIONE INTERROTTA | NOTA: %s | codice: segnale_storno_"
                                 "illeggibile | messaggio: compensazione fermata a meta', il "
                                 "resto al prossimo giro", nota_id, exc_info=True)
                    esito["ferme"] = True
                    break
                if _partito:
                    in_storno = True
                    break
                quota = min(disp, residuo)
                mv = self.registra(evento_id="offset:%s:%s" % (nota_id, pid),
                                   tipo="penale_offset", riferimento=rif_deb,
                                   soggetto="host:" + host_id,
                                   conto_dare="debiti_vs_host_payout",
                                   conto_avere="crediti_vs_host",
                                   importo_cents=quota, valuta=valuta,
                                   causale="riscossione debito su payout %s%s"
                                           % (pid, self._com_era(r)),
                                   emittente=emittente)
                if mv is None:
                    esito["ferme"] = True         # giornale giu': la quota si prende dopo
                    continue
                if mv.get("idempotente"):
                    continue                      # payout gia' consumato per la nota
                try:
                    # voci 139 e 466: come in `processa_penale`, solo se e' ANCORA come si e' letto
                    ok = (payout.imposta_importo(pid, disp - quota, solo_se_stato="maturato",
                                                 se_minori=disp)
                          if disp - quota > 0
                          else payout.rimuovi(pid, solo_se_stato="maturato", se_minori=disp))
                except Exception:
                    logger.warning("riscossione debito: ledger payout in errore (ISOLATO, "
                                   "segue storno)", exc_info=True)
                    ok = False
                if not ok:
                    self._grida_se_storno_mancato(
                        self.registra(evento_id="storno-offset:%s:%s" % (nota_id, pid),
                                      tipo="storno", riferimento=rif_deb,
                                      soggetto="host:" + host_id,
                                      conto_dare="crediti_vs_host",
                                      conto_avere="debiti_vs_host_payout",
                                      importo_cents=quota, valuta=valuta,
                                      causale="storno riscossione: ledger payout non aggiornabile",
                                      emittente="sistema"), nota_id, pid)
                    continue
                residuo -= quota
                esito["riscossi_cents"] += quota
            if in_storno:
                continue          # stornato: ne' saldato ne' aperto (lo chiude lo storno)
            if residuo != _cent(deb.get("residuo_cents")):
                stato = "saldato" if residuo == 0 else "aperto"
                # voce 466: il debito per ULTIMO. Chiuso prima della nota, spenta in mezzo la nota
                # restava 'emessa' per sempre; cosi' il debito e' ancora aperto e il giro dopo finisce
                if residuo == 0:
                    esito["debiti_saldati"] += 1
                    con = self._apri()
                    try:
                        with con:
                            con.execute("UPDATE note SET stato='saldata' WHERE nota_id=?"
                                        " AND stato <> 'stornata'", (nota_id,))
                    finally:
                        con.close()
                    logger.warning("DEBITO SALDATO | HOST_ID: %s | NOTA: %s | "
                                   "riscosso alla fonte sui payout",
                                   str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                                   .replace("\r", "\\r"), nota_id)
                self._debito_scrivi(nota_id, host_id, rif_deb, residuo, valuta, stato)
            if residuo > 0:
                esito["debiti_aperti"] += 1
        return esito

    # ── MOTORE PENALI, Scatto ③: RISCOSSIONE dei debiti scoperti sulla CARTA ─
    def riscuoti_da_carta(self, *, host_id: str, provider_carta: Any, customer: str,
                          payment_method: str, emittente: str = "sistema",
                          ora_ts: Any = None, max_tentativi: int = 4,
                          payout: Any = None) -> Dict[str, Any]:
        """SCATTO ③: i debiti 'aperto' rimasti DOPO l'offset sui payout (host che cancella e
        poi sparisce = nessun incasso futuro) si addebitano OFF-SESSION sulla carta salvata.
        Ordine SICURO (denaro reale via Stripe): ADDEBITO prima, GIORNALE dopo — con la
        STESSA Idempotency-Key `carta:<debito>:<residuo>` su addebito E su riga giornale, cosi'
        un retry (o crash a meta') NON addebita ne' registra due volte. Backoff su
        tentativi/prossimo_ts: una carta rifiutata non si martella. FAIL-SAFE: qualunque
        errore -> il debito resta 'aperto' (mai segnare saldato senza incasso vero).
        `payout` (voce 466): il registro dei bonifici, per non chiedere alla carta quello che un
        bonifico ha gia' dato.
        Ritorna {'incassati_cents', 'debiti_saldati', 'richiede_azione', 'falliti'}."""
        esito = {"incassati_cents": 0, "debiti_saldati": 0, "richiede_azione": 0, "falliti": 0}
        if not (isinstance(host_id, str) and host_id) or provider_carta is None:
            return esito
        if not (isinstance(customer, str) and customer
                and isinstance(payment_method, str) and payment_method):
            return esito
        ora = int(ora_ts) if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) \
            else int(self._now())
        try:
            aperti = self.debiti_host(host_id, stato="aperto")
        except Exception:
            logger.warning("carta: lettura debiti fallita (ISOLATA)", exc_info=True)
            return esito
        if not (aperti and self.ultima_quota_a_posto(payout)):
            return esito
        for deb in aperti:
            nota_id = str(deb.get("debito_id") or "")
            rif_deb = str(deb.get("riferimento") or "")
            valuta = str(deb.get("valuta") or "EUR")
            residuo = _cent(deb.get("residuo_cents"))
            tentativi = int(deb.get("tentativi") or 0)
            prossimo = deb.get("prossimo_ts")
            if not nota_id or residuo <= 0:
                continue
            if tentativi >= max_tentativi:
                continue                       # basta: serve intervento manuale/umano
            if isinstance(prossimo, int) and not isinstance(prossimo, bool) and prossimo > ora:
                continue                       # ancora in backoff: non ritentare adesso
            # DB5 (8/11): lo storno della nota e' partito dopo la lettura dei debiti -> niente
            # addebito (si prenderebbero dalla carta soldi gia' da restituire)
            if self._storno_partito(nota_id):
                continue
            manca = self._da_prendere(nota_id, rif_deb)
            if manca is None:
                continue
            residuo = manca
            if residuo == 0:                   # gia' preso tutto: mancava solo di scriverlo
                self._segna_nota_saldata(nota_id)
                self._debito_scrivi(nota_id, host_id, rif_deb, 0, valuta, "saldato")
                esito["debiti_saldati"] += 1
                continue
            idem = "carta:%s:%d" % (nota_id, residuo)
            try:
                r = provider_carta.addebita(customer=customer, payment_method=payment_method,
                                            importo_cents=residuo, valuta=valuta,
                                            riferimento=rif_deb, idem=idem)
            except Exception:
                logger.warning("carta: addebito sollevato (ISOLATO)", exc_info=True)
                r = {"stato": "fallito", "motivo": "eccezione"}
            stato = r.get("stato")
            if stato == "riuscito":
                # denaro incassato -> giornale (idempotente sullo stesso idem) + debito saldato
                mv = self.registra(evento_id=idem, tipo="penale_incassata",
                                   riferimento=rif_deb, soggetto="host:" + host_id,
                                   conto_dare="cassa_piattaforma", conto_avere="crediti_vs_host",
                                   importo_cents=residuo, valuta=valuta,
                                   causale="penale riscossa su carta off-session %s"
                                           % r.get("pi", ""), emittente=emittente)
                # anche se il giornale rifiuta il doppione (replay), il debito va saldato
                self._segna_nota_saldata(nota_id)
                self._debito_scrivi(nota_id, host_id, rif_deb, 0, valuta, "saldato")
                esito["incassati_cents"] += residuo
                esito["debiti_saldati"] += 1
                from fase101_stripe_connect import _importo_per_registro   # r2-bis
                logger.warning("DEBITO SALDATO SU CARTA | HOST_ID: %s | NOTA: %s | %s | PI: %s",
                               str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                               .replace("\r", "\\r"), nota_id,
                               _importo_per_registro(residuo, valuta),
                               r.get("pi", ""))
            elif stato == "richiede_azione":
                self._debito_backoff(nota_id, host_id, rif_deb, residuo, valuta,
                                     tentativi + 1, ora)
                esito["richiede_azione"] += 1
                logger.warning("CARTA RICHIEDE AZIONE (SCA) | HOST_ID: %s | NOTA: %s | "
                               "avvisare l'host di autenticare",
                               str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                               .replace("\r", "\\r"), nota_id)
            else:
                self._debito_backoff(nota_id, host_id, rif_deb, residuo, valuta,
                                     tentativi + 1, ora)
                esito["falliti"] += 1
                logger.warning("CARTA ADDEBITO FALLITO | HOST_ID: %s | NOTA: %s | MOTIVO: %s",
                               str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                               .replace("\r", "\\r"), nota_id, r.get("motivo"))
        return esito

    def _segna_nota_saldata(self, nota_id: str) -> None:
        con = self._apri()
        try:
            with con:
                con.execute("UPDATE note SET stato='saldata' WHERE nota_id=?"
                            " AND stato <> 'stornata'", (nota_id,))
        except Exception:
            logger.warning("carta: nota->saldata fallita (ISOLATO)", exc_info=True)
        finally:
            con.close()

    def _debito_backoff(self, debito_id: str, host_id: str, riferimento: str,
                        residuo: int, valuta: str, tentativi: int, ora: int) -> None:
        """Aggiorna tentativi + prossimo_ts (backoff esponenziale: 1,2,4,8 giorni) senza
        toccare il residuo. Il debito resta 'aperto'."""
        prossimo = ora + (2 ** max(0, tentativi - 1)) * 86400
        con = self._apri()
        try:
            with con:
                con.execute("UPDATE debiti SET tentativi=?, prossimo_ts=?, aggiornato_ts=?"
                            " WHERE debito_id=?", (int(tentativi), int(prossimo), ora, debito_id))
        except Exception:
            logger.warning("carta: backoff debito fallito (ISOLATO)", exc_info=True)
        finally:
            con.close()


    # ── MOTORE PENALI: STORNO (correzione = nota contraria, MAI modifica) ────
    def storna_penale(self, *, nota_id: Any, motivo: str = "", payout: Any = None,
                      emittente: str = "super-admin") -> Optional[Dict[str, Any]]:
        """STORNO di una penale sbagliata (tool Bunker-gated). Il giornale e' immutabile:
        non si cancella MAI nulla — si emette la NOTA DI CREDITO contraria (storno_di=ND)
        per l'intero importo. Passi (tutti idempotenti o protetti da chiave):
          1) NC contraria (evento_id 'storno-nota:<ND>': doppio click = UNO storno);
          2) il debito -> residuo 0, stato 'stornato'
             (riscuoti_debiti non lo riprendera' MAI piu': filtra stato='aperto');
          3) RESTITUZIONE dell'eventuale gia' RISCOSSO (verita' dal giornale: offset
             della nota e penale presa dalla carta, meno storni; FB4 10/11) -> riga payout
             'maturato' `stornoND-<ND>` visibile
             in da_pagare per il bonifico MANUALE del fondatore (una correzione la firma
             un umano, mai un transfer automatico; PK fissa = zero doppi accrediti);
          4) SOLO ALLA FINE ND -> 'stornata': se la restituzione manca resta com'e' e
             `a_meta` e' True, cosi' un nuovo storno rifa' i passi.
        Ritorna {'nota_id','nc_id','riscosso_cents','restituito_in_da_pagare',
        'gia_stornata','a_meta'} o None (nota inesistente/non-ND o giornale non scrivibile)."""
        n = self.nota(nota_id)
        if n is None or n.get("tipo") != "debito":
            return None                       # si stornano SOLO le note di debito (ND)
        nid = str(n["nota_id"])
        if str(n.get("stato")) == "stornata":
            return {"nota_id": nid, "nc_id": None, "riscosso_cents": 0,
                    "restituito_in_da_pagare": 0, "gia_stornata": True}
        if not self.ultima_quota_a_posto(payout):
            return None                       # si restituirebbe una quota mai uscita (voce 466)
        rif = str(n["riferimento"])
        val = str(n["valuta"])
        imp = _cent(n["importo_cents"])
        host_id = str(n.get("soggetto") or "").partition(":")[2]
        # DB2 (8/11): l'ORDINE e' la riparazione. Prima la NC (da li' in poi processa_penale e
        # riscuoti_debiti non compensano piu' questa nota), poi il debito chiuso, poi la
        # restituzione, e SOLO ALLA FINE la ND 'stornata'. Prima la ND diventava 'stornata' per
        # prima: se il resto falliva o il processo moriva, il secondo tentativo usciva con
        # gia_stornata e la restituzione (o la chiusura del debito) era persa per sempre.
        nc = self.emetti_nota(tipo="credito", riferimento=rif,
                              soggetto="host:" + host_id, importo_cents=imp,
                              valuta=val,
                              causale=("storno penale %s: %s"
                                       % (nid, (motivo or "senza motivo")[:200])),
                              emittente=emittente,
                              evento_id="storno-nota:%s" % nid, storno_di=nid)
        if nc is None:
            return None                       # giornale non scrivibile -> 503 onesto
        self._debito_scrivi(nid, host_id, rif, 0, val, "stornato")
        # quanto era GIA' stato riscosso: verita' dal giornale (offset - storni della nota),
        # letto DOPO la NC: una compensazione arrivata prima e' contata, dopo non ne arrivano
        riscosso = self._gia_preso(nid, rif)
        restituito = 0
        if riscosso > 0 and payout is not None:
            try:
                if payout.registra_maturato("stornoND-" + nid, host_id, riscosso, val):
                    restituito = riscosso     # PK fissa: un replay NON riaccredita
            except Exception:
                logger.warning("storno: restituzione in da_pagare fallita (ISOLATA: "
                               "il riscosso resta documentato nel giornale)",
                               exc_info=True)
        from fase101_stripe_connect import _importo_per_registro   # r2-bis: non in centesimi
        if restituito != riscosso:
            # ERROR: il Guardiano legge solo questi. La ND resta NON stornata apposta, cosi' il
            # prossimo «Storna» rifa' i passi (tutti idempotenti) e restituisce.
            logger.error("STORNO A META' | NOTA: %s | codice: restituzione_mancata | messaggio: "
                         "nota di credito emessa e debito chiuso, ma %s riscossi NON sono tornati "
                         "in da_pagare: ripetere lo storno", nid,
                         _importo_per_registro(riscosso, val))
        else:
            con = self._apri()
            try:
                with con:
                    con.execute("UPDATE note SET stato='stornata' WHERE nota_id=?", (nid,))
            finally:
                con.close()
            logger.warning("PENALE_STORNATA | NOTA: %s | NC: %s | HOST: %s | IMPORTO: %s | "
                           "RISCOSSO_DA_RESTITUIRE: %s | MOTIVO: %s | EMITTENTE: %s",
                           nid, nc.get("nota_id"),
                           str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                           .replace("\r", "\\r"),
                           _importo_per_registro(imp, val),
                           _importo_per_registro(riscosso, val), (motivo or "-")[:120], emittente)
        return {"nota_id": nid, "nc_id": nc.get("nota_id"),
                "riscosso_cents": riscosso, "restituito_in_da_pagare": restituito,
                "gia_stornata": False, "a_meta": restituito != riscosso}


def _data_fiscale(ts: int) -> Any:
    """PY6 (8/11): DAC7 e ritenute contano mese e anno italiani: con l'ora di Greenwich un
    incasso a cavallo della mezzanotte finiva nel mese, o nell'anno, sbagliato."""
    import datetime as _dt
    from fase187_fuso_orario import _zi
    fuso = _zi("Europe/Rome")
    if fuso is None:
        logger.error("DATA FISCALE | codice: fuso_assente | messaggio: archivio dei fusi orari "
                     "mancante, mese calcolato con l'ora di Greenwich")
        fuso = _dt.timezone.utc
    return _dt.datetime.fromtimestamp(ts, fuso)


def crea_financial_controller(percorso: str, *, orologio: Any = None
                              ) -> FinancialController:
    if percorso != ":memory:":
        genitore = os.path.dirname(os.path.abspath(percorso))
        if genitore:
            os.makedirs(genitore, exist_ok=True)   # lezione bug #36: il genitore si crea
        return FinancialController(lambda: sqlite3.connect(percorso, timeout=30), orologio=orologio)
    con = sqlite3.connect(":memory:", check_same_thread=False)
    import threading
    _lock = threading.Lock()

    class _Cond:
        # i metodi SPECIALI (__enter__/__exit__) Python li cerca sul TIPO, non via
        # __getattr__: senza queste due righe `with con:` esplode e lo schema non
        # nasce mai (bug beccato dalla suite). close() rilascia il lucchetto: ogni
        # percorso chiude in finally, quindi la serializzazione e' garantita.
        def close(self):
            try:
                _lock.release()
            except RuntimeError:
                pass

        def __enter__(self):
            return con.__enter__()

        def __exit__(self, *a):
            return con.__exit__(*a)

        def __getattr__(self, n):
            return getattr(con, n)

    class _FC(FinancialController):
        def _apri(self):
            _lock.acquire()
            con.row_factory = sqlite3.Row
            return _Cond()

    return _FC(lambda: con, orologio=orologio)
