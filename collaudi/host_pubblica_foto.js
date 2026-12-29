/**
 * L'HOST PUBBLICA, L'OSPITE TROVA — il confine nell'altro verso, col browser vero (Tappa 2/A2).
 *
 * `percorso_ospite_host.js` e `ospite_checkout_paga.js` attraversano il confine OSPITE->HOST
 * (l'ospite prenota, l'host la vede). Qui si percorre il VERSO OPPOSTO, quello con cui tutto
 * comincia: l'host compila il suo annuncio NEL PANNELLO, carica una FOTO VERA dal disco,
 * apre le date col form del periodo -- e l'OSPITE, in un ALTRO browser, deve trovare
 * l'annuncio in ricerca, con la foto dell'host e un preventivo che risponde.
 *
 *   HOST (browser 1):  login -> form "Pubblica alloggio" (titolo, citta', CIN, prezzo in
 *                      euro, tassa, sconto settimana) -> setInputFiles della foto (il primo
 *                      `setInputFiles` di tutto collaudi/: l'upload era mai stato cliccato)
 *                      -> Pubblica -> seleziona il nuovo annuncio -> "Apri periodo".
 *   OSPITE (browser 2): cerca "Milano" nelle date appena aperte -> la card c'e', porta la
 *                      FOTO caricata dall'host (/uploads/), e il preventivo risponde.
 *
 * ⛔ LA PROVA E' IN DUE TEMPI, come nel gemello: le opzioni del pannello host PRIMA (senza
 *    il nuovo annuncio) e DOPO (con): il verde non puo' venire da una pagina che mostra
 *    sempre qualcosa. E la ricerca e' per "Milano" -- citta' dove il banco NON ha seminato
 *    niente -- cosi' trovare la card prova che e' QUELLA dell'host a essere arrivata.
 *
 * ⛔ COSA NON PROVA, DICHIARATO: la pubblicazione senza CIN (422, provato in suite), la
 *    geolocalizzazione "vicino a me", l'import annunci da OTA, iCal (tappa 6 della mappa),
 *    il prezzo al centesimo (oracolo di Tappa 1). La FOTO e' un PNG di un pixel generato
 *    dal collaudo stesso: si prova il TRASPORTO (file -> base64 -> magic bytes -> nome
 *    casuale -> /uploads/ -> thumbnail dell'ospite), non la fotografia.
 *
 * Uso:
 *     python collaudi/avvia_server_visivo.py 8097            (o 8099: niente gateway qui)
 *     BASE_VISIVO=http://127.0.0.1:8097 node collaudi/host_pubblica_foto.js
 * Uscita 0 = l'host ha pubblicato e l'ospite ha trovato. Uscita 1 = si e' rotto, e dove.
 */
const { chromium } = require('playwright');

const BASE = process.env.BASE_VISIVO || 'http://127.0.0.1:8097';
const LINGUA = (process.env.LINGUA || 'it').trim();
const CRED_HOST = { em: 'host@visivo.it', pw: 'password1' };
const CITTA_NUOVA = 'Milano';
const TITOLO = 'Loft A2 Visivo';
const CIN = 'IT020309A2VIS00001';        // alfanumerico maiuscolo 6-30: il formato del motore

// Un PNG di un pixel, fatto a mano: quel che serve e' che i MAGIC BYTES siano veri.
const PNG_UN_PIXEL = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64');

const guasti = [];
const esigi = (cond, msg) => { if (!cond) guasti.push(msg); return !!cond; };

function fraOggiPiu(giorni) {
  const d = new Date();
  d.setDate(d.getDate() + giorni);
  return d.toISOString().slice(0, 10);
}

function sorveglia(page, dove, sacco) {
  page.on('pageerror', e => sacco.push(`${dove}: ${String(e).slice(0, 160)}`));
  page.on('console', m => {
    if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) {
      sacco.push(`${dove} (console): ${m.text().slice(0, 160)}`);
    }
  });
}

(async () => {
  console.log(`====== L'HOST PUBBLICA, L'OSPITE TROVA (lingua: ${LINGUA}) ======`);
  console.log('server: ' + BASE);
  const sacco = [];
  const browser = await chromium.launch();

  // ── TEMPO 1: l'host entra, e il suo pannello NON ha ancora l'annuncio nuovo -----------
  const host = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const ph = await host.newPage();
  sorveglia(ph, 'HOST', sacco);
  await ph.goto(BASE + '/entra-host', { waitUntil: 'networkidle', timeout: 20000 });
  await ph.fill('#em', CRED_HOST.em);
  await ph.fill('#pw', CRED_HOST.pw);
  await Promise.all([
    ph.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
    ph.click('#go'),
  ]);
  await ph.waitForSelector('#au_who', { timeout: 20000 });
  const chi = ((await ph.innerText('#au_who').catch(() => '')) || '').trim();
  esigi(chi.includes('@'), `l'host non risulta collegato (mostrato: ${JSON.stringify(chi)})`);
  console.log(`\n[HOST] collegato come ${chi}`);

  const opzioniPrima = await ph.evaluate(() =>
    [...document.querySelectorAll('#al_corrente option')].map(o => o.value));
  console.log(`[HOST] alloggi PRIMA: ${JSON.stringify(opzioniPrima)}`);
  esigi(!opzioniPrima.some(s => s.includes('loft-a2') || s.includes('a2-visivo')),
    'il pannello conteneva gia\' un annuncio A2: la prova non dimostrerebbe niente');

  // ── IL FORM: tutti i campi che un host vero riempirebbe ------------------------------
  await ph.fill('#p_titolo', TITOLO);
  await ph.fill('#p_citta', CITTA_NUOVA);
  // ── IL CIN SI VEDE ANCHE SENZA PAESE (19/11, il fondatore: «nel pannello host non vedo un
  //    campo dove mettere la CIN»). Il suo annuncio di Roma era salvato col vecchio 'XX':
  //    `caricaModifica` mette quel valore nel menu, che resta VUOTO, e il campo CIN spariva.
  //    Qui si rifa' lo stesso gesto del caricamento: col paese vuoto il CIN dev'essere a schermo.
  await ph.evaluate(() => {
    const s = document.getElementById('p_paese');
    s.value = 'XX';
    s.onchange();
  });
  const senzaPaese = await ph.evaluate(() => document.getElementById('p_paese').value);
  esigi(senzaPaese === '', `il menu del paese non si e' svuotato col vecchio 'XX': ${JSON.stringify(senzaPaese)}`);
  esigi(await ph.isVisible('#p_cin'),
    'annuncio senza paese: il campo CIN e\' NASCOSTO, e l\'host italiano non sa dove scriverlo');
  console.log(`[HOST] paese vuoto -> campo CIN visibile: ${await ph.isVisible('#p_cin')}`);
  await ph.selectOption('#p_paese', 'IT');
  await ph.fill('#p_cin', CIN);
  await ph.fill('#p_descr', 'Loft di collaudo: luminoso, centro, per il percorso A2.');
  await ph.fill('#p_prezzo', '95.50');       // euro col decimale: toCents() fa la conversione
  await ph.fill('#p_tax_pp', '2');           // nella moneta, come il prezzo (voce 211): 2,00 EUR
  await ph.fill('#p_tax_max', '5');
  await ph.fill('#p_sc_sett', '10');
  await ph.fill('#p_cap', '3');
  await ph.fill('#p_serv', 'wifi,aria_condizionata');

  // ── LA MONETA ACCANTO AL PREZZO E ALLA TASSA (4/11, il fondatore: «facile e comprensibile per
  //    ogni host di ogni nazione»). Nel browser vero: in euro le due etichette dicono «EUR» e il
  //    telefono offre la virgola; scelto lo yen dicono «JPY» e la tastiera e' di sole cifre.
  //    Poi si torna all'euro, la moneta di questo giro.
  const monete = () => ph.evaluate(() => ({
    etichette: [...document.querySelectorAll('.val-ann')].map(s => s.textContent),
    tastiPrezzo: document.getElementById('p_prezzo').inputMode,
    tastiTassa: document.getElementById('p_tax_pp').inputMode }));
  const inEuro = await monete();
  await ph.selectOption('#p_valuta', 'JPY');
  const inYen = await monete();
  await ph.selectOption('#p_valuta', 'EUR');
  esigi(inEuro.etichette.length === 2 && inEuro.etichette.every(x => x.includes('EUR'))
        && inEuro.tastiPrezzo === 'decimal' && inEuro.tastiTassa === 'decimal',
    `in euro le caselle del prezzo e della tassa non dicono la moneta: ${JSON.stringify(inEuro)}`);
  esigi(inYen.etichette.length === 2 && inYen.etichette.every(x => x.includes('JPY'))
        && inYen.tastiPrezzo === 'numeric' && inYen.tastiTassa === 'numeric',
    `scelto lo yen, le caselle non lo dicono o chiedono ancora i decimali: ${JSON.stringify(inYen)}`);
  console.log(`[HOST] moneta accanto alle caselle: ${JSON.stringify(inEuro.etichette)} -> ${JSON.stringify(inYen.etichette)}`);
  // ── «1.200,00» (voce 435): battuta un tasto alla volta la cifra resta com'e' scritta, separatori
  //    compresi, e vale milleduecento. Con una casella `type=number` il browser ne lasciava «1.20000».
  for (const scritto of ['1.200,00', '1,200.00', '1200,00', '1.200']) {
    await ph.fill('#p_prezzo', '');
    await ph.locator('#p_prezzo').pressSequentially(scritto);
    const letto = await ph.evaluate(() => { const v = document.getElementById('p_prezzo').value; return [v, BV.toCents(v, 'EUR')]; });
    esigi(letto[0] === scritto && letto[1] === 120000, `battuto «${scritto}» la pagina legge ${JSON.stringify(letto)}`);
  }
  await ph.fill('#p_prezzo', '95.50');
  // ── TUTTE LE MONETE DEL MONDO (4/11): il menu offre ogni moneta della tabella, compreso il
  //    peso filippino, e una moneta senza decimali nuova (il franco CFA) toglie i decimali.
  const menu = await ph.evaluate(() => ({
    opzioni: [...document.querySelectorAll('#p_valuta option')].map(o => o.value),
    tabella: Object.keys(BV.VALUTE).length }));
  await ph.selectOption('#p_valuta', 'XOF');
  const inCFA = await monete();
  await ph.selectOption('#p_valuta', 'EUR');
  esigi(menu.opzioni.length === menu.tabella && menu.opzioni.includes('PHP') && menu.opzioni[0] === 'EUR',
    `il menu non offre tutte le monete della tabella (o manca il peso filippino): ${menu.opzioni.length} su ${menu.tabella}`);
  esigi(inCFA.etichette.every(x => x.includes('XOF')) && inCFA.tastiTassa === 'numeric',
    `scelto il franco CFA, le caselle non lo dicono o chiedono i decimali: ${JSON.stringify(inCFA)}`);
  console.log(`[HOST] monete nel menu: ${menu.opzioni.length} (tabella ${menu.tabella}), franco CFA: ${JSON.stringify(inCFA.etichette)}`);

  // ── LA FOTO: il primo setInputFiles della cassetta degli attrezzi --------------------
  // Il trasporto e' lungo: FileReader -> base64 -> POST /api/host/upload_foto -> magic
  // bytes -> nome casuale su disco -> thumbnail nel pannello. Se un anello si rompe, la
  // thumbnail con /uploads/ non arriva: e' l'assert piu' pagamento-di-debito di tutto il giro.
  await ph.setInputFiles('#p_files', { name: 'a2.png', mimeType: 'image/png', buffer: PNG_UN_PIXEL });
  const thumb = await ph.waitForSelector('#p_thumbs img[src*="/uploads/"]', { timeout: 20000 })
    .then(() => true).catch(() => false);
  const srcThumb = thumb ? await ph.getAttribute('#p_thumbs img[src*="/uploads/"]', 'src') : '';
  esigi(thumb, `la foto caricata non ha prodotto nessuna thumbnail /uploads/ nel pannello host`);
  console.log(`[HOST] foto caricata: ${String(srcThumb).slice(0, 60)}`);

  // ── LA RISPOSTA PERSA (19/11, il fondatore: «connessione lenta e alla fine mi trovo con tre
  //    annunci identici»). Il server SALVA, ma la risposta arriva dopo il tempo massimo del
  //    pannello, che dice «riprova». Il riprova deve aggiornare lo STESSO annuncio: piu' sotto
  //    la prova «le opzioni sono cambiate di UNO» lo pretende (prima ne nascevano due).
  await ph.evaluate(() => { window.__TEMPO_MAX_MS = 2000; });
  // revisione 20/11: si guarda anche COSA manda il pannello -- il riprova deve riusare la
  // STESSA chiave_invio (con una chiave nuova il server farebbe un secondo annuncio, e la
  // prova «cambiate di UNO» lo vedrebbe solo se l'elenco si aggiorna) -- e che il primo
  // invio sia arrivato al server e salvato (201): senza, «risposta persa» non e' provata
  const chiaviInviate = [];
  const ascoltaInvii = req => {
    if (req.method() !== 'POST' || !req.url().includes('/api/host/pubblica')) return;
    let ch = 'illeggibile';
    try { ch = (req.postDataJSON() || {}).chiave_invio; } catch (e) { /* resta illeggibile */ }
    chiaviInviate.push(ch);
  };
  ph.on('request', ascoltaInvii);
  let rispostaInRitardo = true;
  let statoPrimoInvio = null;
  await ph.route('**/api/host/pubblica', async route => {
    const risposta = await route.fetch();          // il server riceve e salva davvero
    if (rispostaInRitardo) {
      rispostaInRitardo = false;
      statoPrimoInvio = risposta.status();
      await new Promise(ok => setTimeout(ok, 3000));
    }
    // la pagina puo' aver gia' chiuso la richiesta (e' il «riprova» che vogliamo): lo si dice,
    // non si tace (silent-failure-hunter 19/11 sera)
    await route.fulfill({ response: risposta }).catch(e =>
      console.log(`[HOST] risposta in ritardo non consegnata: ${String(e && e.message).slice(0, 120)}`));
  });
  await ph.click('#btnPubblica');
  let msgLento = '';
  for (let i = 0; i < 40 && !msgLento.includes('❌'); i++) {
    await ph.waitForTimeout(250);
    msgLento = ((await ph.innerText('#msgPub').catch(() => '')) || '').trim();
  }
  esigi(msgLento.includes('❌'),
    `la risposta in ritardo non ha dato il «riprova» atteso: ${JSON.stringify(msgLento.slice(0, 200))}`);
  console.log(`[HOST] risposta persa, il pannello dice: ${msgLento.slice(0, 90)}`);
  await ph.waitForTimeout(1500);                   // la risposta in ritardo si chiude
  await ph.unroute('**/api/host/pubblica');
  await ph.evaluate(() => {
    window.__TEMPO_MAX_MS = 15000;
    document.getElementById('msgPub').textContent = '';   // l'esito del riprova, non quello di prima
  });

  await ph.click('#btnPubblica');                  // il «riprova» dell'host
  let msgPub = '';
  let decisoPub = false;
  for (let i = 0; i < 40 && !decisoPub; i++) {
    await ph.waitForTimeout(500);
    msgPub = ((await ph.innerText('#msgPub').catch(() => '')) || '').trim();
    if (msgPub.includes('✅') || msgPub.includes('❌')) decisoPub = true;
  }
  esigi(decisoPub, `dopo "Pubblica" nessun esito a schermo: ${JSON.stringify(msgPub.slice(0, 200))}`);
  esigi(msgPub.includes('✅') && !msgPub.includes('❌'),
    `la pubblicazione e' FALLITA sul pannello host: ${JSON.stringify(msgPub.slice(0, 300))}`);
  console.log(`[HOST] pubblicazione: ${msgPub.slice(0, 120)}`);
  ph.off('request', ascoltaInvii);
  esigi(statoPrimoInvio === 201,
    `il primo invio (quello con la risposta persa) non e' stato salvato dal server: stato ${statoPrimoInvio}`);
  esigi(chiaviInviate.length === 2 && typeof chiaviInviate[0] === 'string'
        && chiaviInviate[0].length >= 8 && chiaviInviate[0] === chiaviInviate[1],
    `il riprova non ha riusato la chiave dell'invio: ${JSON.stringify(chiaviInviate)}`);
  console.log(`[HOST] stessa chiave nei due invii: ${chiaviInviate.length === 2 && chiaviInviate[0] === chiaviInviate[1]}`);

  // Lo SLUG nuovo: l'opzione che prima non c'era. Se la select non si e' aggiornata da sola,
  // la forza "Il mio elenco"; il valore dev'esserci, perche' la prova dell'ospite lo nomina.
  let opzioniDopo = opzioniPrima;
  for (let i = 0; i < 10; i++) {
    opzioniDopo = await ph.evaluate(() =>
      [...document.querySelectorAll('#al_corrente option')].map(o => o.value));
    if (opzioniDopo.length > opzioniPrima.length) break;
    await ph.click('#btnMiei').catch(() => {});
    await ph.waitForTimeout(700);
  }
  const nuovi = opzioniDopo.filter(s => !opzioniPrima.includes(s));
  if (!esigi(nuovi.length === 1,
    `dopo la pubblicazione le opzioni dell'host sono cambiate in modo strano: prima ` +
    `${JSON.stringify(opzioniPrima)} dopo ${JSON.stringify(opzioniDopo)}`)) {
    await browser.close(); chiudi(guasti, sacco);
  }
  const slug = nuovi[0];
  console.log(`[HOST] nuovo annuncio: ${slug}`);

  // ── APRI IL PERIODO: la select del corrente riempie r_slug, poi il form del range ------
  await ph.selectOption('#al_corrente', slug);
  await ph.fill('#r_da', fraOggiPiu(20));
  await ph.fill('#r_a', fraOggiPiu(50));
  await ph.fill('#r_unita', '2');
  await ph.fill('#r_prezzo', '95.50');
  await ph.click('#btnRange');
  let msgRange = '';
  let decisoRange = false;
  for (let i = 0; i < 40 && !decisoRange; i++) {
    await ph.waitForTimeout(500);
    msgRange = ((await ph.innerText('#msgRange').catch(() => '')) || '').trim();
    if (msgRange.includes('✅') || msgRange.includes('❌')) decisoRange = true;
  }
  esigi(msgRange.includes('✅') && !msgRange.includes('❌'),
    `l'apertura del periodo e' FALLITA sul pannello host: ${JSON.stringify(msgRange.slice(0, 300))}`);
  console.log(`[HOST] periodo aperto: ${msgRange.slice(0, 120)}`);

  // ── (6) del 20/11: TITOLO CAMBIATO DOPO UN INVIO SENZA RISPOSTA. Il server riconosce il
  //    «riprova» da chiave + titolo + citta': cambiandoli nasce un annuncio NUOVO, e l'host deve
  //    saperlo prima. Tutto intercettato qui: nessuna richiesta arriva al server, nessun annuncio
  //    nasce. Due direzioni (regola ferrea 10): l'avviso GRIDA col titolo cambiato dopo un invio
  //    senza risposta, e TACE col titolo uguale e dopo un «no» del server (422, niente creato).
  const TITOLO_6 = 'Loft A2 Senza Risposta';
  const inviati6 = [];
  const avvisi6 = [];
  const suDialogo = async d => { avvisi6.push(d.message()); await d.dismiss(); };   // «Annulla»
  ph.on('dialog', suDialogo);
  let modo6 = 'abort';
  await ph.route('**/api/host/pubblica', async route => {
    let ch = 'illeggibile';
    try { ch = (route.request().postDataJSON() || {}).chiave_invio; } catch (e) { /* resta illeggibile */ }
    inviati6.push(ch);
    if (modo6 === 'abort') { await route.abort('failed'); return; }
    if (modo6 === '201') {
      await route.fulfill({ status: 201, contentType: 'application/json',
                            body: JSON.stringify({ slug: slug, stato: 'pubblicato' }) });
      return;
    }
    await route.fulfill({ status: 422, contentType: 'application/json',
                          body: JSON.stringify({ errore: 'campi_non_validi' }) });
  });
  const esito6 = async () => {
    let t = '';
    for (let i = 0; i < 20 && !t.includes('❌') && !t.includes('✅'); i++) {
      await ph.waitForTimeout(250);
      t = ((await ph.innerText('#msgPub').catch(() => '')) || '').trim();
    }
    return t;
  };
  const pulisci6 = () => ph.evaluate(() => { document.getElementById('msgPub').textContent = ''; });
  await ph.fill('#p_titolo', TITOLO_6);
  await ph.fill('#p_citta', CITTA_NUOVA);
  await ph.selectOption('#p_paese', 'IT');
  await ph.fill('#p_cin', CIN);
  await ph.fill('#p_prezzo', '80');
  await pulisci6();
  await ph.click('#btnPubblica');                                   // (a) nessuna risposta
  const msgA = await esito6();
  esigi(msgA.includes('❌'), `(6a) l'invio senza risposta non ha dato «riprova»: ${JSON.stringify(msgA.slice(0, 120))}`);
  await ph.fill('#p_titolo', TITOLO_6 + ' bis');                   // (b) titolo cambiato
  await pulisci6();
  await ph.click('#btnPubblica');
  await ph.waitForTimeout(1200);
  esigi(avvisi6.length === 1 && avvisi6[0].startsWith('⚠️'),
    `(6b) titolo cambiato dopo un invio senza risposta: NESSUN avviso all'host (avvisi: ${JSON.stringify(avvisi6)})`);
  esigi(inviati6.length === 1,
    `(6b) con «Annulla» l'invio e' partito lo stesso: ${inviati6.length} invii`);
  // (c) e (d) contano da dove sono partiti: ogni messaggio dice il SUO guasto, non quello di (b)
  await ph.fill('#p_titolo', TITOLO_6);                            // (c) titolo di nuovo uguale
  modo6 = '422';
  let avvisiPrima = avvisi6.length;
  let inviiPrima = inviati6.length;
  await pulisci6();
  await ph.click('#btnPubblica');
  await esito6();
  esigi(avvisi6.length === avvisiPrima,
    `(6c) col titolo uguale l'avviso grida per niente: ${JSON.stringify(avvisi6.slice(avvisiPrima))}`);
  esigi(inviati6.length === inviiPrima + 1 && inviati6[inviiPrima] === inviati6[0]
        && String(inviati6[0]).length >= 8,
    `(6c) il riprova col titolo uguale non e' partito o non riusa la chiave: ${JSON.stringify(inviati6)}`);
  // (d) code-review 20/11: un «no» del server (422) dice che QUELL'invio non ha creato niente,
  //     non quello senza risposta di prima: cambiando titolo l'avviso deve esserci ancora
  await ph.fill('#p_titolo', TITOLO_6 + ' ter');
  avvisiPrima = avvisi6.length;
  inviiPrima = inviati6.length;
  await pulisci6();
  await ph.click('#btnPubblica');
  await ph.waitForTimeout(1200);
  esigi(avvisi6.length === avvisiPrima + 1,
    `(6d) dopo un 422 il ricordo dell'invio senza risposta e' sparito: nessun avviso col titolo cambiato`);
  esigi(inviati6.length === inviiPrima, `(6d) con «Annulla» l'invio e' partito lo stesso`);
  // (e) code-review 20/11: l'avviso manda a guardare «I miei alloggi»; aprire un annuncio
  //     esistente e tornare al nuovo NON deve cancellare il ricordo (ne' la chiave)
  await ph.evaluate(s => caricaModifica(s), slug);
  await ph.waitForTimeout(1500);
  await ph.click('#btnAnnullaMod');
  await ph.fill('#p_titolo', TITOLO_6 + ' ter');
  await ph.fill('#p_citta', CITTA_NUOVA);
  await ph.selectOption('#p_paese', 'IT');
  await ph.fill('#p_cin', CIN);
  await ph.fill('#p_prezzo', '80');
  avvisiPrima = avvisi6.length;
  inviiPrima = inviati6.length;
  await pulisci6();
  await ph.click('#btnPubblica');
  await ph.waitForTimeout(1200);
  esigi(avvisi6.length === avvisiPrima + 1,
    `(6e) dopo aver aperto un annuncio esistente il ricordo dell'invio senza risposta e' sparito`);
  // (f) silenzio (regola ferrea 10): dopo un salvataggio RIUSCITO (201 finto, niente creato
  //     davvero) i soli «no» del server non avvisano, anche cambiando titolo
  modo6 = '201';
  await ph.fill('#p_titolo', TITOLO_6);                            // titolo gia' tentato: tace
  avvisiPrima = avvisi6.length;
  inviiPrima = inviati6.length;
  await pulisci6();
  await ph.click('#btnPubblica');
  await esito6();
  modo6 = '422';
  for (const t of [' quater', ' quinquies']) {
    await ph.fill('#p_titolo', TITOLO_6 + t);
    await ph.fill('#p_cin', CIN);
    await ph.fill('#p_prezzo', '80');
    await pulisci6();
    await ph.click('#btnPubblica');
    await esito6();
  }
  esigi(avvisi6.length === avvisiPrima,
    `(6f) avviso per niente (titolo gia' tentato, o solo «no» del server dopo un salvataggio): ${JSON.stringify(avvisi6.slice(avvisiPrima))}`);
  esigi(inviati6.length === inviiPrima + 3, `(6f) invii partiti: ${inviati6.length - inviiPrima} su 3`);
  await ph.unroute('**/api/host/pubblica');
  ph.off('dialog', suDialogo);
  console.log(`[HOST] (6) avvisi: ${avvisi6.length}, invii intercettati: ${inviati6.length}`);
  await host.close();

  // ── L'OSPITE, in un ALTRO browser: cerca Milano e deve trovare QUELLO ----------------
  const ospite = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const po = await ospite.newPage();
  sorveglia(po, 'OSPITE', sacco);
  await po.goto(`${BASE}/?lang=${LINGUA}`, { waitUntil: 'domcontentloaded', timeout: 20000 });
  await po.waitForSelector('#citta', { timeout: 20000 });
  await po.fill('#citta', CITTA_NUOVA);
  await po.fill('#checkin', fraOggiPiu(25));     // DENTRO il periodo appena aperto
  await po.fill('#checkout', fraOggiPiu(27));
  await po.click('#btnCerca');

  const card = await po.waitForSelector(`#risultati button[data-slug="${slug}"]`, { timeout: 20000 })
    .then(() => true).catch(() => false);
  if (!esigi(card,
    `l'OSPITE NON TROVA L'ANNUNCIO "${slug}" pubblicato dall'host a ${CITTA_NUOVA}: ` +
    'il confine host->ospite e\' rotto')) {
    await browser.close(); chiudi(guasti, sacco);
  }

  // LA FOTO DELL'HOST deve arrivare fino al browser dell'ospite: il trasporto intero.
  // (il selettore guarda la CARD che CONTIENE il bottone data-slug: l'img sta nella card,
  //  non dentro il bottone -- il primo giro lo ha imparato alla vecchia way, con null.)
  const srcCard = await po.getAttribute(
    `#risultati .card:has(button[data-slug="${slug}"]) img.thumb`, 'src').catch(() => null);
  esigi(!!srcCard && String(srcCard).includes('/uploads/'),
    `la card dell'ospite non mostra la foto caricata dall'host (src: ${JSON.stringify(srcCard)})`);
  console.log(`[OSPITE] card trovata con foto: ${String(srcCard).slice(0, 60)}`);

  await po.click(`#risultati button[data-slug="${slug}"]`);
  const modale = await po.waitForSelector('#modal.open', { timeout: 20000 })
    .then(() => true).catch(() => false);
  esigi(modale, 'il riquadro di prenotazione non si e\' aperto sull\'annuncio nuovo');
  const preventivo = ((await po.innerText('#mQuote').catch(() => '')) || '').trim();
  esigi(preventivo.length > 40,
    `il preventivo sull'annuncio appena pubblicato e' quasi vuoto: ${JSON.stringify(preventivo.slice(0, 120))}`);

  await ospite.close();
  await browser.close();
  chiudi(guasti, sacco);
})().catch(e => { console.error('CRASH del percorso:', e); process.exit(2); });

function chiudi(guasti, sacco) {
  if (sacco.length) {
    guasti.push(`errori JavaScript nel browser (${sacco.length}): ` + [...new Set(sacco)].slice(0, 6).join(' | '));
  }
  console.log('\n====== ESITO ======');
  if (!guasti.length) {
    console.log('PERCORSO COMPLETO: l\'host ha pubblicato con la foto, aperto il periodo, e l\'ospite ha trovato annuncio, foto e preventivo.');
    process.exit(0);
  }
  console.log(`PERCORSO INTERROTTO — ${guasti.length} guasto/i:`);
  guasti.forEach(g => console.log('  - ' + g));
  process.exit(1);
}
