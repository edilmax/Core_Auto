"""
CORE_AUTO - Fase 188: "Paga in Struttura" — calcolo ANTICIPO online + SALDO in loco + PENALE.

REGOLA (fondatore, 23-25/12/2026, voce 316): l'OSPITE spende quanto online, il prezzo pulito, e
non paga nessun servizio. Il servizio «paga in struttura» lo paga l'HOST, in percentuale sul
soggiorno (prima era una cifra a notte a carico dell'ospite).

COSA PRENDIAMO ONLINE (subito, dalla carta, tutto nostro):
  1. la NOSTRA COMMISSIONE (rampa per anzianita' host, fase98) -> incassata SUBITO, zero rischio
     di non essere pagati (meglio di Booking che fattura l'host a fine mese);
  2. il SERVIZIO paga-in-struttura (`SERVIZIO_BPS` del soggiorno, a carico dell'HOST);
  3. la COPERTURA CARTA (costo Stripe del caso peggiore extra-UE + un margine di sicurezza),
     assorbita dall'host come la tariffa tecnica -> BookinVIP NON ci perde MAI, nemmeno su 1
     notte con carta straniera (l'obiezione del fondatore, verificata dal test).

Il SALDO (prezzo - quello che abbiamo preso noi) lo paga l'ospite all'host, DI PERSONA. Quei
soldi non passano mai da noi -> in caso di disputa NON possiamo rimborsarli (lo diciamo chiaro
nel box trasparenza): la nostra garanzia vale solo su cio' che incassiamo online. NIENTE giro
storto: l'host prende il suo netto DIRETTAMENTE in loco, noi non gli restituiamo nulla.

LA PENALE di chi cancella (`penale_cents`) e' quella della politica scelta dall'host, come
online, ma mai piu' di UNA notte. Va all'host tolta la tariffa tecnica, dopo
`ATTESA_PENALE_GIORNI`: la muove fase83 (`_forse_penale_struttura`, `_matura_penali_struttura`).

Invarianti: ospite_paga_totale == prezzo; anticipo_online + saldo_in_loco == ospite_paga_totale;
anticipo_online == commissione + servizio + gateway; host_incassa == saldo (mai negativo).
Tutto in UNITA' MINORI INTERE. Calcolo PURO: niente rete/Stripe/stato -> testabile a tavolino.
"""
from __future__ import annotations

from typing import Any, Dict

# Il ripiego della tariffa tecnica ha una fonte sola: il perche' sta nel commento
# accanto a GATEWAY_BPS, qui sotto. L'import sta in cima perche' e' il suo posto.
from fase98_policy_commissione import PAGAMENTO_BPS_DEFAULT as _PSP_BPS_DEFAULT
from fase111_cancellazione import calcola_rimborso

SERVIZIO_BPS = 300                 # il servizio paga-in-struttura, sul soggiorno: lo paga l'HOST
# Quanto aspetta la penale prima di andare all'host: chi non la riconosce la contesta alla sua
# banca, e un bonifico gia' partito andrebbe ripreso dall'host.
ATTESA_PENALE_GIORNI = 7

# Soglie (unita' minori intere della valuta dell'alloggio).
# La copertura carta che l'host assorbe DEVE coprire il costo Stripe del CASO PEGGIORE (carta
# extra-UE ~ 0.25 fisso + 3.25%), PIU' 30c di sicurezza (voluti dal fondatore): fisso 0.55
# (0.25 Stripe + 0.30 sicurezza) + 3.25%. Cosi' BookinVIP non ci perde mai. Mai < 0.50.
GATEWAY_MINIMO_CENTS = 50          # 0.50: pavimento su addebiti piccoli
GATEWAY_FISSO_CENTS = 55           # 0.55 = 0.25 fisso Stripe + 0.30 sicurezza
GATEWAY_BPS = 325                  # 3.25%: il caso peggiore extra-UE
# ⛔ Il PAVIMENTO della copertura e' la tariffa tecnica, e viene dalla FONTE UNICA: qui il
# ripiego era rimasto a 300 (il 3% secco, misurato SOTTO COSTO il 2026-08-09), cioe' un
# pavimento piu' basso del vero. Non si vedeva quasi mai -- di solito vince il costo Stripe
# stimato qui sopra -- e per questo nessuno l'avrebbe corretto da solo (giro B1, 2026-08-29).
#
# +2% quando l'annuncio NON e' nella valuta in cui incassiamo: Stripe deve CONVERTIRE.
# Il conto e' italiano e tiene SOLO euro (misurato il 2026-08-09 sul conto vero:
# country IT, default_currency eur, nessun altro saldo), quindi la conversione non e'
# evitabile. MISURATO sull'API vera: la commissione torna in due voci separate, carta e
# conversione. Senza questa riga «paga in struttura» era SOTTO COSTO sopra i ~150 EUR
# (-18 cents su 200 EUR, -81 su 500) -- e la funzione non aveva nemmeno un modo per
# sapere in che valuta fosse l'annuncio.
GATEWAY_BPS_CAMBIO = 200           # 2%: conversione valutaria


def _intero(v: Any, default: int = 0) -> int:
    try:
        if isinstance(v, bool):
            return default
        return int(v)
    except (TypeError, ValueError):
        return default


def calcola(prezzo_cents: Any, notti: Any, commissione_cents: Any, *,
            base_servizio_cents: Any = None,
            sconto_nostro_cents: Any = 0,
            psp_bps: int = _PSP_BPS_DEFAULT,
            valuta_estera: bool = False,
            servizio_bps: int = SERVIZIO_BPS,
            gateway_minimo_cents: int = GATEWAY_MINIMO_CENTS,
            gateway_fisso_cents: int = GATEWAY_FISSO_CENTS,
            gateway_bps: int = GATEWAY_BPS,
            gateway_bps_cambio: int = GATEWAY_BPS_CAMBIO) -> Dict[str, int]:
    """Ripartizione 'paga in struttura' per UN soggiorno (tutti cents interi).

    Input: prezzo TOTALE del soggiorno (== prezzo online pulito, tassa di soggiorno compresa),
    notti, commissione gia' calcolata dalla rampa. `base_servizio_cents`: il soggiorno SENZA la
    tassa di soggiorno, che e' del Comune e su cui il servizio non si prende (assente = il
    prezzo). `sconto_nostro_cents`: il buono dell'ospite, GIA' tolto dal prezzo: lo paghiamo noi,
    quindi esce dall'anticipo e non dal saldo dell'host (voce 334). Output:
      ospite_paga_totale_cents -> quanto spende l'ospite scegliendo 'in struttura' (= prezzo)
      anticipo_online_cents    -> addebitato SUBITO sulla carta (commissione + servizio + carta)
      saldo_in_loco_cents      -> pagato all'host di persona (== prezzo - anticipo)
      commissione_cents        -> ricavo BookinVIP (rampa sul prezzo)
      fee_cents                -> il servizio, a carico dell'HOST (ricavo BookinVIP)
      gateway_cents            -> copertura carta assorbita dall'HOST
      host_incassa_cents       -> netto host (== saldo, tutto diretto)
      noi_incassiamo_cents     -> commissione + servizio - buono (il gateway copre Stripe)
    Robusto: input assurdi -> valori coerenti, mai negativi, mai solleva."""
    prezzo = max(0, _intero(prezzo_cents))
    n = max(1, _intero(notti, 1))
    comm = min(prezzo, max(0, _intero(commissione_cents)))       # la commissione non supera il prezzo
    bps = max(0, _intero(psp_bps, _PSP_BPS_DEFAULT))
    base = max(0, _intero(base_servizio_cents, prezzo))
    # commissione e servizio insieme mai oltre il prezzo: il saldo dell'host non va sotto zero
    servizio = min(base * max(0, _intero(servizio_bps)) // 10000, prezzo - comm)

    # se l'annuncio non e' nella valuta in cui incassiamo, al caso peggiore della carta si
    # AGGIUNGE la conversione: senza, la copertura resta sotto costo (misurato).
    bps_gw = gateway_bps + (max(0, _intero(gateway_bps_cambio, 0)) if valuta_estera else 0)

    def _gw(addebito: int) -> int:
        # copre il costo Stripe caso PEGGIORE (fisso+sicurezza + 3.25% extra-UE, + 2% se
        # c'e' la conversione), mai sotto il minimo, mai sotto la tariffa tecnica psp.
        per_stripe = gateway_fisso_cents + addebito * bps_gw // 10000
        per_psp = bps * addebito // 10000
        return max(gateway_minimo_cents, per_stripe, per_psp)

    # anticipo online = commissione + servizio + copertura carta (tutto nostro). Il gateway dipende
    # dall'anticipo: e' un PUNTO FISSO (anticipo = comm + servizio + _gw(anticipo)). Iterando
    # converge in pochi passi (l'incremento cala di ~3,25% a passo); iterare invece di fare 2 sole
    # passate rende il gateway ESATTO a QUALSIASI grandezza -> niente sotto-copertura di Stripe
    # nemmeno su prenotazioni enormi (bug provato dal test P0 a 1M: 2 passate lasciavano un buco).
    nostro = max(0, comm + servizio - max(0, _intero(sconto_nostro_cents)))
    anticipo = nostro + _gw(nostro)
    for _ in range(8):
        nuovo = nostro + _gw(anticipo)
        if nuovo == anticipo:
            break
        anticipo = nuovo
    # su un prezzo minuscolo la copertura carta si riduce: mai piu' del prezzo, e mai sotto
    # commissione + servizio, che insieme non lo superano
    anticipo = min(anticipo, prezzo)
    saldo = prezzo - anticipo

    return {
        "ospite_paga_totale_cents": prezzo,
        "anticipo_online_cents": anticipo,
        "saldo_in_loco_cents": saldo,
        "commissione_cents": comm,
        "fee_cents": servizio,
        "gateway_cents": anticipo - nostro,
        "host_incassa_cents": saldo,                            # tutto diretto in loco
        "noi_incassiamo_cents": nostro,
        "notti": n,
    }


def penale_cents(prezzo_cents: Any, notti: Any, giorni_all_arrivo: Any, politica: Any, *,
                 entro_ripensamento: bool = False) -> int:
    """La penale di chi cancella un «paga in struttura»: quella della politica dell'host
    (fase111, la stessa dell'online), ma mai piu' di UNA notte. Con `giorni_all_arrivo` a zero
    e' la piu' alta possibile: quella che l'ospite legge prima di pagare. Dati non validi -> 0."""
    trattenuto = calcola_rimborso(prezzo_cents, giorni_all_arrivo, politica=politica,
                                  entro_ripensamento=entro_ripensamento)["trattenuto_cents"]
    return min(trattenuto, max(0, _intero(prezzo_cents)) // max(1, _intero(notti, 1)))
