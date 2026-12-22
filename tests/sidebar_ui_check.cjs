// Browser integration check for the shared top-down navigation menu.
// Start tests/group_ui_fixture.py first; set CHROMIUM_PATH and NODE_PATH as needed.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
  const options = {headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage']};
  if (process.env.CHROMIUM_PATH) options.executablePath = process.env.CHROMIUM_PATH;
  const browser = await chromium.launch(options);
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.request().url().startsWith(base + '/') ? route.continue() : route.abort());
    const expected = [
      ['/dashboard', '🏠', 'Home'], ['/posts', '📰', 'Posts'], ['/playlists', '🎬', 'Playlists'],
      ['/actors', '🎭', 'Actors'], ['/stats', '📊', 'Database Stats'],
      ['/admin/recycle', '🗑️', 'Recycle Bin'], ['/profile', '⚙️', 'Profile Settings'],
    ];
    for (const [path, width] of [['/dashboard', 320], ['/playlists', 390], ['/posts', 1200]]) {
      await page.setViewportSize({width, height: 700});
      await page.goto(base + path, {waitUntil: 'domcontentloaded'});
      const menu = page.locator('#sidebar'), button = page.locator('#hamBtn');
      assert.equal(await button.getAttribute('aria-expanded'), 'false');
      assert.equal(await button.getAttribute('aria-label'), 'Open navigation menu');
      assert.equal(await menu.getAttribute('aria-hidden'), 'true');
      assert.equal(await menu.evaluate(el => el.inert), true);
      await button.click();
      assert.equal(await button.getAttribute('aria-expanded'), 'true');
      assert.equal(await button.getAttribute('aria-label'), 'Close navigation menu');
      assert.equal(await menu.getAttribute('aria-hidden'), 'false');
      assert.equal(await menu.evaluate(el => el.inert), false);
      assert.equal(await page.evaluate(() => document.activeElement.getAttribute('href')), '/dashboard');
      assert.equal(await page.evaluate(() => document.body.style.overflow), 'hidden');
      assert.equal(await menu.evaluate(el => el.getAnimations().some(a => a.transitionProperty === 'clip-path')), true, 'menu opens with top-down animation');
      await page.waitForTimeout(700);
      const rect = await menu.boundingBox();
      assert.ok(Math.abs(rect.x) < 1 && Math.abs(rect.y - 68) < 1, 'menu starts below topbar');
      assert.ok(Math.abs(rect.width - width) < 1, 'menu fills viewport width');
      assert.equal(await page.locator('.sb-link').count(), expected.length);
      const logout = page.locator('.sb-logout');
      assert.equal(await logout.getAttribute('href'), '/logout');
      for (const theme of ['dark', 'light']) {
        await page.evaluate(t => document.documentElement.classList.toggle('light', t === 'light'), theme);
        const colors = await logout.evaluate(el => ({background: getComputedStyle(el).backgroundColor, color: getComputedStyle(el).color}));
        assert.deepEqual(colors, {background: 'rgb(229, 9, 20)', color: 'rgb(255, 255, 255)'}, `${theme} sign out colors`);
      }
      await logout.hover();
      await page.waitForTimeout(220);
      assert.equal(await logout.evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(178, 7, 16)', 'sign out hover color');
      await page.mouse.move(1, 1);
      await page.evaluate(() => document.documentElement.classList.remove('light'));
      for (const [href, icon, label] of expected) {
        const item = page.locator(`.sb-link[href="${href}"]`);
        const emoji = item.locator('.sb-icon');
        assert.equal(await emoji.textContent(), icon);
        assert.equal(await emoji.getAttribute('aria-hidden'), 'true');
        assert.equal(await emoji.isVisible(), true, `${label} emoji is visible`);
        const emojiBox = await emoji.boundingBox(), labelBox = await item.locator('.sb-label').boundingBox();
        assert.ok(emojiBox.x + emojiBox.width <= labelBox.x, 'emoji precedes its label');
        assert.equal(await item.locator('.sb-label').textContent(), label);
      }
      await page.keyboard.press('Shift+Tab');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'hamBtn', 'backward from first link goes to toggle');
      await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(() => document.activeElement.getAttribute('href')), '/dashboard', 'forward from toggle goes to first link');
      await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(() => document.activeElement.getAttribute('href')), '/posts', 'forward through links');
      await page.locator('.sb-logout').focus();
      await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(() => document.activeElement.id), 'hamBtn', 'focus wraps forward');
      await page.keyboard.press('Shift+Tab');
      assert.equal(await page.evaluate(() => document.activeElement.className), 'sb-logout', 'focus wraps backward');
      await page.keyboard.press('Escape');
      assert.equal(await button.getAttribute('aria-expanded'), 'false');
      assert.equal(await menu.getAttribute('aria-hidden'), 'true');
      assert.equal(await menu.evaluate(el => el.inert), true);
      assert.equal(await page.evaluate(() => document.activeElement.id), 'hamBtn', 'focus returns to toggle');
      assert.equal(await page.evaluate(() => document.body.style.overflow), '');
      await button.click();
      await button.click();
      assert.equal(await button.getAttribute('aria-expanded'), 'false', 'toggle closes menu');
    }
    await page.setViewportSize({width: 320, height: 360});
    await page.goto(base + '/dashboard', {waitUntil: 'domcontentloaded'});
    await page.locator('#hamBtn').click();
    await page.waitForTimeout(700);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.equal(await page.locator('.sb-nav').evaluate(el => el.scrollHeight > el.clientHeight), true, 'short viewport scrolls navigation');
    const logoutBox = await page.locator('.sb-logout').boundingBox();
    assert.ok(logoutBox.y + logoutBox.height <= 360, 'sign out remains visible');
    await page.locator('.sb-link[href="/posts"]').click();
    await page.waitForURL(base + '/posts');
    await page.emulateMedia({reducedMotion: 'reduce'});
    await page.goto(base + '/dashboard', {waitUntil: 'domcontentloaded'});
    await page.locator('#hamBtn').click();
    assert.equal(await page.locator('#sidebar').evaluate(el => getComputedStyle(el).transitionDuration), '0s');
    assert.equal(await page.locator('.sb-link').first().evaluate(el => getComputedStyle(el).opacity), '1');
    assert.deepEqual(errors, []);
    console.log('Top-down menu: animation, emoji, keyboard, mobile/desktop and reduced motion passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
