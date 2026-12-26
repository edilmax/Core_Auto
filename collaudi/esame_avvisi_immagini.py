"""L'ESAME DELLA CASELLA «OGNI IMMAGINE PRESA DA FUORI ... FASCIA VULNERABLE» — blocco 3.

    python collaudi/esame_avvisi_immagini.py               misura e MOSTRA (cosi' gira in CI)
    python collaudi/esame_avvisi_immagini.py --scrivi      misura e SCRIVE la casella (anche falsa)
    python collaudi/esame_avvisi_immagini.py --autoprova   si vede gridare e tacere (D18 punto 2)

Uscita: 0 nessuna falla con la riparazione pronta · 1 ce n'e' almeno una · 2 non ha guardato
(rete, fonte cambiata, controprova fallita): il 2 NON e' un verde.

⛔ IL TESTO DELLA CASELLA NON SI RICOPIA: si cerca in `piano.py` per contenuto, UNA volta sola.

PERCHE' ESISTE (24/11/2026). In produzione girava nginx 1.31.8 sei giorni dopo la 1.31.9, che
ripara falle «major» sulla nostra strada; Dependabot taceva per la sua attesa di tre giorni e
nessuna macchina leggeva gli avvisi. Questa macchina li legge OGNI NOTTE (job `avvisi` della
CI) e il rosso arriva su Telegram dal guardiano del VPS, che legge i controlli di master.

COSA MISURA. Le immagini prese da fuori si leggono dal compose di produzione e dal Dockerfile
dell'app (una nuova, non coperta, ferma l'esame), e si aprono DAL REGISTRO per impronta, senza
docker: ogni manifesto, configurazione e strato si ricontrolla col suo sha256. Tre fronti:
  1. NGINX  — nginx.org/en/security_advisories.html: la versione e' vulnerabile se sta in una
     fascia «Vulnerable» e nessun «X+» dello STESSO ramo (o del ramo piu' nuovo) la copre.
  2. PYTHON — l'archivio della PSF (github.com/psf/advisory-database) scrive COMMIT riparatori,
     non versioni: si chiede a OSV.dev per il commit del tag (`git ls-remote`, il commit vero
     `^{}`, non l'oggetto del tag annotato, che risponde sempre vuoto).
  3. ALPINE — i pacchetti di sistema dentro l'immagine di nginx (lib/apk/db/installed, letto
     dagli strati), chiesti a OSV.dev nell'ecosistema del suo ramo (Alpine:vX.Y). Rossa una
     falla CON riparazione pubblicata; quelle senza riparazione si stampano e non fanno rosso
     (un allarme sempre acceso si spegne, e allora non serve piu').
  E che il job notturno esista, giri tutti i giorni ed esegua QUESTO esame senza scappatoie.

⛔ CONTROPROVE A OGNI GIRO, sulle fonti vere: nginx 1.31.8, Python 3.11.0 e openssl 3.5.0-r0
   DEVONO risultare vulnerabili. Il 24/11 un primo conteggio a mano aveva scritto «1 avviso»
   per la 3.11.18: era la risposta vuota `{}` contata come un avviso (S1). Senza controprova,
   una fonte muta o un parser rotto direbbero «zero falle» senza aver guardato niente.
"""
import hashlib
import html
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
for _p in (RADICE, QUI):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from piano import BLOCCHI  # noqa: E402
import scheda  # noqa: E402

BLOCCO = 3
SEGNALE = "ogni immagine presa da fuori che il server esegue"
COMANDO = "python collaudi/esame_avvisi_immagini.py --scrivi"
CI = os.path.join(RADICE, ".github", "workflows", "ci.yml")
COMPOSE = os.path.join(RADICE, "docker-compose.casavip.yml")
DOCKERFILE = os.path.join(RADICE, "Dockerfile.casavip")
JOB_CI = "avvisi"
PASSO_CI = "python collaudi/esame_avvisi_immagini.py"
CONDIZIONE_JOB = "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
IMMAGINE_COSTRUITA = "casavip-app"        # la costruiamo noi da DOCKERFILE: si guarda la sua base
# Il VPS e' x86_64 (misurato il 24/11 con `uname -m`): dall'indice multi-piattaforma si apre
# solo il manifesto linux/amd64, quello che il server scarica davvero.
PIATTAFORMA = ("linux", "amd64")
FONTE_NGINX = "https://nginx.org/en/security_advisories.html"
OSV = "https://api.osv.dev/v1"
CPYTHON_GIT = "https://github.com/python/cpython"
REGISTRO = "https://registry-1.docker.io/v2"
CONTROPROVA_NGINX = "1.31.8"              # 11 falle riparate dalla 1.31.9 (18/11/2026)
CONTROPROVA_PYTHON = "3.11.0"             # 39 avvisi PSF misurati il 24/11
CONTROPROVA_ALPINE = ("openssl", "3.5.0-r0")
MINIMO_AVVISI_NGINX = 70                  # 79 il 24/11: meno di cosi' = pagina cambiata
TETTO_BYTE = 200 * 1024 * 1024
_RE_NGINX = re.compile(r"^nginx:(?P<ver>\d+\.\d+\.\d+)-alpine@(?P<dig>sha256:[0-9a-f]{64})$")
_RE_PYTHON = re.compile(r"^FROM\s+python:(?P<ramo>\d+\.\d+)-slim@(?P<dig>sha256:[0-9a-f]{64})\s*$")
# I pacchetti che l'immagine ufficiale prende dal repository di nginx.org, non da Alpine: li
# giudica il fronte 1, e chiesti ad Alpine sarebbero confrontati col nginx di un altro progetto.
_RE_PACCHETTO_NGINX_ORG = re.compile(r"^nginx(-module-[a-z0-9-]+)?$")

# ⛔ LE ECCEZIONI PORTANO LA LORO PROVA, RIMISURATA A OGNI GIRO, E SCADONO DA SOLE.
#    Un avviso con la riparazione pronta resta rosso, salvo che qui sotto ci sia: (1) il
#    motivo, (2) la PROVA, in una di due forme: (a) zlib, `file` + `simboli_assenti`: i nomi del
#    codice difettoso che devono MANCARE dalla libreria (il codice non e' compilato); (b) dal
#    26/11 `prove`: piu' file, tutti da reggere, per dire «la libreria c'e' intera ma nginx non
#    la carica» -- qui il codice difettoso C'E'. Un file non trovato non e' una prova: e' rosso.
#    (3) una scadenza, passata la quale torna rosso anche se la prova regge. Un elenco di
#    eccezioni senza prova e' un interruttore per spegnere l'allarme: questo non lo e'.
ECCEZIONI = {
    # 24/11/2026. CVE-2026-4738 e' una falla di gdal nel codice «contrib/infback9» di zlib
    # (inftree9.c); Alpine l'ha attribuita al pacchetto zlib e la «ripara» con la 1.4-r0.
    # Misurato quel giorno sull'immagine nginx:1.31.10-alpine (sha256:aceb952b...): la
    # libz.so.1.3.2 contiene `inflateBack` ma NON `inflateBack9`, la funzione PUBBLICA di
    # contrib/infback9 (se il codice fosse compilato, il nome sarebbe esportato e visibile
    # anche in una libreria senza simboli di debug). Vale solo per zlib 1.3.2-r1 e scade in
    # 30 giorni: o nginx pubblica un'immagine con zlib nuova, o si rimisura.
    # RIMISURATA IL 25/12/2026 (era scaduta il 24, giro notturno 51770056463 rosso): l'immagine del compose (05bbdd39)
    # e la nginx:1.31.11-alpine piu' nuova (sha256:25a0ee12..., 14/12) hanno ancora zlib 1.3.2-r1 e busybox 1.37.0-r31;
    # la prova regge (`inflateBack9` manca). Rinnovate quel giorno anche le voci di busybox qui sotto, stessa misura.
    ("zlib", "ALPINE-CVE-2026-4738"): {
        "motivo": "il codice difettoso (contrib/infback9) non e' compilato nella libz dell'immagine",
        "versione": "1.3.2-r1",
        "file": "usr/lib/libz.so.",
        "simboli_assenti": ("inflateBack9",),
        "dal": "2026-12-25",
        "scadenza": "2027-01-24",
    },
}

# 26/11/2026. expat e libxml2: falle con la riparazione pronta in Alpine 3.24, ma nessuna immagine nginx ufficiale le
# ha ancora (misurato quel giorno su nginx:1.31.10-alpine, mainline-alpine e stable-alpine: libexpat 2.10.0-r0,
# libxml2 2.13.9-r3). Qui il codice difettoso C'E' (le librerie sono intere): lo schema di zlib non basta. La prova e'
# che nginx NON LE CARICA: il programma (/usr/sbin/nginx e nginx-debug) non e' legato a nessuna di loro -- le usano
# solo i moduli dinamici image_filter, xslt e js e i programmi fc-*, njs, xsltproc -- e il nginx.conf dell'immagine
# non carica moduli (load_module si scrive solo li', non in conf.d). Misurato anche sul processo vivo il 26/11: 25
# librerie in memoria, nessuna di queste. Le falle chiedono tutte che la libreria legga un XML scelto da chi attacca
# (una riguarda il programma xmlwf, che nell'immagine non c'e'). UNA VOCE PER FALLA, apposta: una falla nuova di
# queste librerie torna rossa, e qualcuno legge cosa dice prima di aggiungerla.
# Le revisioni del 26/11 (code-review, caccia agli errori silenziosi, revisione differenziale) l'hanno stretta: il
# programma col nome ESATTO e un nome che deve esserci (libssl: un file letto vuoto non prova niente), le librerie
# che nginx chiede (libssl, libcrypto, libpcre2-8, libz: nemmeno loro nominano queste), nginx.conf senza
# load_module, senza la cartella dei moduli e senza `include` PRIMA del blocco http (fuori da http un include
# porterebbe file dove load_module e' ammesso). E il contesto fuori dall'immagine: `contesto_nginx` (compose e
# avvio dell'immagine), voluto da ogni voce con "contesto_nginx".
_NOMI_VIETATI = ("libexpat", "libxml2", "libxslt", "libexslt", "libgd", "libfontconfig")
# nginx.conf dell'immagine senza moduli caricati: vale per expat/libxml2 e per openssl (un modulo potrebbe usarle)
_NGINX_CONF_SENZA_MODULI = (
    {"file": "etc/nginx/nginx.conf", "esatto": True, "presenti": ("worker_processes",),
     "simboli_assenti": ("load_module", "modules", "LD_PRELOAD")},
    {"file": "etc/nginx/nginx.conf", "esatto": True, "fino_a": "\nhttp {", "simboli_assenti": ("include",)},
)
_NGINX_NON_LE_CARICA = (
    {"file": "usr/sbin/nginx", "esatto": True, "presenti": ("libssl",), "simboli_assenti": _NOMI_VIETATI},
    {"file": "usr/lib/libssl.so.", "simboli_assenti": _NOMI_VIETATI},
    {"file": "usr/lib/libcrypto.so.", "simboli_assenti": _NOMI_VIETATI},
    {"file": "usr/lib/libpcre2-8.so.", "simboli_assenti": _NOMI_VIETATI},
    {"file": "usr/lib/libz.so.", "simboli_assenti": _NOMI_VIETATI},
) + _NGINX_CONF_SENZA_MODULI
ECCEZIONI.update({
    (origine, cve): {"motivo": motivo, "versione": versione, "prove": _NGINX_NON_LE_CARICA,
                     "contesto_nginx": True, "dal": "2026-11-26", "scadenza": "2026-12-26"}
    for origine, versione, motivo, falle in (
        ("expat", "2.10.0-r0", "libexpat e' nell'immagine ma nginx non la carica (la usano solo fontconfig/libgd: "
                               "il modulo image_filter, non caricato, e i programmi fc-*)",
         ("ALPINE-CVE-2026-124317", "ALPINE-CVE-2026-128241", "ALPINE-CVE-2026-134703")),
        ("libxml2", "2.13.9-r3", "libxml2 e' nell'immagine ma nginx non la carica (la usano solo i moduli xslt e js, "
                                 "non caricati, e i programmi njs e xsltproc)",
         ("ALPINE-CVE-2026-0989", "ALPINE-CVE-2026-0990", "ALPINE-CVE-2026-0992", "ALPINE-CVE-2026-11979",
          "ALPINE-CVE-2026-1757", "ALPINE-CVE-2026-86137", "ALPINE-CVE-2026-86138", "ALPINE-CVE-2026-86139",
          "ALPINE-CVE-2026-86140", "ALPINE-CVE-2026-86141", "ALPINE-CVE-2026-86142", "ALPINE-CVE-2026-86143")))
    for cve in falle})

# 1/12/2026. openssl 3.5.9-r1: due falle (avviso di OpenSSL del 17/11, openssl-library.org/news/secadv/20261117.txt)
# riparate in Alpine 3.24 con la 3.5.9-r2, pubblicata la mattina del 1/12 (APKINDEX di v3.24/main letto quel giorno);
# nessuna immagine nginx ufficiale costruita dopo il 25/11 (Docker Hub letto quel giorno: 1.31.10-alpine,
# mainline-alpine, stable-alpine). Qui libssl e libcrypto nginx le USA: la prova non e' «non le carica» ma «non apre
# le porte del codice difettoso». CVE-2026-107493: PEM_X509_INFO_read_bio_ex usa memoria liberata SOLO se chi chiama
# le passa una pila gia' piena, e l'avviso dice che OpenSSL stesso non lo fa (X509_load_cert_crl_file le passa NULL):
# misurato che nginx, nginx-debug e libssl non nominano PEM_X509_INFO_read* (le tre varianti finiscono tutte li').
# CVE-2026-124709: memoria che cresce senza limite nel server QUIC DI OPENSSL, che si apre solo con
# OSSL_QUIC_server_method o SSL_new_listener(_from): nginx non li nomina (il suo QUIC e' suo, con
# SSL_set_quic_tls_cbs; e la nostra conf.d non ha `listen ... quic`). In tutti e due i casi un modulo dinamico
# potrebbe aprirle (il modulo acme nomina X509_LOOKUP_file, che passa NULL): per questo anche nginx.conf senza moduli
# e il contesto fuori dall'immagine. Scadenza corta, apposta: la riparazione c'e' gia' in Alpine, la si aspetta
# nell'immagine ufficiale di nginx in giorni, non in settimane (OWASP Docker Top 10, D02: immagini nuove, non contenitori
# rattoppati); arrivata quella, l'impronta si cambia con la fase `nginx` di D17 e queste voci cadono da sole (versione).
_NGINX_PROGRAMMA_OPENSSL = {"file": "usr/sbin/nginx", "esatto": True, "presenti": ("libssl", "SSL_CTX_new")}
ECCEZIONI.update({
    ("openssl", cve): {"motivo": motivo, "versione": "3.5.9-r1", "prove": prove, "contesto_nginx": True,
                       "dal": "2026-12-01", "scadenza": "2026-12-15"}
    for cve, motivo, prove in (
        ("ALPINE-CVE-2026-107493",
         "PEM_X509_INFO_read_bio_ex sbaglia solo con una pila passata dal chiamante: nginx e libssl non la chiamano",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=("PEM_X509_INFO_read",)),
          {"file": "usr/lib/libssl.so.", "presenti": ("SSL_CTX_new",), "simboli_assenti": ("PEM_X509_INFO_read",)})
         + _NGINX_CONF_SENZA_MODULI),
        ("ALPINE-CVE-2026-124709",
         "la falla e' nel server QUIC di OpenSSL: nginx non lo apre (il suo QUIC e' suo, con SSL_set_quic_tls_cbs)",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=("OSSL_QUIC_server_method", "SSL_new_listener")),)
         + _NGINX_CONF_SENZA_MODULI),
    )})

# 1/12/2026 sera. Altre quattro falle di openssl 3.5.9-r1, riparate in Alpine 3.24 con la 3.5.10-r0 (OSV aggiornato alle
# 17:25 UTC del 1/12; il giro 46707705001 su 6fd3211 era rosso solo per loro); Docker Hub letto alle 19:20: ancora nessuna
# immagine nginx alpine costruita dopo il 25/11. Stessa prova delle due qui sopra, «nginx non apre le porte del codice
# difettoso», con le porte scritte negli avvisi (testo intero letto da OSV quel giorno). Misurato nel contenitore vivo
# (impronta aceb952b): nginx e nginx-debug non nominano nessuna di queste porte; libssl nomina le porte QUIC e DANE (la
# ricerca vede), le funzioni che verificano CMS/PKCS#7 stanno in libcrypto e non in libssl. CVE-2026-107494 e
# CVE-2026-84785: memoria senza limite nel QUIC DI OPENSSL (client e server), che nasce solo dai metodi OSSL_QUIC_* o da
# SSL_new_listener(_from); la seconda chiede in piu' di accettare flussi in arrivo (SSL_accept_stream). CVE-2026-121482:
# CPU per minuti verificando un messaggio CMS/PKCS#7 col controllo CRL acceso (l'avviso nomina CMS_verify e
# PKCS7_verify; in TLS le CRL vengono dallo store locale e chi si collega sceglie solo quanti punti di distribuzione).
# CVE-2026-84786: un client TLS col DANE acceso si ferma: il DANE si accende solo con SSL_dane_enable o
# SSL_CTX_dane_enable. Misurato a mano quella sera, NON dalla prova: la conf.d viva non ha quic, ssl_crl,
# ssl_verify_client, proxy_ssl ne' load_module (vedi NON_GUARDA).
_PORTE_QUIC_DI_OPENSSL = ("OSSL_QUIC_client_method", "OSSL_QUIC_client_thread_method", "OSSL_QUIC_server_method",
                          "SSL_new_listener")
# L'avviso nomina CMS_verify e PKCS7_verify; la code-review del 1/12 sera ha chiesto anche le altre funzioni pubbliche
# che verificano un messaggio firmato (firma del singolo firmatario, marche temporali, lettura S/MIME): misurate quella
# sera assenti in nginx, nginx-debug e libssl, presenti in libcrypto.
_PORTE_CMS_PKCS7 = ("CMS_verify", "PKCS7_verify", "PKCS7_dataVerify", "PKCS7_signatureVerify", "CMS_SignerInfo_verify",
                    "CMS_SignedData_verify", "TS_RESP_verify", "SMIME_read")
ECCEZIONI.update({
    ("openssl", cve): {"motivo": motivo, "versione": "3.5.9-r1", "prove": prove, "contesto_nginx": True,
                       "dal": "2026-12-01", "scadenza": "2026-12-15"}
    for cve, motivo, prove in (
        ("ALPINE-CVE-2026-107494",
         "la falla e' nel QUIC di OpenSSL (client e server): nginx non lo apre (il suo QUIC e' suo, con "
         "SSL_set_quic_tls_cbs)",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=_PORTE_QUIC_DI_OPENSSL),) + _NGINX_CONF_SENZA_MODULI),
        ("ALPINE-CVE-2026-84785",
         "la falla e' nei flussi accettati dal QUIC di OpenSSL: nginx non lo apre (il suo QUIC e' suo, con "
         "SSL_set_quic_tls_cbs)",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=_PORTE_QUIC_DI_OPENSSL + ("SSL_accept_stream",)),)
         + _NGINX_CONF_SENZA_MODULI),
        ("ALPINE-CVE-2026-121482",
         "la falla e' nella verifica dei messaggi CMS/PKCS#7: nginx e libssl non chiamano nessuna funzione che li "
         "verifica",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=_PORTE_CMS_PKCS7),
          {"file": "usr/lib/libssl.so.", "presenti": ("SSL_CTX_new",), "simboli_assenti": _PORTE_CMS_PKCS7})
         + _NGINX_CONF_SENZA_MODULI),
        ("ALPINE-CVE-2026-84786",
         "la falla e' nel DANE di un client TLS: nginx non accende il DANE (SSL_dane_enable, SSL_CTX_dane_enable)",
         (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=("SSL_dane_enable", "SSL_CTX_dane_enable")),)
         + _NGINX_CONF_SENZA_MODULI),
    )})

# 2/12/2026 (nginx-r3). Il giro 46884584282 su 3e26b10 era rosso solo per due falle nuove, riparate in Alpine 3.24 con
# busybox 1.37.0-r32 e openssl 3.5.10-r0 (APKINDEX di v3.24/main letto quel giorno); Docker Hub letto quel giorno: la
# 1.31.10-alpine ripubblicata il 25/11 e' la stessa immagine amd64 della nostra (54845972, creata il 23/11), nessuna
# immagine nginx alpine piu' nuova. Testo intero degli avvisi letto da OSV quel giorno, misure sugli strati della
# nostra impronta (aceb952b, amd64):
# CVE-2026-140044: il servizio httpd di BusyBox avviato da openrc (pacchetto busybox-extras-openrc) serve file come
# root. Nell'immagine non ci sono busybox-extras, busybox-extras-openrc ne' openrc (il db di apk ha 72 pacchetti, di
# busybox solo busybox e busybox-binsh), e il programma busybox non contiene l'applet httpd.
# CVE-2026-120666: AES-SIV ignora i dati autenticati passati dopo il testo. AES-SIV non e' un cifrario di TLS: nginx,
# nginx-debug e libssl non nominano «SIV» (lo nomina solo libcrypto, che lo contiene per forza).
# 14/12/2026, RIMISURATA la voce di busybox (scadeva il 15/12; la caccia alle bombe a tempo ha visto l'esame ROSSO al
# 16/12): l'immagine del compose (nginx 1.31.11) ha ancora busybox 1.37.0-r31, e anche la 1.31.11-alpine RICOSTRUITA
# da Docker il 14/12 alle 01:51 UTC (indice sha256:25a0ee12...) la ha ancora: nessuna immagine ufficiale porta la
# r32. La prova regge su tutte e due (esame girato quel giorno con l'impronta nuova: verde, busybox ed zlib solo come
# eccezioni). Nuova scadenza corta, apposta: si aspetta l'immagine con la r32, poi questa voce cade da sola (versione).
ECCEZIONI.update({
    ("busybox", "ALPINE-CVE-2026-140044"): {
        "motivo": "la falla e' nel servizio httpd di BusyBox avviato da openrc (busybox-extras-openrc): nell'immagine "
                  "non ci sono ne' quei pacchetti ne' l'applet httpd",
        "versione": "1.37.0-r31",
        "prove": ({"file": "lib/apk/db/installed", "esatto": True, "presenti": ("P:busybox\n", "P:nginx\n"),
                   "simboli_assenti": ("P:busybox-extras", "P:openrc")},
                  {"file": "bin/busybox", "esatto": True, "presenti": ("BusyBox",), "simboli_assenti": ("httpd",)}),
        "contesto_nginx": True, "dal": "2026-12-25", "scadenza": "2027-01-08"},
    ("openssl", "ALPINE-CVE-2026-120666"): {
        "motivo": "la falla e' in AES-SIV, che non e' un cifrario di TLS: nginx e libssl non lo nominano",
        "versione": "3.5.9-r1",
        "prove": (dict(_NGINX_PROGRAMMA_OPENSSL, simboli_assenti=("SIV",)),
                  {"file": "usr/lib/libssl.so.", "presenti": ("SSL_CTX_new",), "simboli_assenti": ("SIV",)})
        + _NGINX_CONF_SENZA_MODULI,
        "contesto_nginx": True, "dal": "2026-12-02", "scadenza": "2026-12-15"},
})

# 16/12/2026 sera. I giri 49888922084 (push) e 49889193138 (manuale con ZAP) su 27cc4c1 erano ROSSI per due falle
# nuove di busybox 1.37.0-r31, riparate in Alpine 3.24 con la r33 (CVE-2026-38754) e la r34 (CVE-2026-38753) (secdb di
# v3.24/main letto quella sera). Docker Hub letto quella sera: la 1.31.11-alpine piu' nuova (indice sha256:25a0ee12...,
# 14/12) ha ancora la r31 (misurato con `apk list -I` dentro l'immagine): nessuna immagine ufficiale le ripara. Testo
# intero degli avvisi letto da OSV quella sera: tutte e due sono un blocco (DoS) che chiede a chi attacca di FORNIRE
# l'ingresso: un programma awk (CVE-2026-38753, awk_sub: le funzioni sub() e gsub() di awk) o un testo da spezzare
# alla shell ash (CVE-2026-38754, ifsbreakup). Misurato nel contenitore vivo casavip_nginx (impronta 05bbdd39): girano
# solo nginx master e worker (PID 1 e' nginx: l'avvio fa `exec "$@"`); awk e ash girano solo all'avvio, negli script
# dell'immagine in /docker-entrypoint.d, su testi che scrivono l'immagine, il compose e Docker (/etc/resolv.conf),
# non chi si collega; gli script non usano sub() ne' gsub() e non scaricano niente (wget, curl, /dev/tcp: zero).
# La prova guarda i quattro script per nome esatto; il compose (`contesto_nginx`) non ha `command:`, `entrypoint:`
# ne' `env_file:`. Scadenza corta, apposta: arrivata l'immagine con la r34, l'impronta si cambia con la fase `nginx`
# di D17 e queste voci cadono da sole (versione).
_SCRIPT_DI_AVVIO_NGINX = ("docker-entrypoint.d/10-listen-on-ipv6-by-default.sh",
                          "docker-entrypoint.d/15-local-resolvers.envsh",
                          "docker-entrypoint.d/20-envsubst-on-templates.sh",
                          "docker-entrypoint.d/30-tune-worker-processes.sh")
_NON_SCARICANO = ("wget", "curl", "/dev/tcp")
ECCEZIONI.update({
    ("busybox", "ALPINE-CVE-2026-38753"): {
        "motivo": "la falla e' in sub()/gsub() di awk con un programma awk scelto da chi attacca: awk gira solo "
                  "all'avvio, negli script dell'immagine, che non usano sub() ne' gsub() e non scaricano niente",
        "versione": "1.37.0-r31",
        "prove": tuple({"file": f, "esatto": True, "presenti": ("#!/bin/sh",),
                        "simboli_assenti": ("sub(",) + _NON_SCARICANO} for f in _SCRIPT_DI_AVVIO_NGINX),
        "contesto_nginx": True, "dal": "2026-12-25", "scadenza": "2027-01-08"},
    ("busybox", "ALPINE-CVE-2026-38754"): {
        "motivo": "la falla e' in ash con un testo scelto da chi attacca: ash gira solo all'avvio, negli script "
                  "dell'immagine, su testi dell'immagine, del compose e di Docker; gli script non scaricano niente",
        "versione": "1.37.0-r31",
        "prove": tuple({"file": f, "esatto": True, "presenti": ("#!/bin/sh",), "simboli_assenti": _NON_SCARICANO}
                       for f in _SCRIPT_DI_AVVIO_NGINX),
        "contesto_nginx": True, "dal": "2026-12-25", "scadenza": "2027-01-08"},
})

# 17/12/2026 sera. Il giro manuale 50140468011 su 31bee87 era ROSSO per tre falle nuove di busybox 1.37.0-r31, tutte
# riparate in Alpine 3.24 con la r35 (OSV letto quella sera, voci modificate il 17/12 alle 17:30 UTC): CVE-2025-60876
# (wget accetta a-capo e caratteri di controllo nell'indirizzo e chi lo sceglie inietta intestazioni), CVE-2026-124747
# (wget che riprende uno scaricamento FTP si fida della misura data dal server) e CVE-2026-38755 (ash, evalcommand, con
# un testo scelto da chi attacca: come la 38754). Misurato quella sera: il deposito v3.24/main ha gia' la r35, ma
# nessuna nginx ufficiale la porta: la 1.31.11-alpine piu' nuova (indice sha256:25a0ee12..., 14/12) e' la stessa
# immagine del compose (creata il 9/12, Alpine 3.24.4, `apk info -v` = busybox-1.37.0-r31), e alpine:3.24 e' ferma
# alla 3.24.4 dell'8/11. Nel contenitore vivo casavip_nginx (impronta 05bbdd39): Healthcheck=null, girano nginx master
# e worker; nel compose il servizio nginx non ha `healthcheck:`, `command:` ne' `entrypoint:` (da oggi il contesto lo
# pretende). Quindi wget non gira mai e ash solo all'avvio, sugli script dell'immagine. Stessa prova della 38754;
# scadenza corta, apposta: arrivata l'immagine con la r35, l'impronta si cambia con la fase `nginx` di D17.
ECCEZIONI.update({
    ("busybox", cve): {
        "motivo": motivo,
        "versione": "1.37.0-r31",
        "prove": tuple({"file": f, "esatto": True, "presenti": ("#!/bin/sh",), "simboli_assenti": _NON_SCARICANO}
                       for f in _SCRIPT_DI_AVVIO_NGINX),
        "contesto_nginx": True, "dal": "2026-12-25", "scadenza": "2027-01-08"}
    for cve, motivo in (
        ("ALPINE-CVE-2025-60876", "la falla e' in wget con un indirizzo scelto da chi attacca: dentro nginx wget non "
                                  "gira mai (nessun controllo di salute, nessun comando nel compose) e gli script "
                                  "d'avvio non scaricano niente"),
        ("ALPINE-CVE-2026-124747", "la falla e' in wget che riprende uno scaricamento FTP: dentro nginx wget non gira "
                                   "mai (nessun controllo di salute, nessun comando nel compose) e gli script d'avvio "
                                   "non scaricano niente"),
        ("ALPINE-CVE-2026-38755", "la falla e' in ash con un testo scelto da chi attacca: ash gira solo all'avvio, "
                                  "negli script dell'immagine, su testi dell'immagine, del compose e di Docker; gli "
                                  "script non scaricano niente"))
})

NON_GUARDA = (
    "i pacchetti Debian e pip dell'immagine dell'app: il Dockerfile fa `apt-get upgrade` alla "
    "costruzione, quindi la base ufficiale non e' cio' che gira. Li guarda Trivy nel job "
    "`immagine`, ma su un'immagine costruita FRESCA in CI, non su quella del server",
    "i moduli dinamici di nginx (njs, acme) hanno i loro avvisi: qui si guarda nginx, non njs",
    "OSV.dev e' uno specchio: un avviso che la fonte pubblica e OSV non ha ancora importato "
    "arriva il giorno dopo (Alpine e PSF sono importati di continuo)",
    "le falle SENZA riparazione si stampano ma non fanno rosso",
    "i comandi lanciati A MANO nel contenitore nginx (`docker exec`): le eccezioni di busybox (wget, ash) reggono "
    "perche' compose e immagine non fanno girare quei programmi, ma un `docker exec casavip_nginx wget ...` per una "
    "diagnosi li farebbe girare e qui non si vedrebbe (17/12: un `grep` lanciato cosi' e' rimasto bloccato 10 ore). "
    "Dentro nginx a mano solo `nginx -t`, `nginx -s reload` e `cat` (come fa deploy/protocollo_d17.sh)",
    "le ECCEZIONI (zlib CVE-2026-4738; dal 26/11 expat e libxml2, «nginx non le carica») non fanno rosso "
    "finche' la loro prova regge e non sono scadute: la prova cerca nomi nei file, non dimostra che il resto sia "
    "sano. Quella di expat/libxml2 legge il nginx.conf DELL'IMMAGINE: se il compose montasse un nginx.conf nostro "
    "con un load_module, qui non si vedrebbe (oggi il compose monta solo conf.d/default.conf, dove load_module "
    "non e' ammesso); a questo, a `command:`, LD_PRELOAD e all'avvio dell'immagine guarda `contesto_nginx`",
    "la prova «nginx non le carica» vede il legame DINAMICO (il nome della libreria fra quelle che nginx e le sue "
    "librerie chiedono): un nginx compilato con expat o libxml2 DENTRO non porterebbe quei nomi (le immagini "
    "ufficiali Alpine sono a librerie dinamiche: il programma nomina libz.so e libssl.so); e gli script di "
    "/docker-entrypoint.d/ dell'immagine, che all'avvio possono riscrivere nginx.conf, qui non si leggono",
    "la prova di openssl (dal 1/12, «nginx non apre le porte del codice difettoso») cerca i NOMI delle porte nel "
    "programma e in libssl: non segue le chiamate dentro libcrypto. Per la falla dei certificati si appoggia "
    "all'avviso di OpenSSL («OpenSSL itself does not do this»: nessuna funzione di OpenSSL passa una pila piena), "
    "non a una misura nostra su libcrypto, che la funzione la contiene per forza; lo stesso per le falle della sera "
    "(CMS/PKCS#7: le funzioni che verificano un messaggio firmato; QUIC e DANE: dai metodi e dalle accensioni scritti "
    "nell'avviso). Non legge la conf.d montata dal compose (`listen ... quic`, `ssl_crl`, `proxy_ssl`): per QUIC e "
    "DANE non conta (il QUIC di nginx e' suo e nginx non ha direttive che accendano il DANE), per la falla CMS "
    "l'avviso dice che in TLS le CRL vengono dallo store locale. E guarda solo il programma "
    "nginx: gli altri programmi dell'immagine che usano libssl/libcrypto (apk) non si leggono, perche' nel "
    "contenitore non girano (misurato il 1/12 con `docker top casavip_nginx`: solo nginx master e worker), ma "
    "l'esame non lo rimisura",
    "le eccezioni del 2/12 (nginx-r3): per busybox si leggono il db di apk e il programma busybox, non i file sciolti "
    "che uno script potrebbe portare (un httpd copiato a mano non sarebbe nel db); per AES-SIV si cerca il nome "
    "«SIV» in nginx e libssl, non si seguono le chiamate dentro libcrypto",
    "la gravita' non si pesa: qualunque falla con la riparazione pronta e' rossa",
    "le immagini si leggono dal compose e dal Dockerfile di MASTER, non da cio' che gira sul "
    "VPS: se il server restasse indietro rispetto a master, questo esame non lo vede (lo vede "
    "il confronto dei tre posti, D7)",
    "gli altri compose del repository (docker-compose.yml, docker-compose.tavolavip*.yml, "
    "docker-compose.postgres.yml) e il Dockerfile generico: misurato il 24/11 che il VPS avvia "
    "solo docker-compose.casavip.yml (`docker compose ls`)",
    "Python: OSV risponde `{}` anche per un commit che non ha ancora indicizzato; la controprova "
    "sulla 3.11.0 prova che conosce il ramo, non quel commit",
    "nginx.org: non c'e' un controllo di freschezza della pagina (una copia vecchia in una cache "
    "passerebbe); si controlla solo che arrivi intera e che ogni voce sia letta",
    "se il giro notturno NON PARTE (GitHub salta i giri programmati), nessuno lo vede: il "
    "guardiano del VPS legge i controlli di master, non l'eta' dell'ultimo giro",
)


class FonteMuta(Exception):
    """La fonte non ha risposto o ha cambiato forma: non e' un verde, e' una misura mancata."""


def testo_casella():
    condizioni = BLOCCHI[BLOCCO - 1]["finito_quando"]
    trovate = [" ".join(str(c).split()) for c in condizioni if SEGNALE in " ".join(str(c).split())]
    if len(trovate) != 1:
        raise ValueError("nel blocco %d le caselle che nominano %r sono %d, non 1"
                         % (BLOCCO, SEGNALE, len(trovate)))
    return trovate[0]


# ── rete ───────────────────────────────────────────────────────────────────────────────
def _http(url, intestazioni=None, corpo=None, tentativi=3):
    """I byte della risposta. Tre tentativi sui guasti di rete, sui 5xx e sul 429; poi
    FonteMuta col codice E il corpo della risposta (regola ferrea 9: mai il solo stato).

    ⛔ La chiave del registro (`Authorization`) NON segue i rimandi: il registro manda gli
    strati a una CDN di un altro dominio, e urllib ricopierebbe la chiave anche li'."""
    import http.client
    ultimo = None
    for n in range(tentativi):
        try:
            dati = json.dumps(corpo).encode() if corpo is not None else None
            h = dict(intestazioni or {})
            chiave = h.pop("Authorization", None)
            if dati is not None:
                h["Content-Type"] = "application/json"
            richiesta = urllib.request.Request(url, data=dati, headers=h)
            if chiave:
                richiesta.add_unredirected_header("Authorization", chiave)
            with urllib.request.urlopen(richiesta, timeout=90) as r:  # nosec B310 - indirizzi fissi https  # noqa: S310
                b = r.read(TETTO_BYTE + 1)
                attesi = r.headers.get("Content-Length")
            if attesi and attesi.isdigit() and int(attesi) != len(b):
                raise http.client.IncompleteRead(b, int(attesi) - len(b))
            if len(b) > TETTO_BYTE:
                raise FonteMuta("%s: risposta oltre %d byte" % (url, TETTO_BYTE))
            return b
        except urllib.error.HTTPError as e:
            try:
                testo = " ".join(e.read(300).decode("utf-8", "replace").split())
            except Exception:  # noqa: BLE001 - il corpo e' solo diagnosi
                testo = ""
            ultimo = "HTTP %s %s" % (e.code, testo)
            if e.code < 500 and e.code != 429:
                break
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            ultimo = "%s: %s" % (type(e).__name__, e)
        if n + 1 < tentativi:
            time.sleep(2 * (n + 1))
    raise FonteMuta("%s non risponde: %s" % (url.split("?")[0], ultimo))


def _json(b, dove):
    try:
        return json.loads(b.decode("utf-8"))
    except Exception as e:
        raise FonteMuta("%s: risposta non JSON (%s)" % (dove, e)) from e


# ── le immagini dal codice ─────────────────────────────────────────────────────────────
def immagini_dal_codice(testo_compose, testo_dockerfile):
    """[(nome, repo, impronta, versione_attesa)] delle immagini prese da fuori.

    ⛔ Ogni `image:` del compose dev'essere l'immagine che costruiamo noi o il nginx fissato
    per impronta: una terza immagine presa da fuori non e' coperta da questo esame e lo ferma
    (la casella dice «ogni immagine»), invece di passare in silenzio."""
    import yaml
    doc = yaml.safe_load(testo_compose)
    servizi = (doc or {}).get("services") or {}
    if not servizi:
        raise ValueError("nel compose non ci sono servizi")
    trovate = []
    for nome, s in sorted(servizi.items()):
        img = str((s or {}).get("image") or "")
        if img == IMMAGINE_COSTRUITA:
            continue
        m = _RE_NGINX.match(img)
        if not m:
            raise ValueError("il servizio %r esegue %r: un'immagine presa da fuori che questo "
                             "esame non sa leggere (solo nginx:X.Y.Z-alpine@sha256)" % (nome, img))
        trovate.append(("nginx", "library/nginx", m.group("dig"), m.group("ver")))
    if len(trovate) != 1:
        raise ValueError("nginx compare %d volte nel compose, non 1" % len(trovate))
    froms = [r for r in testo_dockerfile.splitlines() if r.strip().upper().startswith("FROM")]
    if len(froms) != 1:
        raise ValueError("il Dockerfile dell'app ha %d righe FROM, non 1" % len(froms))
    m = _RE_PYTHON.match(froms[0].strip())
    if not m:
        raise ValueError("FROM inatteso nel Dockerfile dell'app: %r" % froms[0])
    trovate.append(("python", "library/python", m.group("dig"), m.group("ramo")))
    return trovate


# ── il registro ────────────────────────────────────────────────────────────────────────
_ACCETTA = ",".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json"))


def _verifica(b, impronta, cosa):
    vera = "sha256:" + hashlib.sha256(b).hexdigest()
    if vera != impronta:
        raise FonteMuta("%s: il registro ha mandato %s invece di %s" % (cosa, vera, impronta))


def _token(repo):
    b = _http("https://auth.docker.io/token?service=registry.docker.io&scope=repository:%s:pull"
              % repo)
    t = _json(b, "token del registro").get("token")
    if not t:
        raise FonteMuta("il registro non ha dato il token per %s" % repo)
    return t


def apri_immagine(repo, impronta):
    """(token, manifesto, configurazione) del manifesto linux/amd64, tutto per impronta."""
    t = _token(repo)
    h = {"Authorization": "Bearer " + t, "Accept": _ACCETTA}
    b = _http("%s/%s/manifests/%s" % (REGISTRO, repo, impronta), h)
    _verifica(b, impronta, "%s@%s" % (repo, impronta[:19]))
    m = _json(b, "manifesto")
    if "manifests" in m:
        scelti = [x for x in m["manifests"]
                  if (x.get("platform") or {}).get("os") == PIATTAFORMA[0]
                  and (x.get("platform") or {}).get("architecture") == PIATTAFORMA[1]
                  and not (x.get("platform") or {}).get("variant")]
        if len(scelti) != 1:
            raise FonteMuta("%s: %d manifesti %s/%s nell'indice, non 1"
                            % (repo, len(scelti), PIATTAFORMA[0], PIATTAFORMA[1]))
        d = scelti[0]["digest"]
        b = _http("%s/%s/manifests/%s" % (REGISTRO, repo, d), h)
        _verifica(b, d, "manifesto %s" % PIATTAFORMA[1])
        m = _json(b, "manifesto")
    cfg_d = (m.get("config") or {}).get("digest") or ""
    b = _http("%s/%s/blobs/%s" % (REGISTRO, repo, cfg_d), {"Authorization": "Bearer " + t})
    _verifica(b, cfg_d, "configurazione")
    cfg = _json(b, "configurazione")
    if cfg.get("architecture") != PIATTAFORMA[1]:
        raise FonteMuta("%s: la configurazione e' per %r" % (repo, cfg.get("architecture")))
    return t, m, cfg


def variabile(cfg, nome):
    for e in (cfg.get("config") or {}).get("Env") or []:
        if e.startswith(nome + "="):
            return e.split("=", 1)[1]
    raise FonteMuta("la configurazione dell'immagine non ha %s" % nome)


def leggi_apk(strati, cerca=()):
    """(VERSION_ID, testo del db apk, {file: byte}) dagli strati in ordine: vince l'ultimo che
    li scrive, e un «whiteout» di Docker (`.wh.<nome>`) li cancella. `cerca`: i prefissi dei
    file che servono alle prove delle ECCEZIONI."""
    fissi = ("lib/apk/db/installed", "etc/os-release", "usr/lib/os-release")
    disco = {}
    for b in strati:
        try:
            tf = tarfile.open(fileobj=io.BytesIO(b), mode="r:*")
        except tarfile.TarError as e:
            raise FonteMuta("uno strato non si apre come archivio (%s)" % e) from e
        with tf:
            membri = tf.getmembers()
            # Prima le cancellazioni di QUESTO strato (valgono sugli strati di sotto), poi i
            # suoi file. `.wh.<nome>` cancella un file o una cartella intera; `.wh..wh..opq`
            # svuota la cartella.
            for mb in membri:
                n = mb.name[2:] if mb.name.startswith("./") else mb.name
                cartella, base = n.rsplit("/", 1) if "/" in n else ("", n)
                if base == ".wh..wh..opq":
                    via = cartella + "/" if cartella else ""
                elif base.startswith(".wh."):
                    via = (cartella + "/" if cartella else "") + base[4:]
                else:
                    continue
                for k in [k for k in disco if k == via or k.startswith(via.rstrip("/") + "/")]:
                    del disco[k]
            for mb in membri:
                n = mb.name[2:] if mb.name.startswith("./") else mb.name
                if mb.isfile() and not n.rsplit("/", 1)[-1].startswith(".wh.") and (
                        n in fissi or any(n.startswith(p) for p in cerca)):
                    disco[n] = tf.extractfile(mb).read()
                elif not mb.isfile():
                    # un collegamento o una cartella che prende il posto di un file: la copia di sotto non vale
                    # piu' (26/11/2026: le prove delle eccezioni la leggerebbero al posto del file vero)
                    disco.pop(n.rstrip("/"), None)
    db = disco.get("lib/apk/db/installed")
    db = db.decode("utf-8", "replace") if db else None
    ver = None
    for nome in ("etc/os-release", "usr/lib/os-release"):
        if nome in disco:
            m = re.search(r"(?m)^VERSION_ID=\"?([0-9.]+)\"?$", disco[nome].decode("utf-8", "replace"))
            if m:
                ver = m.group(1)
                break
    file = {k: v for k, v in disco.items() if any(k.startswith(p) for p in cerca)}
    if not ver or not db:
        raise FonteMuta("negli strati mancano os-release (%s) o il db di apk (%s)"
                        % (bool(ver), bool(db)))
    return ver, db, file


def _prove(ecc):
    """Le prove di un'eccezione: UNA nello schema di zlib (`file` + `simboli_assenti`), piu' d'una in quello a
    `prove` (expat e libxml2, 26/11/2026). I due schemi insieme sono ambigui (uno dei due verrebbe ignorato in
    silenzio): nessuna prova."""
    if "prove" in ecc:
        if "file" in ecc or "simboli_assenti" in ecc:
            return []
        return list(ecc["prove"] or ())
    return [{"file": ecc.get("file"), "simboli_assenti": ecc.get("simboli_assenti")}]


def contesto_nginx(compose, cfg):
    """(regge, perche'). Le prove «nginx non le carica» leggono i file DELL'IMMAGINE: un modulo o una libreria
    possono entrare anche da fuori. Regge solo se il servizio nginx del compose NON ha `command:`/`entrypoint:`,
    NON monta nginx.conf, /etc/nginx intera o la cartella dei moduli, NON nomina LD_PRELOAD; e se Cmd, Entrypoint
    ed Env dell'immagine non nominano load_module ne' LD_PRELOAD (code-review del 26/11). Dal 1/12 sera, per le
    eccezioni di openssl: nemmeno librerie, programmi o /etc/ssl montati, LD_LIBRARY_PATH, OPENSSL_CONF,
    OPENSSL_MODULES, OPENSSL_ENGINES ne' `env_file:`."""
    m = re.search(r"(?ms)^  nginx:\n(.*?)(?=^  [^ #\n][^:\n]*:\s*$|^[^ #\n]|\Z)", compose)
    if not m:
        return False, "il servizio nginx non si trova nel compose: il contesto non si guarda"
    blocco = m.group(1)
    # 17/12 notte (revisioni della PR #416): YAML accetta la chiave anche fra apici e con lo spazio prima dei due punti
    k = r"""(?m)^\s+["']?%s["']?\s*:"""
    for vietato, perche in ((k % "command", "il servizio nginx ha `command:`"),
                            (k % "entrypoint", "il servizio nginx ha `entrypoint:`"),
                            (r"LD_PRELOAD", "il servizio nginx nomina LD_PRELOAD"),
                            (r":/etc/nginx/nginx\.conf\b", "il compose monta un nginx.conf"),
                            (r":/etc/nginx/modules\b", "il compose monta la cartella dei moduli"),
                            (r":/etc/nginx/?(:|\s|$)", "il compose monta /etc/nginx intera"),
                            # 1/12 sera (caccia agli errori silenziosi): le eccezioni di openssl leggono nginx e libssl
                            # DELL'IMMAGINE; un'altra libreria, un altro programma o un'altra openssl.cnf da fuori no
                            (r":/(usr/)?lib(64)?\b", "il compose monta una libreria o una cartella di librerie"),
                            (r":/usr/(local/)?s?bin\b", "il compose monta un programma"),
                            (r":/etc/ssl\b", "il compose monta la configurazione di OpenSSL"),
                            (r"LD_LIBRARY_PATH|OPENSSL_(CONF|MODULES|ENGINES)",
                             "il servizio nginx porta un'altra libreria o configurazione di OpenSSL"),
                            (k % "env_file", "il servizio nginx ha `env_file:`, che qui non si legge"),
                            # 17/12 sera: le eccezioni di busybox (awk, ash, wget) reggono perche' quei programmi girano
                            # solo all'avvio; un controllo di salute ne fa girare uno ogni pochi secondi
                            (k % "healthcheck", "il servizio nginx ha `healthcheck:`, un comando che gira nel "
                                                "contenitore a ogni controllo"),
                            (r"(?m)^\s+<<\s*:", "il servizio nginx eredita chiavi da un'ancora YAML, che qui non si legge"),
                            (k % "extends", "il servizio nginx eredita chiavi con `extends:`, che qui non si legge")):
        if re.search(vietato, blocco):
            return False, perche
    c = cfg.get("config") or {}
    if not c:
        return False, "la configurazione dell'immagine manca: Cmd, Entrypoint, Env e Healthcheck non si guardano"
    if c.get("Healthcheck"):
        return False, "l'immagine ha un Healthcheck: un comando che gira nel contenitore a ogni controllo"
    avvio = " ".join(str(x) for chiave in ("Cmd", "Entrypoint", "Env") for x in (c.get(chiave) or []))
    for vietato in ("load_module", "LD_PRELOAD", "LD_LIBRARY_PATH", "OPENSSL_CONF", "OPENSSL_MODULES",
                    "OPENSSL_ENGINES"):
        if vietato in avvio:
            return False, "l'avvio dell'immagine (Cmd/Entrypoint/Env) nomina %s" % vietato
    return True, "compose e avvio dell'immagine non portano moduli ne' librerie in piu' a nginx"


def file_delle_prove(ecc):
    """I prefissi dei file che le prove guardano: si leggono dagli strati dell'immagine (`leggi_apk(cerca=)`)."""
    return [p.get("file") for p in _prove(ecc) if p.get("file")]


def eccezione_regge(ecc, file, oggi):
    """(regge, perche'). Regge solo se non e' scaduta e, per OGNI prova, il file c'e' e NESSUN simbolo
    vietato compare in nessuna sua versione: un file assente non prova niente, e basta una prova che cade."""
    prove = _prove(ecc)
    if not ecc.get("motivo") or not prove or not all(p.get("file") and p.get("simboli_assenti") for p in prove):
        return False, "eccezione senza simboli da cercare o senza motivo: non e' una prova"
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(ecc.get("scadenza", ""))):
        return False, "eccezione senza una scadenza AAAA-MM-GG"
    if oggi > ecc["scadenza"]:
        return False, "eccezione scaduta il %s: si rimisura o si ripara" % ecc["scadenza"]
    fatte = []
    for p in prove:
        trovati = {n: b for n, b in file.items() if n.startswith(p["file"])}
        # `esatto`: il file col nome preciso deve esserci (un nginx-debug non basta per il programma nginx)
        if not trovati or (p.get("esatto") and p["file"] not in trovati):
            return False, "il file %s non c'e' nell'immagine: la prova non si fa" % p["file"]
        for n, b in sorted(trovati.items()):
            # `presenti`: un nome che nel file vero DEVE esserci: un file vuoto o letto male non prova niente
            for s in p.get("presenti") or ():
                if s.encode() not in b:
                    return False, "%s non contiene %r: letto male o non e' il file atteso, la prova non si fa" % (n, s)
            # `fino_a`: si guarda solo il pezzo prima del segno (in nginx.conf, prima del blocco http)
            if p.get("fino_a"):
                if p["fino_a"].encode() not in b:
                    return False, "%s non contiene %r: la prova non si fa" % (n, p["fino_a"])
                b = b.split(p["fino_a"].encode(), 1)[0]
            for s in p["simboli_assenti"]:
                if s.encode() in b:
                    # zlib: il codice difettoso c'e'; expat/libxml2: nginx la usa o carica un modulo
                    return False, "%s contiene %r: la prova cade" % (n, s)
        fatte.append("%s senza %s (%d file guardati)" % (p["file"], "/".join(p["simboli_assenti"]), len(trovati)))
    return True, "%s, scade il %s" % ("; ".join(fatte), ecc["scadenza"])


def pacchetti_apk(testo_db):
    """[(nome, versione, origine)] dal formato di lib/apk/db/installed (record separati da una
    riga vuota, campi «P:» nome, «V:» versione, «o:» pacchetto d'origine)."""
    pacchetti, cur = [], {}
    for r in testo_db.splitlines() + [""]:
        if not r.strip():
            if cur:
                if not cur.get("P") or not cur.get("V"):
                    raise ValueError("record apk senza nome o versione: %r" % cur)
                pacchetti.append((cur["P"], cur["V"], cur.get("o") or cur["P"]))
                cur = {}
        elif len(r) > 2 and r[1] == ":":
            cur.setdefault(r[0], r[2:])
    return pacchetti


# ── fronte 1: nginx.org ────────────────────────────────────────────────────────────────
def _v(testo):
    return tuple(int(x) for x in testo.split("."))


def _gettone(t):
    t = t.strip()
    if t in ("all",):
        return ("tutte",)
    if t in ("none",):
        return ("nessuna",)
    if t.startswith("nginx/Windows"):
        return ("windows",)
    m = re.match(r"^(\d+(?:\.\d+)+)\+$", t)
    if m:
        return ("da", _v(m.group(1)))
    m = re.match(r"^(\d+(?:\.\d+)+)-(\d+(?:\.\d+)+)$", t)
    if m:
        return ("fascia", _v(m.group(1)), _v(m.group(2)))
    m = re.match(r"^(\d+(?:\.\d+)+)$", t)
    if m:
        return ("solo", _v(m.group(1)))
    raise ValueError("forma sconosciuta negli avvisi di nginx: %r" % t)


def avvisi_nginx(testo_html):
    """[{titolo, cve, vulnerabili, non_vulnerabili}]. ⛔ Ogni voce ha UNA riga «Vulnerable:» e
    UNA «Not vulnerable:»; una forma nuova ferma l'esame (ValueError), non si salta."""
    voci = []
    for blocco in re.findall(r"<li\b[^>]*>(.*?)</li\s*>", testo_html, re.S | re.I):
        if "Vulnerable:" not in blocco:
            continue
        righe = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", r)).split())
                 for r in re.split(r"<br\s*/?>", blocco)]
        vul = [r for r in righe if r.startswith("Vulnerable:")]
        non = [r for r in righe if r.startswith("Not vulnerable:")]
        if len(vul) != 1 or len(non) != 1:
            raise ValueError("voce con %d righe Vulnerable e %d Not vulnerable: %r"
                             % (len(vul), len(non), righe[:1]))
        cve = re.findall(r"CVE-\d{4}-\d+", blocco)
        voci.append({
            "titolo": righe[0] if righe else "?",
            "cve": cve[0] if cve else "senza CVE",
            "vulnerabili": [_gettone(x) for x in vul[0].split(":", 1)[1].split(",") if x.strip()],
            "non_vulnerabili": [_gettone(x) for x in non[0].split(":", 1)[1].split(",")
                                if x.strip()],
        })
    # ⛔ Ogni «Not vulnerable:» della pagina dev'essere in una voce letta: una voce scritta in
    #    una forma che il lettore non riconosce (un tag diverso, un annidamento) non sparisce
    #    in silenzio, ferma l'esame. E' la voce NUOVA quella che rischia di cambiare forma.
    nella_pagina = len(re.findall(r"Not vulnerable:", html.unescape(re.sub(r"<[^>]+>", " ",
                                                                           testo_html))))
    if nella_pagina != len(voci):
        raise ValueError("la pagina ha %d «Not vulnerable:», lette %d voci"
                         % (nella_pagina, len(voci)))
    return voci


def e_vulnerabile(versione, voce):
    v = _v(versione)
    # «X+» sotto Vulnerable = da X in su (una falla ancora aperta si scriverebbe cosi').
    esplicito = any((g[0] == "solo" and v == g[1]) or (g[0] == "fascia" and g[1] <= v <= g[2])
                    for g in voce["vulnerabili"])
    aperto = any(g[0] == "tutte" or (g[0] == "da" and v >= g[1]) for g in voce["vulnerabili"])
    if not (esplicito or aperto):
        return False
    da = [g[1] for g in voce["non_vulnerabili"] if g[0] == "da"]
    piu_nuovo = max(da) if da else None
    for x in da:
        # Lo STESSO ramo copre sempre. Il ramo piu' nuovo della riparazione copre solo una
        # versione che nessuna fascia esplicita nomina: «Vulnerable: 1.21.4-1.31.10» con la
        # sola riparazione «1.30.8+» lascia la 1.31.10 VULNERABILE.
        if v >= x and (v[:2] == x[:2] or (x == piu_nuovo and not esplicito)):
            return False
    return not any(g[0] == "solo" and g[1] == v for g in voce["non_vulnerabili"])


def nginx_ha_riparazione(voce):
    """False se nginx non ha MAI pubblicato una versione riparata («Not vulnerable: none»,
    come CVE-2009-4487 sui log non ripuliti, «Severity: none»): si dichiara, non fa rosso."""
    return any(g[0] in ("da", "solo") for g in voce["non_vulnerabili"])


# ── fronte 2: Python (PSF via OSV) ─────────────────────────────────────────────────────
def vulns_da_risposta(obj):
    """La lista degli avvisi di una risposta OSV. ⛔ `{}` vuol dire ZERO (24/11: contata come
    «1» a mano); una risposta che non e' un oggetto non e' zero, e' una fonte muta."""
    if not isinstance(obj, dict):
        raise FonteMuta("OSV ha risposto %r invece di un oggetto" % type(obj).__name__)
    v = obj.get("vulns", [])
    if not isinstance(v, list):
        raise FonteMuta("OSV: «vulns» non e' una lista")
    return v


def osv_query(corpo):
    """Tutti gli avvisi di una query OSV, pagina dopo pagina."""
    trovati, pagina = [], None
    for _ in range(50):
        c = dict(corpo)
        if pagina:
            c["page_token"] = pagina
        r = _json(_http(OSV + "/query", corpo=c), "OSV")
        trovati.extend(vulns_da_risposta(r))
        pagina = r.get("next_page_token")
        if not pagina:
            return trovati
    raise FonteMuta("OSV: piu' di 50 pagine")


def commit_del_tag(versione):
    """Il COMMIT (non l'oggetto tag) di vX.Y.Z in cpython, da `git ls-remote`."""
    rif = "refs/tags/v%s^{}" % versione
    p = subprocess.run(["git", "ls-remote", CPYTHON_GIT, rif],  # nosec B603 B607 - git, argomenti fissi  # noqa: S603 S607
                       capture_output=True, text=True, timeout=120)
    righe = [r.split() for r in (p.stdout or "").splitlines() if r.strip()]
    trovate = [r[0] for r in righe if len(r) == 2 and r[1] == rif and re.match(r"^[0-9a-f]{40}$",
                                                                              r[0])]
    if p.returncode != 0 or len(trovate) != 1:
        raise FonteMuta("cpython: il commit di %s non si legge (uscita %s, %d righe)"
                        % (rif, p.returncode, len(righe)))
    return trovate[0]


def avvisi_python(versione):
    return [x.get("id", "?") for x in osv_query({"commit": commit_del_tag(versione)})]


def ultima_del_ramo(ramo):
    """L'ultima vX.Y.Z pubblicata del ramo (es. 3.11), dai tag di cpython."""
    p = subprocess.run(["git", "ls-remote", "--tags", CPYTHON_GIT, "refs/tags/v%s.*" % ramo],  # nosec B603 B607 - git, argomenti fissi  # noqa: S603 S607
                       capture_output=True, text=True, timeout=120)
    numeri = [int(m.group(1)) for m in re.finditer(
        r"refs/tags/v%s\.(\d+)\^\{\}$" % re.escape(ramo), p.stdout or "", re.M)]
    if p.returncode != 0 or not numeri:
        raise FonteMuta("cpython: i tag del ramo %s non si leggono (uscita %s)"
                        % (ramo, p.returncode))
    return "%s.%d" % (ramo, max(numeri))


def dividi_python(nostri, dell_ultima, e_l_ultima):
    """(riparabili, senza). Un avviso sulla nostra versione e' «riparabile» se l'ultima
    versione pubblicata dello STESSO ramo non ce l'ha: allora la riparazione esiste e basta
    aggiornare l'immagine. Se ce l'ha anche l'ultima (o la nostra E' l'ultima), il ramo non
    ha ancora una versione riparata: si dichiara, non fa rosso."""
    if e_l_ultima:
        return [], list(nostri)
    return ([i for i in nostri if i not in set(dell_ultima)],
            [i for i in nostri if i in set(dell_ultima)])


# ── fronte 3: Alpine via OSV ───────────────────────────────────────────────────────────
def riparabile(vuln, ecosistema, nome):
    """True se l'avviso pubblica una versione riparatrice per QUEL pacchetto in QUEL ramo."""
    for a in vuln.get("affected") or []:
        p = a.get("package") or {}
        if p.get("ecosystem") == ecosistema and p.get("name") == nome:
            for rg in a.get("ranges") or []:
                if any("fixed" in e for e in rg.get("events") or []):
                    return True
    return False


def falle_alpine(pacchetti, ecosistema):
    """(riparabili, senza_riparazione, quanti_chiesti): liste di (origine, versione, id)."""
    chiesti = sorted({(o, v) for n, v, o in pacchetti if not _RE_PACCHETTO_NGINX_ORG.match(o)})
    q = {"queries": [{"package": {"name": o, "ecosystem": ecosistema}, "version": v}
                     for o, v in chiesti]}
    risultati = _json(_http(OSV + "/querybatch", corpo=q), "OSV querybatch").get("results")
    if not isinstance(risultati, list) or len(risultati) != len(chiesti):
        raise FonteMuta("OSV querybatch: %s risultati per %d pacchetti"
                        % (len(risultati) if isinstance(risultati, list) else "nessun",
                           len(chiesti)))
    # ⛔ OSV risponde `{}` anche per un NOME che non conosce, e `{}` sembra «zero falle».
    #    Seconda fonte, quella da cui OSV copia: secdb di Alpine. Ogni nostro pacchetto che
    #    secdb conosce come colpito in passato, OSV deve conoscerlo (domanda senza versione).
    ramo = ecosistema.split(":", 1)[1]
    in_secdb = set()
    for deposito in ("main", "community"):
        d = _json(_http("https://secdb.alpinelinux.org/%s/%s.json" % (ramo, deposito)), "secdb")
        for p in d.get("packages") or []:
            pk = p.get("pkg") or {}
            if pk.get("secfixes"):
                in_secdb.add(pk.get("name"))
    da_riconoscere = sorted({o for o, _v2 in chiesti} & in_secdb)
    if len(da_riconoscere) < 5:
        raise FonteMuta("secdb di Alpine %s: solo %d dei nostri pacchetti noti, la fonte e' "
                        "cambiata" % (ramo, len(da_riconoscere)))
    noti = _json(_http(OSV + "/querybatch", corpo={"queries": [
        {"package": {"name": o, "ecosystem": ecosistema}} for o in da_riconoscere]}),
        "OSV querybatch").get("results") or []
    sconosciuti = [o for o, r in zip(da_riconoscere, noti) if not vulns_da_risposta(r)]
    if len(noti) != len(da_riconoscere) or sconosciuti:
        raise FonteMuta("OSV non conosce in %s pacchetti che secdb conosce: %s"
                        % (ecosistema, sconosciuti or "risposta troncata"))
    rip, senza = [], []
    for (o, v), r in zip(chiesti, risultati):
        ids = [x.get("id") for x in vulns_da_risposta(r)]
        if r.get("next_page_token"):
            ids = [x.get("id") for x in osv_query({"package": {"name": o, "ecosystem": ecosistema},
                                                   "version": v})]
        for i in ids:
            # Il nome arriva da fuori e finisce in un indirizzo: solo lettere, cifre, . _ -
            if not re.match(r"^[A-Za-z0-9._-]{1,80}$", str(i or "")) or ".." in str(i):
                raise FonteMuta("OSV ha dato un nome d'avviso inatteso: %r" % (i,))
            vuln = _json(_http("%s/vulns/%s" % (OSV, i)), "OSV %s" % i)
            (rip if riparabile(vuln, ecosistema, o) else senza).append((o, v, i))
    return rip, senza, len(chiesti), len(da_riconoscere)


# ── la CI ──────────────────────────────────────────────────────────────────────────────
def _giorni(campo):
    giorni = set()
    for pezzo in campo.split(","):
        if pezzo == "*":
            return set(range(7))
        m = re.match(r"^(\d)(?:-(\d))?$", pezzo)
        if not m:
            return set()
        a = int(m.group(1))
        b = int(m.group(2) or a)
        giorni.update(x % 7 for x in range(a, b + 1))
    return giorni


def job_ci_quotidiano(testo_ci):
    """(ok, dettaglio): il workflow gira OGNI giorno e il job JOB_CI esegue PASSO_CI esatto,
    solo sui giri programmati e a mano, senza niente che ne spenga l'esito."""
    try:
        import yaml
        doc = yaml.safe_load(testo_ci)
    except Exception as e:
        return False, "ci.yml illeggibile come YAML: %s" % e
    if not isinstance(doc, dict):
        return False, "ci.yml non e' una mappa"
    on = doc.get("on", doc.get(True))           # PyYAML legge la chiave `on` come True
    crons = [str(c.get("cron", "")) for c in ((on or {}).get("schedule") or [])
             if isinstance(c, dict)] if isinstance(on, dict) else []
    giorni = set()
    for c in crons:
        campi = c.split()
        if len(campi) == 5 and campi[2] == "*" and campi[3] == "*":
            giorni |= _giorni(campi[4])
    if giorni != set(range(7)):
        return False, "i giri programmati non coprono i sette giorni: %r" % crons
    if not isinstance(on, dict) or "workflow_dispatch" not in on:
        return False, "manca l'avvio a mano (workflow_dispatch)"
    # ⛔ ELENCHI CHIUSI, non elenchi di divieti: `defaults` (anche del workflow), `env`,
    #    `needs`, `strategy` o un passo in piu' possono spegnere il comando senza toccarlo.
    for chiave in ("defaults", "env"):
        if chiave in doc:
            return False, "il workflow ha %r: puo' cambiare come gira il comando" % chiave
    job = (doc.get("jobs") or {}).get(JOB_CI)
    if not isinstance(job, dict):
        return False, "il job %r non c'e' in ci.yml" % JOB_CI
    estranee = sorted(set(job) - {"name", "timeout-minutes", "runs-on", "if", "steps"})
    if estranee:
        return False, "il job %r ha chiavi non ammesse: %s" % (JOB_CI, estranee)
    if " ".join(str(job.get("if", "")).split()) != CONDIZIONE_JOB:
        return False, "il job %r ha if=%r, non %r" % (JOB_CI, job.get("if"), CONDIZIONE_JOB)
    passi = job.get("steps") or []
    if not all(isinstance(s, dict) for s in passi):
        return False, "un passo del job %r non e' una mappa" % JOB_CI
    for s in passi:
        estranee = sorted(set(s) - {"name", "uses", "with", "run"})
        if estranee:
            return False, "un passo del job %r ha chiavi non ammesse: %s" % (JOB_CI, estranee)
        uses = str(s.get("uses", ""))
        run = " ".join(str(s.get("run", "")).split())
        if uses and not re.match(r"^actions/(checkout|setup-python)@v\d+$", uses):
            return False, "il job %r usa un'azione non ammessa: %r" % (JOB_CI, uses)
        if (uses and run) or (not uses and run not in ("pip install pyyaml", PASSO_CI)):
            return False, "il job %r ha un passo non ammesso: %r" % (JOB_CI, run or uses)
    comandi = [" ".join(str(s.get("run", "")).split()) for s in passi]
    if comandi.count(PASSO_CI) != 1 or not comandi or comandi[-1] != PASSO_CI:
        return False, "il job %r deve eseguire %r una volta, come ULTIMO passo" % (JOB_CI, PASSO_CI)
    return True, "%s esegue %r ogni giorno (%d cron) e a mano" % (JOB_CI, PASSO_CI, len(crons))


# ── autoprova (senza rete) ─────────────────────────────────────────────────────────────
_HTML_PROVA = (
    "<ul><li>english<br></li>"
    "<li><p>Falla finta<br>Severity: major<br>CVE-2099-1<br>"
    "Not vulnerable: 9.9.9+, 9.8.4+<br>Vulnerable: 1.0.0-9.9.8</p></li>"
    "<li><p>Falla vecchia<br>Severity: low<br>"
    "Not vulnerable: 0.8.15+, 0.7.62+<br>Vulnerable: 0.1.0-0.8.14, nginx/Windows 0.7.52-0.8.14"
    "</p></li>"
    "<li><p>Mai riparata<br>Severity: none<br>CVE-2099-2<br>"
    "Not vulnerable: none<br>Vulnerable: all</p></li></ul>")


def autoprova():
    """(grida, tace): i quattro lettori su dati costruiti apposta, nelle due direzioni."""
    voci = avvisi_nginx(_HTML_PROVA)
    grida = (len(voci) == 3 and e_vulnerabile("9.9.8", voci[0]) and e_vulnerabile("9.8.3", voci[0])
             and e_vulnerabile("0.7.61", voci[1]) and nginx_ha_riparazione(voci[0]))
    tace = (not e_vulnerabile("9.9.9", voci[0]) and not e_vulnerabile("9.8.4", voci[0])
            and not e_vulnerabile("10.0.1", voci[0]) and not e_vulnerabile("0.7.62", voci[1])
            and e_vulnerabile("9.9.9", voci[2]) and not nginx_ha_riparazione(voci[2]))
    try:
        avvisi_nginx(_HTML_PROVA.replace("1.0.0-9.9.8", "1.0.0 fino a 9.9.8"))
        grida = False                                    # una forma nuova deve FERMARE
    except ValueError:
        pass
    grida = grida and len(vulns_da_risposta({"vulns": [{"id": "PSF-X"}]})) == 1
    tace = tace and vulns_da_risposta({}) == []
    try:
        vulns_da_risposta([])
        grida = False
    except FonteMuta:
        pass
    con = {"affected": [{"package": {"ecosystem": "Alpine:v3.24", "name": "zlib"},
                         "ranges": [{"events": [{"introduced": "0"}, {"fixed": "1.4-r0"}]}]}]}
    senza = {"affected": [{"package": {"ecosystem": "Alpine:v3.24", "name": "zlib"},
                           "ranges": [{"events": [{"introduced": "0"}]}]}]}
    grida = grida and riparabile(con, "Alpine:v3.24", "zlib")
    tace = (tace and not riparabile(senza, "Alpine:v3.24", "zlib")
            and not riparabile(con, "Alpine:v3.23", "zlib"))
    ecc = {"file": "usr/lib/libz.so", "simboli_assenti": ("inflateBack9",),
           "scadenza": "2099-01-01", "motivo": "prova", "versione": "1.3.2-r1"}
    grida = grida and not eccezione_regge(dict(ecc, simboli_assenti=()),
                                          {"usr/lib/libz.so.1": b"x"}, "2026-11-24")[0]
    tace = tace and eccezione_regge(ecc, {"usr/lib/libz.so.1": b"..inflateBack.."}, "2026-11-24")[0]
    grida = (grida
             and not eccezione_regge(ecc, {"usr/lib/libz.so.1": b"inflateBack9"}, "2026-11-24")[0]
             and not eccezione_regge(ecc, {}, "2026-11-24")[0]
             and not eccezione_regge(ecc, {"usr/lib/libz.so.1": b"x"}, "2099-01-02")[0])
    # lo schema a piu' prove (26/11/2026): tace se reggono tutte, grida se ne cade una sola
    piu = {"motivo": "prova", "versione": "1.0-r0", "scadenza": "2099-01-01",
           "prove": ({"file": "usr/sbin/nginx", "esatto": True, "presenti": ("libssl",), "simboli_assenti": ("libexpat",)},
                     {"file": "etc/nginx/nginx.conf", "esatto": True, "simboli_assenti": ("load_module",)})}
    buoni = {"usr/sbin/nginx": b"libssl.so.3", "etc/nginx/nginx.conf": b"worker_processes auto;"}
    tace = tace and eccezione_regge(piu, buoni, "2026-11-26")[0]
    grida = (grida
             and not eccezione_regge(piu, dict(buoni, **{"etc/nginx/nginx.conf": b"load_module x.so;"}), "2026-11-26")[0]
             and not eccezione_regge(piu, {"usr/sbin/nginx": b"libssl.so.3"}, "2026-11-26")[0]
             and not eccezione_regge(piu, dict(buoni, **{"usr/sbin/nginx": b""}), "2026-11-26")[0])
    aperta ={"vulnerabili": [("da", (1, 31, 0))], "non_vulnerabili": [("nessuna",)]}
    vecchio = {"vulnerabili": [("fascia", (1, 21, 4), (1, 31, 10))],
               "non_vulnerabili": [("da", (1, 30, 8))]}
    grida = (grida and e_vulnerabile("1.31.10", aperta) and e_vulnerabile("1.31.10", vecchio))
    tace = tace and not e_vulnerabile("1.30.9", aperta) and not e_vulnerabile("1.30.8", vecchio)
    grida = grida and dividi_python(["PSF-1", "PSF-2"], ["PSF-2"], False) == (["PSF-1"], ["PSF-2"])
    tace = tace and dividi_python(["PSF-1"], [], True) == ([], ["PSF-1"])
    # Gli strati: il db scritto, poi cancellato da una cancellazione di cartella e riscritto;
    # una libreria cancellata con `.wh.` e una cartella svuotata con `.wh..wh..opq`.

    def _strato(voci):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for nome, dati in voci:
                info = tarfile.TarInfo(nome)
                info.size = len(dati)
                tf.addfile(info, io.BytesIO(dati))
        return buf.getvalue()
    osr = b"VERSION_ID=3.24.4\n"
    s1 = _strato([("etc/os-release", osr), ("lib/apk/db/installed", b"P:vecchio\nV:1-r0\n"),
                  ("usr/lib/libz.so.1", b"inflateBack9"), ("usr/lib/x/libz.so.9", b"y")])
    s2 = _strato([("lib/apk/.wh.db", b""), ("lib/apk/db/installed", b"P:nuovo\nV:2-r0\n"),
                  ("./usr/lib/.wh.libz.so.1", b""), ("usr/lib/x/.wh..wh..opq", b"")])
    ver, db2, file = leggi_apk([s1, s2], cerca=("usr/lib/libz.so", "usr/lib/x/"))
    tace = tace and ver == "3.24.4" and "nuovo" in db2 and "vecchio" not in db2 and file == {}
    db = "P:zlib\nV:1.3.2-r1\no:zlib\n\nP:libssl3\nV:3.5.9-r1\no:openssl\n"
    grida = grida and pacchetti_apk(db) == [("zlib", "1.3.2-r1", "zlib"),
                                            ("libssl3", "3.5.9-r1", "openssl")]
    return bool(grida), bool(tace)


# ── la misura ──────────────────────────────────────────────────────────────────────────
def misura():
    """(esito, denominatore, motivo, righe). Solleva FonteMuta se non ha potuto guardare."""
    with io.open(COMPOSE, encoding="utf-8") as f:
        compose = f.read()
    with io.open(DOCKERFILE, encoding="utf-8") as f:
        dockerfile = f.read()
    immagini = immagini_dal_codice(compose, dockerfile)
    rossi, righe = [], []
    pagina = _http(FONTE_NGINX).decode("utf-8", "replace")
    voci = avvisi_nginx(pagina)
    if len(voci) < MINIMO_AVVISI_NGINX:
        raise FonteMuta("nginx.org: %d avvisi letti, meno di %d" % (len(voci), MINIMO_AVVISI_NGINX))
    controprova = [x for x in voci if e_vulnerabile(CONTROPROVA_NGINX, x)]
    if not controprova:
        raise FonteMuta("controprova: nginx %s risulta senza falle" % CONTROPROVA_NGINX)
    if not avvisi_python(CONTROPROVA_PYTHON):
        raise FonteMuta("controprova: Python %s risulta senza avvisi" % CONTROPROVA_PYTHON)
    for nome, repo, impronta, attesa in immagini:
        tok, man, cfg = apri_immagine(repo, impronta)
        if nome == "nginx":
            ver = variabile(cfg, "NGINX_VERSION")
            if ver != attesa:
                raise FonteMuta("il compose dice nginx %s, l'immagine %s" % (attesa, ver))
            falle = [x for x in voci if e_vulnerabile(ver, x)]
            senza_n = [x for x in falle if not nginx_ha_riparazione(x)]
            falle = [x for x in falle if nginx_ha_riparazione(x)]
            righe.append("nginx %s: %d avvisi letti su nginx.org, %d con riparazione lo toccano, "
                         "%d senza (controprova %s: %d)"
                         % (ver, len(voci), len(falle), len(senza_n), CONTROPROVA_NGINX,
                            len(controprova)))
            righe += ["   senza riparazione (non fa rosso): nginx %s %s (%s)"
                      % (ver, x["cve"], x["titolo"][:60]) for x in senza_n]
            rossi += ["nginx %s: %s (%s)" % (ver, x["cve"], x["titolo"][:60]) for x in falle]
            strati = []
            for s in man.get("layers") or []:
                b = _http("%s/%s/blobs/%s" % (REGISTRO, repo, s["digest"]),
                          {"Authorization": "Bearer " + tok})
                _verifica(b, s["digest"], "strato")
                strati.append(b)
            ver_os, db, file = leggi_apk(strati, cerca=tuple(sorted(
                {f for e in ECCEZIONI.values() for f in file_delle_prove(e)})))
            eco = "Alpine:v%s" % ".".join(ver_os.split(".")[:2])
            n, v = CONTROPROVA_ALPINE
            if not osv_query({"package": {"name": n, "ecosystem": eco}, "version": v}):
                raise FonteMuta("controprova: %s %s risulta senza falle in %s" % (n, v, eco))
            pacchetti = pacchetti_apk(db)
            rip, senza, chiesti, riconosciuti = falle_alpine(pacchetti, eco)
            righe.append("%s dentro nginx: %d pacchetti d'origine chiesti a OSV (%d riconosciuti "
                         "anche da secdb), %d falle con riparazione, %d senza"
                         % (eco, chiesti, riconosciuti, len(rip), len(senza)))
            righe += ["   senza riparazione (non fa rosso): %s %s %s" % x for x in senza]
            oggi = time.strftime("%Y-%m-%d", time.gmtime())
            for o, ve, i in rip:
                ecc = ECCEZIONI.get((o, i))
                regge, perche = eccezione_regge(ecc, file, oggi) if ecc else (False, "")
                if regge and ecc.get("contesto_nginx"):
                    regge, perche_c = contesto_nginx(compose, cfg)
                    perche = perche if regge else perche_c
                # la versione del pacchetto DELLA FALLA (`ve`), non una per origine: due pacchetti della stessa
                # origine possono avere versioni diverse, e l'eccezione e' misurata su una sola (1/12/2026)
                if regge and ecc.get("versione") != ve:
                    regge, perche = False, ("vale per %s %s, la falla e' sulla %s"
                                            % (o, ecc.get("versione"), ve))
                if regge:
                    righe.append("   ECCEZIONE con prova (non fa rosso): %s %s %s -- %s; %s"
                                 % (o, ve, i, ecc["motivo"], perche))
                else:
                    rossi.append("%s %s %s: riparazione pubblicata in %s%s"
                                 % (o, ve, i, eco, (" (eccezione: %s)" % perche) if perche else ""))
        else:
            ver = variabile(cfg, "PYTHON_VERSION")
            if not ver.startswith(attesa + "."):
                raise FonteMuta("il Dockerfile dice python %s, l'immagine %s" % (attesa, ver))
            ids = avvisi_python(ver)
            ultima = ultima_del_ramo(attesa)
            if _v(ultima) < _v(ver):
                raise FonteMuta("cpython: l'ultima %s e' piu' vecchia della nostra %s"
                                % (ultima, ver))
            e_l_ultima = ultima == ver
            rip, senza = dividi_python(ids, [] if e_l_ultima or not ids else avvisi_python(ultima),
                                       e_l_ultima)
            righe.append("Python %s (base dell'app; ultima del ramo %s): %d avvisi sul suo "
                         "commit, %d riparati in una versione piu' nuova, %d senza riparazione"
                         % (ver, ultima, len(ids), len(rip), len(senza)))
            righe += ["   senza riparazione nel ramo (non fa rosso): Python %s %s" % (ver, i)
                      for i in senza]
            rossi += ["Python %s: %s riparato nella %s" % (ver, i, ultima) for i in rip]
    return not rossi, len(immagini), "; ".join(rossi), righe


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    print("=" * 86)
    print("🛡️  ESAME AVVISI — «nessuna immagine presa da fuori in una fascia Vulnerable» (blocco 3)")
    print("=" * 86)
    grida, tace = autoprova()
    print("  %-6s il metro si prova da solo  grida=%s · tace=%s"
          % ("OK" if (grida and tace) else "ROSSO", grida, tace))
    if "--autoprova" in argv:
        return 0 if (grida and tace) else 1
    try:
        testo_casella()
        with io.open(CI, encoding="utf-8") as f:
            ci_ok, ci_det = job_ci_quotidiano(f.read())
    except Exception as e:
        print("VERDETTO: ⛔ NON ESEGUIBILE — %s" % e)
        return 2
    print("  %-6s il job notturno  %s" % ("OK" if ci_ok else "ROSSO", ci_det))
    if not (grida and tace):
        print("VERDETTO: ⛔ NON ESEGUIBILE — l'autoprova non regge")
        return 2
    try:
        esito, denominatore, motivo, righe = misura()
    except Exception as e:  # noqa: BLE001 - qualunque guasto e' «non ha guardato» (2), mai «falla» (1)
        print("VERDETTO: ⛔ NON ESEGUIBILE — non ha guardato: %s: %s" % (type(e).__name__, e))
        print("::error title=Avvisi non letti::%s: %s" % (type(e).__name__, str(e)[:300]))
        return 2
    for r in righe:
        print("  " + r)
    if not ci_ok:
        esito = False
        motivo = "; ".join(x for x in (motivo, "job notturno: " + ci_det) if x)
    print("  casella %s  (denominatore %d immagini prese da fuori)%s"
          % ("☑" if esito else "☐", denominatore, ("\n     perche': %s" % motivo) if motivo else ""))
    print("  ⛔ COSA NON GUARDA:")
    for r in NON_GUARDA:
        print("     · %s" % r)
    if "--scrivi" in argv:
        scheda.registra(testo_casella(), esito=esito, denominatore=denominatore,
                        comando=COMANDO, ordine=BLOCCO, motivo=motivo or None)
        print("  🗂️  casella scritta%s" % ("" if esito else " (falsa, col motivo)"))
    if not esito:
        print("::error title=Falla con la riparazione pronta::%s" % motivo[:600])
    print("VERDETTO: %s" % ("✅ nessuna falla con la riparazione pronta" if esito
                            else "⛔ " + motivo[:300]))
    return 0 if esito else 1


if __name__ == "__main__":
    sys.exit(main())
