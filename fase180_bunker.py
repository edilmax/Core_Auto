"""
CORE_AUTO - Fase 180: BUNKER (super-admin) — autenticazione a 2 fattori + sessione.

Separazione dei privilegi "Bunker & Field": il FIELD (chiave admin) vede e assiste;
il BUNKER decide e distrugge (rimborsi, cancellazioni, integrita' sistema). Per entrare
nel Bunker non basta la chiave admin: serve un SECONDO fattore (TOTP, Google Authenticator)
e si ottiene una SESSIONE firmata a scadenza stretta (15 min) LEGATA ALL'IP.

Tutto in STDLIB (zero dipendenze, come il resto del progetto — niente Flask/pyotp):
  - TOTP RFC 6238 (HMAC-SHA1, 6 cifre, 30s, finestra +-1 per il drift dell'orologio);
  - sessione = token HMAC firmato (riusa FirmaQuote fase59): payload {k, exp, ip, nonce};
  - BREAK-GLASS: se perdi l'authenticator, un codice d'emergenza da env fa entrare LO
    STESSO (loggato in modo CRITICO): mai chiudersi fuori dal proprio sistema dei soldi.

PURO/testabile (orologio iniettabile). Nessuno stato su disco: il segreto TOTP e' in env
(BUNKER_TOTP_SECRET, sul VPS, mai in git). La sessione e' auto-scadente e vale solo se e'
nell'elenco delle sessioni APERTE, tenuto in memoria (dal 21/12, voci 286-288): «Esci» dallo
stesso indirizzo della sessione le chiude tutte, e un riavvio anche (dopo ogni deploy si rientra).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import threading
import time
from typing import Any, Callable, Dict, Optional

DURATA_SESSIONE_SEC = 15 * 60      # scadenza stringente (policy fondatore)
_PASSO = 30                        # step TOTP standard (Google Authenticator)
_CIFRE = 6


# ── TOTP (RFC 6238), stdlib pura ────────────────────────────────────────────
def genera_segreto() -> str:
    """Nuovo segreto TOTP base32 (160 bit) da dare UNA volta al super-admin."""
    import os
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def otpauth_uri(segreto: str, *, account: str = "super-admin",
                issuer: str = "BookinVIP") -> str:
    """URI otpauth:// da scansionare con Google Authenticator (o da rendere in QR)."""
    from urllib.parse import quote
    label = quote("%s:%s" % (issuer, account))
    return ("otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=%d&period=%d"
            % (label, segreto, quote(issuer), _CIFRE, _PASSO))


def _codice_at(segreto: str, contatore: int) -> str:
    key = base64.b32decode(segreto.strip().upper() + "=" * (-len(segreto.strip()) % 8))
    mac = hmac.new(key, struct.pack(">Q", contatore), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    val = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(val % (10 ** _CIFRE)).zfill(_CIFRE)


def verifica_totp(segreto: str, codice: Any, *, ora: Optional[float] = None,
                  finestra: int = 1) -> bool:
    """True se `codice` e' valido ora (con drift +-`finestra` passi da 30s). Confronto
    a tempo costante su ogni candidato -> niente timing oracle."""
    if not (isinstance(segreto, str) and segreto and isinstance(codice, str)):
        return False
    c = codice.strip()
    if len(c) != _CIFRE or not (c.isascii() and c.isdigit()):   # isdigit() da solo accetta anche le cifre arabe (voce 301)
        return False
    t = int((ora if ora is not None else time.time()) // _PASSO)
    valido = False
    for d in range(-finestra, finestra + 1):
        try:
            atteso = _codice_at(segreto, t + d)
        except Exception:
            return False
        if hmac.compare_digest(atteso, c):
            valido = True         # NON break: confronto tutti i candidati (tempo costante)
    return valido


class Bunker:
    """Guardiano del super-admin: verifica 2FA e rilascia/valida la sessione blindata."""

    def __init__(self, firma: Any, *, totp_secret: str = "", password: str = "",
                 break_glass: str = "",
                 orologio: Optional[Callable[[], float]] = None) -> None:
        self._firma = firma                  # FirmaQuote (fase59): sign/verify HMAC
        self._totp = (totp_secret or "").strip()
        self._password = (password or "").strip()   # 2° fattore "qualcosa che SAI" (super-admin pw)
        self._break = (break_glass or "").strip()   # codice d'emergenza (loggato CRITICO)
        self._now = orologio or time.time
        # nonce -> exp delle sessioni APERTE: vale solo una sessione nata in questo processo e non
        # chiusa da un «Esci» (21/12, voci 286-288; prima era la lista dei revocati, persa a ogni
        # riavvio). Il lucchetto: il server serve piu' richieste insieme.
        self._vive: Dict[str, int] = {}
        # nonce -> exp delle CHIUSE da un «Esci», fino alla scadenza, e il secondo di nascita di questo
        # processo: servono solo a dare il NOME giusto a un rifiuto (`valida_sessione`), mai a far entrare.
        self._chiuse: Dict[str, int] = {}
        self._nato = int(self._now())
        self._lucchetto = threading.Lock()

    @property
    def configurato(self) -> bool:
        return bool(self._firma) and bool(self._totp or self._password or self._break)

    def verifica_secondo_fattore(self, codice: Any) -> str:
        """Ritorna il 2° fattore riconosciuto: 'totp' (telefono) | 'password' (super-admin
        pw) | 'break_glass' (emergenza, loggato CRITICO) | '' (fallito). Confronto a tempo
        costante. Onesta': totp = 2FA vera (qualcosa che HAI); password/break_glass = 2°
        segreto (qualcosa che SAI) -> muro doppio, non 2FA piena finche' non usi il telefono."""
        c = codice.strip() if isinstance(codice, str) else ""
        if verifica_totp(self._totp, c, ora=self._now()):
            return "totp"
        # ⛔ SI CONFRONTANO I BYTE, NON LE STRINGHE (riparato il 2026-08-02).
        # `hmac.compare_digest` su stringhe accetta SOLO ASCII: con un carattere accentato
        # SOLLEVA TypeError invece di rispondere «diverso». Difetto VIVO, non un mutante:
        # `POST /api/bunker/login {"codice": "abcdéf"}` rispondeva **HTTP 500** invece di
        # 403, cioe' la porta dell'amministrazione diceva «mi hai rotto qualcosa» invece di
        # «ti ho respinto» -- informazione che a chi bussa non va data -- e riempiva il
        # registro di tracce a ogni tentativo. Nessuno dei 5303 test lo vedeva.
        # ⚠️ NON si risolve rifiutando il non-ASCII: una password legittima PUO' avere
        #    accenti, e la bloccheremmo. Codificando in UTF-8 il confronto resta a tempo
        #    costante e funziona con qualunque carattere.
        cb = c.encode("utf-8")
        if self._password and c and hmac.compare_digest(cb, self._password.encode("utf-8")):
            return "password"
        if self._break and c and hmac.compare_digest(cb, self._break.encode("utf-8")):
            return "break_glass"
        return ""

    def crea_sessione(self, ip: str) -> Optional[str]:
        """Token di sessione firmato, auto-scadente (15 min), LEGATO all'IP."""
        if self._firma is None:
            return None
        ora = int(self._now())
        payload = {"k": "bunker", "exp": ora + DURATA_SESSIONE_SEC,
                   "ip": str(ip or ""), "iat": ora,
                   # casuale, non indirizzo + secondo: due ingressi dalla stessa rete nello stesso secondo erano la
                   # STESSA sessione (21/12; OWASP Session Management Cheat Sheet)
                   "nonce": secrets.token_hex(16)}
        try:
            tok = self._firma.codifica(payload)
        except Exception:
            return None
        with self._lucchetto:
            for elenco in (self._vive, self._chiuse):                  # via le scadute: gli elenchi non crescono
                for n in [n for n, e in elenco.items() if e <= ora]:
                    del elenco[n]
            self._vive[payload["nonce"]] = payload["exp"]
        return tok

    def valida_sessione(self, token: Any, ip: str) -> Dict[str, Any]:
        """{'ok':bool, 'motivo':...}. Sessione valida = firma intatta + k=='bunker' +
        non scaduta + IP COINCIDENTE (un token rubato e riusato da un altro IP e' negato)."""
        if self._firma is None:
            return {"ok": False, "motivo": "bunker_non_configurato"}
        dati = self._firma.decodifica(token) if token else None
        if not isinstance(dati, dict) or dati.get("k") != "bunker" or type(dati.get("exp")) is not int:
            return {"ok": False, "motivo": "sessione_assente_o_manomessa"}
        if int(dati.get("exp", 0)) <= int(self._now()):
            return {"ok": False, "motivo": "sessione_scaduta"}
        if str(dati.get("ip", "")) != str(ip or ""):
            return {"ok": False, "motivo": "ip_non_coincidente"}
        with self._lucchetto:
            aperta = dati.get("nonce") in self._vive
            chiusa = dati.get("nonce") in self._chiuse
        if not aperta:
            falsa = not chiusa and self._non_nostra(dati)
            return {"ok": False, "motivo": "sessione_mai_emessa" if falsa else "sessione_revocata"}
        return {"ok": True, "iat": dati.get("iat"), "exp": dati.get("exp")}

    def _non_nostra(self, dati: Dict[str, Any]) -> bool:
        """Una sessione non aperta e non chiusa da un «Esci» puo' essere solo nata prima di un riavvio (la
        scheda rimasta aperta). Se non lo e', non l'ha creata nessun ingresso: qualcuno ha la chiave della
        firma (22/12, /code-review). Limite: chi la falsifica datandola prima dell'avvio passa per una
        scheda vecchia, ma solo nei primi 15 minuti del processo e senza entrare."""
        iat, exp = dati.get("iat"), dati.get("exp")
        if type(iat) is not int or type(exp) is not int:       # `crea_sessione` scrive sempre interi
            return True
        return exp > int(self._now()) and (iat > self._nato or exp - iat > DURATA_SESSIONE_SEC)

    def revoca(self, token: Any, ip: Optional[str] = None) -> str:
        """LOGOUT SERVER-SIDE: «Esci» da una sessione APERTA, dallo STESSO indirizzo della
        sessione, chiude subito TUTTE le sessioni del bunker (21/12, voci 286-288: una scheda che
        butta la sua sessione senza dirlo al server, o un «Esci» non riuscito, la lasciavano viva
        fino alla scadenza). Da un altro indirizzo, o senza indirizzo, chiude SOLO quella (22/12,
        errore A della /code-review: con una sessione rubata, chi l'aveva rubata buttava fuori
        tutti): chi puo' usare la sessione puo' chiudere tutto, chi non puo' usarla puo' solo
        spegnerla. L'indirizzo si confronta come in `valida_sessione`. Un token gia' chiuso o
        scaduto non chiude niente (chi e' entrato dopo resta dentro): e' morto.
        Risponde cosa ha chiuso (22/12, perche' il registro dell'«Esci» lo possa dire): "tutte",
        "una" (sessione VIVA chiusa da chi non e' al suo indirizzo: il caso da allarme),
        "mai_emessa" (`_non_nostra`: da allarme anche questa), "gia_chiusa" (anche scaduta), "gia_una"
        (gia' chiusa, chiesta da un altro indirizzo, e qualche altra e' ancora aperta: chi riprova perche'
        la risposta «una» si e' persa per strada lo deve sapere; 23/12, voce 296), oppure "" (falso) se
        il token non e' una sessione del bunker."""
        if self._firma is None:
            return ""
        dati = self._firma.decodifica(token) if token else None
        if not isinstance(dati, dict) or dati.get("k") != "bunker" or not dati.get("nonce"):
            return ""
        ora = int(self._now())
        stesso_ip = ip is not None and str(dati.get("ip", "")) == str(ip or "")
        with self._lucchetto:
            if self._vive.get(dati["nonce"], 0) > ora:
                if stesso_ip:
                    self._chiuse.update(self._vive)
                    self._vive.clear()
                    return "tutte"
                self._chiuse[dati["nonce"]] = self._vive.pop(dati["nonce"])
                return "una"
            chiusa = dati["nonce"] in self._chiuse
            altre = any(e > ora for e in self._vive.values())
        if not chiusa and self._non_nostra(dati):
            return "mai_emessa"
        return "gia_una" if altre and not stesso_ip else "gia_chiusa"


def crea_bunker(firma: Any, *, totp_secret: str = "", password: str = "",
                break_glass: str = "", orologio: Any = None) -> Bunker:
    return Bunker(firma, totp_secret=totp_secret, password=password,
                  break_glass=break_glass, orologio=orologio)


if __name__ == "__main__":   # pragma: no cover — helper di enrollment per il fondatore
    import sys
    seg = sys.argv[1] if len(sys.argv) > 1 else genera_segreto()
    print("BUNKER_TOTP_SECRET=%s" % seg)
    print("Scansiona questo con Google Authenticator:")
    print(otpauth_uri(seg))
