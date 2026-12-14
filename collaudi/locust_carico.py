"""GLI OSPITI DELL'ESAME DEL CARICO (Locust). Non si lancia a mano: lo lancia
`collaudi/esame_carico.py`, che accende il server, legge cosa scrive questo file e giudica.

Gira nel Python di Locust (`strumenti_verifica\\locust_venv`, fuori dal repository) e NON importa
niente del progetto: parla col server solo da fuori, via HTTP, come un ospite vero, e con lo
Stripe di PROVA come la pagina di pagamento. Ogni ospite: preventivo -> prenotazione -> paga su
Stripe (una carta su `CARICO_RIFIUTATA_OGNI` e' rifiutata) -> manda la notifica di Stripe DUE volte
nello stesso istante, piu' una seconda notifica diversa per lo stesso fatto. Tutto quello che vede
lo scrive, una riga per ospite, in `CARICO_REGISTRO`: il giudizio lo da' l'esame, non Locust.

⛔ La chiave arriva da `CARICO_CHIAVE` (solo nell'ambiente di questo processo), non si stampa mai,
   e una chiave che non e' di PROVA ferma tutto.
"""
import hashlib
import hmac
import itertools
import json
import os
import random
import time
import uuid

import gevent
import requests
from locust import HttpUser, constant_pacing, events, task

CHIAVE = os.environ.get("CARICO_CHIAVE", "")
if not CHIAVE.startswith("sk_test_"):
    raise SystemExit("locust_carico: serve una chiave di PROVA (sk_test_)")
WH = os.environ["CARICO_WH"]
REGISTRO = os.environ["CARICO_REGISTRO"]
RIFIUTATA_OGNI = int(os.environ.get("CARICO_RIFIUTATA_OGNI", "8"))
PACING = float(os.environ.get("CARICO_PACING_S", "10"))
ATTESA_STRIPE_S = float(os.environ["CARICO_ATTESA_STRIPE_S"])
with open(os.environ["CARICO_BANCO"], encoding="utf-8") as _f:
    BANCO = json.load(_f)
STRIPE = "https://api.stripe.com/v1/payment_intents"
_contatore = itertools.count(1)
_uscita = open(REGISTRO, "a", encoding="utf-8")


@events.quitting.add_listener
def _chiudi(environment, **_kw):
    _uscita.close()


def _corpo(r):
    try:
        return r.json()
    except Exception:
        return None


def _gestita(status, corpo):
    """Un 5xx e' GESTITO solo se e' un 503 col suo codice d'errore scritto (Stripe ritenta)."""
    return status == 503 and isinstance(corpo, dict) and bool(corpo.get("errore"))


def _firma(payload, ts):
    mac = hmac.new(WH.encode("utf-8"), ("%d.%s" % (ts, payload)).encode("utf-8"),
                   hashlib.sha256).hexdigest()
    return "t=%d,v1=%s" % (ts, mac)


def _paga(totale, rifiutata, rif):
    """Un PaymentIntent VERO di prova. Su 429 di Stripe si riprova come fa un client serio."""
    dati = {"amount": str(totale), "currency": "eur",
            "payment_method": "pm_card_chargeDeclined" if rifiutata else "pm_card_visa",
            "confirm": "true", "description": "esame carico BookinVIP (prova) " + rif,
            "automatic_payment_methods[enabled]": "true",
            "automatic_payment_methods[allow_redirects]": "never"}
    idem = "carico-" + rif
    for tentativo in range(6):
        try:
            r = requests.post(STRIPE, data=dati, timeout=40,
                              headers={"Authorization": "Bearer " + CHIAVE, "Idempotency-Key": idem})
        except Exception as e:
            esito = {"errore_rete": type(e).__name__}
            gevent.sleep(1 + tentativo)
            continue
        corpo = _corpo(r) or {}
        if r.status_code == 429:
            esito = {"http": 429}
            gevent.sleep(1 + tentativo)
            continue
        if r.status_code == 200:
            return {"pi": corpo.get("id", ""), "stato": corpo.get("status", ""), "http": 200}
        pi = ((corpo.get("error") or {}).get("payment_intent") or {})
        return {"pi": pi.get("id", ""), "stato": pi.get("status", ""), "http": r.status_code,
                "codice": (corpo.get("error") or {}).get("code", "")}
    return dict(esito, pi="", stato="")


class OspiteChePaga(HttpUser):
    wait_time = constant_pacing(PACING)

    def _chiedi(self, metodo, percorso, corpo, risposte, nome, intestazioni=None, attesa=None):
        with self.client.request(metodo, percorso, data=corpo if isinstance(corpo, str) else None,
                                 json=None if isinstance(corpo, str) else corpo, timeout=attesa,
                                 headers=intestazioni, name=nome, catch_response=True) as r:
            dato = _corpo(r)
            st = r.status_code or 0
            if st == 0 and "Timeout" in type(getattr(r, "error", None)).__name__:
                st = -1             # -1 = Stripe smette di aspettare: per lui e' una consegna fallita
                risposte.append([nome, st, False, "oltre %ss" % attesa])
                r.success()         # non e' un 5xx: lo giudica l'esame, e Stripe ritentera'
                return st, None
            risposte.append([nome, st, _gestita(st, dato),
                             (dato.get("sottocodice") or dato.get("errore") or "")
                             if isinstance(dato, dict) and st >= 400 else ""])
            if st == 0 or (st >= 500 and not _gestita(st, dato)):
                r.failure("5xx non gestito o connessione rotta: %s" % st)
            else:
                r.success()
            return st, dato

    def _notifica(self, payload, risposte):
        ts = int(time.time())
        st, dato = self._chiedi("POST", "/api/payments/webhook", payload, risposte, "webhook",
                                {"Stripe-Signature": _firma(payload, ts),
                                 "Content-Type": "application/json"}, attesa=ATTESA_STRIPE_S)
        return st

    @task
    def prenota_e_paga(self):
        risposte = []
        riga = {"t": time.time(), "risposte": risposte}
        try:
            slug = random.choice(BANCO["slug"])
            giorno = random.randrange(BANCO["giorni"])
            ci = time.strftime("%Y-%m-%d", time.gmtime(BANCO["inizio_ts"] + giorno * 86400))
            co = time.strftime("%Y-%m-%d", time.gmtime(BANCO["inizio_ts"] + (giorno + 2) * 86400))
            st, q = self._chiedi("POST", "/api/concierge/quote",
                                 {"alloggio_id": slug, "check_in": ci, "check_out": co, "party": 2},
                                 risposte, "quote")
            if st != 200 or not isinstance(q, dict) or not q.get("quote_token"):
                return
            st, bk = self._chiedi("POST", "/api/concierge/book",
                                  {"quote_token": q["quote_token"],
                                   "email": "ospite.carico@bookinvip.com"}, risposte, "book")
            if st != 201 or not isinstance(bk, dict) or not bk.get("riferimento"):
                return
            rif, totale = bk["riferimento"], int(q["totale_cents"])
            rifiutata = next(_contatore) % RIFIUTATA_OGNI == 0
            riga.update(rif=rif, totale=totale, carta="rifiutata" if rifiutata else "buona")
            pag = _paga(totale, rifiutata, rif)
            riga["pagamento"] = pag
            pi_ = pag.get("pi") or ""
            if not pi_.startswith("pi_"):
                return
            eventi = []
            for _ in range(2):          # due Event diversi di Stripe per lo stesso fatto
                evt = "evt_carico_" + uuid.uuid4().hex
                payload = json.dumps({"id": evt, "type": "checkout.session.completed",
                                      "data": {"object": {"id": "cs_" + pi_, "payment_intent": pi_,
                                                          "metadata": {"riferimento": rif}}}})
                eventi.append({"evt": evt, "payload": payload, "stati": []})
            primo = eventi[0]
            # lo STESSO evento due volte nello stesso istante, e il secondo evento insieme
            g = [gevent.spawn(self._notifica, primo["payload"], risposte) for _ in range(2)]
            g.append(gevent.spawn(self._notifica, eventi[1]["payload"], risposte))
            gevent.joinall(g)
            primo["stati"] = [g[0].value, g[1].value]
            eventi[1]["stati"] = [g[2].value]
            riga["eventi"] = eventi
        finally:
            _uscita.write(json.dumps(riga) + "\n")
            _uscita.flush()
