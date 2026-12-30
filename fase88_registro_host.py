"""
CORE_AUTO - Fase 88: Registro Host self-service (l'host si iscrive e si carica DA SOLO).

Il modello di BookinVIP è "niente dipendenti": nessuno deve onboardare gli host a mano.
Questo modulo permette all'host di **registrarsi da solo**, accettare i termini, e ricevere
un TOKEN firmato con cui gestisce SOLO i propri alloggi (non quelli altrui). Toglie il
lavoro manuale di registrazione: l'unico ingresso umano che restava sparisce.

Sicurezza (cablata):
  - Password con HASH PBKDF2-HMAC-SHA256 + salt casuale (stdlib hashlib), MAI in chiaro;
    confronto a tempo costante.
  - Email unica (un account per email); validazione email/password.
  - Accettazione termini OBBLIGATORIA e registrata (versione + timestamp) per il GDPR.
  - Token firmato HMAC (riusa fase59.FirmaQuote) con scadenza: prova "sono io" senza
    ri-mandare la password; l'host può agire solo come sé stesso (host_id nel token).
  - BLINDATO: nessun metodo solleva; input invalido -> esito motivato; fail-closed.

VINCITRICE DEL BENCHMARK (4 modi di gestire le credenziali host):
  V2 'PBKDF2+salt+token-firmato-con-scadenza'. Le altre perdono: V1 'password in chiaro' =
  catastrofe; V3 'hash veloce (sha256 nudo)' = crackabile in massa; V4 'sessioni in RAM' =
  si perdono al riavvio e non scalano multi-worker (il token firmato è stateless).

Denaro: nessuno qui (è autenticazione). Persistenza durevole conn-per-operazione + WAL.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from fase59_concierge import FirmaQuote
from fase98_policy_commissione import LANCIO_POSTI_ZERO, REGIONI, regione_da_cin

logger = logging.getLogger("core_auto.registro_host")

PBKDF2_ITER = 200_000
TTL_TOKEN_DEFAULT = 30 * 86400          # 30 giorni
TERMINI_VERSIONE_CORRENTE = "1.0"


def _email_valida(v: Any) -> bool:
    """Valida DOPO aver tolto gli spazi ai bordi.

    Prima si validava la stringa grezza e uno spazio incollato per sbaglio (tastiera del
    telefono, copia-incolla da una rubrica) faceva fallire il controllo. In fase di
    accesso il messaggio che ne usciva era **"credenziali non valide"**: l'utente ha la
    password giusta e si sente dire che e' sbagliata. Gli spazi INTERNI restano vietati:
    quelli non sono una svista, sono un indirizzo non valido.
    """
    if not isinstance(v, str):
        return False
    v = v.strip()
    return (3 <= len(v) <= 254 and v.count("@") == 1
            and "." in v.split("@")[-1] and " " not in v)


# E.164: «+», prefisso del paese che non comincia con 0, al massimo 15 cifre in tutto.
_E164 = re.compile(r"\+[1-9][0-9]{6,14}")


def normalizza_telefono(v: Any) -> Optional[str]:
    """ORDINE DEL FONDATORE (10/11): il telefono dell'host si salva in formato internazionale
    E.164 (+393331234567). Toglie spazi, trattini, punti e parentesi; «00» davanti vale «+».
    "" se non c'e' (resta facoltativo); None se non e' un numero internazionale valido.
    Salvato sempre uguale, lo stesso numero non compare in due forme. Non entra
    nell'impronta anti-riciclo: due persone possono avere lo stesso telefono."""
    if v is None:
        return ""
    if not isinstance(v, str):
        return None
    t = v.strip()
    for c in " -.()":
        t = t.replace(c, "")
    if t.startswith("00"):
        t = "+" + t[2:]
    if not t:
        return ""
    return t if _E164.fullmatch(t) else None


def _hash_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt,
                               PBKDF2_ITER).hex()


class EsitoHost:
    def __init__(self, ok: bool, host_id: str = "", token: str = "",
                 errore: str = "") -> None:
        self.ok = ok
        self.host_id = host_id
        self.token = token
        self.errore = errore

    def as_dict(self) -> Dict[str, Any]:
        if self.ok:
            return {"ok": True, "host_id": self.host_id, "token": self.token}
        return {"ok": False, "errore": self.errore}


class RegistroHost:
    def __init__(self, conn_factory: Callable[[], sqlite3.Connection], firma: FirmaQuote,
                 *, orologio: Optional[Callable[[], int]] = None,
                 ttl_token: int = TTL_TOKEN_DEFAULT) -> None:
        self._conn_factory = conn_factory
        self._firma = firma
        self._now = orologio or (lambda: int(time.time()))
        self._ttl = ttl_token if isinstance(ttl_token, int) and ttl_token > 0 else TTL_TOKEN_DEFAULT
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
                    CREATE TABLE IF NOT EXISTS host (
                        host_id TEXT PRIMARY KEY,
                        email TEXT NOT NULL UNIQUE,
                        salt TEXT NOT NULL,
                        pw_hash TEXT NOT NULL,
                        ragione_sociale TEXT NOT NULL DEFAULT '',
                        telefono TEXT NOT NULL DEFAULT '',
                        line_token TEXT NOT NULL DEFAULT '',
                        wechat_webhook TEXT NOT NULL DEFAULT '',
                        telegram_chat_id TEXT NOT NULL DEFAULT '',
                        stripe_account_id TEXT NOT NULL DEFAULT '',
                        termini_versione TEXT NOT NULL,
                        termini_ts INTEGER NOT NULL,
                        stato TEXT NOT NULL DEFAULT 'attivo',
                        creato_ts INTEGER NOT NULL)""")
                # migrazione idempotente per DB esistenti (canali contatto host + DATI FISCALI
                # DAC7: codice fiscale/P.IVA, indirizzo, paese, IBAN, tipo soggetto, nascita)
                for col in ("telefono", "line_token", "wechat_webhook", "telegram_chat_id",
                            "stripe_account_id", "codice_fiscale", "partita_iva",
                            "indirizzo_fiscale", "paese", "iban", "tipo_soggetto",
                            "data_nascita",
                            # VERIFICA HOST (KYC dashboard, Incr.10): '' = non verificato,
                            # 'verificato' | 'revocato' (manuale super-admin; provider futuro)
                            "verifica_stato", "verifica_note", "verifica_ts", "verifica_da",
                            # SCATTO ③ (fase183): carta host off-session per i debiti scoperti.
                            # SOLO identificativi opachi Stripe (nessuna PII carta da noi).
                            "stripe_customer_id", "stripe_payment_method",
                            # D23 (2026-09-30): la partita IVA chiesta al VIES -- esito
                            # ('valida'/'non_valida'/'errore'/'non_verificabile'), quando, il
                            # numero di consultazione (la PROVA) e il nome che risponde lo Stato
                            "piva_vies_esito", "piva_vies_ts", "piva_vies_prova",
                            "piva_vies_nome"):
                    try:
                        con.execute("ALTER TABLE host ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % col)
                    except sqlite3.OperationalError:
                        pass
                # ANTI-RICICLO DELLA PROMOZIONE (2026-07-31). La cancellazione totale
                # (fase156) fa DELETE e non lascia tracce: ri-registrandosi la rampa di lancio
                # ripartirebbe da capo. Qui restano SOLO IMPRONTE IRREVERSIBILI (HMAC con la
                # nostra chiave), MAI i dati: dall'impronta non si risale a niente e non si
                # puo' contattare nessuno. Serve solo a RICONOSCERE che quella struttura e'
                # gia' stata da noi e a farle ritrovare i giorni e il posto VERI.
                con.execute("""CREATE TABLE IF NOT EXISTS host_impronte (
                    impronta TEXT PRIMARY KEY,
                    creato_ts INTEGER NOT NULL,
                    ts INTEGER NOT NULL)""")
                # LO ZERO DEI PRIMI MESI E' A POSTI CONTATI (voce 322): una regione aperta alla
                # volta (l'ultima riga; aprirne un'altra chiude quella di prima) e, per ogni
                # host, il giorno della PRIMA CASA ONLINE col suo posto (0 = nessun posto).
                # Chi si cancella e aveva un posto lascia la riga SENZA NOME (`cancella_host`):
                # se sparisse, il posto tornerebbe libero.
                con.execute("""CREATE TABLE IF NOT EXISTS lancio_regioni (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    regione TEXT NOT NULL,
                    aperta_ts INTEGER NOT NULL)""")
                con.execute("""CREATE TABLE IF NOT EXISTS lancio_host (
                    host_id TEXT PRIMARY KEY,
                    regione TEXT NOT NULL,
                    posto INTEGER NOT NULL,
                    inizio_ts INTEGER NOT NULL)""")
                # Le impronte portano con se' anche quei tre dati, per chi torna. `inizio_ts`:
                # NULL = deposito di prima di questa regola (vale `creato_ts`), 0 = nessuna
                # casa mai online (torna da nuovo: non ha consumato niente). `chi` = l'impronta
                # dell'email di chi l'ha lasciata: la sua storia si porta dietro le sue impronte.
                for col in ("inizio_ts INTEGER", "regione TEXT NOT NULL DEFAULT ''",
                            "posto INTEGER NOT NULL DEFAULT 0", "chi TEXT NOT NULL DEFAULT ''"):
                    try:
                        con.execute("ALTER TABLE host_impronte ADD COLUMN %s" % col)
                    except sqlite3.OperationalError:
                        pass
        finally:
            con.close()

    # ── ANTI-RICICLO DELLA PROMOZIONE ────────────────────────────────────────────────
    DELLO_STATO = ("codice_fiscale", "partita_iva")

    def _impronte_di(self, riga: Any, extra: Any = (),
                     campi: Any = ("email",) + DELLO_STATO) -> list:
        """Le impronte identificanti di un host: email, codice fiscale e partita IVA, piu' il CIN
        delle case (`extra`). Il telefono no: e' facoltativo, e uno solo serve una famiglia o un
        ufficio intero (voce 454).

        I codici fiscali li scrive l'host come vuole: si tolgono spazi, trattini e il prefisso
        «IT» del numero italiano, se no lo stesso codice sembrerebbe un altro. E portano un segno
        proprio: il CIN o l'email di un altro, scritti li', non valgono come i suoi."""
        valori = []
        for campo in campi:
            try:
                v = riga[campo] if campo in riga.keys() else ""
            except Exception:
                v = ""
            if not isinstance(v, str):
                continue
            if campo in self.DELLO_STATO:
                v = re.sub(r"(?i)^it(?=\d{11}$)", "", re.sub(r"[\W_]", "", v))
                v = v and "codice " + v
            if v.strip():
                valori.append(v)
        for v in (extra or ()):
            if isinstance(v, str) and v.strip():
                valori.append(v)
        return [self._firma.impronta(v) for v in valori]

    def _scrivi_impronte(self, con: Any, chi: str, impronte: Any, nato: int, inizio: int,
                         regione: str, posto: int) -> None:
        """Una riga per impronta, ed e' di chi l'ha lasciata PER PRIMO con una casa online:
        riscriverla vorrebbe dire dare a un altro i propri giorni."""
        for imp in impronte:
            con.execute("INSERT INTO host_impronte (impronta, creato_ts, ts, inizio_ts, regione, "
                        "posto, chi) VALUES (?,?,?,?,?,?,?) ON CONFLICT(impronta) DO UPDATE SET "
                        "ts=excluded.ts, inizio_ts=excluded.inizio_ts, regione=excluded.regione, "
                        "posto=excluded.posto, chi=excluded.chi WHERE host_impronte.inizio_ts=0",
                        (imp, nato, self._now(), inizio, regione, posto, chi))

    @staticmethod
    def _storia_di(con: Any, chi: str, altre: Any) -> Any:
        """La storia di lancio piu' vecchia fra quella della persona (`chi`, l'impronta della sua
        email) e quelle delle `altre` impronte. Se la persona e' gia' stata online, delle altre
        contano solo quelle lasciate PRIMA: quello che gli altri scrivono dopo non la tocca.
        None = mai viste, o senza una casa online. A parita' di giorno vale la sua, e fra le
        altre quella col posto."""
        viste = [r for r in (con.execute(
            "SELECT impronta, ts, COALESCE(inizio_ts, creato_ts) AS inizio_ts, regione, posto "
            "FROM host_impronte WHERE impronta=?", (imp,)).fetchone() for imp in [chi, *altre])
            if r is not None and r["inizio_ts"] > 0]
        mia = next((r for r in viste if r["impronta"] == chi), None)
        return min((r for r in viste if mia is None or r is mia or r["ts"] < mia["ts"]),
                   key=lambda r: (r["inizio_ts"], r is not mia, not r["posto"]), default=None)

    @staticmethod
    def _lascia_il_posto(con: Any, host_id: str) -> None:
        """Il posto di lancio di questo host resta PRESO ma senza nome ne' data: resta scritta
        solo la regione col numero, sotto un identificativo a caso che non porta a nessuno."""
        con.execute("UPDATE lancio_host SET host_id='cancellato_' || lower(hex(randomblob(16))), "
                    "inizio_ts=0 WHERE host_id=? AND posto>0", (host_id,))

    def deposita_impronte(self, host_id: Any, *, extra: Any = ()) -> int:
        """Da chiamare PRIMA di cancellare un host (fase156): conserva le sue impronte con la
        data di PRIMA ISCRIZIONE, il giorno della PRIMA CASA ONLINE e il posto, cosi' una
        ri-registrazione non ricicla la promozione. Chi ha una casa online le ha gia' lasciate
        (`prima_casa_online`): qui si aggiunge chi non ne ha.
        `extra` = identificativi che non stanno nel registro: il CIN delle case ONLINE (fase156
        non passa le bozze). Serve alle case di chi era online prima che le impronte ci fossero.
        Ritorna quante impronte sono state depositate. Idempotente."""
        if not (isinstance(host_id, str) and host_id):
            return 0
        con = self._apri()
        try:
            r = con.execute("SELECT h.*, l.inizio_ts, l.regione, l.posto FROM host h "
                            "LEFT JOIN lancio_host l ON l.host_id=h.host_id "
                            "WHERE h.host_id=?", (host_id,)).fetchone()
            if r is None:
                return 0
            # se l'host era GIA' un ritorno, si conserva la data ORIGINARIA, non la sua
            nato = int(r["creato_ts"])
            inizio, regione, posto = r["inizio_ts"] or 0, r["regione"] or "", r["posto"] or 0
            chi = self._firma.impronta(r["email"])
            impronte = self._impronte_di(r, extra)
            with con:
                self._scrivi_impronte(con, chi, impronte, nato, inizio, regione, posto)
            return len(impronte)
        except Exception:
            logger.error("deposito impronte host FALLITO per %s: una ri-registrazione "
                         "riciclerebbe la promozione senza che nessuno lo sappia",
                         str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                         .replace("\r", "\\r"), exc_info=True)
            return 0
        finally:
            con.close()

    def _prima_iscrizione(self, con: Any, valori: Any) -> Optional[int]:
        """La data di PRIMA iscrizione se una di queste impronte l'abbiamo gia' vista.
        None = host davvero nuovo. E' solo la data d'iscrizione mostrata: la commissione
        guarda la prima casa online (`prima_casa_online`)."""
        piu_vecchia = None
        for v in valori:
            if not (isinstance(v, str) and v.strip()):
                continue
            r = con.execute("SELECT creato_ts FROM host_impronte WHERE impronta=?",
                            (self._firma.impronta(v),)).fetchone()
            if r is not None:
                t = int(r["creato_ts"])
                piu_vecchia = t if piu_vecchia is None else min(piu_vecchia, t)
        return piu_vecchia

    def riconosci_ritorno(self, host_id: Any, valori: Any = ()) -> Optional[int]:
        """Rilegge le impronte per l'identificativo che alla REGISTRAZIONE non esiste ancora —
        il CIN della struttura — e, se quella struttura l'abbiamo gia' vista, riporta
        l'anzianita' alla data di PRIMA iscrizione.
        ⚠️ Dalla voce 322 questa data NON decide piu' la commissione: i giorni e il posto di
        chi torna li eredita `prima_casa_online`, dalle stesse impronte.

        Perche' serve (buco MISURATO il 2026-08-09 su 120 host, scenario B3): `registra()`
        puo' confrontare solo l'email, che chiunque cambia in cinque minuti; il CIN lo
        rilascia lo Stato e non si cambia con una mail nuova. L'impronta era gia' in cassaforte da `deposita_impronte`, ma nessuno andava
        a prenderla: era sorvegliato il DEPOSITO, mai il PRELIEVO.

        Si sposta SOLO INDIETRO, e non per correttezza formale: l'`AND creato_ts>?` e' la
        garanzia MECCANICA che questo metodo non possa mai ringiovanire un host, nemmeno
        se le impronte fossero sbagliate — regalargli 90 giorni di promozione sarebbe
        esattamente il danno che deve impedire.

        Ritorna la data applicata, o None se non c'era niente da correggere. Isolato, e il
        fallimento e' ERROR (non warning): qui si decide una commissione, e il Guardiano
        `fase186._guasti_isolati` legge dichiaratamente solo gli ERROR."""
        if not (isinstance(host_id, str) and host_id):
            return None
        con = self._apri()
        try:
            prima = self._prima_iscrizione(con, valori)
            if prima is None:
                return None                    # struttura mai vista: la sua data resta la sua
            with con:
                cambiate = con.execute(
                    "UPDATE host SET creato_ts=? WHERE host_id=? AND creato_ts>?",
                    (int(prima), str(host_id), int(prima))).rowcount
            return int(prima) if cambiate else None
        except Exception:
            logger.error("ANTI-RICICLO: rilettura impronte FALLITA per %s: una "
                         "ri-iscrizione sulla stessa struttura mostra la data d'iscrizione "
                         "nuova invece della prima",
                         str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                         .replace("\r", "\\r"), exc_info=True)
            return None
        finally:
            con.close()

    # ── LO ZERO A POSTI CONTATI: una regione alla volta (voce 322) ───────────────────
    def apri_regione(self, regione: Any) -> bool:
        """Apre la regione in cui i primi host hanno lo zero (la sceglie il fondatore dal
        bunker). Quella di prima si chiude da sola: chi ha gia' il posto lo tiene. Riaprirne
        una continua il suo conto. False se non e' una regione o se non si e' scritta."""
        if regione not in REGIONI:
            return False
        con = self._apri()
        try:
            with con:
                con.execute("INSERT INTO lancio_regioni (regione, aperta_ts) SELECT ?, ? "
                            "WHERE ? <> COALESCE((SELECT regione FROM lancio_regioni "
                            "ORDER BY id DESC LIMIT 1), '')", (regione, self._now(), regione))
            return True
        except Exception:
            logger.error("REGIONE DI LANCIO non aperta (%s): resta quella di prima", regione,
                         exc_info=True)
            return False
        finally:
            con.close()

    @staticmethod
    def _regione_corrente(con: Any) -> Any:
        return con.execute("SELECT regione, aperta_ts FROM lancio_regioni "
                           "ORDER BY id DESC LIMIT 1").fetchone()

    @staticmethod
    def _posti_presi(con: Any, regione: str) -> set:
        """I posti gia' dati in una regione. DISTINTI: chi si cancella e torna ritrova il suo
        numero, quindi occupa un posto solo."""
        return {r["posto"] for r in con.execute(
            "SELECT DISTINCT posto FROM lancio_host WHERE regione=? AND posto>0", (regione,))}

    def regione_aperta(self) -> Optional[Dict[str, Any]]:
        """La regione aperta e quanti posti sono presi. `regione` vuota = nessuna aperta.
        None = non si legge (chi mostra non deve scambiarlo per «nessuna»)."""
        con = self._apri()
        try:
            r = self._regione_corrente(con)
            return {"regione": r["regione"] if r else "", "aperta_ts": r["aperta_ts"] if r else None,
                    "posti": LANCIO_POSTI_ZERO,
                    "presi": len(self._posti_presi(con, r["regione"])) if r else 0}
        except Exception:
            logger.error("REGIONE DI LANCIO non leggibile", exc_info=True)
            return None
        finally:
            con.close()

    def prima_casa_online(self, host_id: Any, cin: Any = "") -> Dict[str, Any]:
        """Da chiamare ogni volta che una casa di questo host va online: la PRIMA fa partire i
        giorni della rampa e, se la casa e' nella regione aperta e ci sono posti, ne prende uno.

        Le case dopo non fanno ripartire niente. Alla prima, se l'email, il codice fiscale, la
        partita IVA o la casa (CIN) li abbiamo gia' visti, vale la storia piu' vecchia: giorni,
        regione e posto. Cosi' cancellarsi e tornare, o aprire un secondo account, non regala
        altri giorni a chi li ha finiti, e non toglie il posto a chi l'aveva. Una storia gia'
        partita la cambia solo il codice fiscale o la partita IVA: la casa di un altro non la
        tocca (voce 452). E quello che un altro account lascia DOPO che questa persona e' andata
        online non le fa niente, adesso e quando torna: se no basterebbe scrivere nel proprio
        profilo la partita IVA di un concorrente per togliergli lo zero (voce 454).

        Un posto e' di un host solo alla volta: chi lo eredita mentre un altro lo tiene ha i
        giorni ma non il posto. Se torna a posto libero lo ritrova solo chi si riconosce dal
        codice o dall'email: chi ha preso i giorni dalla casa di un altro quel posto non l'ha mai
        avuto, e tornando per primo lo toglierebbe al proprietario. Le impronte si lasciano QUI,
        non alla cancellazione: una casa sospesa, eliminata o col CIN cambiato alla fine non si
        leggerebbe piu'. Chi passa a una storia piu' vecchia ci porta tutte le sue, o tornerebbe
        con quella rimasta indietro; se la prende da una casa solo l'email, perche' la partita
        IVA puo' essere anche di un socio che quella casa non l'ha mai avuta.

        Una sola transazione che prende subito il lucchetto: due host che pubblicano nello
        stesso istante non possono avere lo stesso ultimo posto. Ritorna `lancio_di`."""
        if not (isinstance(host_id, str) and host_id):
            return self.lancio_di(host_id)
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            h = con.execute("SELECT * FROM host WHERE host_id=?", (host_id,)).fetchone()
            if h is not None:
                chi, persona = self._firma.impronta(h["email"]), self._impronte_di(h)
                casa = self._impronte_di({}, (cin,))
                sua = con.execute("SELECT inizio_ts, regione, posto FROM lancio_host "
                                  "WHERE host_id=? AND inizio_ts>0", (host_id,)).fetchone()
                storia = self._storia_di(con, chi, persona + (casa if sua is None else []))
                if sua is not None and storia is not None and (
                        storia["impronta"] == chi or storia["inizio_ts"] >= sua["inizio_ts"]):
                    storia = None                       # la sua, o una piu' giovane
                lasciato = None                         # la storia da scrivere nelle impronte
                if storia is not None:
                    lasciato = inizio, regione, posto = (storia["inizio_ts"], storia["regione"],
                                                         storia["posto"])
                    if con.execute("SELECT 1 FROM lancio_host l JOIN host h ON h.host_id=l.host_id "
                                   "WHERE l.regione=? AND l.posto=? AND l.host_id<>?",
                                   (regione, posto, host_id)).fetchone():
                        posto = 0                       # lo tiene un altro account
                    segue = chi                         # tutte le impronte lasciate da lui
                    if storia["impronta"] in casa:      # la casa non dice che e' la stessa persona:
                        # solo la sua email (NULL non e' uguale a niente) e il posto che ha avuto
                        lasciato, segue = (inizio, regione, posto), None
                    self._lascia_il_posto(con, host_id)
                    con.execute("UPDATE host_impronte SET inizio_ts=?, regione=?, posto=? WHERE "
                                "(chi=? OR impronta=?) AND inizio_ts IS NOT 0",
                                (*lasciato, segue, chi))
                    if storia["impronta"] != chi:
                        logger.warning("GIORNI DI LANCIO ereditati da un altro account per %s: "
                                       "il codice fiscale, la partita IVA o la casa li aveva gia' "
                                       "lasciati lui (inizio %d, posto %d)",
                                       host_id.replace("\r\n", "\\n").replace("\n", "\\n")
                                       .replace("\r", "\\r"), inizio, posto)
                elif sua is not None:
                    inizio, regione, posto = sua
                else:
                    inizio, regione, posto = self._now(), regione_da_cin(cin), 0
                    aperta = self._regione_corrente(con)
                    if regione and aperta is not None and aperta["regione"] == regione:
                        presi = self._posti_presi(con, regione)
                        posto = next((n for n in range(1, LANCIO_POSTI_ZERO + 1)
                                      if n not in presi), 0)
                    if cin and not regione:
                        logger.warning("CIN senza regione riconosciuta (%s): questo host non "
                                       "puo' avere lo zero di lancio",
                                       str(cin)[:5].replace("\r\n", "\\n").replace("\n", "\\n")
                                       .replace("\r", "\\r"))
                con.execute("INSERT OR REPLACE INTO lancio_host "
                            "(host_id, regione, posto, inizio_ts) VALUES (?,?,?,?)",
                            (host_id, regione, posto, inizio))
                self._scrivi_impronte(con, chi, persona + casa, int(h["creato_ts"]),
                                      *(lasciato or (inizio, regione, posto)))
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            # ERROR: finche' non si scrive, i giorni della rampa non partono. Ci riprova il
            # primo preventivo (`fase81._comm_alloggio`).
            logger.error("PRIMA CASA ONLINE non scritta per %s: la rampa di lancio della "
                         "commissione non e' partita",
                         str(host_id).replace("\r\n", "\\n").replace("\n", "\\n")
                         .replace("\r", "\\r"), exc_info=True)
        finally:
            con.close()
        return self.lancio_di(host_id)

    @staticmethod
    def _stato_lancio(riga: Any, ora: int) -> Dict[str, Any]:
        """Giorni e posto da una riga con `inizio_ts`, `regione`, `posto` (vuoti = nessuna casa
        ancora online: i giorni non sono partiti). Un valore che non e' un numero non regala
        niente: `giorni` None e nessun posto."""
        inizio, posto = riga["inizio_ts"], riga["posto"]
        giorni: Optional[int] = 0
        if inizio is not None:
            giorni = max(0, (ora - inizio) // 86400) if isinstance(inizio, int) else None
        return {"giorni": giorni, "posto": posto if isinstance(posto, int) else 0,
                "regione": riga["regione"] or "",
                "inizio_ts": inizio if giorni is not None else None}

    def lancio_di(self, host_id: Any, *, ora_ts: Any = None) -> Dict[str, Any]:
        """Quello che serve alla RAMPA di lancio della commissione: `giorni` dalla prima casa
        online, `posto` a zero (0 = non ce l'ha), `regione`, `inizio_ts`. Host sconosciuto o
        archivio illeggibile -> `giorni` None: chi calcola applica la tariffa a regime."""
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        con = self._apri()
        try:
            r = con.execute("SELECT l.inizio_ts, l.regione, l.posto FROM host h "
                            "LEFT JOIN lancio_host l ON l.host_id=h.host_id WHERE h.host_id=?",
                            (str(host_id),)).fetchone()
            if r is not None:
                return self._stato_lancio(r, ora)
        except Exception:
            # ERROR, non warning: questo metodo esiste SOLO per la rampa di lancio della
            # commissione, quindi un suo fallimento e' SEMPRE un fatto di soldi -- l'host
            # viene trattato come "vecchissimo" e perde lo scaglione a cui ha diritto.
            # Il Guardiano (`fase186._guasti_isolati`) legge dichiaratamente solo gli ERROR.
            logger.error("ANZIANITA' HOST non leggibile (ISOLATA -> host trattato come "
                         "vecchissimo): la rampa di lancio NON si applica e l'host puo' "
                         "pagare piu' del dovuto", exc_info=True)
        finally:
            con.close()
        return {"giorni": None, "posto": 0, "regione": "", "inizio_ts": None}

    def _token(self, host_id: str, email: str, pw_hash: str) -> str:
        # D3: il gettone porta l'impronta della password di adesso (la stessa del link di
        # ripristino): cambiata la password, i gettoni di prima non aprono piu' il pannello.
        return self._firma.codifica({"tipo": "host_token", "host_id": host_id,
                                     "email": email, "fp": pw_hash[:16],
                                     "exp": self._now() + self._ttl})

    # ── PASSWORD DIMENTICATA (C2 mega-audit 2026-07-20: prima era il LOCK-OUT ETERNO:
    #    nessun reset, email UNIQUE -> l'host che dimenticava la password perdeva
    #    annunci e payout per sempre, e nemmeno l'admin poteva aiutarlo) ──────────────
    def token_reset_password(self, email: Any) -> Optional[str]:
        """MAGIC-LINK firmato, 30 minuti, SINGLE-USE: dentro c'è l'impronta dell'hash
        ATTUALE -> appena la password cambia il link diventa carta straccia (e tutti i
        link precedenti con lui). None se l'email non esiste/non è attiva: il chiamante
        risponde comunque 200 (anti-enumerazione utenti)."""
        if not _email_valida(email):
            return None
        email_n = email.strip().lower()
        con = self._apri()
        try:
            r = con.execute("SELECT host_id, pw_hash, stato FROM host WHERE email=?",
                            (email_n,)).fetchone()
        finally:
            con.close()
        if r is None or r["stato"] != "attivo":
            return None
        return self._firma.codifica({"tipo": "host_pw_reset", "host_id": r["host_id"],
                                     "fp": r["pw_hash"][:16],
                                     "exp": self._now() + 1800})

    def reset_password(self, token: Any, nuova: Any) -> EsitoHost:
        """Applica il magic-link: firma valida + non scaduto + impronta che combacia
        con l'hash corrente (single-use) -> nuova password (stesse regole del registro).
        Ritorna un token di accesso fresco: l'host rientra subito."""
        dati = self._firma.decodifica(token)
        if not isinstance(dati, dict) or dati.get("tipo") != "host_pw_reset":
            return EsitoHost(False, errore="link_non_valido")
        exp = dati.get("exp")
        if not isinstance(exp, int) or isinstance(exp, bool) or exp < self._now():
            return EsitoHost(False, errore="link_scaduto")
        if not (isinstance(nuova, str) and len(nuova) >= 8):
            return EsitoHost(False, errore="password_troppo_corta")
        host_id = dati.get("host_id")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            r = con.execute("SELECT email, pw_hash, stato FROM host WHERE host_id=?",
                            (host_id,)).fetchone()
            if r is None or r["stato"] != "attivo" \
                    or r["pw_hash"][:16] != dati.get("fp"):
                con.execute("COMMIT")
                return EsitoHost(False, errore="link_non_valido")   # usato/revocato
            salt = secrets.token_bytes(16)
            nuovo = _hash_password(nuova, salt)
            con.execute("UPDATE host SET salt=?, pw_hash=? WHERE host_id=?",
                        (salt.hex(), nuovo, host_id))
            con.execute("COMMIT")
            return EsitoHost(True, host_id=host_id,
                             token=self._token(host_id, r["email"], nuovo))
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            logger.warning("reset password fallito (ISOLATO)", exc_info=True)
            return EsitoHost(False, errore="errore_interno")
        finally:
            con.close()

    def cambia_password(self, host_id: Any, vecchia: Any, nuova: Any) -> EsitoHost:
        """Rotazione volontaria (host loggato): vecchia verificata, nuova con le stesse
        regole. Invalida anche ogni magic-link in circolazione (cambia l'impronta)."""
        if not (isinstance(host_id, str) and host_id and isinstance(vecchia, str)):
            return EsitoHost(False, errore="credenziali_non_valide")
        if not (isinstance(nuova, str) and len(nuova) >= 8):
            return EsitoHost(False, errore="password_troppo_corta")
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            r = con.execute("SELECT email, salt, pw_hash, stato FROM host WHERE host_id=?",
                            (host_id,)).fetchone()
            if r is None or r["stato"] != "attivo":
                con.execute("COMMIT")
                return EsitoHost(False, errore="credenziali_non_valide")
            if not hmac.compare_digest(r["pw_hash"],
                                       _hash_password(vecchia, bytes.fromhex(r["salt"]))):
                con.execute("COMMIT")
                return EsitoHost(False, errore="credenziali_non_valide")
            salt = secrets.token_bytes(16)
            nuovo = _hash_password(nuova, salt)
            con.execute("UPDATE host SET salt=?, pw_hash=? WHERE host_id=?",
                        (salt.hex(), nuovo, host_id))
            con.execute("COMMIT")
            return EsitoHost(True, host_id=host_id,
                             token=self._token(host_id, r["email"], nuovo))
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            logger.warning("cambia password fallita (ISOLATA)", exc_info=True)
            return EsitoHost(False, errore="errore_interno")
        finally:
            con.close()

    def registra(self, email: Any, password: Any, *, accetta_termini: bool = False,
                 ragione_sociale: str = "", telefono: str = "", line_token: str = "",
                 wechat_webhook: str = "",
                 versione_termini: str = TERMINI_VERSIONE_CORRENTE) -> EsitoHost:
        """L'host crea il proprio account. Fail-closed su ogni requisito mancante."""
        if not accetta_termini:
            return EsitoHost(False, errore="termini_non_accettati")
        if not _email_valida(email):
            return EsitoHost(False, errore="email_non_valida")
        if not (isinstance(password, str) and len(password) >= 8):
            return EsitoHost(False, errore="password_troppo_corta")  # min 8
        telefono = normalizza_telefono(telefono)
        if telefono is None:
            return EsitoHost(False, errore="telefono_non_valido")
        email_n = email.strip().lower()
        salt = secrets.token_bytes(16)
        pw_hash = _hash_password(password, salt)
        host_id = "h_" + secrets.token_hex(8)
        con = self._apri()
        try:
            con.execute("BEGIN IMMEDIATE")
            esiste = con.execute("SELECT 1 FROM host WHERE email=?", (email_n,)).fetchone()
            if esiste is not None:
                con.execute("COMMIT")
                return EsitoHost(False, errore="email_gia_registrata")
            # Chi si era cancellato e torna con la sua email ritrova la data della PRIMA
            # iscrizione; host davvero nuovo -> oggi. Il telefono non basta: puo' essere di un
            # parente o dell'ufficio (voce 454).
            nato = self._prima_iscrizione(con, (email_n,)) or self._now()
            con.execute(
                "INSERT INTO host (host_id, email, salt, pw_hash, ragione_sociale, telefono, "
                "line_token, wechat_webhook, termini_versione, termini_ts, stato, creato_ts) "
                "VALUES (?,?,?,?,?,?,?,?,?,?, 'attivo', ?)",
                (host_id, email_n, salt.hex(), pw_hash, str(ragione_sociale or ""),
                 str(telefono or "").strip(), str(line_token or "").strip(),
                 str(wechat_webhook or "").strip(), str(versione_termini),
                 self._now(), nato))
            con.execute("COMMIT")
            return EsitoHost(True, host_id=host_id,
                             token=self._token(host_id, email_n, pw_hash))
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            logger.warning("registra host fallita (ISOLATA)", exc_info=True)
            return EsitoHost(False, errore="errore_interno")
        finally:
            con.close()

    def login(self, email: Any, password: Any) -> EsitoHost:
        """L'host rientra con email+password e riceve un token fresco."""
        if not _email_valida(email) or not isinstance(password, str):
            return EsitoHost(False, errore="credenziali_non_valide")
        email_n = email.strip().lower()
        con = self._apri()
        try:
            r = con.execute("SELECT host_id, salt, pw_hash, stato FROM host WHERE email=?",
                            (email_n,)).fetchone()
        finally:
            con.close()
        if r is None:
            return EsitoHost(False, errore="credenziali_non_valide")    # niente leak utenti
        if r["stato"] != "attivo":
            return EsitoHost(False, errore="account_sospeso")
        atteso = r["pw_hash"]
        calcolato = _hash_password(password, bytes.fromhex(r["salt"]))
        if not hmac.compare_digest(atteso, calcolato):
            return EsitoHost(False, errore="credenziali_non_valide")
        return EsitoHost(True, host_id=r["host_id"],
                         token=self._token(r["host_id"], email_n, atteso))

    def verifica_token(self, token: Any) -> Optional[str]:
        """Ritorna l'host_id se il token è firmato, è un host_token e non è scaduto;
        altrimenti None. Verifica anche che l'account esista e sia attivo, e che il
        gettone porti l'impronta della password ATTUALE (D3)."""
        dati = self._firma.decodifica(token)
        if not isinstance(dati, dict) or dati.get("tipo") != "host_token":
            return None
        exp = dati.get("exp")
        if not isinstance(exp, int) or isinstance(exp, bool) or exp < self._now():
            return None
        host_id = dati.get("host_id")
        if not (isinstance(host_id, str) and host_id):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT stato, pw_hash FROM host WHERE host_id=?",
                            (host_id,)).fetchone()
        finally:
            con.close()
        if r is None or r["stato"] != "attivo":
            return None
        if r["pw_hash"][:16] != dati.get("fp"):
            return None
        return host_id

    def info_host(self, host_id: Any) -> Optional[Dict[str, str]]:
        """Contatti dell'host per le notifiche di prenotazione (email + telefono).
        None se l'host non esiste. Usato da fase152 per avvisare l'host."""
        if not (isinstance(host_id, str) and host_id):
            return None
        con = self._apri()
        try:
            r = con.execute("SELECT email, telefono, line_token, wechat_webhook, "
                            "telegram_chat_id, stripe_account_id, ragione_sociale, "
                            "codice_fiscale, partita_iva, indirizzo_fiscale, paese, iban, "
                            "tipo_soggetto, data_nascita, "
                            "verifica_stato, verifica_note, verifica_ts, verifica_da, "
                            "stripe_customer_id, stripe_payment_method, "
                            "piva_vies_esito, piva_vies_ts, piva_vies_prova, piva_vies_nome "
                            "FROM host WHERE host_id=?",
                            (host_id,)).fetchone()
        finally:
            con.close()
        if r is None:
            return None
        g = lambda k: (r[k] if k in r.keys() and r[k] is not None else "")
        return {"email": r["email"] or "", "telefono": (r["telefono"] or ""),
                "line_token": (r["line_token"] or ""),
                "wechat_webhook": (r["wechat_webhook"] or ""),
                "telegram_chat_id": (r["telegram_chat_id"] or ""),
                "stripe_account_id": (r["stripe_account_id"] or ""),
                "ragione_sociale": (r["ragione_sociale"] or ""),
                "codice_fiscale": g("codice_fiscale"), "partita_iva": g("partita_iva"),
                "indirizzo_fiscale": g("indirizzo_fiscale"), "paese": g("paese"),
                "iban": g("iban"), "tipo_soggetto": g("tipo_soggetto"),
                "data_nascita": g("data_nascita"),
                "verifica_stato": g("verifica_stato"), "verifica_note": g("verifica_note"),
                "verifica_ts": g("verifica_ts"), "verifica_da": g("verifica_da"),
                "stripe_customer_id": g("stripe_customer_id"),
                "stripe_payment_method": g("stripe_payment_method"),
                "piva_vies_esito": g("piva_vies_esito"), "piva_vies_ts": g("piva_vies_ts"),
                "piva_vies_prova": g("piva_vies_prova"), "piva_vies_nome": g("piva_vies_nome")}

    def registra_verifica_piva(self, host_id: Any, partita_iva: Any, esito: Any,
                               prova: Any = "", nome: Any = "") -> bool:
        """Scrive l'esito del VIES (D23) SOLO se la partita IVA verificata e' ancora quella
        dell'host: una risposta arrivata dopo un cambio di numero non vale per il nuovo.
        «errore» (il VIES non ha risposto) non copre un «valida» dello stesso numero: un host in
        regola che risalva i suoi dati perdeva l'incasso online (voce 316). In quel caso torna
        False: non ha scritto niente."""
        # l'host si cerca nell'UPDATE (host e numero devono coincidere): qui solo cio' che
        # l'UPDATE non puo' controllare da se'
        if esito not in ("valida", "non_valida", "errore", "non_verificabile") \
                or not isinstance(partita_iva, str) or not partita_iva.strip():
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    "UPDATE host SET piva_vies_esito=?, piva_vies_ts=?, piva_vies_prova=?, "
                    "piva_vies_nome=? WHERE host_id=? AND partita_iva=? "
                    "AND NOT (?='errore' AND piva_vies_esito='valida')",
                    (esito, str(int(self._now())), str(prova or "")[:64],
                     str(nome or "")[:200], host_id, partita_iva.strip()[:200], esito))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("registra_verifica_piva fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    # ── DATI FISCALI (DAC7): raccolta + audit di conformita' ────────────────
    CAMPI_FISCALI = ("codice_fiscale", "partita_iva", "indirizzo_fiscale", "paese",
                     "iban", "tipo_soggetto", "data_nascita")

    def imposta_dati_fiscali(self, host_id: Any, dati: Dict[str, Any]) -> bool:
        """Salva/aggiorna i dati fiscali dell'host (per DAC7). Scrive SOLO i campi forniti
        e non vuoti; validazione minima (lunghezze). Blindato."""
        if not (isinstance(host_id, str) and host_id and isinstance(dati, dict)):
            return False
        set_cols, par = [], []
        for c in self.CAMPI_FISCALI:
            v = dati.get(c)
            if isinstance(v, str) and v.strip():
                set_cols.append("%s=?" % c)
                par.append(v.strip()[:200])
        if not set_cols:
            return False
        if "partita_iva=?" in set_cols:
            # D23: un numero NUOVO non eredita la verifica del vecchio (SQLite valuta ogni
            # espressione sulla riga di PRIMA dell'aggiornamento: il confronto e' col vecchio)
            nuova = par[set_cols.index("partita_iva=?")]
            for c in ("piva_vies_esito", "piva_vies_ts", "piva_vies_prova", "piva_vies_nome"):
                set_cols.append("%s=CASE WHEN partita_iva=? THEN %s ELSE '' END" % (c, c))
                par.append(nuova)
        par.append(host_id)
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE host SET %s WHERE host_id=?" % ", ".join(set_cols),
                                  par)
            scritti = bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_dati_fiscali fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()
        # Ora la persona si riconosce anche da qui: se i suoi giorni sono gia' partiti si
        # riguarda la sua storia. Se non lo sono, li fara' partire la prima casa online.
        if scritti and self.lancio_di(host_id)["inizio_ts"]:
            self.prima_casa_online(host_id)
        return scritti

    def elenco_host(self, *, limit: int = 5000) -> List[Dict[str, str]]:
        """Tutti gli host con i campi identita'+fiscali, per l'audit di conformita' DAC7.
        Read-only. NON include password/salt."""
        lim = limit if isinstance(limit, int) and 0 < limit <= 100000 else 5000
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT host_id, email, ragione_sociale, stato, codice_fiscale, "
                "partita_iva, indirizzo_fiscale, paese, iban, tipo_soggetto, "
                "stripe_account_id, verifica_stato, piva_vies_esito, piva_vies_prova "
                "FROM host ORDER BY creato_ts LIMIT ?", (lim,)).fetchall()
        finally:
            con.close()
        out = []
        for r in righe:
            g = lambda k: (r[k] if k in r.keys() and r[k] is not None else "")
            out.append({"host_id": r["host_id"], "email": r["email"] or "",
                        "ragione_sociale": r["ragione_sociale"] or "", "stato": r["stato"],
                        "codice_fiscale": g("codice_fiscale"), "partita_iva": g("partita_iva"),
                        "indirizzo_fiscale": g("indirizzo_fiscale"), "paese": g("paese"),
                        "iban": g("iban"), "tipo_soggetto": g("tipo_soggetto"),
                        "stripe_account_id": g("stripe_account_id"),
                        "verifica_stato": g("verifica_stato"),
                        "piva_vies_esito": g("piva_vies_esito"),
                        "piva_vies_prova": g("piva_vies_prova")})
        return out

    def imposta_verifica(self, host_id: Any, stato: Any, *, note: str = "",
                         da: str = "") -> bool:
        """VERIFICA HOST (Incr.10): il super-admin marca lo stato di verifica manuale.
        stato: '' (non verificato) | 'verificato' | 'revocato'. Audit nei campi stessi
        (note, chi, quando); la storia completa vive nei log persistenti."""
        if not (isinstance(host_id, str) and host_id):
            return False
        if stato not in ("", "verificato", "revocato"):
            return False
        import time as _t
        con = self._apri()
        try:
            with con:
                cur = con.execute(
                    "UPDATE host SET verifica_stato=?, verifica_note=?, verifica_ts=?, "
                    "verifica_da=? WHERE host_id=?",
                    (stato, str(note or "")[:300], str(int(_t.time())),
                     str(da or "")[:120], host_id))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_verifica fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def cerca_host(self, termine: Any, *, limit: int = 10, offset: int = 0
                   ) -> Dict[str, Any]:
        """RICERCA OPERATIVA (Field, Incremento 7): host per id / email / ragione sociale
        (LIKE case-insensitive, wildcard dell'utente NEUTRALIZZATE). Read-only, SOLO campi
        operativi: MAI dati fiscali (CF/P.IVA/IBAN restano al Bunker/DAC7).
        Ritorna {'host': [...], 'totale': n}."""
        if not (isinstance(termine, str) and len(termine.strip()) >= 2):
            return {"host": [], "totale": 0}
        lim = limit if isinstance(limit, int) and 0 < limit <= 50 else 10
        off = offset if isinstance(offset, int) and 0 <= offset <= 10 ** 6 else 0
        # escape di % e _ : il termine e' TESTO, mai pattern
        t = termine.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = "%" + t + "%"
        where = ("WHERE host_id LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\' "
                 "OR ragione_sociale LIKE ? ESCAPE '\\'")
        con = self._apri()
        try:
            tot = con.execute("SELECT COUNT(*) FROM host " + where,
                              (like, like, like)).fetchone()[0]
            righe = con.execute(
                "SELECT host_id, email, ragione_sociale, stato FROM host " + where +
                " ORDER BY creato_ts LIMIT ? OFFSET ?",
                (like, like, like, lim, off)).fetchall()
        except Exception:
            logger.warning("cerca_host fallita (ISOLATA)", exc_info=True)
            return {"host": [], "totale": 0}
        finally:
            con.close()
        return {"host": [{"host_id": r["host_id"], "email": r["email"] or "",
                          "ragione_sociale": r["ragione_sociale"] or "",
                          "stato": r["stato"]} for r in righe],
                "totale": int(tot)}

    def imposta_stripe_account(self, host_id: Any, account_id: Any) -> bool:
        """Collega il conto Stripe Connect dell'host (per i bonifici automatici)."""
        if not (isinstance(host_id, str) and host_id):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE host SET stripe_account_id=? WHERE host_id=?",
                                  (str(account_id or ""), host_id))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_stripe_account fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def imposta_carta(self, host_id: Any, customer_id: Any, payment_method: Any) -> bool:
        """SCATTO ③ (fase183): salva gli id opachi Stripe della carta host (customer + pm).
        Nessuna PII carta (numero/scadenza) transita o si archivia da noi."""
        if not (isinstance(host_id, str) and host_id):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE host SET stripe_customer_id=?, "
                                  "stripe_payment_method=? WHERE host_id=?",
                                  (str(customer_id or ""), str(payment_method or ""), host_id))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_carta fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def imposta_telegram_chat(self, host_id: Any, chat_id: Any) -> bool:
        """Collega (o scollega, con chat_id vuoto) il Telegram dell'host per gli avvisi."""
        if not (isinstance(host_id, str) and host_id):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE host SET telegram_chat_id=? WHERE host_id=?",
                                  (str(chat_id or ""), host_id))
            return bool(cur.rowcount)
        except Exception:
            logger.warning("imposta_telegram_chat fallita (ISOLATA)", exc_info=True)
            return False
        finally:
            con.close()

    def cancella_host(self, host_id: Any) -> int:
        """CANCELLAZIONE TOTALE dell'account host (diritto all'oblio / pulizia).

        ⛔ SOVRASCRIVE, e qui piu' che altrove: questa riga porta email, telefono, ragione
        sociale, l'impronta della password col suo sale, i gettoni di messaggistica e
        l'identificativo del conto di pagamento. Un `DELETE` normale di SQLite marca lo
        spazio come riutilizzabile e LASCIA il contenuto nelle pagine libere: la riga non si
        interroga piu' e il testo si rilegge con un editor esadecimale. Misurato il
        2026-09-12 percorrendo il giro intero dell'oblio (`collaudi/esame_oblio.py`): dopo
        una cancellazione riuscita l'email della persona era ancora nei byte del file.
        ⚠️ LIMITE: in `journal_mode=WAL` tracce possono restare nel file `-wal` finche' non
        viene riassorbito, e il pragma non le raggiunge."""
        if not (isinstance(host_id, str) and host_id):
            return 0
        con = self._apri()
        try:
            try:
                con.execute("PRAGMA secure_delete=ON")
            except sqlite3.Error:
                logger.warning("secure_delete non applicabile su questo database")
            with con:
                self._lascia_il_posto(con, host_id)
                con.execute("DELETE FROM lancio_host WHERE host_id=?", (host_id,))
                cur = con.execute("DELETE FROM host WHERE host_id=?", (host_id,))
            return cur.rowcount if (cur.rowcount and cur.rowcount > 0) else 0
        finally:
            con.close()

    def esiste_host(self, host_id: Any) -> bool:
        if not (isinstance(host_id, str) and host_id):
            return False
        con = self._apri()
        try:
            r = con.execute("SELECT 1 FROM host WHERE host_id=?", (host_id,)).fetchone()
            return r is not None
        finally:
            con.close()

    def imposta_stato(self, host_id: str, stato: str) -> bool:
        if stato not in ("attivo", "sospeso"):
            return False
        con = self._apri()
        try:
            with con:
                cur = con.execute("UPDATE host SET stato=? WHERE host_id=?",
                                  (stato, str(host_id)))
            return cur.rowcount > 0
        finally:
            con.close()

    def conta_host(self) -> int:
        """Quanti host censiti (per metriche e DAC7)."""
        con = self._apri()
        try:
            r = con.execute("SELECT COUNT(*) FROM host").fetchone()
            return int(r[0]) if r else 0
        except Exception:
            logger.warning("conta_host fallita (ISOLATA -> 0)", exc_info=True)
            return 0
        finally:
            con.close()

    def numero_host(self, host_id: str) -> int:
        """Ordinale 1-based dell'host per ordine di registrazione (creato_ts, host_id).
        0 se l'host non esiste. Solo per metriche: la tariffa NON dipende dall'ordine
        (la leva è la rampa temporale di lancio, non l'ordinale)."""
        con = self._apri()
        try:
            row = con.execute("SELECT creato_ts FROM host WHERE host_id=?",
                              (str(host_id),)).fetchone()
            if not row:
                return 0
            ts = row[0]
            n = con.execute(
                "SELECT COUNT(*) FROM host WHERE creato_ts < ? "
                "OR (creato_ts = ? AND host_id <= ?)",
                (ts, ts, str(host_id))).fetchone()
            return int(n[0]) if n else 0
        except Exception:
            logger.warning("numero_host fallita (ISOLATA -> 0)", exc_info=True)
            return 0
        finally:
            con.close()

    def anzianita_host(self, *, limit: int = 2000, ora_ts: Any = None
                       ) -> List[Dict[str, Any]]:
        """Anagrafica minima + stato di LANCIO di ogni host, in UNA query (per la vista
        scaglioni del super-admin). Ritorna host_id, email, ragione sociale, stato, `creato_ts`
        e gli stessi campi di `lancio_di` (giorni dalla prima casa online, posto, regione,
        inizio). NON calcola tariffe: quelle le decide fase98 (fonte unica).
        Read-only, nessun dato sensibile (niente IBAN/CF/password)."""
        ora = ora_ts if isinstance(ora_ts, int) and not isinstance(ora_ts, bool) else self._now()
        lim = limit if isinstance(limit, int) and not isinstance(limit, bool) \
            and 0 < limit <= 20000 else 2000
        con = self._apri()
        try:
            righe = con.execute(
                "SELECT h.host_id, h.email, h.ragione_sociale, h.stato, h.creato_ts, "
                "l.inizio_ts, l.regione, l.posto FROM host h "
                "LEFT JOIN lancio_host l ON l.host_id=h.host_id "
                "ORDER BY h.creato_ts LIMIT ?", (lim,)).fetchall()
        except Exception:
            logger.warning("anzianita_host fallita (ISOLATA)", exc_info=True)
            return []
        finally:
            con.close()
        out: List[Dict[str, Any]] = []
        for r in righe:
            ts = r["creato_ts"] if isinstance(r["creato_ts"], int) else None
            out.append({"host_id": r["host_id"], "email": r["email"] or "",
                        "ragione_sociale": r["ragione_sociale"] or "",
                        "stato": r["stato"], "creato_ts": ts, **self._stato_lancio(r, ora)})
        return out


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


def crea_registro_host(percorso: str, segreto: bytes, *,
                       orologio: Optional[Callable[[], int]] = None,
                       ttl_token: int = TTL_TOKEN_DEFAULT) -> RegistroHost:
    firma = FirmaQuote(segreto)
    if percorso == ":memory:":
        con = sqlite3.connect(":memory:", check_same_thread=False)
        return RegistroHost(lambda: _ConnCondivisa(con), firma, orologio=orologio,
                            ttl_token=ttl_token)
    return RegistroHost(lambda: sqlite3.connect(percorso, timeout=30), firma, orologio=orologio,
                        ttl_token=ttl_token)
