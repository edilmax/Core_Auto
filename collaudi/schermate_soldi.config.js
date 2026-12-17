// La configurazione delle schermate di riferimento dei soldi (vedi schermate_soldi.spec.js).
// I riferimenti stanno in collaudi/schermate_soldi_riferimento/ SENZA il nome del sistema:
// valgono solo per l'immagine Docker di Playwright che `collaudi/esame_schermate.py` controlla.
const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  testDir: __dirname,
  testMatch: 'schermate_soldi.spec.js',
  snapshotPathTemplate: '{testDir}/schermate_soldi_riferimento/{arg}{ext}',
  workers: 1,
  retries: 0,
  timeout: 60000,
  reporter: [['list'], ['json', { outputFile: process.env.ESITO_JSON || 'schermate_soldi_esito.json' }]],
  use: { viewport: { width: 1280, height: 900 }, locale: 'it-IT', timezoneId: 'Europe/Rome' },
  expect: { toHaveScreenshot: { animations: 'disabled', caret: 'hide' } },
});
