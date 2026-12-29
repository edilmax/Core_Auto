"""
CORE_AUTO - I CONTI CONTRO STRIPE: la tariffa tecnica copre davvero il costo della carta?

PERCHE' ESISTE. `fase59_concierge.py:327` calcola il costo del pagamento come
`totale * psp_bps // 10000`: una PERCENTUALE SECCA. Stripe non funziona cosi': prende
una percentuale PIU' UNA QUOTA FISSA per transazione. Su una prenotazione piccola la
quota fissa si mangia tutto, e il commento accanto al codice -- "copre Stripe; ns 0
margine" -- diventa falso. Trovato il 2026-08-09 dal fondatore con un caso vero:
una stanza da 13 EUR nelle Filippine.

⛔ QUESTO STRUMENTO NON DECIDE NIENTE: misura e basta. Le riparazioni si fanno dopo,
una alla volta, col via del fondatore.

LE DUE DOMANDE, che sono diverse:
  (a) la tariffa tecnica copre il costo Stripe?  -> e' la promessa che il codice fa
      a se stesso ("ns 0 margine"). Se no, quella riga di commento dichiara il falso.
  (b) ci rimettiamo davvero?  -> commissione + tariffa tecnica meno il costo Stripe.
      Fuori promozione la commissione assorbe lo scarto. NEI PRIMI 90 GIORNI LA
      COMMISSIONE E' ZERO, quindi (a) e (b) coincidono: e' la finestra pericolosa,
      ed e' esattamente quella in cui stanno per entrare i primi host.

LE NOSTRE PERCENTUALI SI LEGGONO DAL CODICE, non si riscrivono qui (stessa tecnica di
`collaudi/audit_coerenza_tariffe.py`): se domani cambiano, questo conto cambia da solo.

I COSTI STRIPE SONO DICHIARATI, CON LA LORO FONTE (D22: un numero porta la sua misura):
  fonte: https://stripe.com/it/pricing  -- letta il 2026-08-09
  NB: sono le tariffe di LISTINO per un'azienda italiana. Il conto vero non e' stato
  possibile farlo: `GET /v1/balance_transactions` sul conto live ha risposto
  `"data": []` -- ZERO transazioni, nessun pagamento reale e' mai passato.
  Il giorno che ce ne saranno, la verita' va riletta da li'.

CIO' CHE QUESTO STRUMENTO NON GUARDA (dichiarato, D18 punto 3):
  · le tariffe negoziate: se il conto avesse condizioni diverse dal listino, questi
    numeri sono sbagliati e vanno rifatti sulle transazioni vere;
  · i rimborsi (Stripe non restituisce la commissione originale: peggiora tutto,
    ma e' un conto a parte);
  · le controversie/chargeback (15 EUR a botta);
  · IVA sulle commissioni Stripe;
  · il "paga in struttura", dove l'incasso online e' solo l'anticipo.

LA TERZA DOMANDA, dal 6/12/2026: (c) e i costi FISSI del mese? Stripe toglie alla piattaforma,
per ogni host che nel mese riceve un versamento in banca, una quota di Connect e una di Radar,
piu' una percentuale e una quota fissa per versamento. Visto sui movimenti VERI del conto LIVE
(letti in sola lettura dal server il 6/12): fino a quel giorno questo conto non li aveva.
  python collaudi/conti_stripe.py --scrivi   misura e SCRIVE la casella del blocco 4 nella scheda
Cosa la (c) NON guarda (D18 punto 3):
  · quante prenotazioni avra' davvero un host: stampa la SOGLIA per ogni eta' e importo, non la
    giudica (il volume non lo decide il codice: e' strategia);
  · conta UN versamento per prenotazione (il caso peggiore coi versamenti giornalieri) e la carta
    europea standard;
  · se Radar conta un host «attivo» negli stessi mesi di Connect: la pagina di Radar non lo dice,
    i movimenti di novembre 2026 si' (un mese solo);
  · come arrotonda Stripe la percentuale dei versamenti: qui all'unita' piu' vicina, che sul mese
    vero torna, ma un mese solo non distingue fra i modi di arrotondare.

I METODI NON CARTA, dal 6/12/2026: i metodi accesi su Stripe LIVE stanno nelle righe accanto alle
carte (prezzi di listino, fonte nella tabella). Il 6/12 c'era anche Klarna, che nei primi 90 giorni
ci faceva perdere sotto il pareggio: il 7/12 il fondatore l'ha fatto spegnere sul conto (la riga da
rimettere se si riaccende sta nella tabella). Uscita senza --scrivi: 1 se un metodo acceso ci fa
perdere; con --scrivi l'uscita e' quella della casella (il mese vero).
Cosa NON guarda sui metodi (D18 punto 3):
  · quali metodi sono accesi OGGI: lo dice Stripe LIVE, che questo conto non legge (la tabella e'
    allineata a mano, l'ultima lettura e' del 7/12/2026);
  · quanti ospiti pagano con ciascun metodo: ogni riga e' il caso in cui paghino TUTTI cosi';
  · come arrotonda Stripe su questi metodi: si assume come sulla carta, mai misurato;
  · le contestazioni perse (20 EUR su Amazon Pay, stessa pagina) e il +2% di conversione.
"""
import io
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def leggi(p):
    return io.open(os.path.join(REPO, p), encoding="utf-8", errors="replace").read()


def _num(src, pat, default=None):
    m = re.search(pat, src)
    return int(m.group(1)) if m else default


# ── 1) LE NOSTRE PERCENTUALI, LETTE DAL CODICE ───────────────────────────────
_main = leggi("main_casavip.py")
_f98 = leggi("fase98_policy_commissione.py")

PSP_BPS = _num(_main, r'PAGAMENTO_BPS["\']\s*,\s*["\'](\d+)["\']')
PSP_BPS_ESTERA = _num(_main, r'PAGAMENTO_BPS_ESTERA["\']\s*,\s*["\'](\d+)["\']')
PSP_FISSO = _num(_main, r'PAGAMENTO_FISSO_CENTS["\']\s*,\s*["\'](\d+)["\']')
COMM_BPS = _num(_main, r'COMMISSIONE_BPS["\']\s*,\s*["\'](\d+)["\']')
BPS_DIRETTO = _num(_f98, r'BPS_DIRETTO\s*=\s*(\d+)')
LANCIO_BPS_FASE1 = _num(_f98, r'LANCIO_BPS_FASE1\s*=\s*(\d+)')
LANCIO_BPS_REGIME = _num(_f98, r'LANCIO_BPS_REGIME\s*=\s*(\d+)')
LANCIO_GIORNI_GRATIS = _num(_f98, r'LANCIO_GIORNI_GRATIS\s*=\s*(\d+)')
LANCIO_BPS_AVVIO = _num(_f98, r'LANCIO_BPS_AVVIO\s*=\s*(\d+)')
LANCIO_POSTI_ZERO = _num(_f98, r'LANCIO_POSTI_ZERO\s*=\s*(\d+)')

_mancanti = [n for n, v in (("PAGAMENTO_BPS", PSP_BPS),
                            ("PAGAMENTO_BPS_ESTERA", PSP_BPS_ESTERA),
                            ("PAGAMENTO_FISSO_CENTS", PSP_FISSO),
                            ("COMMISSIONE_BPS", COMM_BPS),
                            ("BPS_DIRETTO", BPS_DIRETTO),
                            ("LANCIO_BPS_AVVIO", LANCIO_BPS_AVVIO),
                            ("LANCIO_POSTI_ZERO", LANCIO_POSTI_ZERO),
                            ("LANCIO_BPS_FASE1", LANCIO_BPS_FASE1),
                            ("LANCIO_BPS_REGIME", LANCIO_BPS_REGIME)) if v is None]
if _mancanti:
    # D18 punto 1: lo strumento misura PRIMA se stesso. Se non sa leggere le nostre
    # percentuali non stampa un numero comodo: si ferma.
    print("FERMO: non riesco a leggere dal codice: " + ", ".join(_mancanti))
    print("USCITA: 2")
    sys.exit(2)

# ── 2) I COSTI STRIPE ────────────────────────────────────────────────────────
# (nome, percentuale in bps, quota fissa in centesimi, serve la conversione?)
#
# ⚠ IL 2026-08-10 QUESTA TABELLA DICEVA IL FALSO IN DUE PUNTI, ed e' la ragione per cui
#   lo strumento gridava "MAI IN PARI" su una tariffa che invece copre:
#   · la carta internazionale stava a 315 bps perche' cosi' dice il LISTINO. Misurata
#     sull'API vera (120 addebiti con `sk_test`) e' 325: 675 su 20000 e 67 su 1300 sono
#     esattamente 3,25% + 25. Il listino dichiara meno di quanto Stripe prende davvero.
#   · l'ultima riga non e' una carta diversa: e' la STESSA carta su un annuncio prezzato
#     fuori euro. La conversione (+2%, misurata esatta, e torna come voce separata) c'e'
#     solo li' -- e proprio li' noi non applichiamo il 5% ma il 7% (PAGAMENTO_BPS_ESTERA).
#     Confrontare quel costo col 5% significa confrontarlo con un prezzo che non pratichiamo.
CARTE = [
    ("europea standard",        150, 25, False),
    ("britannica",              250, 25, False),
    ("europea premium",         280, 25, False),
    ("internazionale",          325, 25, False),   # 3,25% MISURATO (il listino dice 3,15)
    ("internaz. + cambio val.", 525, 25, True),    # 3,25% + 2% conversione, misurati
    # 6/12/2026: i metodi NON carta accesi su Stripe LIVE (letti in sola lettura dal server) e offerti
    # da `crea_link` sugli arrivi in EUR. Fonte: stripe.com/it/pricing/local-payment-methods, letta il
    # 6/12/2026 (Amazon Pay: «transazioni non basate su carta»). Listino, non misurato: nessun
    # pagamento vero e' mai passato da questi metodi.
    # ⛔ KLARNA E' SPENTO sul conto dal 7/12/2026 (scelta del fondatore: nei primi 90 giorni e
    # nell'acconto del «paga in struttura» ci faceva perdere). Se si riaccende, la sua riga torna
    # QUI, col listino della riga Italia della stessa pagina: ("Klarna", 499, 40, False).
    ("Satispay",                180, 25, False),
    ("Amazon Pay",              150, 25, False),
]

# ── 3) LE ETA' DELL'HOST (la rampa) ──────────────────────────────────────────
CANALI = [
    ("primi %d gg, col posto" % LANCIO_GIORNI_GRATIS, 0),
    ("primi %d gg, senza posto" % LANCIO_GIORNI_GRATIS, LANCIO_BPS_AVVIO),
    ("link diretto host",                         BPS_DIRETTO),
    ("da 90 gg a 1 anno",                          LANCIO_BPS_FASE1),
    ("oltre 1 anno (regime)",                      LANCIO_BPS_REGIME),
]

IMPORTI = [1300, 2500, 5000, 10000, 20000, 50000]      # centesimi

# ── 4) I COSTI FISSI DI OGNI HOST PAGATO, OGNI MESE (6/12/2026) ───────────────
# Fonti lette il 6/12/2026: stripe.com/it/connect/pricing (modello in cui la piattaforma gestisce
# le tariffe: «per account attivo al mese», attivo = un mese in cui il conto riceve un versamento;
# versamento 0,25% + 0,10 EUR) e stripe.com/it/radar/pricing (scheda per piattaforme e marketplace,
# Radar Standard per account attivo). Confermate dai movimenti veri qui sotto.
CONNECT_CONTO_ATTIVO_CENTS = 200
RADAR_CONTO_ATTIVO_CENTS = 100
VERSAMENTO_BPS = 25
VERSAMENTO_FISSO_CENTS = 10

# Il mese vero con cui il modello si confronta, letto da Stripe LIVE in sola lettura il 6/12/2026:
# un host (il fondatore), un versamento in banca il 9/11 (stato «paid»); il 1/12 Stripe ha addebitato
# Connect 2,00 + Radar 1,00 + versamento 0,10 + volume 0,01.
MESE_VERO = {
    "mese": "novembre 2026",
    "versamenti_cents": (412,),
    "addebitato_cents": 311,
}
CARTA_DEI_FISSI = CARTE[0]          # la (c) si conta sulla carta europea standard (dichiarato)
MARCA_CASELLA = "per ogni host pagato"
COMANDO = "python collaudi/conti_stripe.py --scrivi"


def costo_stripe(importo, bps, fisso):
    # all'unita' piu' vicina, come Stripe sui pagamenti veri (6/12/2026: troncare dava 0,32
    # dove Stripe ha preso 0,33). Guardia: test_fase59_costo_pagamento, arrotondamento.
    return (importo * bps + 5000) // 10000 + fisso


def _percento_versamento(cents):
    # all'unita' piu' vicina: sul mese vero (4,12 EUR -> 0,01) torna; vedi «Cosa la (c) NON guarda»
    return (cents * VERSAMENTO_BPS + 5000) // 10000


def costi_fissi_del_mese(versamenti_cents):
    """Quanto Stripe toglie alla piattaforma in UN mese per UN host, dati i suoi versamenti in
    banca di quel mese. Nessun versamento = conto non attivo = niente."""
    versamenti = [int(v) for v in versamenti_cents]
    if not versamenti:
        return 0
    return (CONNECT_CONTO_ATTIVO_CENTS + RADAR_CONTO_ATTIVO_CENTS
            + VERSAMENTO_FISSO_CENTS * len(versamenti) + _percento_versamento(sum(versamenti)))


def prenotazioni_per_coprire_i_fissi(importo, comm_bps):
    """Quante prenotazioni di `importo` al mese servono perche' quello che ci resta (commissione +
    tariffa tecnica - carta - versamento) copra Connect e Radar. None = non li copre mai."""
    _nome, bps, fisso, _cambio = CARTA_DEI_FISSI
    nostro = (importo * comm_bps) // 10000 + (importo * PSP_BPS) // 10000 + PSP_FISSO
    all_host = importo - nostro
    resta = (nostro - costo_stripe(importo, bps, fisso)
             - (VERSAMENTO_FISSO_CENTS + _percento_versamento(all_host)))
    if resta <= 0:
        return None
    fissi = CONNECT_CONTO_ATTIVO_CENTS + RADAR_CONTO_ATTIVO_CENTS
    return -(-fissi // resta)


def eur(c):
    return "%8.2f" % (c / 100.0)


def main(argv=None):
    print("=" * 78)
    print("I CONTI CONTRO STRIPE -- la tariffa tecnica copre il costo della carta?")
    print("=" * 78)
    print("  LE NOSTRE PERCENTUALI, lette adesso dal codice:")
    print("    tariffa tecnica (PAGAMENTO_BPS) .. %d bps = %.2f%% + %.2f EUR fissi"
          % (PSP_BPS, PSP_BPS / 100.0, PSP_FISSO / 100.0))
    print("    ... su annunci NON in euro ....... %d bps = %.2f%% + %.2f EUR fissi"
          % (PSP_BPS_ESTERA, PSP_BPS_ESTERA / 100.0, PSP_FISSO / 100.0))
    print("    commissione a regime ............. %d bps = %.2f%%" % (COMM_BPS, COMM_BPS / 100.0))
    print("    link diretto ..................... %d bps = %.2f%%"
          % (BPS_DIRETTO, BPS_DIRETTO / 100.0))
    print("    rampa: per %d gg 0%% ai primi %d host della regione aperta e %.0f%% agli altri,"
          % (LANCIO_GIORNI_GRATIS, LANCIO_POSTI_ZERO, LANCIO_BPS_AVVIO / 100.0))
    print("           poi per tutti -> %.0f%% -> %.0f%%"
          % (LANCIO_BPS_FASE1 / 100.0, LANCIO_BPS_REGIME / 100.0))
    print("  I COSTI STRIPE: MISURATI sull'API vera il 2026-08-09 (chiave di prova,")
    print("    120 addebiti + 60 rimborsi). Extra-UE = 3,25% + 0,25 EUR, conversione +2%.")
    print("    Il listino (stripe.com/it/pricing) dichiara 3,15%: prende piu' di quanto dice.")

    # ── DOMANDA (a): la tariffa tecnica copre Stripe? ────────────────────────
    print("\n" + "=" * 78)
    print("(a) LA TARIFFA TECNICA COPRE STRIPE?  (%.0f%% in euro, %.0f%% fuori euro,"
          % (PSP_BPS / 100.0, PSP_BPS_ESTERA / 100.0))
    print("    piu' %.2f EUR fissi in tutti e due i casi)" % (PSP_FISSO / 100.0))
    print("=" * 78)
    print("%-26s%10s%10s%10s   %s" % ("carta", "noi", "Stripe", "diff", "su 13,00 EUR"))
    print("-" * 78)
    scoperte_sempre = []
    pareggi = {}
    for nome, bps, fisso, cambio in CARTE:
        # La riga col cambio NON e' una carta diversa: e' un annuncio prezzato fuori euro,
        # e li' la tariffa e' PSP_BPS_ESTERA. Confrontarla col 5% sarebbe confrontare il
        # costo con un prezzo che non pratichiamo -- l'errore che questo strumento faceva.
        nostro_bps = PSP_BPS_ESTERA if cambio else PSP_BPS
        nostro13 = (1300 * nostro_bps) // 10000 + PSP_FISSO
        loro13 = costo_stripe(1300, bps, fisso)
        d13 = nostro13 - loro13
        # Pareggio con la quota fissa da tutte e due le parti:
        #   noi = X*nostro/10000 + PSP_FISSO   loro = X*bps/10000 + fisso
        _dp, _df = nostro_bps - bps, PSP_FISSO - fisso
        if _dp > 0 and _df >= 0:
            pareggi[nome] = 0
            nota = "copre a QUALUNQUE importo"
        elif _dp > 0:
            pareggio = (-_df * 10000) // _dp
            pareggi[nome] = pareggio
            nota = "pari a %.2f EUR" % (pareggio / 100.0)
        else:
            pareggi[nome] = None
            scoperte_sempre.append(nome)
            nota = "MAI IN PARI (%.2f%% < %.2f%%)" % (nostro_bps / 100.0, bps / 100.0)
        print("%-26s%10s%10s%10s   %s" % (nome, eur(nostro13), eur(loro13), eur(d13), nota))
    print("-" * 78)
    print("  'pari a X' = sotto quell'importo la tariffa tecnica NON copre Stripe.")

    # ── DOMANDA (b): ci rimettiamo davvero? ──────────────────────────────────
    print("\n" + "=" * 78)
    print("(b) CI RIMETTIAMO DAVVERO?  (commissione + tariffa tecnica) - costo Stripe")
    print("=" * 78)
    rossi = []
    for etichetta, comm_bps in CANALI:
        print("\n  --- %s  (commissione %.0f%%) ---" % (etichetta, comm_bps / 100.0))
        print("  %-26s" % "carta" + "".join("%9.2f" % (i / 100.0) for i in IMPORTI))
        for nome, bps, fisso, cambio in CARTE:
            nostro_bps = PSP_BPS_ESTERA if cambio else PSP_BPS
            riga = []
            for imp in IMPORTI:
                incasso = ((imp * comm_bps) // 10000
                           + (imp * nostro_bps) // 10000 + PSP_FISSO)
                netto = incasso - costo_stripe(imp, bps, fisso)
                riga.append("%9.2f" % (netto / 100.0))
                if netto < 0:
                    rossi.append((etichetta, nome, imp, netto))
            print("  %-26s" % nome + "".join(riga))
    print("\n  (numeri in EUR: quanto ci resta in tasca dopo aver pagato Stripe)")

    # ── DOMANDA (c): e i costi fissi del mese? ───────────────────────────────
    print("\n" + "=" * 78)
    print("(c) E I COSTI FISSI DEL MESE?  per ogni host che nel mese riceve un versamento:")
    print("    Connect %.2f + Radar %.2f EUR, piu' %.2f%% + %.2f EUR per versamento"
          % (CONNECT_CONTO_ATTIVO_CENTS / 100.0, RADAR_CONTO_ATTIVO_CENTS / 100.0,
             VERSAMENTO_BPS / 100.0, VERSAMENTO_FISSO_CENTS / 100.0))
    print("=" * 78)
    calcolato = costi_fissi_del_mese(MESE_VERO["versamenti_cents"])
    mese_ok = calcolato == MESE_VERO["addebitato_cents"]
    print("  il modello rifa' il mese vero (%s): %.2f EUR calcolati, %.2f EUR addebitati da Stripe"
          " -> %s" % (MESE_VERO["mese"], calcolato / 100.0, MESE_VERO["addebitato_cents"] / 100.0,
                      "OK" if mese_ok else "NON TORNA: il modello e' sbagliato"))
    print("  prenotazioni al mese perche' un host non ci costi piu' di quanto rende")
    print("  (carta %s, un versamento per prenotazione):" % CARTA_DEI_FISSI[0])
    print("  %-26s" % "eta' dell'host" + "".join("%9.2f" % (i / 100.0) for i in IMPORTI))
    una_non_basta = 0
    for etichetta, comm_bps in CANALI:
        soglie = [prenotazioni_per_coprire_i_fissi(imp, comm_bps) for imp in IMPORTI]
        una_non_basta += sum(1 for n in soglie if n is None or n > 1)
        print("  %-26s" % etichetta + "".join("%9s" % ("mai" if n is None else n) for n in soglie))
    print("  -> con UNA prenotazione al mese l'host ci costa piu' di quanto rende in %d casi su %d."
          % (una_non_basta, len(CANALI) * len(IMPORTI)))
    print("     Il numero di prenotazioni non lo decide il codice: e' strategia (prezzi, promo).")

    # ── VERDETTO ─────────────────────────────────────────────────────────────
    print("\n" + "=" * 78)
    print("VERDETTO")
    print("=" * 78)
    if scoperte_sempre:
        print("  !! la tariffa tecnica NON copre Stripe A NESSUN IMPORTO per: "
              + ", ".join(scoperte_sempre))
    for nome, p in sorted((k, v) for k, v in pareggi.items() if v):
        print("  -> %-26s la copre solo sopra %8.2f EUR" % (nome, p / 100.0))
    print()
    if rossi:
        print("  CASI IN CUI CI RIMETTIAMO DAVVERO (tutto compreso): %d" % len(rossi))
        peggiori = sorted(rossi, key=lambda r: r[3])[:6]
        for et, carta, imp, netto in peggiori:
            print("    %-22s %-24s su %7.2f EUR -> %7.2f EUR"
                  % (et, carta, imp / 100.0, netto / 100.0))
    else:
        print("  Nessun caso in perdita piena.")
    if not mese_ok:
        print("  !! i costi fissi del modello NON rifanno il mese vero letto da Stripe")
    uscita = 1 if (rossi or scoperte_sempre or not mese_ok) else 0
    print("=" * 78)
    print("USCITA: %d" % uscita)
    if "--scrivi" in (sys.argv[1:] if argv is None else argv):
        scrivi_casella(mese_ok)
        # La casella misura i costi fissi (il mese vero), non le perdite della (b): il cricchetto
        # della CI rifa' questo comando e pretende uscita 0, e una perdita su Klarna in promo (scelta
        # di strategia) la farebbe rossa per una cosa che non misura. Le perdite restano qui sopra
        # e nell'uscita senza --scrivi. Guardia: test_fase59_costo_pagamento, metodi accesi in LIVE.
        print("USCITA DELLA CASELLA (--scrivi): %d" % (0 if mese_ok else 1))
        return 0 if mese_ok else 1
    return uscita


def condizione():
    """La casella del blocco 4 che questo conto misura, letta dal piano (mai ricopiata qui)."""
    from piano import BLOCCHI
    blocco = [b for b in BLOCCHI if b["ordine"] == 4]
    trovate = [c for c in (blocco[0]["finito_quando"] if len(blocco) == 1 else ())
               if MARCA_CASELLA in str(c)]
    if len(trovate) != 1:
        raise RuntimeError("nel blocco 4 trovo %d caselle con «%s»: ne serve UNA"
                           % (len(trovate), MARCA_CASELLA))
    return trovate[0]


def scrivi_casella(mese_ok):
    import scheda
    riga = scheda.registra(condizione(), esito=mese_ok, denominatore=1, comando=COMANDO, ordine=4,
                           motivo=None if mese_ok else "i costi fissi del modello non rifanno il "
                                                       "mese vero letto da Stripe")
    print("SCRITTO nella scheda: blocco 4, esito %s, mesi veri confrontati %d"
          % (riga["esito"], riga["denominatore"]))


if __name__ == "__main__":
    sys.exit(main())
