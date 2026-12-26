"""
Launcher LOCALE per il collaudo VISIVO (Playwright). NON e' produzione: monta un sistema con
DB temporanei, PAGA_STRUTTURA_ATTIVO=1, pubblica un annuncio a Roma che ACCETTA "paga in
struttura" con disponibilita', e serve il sito reale (deploy/) + API su una porta locale.
Cosi' il browser headless puo' percorrere Home -> ricerca -> checkout e vedere il box/radio.

Uso:  python collaudi/avvia_server_visivo.py [porta]      (default 8099)
Si ferma da solo dopo VISIVO_TTL secondi (default 900) per non restare appeso.
"""
import datetime
import json
import os
import sys
import tempfile
import threading

# gate acceso: la vetrina paga-in-struttura deve apparire nel checkout
os.environ["PAGA_STRUTTURA_ATTIVO"] = "1"
os.environ.setdefault("HOST_KEY", "hk")
os.environ.setdefault("ADMIN_KEY", "ak")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fase81_bootstrap_casavip import ConfigCasaVIP, crea_sistema           # noqa: E402
from fase83_server import crea_router, servi                               # noqa: E402
from fase163_accettazioni import CONTRATTO_HOST_VERSIONE, doc_sha256       # noqa: E402


def _provider_finto():
    """STRIPE_FINTO=1: il provider del banco risponde SENZA rete. La sessione e'
    DETERMINISTICA dal riferimento (che viaggia in client_reference_id): cosi' il
    collaudo del PIN (voucher_pin_checkin.js) puo' FORGIARE il webhook di pagamento
    col giusto `cs_` -- l'incasso simulato resta un incasso VERO per il prodotto
    (stesso handler, stessa firma HMAC, stessi archivi). Solo nei collaudi: mai in
    produzione, dove _fetch_reale parla con api.stripe.com. Misurato: senza questo
    gancio, nessuna prenotazione di banco puo' mai diventare 'pagato'."""
    import hashlib
    import re
    from urllib.parse import unquote
    def fetch_finto(url, body, headers):
        # IL RIMBORSO (pw1, 24/10): risponde come Stripe a un rimborso riuscito, con l'id
        # derivato dalla chiave d'idempotenza (stessa chiave -> stesso re_, come Stripe).
        # `collaudi/admin_rimborsa_browser.js` e' il suo cliente.
        if url.endswith("/v1/refunds"):
            k = str((headers or {}).get("Idempotency-Key") or "")
            return {"id": "re_test_" + hashlib.sha256(k.encode("utf-8")).hexdigest()[:16],
                    "object": "refund", "status": "succeeded"}
        if not isinstance(body, (bytes, bytearray)) or b"client_reference_id=" not in body:
            return {}                      # tutto il resto del provider: non servito qui
        m = re.search(rb"client_reference_id=([^&]+)", body)
        rif = unquote(m.group(1).decode("ascii", "replace")) if m else "sconosciuto"
        h = hashlib.sha256(rif.encode("utf-8")).hexdigest()
        return {"id": "cs_test_" + h[:16], "object": "checkout.session",
                "payment_intent": "pi_test_" + h[16:32],
                "url": "https://pagamento.finto/" + rif}
    return fetch_finto


def _prepara(porta):
    # ⛔ DOVE STANNO I DATABASE E' UNA COSA CHE IL BANCO DEVE POTER DIRE A CHI LO GIUDICA.
    # Fino al 2026-08-20 questa cartella era temporanea e senza nome, e `collaudi/giro_banco.py`
    # cercava i database solo in `/data` e `/app/data`, cioe' dentro il contenitore: su
    # qualunque macchina senza Docker CINQUE controlli sui soldi finivano «NON ESEGUITI» con
    # scritto accanto «il database sta in /data» -- una motivazione falsa, perche' il problema
    # era che il giudice cercava dove il giudicato non aveva mai scritto. Con `BANCO_DATI` la
    # cartella ha un nome che i due processi si scambiano, e quei controlli si MISURANO.
    d = os.environ.get("BANCO_DATI") or tempfile.mkdtemp(prefix="visivo_")
    os.makedirs(d, exist_ok=True)
    print("BANCO_DATI: %s" % d, flush=True)
    # ⛔ ANCHE LE FOTO STANNO NEL BANCO (2026-09-15). Senza, `UPLOAD_DIR` valeva il ripiego
    # relativo `data/uploads`, cioe' la cartella del PROGETTO sul computer di chi lancia: la
    # pulizia automatica all'avvio ci ha contato 680 «orfani» su 1220 file e si e' fermata solo
    # per il suo paracadute (piu' della meta'). Con meno orfani li avrebbe cancellati davvero.
    os.environ.setdefault("UPLOAD_DIR", os.path.join(d, "uploads"))
    os.makedirs(os.environ["UPLOAD_DIR"], exist_ok=True)
    sistema = crea_sistema(ConfigCasaVIP(
        abilitato=True, segreto_hmac=b"V" * 32, con_registrazione_host=True,
        db_catalogo=f"{d}/c.db", db_inventario=f"{d}/i.db", db_registro_host=f"{d}/r.db",
        db_accettazioni=f"{d}/acc.db", db_pendenti=f"{d}/p.db",
        # ⛔ I NOMI DI QUESTI DUE NON SONO LIBERI: `giro_banco.db(nome)` apre `nome + ".db"`,
        # quindi `payout.db` e `finanza.db`. Con `pay.db` il file c'era e non lo trovava nessuno.
        db_payout=f"{d}/payout.db",
        # ⛔ ERA `:memory:` PER OMISSIONE, ed e' il difetto piu' grosso dei due: il libro
        # giornale del banco viveva nella RAM del server e moriva con lui. I quattro controlli
        # contabili non erano «saltati per colpa di Docker»: non avevano niente da leggere,
        # da nessuna parte. E' il modo di rompersi n. 1 (dati effimeri) dentro lo strumento
        # che esiste per scoprirlo.
        db_finanza=f"{d}/finanza.db",
        # ⛔ ANCHE IL CHECK-IN ERA `:memory:` PER OMISSIONE (visto il 1/10): l'interruttore del
        # check-in online vive in un file accanto al suo archivio, e in memoria non ha dove
        # scriversi. In produzione e' su file (DB_CHECKIN=/data/checkin.db).
        db_checkin=f"{d}/checkin.db",
        db_garanzia=f"{d}/g.db", db_tassa_comunale=f"{d}/t.db",
        # la password del super-admin viene dall'ambiente, cosi' chi giudica il banco puo'
        # usare LA STESSA senza ricopiarla in un secondo posto (una copia resta indietro il
        # giorno che cambia); il valore di prima resta come ripiego dichiarato.
        bunker_password=os.environ.get("BUNKER_PASSWORD", "SuperPw@1"),
        commissione_bps=1000,
        # ⛔ PILOTABILI DALL'AMBIENTE (2026-08-10), con gli stessi valori di prima come
        # ripiego: erano incisi qui dentro, e `collaudi/giro_banco.py` — che parla con
        # QUESTO server e legge le chiavi dal PROPRIO ambiente — non riusciva a far pagare
        # nemmeno una prenotazione: chiave finta -> nessun link -> la macchina si rifiuta
        # (fail-safe giusto). Il giro finiva "0 pagate" e misurava la configurazione del
        # banco invece del prodotto. E con `psp_bps=0` la tariffa tecnica non veniva
        # nemmeno esercitata.
        psp_bps=int(os.environ.get("PAGAMENTO_BPS", "0") or 0),
        psp_bps_valuta_estera=int(os.environ.get("PAGAMENTO_BPS_ESTERA", "0") or 0),
        psp_fisso_cents=int(os.environ.get("PAGAMENTO_FISSO_CENTS", "0") or 0),
        stripe_secret_key=os.environ.get("STRIPE_SECRET_KEY", "sk_test_visivo"),
        stripe_webhook_secret=os.environ.get("STRIPE_WEBHOOK_SECRET", "whsec_v"),
        stripe_success_url="http://localhost/ok",
        stripe_cancel_url="http://localhost/no"))
    r = crea_router(sistema, host_key="hk", admin_key="ak",
                    base_url="http://127.0.0.1:%d" % porta)

    def g(m, p, b=None, h=None):
        return r.gestisci(m, p, {}, json.dumps(b) if b is not None else None, h or {})

    _, c = g("POST", "/api/host/registrazione",
             {"email": "host@visivo.it", "password": "password1", "accetta_termini": True,
              "accetta_clausole": True, "accetta_privacy": True, "doc_sha256": doc_sha256(),
              "versione": CONTRATTO_HOST_VERSIONE})
    tok = c["token"]
    # UN HOST CHE DEVE RIACCETTARE (consegne 30, punto a): iscritto SENZA le prove firmate dei
    # consensi, come chi si e' registrato prima di una versione nuova del contratto. Il suo
    # pannello mostra la scheda della ri-accettazione: `collaudi/riaccetta_browser.js` la preme.
    sistema.registro_host.registra("riaccetta@visivo.it", "password1", accetta_termini=True)
    # annuncio a Roma con coordinate (per la ricerca) + accetta paga in struttura (default ON)
    g("POST", "/api/host/pubblica",
      {"slug": "attico-roma-visivo", "titolo": "Attico Vista Colosseo", "citta": "Roma",
       "paese": "IT", "cin": "IT058091C2X5V0ABCD", "prezzo_notte_cents": 18000, "capacita": 4,
       "lat_micro": 41902782, "lon_micro": 12496366, "camere": 2, "bagni": 1,
       "servizi": ["wifi", "aria_condizionata", "cucina"],
       "politica_cancellazione": "flessibile"}, {"X-Host-Token": tok})
    oggi = datetime.date.today()
    g("POST", "/api/host/disponibilita_range",
      {"alloggio_id": "attico-roma-visivo", "da": oggi.isoformat(),
       "a": (oggi + datetime.timedelta(days=120)).isoformat(),
       "unita_totali": 3, "prezzo_netto_cents": 18000}, {"X-Host-Token": tok})
    # IL BUONO DELLA LISTA D'ATTESA (25/12/2026): il sito non lo consegna nella risposta, arriva solo
    # nella casella di posta, che un banco non ha. E' lo stesso che partirebbe con l'email (uno per
    # persona e citta'): `percorso_ospite_host.js`, atto «buono», lo legge da questo file.
    with open(os.path.join(tempfile.gettempdir(), "bookinvip_buono_visivo_%d.txt" % porta), "w",
              encoding="ascii") as f:
        f.write(sistema.domanda.emette_credito_fondatore("buono.percorso@visivo.it", "Matera"))
    if os.environ.get("STRIPE_FINTO", "") == "1":
        # il provider del banco crea sessioni deterministiche senza rete: legge
        # _provider_finto() in testa al file (voucher_pin_checkin.js e' il suo cliente)
        sistema.stripe._fetch = _provider_finto()
        print("STRIPE_FINTO: provider del banco senza rete, sessioni deterministiche",
              flush=True)
    # ⛔ LA RILETTURA DELLO STATO (casella 10, 2026-09-27) E' SIMULATA SOLO QUI, E LO DICE.
    #    Il gestore dei webhook conferma solo cio' che Stripe, riletto, dice pagato. Un banco
    #    non puo' completare un Checkout senza browser: con la chiave finta di serie la
    #    sessione non esiste, con STRIPE_FINTO nemmeno, con una chiave di PROVA vera esiste
    #    ma nessuno la paga. In tutti e tre i casi il pagamento del banco e' simulato per
    #    costruzione (e' il webhook firmato che il banco manda), quindi la rilettura risponde
    #    come Stripe dopo il pagamento. Mai con una chiave viva; mai in produzione (collaudi/
    #    non entra nell'immagine). La rilettura vera la provano test_webhook_rilettura_stato
    #    e test_fase85_pagamenti_stripe.
    if sistema.stripe is not None and sistema.config.stripe_secret_key.startswith("sk_test_"):
        sistema.stripe.stato_sessione = (
            lambda sessione: "paid" if isinstance(sessione, str) and sessione.startswith("cs_")
            else "")
        # g4 (29/11): un evento SENZA `payment_intent` fa rileggere al webhook il pagamento
        # dietro la sessione. Il banco non ne ha (la sessione non esiste), e lo dice come
        # Stripe: «nessun pagamento dietro» (ok, pi vuoto). Senza pagamento gia' tenuto il
        # webhook conferma come prima: e' il caso B di `admin_rimborsa_browser.js` (pagata
        # senza payment_intent -> «da restituire a mano»). Gli eventi COL payment_intent non
        # rileggono niente. La rilettura vera la prova test_fase83_server (prove `test_g4_*`).
        sistema.stripe.pagamento_della_sessione = (
            lambda sessione: {"ok": True, "pi": "", "stato": "", "incassabile_cents": 0,
                              "motivo": ""})
        print("RILETTURA SIMULATA: il banco non completa un Checkout, la sessione risulta "
              "pagata e senza pagamento dietro (chiave di prova, solo collaudi)", flush=True)
    return sistema


def main():
    porta = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    sistema = _prepara(porta)
    ttl = int(os.environ.get("VISIVO_TTL", "900"))
    # auto-stop: non restare appeso oltre il TTL
    threading.Timer(ttl, lambda: os._exit(0)).start()
    print("SERVER VISIVO pronto su http://127.0.0.1:%d (TTL %ds) - annuncio: Roma" % (porta, ttl),
          flush=True)
    servi(sistema, host="127.0.0.1", porta=porta, cartella_statica="deploy",
          host_key="hk", admin_key="ak", base_url="http://127.0.0.1:%d" % porta)


if __name__ == "__main__":
    main()
