/**
 * PJUD Jurisprudencia Portal — Network Recon Script
 * Intercepts all XHR/fetch requests made by the Angular app
 * Run: node recon.js
 */

const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({
    headless: true,
  });

  const context = await browser.newContext({
    userAgent:
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
    locale: 'es-CL',
    timezoneId: 'America/Santiago',
  });

  const captured = [];

  context.on('request', (req) => {
    const url = req.url();
    const method = req.method();
    // Only capture XHR/fetch (API calls), not static assets
    if (
      req.resourceType() === 'xhr' ||
      req.resourceType() === 'fetch'
    ) {
      const entry = { method, url, body: null };
      if (['POST', 'PUT', 'PATCH'].includes(method)) {
        try { entry.body = req.postData(); } catch (_) {}
      }
      captured.push(entry);
    }
  });

  context.on('response', async (res) => {
    const url = res.url();
    if (res.request().resourceType() !== 'xhr' && res.request().resourceType() !== 'fetch') return;
    const entry = captured.find((e) => e.url === url && !e.status);
    if (entry) {
      entry.status = res.status();
      try {
        entry.responseSnippet = (await res.text()).slice(0, 500);
      } catch (_) {}
    }
  });

  const page = await context.newPage();

  console.log('\n=== Phase 1: Loading search page ===');
  await page.goto('https://juris.pjud.cl/busqueda?Corte_Suprema=', {
    waitUntil: 'networkidle',
    timeout: 30000,
  });

  console.log('Page loaded. Waiting 3s for Angular to boot...');
  await page.waitForTimeout(3000);

  // Try clicking the search button without entering any query (empty search)
  console.log('\n=== Phase 2: Performing empty search to capture API call ===');
  try {
    const searchBtn = await page.$('button[type="submit"], button:has-text("Buscar"), input[type="submit"]');
    if (searchBtn) {
      console.log('Found search button, clicking...');
      await searchBtn.click();
      await page.waitForTimeout(3000);
    } else {
      console.log('No submit button found — trying Enter key on search field');
      await page.keyboard.press('Enter');
      await page.waitForTimeout(3000);
    }
  } catch (e) {
    console.log('Search attempt error:', e.message);
  }

  // Try typing a search term
  console.log('\n=== Phase 3: Searching for "contrato" ===');
  try {
    const input = await page.$('input[type="text"], input[type="search"], input:not([type])');
    if (input) {
      await input.fill('contrato');
      await page.keyboard.press('Enter');
      await page.waitForTimeout(4000);
    }
  } catch (e) {
    console.log('Search input error:', e.message);
  }

  // Dump results
  console.log('\n========== CAPTURED API CALLS ==========\n');
  if (captured.length === 0) {
    console.log('No XHR/fetch requests captured.');
  } else {
    captured.forEach((req, i) => {
      console.log(`[${i + 1}] ${req.method} ${req.url}`);
      if (req.body) console.log('    BODY:', req.body.slice(0, 300));
      if (req.status) console.log('    STATUS:', req.status);
      if (req.responseSnippet) console.log('    RESPONSE:', req.responseSnippet);
      console.log('');
    });
  }

  // Also dump page URL and title to confirm we're on the right page
  console.log('\nFinal URL:', page.url());
  console.log('Page title:', await page.title());

  // Save to file
  const fs = require('fs');
  fs.writeFileSync(
    'recon-results.json',
    JSON.stringify(captured, null, 2),
    'utf8'
  );
  console.log('\nResults saved to recon-results.json');

  await browser.close();
})();
