const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
(async () => {
  const options = {headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
  if (process.env.CHROMIUM_PATH) options.executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(options);
  const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8766';
  const context = await browser.newContext({viewport:{width:320,height:700}});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  // The fixture simulates an old signed button: it redirects automatically.
  await page.goto(base + '/fixture');
  assert.ok(page.url().includes('/watch/123?'));
  assert.equal(await page.title(), 'Watch fixture');
  assert.equal(await page.locator('p').textContent(), 'Player fixture');
  assert.equal(await page.locator('#open-browser, #copy-link').count(), 0);
  assert.deepEqual(errors, []);
  const direct = await page.request.get(page.url());
  assert.equal(direct.status(), 200);
  const expired = await page.request.get(base + '/open-watch/123?e=1&s=bad');
  assert.equal(expired.status(), 403);
  await context.close();
  await browser.close();
  console.log('PM player: old signed links redirect directly to player, expired links rejected');
})().catch(err => {console.error(err); process.exit(1);});
