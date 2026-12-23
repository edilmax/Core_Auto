/**
 * «🗑️ CANCELLA E VERIFICA» DAL PANNELLO ADMIN, COL BROWSER VERO (23/12/2026).
 *
 * La catena 13 di `esame_catene_admin.py` prova la ROTTA: un host con un ospite in arrivo non si
 * cancella (409 'obblighi_pendenti', coi numeri). Ma leggendo `cancellaHost` in `deploy/admin.html`
 * si e' visto che la pagina, su quel 409, scriveva «Residui rimasti:» e «Rimossi →» VUOTI: l'admin
 * capiva «cancellato a meta'», mentre non era stato toccato niente e il motivo era un ospite pagato.
 *
 *   BANCO (STRIPE_FINTO=1): una prenotazione pagata col webhook firmato sull'host del banco, e un
 *     secondo host appena iscritto, senza annunci ne' prenotazioni.
 *   ADMIN (browser): chiave -> Bunker -> riquadro «Cancella attivita'», in tre modi:
 *       1. host con l'ospite in arrivo -> la pagina dice che e' BLOCCATO e perche' (quante
 *          prenotazioni, quanti soldi dovuti), non parla di residui, e l'host e' ancora intero;
 *       2. host pulito, conferma NEGATA -> nessuna richiesta parte;
 *       3. host pulito, conferma DATA -> la pagina dice «cancellato» E cosa resta per legge (la
 *          prova del contratto firmato), il server non lo trova piu'.
 *
 * ⛔ SE MANCA LA PREMESSA NON E' VERDE (sbaglio S7): esce 2, «NON ESEGUITO».
 * ⛔ COSA NON PROVA, DICHIARATO: il rapporto di una cancellazione riuscita A META' (residui veri:
 *    servirebbe un archivio rotto apposta); le altre 7 lingue a schermo (che la frase ci sia in
 *    tutte lo controlla la prova delle lingue della suite).
 *
 * Uso:
 *     STRIPE_SECRET_KEY=sk_test_visivo STRIPE_FINTO=1 python collaudi/avvia_server_visivo.py 8095
 *     BASE_VISIVO=http://127.0.0.1:8095 node collaudi/admin_cancella_browser.js
 * Uscita 0 = la pagina dice il vero nei tre modi. 1 = si e' rotto, e dove. 2 = non eseguito.
 */
const { chromium } = require('playwright');
const crypto = require('crypto');

const BASE = process.env.BASE_VISIVO || 'http://127.0.0.1:8095';
const WHSEC = process.env.STRIPE_WEBHOOK_SECRET || 'whsec_v';   // il segreto del banco (avvia)
const ADMIN_KEY = 'ak';                                          // avvia_server_visivo.py
const BUNKER_PW = process.env.BUNKER_PASSWORD || 'SuperPw@1';    // avvia_server_visivo.py
const ALLOGGIO = 'attico-roma-visivo';
const OCCUPATO = 'host@visivo.it';                               // avvia_server_visivo.py
const PULITO = `cancellami.${Date.now()}@visivo.it`;

const guasti = [];
const esigi = (cond, msg) => { if (!cond) guasti.push(msg); return !!cond; };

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

function nonEseguito(perche) {
  console.log('\nNON ESEGUITO: ' + perche);
  process.exit(2);
}

/** Prenota e paga col webhook firmato, come admin_storna_browser.js. */
async function prenotaEPaga(ci, co, email) {
  const q = await api('POST', '/api/concierge/quote',
    { alloggio_id: ALLOGGIO, check_in: ci, check_out: co, party: 2 });
  if (q.status !== 200 || !q.corpo || !q.corpo.quote_token) return null;
  const b = await api('POST', '/api/concierge/book',
    { quote_token: q.corpo.quote_token, email, lang: 'it' });
  if (b.status !== 201 || !b.corpo || !b.corpo.riferimento) return null;
  const riferimento = b.corpo.riferimento;
  const h = crypto.createHash('sha256').update(riferimento).digest('hex');
  const payload = JSON.stringify({ id: 'evt_canc_' + h.slice(0, 8), type: 'checkout.session.completed',
    data: { object: { id: 'cs_test_' + h.slice(0, 16), payment_intent: 'pi_test_' + h.slice(16, 32),
                      metadata: { riferimento, client_reference_id: riferimento } } } });
  const ts = Math.floor(Date.now() / 1000);
  const mac = crypto.createHmac('sha256', WHSEC).update(`${ts}.${payload}`).digest('hex');
  const w = await api('POST', '/api/payments/webhook', payload, { 'Stripe-Signature': `t=${ts},v1=${mac}` });
  return w.status === 200 ? riferimento : null;
}

/** L'host come lo trova l'admin (la barra «Cerca» del pannello). */
async function hostDi(email) {
  const r = await api('GET', '/api/admin/search?q=' + encodeURIComponent(email), undefined,
    { 'X-Admin-Key': ADMIN_KEY });
  if (r.status !== 200 || !r.corpo) nonEseguito(`la ricerca dell'admin risponde ${r.status}`);
  return (r.corpo.host || []).filter(h => h.email === email);
}

(async () => {
  console.log('====== «CANCELLA ATTIVITA\'» DAL PANNELLO ADMIN (STRIPE_FINTO) ======');
  console.log('server: ' + BASE);
  const rif = await prenotaEPaga(fraOggiPiu(60), fraOggiPiu(62), 'ospite.cancella@visivo.it');
  if (!rif) nonEseguito('la prenotazione pagata non e\' stata preparata');
  //  la versione e l'impronta del contratto le da' il server, come alla pagina dell'host
  const doc = await api('GET', '/api/legale/contratto-host');
  const reg = await api('POST', '/api/host/registrazione', {
    email: PULITO, password: 'password1', accetta_termini: true, accetta_clausole: true,
    accetta_privacy: true, doc_sha256: doc.corpo && doc.corpo.doc_sha256,
    versione: doc.corpo && doc.corpo.versione });
  const [occupato] = await hostDi(OCCUPATO);
  const [pulito] = await hostDi(PULITO);
  if (!occupato || !pulito) {
    nonEseguito(`mancano i due host (occupato=${!!occupato} pulito=${!!pulito} iscrizione=${reg.status} `
      + `${JSON.stringify(reg.corpo).slice(0, 160)} documento=${doc.status} ${JSON.stringify(doc.corpo).slice(0, 120)})`);
  }
  console.log(`[BANCO] ${rif} pagata su ${occupato.host_id}; host pulito ${pulito.host_id}`);

  const sacco = [];
  const browser = await chromium.launch();
  const p = await (await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: 'it-IT' })).newPage();
  p.on('pageerror', e => sacco.push(`pagina: ${String(e).slice(0, 160)}`));
  let conferma = true;
  p.on('dialog', d => (conferma ? d.accept() : d.dismiss()));

  // L'ingresso vero dell'admin, poi il Bunker dal suo riquadro (come admin_storna_browser.js).
  await p.goto(BASE + '/entra-admin', { waitUntil: 'networkidle', timeout: 20000 });
  await p.fill('#k', ADMIN_KEY);
  await Promise.all([
    p.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
    p.click('#go'),
  ]);
  if (!(await p.inputValue('#adminkey').catch(() => ''))) await p.fill('#adminkey', ADMIN_KEY);
  await p.fill('#bunkerpw', BUNKER_PW);
  await Promise.all([
    p.waitForNavigation({ waitUntil: 'networkidle', timeout: 20000 }).catch(() => {}),
    p.click('#btnBunker'),
  ]);
  if (!(await p.evaluate(() => !!sessionStorage.getItem('bv_bunker_sess')))) {
    await browser.close();
    nonEseguito('il Bunker non si e\' sbloccato dal pannello admin (nessuna sessione)');
  }
  await p.goto(BASE + '/admin.html', { waitUntil: 'networkidle', timeout: 20000 });
  if (!(await p.inputValue('#adminkey').catch(() => ''))) await p.fill('#adminkey', ADMIN_KEY);

  const richieste = [];
  let ultima = null;
  p.on('request', r => { if (r.url().includes('/api/admin/cancella_attivita')) richieste.push(r.method()); });
  const frasi = await p.evaluate(() => ({ residui: T('res_rim'), ok: T('canc_ok'), corso: T('canc_corso') }));
  const messaggio = () => p.evaluate(() => (document.getElementById('msgCancella').textContent || '').trim());
  // Preme e aspetta la RISPOSTA del server e poi la frase che la pagina ci scrive sopra.
  const premi = async (hid, giro) => {
    try {
      await p.fill('#del_host', hid);
      const [risposta] = await Promise.all([
        p.waitForResponse(r => r.url().includes('/api/admin/cancella_attivita'), { timeout: 20000 }),
        p.click('#btnCancellaHost', { timeout: 10000 }),
      ]);
      ultima = { status: risposta.status(), corpo: await risposta.json().catch(() => null) };
      await p.waitForFunction(c => {
        const t = (document.getElementById('msgCancella').textContent || '').trim();
        return t && t !== c;
      }, frasi.corso, { timeout: 10000 }).catch(() => {});
    } catch (e) {
      esigi(false, `${giro}: il gesto non si e' potuto compiere (${String(e).split('\n')[0].slice(0, 160)})`);
    }
    return messaggio();
  };

  // 1. L'HOST CON L'OSPITE IN ARRIVO: bloccato, e la pagina dice PERCHE'.
  const t1 = await premi(occupato.host_id, '1. host occupato');
  const ob = (ultima && ultima.corpo && ultima.corpo.obblighi) || {};
  if (!ultima || ultima.status !== 409 || !ob.prenotazioni_attive || !(ob.payout_dovuto || {}).EUR) {
    await browser.close();
    nonEseguito(`il server non ha risposto 'obblighi_pendenti' coi numeri: ${JSON.stringify(ultima).slice(0, 240)}`);
  }
  console.log(`[ADMIN] 1. host con l'ospite in arrivo -> ${JSON.stringify(t1)}`);
  console.log(`[SERVER]   obblighi=${JSON.stringify(ob)}`);
  const soldi = await p.evaluate(c => BV.money(c, 'EUR'), ob.payout_dovuto.EUR);
  esigi(!t1.includes(frasi.residui),
    `1. non e' stato cancellato niente, ma la pagina parla di residui: ${JSON.stringify(t1)}`);
  esigi(/prenotazion/i.test(t1) && t1.includes(String(ob.prenotazioni_attive)),
    `1. la pagina non dice che ci sono ${ob.prenotazioni_attive} prenotazione/i attive: ${JSON.stringify(t1)}`);
  esigi(t1.includes(soldi), `1. la pagina non dice i ${soldi} ancora dovuti all'host: ${JSON.stringify(t1)}`);
  esigi((await hostDi(OCCUPATO)).length === 1, '1. l\'host con l\'ospite in arrivo e\' sparito dal server');

  // 2. HOST PULITO, CONFERMA NEGATA: non parte niente.
  richieste.length = 0;
  conferma = false;
  await p.fill('#del_host', pulito.host_id);
  await p.click('#btnCancellaHost', { timeout: 10000 }).catch(e => esigi(false, `2. ${String(e).split('\n')[0]}`));
  await p.waitForTimeout(500);   // un «non succede niente» non ha un evento da aspettare
  console.log(`[ADMIN] 2. conferma negata -> richieste partite: ${richieste.length}`);
  esigi(richieste.length === 0, '2. con la conferma negata la cancellazione e\' partita lo stesso');
  esigi((await hostDi(PULITO)).length === 1, '2. con la conferma negata l\'host e\' sparito');

  // 3. HOST PULITO, CONFERMA DATA: cancellato davvero.
  conferma = true;
  const t3 = await premi(pulito.host_id, '3. host pulito');
  console.log(`[ADMIN] 3. host pulito, conferma data -> ${JSON.stringify(t3)}`);
  esigi(ultima && ultima.status === 200 && ultima.corpo && ultima.corpo.ok === true,
    `3. il server non ha cancellato l'host pulito: ${JSON.stringify(ultima).slice(0, 240)}`);
  esigi(t3.includes(frasi.ok), `3. la pagina non dice «cancellato»: ${JSON.stringify(t3)}`);
  //  «Cancellato OVUNQUE» non e' vero finche' una legge fa conservare qualcosa: il server lo dice
  //  (`trattenuti_per_legge`), e la pagina lo deve ripetere a chi ha chiesto la cancellazione.
  const tenuti = Object.values((ultima && ultima.corpo && ultima.corpo.trattenuti_per_legge) || {})
    .flatMap(t => Object.keys(t));
  if (!tenuti.length) {
    await browser.close();
    nonEseguito('il server non dichiara niente di conservato per legge: il punto 3 non si puo\' provare');
  }
  esigi(/per legge/i.test(t3) && tenuti.every(t => t3.includes(t)),
    `3. per legge restano ${JSON.stringify(tenuti)}, ma la pagina non lo dice: ${JSON.stringify(t3)}`);
  esigi((await hostDi(PULITO)).length === 0, '3. dopo la cancellazione l\'host si trova ancora');

  sacco.forEach(e => guasti.push(e));
  if (guasti.length) {
    await p.screenshot({ path: 'cancella_guasto.png', fullPage: true }).catch(() => {});
    console.log('foto dello schermo al momento del guasto: cancella_guasto.png');
  }
  await browser.close();
  console.log('\n====== ESITO ======');
  if (!guasti.length) {
    console.log('CANCELLA ATTIVITA\': la pagina dice perche\' e\' bloccata, rispetta il ripensamento e cancella davvero.');
    process.exit(0);
  }
  console.log(`PERCORSO INTERROTTO — ${guasti.length} guasto/i:`);
  guasti.forEach(g => console.log('  - ' + g));
  process.exit(1);
})().catch(e => { console.error('CRASH del percorso:', e); process.exit(2); });
