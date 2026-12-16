/**
 * L'OPERATORE DI SUPPORTO ENTRA DALLA PAGINA, COL BROWSER VERO (16/12/2026).
 *
 * Difetto trovato dal fondatore: nel bunker ha creato un operatore di supporto (fase192) con
 * email e password, ma la pagina d'ingresso dell'admin (/entra-admin) chiedeva SOLO la chiave
 * principale, e il pannello mandava SOLO X-Admin-Key. Le rotte accettavano gia' email e
 * password (test_admin_accounts), ma da nessuna pagina: l'operatore non poteva entrare.
 *
 *   BANCO: la chiave principale apre il bunker e crea l'operatore «supporto» (come il fondatore).
 *   OPERATORE (browser): /entra-admin -> email e password -> «Entra» -> deve arrivare su
 *     /admin.html e l'elenco delle prenotazioni deve caricarsi (200) col suo biglietto
 *     (X-Admin-Op), SENZA la chiave principale in nessuna richiesta e senza «Chiave admin errata».
 *   PASSWORD SBAGLIATA: resta sulla pagina d'ingresso e lo dice.
 *
 * ⛔ SE MANCA LA PREMESSA NON E' VERDE (sbaglio S7): se l'operatore non si crea, esce 2.
 * ⛔ COSA NON PROVA, DICHIARATO: i permessi per ruolo (li provano test_admin_accounts e
 *    test_happy_admin: «supporto» non muove soldi); le altre 7 lingue; la scadenza del biglietto.
 *
 * Uso:
 *     python collaudi/avvia_server_visivo.py 8095
 *     BASE_VISIVO=http://127.0.0.1:8095 node collaudi/admin_operatore_browser.js
 * Uscita 0 = l'operatore entra e lavora. 1 = si e' rotto, e dove. 2 = non eseguito.
 */
const { chromium } = require('playwright');

const BASE = process.env.BASE_VISIVO || 'http://127.0.0.1:8095';
const ADMIN_KEY = 'ak';                                          // avvia_server_visivo.py
const BUNKER_PW = process.env.BUNKER_PASSWORD || 'SuperPw@1';    // avvia_server_visivo.py
const EMAIL = 'supporto.browser@visivo.it';
const PW = 'PasswordSupporto1';

const guasti = [];
const esigi = (cond, msg) => { if (!cond) guasti.push(msg); return !!cond; };

async function api(metodo, percorso, corpo, intestazioni) {
  const r = await fetch(BASE + percorso, {
    method: metodo,
    headers: Object.assign({ 'Content-Type': 'application/json' }, intestazioni || {}),
    body: corpo === undefined ? undefined : JSON.stringify(corpo),
  });
  let d = null; try { d = await r.json(); } catch (e) { d = null; }
  return { status: r.status, corpo: d };
}

(async () => {
  console.log('====== L\'OPERATORE DI SUPPORTO ENTRA DALLA PAGINA ======');
  console.log('server: ' + BASE);
  const b = await api('POST', '/api/bunker/login', { codice: BUNKER_PW }, { 'X-Admin-Key': ADMIN_KEY });
  if (b.status !== 200 || !b.corpo || !b.corpo.sessione) {
    console.log(`\nNON ESEGUITO: il bunker non si apre (${b.status} ${JSON.stringify(b.corpo)})`);
    process.exit(2);
  }
  const c = await api('POST', '/api/bunker/admin_accounts',
    { azione: 'crea', email: EMAIL, password: PW, ruolo: 'supporto' },
    { 'X-Admin-Key': ADMIN_KEY, 'X-Bunker-Session': b.corpo.sessione });
  if (c.status !== 200 && c.status !== 409) {
    console.log(`\nNON ESEGUITO: l'operatore non si crea (${c.status} ${JSON.stringify(c.corpo)})`);
    process.exit(2);
  }
  console.log('[BANCO] operatore «supporto» creato dal bunker');

  const browser = await chromium.launch();
  const sacco = [];
  try {
    // 1) password sbagliata: si resta sulla pagina d'ingresso, con un messaggio
    const ctx0 = await browser.newContext();
    const p0 = await ctx0.newPage();
    await p0.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
    const haCampi = await p0.$('#em') && await p0.$('#pw');
    if (esigi(haCampi, 'la pagina /entra-admin non ha i campi email (#em) e password (#pw)')) {
      await p0.fill('#em', EMAIL);
      await p0.fill('#pw', 'PasswordSbagliata9');
      await p0.click('#go');
      await p0.waitForTimeout(1500);
      esigi(new URL(p0.url()).pathname === '/entra-admin',
        `con la password sbagliata la pagina e' andata a ${p0.url()}`);
      // il riquadro del messaggio, non il corpo: textContent leggerebbe anche gli script
      const m = (await p0.innerText('#m')) || '';
      esigi(/errat/i.test(m), `con la password sbagliata la pagina non dice che e' errata («${m}»)`);
    }
    await ctx0.close();

    // 2) email e password giuste: dentro il pannello, e il pannello lavora col biglietto
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const p = await ctx.newPage();
    p.on('pageerror', e => sacco.push(`pagina: ${String(e).slice(0, 160)}`));
    const richieste = [];
    p.on('request', r => {
      if (r.url().includes('/api/admin/')) richieste.push({ url: r.url(), h: r.headers() });
    });
    const risposte = [];
    p.on('response', r => {
      if (r.url().includes('/api/admin/prenotazioni')) risposte.push(r.status());
    });
    await p.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
    if (haCampi) {
      await p.fill('#em', EMAIL);
      await p.fill('#pw', PW);
      await Promise.all([
        p.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
        p.click('#go'),
      ]);
      await p.waitForTimeout(1500);
      const dove = new URL(p.url()).pathname;
      if (esigi(dove === '/admin.html', `dopo «Entra» l'operatore e' su ${dove}, non su /admin.html`)) {
        esigi(risposte.includes(200),
          `l'elenco delle prenotazioni non si e' caricato (risposte: ${JSON.stringify(risposte)})`);
        const conOp = richieste.filter(r => r.h['x-admin-op']);
        const conChiave = richieste.filter(r => r.h['x-admin-key']);
        esigi(conOp.length > 0, 'nessuna richiesta del pannello porta il biglietto X-Admin-Op');
        esigi(conChiave.length === 0,
          `${conChiave.length} richieste del pannello mandano X-Admin-Key (l'operatore non ha la chiave)`);
        const corpo = (await p.innerText('body')) || '';   // cio' che si VEDE, non gli script
        esigi(!/Chiave admin errata/.test(corpo), 'il pannello dice «Chiave admin errata» all\'operatore');

        // 3) biglietto non piu' valido (scaduto o revocato), pagina ancora aperta col cookie:
        //    il pannello lo butta e riporta all'ingresso, non resta muto su «Chiave admin errata»
        await p.evaluate(() => localStorage.setItem('bookinvip_admin_op', 'op|x@x.it|supporto|1|n|00'));
        await p.goto(BASE + '/admin.html', { waitUntil: 'networkidle', timeout: 20000 }).catch(() => {});
        await p.waitForTimeout(2000);
        const dopo = new URL(p.url()).pathname;
        esigi(dopo === '/entra-admin', `col biglietto scaduto l'operatore resta su ${dopo}, non torna all'ingresso`);
        const resta = await p.evaluate(() => localStorage.getItem('bookinvip_admin_op'));
        esigi(!resta, 'il biglietto scaduto resta salvato nel browser');
      }
    }
    await ctx.close();

    // 4) «Esci» (16/12): il biglietto dell'operatore deve smettere di valere SUL SERVER, non solo
    //    sparire dal browser (prima restava buono fino a 8 ore per chi l'aveva copiato)
    if (haCampi) {
      const ctx4 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
      const p4 = await ctx4.newPage();
      p4.on('pageerror', e => sacco.push(`pagina (Esci): ${String(e).slice(0, 160)}`));
      await p4.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
      await p4.fill('#em', EMAIL);
      await p4.fill('#pw', PW);
      await Promise.all([
        p4.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
        p4.click('#go'),
      ]);
      await p4.waitForTimeout(1500);
      const biglietto = await p4.evaluate(() => localStorage.getItem('bookinvip_admin_op'));
      const prima = biglietto ? (await api('GET', '/api/admin/prenotazioni', undefined, { 'X-Admin-Op': biglietto })).status : 0;
      if (esigi(prima === 200, `premessa dell'«Esci»: il biglietto appena preso non apre il pannello (${prima})`)) {
        await Promise.all([
          p4.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
          p4.click('#btnLogout'),
        ]);
        await p4.waitForTimeout(1500);
        const dopoEsci = (await api('GET', '/api/admin/prenotazioni', undefined, { 'X-Admin-Op': biglietto })).status;
        esigi(dopoEsci === 401, `dopo «Esci» il biglietto dell'operatore apre ancora il pannello (${dopoEsci})`);
      }
      await ctx4.close();

      // 5) «Esci» che il server NON riesce ad annullare (503): il pannello non deve buttare il
      //    biglietto in silenzio, ma tenerlo e dirlo, cosi' l'operatore riprova
      const ctx5 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
      const p5 = await ctx5.newPage();
      await p5.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
      await p5.fill('#em', EMAIL);
      await p5.fill('#pw', PW);
      await Promise.all([
        p5.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
        p5.click('#go'),
      ]);
      await p5.waitForTimeout(1500);
      if (esigi(new URL(p5.url()).pathname === '/admin.html', 'premessa del 503: l\'operatore non e\' entrato')) {
        await p5.route('**/api/gate/logout', r => r.fulfill({ status: 503, contentType: 'application/json',
          body: '{"errore":"biglietto_non_annullato"}' }));
        await p5.click('#btnLogout');
        await p5.waitForTimeout(2000);
        const tenuto = await p5.evaluate(() => localStorage.getItem('bookinvip_admin_op'));
        esigi(!!tenuto, 'col 503 il pannello ha buttato il biglietto ancora valido sul server');
        const avviso = (await p5.innerText('#msg').catch(() => '')) || '';
        esigi(avviso.trim().length > 0, 'col 503 il pannello non dice niente all\'operatore');
      }
      await ctx5.close();
    }
  } finally {
    await browser.close();
  }
  for (const s of sacco) guasti.push(s);
  if (guasti.length) {
    console.log('\nROTTO:');
    guasti.forEach(g => console.log('  - ' + g));
    process.exit(1);
  }
  console.log('\nOK: l\'operatore entra con email e password e il pannello lavora col suo biglietto');
  process.exit(0);
})().catch(e => { console.log('\nERRORE: ' + e); process.exit(1); });
