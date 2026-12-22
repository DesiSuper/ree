// Browser integration check against tests/recycle_ui_fixture.py.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8779';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage(),errors=[];
 page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.goto(base+'/admin/recycle');await page.locator('.rb-card').first().waitFor();
 async function conflict(name){
  const card=page.locator('.rb-card').filter({hasText:name});
  await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
  await page.locator('#rbConflict').waitFor({state:'visible'});
 }
 for(const width of [360,1200])for(const light of [false,true]){
  await page.setViewportSize({width,height:800});await page.evaluate(light=>document.documentElement.classList.toggle('light',light),light);
  await conflict('Old replace');
  assert.equal(await page.locator('#rbConflictCollection').innerText(),'PRIMARY');
  assert.equal(await page.locator('#rbConflictName').innerText(),'New <replace>');
  assert.equal(await page.locator('#rbConflictName').locator('replace').count(),0);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'rbConflictReplace');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.keyboard.press('Escape');await page.locator('#rbConflict').waitFor({state:'hidden'});
  const state=await (await page.request.get(base+'/fixture/state')).json();
  assert.equal(state.primary_replace.name,'New <replace>');assert.ok(state.bin_ids.includes('replace'));
 }
 await conflict('Old replace');await page.locator('#rbConflictReplace').click();
 await page.locator('#rbConflict').waitFor({state:'hidden'});await page.locator('#rbStatus').filter({hasText:'replaced'}).waitFor();
 let state=await (await page.request.get(base+'/fixture/state')).json();
 assert.equal(state.primary_replace.name,'Old replace');assert.equal(state.master_replace.name,'Old replace');
 assert.equal(state.cloud_replace.name,'Other collection');assert.ok(!state.bin_ids.includes('replace'));
 await conflict('Old purge');await page.locator('#rbConflictPurge').click();
 await page.locator('#rbConflict').waitFor({state:'hidden'});await page.locator('#rbStatus').filter({hasText:'active file was not deleted'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();
 assert.equal(state.primary_purge.name,'New <purge>');assert.ok(!state.bin_ids.includes('purge'));
 let card=page.locator('.rb-card').filter({hasText:'Old restore'});await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
 await page.locator('#rbStatus').filter({hasText:'restored successfully'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.equal(state.primary_restore.name,'Old restore');assert.deepEqual(state.bin_ids,[]);
 assert.deepEqual(errors,[]);await browser.close();console.log('Recycle Bin conflict, replace, purge, cancel and restore passed');
})().catch(e=>{console.error(e);process.exit(1)});
