"""LE CONDIZIONI SCRITTE DEGLI IMPORTI — quello che CrossHair prova a rompere.

Ogni funzione `contratto_*` chiama la funzione VERA di produzione (nessuna copia) e dice:
  · prima, con gli `assert` iniziali, su quali ingressi vale (il DOMINIO, dichiarato);
  · dopo, con gli altri `assert`, cosa deve essere vero del risultato (le CONDIZIONI).
CrossHair (`crosshair check --analysis_kind=asserts`) cerca un ingresso del dominio che faccia
fallire una condizione: se lo trova stampa il CONTROESEMPIO («when calling ...»).

Si lancia da `collaudi/esame_crosshair.py`, che prima di misurare prova che CrossHair sappia
trovare un errore messo apposta (`contratto_SBAGLIATO_APPOSTA`, in `autoprova_crosshair.py`).

⛔ I domini hanno un tetto (importi fino a 10 milioni di euro, 60 notti, 20 ospiti): CrossHair
ragiona sui valori simbolici, e il tetto dice FIN DOVE la risposta vale. Un importo oltre il
tetto non e' esaminato (lo dichiara anche l'esame).
"""
import os
import sys
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fase43_commissione import commissione_cents as commissione_cents_43  # noqa: E402
from fase65_split_payment import riparti_equo  # noqa: E402
from fase98_policy_commissione import commissione_cents, ripartisci_host_guest  # noqa: E402
from fase111_cancellazione import calcola_rimborso  # noqa: E402
from fase188_paga_struttura import (GATEWAY_BPS, GATEWAY_BPS_CAMBIO,  # noqa: E402
                                    GATEWAY_FISSO_CENTS, calcola)

TETTO_CENTS = 10 ** 9
# il tetto del preventivo online e della paga in struttura (1 milione di euro): lo stesso nome lo
# usano i giri di Hypothesis, cosi' i due giudici guardano lo STESSO dominio
TETTO_MILIONE_CENTS = 10 ** 8
POLITICHE = ("flessibile", "moderata", "rigida", "non_rimborsabile")


def contratto_commissione(prezzo: int, bps: int) -> int:
    """fase98: la commissione e' il pavimento esatto di prezzo*bps/10000, fra 0 e il prezzo."""
    assert 0 <= prezzo <= TETTO_CENTS
    assert 0 <= bps <= 10000
    c = commissione_cents(prezzo, bps)
    assert 0 <= c <= prezzo
    assert c * 10000 <= prezzo * bps < (c + 1) * 10000
    return c


def contratto_commissione_arrotondata(importo: int, bps: int) -> int:
    """fase43: arrotondamento al centesimo piu' vicino (mezzo in su), fra 0 e l'importo."""
    assert 0 <= importo <= TETTO_CENTS
    assert 0 <= bps <= 10000
    c = commissione_cents_43(importo, bps)
    assert 0 <= c <= importo
    assert 2 * c * 10000 - 10000 <= 2 * importo * bps < 2 * c * 10000 + 10000
    return c


def contratto_ripartizione(prezzo: int, host_bps: int, guest_bps: int) -> Dict[str, int]:
    """fase98: quello che paga l'ospite meno quello che incassa l'host e' la nostra commissione."""
    assert 0 <= prezzo <= TETTO_CENTS
    assert 0 <= host_bps <= 10000
    assert 0 <= guest_bps <= 10000
    r = ripartisci_host_guest(prezzo, host_bps=host_bps, guest_bps=guest_bps)
    assert r["totale_ospite"] - r["netto_host"] == r["nostra_commissione"]
    assert r["nostra_commissione"] == r["host_fee"] + r["guest_fee"]
    assert 0 <= r["netto_host"] <= prezzo <= r["totale_ospite"]
    return r


def contratto_divisione_fra_ospiti(totale: int, n: int) -> List[int]:
    """fase65: le quote sommano ESATTAMENTE al totale, nessuna negativa, al massimo 1 cent di scarto."""
    assert 0 <= totale <= TETTO_CENTS
    assert 1 <= n <= 20
    q = riparti_equo(totale, n)
    assert len(q) == n
    assert sum(q) == totale
    assert min(q) >= 0
    assert max(q) - min(q) <= 1
    return q


def contratto_rimborso(pagato: int, giorni: int, pulizia: int, quale: int,
                       ripensamento: bool) -> Dict[str, int]:
    """fase111: rimborso + trattenuto = pagato; mai sopra il pagato; il ripensamento rende tutto;
    la pulizia (non maturata) si rende sempre."""
    assert 0 <= pagato <= TETTO_CENTS
    assert -30 <= giorni <= 1000
    assert 0 <= pulizia <= TETTO_CENTS
    assert 0 <= quale < len(POLITICHE)
    r = calcola_rimborso(pagato, giorni, politica=POLITICHE[quale], fee_pulizia_cents=pulizia,
                         entro_ripensamento=ripensamento)
    assert r["rimborso_cents"] + r["trattenuto_cents"] == pagato
    assert 0 <= r["rimborso_cents"] <= pagato
    assert r["rimborso_cents"] >= min(pulizia, pagato)
    if ripensamento:
        assert r["rimborso_cents"] == pagato
    return r


def contratto_rimborso_piu_presto_non_rende_meno(pagato: int, giorni: int, prima: int,
                                                 quale: int) -> int:
    """fase111: chi cancella PIU' giorni prima dell'arrivo non riceve MENO di chi cancella dopo."""
    assert 0 <= pagato <= TETTO_CENTS
    assert -30 <= giorni <= 1000
    assert 0 <= prima <= 1000
    assert 0 <= quale < len(POLITICHE)
    tardi = calcola_rimborso(pagato, giorni, politica=POLITICHE[quale])["rimborso_cents"]
    presto = calcola_rimborso(pagato, giorni + prima, politica=POLITICHE[quale])["rimborso_cents"]
    assert presto >= tardi
    return presto


class _Magazzino:
    """Disponibilita' e prezzo a notte del preventivo online (come `test_fase59_costo_pagamento`)."""

    def __init__(self, notte_cents: int) -> None:
        self._notte = notte_cents

    def disponibile(self, a: str, ci: str, co: str) -> bool:
        return True

    def stato_giorno(self, a: str, g: str) -> Dict[str, int]:
        return {"prezzo_netto_cents": self._notte}


_RICHIESTA = {"alloggio_id": "casa-1", "check_in": "2026-07-01", "check_out": "2026-07-02",
              "party": 1}


def fase59_quota(notte: int, comm_bps: int, psp_bps: int, fisso: int):
    """Il preventivo VERO di fase59 per una notte, con l'orologio del preventivo fermo al 1/1/2026
    (prima della data chiesta), come `test_fase59_costo_pagamento`."""
    from unittest import mock
    import fase59_concierge
    with mock.patch.object(fase59_concierge, "time", mock.Mock(time=lambda: 1767225600)):
        p = fase59_concierge.ProtocolloConcierge(
            _Magazzino(notte), fase59_concierge.FirmaQuote(b"k" * 32),
            commissione=lambda n: n * comm_bps // 10000, psp_bps=psp_bps, psp_fisso_cents=fisso)
        return p.quota(dict(_RICHIESTA))


def contratto_preventivo_online(notte: int, comm_bps: int, psp_bps: int, fisso: int) -> int:
    """fase59 (il preventivo online, da cui nascono l'addebito e il bonifico all'host): l'ospite
    paga il prezzo pulito; prezzo = netto dell'host (il bonifico) + commissione + tariffa tecnica;
    la tariffa tecnica e' la percentuale sul totale addebitato piu' la quota fissa; l'host non va
    mai sotto zero. Se il prezzo non regge la tariffa, il preventivo si RIFIUTA (422), mai in perdita."""
    assert 1 <= notte <= TETTO_MILIONE_CENTS
    assert 0 <= comm_bps <= 10000
    assert 0 <= psp_bps <= 1000
    assert 0 <= fisso <= 1000
    r = fase59_quota(notte, comm_bps, psp_bps, fisso)
    if r.status != 200:
        # l'UNICO rifiuto ammesso e' quello per prezzo che non regge la tariffa (revisione del
        # 16/12): un altro 422 (date passate, prezzo fuori banda...) vuol dire che il contratto
        # non sta guardando il preventivo, e deve cadere invece di dire «confermato»
        assert r.status == 422 and r.corpo.get("errore") == "prezzo_non_sostenibile"
        return r.status
    q = r.corpo
    assert q["prezzo_guest_cents"] == q["prezzo_netto_cents"] == notte
    assert q["totale_cents"] == q["prezzo_guest_cents"]
    assert q["costo_pagamento_cents"] == q["totale_cents"] * psp_bps // 10000 + fisso
    assert q["netto_host_cents"] + q["commissione_cents"] + q["costo_pagamento_cents"] == notte
    assert q["netto_host_cents"] >= 0
    return q["netto_host_cents"]


def contratto_paga_in_struttura(prezzo: int, notti: int, comm: int, psp_bps: int,
                                estera: bool) -> Dict[str, int]:
    """fase188 (paga in struttura, con la tariffa tecnica e la copertura della carta):
    l'ospite spende il prezzo, quanto online (voce 316); anticipo + saldo = totale dell'ospite;
    l'anticipo e' esattamente commissione + servizio dell'host + copertura carta; l'host incassa il
    saldo e non va mai sotto zero; quando l'anticipo non e'
    stato tagliato al totale, la copertura carta non sta sotto il costo Stripe peggiore ne' sotto
    la tariffa tecnica."""
    assert 0 <= prezzo <= TETTO_MILIONE_CENTS
    assert 1 <= notti <= 60
    assert 0 <= comm <= prezzo
    assert 0 <= psp_bps <= 1000
    r = calcola(prezzo, notti, comm, psp_bps=psp_bps, valuta_estera=estera)
    anticipo, gateway = r["anticipo_online_cents"], r["gateway_cents"]
    assert r["ospite_paga_totale_cents"] == prezzo
    assert anticipo + r["saldo_in_loco_cents"] == r["ospite_paga_totale_cents"]
    assert r["commissione_cents"] + r["fee_cents"] + gateway == anticipo
    assert r["host_incassa_cents"] == r["saldo_in_loco_cents"]
    assert r["host_incassa_cents"] >= 0
    if anticipo < r["ospite_paga_totale_cents"]:
        bps_gw = GATEWAY_BPS + (GATEWAY_BPS_CAMBIO if estera else 0)
        assert gateway >= GATEWAY_FISSO_CENTS + anticipo * bps_gw // 10000
        assert gateway >= psp_bps * anticipo // 10000
    return r
