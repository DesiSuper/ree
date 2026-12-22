// Browser integration check for the shared navigation drawer.
// Start tests/group_ui_fixture.py first; set CHROMIUM_PATH and NODE_PATH as needed.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
  const options = {headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']};
  if (process.env.CHROMIUM_PATH) options.executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(options);
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.request().url().startsWith(base + '/') ? route.continue() : route.abort());

  for (const [path, width] of [['/dashboard', 320], ['/playlists', 390], ['/posts', 1200]]) {
    await page.setViewportSize({width, height: 700});
    await page.goto(base + path, {waitUntil: 'domcontentloaded'});
    const menu = page.locator('#sidebar'), button = page.locator('#hamBtn');
    assert.equal(await button.getAttribute('aria-expanded'), 'false');
    assert.equal(await menu.getAttribute('aria-hidden'), 'true');
    assert.equal(await menu.evaluate(el => el.inert), true);
    await button.click();
    assert.equal(await button.getAttribute('aria-expanded'), 'true');
    assert.equal(await menu.getAttribute('aria-hidden'), 'false');
    assert.equal(await menu.evaluate(el => el.inert), false);
    assert.equal(await page.evaluate(() => document.activeElement.className), 'sb-close');
    assert.equal(await page.evaluate(() => document.body.style.overflow), 'hidden');
    assert.equal(await menu.evaluate(el => el.getAnimations().some(a => a.transitionProperty === 'transform')), true, 'drawer animates');
    await page.waitForTimeout(500);
    const rect = await menu.boundingBox();
    assert.ok(Math.abs(rect.x) < 1, 'drawer is fully open');
    assert.ok(rect.width <= width && rect.width <= 320, 'drawer fits viewport');
    assert.equal(await page.locator('.sb-link').count(), 7);
    assert.equal(await page.locator('#sbOverlay').evaluate(el => getComputedStyle(el).pointerEvents), 'all');
    await page.keyboard.press('Shift+Tab');
    assert.equal(await page.evaluate(() => document.activeElement.className), 'sb-logout', 'focus wraps backward');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.className), 'sb-close', 'focus wraps forward');
    await page.keyboard.press('Escape');
    assert.equal(await button.getAttribute('aria-expanded'), 'false');
    assert.equal(await menu.getAttribute('aria-hidden'), 'true');
    assert.equal(await menu.evaluate(el => el.inert), true);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'hamBtn', 'focus returns to toggle');
    assert.equal(await page.evaluate(() => document.body.style.overflow), '');
    await button.click();
    await page.locator('#sbOverlay').click({position: {x: width - 2, y: 2}});
    assert.equal(await button.getAttribute('aria-expanded'), 'false', 'backdrop closes drawer');
    await button.click();
    await page.locator('.sb-close').click();
    assert.equal(await button.getAttribute('aria-expanded'), 'false', 'close control works');
  }

  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.goto(base + '/dashboard', {waitUntil: 'domcontentloaded'});
  await page.locator('#hamBtn').click();
  assert.equal(await page.locator('#sidebar').evaluate(el => getComputedStyle(el).transitionDuration), '0s');
  assert.equal(await page.locator('.sb-link').first().evaluate(el => getComputedStyle(el).opacity), '1');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(errors, []);
  await browser.close();
  console.log('Sidebar drawer: animation, mobile/desktop, focus, overlay, and reduced motion passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
