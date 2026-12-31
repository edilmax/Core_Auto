"""L'ESAME DELLA CASELLA DEI CAMPI DI STRIPE (blocco 1) — «i campi degli oggetti di Stripe che il
nostro codice legge (sessione di Checkout, PaymentIntent, evento, rimborso, trasferimento, bonifico,
contestazione) esistono nella descrizione ufficiale pubblicata da Stripe (OpenAPI, alla versione API
che usiamo): un campo che leggiamo e Stripe non manda piu' fa fallire la prova».

    python collaudi/esame_campi_stripe.py             misura e MOSTRA
    python collaudi/esame_campi_stripe.py --scrivi    misura e SCRIVE nella scheda (anche un rosso)
    python collaudi/esame_campi_stripe.py --elenca    le chiavi lette e NON classificate (per chi
                                                      aggiorna l'elenco), non giudica e non scrive
    python collaudi/esame_campi_stripe.py --autoprova i guasti finti, nelle due direzioni

LA VERSIONE. Sui due conti (vero e di prova) l'API e' `2026-05-27.dahlia` (misurato il 18/12/2026:
eventi del conto vero e intestazione `Stripe-Version` del conto di prova). La descrizione ufficiale
di QUELLA versione e' `openapi/spec3.json` del repository `stripe/openapi` al rilascio v2323 (il
rilascio dopo, v2324, passa a 2026-06-24.dahlia): impronta sha256 fissata qui sotto. Dentro la
stessa versione Stripe aggiunge campi ma non ne toglie (docs.stripe.com/upgrades, cambi
«backward-compatible»): un campo che c'e' qui, a questa versione, Stripe continua a mandarlo.

COME E' FATTO. `VOCI` e' l'elenco, scritto leggendo il codice, di ogni campo di Stripe che la
produzione legge: (oggetto, percorso del campo, modulo:funzione, valori confrontati). Per ognuna:
  1. il percorso esiste nell'oggetto della descrizione di Stripe (anche dentro i campi espandibili,
     le liste e le mappe come `metadata`);
  2. i valori con cui il codice confronta il campo (es. «paid», «lost») sono fra quelli che Stripe
     dichiara per quel campo;
  3. LA FUNZIONE LO LEGGE DAVVERO: ogni pezzo del percorso e' letto in quella funzione con
     ["pezzo"] o .get("pezzo") (eccezioni scritte: `LETTE_CON_VARIABILE`, vuota), e ogni valore
     confrontato compare come testo (se il codice cambia, la voce diventa rossa invece di mentire).
     Le funzioni si chiamano col nome della classe quando il nome da solo non basta
     («StripeProvider.verifica_webhook»): un nome doppio e' rosso;
  4. NIENTE SFUGGE ALL'ELENCO: in ogni funzione dei moduli di Stripe, ogni chiave letta con
     ["chiave"] o .get("chiave") e' o un campo di una voce di quella funzione o una chiave NOSTRA
     dichiarata (`NOSTRE`); nel server (fase83, 15.000 righe) lo stesso vale per ogni funzione che
     nomina un evento di Stripe o apre `data.object`;
  5. NESSUN MODULO SFUGGE ALL'ELENCO DEI MODULI: ogni modulo di produzione (fase*.py,
     main_casavip.py) che scrive l'indirizzo api.stripe.com, importa la libreria `stripe` o importa
     `STRIPE_URL` deve stare in `MODULI_STRIPE` (variant-analysis del 18/12: `fase104_gateway_asia`
     legge la sessione di Checkout e l'elenco non lo aveva).

⛔ D18: `precondizioni()` ferma il giro (descrizione mancante o con un'impronta diversa, elenco
vuoto, casella non trovata); `--autoprova` nelle due direzioni; `NON_GUARDA`; guardia
`test_pipeline_ci.TestLEsameDeiCampiDiStripeNonPuoBARARE`.
"""
import ast
import hashlib
import json
import os
import re
import sys
import urllib.request

QUI = os.path.dirname(os.path.abspath(__file__))
RADICE = os.path.dirname(QUI)
for _p in (RADICE, QUI):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import scheda                       # noqa: E402
from piano import BLOCCHI           # noqa: E402

BLOCCO_SOLDI = 1
COMANDO = "python collaudi/esame_campi_stripe.py --scrivi"
VERSIONE_API = "2026-05-27.dahlia"
RILASCIO = "v2323"
URL_SPEC = "https://raw.githubusercontent.com/stripe/openapi/%s/openapi/spec3.json" % RILASCIO
SHA256_SPEC = "7c7b7b0c3b02c899fb3a0301d99b8489b9e5f7bfd2ca699994b459abc09914e8"
# Dove sta la copia sul PC del fondatore (scaricata il 18/12/2026); in CI si scarica in una
# cartella temporanea e vale solo se l'impronta e' quella sopra.
COPIA_PC = os.path.join(os.path.expanduser("~"), "strumenti_verifica", "scaricati",
                        "stripe_openapi_" + RILASCIO, "spec3.json")

# I moduli che parlano con Stripe: in questi OGNI funzione che legge chiavi e' classificata.
MODULI_STRIPE = (
    "fase35_pagamenti", "fase85_pagamenti_stripe", "fase87_stripe_webhook",
    "fase101_stripe_connect", "fase143_kyc_host", "fase181_audit_console",
    "fase182_riconciliazione", "fase183_carta_offsession",
    "fase104_gateway_asia",         # pagamenti Asia: oggi nessun modulo di produzione lo importa
)
# Nel server si classificano le funzioni che nominano un evento di Stripe o aprono data.object.
SERVER = "fase83_server"
# Come si riconosce un modulo che parla con Stripe (controllo 5).
PARLA_CON_STRIPE = re.compile(r"api\.stripe\.com|^\s*(?:import|from)\s+stripe\b|\bSTRIPE_URL\b", re.MULTILINE)
# (R8 del 18/12: prima l'import di STRIPE_URL su piu' righe, fra parentesi, sfuggiva.)
EVENTO_STRIPE = re.compile(r"^(checkout\.session|charge|payout|transfer|payment_intent|account|"
                           r"identity\.verification_session|refund|invoice|customer|setup_intent|"
                           r"payment_method|balance|capability|person|external_account|topup|"
                           r"application_fee|mandate|review|radar\.early_fraud_warning)\.[a-z_.]+$")
# Le eccezioni al controllo 3 «letto davvero»: ("modulo:funzione", campo) per un campo letto con una
# chiave in una variabile (`m.get(campo)`), per cui basta che il nome compaia come testo. Oggi nessuna.
LETTE_CON_VARIABILE = ()

# (oggetto della descrizione di Stripe | "GET /v1/...", percorso, "modulo:funzione", valori)
# Nel percorso: «*» = una chiave qualsiasi di una mappa (metadata), «[]» = un elemento di lista.
VOCI = (
    # --- sessione di Checkout -----------------------------------------------------------------
    ("checkout.session", "url", "fase85_pagamenti_stripe:crea_sessione", ()),
    ("checkout.session", "url", "fase85_pagamenti_stripe:crea_sessione_anticipo", ()),
    ("checkout.session", "status", "fase85_pagamenti_stripe:chiudi_sessione", ("expired", "complete")),
    ("checkout.session", "payment_intent", "fase85_pagamenti_stripe:pagamento_della_sessione", ()),
    ("checkout.session", "payment_status", "fase85_pagamenti_stripe:stato_sessione", ()),
    ("checkout.session", "payment_status", "fase181_audit_console:stripe_session_fetch", ()),
    ("checkout.session", "status", "fase181_audit_console:stripe_session_fetch", ()),
    ("checkout.session", "url", "fase183_carta_offsession:crea_link_carta", ()),
    ("checkout.session", "url", "fase104_gateway_asia:crea_link", ()),
    ("checkout.session", "customer", "fase183_carta_offsession:dettagli_da_sessione", ()),
    ("checkout.session", "setup_intent.payment_method", "fase183_carta_offsession:dettagli_da_sessione", ()),
    ("checkout.session", "customer", "fase183_carta_offsession:dettagli_pagamento_da_sessione", ()),
    ("checkout.session", "payment_intent.payment_method",
     "fase183_carta_offsession:dettagli_pagamento_da_sessione", ()),
    ("checkout.session", "payment_intent.status", "fase182_riconciliazione:stripe_sessioni_pagate", ("succeeded",)),
    ("checkout.session", "payment_status", "fase182_riconciliazione:stripe_sessioni_pagate", ("paid",)),
    ("checkout.session", "metadata.*", "fase182_riconciliazione:stripe_sessioni_pagate", ()),
    ("checkout.session", "amount_total", "fase182_riconciliazione:stripe_sessioni_pagate", ()),
    ("checkout.session", "currency", "fase182_riconciliazione:stripe_sessioni_pagate", ()),
    ("checkout.session", "payment_status", "fase35_pagamenti:StripeProvider.verifica_webhook", ("paid",)),
    ("checkout.session", "metadata.*", "fase35_pagamenti:StripeProvider.verifica_webhook", ()),
    ("checkout.session", "client_reference_id", "fase35_pagamenti:StripeProvider.verifica_webhook", ()),
    ("checkout.session", "payment_intent", "fase35_pagamenti:StripeProvider.verifica_webhook", ()),
    ("checkout.session", "metadata.*", "fase83_server:_webhook_stripe", ()),
    ("checkout.session", "payment_intent", "fase83_server:_webhook_stripe", ()),
    ("checkout.session", "id", "fase83_server:_webhook_stripe", ()),
    ("checkout.session", "amount_total", "fase83_server:_webhook_stripe", ()),
    ("checkout.session", "currency", "fase83_server:_webhook_stripe", ()),
    # --- PaymentIntent, addebito, movimento di saldo -------------------------------------------
    ("payment_intent", "amount_capturable", "fase85_pagamenti_stripe:pagamento_della_sessione", ()),
    ("payment_intent", "status", "fase85_pagamenti_stripe:pagamento_della_sessione", ()),
    ("payment_intent", "status", "fase85_pagamenti_stripe:stato_pagamento", ()),
    ("payment_intent", "latest_charge.payment_method_details.card.fingerprint",
     "fase85_pagamenti_stripe:impronta_carta", ()),
    ("payment_intent", "latest_charge", "fase85_pagamenti_stripe:addebito_di", ()),
    ("payment_intent", "latest_charge.disputed", "fase85_pagamenti_stripe:contestazione_di", ()),
    ("payment_intent", "status", "fase85_pagamenti_stripe:commissione_effettiva", ()),
    ("payment_intent", "latest_charge.balance_transaction.fee", "fase85_pagamenti_stripe:commissione_effettiva", ()),
    ("payment_intent", "latest_charge.balance_transaction.net", "fase85_pagamenti_stripe:commissione_effettiva", ()),
    ("payment_intent", "latest_charge.balance_transaction.currency",
     "fase85_pagamenti_stripe:commissione_effettiva", ()),
    ("payment_intent", "status", "fase183_carta_offsession:addebita", ()),
    # --- rimborsi ------------------------------------------------------------------------------
    ("refund", "status", "fase85_pagamenti_stripe:rimborsa", ()),
    ("GET /v1/refunds", "data", "fase85_pagamenti_stripe:rimborsi_di", ()),
    ("refund", "amount", "fase85_pagamenti_stripe:rimborsi_di", ()),
    ("refund", "status", "fase85_pagamenti_stripe:rimborsi_di", ("succeeded",)),
    # --- errori di Stripe ----------------------------------------------------------------------
    ("error", "error.code", "fase85_pagamenti_stripe:_motivo_errore", ()),
    ("error", "error.message", "fase85_pagamenti_stripe:_motivo_errore", ()),
    ("error", "error.code", "fase85_pagamenti_stripe:_in_breve", ()),
    ("error", "error.message", "fase85_pagamenti_stripe:_in_breve", ()),
    ("error", "error", "fase85_pagamenti_stripe:rimborsa", ()),
    ("error", "error.type", "fase101_stripe_connect:_post", ()),
    ("error", "error.code", "fase101_stripe_connect:_post", ()),
    ("error", "error.message", "fase101_stripe_connect:_post", ()),
    ("error", "error", "fase101_stripe_connect:trasferisci", ()),
    ("error", "error.code", "fase183_carta_offsession:addebita", ()),
    ("error", "error.type", "fase183_carta_offsession:addebita", ()),
    ("error", "error.payment_intent.id", "fase183_carta_offsession:addebita", ()),
    # --- conto dell'host, trasferimento, bonifico in banca -------------------------------------
    ("account", "payouts_enabled", "fase101_stripe_connect:stato_account", ()),
    ("account", "details_submitted", "fase101_stripe_connect:stato_account", ()),
    ("account_link", "url", "fase101_stripe_connect:link_onboarding", ()),
    ("transfer", "reversed", "fase101_stripe_connect:_tornato_tutto", ()),
    ("transfer", "amount_reversed", "fase101_stripe_connect:_tornato_tutto", ()),
    ("transfer", "amount", "fase101_stripe_connect:_tornato_tutto", ()),
    ("GET /v1/transfers", "data", "fase101_stripe_connect:bonifico_di", ()),
    ("GET /v1/transfers", "has_more", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "metadata.*", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "id", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "amount", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "currency", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "reversed", "fase101_stripe_connect:bonifico_di", ()),
    ("transfer", "amount_reversed", "fase101_stripe_connect:bonifico_di", ()),
    ("GET /v1/payouts", "data", "fase101_stripe_connect:_lista", ()),
    ("GET /v1/payouts", "has_more", "fase101_stripe_connect:_lista", ()),
    ("GET /v1/balance_transactions", "data", "fase101_stripe_connect:_lista", ()),
    ("GET /v1/balance_transactions", "has_more", "fase101_stripe_connect:_lista", ()),
    ("transfer", "amount_reversed", "fase101_stripe_connect:stato_versamento", ()),
    ("transfer", "reversed", "fase101_stripe_connect:stato_versamento", ()),
    ("transfer", "amount", "fase101_stripe_connect:stato_versamento", ()),
    ("transfer", "destination_payment", "fase101_stripe_connect:stato_versamento", ()),
    ("transfer", "created", "fase101_stripe_connect:stato_versamento", ()),
    ("payout", "reconciliation_status", "fase101_stripe_connect:stato_versamento", ("completed",)),
    ("payout", "status", "fase101_stripe_connect:stato_versamento", ("failed", "canceled", "paid")),
    ("payout", "id", "fase101_stripe_connect:stato_versamento", ()),
    ("payout", "arrival_date", "fase101_stripe_connect:stato_versamento", ()),
    ("payout", "failure_balance_transaction", "fase101_stripe_connect:stato_versamento", ()),
    ("payout", "failure_code", "fase101_stripe_connect:stato_versamento", ()),
    ("balance_transaction", "source", "fase101_stripe_connect:stato_versamento", ()),
    ("balance_transaction", "id", "fase101_stripe_connect:stato_versamento", ()),
    ("transfer", "metadata.*", "fase83_server:_bonifico_tornato", ()),
    ("transfer", "id", "fase83_server:_bonifico_tornato", ()),
    ("transfer", "amount_reversed", "fase83_server:_bonifico_tornato", ()),
    ("transfer", "id", "fase83_server:_webhook_stripe", ()),
    ("transfer", "amount_reversed", "fase83_server:_webhook_stripe", ()),
    # --- riconciliazione ----------------------------------------------------------------------
    ("GET /v1/checkout/sessions", "data", "fase182_riconciliazione:_pagina", ()),
    ("GET /v1/checkout/sessions", "has_more", "fase182_riconciliazione:_pagina", ()),
    ("GET /v1/balance_transactions", "data", "fase182_riconciliazione:_pagina", ()),
    ("GET /v1/balance_transactions", "has_more", "fase182_riconciliazione:_pagina", ()),
    ("balance_transaction", "reporting_category", "fase182_riconciliazione:stripe_somme_balance", ()),
    ("balance_transaction", "type", "fase182_riconciliazione:stripe_somme_balance", ()),
    ("balance_transaction", "exchange_rate", "fase182_riconciliazione:stripe_somme_balance", ()),
    ("balance_transaction", "currency", "fase182_riconciliazione:stripe_somme_balance", ()),
    ("balance_transaction", "amount", "fase182_riconciliazione:stripe_somme_balance", ()),
    # --- identita' dell'host (Stripe Identity) -------------------------------------------------
    ("identity.verification_session", "id", "fase143_kyc_host:stripe_identity_crea", ()),
    ("identity.verification_session", "url", "fase143_kyc_host:stripe_identity_crea", ()),
    ("identity.verification_session", "status", "fase143_kyc_host:stripe_identity_stato", ()),
    ("identity.verification_session", "metadata.*", "fase83_server:_webhook_stripe", ()),
    ("identity.verification_session", "status", "fase83_server:_webhook_stripe", ()),
    # --- eventi (notifiche) e contestazioni ----------------------------------------------------
    ("event", "type", "fase35_pagamenti:StripeProvider.verifica_webhook", ()),
    ("event", "data.object", "fase35_pagamenti:StripeProvider.verifica_webhook", ()),
    ("event", "type", "fase87_stripe_webhook:gestisci_webhook", ()),
    ("event", "data", "fase87_stripe_webhook:gestisci_webhook", ()),
    ("notification_event_data", "object", "fase83_server:_webhook_stripe", ()),
    ("checkout.session", "mode", "fase83_server:_webhook_stripe", ("setup",)),
    # --- gli identificativi letti per controllare che la risposta sia quella chiesta ------------
    ("payment_intent", "id", "fase85_pagamenti_stripe:_gesto", ()),
    ("payment_intent", "status", "fase85_pagamenti_stripe:_gesto", ()),
    ("payment_intent", "latest_charge.id", "fase85_pagamenti_stripe:addebito_di", ()),
    ("checkout.session", "id", "fase85_pagamenti_stripe:chiudi_sessione", ()),
    ("payment_intent", "id", "fase85_pagamenti_stripe:contestazione_di", ()),
    ("checkout.session", "id", "fase85_pagamenti_stripe:pagamento_della_sessione", ()),
    ("payment_intent", "id", "fase85_pagamenti_stripe:pagamento_della_sessione", ()),
    ("refund", "id", "fase85_pagamenti_stripe:rimborsa", ()),
    ("payment_intent", "id", "fase85_pagamenti_stripe:stato_pagamento", ()),
    ("checkout.session", "id", "fase85_pagamenti_stripe:stato_sessione", ()),
    ("checkout.session", "id", "fase85_pagamenti_stripe:crea_sessione", ()),
    ("checkout.session", "id", "fase85_pagamenti_stripe:crea_sessione_anticipo", ()),
    ("checkout.session", "url", "fase101_stripe_connect:crea_link", ()),
    ("account", "id", "fase101_stripe_connect:crea_account", ()),
    ("transfer", "id", "fase101_stripe_connect:trasferisci", ()),
    ("GET /v1/payouts", "data.[].id", "fase101_stripe_connect:_lista", ()),
    ("GET /v1/balance_transactions", "data.[].id", "fase101_stripe_connect:_lista", ()),
    ("GET /v1/checkout/sessions", "data.[].id", "fase182_riconciliazione:_pagina", ()),
    ("GET /v1/balance_transactions", "data.[].id", "fase182_riconciliazione:_pagina", ()),
    ("checkout.session", "id", "fase182_riconciliazione:stripe_sessioni_pagate", ()),
    ("checkout.session", "payment_intent.id", "fase182_riconciliazione:stripe_sessioni_pagate", ()),
    ("event", "data.object", "fase83_server:_esito_della_banca", ()),
    ("dispute", "status", "fase83_server:_esito_della_banca", ()),
    ("dispute", "id", "fase83_server:_contestazione_carta", ()),
    ("dispute", "payment_intent", "fase83_server:_contestazione_carta", ()),
    ("dispute", "amount", "fase83_server:_contestazione_carta", ()),
    ("dispute", "currency", "fase83_server:_contestazione_carta", ()),
    ("dispute", "reason", "fase83_server:_contestazione_carta", ()),
    ("dispute", "status", "fase83_server:_contestazione_chiusa", ("lost", "won", "warning_closed")),
    ("dispute", "id", "fase83_server:_contestazione_chiusa", ()),
    ("dispute", "amount", "fase83_server:_contestazione_chiusa", ()),
    ("dispute", "currency", "fase83_server:_contestazione_chiusa", ()),
    ("dispute", "payment_intent", "fase83_server:_contestazione_chiusa", ()),
)

# Chiavi lette in quelle funzioni che NON sono campi di Stripe (dizionari nostri: archivi,
# risposte gia' tradotte, parametri). Scritte leggendo il codice; `--elenca` mostra cosa manca.
NOSTRE = {
    # dizionari che costruiamo noi (risposte gia' tradotte, parametri, archivi)
    "fase101_stripe_connect:_bonifico_esistente": ("bonifico", "id", "importo_cents", "motivo", "ok",
                                                   "stornato", "valuta"),
    "fase101_stripe_connect:crea_link": ("commissione_cents", "host_account", "prezzo_guest_cents",
                                         "riferimento", "valuta"),
    "fase101_stripe_connect:stato_versamento": ("bonifici", "bonifico", "importo_cents", "motivo", "ok",
                                                "stornato", "valuta"),
    "fase101_stripe_connect:trasferisci": ("currency", "sconosciuto"),       # `params`: lo scriviamo noi
    "fase181_audit_console:_semaforo_coerenza": ("corpo_json", "riferimento", "stato"),
    "fase181_audit_console:_semaforo_stripe": ("corpo_json", "motivo", "ok", "payment_status",
                                               "riferimento", "stato", "stripe_cs"),
    "fase181_audit_console:componi": ("candidati", "host_id", "nota", "riferimento", "tipo"),
    "fase181_audit_console:risolvi_id": ("prenotazioni", "riferimento"),
    "fase181_audit_console:scheda_host": ("debito_id", "email", "ragione_sociale", "residuo_cents",
                                          "riferimento", "stato", "valuta"),
    "fase181_audit_console:scheda_riferimento": ("colore", "tipo"),
    "fase182_riconciliazione:riconcilia": ("cents", "delta", "evento_id", "id", "importo_cents", "pi",
                                           "riferimento", "tipo", "valuta"),
    "fase35_pagamenti:StripeProvider.__init__": ("STRIPE_API_KEY", "STRIPE_WEBHOOK_SECRET"),  # ambiente
    "fase35_pagamenti:_notifica_voucher": ("candidato_url", "check_in", "check_out", "ospite_email",
                                           "ospite_telefono"),
    "fase35_pagamenti:approva_rimborso": ("importo_totale", "riferimento_psp", "stato_prenotazione"),
    "fase35_pagamenti:crea_provider_pagamenti": ("STRIPE_API_KEY", "STUB_PSP_SECRET"),
    "fase35_pagamenti:StripeProvider.verifica_webhook": ("pagamento_id",),  # chiave nostra in `metadata`
    # il provider FINTO legge il suo corpo finto, non Stripe (R2 del 18/12: prima le due
    # `verifica_webhook` si fondevano e queste tre chiavi sembravano lette da quella vera)
    "fase35_pagamenti:StubPagamentoProvider.verifica_webhook": ("pagamento_id", "pagato", "riferimento_psp"),
    # le funzioni del server nominate nelle voci (R3 del 18/12): righe del libro dei conti, esiti
    # delle nostre funzioni, la nostra chiave `riferimento` dentro `metadata`
    "fase83_server:_bonifico_tornato": ("a_mano", "causale", "evento_id", "importo_cents", "riferimento",
                                        "soggetto", "tipo", "valuta"),
    "fase83_server:_contestazione_carta": ("motivo", "ok", "penale_pi", "riferimento", "stato"),
    "fase83_server:_contestazione_chiusa": ("riferimento",),
    "fase83_server:_webhook_stripe": ("motivo", "ok", "pi", "riferimento", "stato",
                                      "host_id", "scopo",            # chiavi nostre in `metadata`
                                      "Stripe-Signature", "stripe-signature"),   # intestazione
    "fase85_pagamenti_stripe:_e_non_partita": ("non_partita",),
    "fase85_pagamenti_stripe:crea_link": ("url",),                   # il dizionario di crea_sessione
    "fase85_pagamenti_stripe:crea_link_anticipo": ("url",),          # quello di crea_sessione_anticipo
    "fase85_pagamenti_stripe:crea_sessione": ("check_in", "email", "prezzo_guest_cents", "riferimento",
                                              "scade_secondi", "totale_cents", "valuta"),
    "fase85_pagamenti_stripe:crea_sessione_anticipo": ("anticipo_cents", "email", "riferimento",
                                                       "saldo_cents", "scade_secondi", "valuta"),
    "fase104_gateway_asia:crea_link": ("commissione_cents", "host_account", "metodo",
                                       "prezzo_guest_cents", "riferimento", "valuta"),
    "fase104_gateway_asia:crea_provider_asia_da_env": ("STRIPE_CANCEL_URL", "STRIPE_SECRET_KEY",
                                                       "STRIPE_SUCCESS_URL", "VALUTA_ASIA"),   # ambiente
    "fase104_gateway_asia:crea_canale_weibo_da_env": ("WEIBO_ACCESS_TOKEN",),                  # ambiente
    "fase104_gateway_asia:pubblica": ("id", "idstr"),                # risposta di Weibo, non di Stripe
    # chiavi che scriviamo NOI dentro `metadata` di Stripe (la mappa e' controllata dalla voce)
    "fase101_stripe_connect:bonifico_di": ("riferimento",),
    "fase182_riconciliazione:stripe_sessioni_pagate": ("riferimento",),
    # intestazioni HTTP (non sono nel corpo: NON_GUARDA)
    "fase85_pagamenti_stripe:_crea_pagina": ("Stripe-Should-Retry",),
    "fase87_stripe_webhook:verifica_firma_stripe": ("t",),           # pezzo di Stripe-Signature
}

NON_GUARDA = (
    "le letture con una chiave NON scritta come testo (es. `m.get(campo)`) l'elenco le ha solo se "
    "chi lo scrive le ha viste: il controllo 4 guarda le chiavi scritte",
    "nel server (fase83) solo le funzioni che nominano un evento di Stripe o aprono `data.object`: "
    "un oggetto di Stripe passato a una funzione del server che non fa nessuna delle due cose "
    "sfugge",
    "un modulo si riconosce come «parla con Stripe» solo se scrive api.stripe.com, importa la "
    "libreria `stripe` o nomina `STRIPE_URL`: uno che riceve un oggetto di Stripe gia' scaricato da "
    "un altro modulo, o compone l'indirizzo a pezzi, sfugge; si guardano solo fase*.py e "
    "main_casavip.py",
    "una chiave letta conta come classificata se una voce QUALSIASI della stessa funzione la nomina "
    "(anche per un altro oggetto), e una chiave in NOSTRE vale per tutta la funzione: se la funzione "
    "comincia a leggere da Stripe una chiave gia' dichiarata nostra, non si vede",
    "un campo espandibile (es. latest_charge.balance_transaction) c'e' nella descrizione sia come "
    "identificativo sia come oggetto: che la domanda a Stripe chieda davvero `expand[]` per quel "
    "percorso NON si controlla",
    "quando Stripe non scrive l'`enum`, i valori ammessi si leggono dalle parole fra apici inversi "
    "nel testo del campo: anche una parola citata come esempio conta come ammessa",
    "che i campi ci siano non dice che il VALORE sia quello giusto (importi, valute): lo guardano "
    "le altre caselle del blocco",
    "i valori confrontati si controllano solo dove l'elenco li scrive e Stripe dichiara l'elenco "
    "dei valori ammessi",
    "le intestazioni HTTP di Stripe (es. Stripe-Should-Retry) non sono nella descrizione dei corpi "
    "e non si guardano",
    "la descrizione e' quella pubblicata da Stripe per la versione dei nostri conti: se un conto "
    "cambia versione, questa casella va rifatta sulla descrizione nuova (lo dice anche l'esame "
    "`upgrade-stripe` quando si cambia)",
)


# --------------------------------------------------------------------------------- la descrizione
def leggi_spec(percorso=None):
    """(spec, origine) oppure (None, motivo). Vale solo con l'impronta fissata."""
    candidati = [percorso] if percorso else [COPIA_PC]
    for p in candidati:
        if p and os.path.exists(p):
            with open(p, "rb") as f:
                dati = f.read()
            if hashlib.sha256(dati).hexdigest() != SHA256_SPEC:
                return None, "impronta diversa da quella fissata: %s" % p
            return json.loads(dati.decode("utf-8")), p
    try:
        with urllib.request.urlopen(URL_SPEC, timeout=60) as r:     # nosec B310: URL fisso
            dati = r.read()
    except Exception as exc:                                         # rete: si dice, non si salta
        return None, "descrizione non scaricata da %s: %s" % (URL_SPEC, exc)
    if hashlib.sha256(dati).hexdigest() != SHA256_SPEC:
        return None, "la descrizione scaricata ha un'impronta diversa da quella fissata"
    return json.loads(dati.decode("utf-8")), URL_SPEC


def _deref(spec, s):
    while isinstance(s, dict) and "$ref" in s:
        nome = s["$ref"].rsplit("/", 1)[-1]
        s = spec["components"]["schemas"].get(nome, {})
    return s if isinstance(s, dict) else {}


def _rami(spec, s):
    """Lo schema e i suoi rami anyOf/oneOf/allOf, gia' risolti."""
    s = _deref(spec, s)
    sotto = s.get("anyOf") or s.get("oneOf") or s.get("allOf")
    if not sotto:
        return [s]
    fuori = []
    for r in sotto:
        fuori.extend(_rami(spec, r))
    return fuori


def radice(spec, oggetto):
    if oggetto.startswith("GET "):
        cammino = spec.get("paths", {}).get(oggetto[4:], {}).get("get")
        if not cammino:
            return None
        return (cammino.get("responses", {}).get("200", {}).get("content", {})
                .get("application/json", {}).get("schema"))
    return spec["components"]["schemas"].get(oggetto)


def foglie(spec, schema, pezzi):
    """Gli schemi in cui il percorso arriva (lista vuota = il campo non c'e')."""
    if not pezzi:
        return [s for s in _rami(spec, schema)]
    testa, resto = pezzi[0], pezzi[1:]
    trovate = []
    for r in _rami(spec, schema):
        if testa == "[]" and r.get("type") == "array":
            trovate += foglie(spec, r.get("items", {}), resto)
        elif testa == "*" and r.get("additionalProperties") not in (None, False):
            ap = r["additionalProperties"]
            trovate += foglie(spec, ap if isinstance(ap, dict) else {}, resto)
        elif testa in (r.get("properties") or {}):
            trovate += foglie(spec, r["properties"][testa], resto)
    return trovate


def giudica_voce(spec, voce):
    """(buona, motivo) sulla descrizione di Stripe: campo presente, valori ammessi."""
    oggetto, campo, _dove, valori = voce
    base = radice(spec, oggetto)
    if base is None:
        return False, "%s non c'e' nella descrizione di Stripe" % oggetto
    arrivi = foglie(spec, base, campo.split("."))
    if not arrivi:
        return False, "%s.%s NON c'e' nella descrizione di Stripe %s" % (oggetto, campo, VERSIONE_API)
    if valori:
        ammessi = set()
        for a in arrivi:
            ammessi.update(x for x in (a.get("enum") or ()) if isinstance(x, str))
        if not ammessi:
            # Dove Stripe non scrive l'elenco (`enum`), i valori li scrive nel testo del campo fra
            # apici inversi («This can be `pending`, `succeeded`, ...»): si leggono da li'.
            for a in arrivi:
                ammessi.update(re.findall(r"`([a-z_]+)`", str(a.get("description") or "")))
        if not ammessi:
            return False, "%s.%s: Stripe non dichiara i valori ammessi, %s non si possono controllare" % (
                oggetto, campo, list(valori))
        fuori = [v for v in valori if v not in ammessi]
        if fuori:
            return False, "%s.%s: %s non e' fra i valori di Stripe %s" % (oggetto, campo, fuori, sorted(ammessi))
    return True, ""


# ------------------------------------------------------------------------------------ il codice
def _chiave_letta(n):
    if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
        s = n.slice
        if isinstance(s, ast.Index):            # Python 3.8
            s = s.value
        if isinstance(s, ast.Constant) and isinstance(s.value, str):
            return s.value
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
            and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
        return n.args[0].value
    return None


def funzioni_di(testo):
    """{nome_qualificato: (letture, testi)} per ogni funzione: un metodo e' «Classe.metodo», una
    funzione annidata «esterna.interna» (conta a parte e anche dentro chi la contiene; R2 del 18/12:
    prima i metodi omonimi di classi diverse si fondevano). letture = chiavi lette; testi = ogni
    stringa scritta nella funzione."""
    fuori = {}

    def visita(nodo, prefisso):
        for figlio in ast.iter_child_nodes(nodo):
            if isinstance(figlio, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nome = prefisso + figlio.name
                lette, testi = set(), set()
                for m in ast.walk(figlio):
                    k = _chiave_letta(m)
                    if k is not None:
                        lette.add(k)
                    if isinstance(m, ast.Constant) and isinstance(m.value, str):
                        testi.add(m.value)
                vecchie = fuori.get(nome, (set(), set()))      # stessa funzione ridefinita (if/else)
                fuori[nome] = (vecchie[0] | lette, vecchie[1] | testi)
                visita(figlio, nome + ".")
            elif isinstance(figlio, ast.ClassDef):
                visita(figlio, prefisso + figlio.name + ".")
            else:
                visita(figlio, prefisso)
    visita(ast.parse(testo), "")
    return fuori


def risolvi(funz_modulo, nome):
    """(nome_qualificato, None) oppure (None, motivo). `nome` puo' essere solo l'ultimo pezzo
    («verifica_webhook») se nel modulo c'e' una sola funzione con quel nome."""
    trovati = sorted(q for q in funz_modulo
                     if q == nome or ("." not in nome and q.rsplit(".", 1)[-1] == nome))
    if len(trovati) == 1:
        return trovati[0], None
    if not trovati:
        return None, "la funzione non esiste piu'"
    return None, "nome ambiguo %s: scrivi Classe.metodo" % trovati


def sorgenti(radice_prog=RADICE, cambia=None):
    """{modulo: testo}; `cambia` = {modulo: funzione(testo)->testo} serve solo all'autoprova."""
    fuori = {}
    for m in MODULI_STRIPE + (SERVER,):
        with open(os.path.join(radice_prog, m + ".py"), encoding="utf-8") as f:
            fuori[m] = f.read()
        if cambia and m in cambia:
            fuori[m] = cambia[m](fuori[m])
    return fuori


def moduli_che_parlano_con_stripe(radice_prog=RADICE):
    """I moduli di produzione (fase*.py, main_casavip.py) che parlano con Stripe (controllo 5)."""
    fuori = []
    for nome in sorted(os.listdir(radice_prog)):
        if not (re.match(r"^fase\d+.*\.py$", nome) or nome == "main_casavip.py"):
            continue
        with open(os.path.join(radice_prog, nome), encoding="utf-8") as f:
            if PARLA_CON_STRIPE.search(f.read()):
                fuori.append(nome[:-3])
    return fuori


def da_classificare(funz_server):
    """Le funzioni del server che toccano oggetti di Stripe: nominano un evento o aprono data.object."""
    return sorted(n for n, (lette, testi) in funz_server.items()
                  if any(EVENTO_STRIPE.match(t) for t in testi) or "object" in lette)


def giudica_codice(testi, voci=VOCI, nostre=None):
    """(rossi, non_classificate): ancore delle voci e chiavi lette senza classe."""
    nostre = NOSTRE if nostre is None else nostre
    funz = {m: funzioni_di(t) for m, t in testi.items()}
    rossi = []
    campi_di = {}                    # "modulo:Nome.qualificato" -> pezzi coperti dalle voci
    for oggetto, campo, dove, valori in voci:
        modulo, _, nome = dove.partition(":")
        q, errore = risolvi(funz.get(modulo, {}), nome)
        if errore:
            rossi.append("%s: %s" % (dove, errore))
            continue
        lette, scritte = funz[modulo][q]
        pezzi = [p for p in campo.split(".") if p not in ("*", "[]")]
        # R1 del 18/12: il pezzo deve essere LETTO (["x"] o .get("x")), non solo scritto come testo
        mancano = [p for p in pezzi if p not in lette
                   and not ((dove, p) in LETTE_CON_VARIABILE and p in scritte)]
        if mancano:
            rossi.append("%s: %s.%s non e' piu' letto li' (manca %s)" % (dove, oggetto, campo, mancano))
        mancano_v = [v for v in valori if v not in scritte]
        if mancano_v:
            rossi.append("%s: i valori %s non compaiono piu' nel codice" % (dove, mancano_v))
        campi_di.setdefault("%s:%s" % (modulo, q), set()).update(pezzi)
    nostre_q = {}
    for dove, chiavi in sorted(nostre.items()):
        modulo, _, nome = dove.partition(":")
        q, errore = risolvi(funz.get(modulo, {}), nome)
        if errore:
            rossi.append("%s: in NOSTRE, %s" % (dove, errore))
            continue
        vecchie = [k for k in chiavi if k not in funz[modulo][q][0]]
        if vecchie:                  # R5 del 18/12: una chiave nostra che non si legge piu'
            rossi.append("%s: in NOSTRE, ma %s non si legge piu' li'" % (dove, vecchie))
        nostre_q.setdefault("%s:%s" % (modulo, q), set()).update(chiavi)
    da_vedere = ["%s:%s" % (m, n) for m in MODULI_STRIPE for n, (lette, _) in funz.get(m, {}).items() if lette]
    da_vedere += ["%s:%s" % (SERVER, n) for n in da_classificare(funz.get(SERVER, {}))]
    # R3 del 18/12: le funzioni del server nominate in una voce si guardano tutte
    da_vedere += [d for d in campi_di if d.startswith(SERVER + ":")]
    non_class = {}
    for dove in sorted(set(da_vedere)):
        modulo, _, nome = dove.partition(":")
        lette = funz[modulo][nome][0]
        resto = sorted(k for k in lette if k not in campi_di.get(dove, set())
                       and k not in nostre_q.get(dove, ()))
        if resto:
            non_class[dove] = resto
    return rossi, non_class


# ------------------------------------------------------------------------------------- l'esame
def condizioni_blocco():
    blocco = [b for b in BLOCCHI if b["ordine"] == BLOCCO_SOLDI]
    return blocco[0]["finito_quando"] if len(blocco) == 1 else ()


def indice_casella():
    trovate = [i for i, t in enumerate(condizioni_blocco()) if "descrizione ufficiale pubblicata da Stripe" in str(t)]
    return trovate[0] if len(trovate) == 1 else None


def moduli_leggibili(radice_prog=RADICE):
    """(tutti, motivo): ogni modulo guardato c'e' e si legge. R9 del 18/12: prima un modulo
    mancante faceva esplodere l'esame con l'uscita 1, che si legge come un rosso."""
    guasti = []
    for m in MODULI_STRIPE + (SERVER,):
        try:
            with open(os.path.join(radice_prog, m + ".py"), encoding="utf-8") as f:
                ast.parse(f.read())
        except (OSError, SyntaxError, ValueError) as exc:
            guasti.append("%s (%s)" % (m, type(exc).__name__))
    return not guasti, ", ".join(guasti) or "%d moduli" % len(MODULI_STRIPE + (SERVER,))


def precondizioni(spec, origine):
    leggibili, quali = moduli_leggibili()
    prove = [
        ("i moduli guardati ci sono e si leggono", leggibili, quali),
        ("la descrizione di Stripe c'e' con l'impronta fissata", spec is not None, origine),
        ("e' quella della versione dei nostri conti",
         spec is not None and spec.get("info", {}).get("version") == VERSIONE_API,
         (spec or {}).get("info", {}).get("version")),
        ("l'elenco dei campi non e' vuoto", len(VOCI) > 0, "%d voci" % len(VOCI)),
        ("la casella c'e' nel piano, una sola volta", indice_casella() is not None, indice_casella()),
    ]
    return all(b for _, b, _ in prove), prove


def misura(spec, testi, voci=VOCI, nostre=None, radice_prog=RADICE):
    """(rossi, non_classificate)"""
    rossi = ["%s: parla con Stripe ma non e' in MODULI_STRIPE: le sue letture nessuno le guarda" % m
             for m in moduli_che_parlano_con_stripe(radice_prog) if m not in MODULI_STRIPE + (SERVER,)]
    for v in voci:
        buona, motivo = giudica_voce(spec, v)
        if not buona:
            rossi.append("%s: %s" % (v[2], motivo))
    r2, non_class = giudica_codice(testi, voci, nostre)
    rossi += r2
    for dove, chiavi in sorted(non_class.items()):
        rossi.append("%s: chiavi lette senza classe %s (campo di Stripe -> VOCI, nostra -> NOSTRE)"
                     % (dove, chiavi))
    return rossi, non_class


def autoprova(spec):
    """I guasti finti devono fare ROSSO, e la base deve restare verde."""
    testi = sorgenti()
    base_rossi, _ = misura(spec, testi)
    prove = [("la base e' verde", not base_rossi, "%d rossi" % len(base_rossi))]
    # 1. un campo che Stripe NON manda (PaymentIntent.charges: tolto da Stripe nella 2022-11-15)
    finta = VOCI + (("payment_intent", "charges", "fase85_pagamenti_stripe:commissione_effettiva", ()),)
    r, _ = misura(spec, testi, voci=finta)
    prove.append(("un campo tolto da Stripe (PaymentIntent.charges) e' ROSSO",
                  any("charges NON c'e'" in x for x in r), "%d rossi" % len(r)))
    # 2. un valore scritto male (cancelled al posto di canceled)
    finta = VOCI + (("payout", "status", "fase101_stripe_connect:stato_versamento", ("cancelled",)),)
    r, _ = misura(spec, testi, voci=finta)
    prove.append(("un valore che Stripe non usa (cancelled) e' ROSSO",
                  # /code-review 18/12: si cerca il rosso della DESCRIZIONE, non quello del codice
                  # (anche «cancelled» che non compare nel codice fa un rosso, e lo copriva)
                  any("cancelled" in x and "non e' fra i valori di Stripe" in x for x in r), "%d rossi" % len(r)))
    # 3. il codice legge un campo nuovo e l'elenco non lo sa (cambiato SOLO in memoria)
    def cambia(t):
        return t.replace('sess.get("client_reference_id")', 'sess.get("client_reference_idx")', 1)
    t3 = sorgenti(cambia={"fase35_pagamenti": cambia})
    r, nc = misura(spec, t3)
    prove.append(("una lettura nuova non classificata e' ROSSA",
                  t3["fase35_pagamenti"] != testi["fase35_pagamenti"]
                  and "client_reference_idx" in nc.get("fase35_pagamenti:StripeProvider.verifica_webhook", []),
                  "%d rossi" % len(r)))
    # 4. la voce resta ancorata: se il codice smette di leggere il campo, la voce e' rossa
    prove.append(("una voce il cui campo non si legge piu' e' ROSSA",
                  any("client_reference_id non e' piu' letto" in x for x in r), ""))
    # 5. un modulo nuovo che parla con Stripe e non e' nell'elenco (in una cartella usa e getta)
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "fase999_finto.py"), "w", encoding="utf-8") as f:
            f.write('URL = "https://api.stripe.com/v1/charges"\n')
        r, _ = misura(spec, testi, radice_prog=d)
    prove.append(("un modulo che parla con Stripe fuori elenco e' ROSSO",
                  any(x.startswith("fase999_finto:") for x in r), "%d rossi" % len(r)))
    # 6. il campo scritto in un dizionario nostro invece che letto (R1, cambiato SOLO in memoria)
    def scrive(t):
        return t.replace('sess.get("client_reference_id")', '{"client_reference_id": None}', 1)
    t6 = sorgenti(cambia={"fase35_pagamenti": scrive})
    r, _ = misura(spec, t6)
    prove.append(("un campo scritto invece che letto e' ROSSO",
                  t6["fase35_pagamenti"] != testi["fase35_pagamenti"]
                  and any("client_reference_id non e' piu' letto" in x for x in r), "%d rossi" % len(r)))
    # 7. un nome doppio non si fonde (R2): una voce senza il nome della classe e' ROSSA
    finta = VOCI + (("event", "type", "fase35_pagamenti:verifica_webhook", ()),)
    r, _ = misura(spec, testi, voci=finta)
    prove.append(("un nome di funzione doppio e' ROSSO",
                  any("nome ambiguo" in x for x in r), "%d rossi" % len(r)))
    return prove


def main(argv):
    print("=" * 86)
    print("ESAME DEI CAMPI DI STRIPE — ogni campo che leggiamo c'e' nella descrizione di Stripe %s" % VERSIONE_API)
    print("=" * 86)
    spec, origine = leggi_spec()
    if "--elenca" in argv:
        _, non_class = giudica_codice(sorgenti())
        for dove, chiavi in sorted(non_class.items()):
            print("%s: %s" % (dove, " ".join(chiavi)))
        return 0
    ok, pre = precondizioni(spec, origine)
    print("PRIMA DI MISURARE, L'ESAME MISURA SE STESSO (D18 punto 1)")
    for nome, buono, motivo in pre:
        print("  %-9s %-58s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
    if not ok:
        print("VERDETTO: ⛔ FERMO — una precondizione non regge, quindi NON misuro e NON scrivo.")
        return 2
    if "--autoprova" in argv:
        prove = autoprova(spec)
        for nome, buono, motivo in prove:
            print("  %-9s %-58s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
        return 0 if all(b for _, b, _ in prove) else 1
    rossi, _ = misura(spec, sorgenti())
    verde = not rossi
    if verde:
        prove = autoprova(spec)
        for nome, buono, motivo in prove:
            print("  %-9s %-58s %s" % ("OK" if buono else "⛔ NO", nome, motivo))
        if not all(b for _, b, _ in prove):
            print("VERDETTO: ⛔ FERMO — la base e' verde ma l'autoprova no: quel verde non prova niente.")
            return 2
    oggetti = sorted({v[0] for v in VOCI})
    print("VERDETTO: %s — %d letture di %d oggetti di Stripe, %d rossi" % (
        "✅ VERDE" if verde else "⛔ ROSSO", len(VOCI), len(oggetti), len(rossi)))
    for m in rossi:
        print("   perche': %s" % m)
    if "--scrivi" in argv:
        riga = scheda.registra(condizioni_blocco()[indice_casella()], esito=verde, denominatore=len(VOCI),
                               comando=COMANDO, ordine=BLOCCO_SOLDI, motivo="; ".join(rossi[:20]) or None)
        print("SCRITTA: blocco %d · esito %s · denominatore %d · impronta %s"
              % (riga["blocco"], riga["esito"], riga["denominatore"], riga["impronta"]))
    else:
        print("(non ho scritto niente: aggiungi --scrivi per registrare nella scheda)")
    print("⛔ COSA QUESTO ESAME NON GUARDA (D18 punto 3)")
    for n in NON_GUARDA:
        print("   · %s" % n)
    print("=" * 86)
    return 0 if verde else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
