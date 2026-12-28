/**
 * LE PAGINE DEI SOLDI CONTRO LA LORO SCHERMATA DI RIFERIMENTO (casella del blocco 1, 17/12/2026).
 *
 * Tre zone, quelle dove una persona legge i soldi:
 *   · OSPITE  il riquadro del preventivo nel checkout (`#mQuote`);
 *   · HOST    «I tuoi incassi» (`#cardPayout`), dopo una prenotazione pagata;
 *   · ADMIN   la scheda contabile «Audit» di quella prenotazione (`#au_card`).
 * Per ognuna DUE giudici (Playwright Test, Microsoft):
 *   1. il TESTO della zona letto come lo legge un lettore di schermo (`ariaSnapshot`: ruoli, nomi
 *      dei pulsanti, testi con cifre e valute) contro il suo file di riferimento: non dipende dai
 *      caratteri del sistema, quindi una cifra, una valuta o un pulsante cambiati si vedono sempre;
 *   2. la FOTO della zona (`toHaveScreenshot`) contro la foto di riferimento, pixel per pixel.
 *
 * ⛔ CIO' CHE CAMBIA DA SOLO non e' un difetto e si NORMALIZZA prima dei due giudici (lo stesso
 *    testo fisso per tutti e due): il riferimento della prenotazione, le date, le ore, il conto
 *    alla rovescia (fermato) e il nome dell'errore di rete verso Stripe. Una data sbagliata quindi QUI non si vede: la guardano altre prove.
 * ⛔ FALSIFICA (solo per l'autoprova di `collaudi/esame_schermate.py`): `cifra`, `valuta` o
 *    `pulsante` cambiano la pagina DOPO la normalizzazione, come la cambierebbe un errore nel
 *    codice; la prova DEVE diventare rossa su tutti e due i giudici. `fuori` cambia l'altezza di
 *    cio' che sta INTORNO alla zona, e la prova deve restare VERDE: la zona non e' cambiata.
 *
 * Gira SOLO nell'immagine ufficiale mcr.microsoft.com/playwright della versione di package.json
 * (le foto cambiano da un sistema all'altro: la documentazione di Playwright chiede lo stesso
 * ambiente in cui sono nate). Il banco e' quello del PIN (STRIPE_FINTO=1, porta 8095).
 */
const { test, expect } = require('@playwright/test');
const crypto = require('crypto');

const BASE = process.env.BASE_VISIVO || 'http://127.0.0.1:8095';
const WHSEC = process.env.STRIPE_WEBHOOK_SECRET || 'whsec_v';
const ALLOGGIO = 'attico-roma-visivo';
const FALSIFICA = process.env.FALSIFICA || '';
const SEGNAPOSTO_RIF = 'RIFERIMENTO';

function fraOggiPiu(giorni) {
  const d = new Date();
  d.setDate(d.getDate() + giorni);
  return d.toISOString().slice(0, 10);
}

async function api(metodo, percorso, corpo, intestazioni) {
  const r = await fetch(BASE + percorso, {
    method: metodo,
    headers: Object.assign({ 'Content-Type': 'application/json' }, intestazioni || {}),
    body: corpo === undefined ? undefined : (typeof corpo === 'string' ? corpo : JSON.stringify(corpo)),
  });
  let d = null; try { d = await r.json(); } catch (e) { d = null; }
  return { status: r.status, corpo: d };
}

/** Prenota e paga col webhook firmato, come admin_rimborsa_browser.js. */
async function prenotaEPaga(ci, co, email) {
  const q = await api('POST', '/api/concierge/quote', { alloggio_id: ALLOGGIO, check_in: ci, check_out: co, party: 2 });
  expect(q.status, 'preventivo ' + JSON.stringify(q.corpo)).toBe(200);
  const b = await api('POST', '/api/concierge/book', { quote_token: q.corpo.quote_token, email, lang: 'it' });
  expect(b.status, 'prenotazione ' + JSON.stringify(b.corpo)).toBe(201);
  const riferimento = b.corpo.riferimento;
  const h = crypto.createHash('sha256').update(riferimento).digest('hex');
  const payload = JSON.stringify({ id: 'evt_sch_' + h.slice(0, 8), type: 'checkout.session.completed',
    data: { object: { id: 'cs_test_' + h.slice(0, 16), payment_intent: 'pi_test_' + h.slice(16, 32),
                      metadata: { riferimento, client_reference_id: riferimento } } } });
  const ts = Math.floor(Date.now() / 1000);
  const mac = crypto.createHmac('sha256', WHSEC).update(`${ts}.${payload}`).digest('hex');
  const w = await api('POST', '/api/payments/webhook', payload, { 'Stripe-Signature': `t=${ts},v1=${mac}` });
  expect(w.status, 'webhook ' + JSON.stringify(w.corpo)).toBe(200);
  return riferimento;
}

/** Dentro la zona: ferma il conto alla rovescia, poi riscrive cio' che cambia da solo con
 *  testi fissi; infine, se chiesto, applica la FALSIFICA dell'autoprova. */
async function normalizza(zona, riferimento) {
  await zona.evaluate((el, a) => {
    if (window.__cdTimer) clearInterval(window.__cdTimer);
    const sostituisci = s => {
      let t = s;
      if (a.rif) t = t.split(a.rif).join(a.segnaposto);
      t = t.replace(/\d{4}-\d{2}-\d{2}/g, 'AAAA-MM-GG')
           .replace(/\b\d{1,2}\/\d{1,2}\/\d{2,4}\b/g, 'GG/MM/AAAA')
           .replace(/\b\d{1,2}:\d{2}(:\d{2})?\b/g, 'hh:mm')
           // il motivo per cui Stripe non si verifica (fase181: il nome dell'errore, con la chiave
           // finta del banco): dipende dalla rete del PC o di GitHub, non dal prodotto
           .replace(/(Stripe non verificabile ora )\([^)]*\)/g, '$1(ERRORE_DI_RETE)');
      return t;
    };
    const giro = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = giro.nextNode(); n; n = giro.nextNode()) n.nodeValue = sostituisci(n.nodeValue);
    if (a.falsifica === 'cifra') {
      const giro2 = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let n = giro2.nextNode(); n; n = giro2.nextNode()) {
        if (/\d[.,]\d{2}/.test(n.nodeValue)) { n.nodeValue = n.nodeValue.replace(/(\d)([.,]\d{2})/, (m, c, r) => String((+c + 1) % 10) + r); break; }
      }
    } else if (a.falsifica === 'valuta') {
      const giro2 = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let n = giro2.nextNode(); n; n = giro2.nextNode()) {
        if (/€|EUR/.test(n.nodeValue)) { n.nodeValue = n.nodeValue.replace(/€/, '$').replace(/EUR/, 'USD'); break; }
      }
    } else if (a.falsifica === 'pulsante') {
      const b = el.querySelector('button');
      if (b) b.textContent = b.textContent + ' X';
    }
  }, { rif: riferimento || '', segnaposto: SEGNAPOSTO_RIF, falsifica: FALSIFICA });
}

/** A quale frazione di punto, in verticale, e' nata la foto di riferimento di ogni zona. */
const FRAZIONE = { 'ospite-preventivo': 5 / 16, 'host-incassi': 5 / 16, 'admin-scheda-contabile': 13 / 16 };

/** La foto di una zona cambia (testo uguale, centinaia di punti diversi) secondo la frazione di
 *  punto a cui la zona comincia, e quella la decide l'altezza di cio' che le sta SOPRA, che si
 *  riempie coi suoi tempi (in una finestra centrata, come quella dell'ospite, anche di cio' che
 *  sta SOTTO). Qui cio' che sta sopra esce dal disegno, anche se compare dopo, le finestre non si
 *  centrano, e la zona comincia sempre alla frazione della sua foto. Dentro la zona non cambia
 *  niente. */
async function isola(zona, frazione) {
  await zona.evaluate((el, frazione) => {
    el.setAttribute('data-in-foto', '');
    for (let n = el.parentElement; n !== document.body; n = n.parentElement) {
      n.setAttribute('data-in-foto', '');
      if (getComputedStyle(n).alignItems === 'center') n.style.alignItems = 'flex-start';
    }
    const stile = document.createElement('style');
    stile.textContent = ':has(~ [data-in-foto]){display:none!important}';
    document.head.append(stile);
    const y = el.getBoundingClientRect().top + window.scrollY;
    el.style.position = 'relative';
    el.style.top = ((frazione - (y - Math.floor(y)) + 1) % 1) + 'px';
  }, frazione);
}

/** I due giudici sulla stessa zona. */
async function giudica(page, zona, nome) {
  await page.mouse.move(-1, -1);
  const testo = await zona.ariaSnapshot();
  expect(testo.length, `la zona ${nome} e' vuota: non c'e' niente da confrontare`).toBeGreaterThan(20);
  expect.soft(testo, `TESTO di ${nome}`).toMatchSnapshot(nome + '-testo.txt');
  await isola(zona, FRAZIONE[nome]);
  if (FALSIFICA === 'fuori') {
    // cio' che sta intorno cambia altezza di una frazione di punto, DOPO l'isolamento: accanto
    // alla zona (sopra e sotto) e in cima alla pagina
    await zona.evaluate(el => {
      let cima = el;
      while (cima.parentElement !== document.body) cima = cima.parentElement;
      const riga = altezza => {
        const d = document.createElement('div');
        d.style.height = altezza;
        return d;
      };
      el.before(riga('0.3px'));
      cima.before(riga('0.4px'));
      el.after(riga('0.5px'));
    });
  }
  await expect.soft(zona, `FOTO di ${nome}`).toHaveScreenshot(nome + '.png');
}

// UNA prenotazione per giro, anche se una pagina cade: Playwright, dopo un rosso, riparte con un
// lavoratore nuovo e rifarebbe `beforeAll` -- una seconda prenotazione raddoppierebbe gli incassi
// dell'host. Il riferimento si ricorda in un file del contenitore (nuovo a ogni giro).
const FILE_RIF = require('path').join(require('os').tmpdir(), 'schermate_soldi_riferimento.txt');
let RIF = '';

test.beforeAll(async () => {
  const fs = require('fs');
  if (fs.existsSync(FILE_RIF)) { RIF = fs.readFileSync(FILE_RIF, 'utf8'); return; }
  RIF = await prenotaEPaga(fraOggiPiu(40), fraOggiPiu(42), 'ospite.schermate@visivo.it');
  fs.writeFileSync(FILE_RIF, RIF);
});

test('ospite: il preventivo del checkout', async ({ page }) => {
  await page.goto(BASE + '/?lang=it', { waitUntil: 'domcontentloaded' });
  await page.fill('#citta', 'Roma');
  await page.fill('#checkin', fraOggiPiu(50));
  await page.fill('#checkout', fraOggiPiu(53));
  await page.click('#btnCerca');
  await page.click('#risultati button[data-slug]');
  const zona = page.locator('#mQuote');
  await expect(page.locator('#btnPrenota')).toBeVisible();
  await expect(zona).toContainText(/\d[.,]\d{2}/);
  await normalizza(zona, '');
  await giudica(page, zona, 'ospite-preventivo');
});

test('host: i suoi incassi', async ({ page }) => {
  // il login dal CONTESTO del browser (come test_visivo_ruoli.js): il cookie resta alla pagina
  const r = await page.request.post(BASE + '/api/host/login', { data: { email: 'host@visivo.it', password: 'password1' } });
  expect(r.status(), 'login host').toBe(200);
  await page.addInitScript(t => localStorage.setItem('bookinvip_host_token', t), (await r.json()).token);
  await page.goto(BASE + '/host.html?lang=it', { waitUntil: 'networkidle' });
  const zona = page.locator('#cardPayout');
  await expect(page.locator('#payout_lista')).toContainText(/\d[.,]\d{2}/);
  await normalizza(zona, RIF);
  await giudica(page, zona, 'host-incassi');
});

test('admin: la scheda contabile della prenotazione', async ({ page }) => {
  // l'ingresso vero dell'admin, come admin_rimborsa_browser.js
  await page.goto(BASE + '/entra-admin', { waitUntil: 'networkidle' });
  await page.fill('#k', 'ak');
  await Promise.all([page.waitForURL(/admin\.html/), page.click('#go')]);
  await page.waitForLoadState('networkidle');
  if (!(await page.inputValue('#adminkey'))) await page.fill('#adminkey', 'ak');
  await page.fill('#sr_q', RIF);
  await page.click('#btnAudit');
  const zona = page.locator('#au_card');
  await expect(zona).toContainText(/\d[.,]\d{2}/);
  await normalizza(zona, RIF);
  await giudica(page, zona, 'admin-scheda-contabile');
});
