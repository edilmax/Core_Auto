/**
 * CLICK-THROUGH end-to-end dei 3 PANNELLI (host / admin / super-admin=bunker) su PC e Mobile.
 *
 * Simula un utente reale: login via gate REALE (host email+password, admin chiave, bunker
 * DOPPIA chiave admin+codice), poi clicca OGNI bottone/tab SICURO e registra difetti concreti:
 * errori JavaScript in console, pageerror, richieste fallite, risposte HTTP >=400. I bottoni
 * DISTRUTTIVI/di uscita non si cliccano a raffica (denylist) ma si conta che esistano e siano
 * abilitati (reattivi). Gira su due viewport: PC (1280x800) e Mobile (390x844).
 *
 * Serve il server VISIVO avviato a parte:
 *     python collaudi/avvia_server_visivo.py 8099     (accende anche il bunker: SuperPw@1)
 *     node   collaudi/clickthrough_pannelli.js
 *
 * ATTESI in ambiente OFFLINE (chiave Stripe finta sk_test_visivo): 3 endpoint di integrazione
 * Stripe rispondono 5xx con JSON d'errore PULITO (non crash) -> in produzione (sk_live) danno 200.
 * Sono in allowlist: NON contano come difetto. Ogni altro errore JS/HTTP = ROSSO.
 * Dipendenze: playwright (in package.json). node_modules resta fuori dal repo.
 */
const { chromium } = require('playwright');

const BASE = process.env.BASE_VISIVO || 'http://127.0.0.1:8099';
const VIEWPORTS = { PC: { width: 1280, height: 800 }, Mobile: { width: 390, height: 844 } };
const RUOLI = [
  { nome: 'HOST',        entra: '/entra-host',   fill: { '#em': 'host@visivo.it', '#pw': 'password1' }, panel: '/host' },
  { nome: 'ADMIN',       entra: '/entra-admin',  fill: { '#k': 'ak' },                                   panel: '/admin' },
  { nome: 'SUPER-ADMIN', entra: '/entra-bunker', fill: { '#k': 'ak', '#c': 'SuperPw@1' },                panel: '/bunker' },
];
const VIETATI = /elimina|cancella|delete|rimuov|logout|esci|storna|revoca|blocca|disattiv|sospend|kill|reset|azzera/i;
// esiti ATTESI in un click-through CIECO offline (NON difetti): integrazioni Stripe/OXR senza chiave
// reale (5xx pulito, in prod 200) + submit di form cliccati SENZA input (422 = validazione corretta).
const STRIPE_ATTESI = /\/api\/host\/(carta_link|stripe_link)|\/api\/bunker\/(riconciliazione|cambio_valuta|admin_accounts)/;

async function provaRuolo(browser, ruolo, vpNome, vp) {
  const ctx = await browser.newContext({ viewport: vp });
  const page = await ctx.newPage();
  const jsErr = [], httpErr = [], stripeAttesi = [];
  const isStripe = u => STRIPE_ATTESI.test(u);
  // "Failed to load resource: ... status NNN" e' il log browser di una risposta HTTP non-2xx:
  // gia' tracciata (con allowlist) dall'handler response qui sotto -> non e' un errore JS runtime.
  // Teniamo solo i VERI errori JS (pageerror/ReferenceError/TypeError...).
  page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) jsErr.push(m.text().slice(0, 140)); });
  page.on('pageerror', e => jsErr.push('PAGEERROR: ' + String(e).slice(0, 140)));
  page.on('response', r => {
    const s = r.status(), u = r.url();
    if (s >= 400 && u.includes('/api/')) (isStripe(u) ? stripeAttesi : httpErr).push(`${s} ${r.request().method()} ${u.replace(BASE, '')}`);
  });

  await page.goto(BASE + ruolo.entra, { waitUntil: 'networkidle', timeout: 20000 });
  for (const [sel, val] of Object.entries(ruolo.fill)) await page.fill(sel, val);
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), page.click('#go')]);
  await page.waitForTimeout(800);
  if (!page.url().includes(ruolo.panel)) {
    await ctx.close();
    return { ruolo: ruolo.nome, vp: vpNome, login: false, url: page.url().replace(BASE, ''), jsErr, httpErr, stripeAttesi, bottoni: 0, cliccati: 0, disabilitati: 0 };
  }
  await page.waitForTimeout(600);

  const bottoni = await page.$$('button, [role="tab"], .tab, [onclick]');
  let cliccati = 0, disabilitati = 0, totVisibili = 0;
  for (const b of bottoni) {
    let testo;
    try {
      if (!(await b.isVisible())) continue;
      totVisibili++;
      testo = ((await b.innerText().catch(() => '')) || (await b.getAttribute('aria-label').catch(() => '')) || (await b.getAttribute('id').catch(() => '')) || '').trim();
      if (await b.isDisabled().catch(() => false)) { disabilitati++; continue; }
    } catch { continue; }
    if (VIETATI.test(testo)) continue;
    try { await b.click({ timeout: 1500 }); cliccati++; await page.waitForTimeout(250); } catch { /* coperto/staccato: non e' un errore JS */ }
    await page.keyboard.press('Escape').catch(() => {});
  }
  await ctx.close();
  return { ruolo: ruolo.nome, vp: vpNome, login: true, bottoni: totVisibili, cliccati, disabilitati, jsErr, httpErr, stripeAttesi };
}

// TELEGRAM SI AGGIORNA DA SOLO (2/11, il fondatore: «Telegram dice sempre Ricollega e due secondi fa
// l'ho collegato»). L'host si collega DAL TELEFONO: la pagina sul PC non riprende il fuoco e restava
// ferma su «Apri questo link». Lo stato del server lo finge `page.route`, l'orologio lo sposta
// Playwright. Due casi: il primo collegamento deve diventare «collegato» senza toccare la pagina;
// chi e' gia' collegato e chiede il link per un telefono nuovo deve leggere che e' collegato.
async function provaTelegramSiAggiorna(browser) {
  const difetti = [];
  for (const giaCollegato of [false, true]) {
    const ctx = await browser.newContext({ viewport: VIEWPORTS.PC });
    const page = await ctx.newPage();
    await page.clock.install();
    await page.addInitScript(() => { window.open = () => null; });
    let collegato = giaCollegato;
    await page.route('**/api/host/collegamenti', r => r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ telegram: collegato, stripe: 'assente' }) }));
    await page.route('**/api/host/telegram_link', r => r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ link: 'https://t.me/prova_bot?start=x' }) }));
    await page.goto(BASE + RUOLI[0].entra, { waitUntil: 'networkidle', timeout: 20000 });
    for (const [sel, val] of Object.entries(RUOLI[0].fill)) await page.fill(sel, val);
    await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), page.click('#go')]);
    await page.waitForTimeout(1500);
    await page.evaluate(() => document.getElementById('btnTgLink').click());
    await page.waitForTimeout(500);
    collegato = true;                      // l'host preme Avvia sul telefono
    // a passi, con un attimo vero in mezzo: in un salto solo da 70 s l'attesa massima di ogni
    // domanda al server scadrebbe prima della risposta, che arriva in tempo vero
    for (let i = 0; i < 6; i++) { await page.clock.runFor(15000); await page.waitForTimeout(400); }
    const [msg, ok] = await page.evaluate(() => [document.getElementById('tg_msg').textContent, T('tg_ok')]);
    const caso = giaCollegato ? 'gia collegato, link per un telefono nuovo' : 'primo collegamento';
    if (!msg.includes(ok)) difetti.push(`${caso}: il messaggio non dice «${ok}» -> «${msg.slice(0, 90)}»`);
    if (giaCollegato && !msg.includes('t.me/prova_bot')) difetti.push(`${caso}: il link per il telefono nuovo e' sparito`);
    await ctx.close();
  }
  return difetti;
}

// IL PULSANTE DICE COSA E' SUCCESSO DAVVERO (2/11, giro di ogni pulsante per il fondatore).
// «Copia» scriveva «Copiato!» anche quando il browser rifiutava la copia (qui il permesso non
// c'e', come su molti telefoni); «Crea» degli operatori del Bunker buttava la risposta del
// server, quindi un'email sbagliata non diceva niente.
async function provaMessaggiDeiPulsanti(browser) {
  const difetti = [];
  const entra = async (ruolo) => {
    const ctx = await browser.newContext({ viewport: VIEWPORTS.PC });
    const page = await ctx.newPage();
    await page.goto(BASE + ruolo.entra, { waitUntil: 'networkidle', timeout: 20000 });
    for (const [sel, val] of Object.entries(ruolo.fill)) await page.fill(sel, val);
    await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), page.click('#go')]);
    await page.waitForTimeout(1500);
    return [ctx, page];
  };
  let [ctx, page] = await entra(RUOLI[0]);
  const copia = await page.evaluate(async () => {
    let negata = false;
    try { await navigator.clipboard.writeText('x'); } catch (_) { negata = true; }
    document.getElementById('btnCopiaRef').click();
    await new Promise(r => setTimeout(r, 300));
    return [negata, document.getElementById('btnCopiaRef').textContent, T('b_copiato')];
  });
  if (!copia[0]) difetti.push("copia: qui il browser permette la copia, la prova non vede il caso del rifiuto (NON ESEGUITA)");
  else if (copia[1] === copia[2]) difetti.push(`copia rifiutata dal browser, ma il pulsante dice «${copia[2]}»`);
  await ctx.close();
  [ctx, page] = await entra(RUOLI[2]);
  await page.fill('#aaEmail', 'non-una-email');
  await page.click('#btnAaCrea');
  await page.waitForTimeout(1500);
  const stato = await page.evaluate(() => { const e = document.getElementById('aaStat'); return e ? e.textContent : null; });
  if (stato === null || !stato.includes('❌')) difetti.push(`crea operatore con email sbagliata: nessun messaggio d'errore -> «${stato}»`);
  await ctx.close();
  return difetti;
}

// L'OCCHIETTO SI VEDE (20/12, trovato in foto). 👁 e' un segno che prende il colore del testo, e nei
// bottoni il testo e' bianco (scuro nel bunker): sullo sfondo della pagina spariva. Si misura il
// contrasto del segno con lo sfondo che ha DIETRO, coperto e scoperto: 3 a 1 e' il minimo per un
// comando (WCAG 2.2, 1.4.11). Il conto e' sui colori calcolati dal browser, non sul nome dello stile.
async function provaOcchietti(browser) {
  const difetti = [];
  for (const ruolo of RUOLI) {
    const ctx = await browser.newContext({ viewport: VIEWPORTS.PC });
    const page = await ctx.newPage();
    await page.goto(BASE + ruolo.entra, { waitUntil: 'networkidle', timeout: 20000 });
    for (const [sel, val] of Object.entries(ruolo.fill)) await page.fill(sel, val);
    await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), page.click('#go')]);
    await page.waitForTimeout(800);
    difetti.push(...(await page.evaluate(() => {
      const rgba = s => { const n = (s.match(/[\d.]+/g) || []).map(Number); return [n[0], n[1], n[2], n.length > 3 ? n[3] : 1]; };
      const sopra = (c, f, a) => [0, 1, 2].map(i => c[i] * a + f[i] * (1 - a));
      const luce = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
      const contrasto = b => {
        const catena = []; for (let e = b; e; e = e.parentElement) catena.unshift(e);
        let fondo = [255, 255, 255], opaco = 1;
        for (const e of catena) { const s = getComputedStyle(e), c = rgba(s.backgroundColor); if (s.backgroundImage !== 'none') return -1; opaco *= Number(s.opacity); fondo = sopra(c, fondo, c[3] * opaco); }
        const t = rgba(getComputedStyle(b).color), l = [luce(sopra(t, fondo, t[3] * opaco)), luce(fondo)].sort((x, y) => y - x);
        return (l[0] + 0.05) / (l[1] + 0.05);
      };
      const campi = [...document.querySelectorAll('input[type="password"]')], rotti = [];
      if (!campi.length) return ['nessun campo chiave trovato (NON ESEGUITA)'];
      for (const c of campi) {
        const b = c.nextElementSibling;
        if (!b || b.tagName !== 'BUTTON' || !c.dataset.occhio) { rotti.push(`#${c.id}: senza occhietto`); continue; }
        for (const atteso of ['password', 'text']) {
          const k = contrasto(b);
          if (c.type !== atteso) rotti.push(`#${c.id}: il campo e' «${c.type}», atteso «${atteso}»`);
          if (k < 3) rotti.push(`#${c.id}: occhietto ${b.textContent} poco visibile col campo «${atteso}», contrasto ${k.toFixed(2)} (minimo 3)`);
          b.click();
        }
        if (c.type !== 'password') rotti.push(`#${c.id}: il secondo clic non copre di nuovo la chiave`);
      }
      return rotti;
    })).map(d => `${ruolo.nome} ${d}`));
    await ctx.close();
  }
  return difetti;
}

// LA CHIAVE NON RESTA SCRITTA (20/12, trovata dalla revisione dell'occhietto). Usciti dal pannello, il modulo
// d'ingresso tornava con la chiave ancora dentro: chi si sedeva dopo la leggeva con un clic. Si entra dal modulo
// DELLA PAGINA con la chiave scoperta, si esce col pulsante, e ogni campo dev'essere vuoto e coperto. E l'occhietto
// sta ACCANTO al campo: nell'host era una striscia sotto, larga quanto lui, e un clic nel vuoto scopriva la chiave.
async function provaChiaveDopoEsci(browser) {
  const difetti = [];
  const ferma = async (p, rotta, poi = r => r.continue()) => { let via; const attesa = new Promise(r => { via = r; }); await p.route(rotta, async r => { await attesa; await poi(r); }); return via; };
  const risponde = (status, corpo) => r => r.fulfill({ status, contentType: 'application/json', body: JSON.stringify(corpo) });
  const giri = {
    async HOST(p, scopri, pulito) {
      const entra = async (email, pw) => { await p.fill('#au_email', email); if (pw) await p.fill('#au_pw', pw); await p.click('#btnLogin'); await p.waitForSelector('#btnLogout', { state: 'visible', timeout: 8000 }); };
      const iban = async (atteso, altrimenti) => { await p.waitForFunction(v => document.getElementById('fx_iban').value === v, atteso, { timeout: 4000 }).catch(() => { throw new Error(altrimenti); }); };
      const scade = async () => { await p.route('**/api/host/alloggi', risponde(401, { errore: 'token_scaduto' })); await p.evaluate(() => verificaSessione()); await p.waitForSelector('#au_pw', { state: 'visible', timeout: 8000 }); await p.unroute('**/api/host/alloggi'); };
      let fiscali = { iban: 'DEL-PRIMO' };
      await p.route('**/api/host/dac7_stato', r => risponde(200, { ok: true, dati: fiscali })(r));
      await scopri('au_pw', 'password1'); await scopri('hostkey', 'ChiaveProva1'); await entra('host@visivo.it');
      for (const id of ['au_pw', 'hostkey']) await pulito(id, 'appena entrati');   // vale anche per la sessione scaduta
      await iban('DEL-PRIMO', 'PREMESSA MANCANTE: il primo host non vede i suoi dati fiscali');
      // il server toglie ai bordi solo gli spazi che toglie Python: con un segno invisibile in testa (BOM) l'indirizzo e'
      // un ALTRO conto, e la pagina non deve prenderlo per lo stesso host (terrebbe i dati del primo)
      if (await p.evaluate(() => stessoHost('\ufeffhost@visivo.it', 'host@visivo.it'))) difetti.push('HOST un indirizzo che per il server e\' un altro conto (segno invisibile in testa) viene preso per lo stesso host');
      // sessione scaduta: lo STESSO host rientra e ritrova quello che scriveva, un ALTRO non vede i dati del primo
      await p.evaluate(() => { document.getElementById('p_titolo').value = 'bozza'; });
      // l'email scritta con altre maiuscole e' lo STESSO conto: il server la porta in minuscolo (fase88; quarta revisione)
      await scade(); await entra('Host@Visivo.it', 'password1'); await p.waitForTimeout(800);
      if (await p.inputValue('#p_titolo') !== 'bozza') difetti.push('HOST la sessione scade e lo stesso host, rientrando, perde quello che scriveva');
      // un host DAVVERO diverso (prima era lo stesso conto in maiuscolo, e la prova passava solo grazie al difetto)
      await scade(); fiscali = {}; await entra('riaccetta@visivo.it', 'password1'); await p.waitForTimeout(1500);
      if (await p.inputValue('#fx_iban') || await p.inputValue('#p_titolo')) difetti.push('HOST a sessione scaduta chi entra dopo vede i dati dell\'host di prima');
      await scade(); await entra('host@visivo.it', 'password1'); await p.waitForTimeout(1500);   // torna il primo host
      // un'altra scheda aperta sullo stesso pannello: dopo «Esci» non resta coi dati di prima (seconda revisione del
      // 20/12: chi entra dopo li salverebbe come suoi, perche' la scheda legge il biglietto nuovo dalla memoria del browser)
      const b = await p.context().newPage();
      await b.route('**/api/host/dac7_stato', risponde(200, { ok: true, dati: { iban: 'DELLA-SCHEDA' } }));
      await b.goto(p.url(), { waitUntil: 'networkidle', timeout: 20000 });
      await b.waitForFunction(() => document.getElementById('fx_iban').value === 'DELLA-SCHEDA', null, { timeout: 4000 }).catch(() => { throw new Error('PREMESSA MANCANTE: la seconda scheda non vede i dati fiscali'); });
      await p.bringToFront();
      // la sessione scade nell'altra scheda e lo stesso host rientra: qui ritrova quello che scriveva (terza revisione)
      await b.evaluate(() => { document.getElementById('p_titolo').value = 'bozza-b'; });
      await scade(); await entra('Host@Visivo.it', 'password1'); await b.waitForTimeout(800);
      if (await b.inputValue('#p_titolo').catch(() => '') !== 'bozza-b') difetti.push('HOST la sessione scade in un\'altra scheda e lo stesso host, rientrando, perde quello che scriveva');
      // «Esci» col server lento: pannello e biglietto spariscono subito, non si rientra a meta', e la pagina si ricarica
      await p.evaluate(() => { document.getElementById('fx_iban').value = 'DEL-PRIMO'; });
      const viaUscita = await ferma(p, '**/api/gate/logout');
      await p.click('#btnLogout');
      await p.waitForSelector('#au_pw', { state: 'visible', timeout: 2000 }).catch(() => difetti.push('HOST «Esci» aspetta il server: il pannello resta aperto'));
      if (await p.evaluate(() => !!localStorage.getItem('bookinvip_host_token'))) difetti.push('HOST «Esci» aspetta il server: il biglietto resta nel browser');
      await b.waitForFunction(() => !document.getElementById('fx_iban').value, null, { timeout: 4000 }).catch(() => difetti.push('HOST dopo «Esci» un\'altra scheda aperta resta coi dati fiscali di prima'));
      for (const id of ['au_pw', 'hostkey']) await pulito(id, 'dopo «Esci»');
      const c = await p.locator('#au_pw').boundingBox();
      if (c) { await p.mouse.click(c.x + c.width / 2, c.y + c.height / 2); await p.keyboard.type('x'); }
      if (await p.inputValue('#au_pw')) difetti.push('HOST si puo\' rientrare mentre «Esci» non ha finito: il permesso nuovo viene tolto');
      viaUscita(); await p.waitForURL('**/entra-host', { timeout: 8000 }).catch(() => difetti.push('HOST dopo «Esci» i dati fiscali restano nella pagina per chi entra dopo'));
    },
    async ADMIN(p) {
      await p.fill('#adminkey', 'ak'); await p.waitForTimeout(600);
      const salvata = () => p.evaluate(() => Object.values(localStorage).includes('ak'));
      if (!await salvata()) throw new Error('PREMESSA MANCANTE: il pannello admin non salva la chiave, questa prova non guarda niente');
      // altre schede admin nello stesso browser (seconda revisione del 20/12): chi svuota il campo per riscrivere la
      // chiave non fa uscire le altre, e chi entra con la chiave principale non se la vede cancellare dalla scheda
      // di un operatore rimasta aperta
      const q = await p.context().newPage(); await q.goto(p.url(), { waitUntil: 'networkidle', timeout: 20000 });
      await q.evaluate(() => { window.__resta = 1; });
      await p.fill('#adminkey', ''); await p.waitForTimeout(800);
      if (!await q.evaluate(() => window.__resta).catch(() => 0)) difetti.push('ADMIN chi svuota il campo chiave per riscriverla fa uscire le altre schede admin');
      await p.fill('#adminkey', 'ak'); await p.waitForTimeout(600);
      await q.evaluate(() => localStorage.setItem('bookinvip_admin_op', 'op-finto'));
      const e = await p.context().newPage(); await e.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
      await e.fill('#k', 'ak'); await Promise.all([e.waitForURL('**/admin.html', { timeout: 20000 }), e.click('#go')]);
      await e.waitForTimeout(1000);
      if (!await salvata()) difetti.push('ADMIN entrando con la chiave principale, la scheda di un operatore gia\' aperta la cancella');
      await e.close(); await q.close(); await p.bringToFront(); await p.waitForLoadState('networkidle');
      const viaUscita = await ferma(p, '**/api/gate/logout');
      await p.click('#btnLogout');
      await p.waitForSelector('#adminkey', { state: 'hidden', timeout: 2000 }).catch(() => difetti.push('ADMIN «Esci» aspetta il server: il pannello resta aperto'));
      if (await salvata() || await p.inputValue('#adminkey')) difetti.push('ADMIN «Esci» aspetta il server: la chiave resta nel browser');
      viaUscita(); await p.waitForURL('**/entra-admin', { timeout: 8000 }).catch(() => difetti.push('ADMIN dopo «Esci» la pagina riservata resta aperta'));
      // il server non chiude la sessione del bunker aperta dal pannello: si avvisa e si puo' riprovare, come per il
      // biglietto dell'operatore (la risposta e' quella vera del server quando la chiusura fallisce)
      const USCITA_BUNKER = '**/api/bunker/logout';
      const conBunker = async () => { await p.fill('#k', 'ak'); await Promise.all([p.waitForURL('**/admin.html', { timeout: 20000 }), p.click('#go')]);
        await p.evaluate(() => { sessionStorage.setItem('bv_bunker_sess', 'non-valida'); sessionStorage.setItem('bv_bunker_exp', String(Date.now() + 600000)); }); };
      await conBunker(); await p.route(USCITA_BUNKER, risponde(200, { ok: true, revocata: false, chiuse: 'errore' }));
      await p.click('#btnLogout');
      await p.waitForFunction(() => { const m = document.getElementById('msg'); return !!m && m.textContent.startsWith('⚠️'); }, null, { timeout: 4000 }).catch(() => difetti.push('ADMIN il server non ha chiuso la sessione del bunker e «Esci» non lo dice'));
      if (await p.evaluate(() => sessionStorage.getItem('bv_bunker_sess')).catch(() => null) !== 'non-valida') difetti.push('ADMIN «Esci» non riuscito sul bunker: la sessione si butta e non si puo\' riprovare');
      if (await p.inputValue('#adminkey').catch(() => '') !== 'ak' || !await salvata().catch(() => false)) difetti.push('ADMIN «Esci» non riuscito: il pannello torna senza la chiave e non funziona piu\'');
      // il server VERO non riconosce quella sessione (chiave della firma cambiata): non c'e' niente da chiudere e si
      // esce, come nel bunker; prima si restava dentro fino alla scadenza (voce 296)
      await p.unroute(USCITA_BUNKER); await p.click('#btnLogout');
      await p.waitForURL('**/entra-admin', { timeout: 8000 }).catch(() => difetti.push('ADMIN sessione del bunker non riconosciuta dal server: «Esci» non esce piu\''));
      // «Esci» che chiude solo questa sessione (rete cambiata), anche al secondo tentativo dopo una risposta persa per
      // strada: le altre restano aperte e si dice, come nel bunker; con «tutte» nessun avviso (voce 296)
      for (const [chiuse, avvisa] of [['una', true], ['gia_una', true], ['tutte', false], ['gia_chiusa', false]]) {
        await p.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 }); await conBunker();
        const avvisi = []; const segna = d => { avvisi.push(d.message()); d.accept(); }; p.on('dialog', segna);
        await p.route(USCITA_BUNKER, risponde(200, { ok: true, revocata: true, chiuse }));
        await p.click('#btnLogout'); await p.waitForURL('**/entra-admin', { timeout: 8000 }).catch(() => difetti.push(`ADMIN «Esci» che chiude ${chiuse}: la pagina non esce`));
        if (avvisi.length !== (avvisa ? 1 : 0) || avvisi.some(m => m.length < 20)) difetti.push(`ADMIN «Esci» che chiude ${chiuse}: avvisi ${JSON.stringify(avvisi)}`);
        p.off('dialog', segna); await p.unroute(USCITA_BUNKER);
      }
    },
    async 'SUPER-ADMIN'(p, scopri, pulito) {
      // l'ingresso admin salva la chiave nella memoria del browser: anche da li' deve sparire con «Esci» dal bunker,
      // e dalla scheda admin rimasta aperta
      const salvata = () => p.evaluate(() => Object.values(localStorage).includes('ak'));
      const a = await p.context().newPage();
      const apriAdmin = async () => { await a.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 }); await a.fill('#k', 'ak'); await Promise.all([a.waitForURL('**/admin.html', { timeout: 20000 }), a.click('#go')]); await p.bringToFront(); };
      // se la sala non si apre, si dice QUALE ingresso, cosa mostra la pagina e la storia delle sessioni del bunker
      // (ora d'ingresso/codice di ogni sessione nata e di ogni uscita mandata): un rosso senza nome non si insegue
      const dec = t => { try { const j = JSON.parse(Buffer.from(String(t).split('.')[0], 'base64url').toString()); return `${j.iat}/${j.nonce}`; } catch (_) { return '?'; } };
      const storia = [];
      p.context().on('response', async r => { if (r.url().endsWith('/api/bunker/login')) { const s = (await r.json().catch(() => ({}))).sessione; if (s) storia.push('nata ' + dec(s)); } });
      p.context().on('request', r => { if (r.url().endsWith('/api/bunker/logout')) storia.push('uscita ' + dec(r.headers()['x-bunker-session'])); });
      const inSala = (dove) => p.waitForSelector('#sala', { state: 'visible', timeout: 8000 }).catch(async e => { throw new Error(`${dove}: la sala non si apre [${await p.evaluate(() => [location.pathname, document.getElementById('loginStat').textContent, SESS ? 'dentro' : 'fuori'].join(' | ')).catch(x => String(x).slice(0, 80))}] storia: ${storia.slice(-4).join(', ')}`); });
      await apriAdmin();
      if (!await salvata()) throw new Error('PREMESSA MANCANTE: l\'ingresso admin non salva la chiave, questa prova non guarda niente');
      await scopri('ak', 'ak'); await scopri('pw', 'SuperPw@1');
      await p.click('#btnEntra'); await inSala('primo ingresso');
      await p.fill('#aaEmail', 'secondo@visivo.it'); await scopri('aaPw', 'Operatore@1');
      await p.click('#btnAaCrea'); await pulito('aaPw', 'dopo «Crea»');
      await p.fill('#aaPw', 'Operatore@2');
      const rientra = async (dove) => { await p.fill('#ak', 'ak'); await p.fill('#pw', 'SuperPw@1'); await p.click('#btnEntra'); await inSala('rientro ' + dove); };
      const nelBunker = async (dove) => { await p.goto(BASE + '/entra-bunker', { waitUntil: 'networkidle', timeout: 20000 }); await p.fill('#k', 'ak'); await p.fill('#c', 'SuperPw@1'); await Promise.all([p.waitForURL('**/bunker.html', { timeout: 20000 }), p.click('#go')]); await inSala(dove); };
      // la sessione cade con due richieste in volo: il primo 403 chiude e vuota, il secondo non cancella quello che si riscrive
      const viaTardi = await ferma(p, '**/api/bunker/integrita', risponde(403, {}));
      await p.route('**/api/bunker/export_contabile', risponde(403, {}));
      await p.click('#btnAgg'); await p.click('#btnEstratto'); await p.waitForSelector('#ak', { state: 'visible', timeout: 8000 });
      for (const id of ['ak', 'pw', 'aaPw']) await pulito(id, 'a sessione caduta');
      await p.fill('#ak', 'riscritta');
      const tardi = p.waitForResponse('**/api/bunker/integrita', { timeout: 8000 }); viaTardi(); await tardi; await p.waitForTimeout(300);
      if (await p.inputValue('#ak') !== 'riscritta') difetti.push('SUPER-ADMIN una risposta arrivata tardi cancella la chiave che si sta riscrivendo');
      await p.unroute('**/api/bunker/integrita'); await p.unroute('**/api/bunker/export_contabile');
      // il server non annulla la sessione: non si dice «Uscito»
      await rientra('prima del server che non annulla'); await p.route('**/api/bunker/logout', risponde(200, { ok: true, revocata: false })); await p.click('#btnEsci');
      await p.waitForFunction(() => document.getElementById('loginStat').textContent.length > 3, null, { timeout: 8000 });
      if (!(await p.textContent('#loginStat')).startsWith('❌')) difetti.push('SUPER-ADMIN il server non ha annullato la sessione e la pagina dice «Uscito»');
      await p.unroute('**/api/bunker/logout');
      // un comando che il server NON esegue si dice (22/12, /code-review): la pagina buttava via la risposta, e dopo
      // «ATTIVA FREEZE» rifiutato restava «stato: non disponibile» coi soldi che si muovevano. Il server e' finto solo
      // per il POST: lo stato si rilegge da quello vero. Nell'altra direzione, un comando riuscito non mostra errori
      const COMANDI = [['#btnBlkOn', 'blocco_globale', '#blkStato'], ['#btnBlkOff', 'blocco_globale', '#blkStato'], ['#btnRtOn', 'ritenuta', '#rtStato'],
        ['#btnRtOff', 'ritenuta', '#rtStato'], ['#btnCkOn', 'checkin_online', '#ckStato'], ['#btnCkOff', 'checkin_online', '#ckStato'], ['#btnCvAgg', 'cambio_valuta/aggiorna', '#cvStato']];
      const GUASTI = [['il server risponde 500', risponde(500, { errore: 'errore_interno' }), true], ['la rete cade', r => r.abort(), true],
        ['il server dice di no (200)', risponde(200, { impostato: false, aggiornato: false }), true],
        ['la sessione e\' chiusa (403)', risponde(403, { errore: 'bunker_richiesto' }), true], ['il comando riesce', risponde(200, { ok: true }), false]];
      // l'errore e' un AVVISO da chiudere a mano: scritto nel riquadro dello stato, una rilettura partita prima e
      // arrivata tardi lo copriva con «operativo» (22/12, quinta /code-review)
      let letti = []; const accetta = d => { if (d.type() === 'alert') letti.push(d.message()); return d.accept('prova'); }; p.on('dialog', accetta);
      const [chiuso, nonConf] = await p.evaluate(() => [T.js_cmd_chiuso, T.js_cmd_no]);
      for (const [guasto, poi, male] of GUASTI) for (const [btn, rotta, stato] of COMANDI) {
        if (!await p.evaluate(() => !!SESS)) await rientra('prima dei comandi non eseguiti');
        const url = '**/api/bunker/' + rotta; let partiti = 0;
        await p.route(url, r => { if (r.request().method() !== 'POST') return r.continue(); partiti++; return poi(r); });
        await p.evaluate(s => { document.querySelector(s).textContent = ''; document.getElementById('loginStat').textContent = ''; }, stato);
        letti = []; await p.click(btn);
        await p.waitForFunction(s => (document.querySelector(s).textContent + document.getElementById('loginStat').textContent).length > 3, stato, { timeout: 8000 }).catch(() => {});
        await p.waitForTimeout(400);
        const dove = await p.evaluate(() => SESS ? 'dentro' : 'fuori'), atteso = guasto.includes('403') ? chiuso : nonConf;
        if (partiti !== 1) throw new Error(`PREMESSA MANCANTE: ${btn} ha mandato ${partiti} comandi, ne serve uno`);
        if (letti.length !== (male ? 1 : 0) || (male && !letti[0].startsWith('❌ ' + atteso))) difetti.push(`SUPER-ADMIN ${btn}, ${guasto}: avvisi ${JSON.stringify(letti).slice(0, 80)}`);
        if ((dove === 'fuori') !== guasto.includes('403')) difetti.push(`SUPER-ADMIN ${btn}, ${guasto}: la pagina resta ${dove}`);
        await p.unroute(url);
      }
      // la rete che si BLOCCA (nessuna risposta, nessun errore): scaduto il tempo si dice «non confermato» anche se lo
      // stato non si rilegge, e mentre si aspetta non resta in vista lo stato di prima (22/12, seconda /code-review)
      const FREEZE = '**/api/bunker/blocco_globale', scritto = () => p.textContent('#blkStato');
      if (!await p.evaluate(() => !!SESS)) await rientra('prima della rete bloccata');
      let fermi = 0; await p.route(FREEZE, () => { fermi++; });
      await p.evaluate(() => { window.__TEMPO_MAX_MS = 1500; document.getElementById('blkStato').textContent = 'STATO DI PRIMA'; });
      letti = []; await p.click('#btnBlkOn'); await p.waitForTimeout(500);
      if ((await scritto()).includes('STATO DI PRIMA')) difetti.push('SUPER-ADMIN «ATTIVA FREEZE» in attesa del server: resta in vista lo stato di prima');
      await p.waitForTimeout(3000);
      if (!fermi) throw new Error('PREMESSA MANCANTE: con la rete bloccata il FREEZE non e\' partito');
      if (!letti.some(m => m.includes(nonConf))) difetti.push(`SUPER-ADMIN «ATTIVA FREEZE» con la rete bloccata: nessun avviso, la pagina scrive «${(await scritto()).slice(0, 60)}»`);
      await p.unroute(FREEZE);
      // il server risponde 200 e il corpo si ferma a meta' (voce 300): anche qui «non confermato», non «…» per sempre
      if (!await p.evaluate(() => !!SESS)) await rientra('prima del corpo fermo');
      await p.evaluate(() => { window.__vera = window.fetch; window.fetch = (u, o) => !o || o.method !== 'POST' ? window.__vera(u, o)
        : Promise.resolve(new Response(new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode('{"imp')); o.signal.addEventListener('abort', () => c.error(o.signal.reason)); } }), { status: 200 })); });
      letti = []; await p.click('#btnBlkOn'); await p.waitForTimeout(3500);
      if (!letti.some(m => m.includes(nonConf))) difetti.push('SUPER-ADMIN «ATTIVA FREEZE», il server risponde 200 e il corpo si ferma: nessun avviso, la pagina aspetta per sempre');
      await p.evaluate(() => { window.fetch = window.__vera; delete window.__TEMPO_MAX_MS; });
      // le 12 letture della sala e gli operatori (voce 296): un 403 riporta all'ingresso, e la sessione che la pagina butta
      // si chiude anche sul server (con la rete cambiata li' e' ancora viva); la pagina dice perche' si e' fuori
      const viva = async s => (await p.context().request.get(BASE + '/api/bunker/integrita', { headers: { 'X-Admin-Key': 'ak', 'X-Bunker-Session': s } })).status() === 200;
      const PORTE = [['aggiorna()', 'integrita'], ['scaricaEstratto()', 'export_contabile'], ['conformita()', 'dac7_conformita'], ['scaricaDac7()', 'dac7_report'],
        ['riconcilia()', 'riconciliazione'], ['scaglioni()', 'scaglioni_host'], ['proveLegali()', 'prove_legali'], ['scaricaDossier("csv")', 'export_legale'],
        ['costiTecnici()', 'costi_tecnici'], ['marche()', 'marche_temporali'], ['scaricaTsr("1")', 'marca.tsr'], ['marcaOra()', 'marca_ora'],
        ['aaPost({azione:"revoca",email:"nessuno@visivo.it"})', 'admin_accounts']];
      for (const [gesto, rotta] of PORTE) {
        if (!await p.evaluate(() => !!SESS)) await rientra('prima di ' + gesto);
        const url = u => u.pathname === '/api/bunker/' + rotta, buttata = await p.evaluate(() => SESS); let rifiuti = 0;
        if (!await viva(buttata)) throw new Error(`PREMESSA MANCANTE: la sessione non e' viva prima di ${gesto}`);
        await p.route(url, r => { rifiuti++; return risponde(403, { errore: 'bunker_richiesto' })(r); });
        await p.evaluate(g => { document.getElementById('loginStat').textContent = ''; (0, eval)(g); }, gesto);
        await p.waitForFunction(() => !SESS, null, { timeout: 8000 }).catch(() => {}); await p.waitForTimeout(600);
        if (!rifiuti) throw new Error(`PREMESSA MANCANTE: ${gesto} non ha chiamato ${rotta}`);
        if (await p.evaluate(() => !!SESS)) difetti.push(`SUPER-ADMIN ${gesto} rifiutato (403): la sala resta aperta`);
        if (await viva(buttata)) difetti.push(`SUPER-ADMIN ${gesto} rifiutato (403): la sessione buttata dalla pagina resta VIVA sul server`);
        if (!(await p.textContent('#loginStat')).includes(chiuso)) difetti.push(`SUPER-ADMIN ${gesto} rifiutato (403): si torna all'ingresso e nessuno dice perche'`);
        await p.unroute(url);
      }
      // il rifiuto di una lettura arriva TARDI, quando si e' gia' rientrati: non butta fuori dalla sessione nuova
      if (!await p.evaluate(() => !!SESS)) await rientra('prima della lettura in ritardo');
      const viaLettura = await ferma(p, '**/api/bunker/export_contabile', risponde(403, {}));
      await p.click('#btnEstratto'); await p.evaluate(() => esci()); await rientra('con la lettura ancora in viaggio');
      const dopo = await p.evaluate(() => SESS), arrivata = p.waitForResponse('**/api/bunker/export_contabile', { timeout: 8000 });
      viaLettura(); await arrivata; await p.waitForTimeout(600);
      if (await p.evaluate(() => SESS) !== dopo) difetti.push('SUPER-ADMIN il rifiuto in ritardo di una lettura vecchia butta fuori dalla sessione nuova');
      await p.unroute('**/api/bunker/export_contabile');
      // comando rifiutato (403, la rete e' cambiata): la sessione che la pagina butta si chiude anche sul server; se non
      // ci si riesce, resta scritto che il comando non e' partito e si puo' riprovare
      for (const [caso, esciVa] of [['«Esci» arriva', true], ['«Esci» non arriva', false]]) {
        if (!await p.evaluate(() => !!SESS)) await rientra('prima del comando rifiutato, ' + caso);
        const buttata = await p.evaluate(() => SESS);
        const vivaSulServer = async () => (await p.context().request.get(BASE + '/api/bunker/integrita', { headers: { 'X-Admin-Key': 'ak', 'X-Bunker-Session': buttata } })).status() === 200;
        if (!await vivaSulServer()) throw new Error('PREMESSA MANCANTE: la sessione non e\' viva prima del comando rifiutato');
        await p.route(FREEZE, r => r.request().method() === 'POST' ? risponde(403, { errore: 'bunker_richiesto' })(r) : r.continue());
        if (!esciVa) await p.route('**/api/bunker/logout', r => r.abort());
        await p.click('#btnBlkOn'); await p.waitForFunction(() => !SESS, null, { timeout: 8000 }).catch(() => {}); await p.waitForTimeout(1000);
        const detto = await p.textContent('#loginStat'), nome = `SUPER-ADMIN comando rifiutato, ${caso}`;
        if (!detto.startsWith('❌ ' + await p.evaluate(() => T.js_cmd_chiuso))) difetti.push(`${nome}: la pagina scrive «${detto.slice(0, 60)}»`);
        if (esciVa && await vivaSulServer()) difetti.push(`${nome}: la sessione buttata dalla pagina resta VIVA sul server`);
        if (await p.isVisible('#btnRiprovaEsci') === esciVa) difetti.push(`${nome}: «riprova» ${esciVa ? 'in vista senza motivo' : 'non si vede e la sessione resta viva'}`);
        await p.unroute(FREEZE); if (!esciVa) await p.unroute('**/api/bunker/logout');
      }
      // il server non riconosce piu' quella sessione (chiave della firma cambiata): non c'e' niente da chiudere, si rientra
      if (!await p.evaluate(() => !!SESS)) await rientra('prima della sessione non riconosciuta');
      await p.route(FREEZE, r => r.request().method() === 'POST' ? risponde(403, { errore: 'bunker_richiesto' })(r) : r.continue());
      await p.route('**/api/bunker/logout', risponde(200, { ok: true, revocata: false, chiuse: '' }));
      await p.click('#btnBlkOn'); await p.waitForFunction(() => !SESS, null, { timeout: 8000 }); await p.waitForTimeout(800);
      await p.fill('#ak', 'ak'); await p.fill('#pw', 'SuperPw@1'); await p.click('#btnEntra');
      await p.waitForSelector('#sala', { state: 'visible', timeout: 5000 }).catch(() => difetti.push('SUPER-ADMIN sessione non riconosciuta dal server: non si rientra piu\' finche\' non si ricarica la pagina'));
      await p.unroute(FREEZE); await p.unroute('**/api/bunker/logout'); await p.evaluate(() => esci());
      if (await p.evaluate(() => !!USCITA)) await p.reload({ waitUntil: 'networkidle' });
      // sessione scaduta mentre la finestrella aspettava: il comando non parte (sul server sarebbe un allarme) e si dice
      await rientra('prima della sessione scaduta'); let inutili = 0; await p.route(FREEZE, r => { if (r.request().method() === 'POST') inutili++; return r.continue(); });
      await p.evaluate(() => { EXP = Date.now() - 1; document.getElementById('btnBlkOn').click(); });   // insieme: il controllo ogni 10 secondi della pagina, scattando in mezzo, uscirebbe da solo
      await p.waitForTimeout(800);
      if (inutili) difetti.push('SUPER-ADMIN sessione scaduta: il comando parte lo stesso e sul server e\' un allarme falso');
      if (!(await p.textContent('#loginStat')).startsWith('❌')) difetti.push('SUPER-ADMIN sessione scaduta: il comando non parte e la pagina non lo dice');
      await p.unroute(FREEZE);
      // il rifiuto (403) arriva TARDI: (a) quando si e' gia' rientrati, non butta fuori dalla sessione nuova; (b) quando
      // un'altra scheda ha fatto «Esci», si legge prima che la pagina cambi, anche con un secondo comando gia' finito;
      // (c) quando l'«Esci» non e' riuscito e si rientra (22/12, terza e quarta /code-review)
      const rifiutoTardi = async (poi) => { let via, partito; const libero = new Promise(r => { via = r; }), inVolo = new Promise(r => { partito = r; });
        await p.route(FREEZE, async r => { if (r.request().method() !== 'POST') return r.continue(); partito(); await libero; return poi(r).catch(() => {}); });
        await p.click('#btnBlkOn'); await inVolo; return via; };
      const no403 = risponde(403, { errore: 'bunker_richiesto' }), esciAltrove = () => p.evaluate(() => { new BroadcastChannel('bookinvip_admin_esci').postMessage('esci'); });
      letti = []; await rientra('prima del rifiuto in ritardo'); let arriva = await rifiutoTardi(no403);
      await p.evaluate(() => esci()); await rientra('col rifiuto ancora in viaggio'); const nuova = await p.evaluate(() => SESS);
      arriva(); await p.waitForTimeout(1200);
      if (await p.evaluate(() => SESS) !== nuova) difetti.push('SUPER-ADMIN il rifiuto in ritardo di un comando vecchio butta fuori dalla sessione nuova');
      else if (!letti.some(m => m.includes(chiuso))) difetti.push('SUPER-ADMIN rientrati, il rifiuto in ritardo di un comando vecchio non si dice');
      await p.unroute(FREEZE);
      if (!await p.evaluate(() => !!SESS)) await rientra('prima dell\'«Esci» non riuscito');
      letti = []; arriva = await rifiutoTardi(r => r.abort());
      await p.route('**/api/bunker/logout', r => r.abort()); await esciAltrove(); await p.waitForFunction(() => !SESS, null, { timeout: 8000 });
      arriva(); await p.waitForSelector('#btnRiprovaEsci', { state: 'visible', timeout: 8000 }).catch(() => {}); await p.waitForTimeout(500);
      await p.unroute('**/api/bunker/logout'); await p.unroute(FREEZE); await rientra('dopo l\'«Esci» non riuscito');
      if (!letti.some(m => m.includes(nonConf))) difetti.push('SUPER-ADMIN «Esci» non riuscito con «ATTIVA FREEZE» in volo, poi si rientra: nessuno dice che non e\' confermato');
      letti = []; arriva = await rifiutoTardi(no403);
      await p.route('**/api/bunker/cambio_valuta/aggiorna', risponde(200, { aggiornato: true })); await p.click('#btnCvAgg'); await p.waitForTimeout(500);
      await esciAltrove(); await p.waitForTimeout(1500);
      arriva(); await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => difetti.push('SUPER-ADMIN «Esci» da un\'altra scheda con un comando in volo: la pagina non esce'));
      if (!letti.some(m => m.includes(chiuso))) difetti.push('SUPER-ADMIN «Esci» da un\'altra scheda mentre «ATTIVA FREEZE» viene rifiutato: la pagina cambia e non lo dice');
      await p.unroute(FREEZE); await p.unroute('**/api/bunker/cambio_valuta/aggiorna');
      // comando riuscito ma la rilettura dello stato resta appesa: «Esci» non la aspetta
      await nelBunker('prima della rilettura appesa');
      let appese = 0; await p.route(FREEZE, r => { if (r.request().method() === 'POST') return risponde(200, { impostato: true })(r); appese++; });
      await p.click('#btnBlkOn'); await p.waitForTimeout(800); if (!appese) throw new Error('PREMESSA MANCANTE: la rilettura dello stato non e\' partita');
      await p.click('#btnEsci'); await p.waitForURL('**/entra-bunker', { timeout: 6000 }).catch(() => difetti.push('SUPER-ADMIN «Esci» con la rilettura dello stato appesa: la pagina resta ferma'));
      await p.unroute(FREEZE); p.off('dialog', accetta);
      // «Esci» che chiude solo questa sessione, ma va ripetuto (il cookie di pagina non si annulla al primo colpo): alla
      // seconda il server risponde «gia_chiusa», e l'avviso che le altre restano aperte non si perde
      for (const [caso, guasto] of [['risponde 500', risponde(500, {})], ['non arriva', r => r.abort()]]) {
        await nelBunker('prima di «Esci» da ripetere, ' + caso);
        const avvisi = []; const segna = d => { avvisi.push(d.message()); d.accept(); }; p.on('dialog', segna);
        let volte = 0; await p.route('**/api/bunker/logout', r => risponde(200, { ok: true, revocata: true, chiuse: volte++ ? 'gia_chiusa' : 'una' })(r));
        await p.route('**/api/gate/logout', guasto);
        await p.click('#btnEsci'); await p.waitForSelector('#btnRiprovaEsci', { state: 'visible', timeout: 8000 });
        await p.unroute('**/api/gate/logout'); await p.click('#btnRiprovaEsci');
        await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => difetti.push(`SUPER-ADMIN «Esci» ripetuto, il cookie ${caso}: la pagina non esce`));
        if (avvisi.length !== 1) difetti.push(`SUPER-ADMIN «Esci» ripetuto, il cookie ${caso}: ${avvisi.length} avvisi che le altre sessioni restano aperte, ne serve uno`);
        p.off('dialog', segna); await p.unroute('**/api/bunker/logout');
      }
      // «Esci» che chiude solo questa sessione (indirizzo cambiato: Wi-Fi e poi 4G): si dice che le altre restano aperte;
      // con «tutte» nessun avviso
      for (const [chiuse, avvisa] of [['una', true], ['gia_una', true], ['tutte', false]]) {   // «gia_una»: la prima risposta si e' persa (voce 296)
        await nelBunker('prima di «Esci» che chiude ' + chiuse);
        const avvisi = []; const segna = d => { avvisi.push(d.message()); d.accept(); }; p.on('dialog', segna);
        await p.route('**/api/bunker/logout', risponde(200, { ok: true, revocata: true, chiuse }));
        await p.click('#btnEsci'); await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => difetti.push(`SUPER-ADMIN «Esci» che chiude ${chiuse}: la pagina non esce`));
        if ((avvisi.length === 1) !== avvisa || avvisi.length > 1) difetti.push(`SUPER-ADMIN «Esci» che chiude ${chiuse}: avvisi ${JSON.stringify(avvisi)}`);
        p.off('dialog', segna); await p.unroute('**/api/bunker/logout');
      }
      await nelBunker('dopo gli avvisi di «Esci»'); await p.evaluate(() => esci());   // si riparte dalla schermata d'ingresso, come prima
      // «Esci» col server lento: la chiave sparisce subito, le due chiusure partono insieme e sopravvivono alla scheda
      // chiusa, e finche' non finiscono non si rientra (la risposta in ritardo toglierebbe il permesso appena avuto).
      // Nello stesso browser e' rimasto il biglietto di un operatore: anche quello si annulla, qui e sul server
      await apriAdmin(); await rientra('prima del server lento'); await p.fill('#aaPw', 'Operatore@3');   // l'uscita di prima ha chiuso anche la scheda admin
      const operatore = await p.evaluate(async email => {
        const manda = (u, corpo, h) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', ...h }, body: JSON.stringify(corpo) });
        await manda('/api/bunker/admin_accounts', { azione: 'crea', email, password: 'Operatore@9lungo', ruolo: 'supporto' }, hdr());
        const t = (await (await manda('/api/admin/login', { email, password: 'Operatore@9lungo' })).json()).op_token;
        if (t) localStorage.setItem('bookinvip_admin_op', t); return t;
      }, `op${p.viewportSize().width}@visivo.it`);
      const apre = async () => (await p.context().request.get(BASE + '/api/admin/prenotazioni', { headers: { 'X-Admin-Op': operatore } })).status();
      if (!operatore || await apre() !== 200 || await a.inputValue('#adminkey') !== 'ak') throw new Error('PREMESSA MANCANTE: operatore non entrato o scheda admin senza chiave');
      // un'altra scheda del bunker, aperta da questa: «Esci» chiude anche lei (terza revisione)
      const [c] = await Promise.all([p.context().waitForEvent('page'), p.evaluate(() => { window.open('/bunker.html'); })]);
      await c.waitForSelector('#sala', { state: 'visible', timeout: 8000 }).catch(() => { throw new Error('PREMESSA MANCANTE: la seconda scheda del bunker non e\' dentro'); });
      await p.bringToFront();
      await p.evaluate(() => { const vera = window.fetch; window.__uscite = []; window.fetch = (u, o) => { if (String(u).endsWith('/logout')) window.__uscite.push([String(u), !!(o && o.keepalive)]); return vera(u, o); }; });
      const viaUscita = await ferma(p, '**/api/bunker/logout');
      await p.click('#btnEsci');
      await p.waitForSelector('#ak', { state: 'visible', timeout: 2000 }).catch(() => difetti.push('SUPER-ADMIN «Esci» aspetta il server: sala e chiave restano in vista'));
      for (const id of ['ak', 'pw', 'aaPw']) await pulito(id, 'dopo «Esci»');
      if (await salvata()) difetti.push('SUPER-ADMIN dopo «Esci» la chiave admin resta nella memoria del browser');
      const uscite = await p.evaluate(() => window.__uscite);
      if (uscite.length !== 2 || !uscite.every(u => u[1])) difetti.push(`SUPER-ADMIN chiudendo la scheda dopo «Esci» il server puo' non saperlo: ${JSON.stringify(uscite)}`);
      const ak = await p.locator('#ak').boundingBox();
      if (ak) { await p.mouse.click(ak.x + ak.width / 2, ak.y + ak.height / 2); await p.keyboard.type('x'); }
      if (await p.inputValue('#ak')) difetti.push('SUPER-ADMIN si puo\' rientrare mentre «Esci» non ha finito: il permesso nuovo viene tolto');
      await c.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(async () => difetti.push('SUPER-ADMIN dopo «Esci» un\'altra scheda del bunker resta aperta: ' + await c.evaluate(() => [location.pathname, document.getElementById('loginStat').textContent, SESS ? 'dentro' : 'fuori'].join(' | ')).catch(e => String(e).slice(0, 120))));
      viaUscita(); await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => difetti.push('SUPER-ADMIN dopo «Esci» la pagina riservata resta aperta, coi dati caricati solo nascosti'));
      if (await p.evaluate(() => !!localStorage.getItem('bookinvip_admin_op')) || await apre() !== 401) difetti.push('SUPER-ADMIN dopo «Esci» il biglietto dell\'operatore resta valido');
      await a.waitForFunction(() => { const c = document.getElementById('adminkey'); return !c || !c.value; }, null, { timeout: 4000 }).catch(() => difetti.push('SUPER-ADMIN dopo «Esci» la scheda admin aperta tiene la chiave'));
      // «Esci» che non arriva al server (seconda revisione del 20/12): dalla schermata d'ingresso si riprova senza
      // dover rientrare, e si richiude la STESSA sessione rimasta aperta sul server
      await p.fill('#k', 'ak'); await p.fill('#c', 'SuperPw@1');
      await Promise.all([p.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), p.click('#go')]);
      await p.evaluate(() => sessionStorage.clear());   // l'ingresso apre gia' una sessione: torna il modulo, come in `uno`
      await p.goto(BASE + '/bunker.html', { waitUntil: 'networkidle', timeout: 20000 }); await rientra('prima del riprova');
      const sessione = await p.evaluate(() => sessionStorage.getItem('bv_bunker_sess'));
      await p.route('**/api/bunker/logout', r => r.abort()); await p.click('#btnEsci');
      await p.waitForFunction(() => document.getElementById('loginStat').textContent.startsWith('❌'), null, { timeout: 8000 });
      await p.unroute('**/api/bunker/logout');
      const rimandate = []; p.on('request', r => { if (r.url().endsWith('/api/bunker/logout')) rimandate.push(r.headers()['x-bunker-session']); });
      const riprova = p.locator('#loginCard button:visible:not(#btnEntra):not([aria-label="Mostra o nascondi la password"])');   // non gli occhietti
      if (!sessione || !await riprova.count()) difetti.push('SUPER-ADMIN «Esci» non arrivato al server: non c\'e\' modo di riprovare, la sessione resta aperta');
      else { await riprova.first().click(); await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => {}); if (!rimandate.includes(sessione)) difetti.push('SUPER-ADMIN riprovando «Esci» la sessione rimasta aperta non si chiude'); }
      // «Esci» non arrivato al server e poi, invece del «riprova», si rientra (quarta revisione): la sessione rimasta
      // aperta si chiude lo stesso, non resta valida fino alla scadenza
      await nelBunker('ingresso prima dell\'«Esci» fallito');
      const vecchia = await p.evaluate(() => SESS);
      const aperta = async () => (await p.context().request.get(BASE + '/api/bunker/integrita', { headers: { 'X-Admin-Key': 'ak', 'X-Bunker-Session': vecchia } })).status();
      await p.route('**/api/bunker/logout', r => r.abort()); await p.click('#btnEsci');
      await p.waitForFunction(() => document.getElementById('loginStat').textContent.startsWith('❌'), null, { timeout: 8000 });
      await p.unroute('**/api/bunker/logout');
      if (await aperta() !== 200) throw new Error('PREMESSA MANCANTE: la sessione dell\'«Esci» fallito non risulta aperta sul server');
      await p.fill('#ak', 'ak'); await p.fill('#pw', 'SuperPw@1'); await p.click('#btnEntra'); await p.waitForTimeout(2500);
      if (await p.evaluate(() => !!SESS).catch(() => false)) { await p.click('#btnEsci'); await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => {}); }
      if (await aperta() === 200) difetti.push('SUPER-ADMIN «Esci» non riuscito e poi si rientra: la sessione di prima resta aperta sul server');
      // «Esci» dal pannello admin chiude anche il bunker aperto nello stesso browser (terza revisione)
      await nelBunker('ingresso prima dell\'«Esci» admin');
      // ...ma se l'«Esci» admin non riesce il bunker resta dentro: uscendo toglierebbe dalla memoria del browser la
      // chiave che il pannello ha rimesso per riprovare (quarta revisione)
      await apriAdmin();
      await a.evaluate(() => { sessionStorage.setItem('bv_bunker_sess', 'non-valida'); sessionStorage.setItem('bv_bunker_exp', String(Date.now() + 600000)); });
      await a.route('**/api/bunker/logout', risponde(200, { ok: true, revocata: false, chiuse: 'errore' }));
      await a.click('#btnLogout');
      await a.waitForFunction(() => { const m = document.getElementById('msg'); return !!m && m.textContent.startsWith('⚠️'); }, null, { timeout: 4000 }).catch(() => { throw new Error('PREMESSA MANCANTE: l\'«Esci» admin non riuscito non avvisa'); });
      await p.waitForTimeout(1500);
      if (!p.url().endsWith('/bunker.html') || !await p.evaluate(() => !!SESS).catch(() => false)) difetti.push('SUPER-ADMIN «Esci» dal pannello admin non riuscito: il bunker esce lo stesso e puo\' togliere la chiave al «riprova»');
      if (await a.inputValue('#adminkey').catch(() => '') !== 'ak' || !await salvata()) difetti.push('SUPER-ADMIN «Esci» dal pannello admin non riuscito: il pannello resta senza la chiave per riprovare');
      await a.unroute('**/api/bunker/logout'); await a.evaluate(() => sessionStorage.clear());
      await apriAdmin(); await a.click('#btnLogout');
      await p.waitForURL('**/entra-bunker', { timeout: 8000 }).catch(() => difetti.push('SUPER-ADMIN dopo «Esci» dal pannello admin il bunker resta aperto'));
      // «Esci» da una scheda admin SENZA sessione del bunker, mentre un'altra scheda admin ne ha una sua (voce 291): la
      // scheda che la butta la chiude anche sul server; se non ci riesce lo dice, la tiene, e da li' si riprova.
      // Qui nessuna scheda del bunker e' aperta: uscendo chiuderebbe lei tutte le sessioni e la prova non guarderebbe niente
      const b = await p.context().newPage();
      for (const [caso, arriva] of [['arriva', true], ['non arriva', false]]) {
        const nome = `ADMIN «Esci» da un'altra scheda, la chiusura del bunker ${caso}`;
        await apriAdmin(); await b.goto(BASE + '/admin.html', { waitUntil: 'networkidle', timeout: 20000 });
        const mia = await a.evaluate(async () => {
          const d = await (await fetch('/api/bunker/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Key': 'ak' }, body: JSON.stringify({ codice: 'SuperPw@1' }) })).json();
          sessionStorage.setItem('bv_bunker_sess', d.sessione); sessionStorage.setItem('bv_bunker_exp', String(Date.now() + 600000)); return d.sessione; });
        if (!mia || !await viva(mia)) throw new Error('PREMESSA MANCANTE: la scheda admin non ha una sessione del bunker viva');
        if (await b.evaluate(() => sessionStorage.getItem('bv_bunker_sess'))) throw new Error('PREMESSA MANCANTE: anche la scheda che esce ha una sessione del bunker');
        // un caricamento ancora in viaggio quando si esce: la sua risposta tardiva non deve coprire l'avviso
        const elenco = u => u.pathname === '/api/admin/prenotazioni'; let viaElenco;
        if (!arriva) { await a.route('**/api/bunker/logout', r => r.abort());
          viaElenco = await ferma(a, elenco, r => risponde(200, { totale: 500, prenotazioni: [{ alloggio_id: 'x', check_in: '2027-01-01', check_out: '2027-01-02' }] })(r).catch(() => {}));
          await a.evaluate(() => { caricaPrenotazioniAdmin(); }); }
        await a.evaluate(() => { document.getElementById('sr_out').textContent = 'OSPITE IN VISTA'; });   // un dato gia' caricato
        if (!await a.isVisible('text=OSPITE IN VISTA')) throw new Error('PREMESSA MANCANTE: il dato di prova non si vede nemmeno prima di uscire');
        await b.click('#btnLogout'); await b.waitForURL('**/entra-admin', { timeout: 8000 });
        // la scheda si ricarica: se il permesso di pagina non e' ancora tolto resta il pannello, ma vuoto e senza sessione
        if (arriva) await a.waitForFunction(() => { const c = document.getElementById('adminkey'); return (!c || !c.value) && !sessionStorage.getItem('bv_bunker_sess'); }, null, { timeout: 8000 }).catch(() => difetti.push(`${nome}: la scheda tiene la chiave o la sessione`));
        else {
          await a.waitForFunction(() => { const m = document.getElementById('msg'); return !!m && m.textContent.startsWith('⚠️'); }, null, { timeout: 8000 }).catch(() => difetti.push(`${nome}: la sessione resta viva e nessuno lo dice`));
          if (await a.inputValue('#adminkey').catch(() => '')) difetti.push(`${nome}: la chiave resta nel campo`);
          // si e' usciti: restano in vista l'avviso e «Esci», non i dati gia' caricati ne' i campi per lavorare
          if (await a.isVisible('text=OSPITE IN VISTA')) difetti.push(`${nome}: i dati gia' caricati restano in vista dopo «Esci»`);
          for (const campo of ['#adminkey', '#btnCarica', '#bunkerpw']) if (await a.isVisible(campo)) difetti.push(`${nome}: ${campo} resta in vista dopo «Esci»`);
          viaElenco(); await a.waitForTimeout(800); await a.unroute(elenco);
          const avviso = await a.evaluate(() => (document.getElementById('msg') || {}).textContent || '').catch(() => '');
          if (!avviso.startsWith('⚠️')) difetti.push(`${nome}: una risposta in ritardo copre l'avviso con «${avviso}»`);
          if (await a.isVisible('#pr_pager')) difetti.push(`${nome}: una risposta in ritardo rimette in vista i tasti delle pagine`);
          await a.unroute('**/api/bunker/logout'); await a.click('#btnLogout', { timeout: 4000 }).catch(() => {});
          await a.waitForURL('**/entra-admin', { timeout: 8000 }).catch(() => difetti.push(`${nome}: riprovando la scheda non esce`));
        }
        if (await viva(mia)) difetti.push(`${nome}: la sessione buttata resta VIVA sul server`);
      }
    },
  };
  const uno = async (nome, vpNome) => {
    const ruolo = RUOLI.find(r => r.nome === nome), chi = `${nome} / ${vpNome} `;
    const ctx = await browser.newContext({ viewport: VIEWPORTS[vpNome] });
    const p = await ctx.newPage();
    const scopri = async (id, valore) => {
      await p.fill('#' + id, valore);
      const c = await p.locator('#' + id).boundingBox(), o = await p.locator(`#${id} + button`).boundingBox();
      if (o.x < c.x + c.width || Math.abs(o.y + o.height / 2 - c.y - c.height / 2) > c.height / 2) difetti.push(`${chi}#${id}: l'occhietto non e' accanto al campo`);
      await p.click(`#${id} + button`);
      if (await p.getAttribute('#' + id, 'type') !== 'text') throw new Error(`l'occhietto di #${id} non scopre la chiave`);
      // i programmi che ricordano le chiavi infilano un loro segno fra il campo e l'occhietto
      await p.evaluate(i => { const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); s.style.display = 'none'; document.getElementById(i).after(s); }, id);
    };
    const pulito = async (id, quando) => {
      await p.waitForFunction(i => !document.getElementById(i).value, id, { timeout: 3000 }).catch(() => {});
      const s = await p.evaluate(i => { const c = document.getElementById(i); return [c.value.length, c.type, document.querySelector(`#${i} ~ button`).textContent]; }, id);
      if (s[0]) difetti.push(`${chi}#${id}: ${quando} la chiave e' ancora scritta nel campo`);
      if (s[1] !== 'password' || s[2] !== '👁') difetti.push(`${chi}#${id}: ${quando} il campo resta scoperto (${s[1]}, ${s[2]})`);
    };
    try {
      await p.goto(BASE + ruolo.entra, { waitUntil: 'networkidle', timeout: 20000 });
      for (const [sel, val] of Object.entries(ruolo.fill)) await p.fill(sel, val);
      await Promise.all([p.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}), p.click('#go')]);
      await p.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });   // resta il permesso di pagina, torna il modulo
      await p.goto(BASE + ruolo.panel + '.html', { waitUntil: 'networkidle', timeout: 20000 });
      await giri[nome](p, scopri, pulito);
    } catch (e) { difetti.push(`${chi}NON ESEGUITA: ${String(e && e.stack || e).slice(0, 1500)}`); }
    await ctx.close();
  };
  // I giri SUPER-ADMIN uno dopo l'altro (22/12, cura 286-288): «Esci» dal bunker, dallo stesso
  // indirizzo, chiude TUTTE le sessioni del bunker sul server; PC e Mobile insieme sullo stesso server
  // si buttavano fuori a vicenda, cioe' rossi a caso. Gli altri giri restano in parallelo: il giro
  // ADMIN usa una sessione del bunker finta, che il server non sa chiudere.
  const superAdminInFila = async () => { for (const v of Object.keys(VIEWPORTS)) await uno('SUPER-ADMIN', v); };
  await Promise.all([superAdminInFila(), ...Object.keys(giri).filter(n => n !== 'SUPER-ADMIN')
    .flatMap(n => Object.keys(VIEWPORTS).map(v => uno(n, v)))]);
  return difetti;
}

(async () => {
  const browser = await chromium.launch();
  const risultati = [];
  for (const ruolo of RUOLI) for (const [vpNome, vp] of Object.entries(VIEWPORTS)) risultati.push(await provaRuolo(browser, ruolo, vpNome, vp));
  const difettiTg = await provaTelegramSiAggiorna(browser);
  const difettiMsg = await provaMessaggiDeiPulsanti(browser);
  const difettiOcchi = await provaOcchietti(browser);
  const difettiEsci = await provaChiaveDopoEsci(browser);
  await browser.close();

  console.log('====== CLICK-THROUGH 3 PANNELLI (PC + Mobile) ======');
  let totJs = 0, totHttp = 0, loginKo = 0;
  for (const r of risultati) {
    if (!r.login) { loginKo++; console.log(`\n[${r.ruolo} / ${r.vp}] LOGIN FALLITO -> ${r.url}`); }
    else console.log(`\n[${r.ruolo} / ${r.vp}] login ok · bottoni visibili=${r.bottoni} cliccati=${r.cliccati} disabilitati=${r.disabilitati}`);
    if (r.stripeAttesi && r.stripeAttesi.length) console.log(`   (info) Stripe assente in test, 5xx ATTESO: ${[...new Set(r.stripeAttesi)].join(', ')}`);
    if (r.jsErr.length) { totJs += r.jsErr.length; console.log(`   JS errori (${r.jsErr.length}):`); [...new Set(r.jsErr)].slice(0, 8).forEach(e => console.log('      - ' + e)); }
    if (r.httpErr.length) { totHttp += r.httpErr.length; console.log(`   HTTP >=400 NON attesi (${r.httpErr.length}):`); [...new Set(r.httpErr)].slice(0, 12).forEach(e => console.log('      - ' + e)); }
    if (r.login && !r.jsErr.length && !r.httpErr.length) console.log('   OK: nessun errore JS, nessuna risposta HTTP errata (oltre agli Stripe attesi)');
  }
  console.log('\n[TELEGRAM] lo stato si aggiorna da solo dopo il clic:');
  if (difettiTg.length) difettiTg.forEach(d => console.log('   ROSSO: ' + d));
  else console.log('   OK: primo collegamento e telefono nuovo dicono «collegato»');
  console.log('\n[MESSAGGI] i pulsanti dicono cosa e\' successo davvero:');
  if (difettiMsg.length) difettiMsg.forEach(d => console.log('   ROSSO: ' + d));
  else console.log('   OK: «Copia» rifiutata non dice «Copiato!», «Crea» operatore sbagliato dice perche\'');
  console.log('\n[OCCHIETTI] il pulsante che mostra la chiave si vede e funziona:');
  if (difettiOcchi.length) difettiOcchi.forEach(d => console.log('   ROSSO: ' + d));
  else console.log('   OK: in tutti i campi chiave dei 3 pannelli, coperti e scoperti');
  console.log('\n[CHIAVE DOPO «ESCI»] i campi chiave tornano vuoti e coperti, con l\'occhietto accanto:');
  if (difettiEsci.length) difettiEsci.forEach(d => console.log('   ROSSO: ' + d));
  else console.log('   OK: host, admin e super-admin, PC e Mobile');
  console.log(`\n====== TOTALE difetti VERI: loginKO=${loginKo} · erroriJS=${totJs} · httpErrati=${totHttp} · telegram=${difettiTg.length} · messaggi=${difettiMsg.length} · occhietti=${difettiOcchi.length} · dopoEsci=${difettiEsci.length} ======`);
  process.exit(loginKo + totJs + totHttp + difettiTg.length + difettiMsg.length + difettiOcchi.length + difettiEsci.length > 0 ? 1 : 0);
})();
