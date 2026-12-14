const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
(async () => {
  const options = {headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
  if (process.env.CHROMIUM_PATH) options.executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(options);
  const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8766';
  const context = await browser.newContext({viewport:{width:320,height:700}});
  await context.addInitScript(() => {
    window.__opened = [];
    window.__ready = 0;
    window.Telegram = {WebApp:{initData:'test-data',ready:()=>window.__ready++,openLink:url=>window.__opened.push(url)}};
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('https://telegram.org/**', route => route.abort());
  await page.goto(base + '/fixture');
  assert.equal(await page.title(), 'Open video in browser');
  assert.equal(await page.locator('video').count(), 0);
  assert.equal(await page.evaluate(() => window.__ready), 1);
  assert.equal(await page.evaluate(() => window.__opened.length), 0, 'must not open before an explicit tap');
  const link = await page.locator('#open-browser').getAttribute('href');
  assert.ok(link.startsWith('/watch/123?e=') && link.includes('&s='));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.locator('#open-browser').click();
  assert.deepEqual(await page.evaluate(() => window.__opened), [new URL(link, base).href]);
  assert.ok(page.url().includes('/open-watch/123?'), 'handoff should not navigate the Telegram webview');
  assert.match(await page.locator('#status').textContent(), /Opening your browser/);
  assert.deepEqual(errors, []);
  await context.close();

  // A Telegram client without working openLink stays on the handoff, with instructions.
  const unavailable = await browser.newContext({viewport:{width:320,height:700}});
  await unavailable.addInitScript(() => {
    window.Telegram = {WebApp:{initData:'test-data',openLink:()=>{throw new Error('unsupported');}}};
  });
  const broken = await unavailable.newPage();
  await broken.route('https://telegram.org/**', route => route.abort());
  await broken.goto(base + '/fixture');
  await broken.locator('#open-browser').click();
  assert.ok(broken.url().includes('/open-watch/123?'));
  assert.match(await broken.locator('#status').textContent(), /Copy the link/);
  await unavailable.close();

  // A normal browser, or a client without Telegram's API, keeps a working link.
  const fallback = await browser.newContext({viewport:{width:320,height:700}});
  const plain = await fallback.newPage();
  await plain.route('https://telegram.org/**', route => route.abort());
  await plain.goto(base + '/fixture');
  await plain.locator('#open-browser').click();
  assert.equal(await plain.title(), 'Watch fixture');
  assert.equal(await plain.locator('p').textContent(), 'Player fixture');
  const expired = await plain.request.get(base + '/open-watch/123?e=1&s=bad');
  assert.equal(expired.status(), 403);
  await fallback.close();
  await browser.close();
  console.log('PM browser handoff: Telegram openLink user gesture, fallback, signed URL and 320px layout OK');
})().catch(err => {console.error(err); process.exit(1);});
