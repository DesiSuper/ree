// Browser integration check against tests/recycle_ui_fixture.py.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8779';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage(),errors=[],purgePayloads=[];
 page.on('request',r=>{if(r.url().endsWith('/api/recycle/purge'))purgePayloads.push(r.postDataJSON());});
 page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>{errors.push('Unexpected native dialog');d.dismiss();});
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.goto(base+'/admin/recycle');await page.locator('#rbViewFilter').selectOption('bin');await page.locator('.rb-card').first().waitFor();
 async function conflict(name){
  const card=page.locator('.rb-card').filter({hasText:name});
  await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
  await page.locator('#rbConflict').waitFor({state:'visible'});
 }
 for(const width of [360,1200])for(const light of [false,true]){
  await page.setViewportSize({width,height:800});await page.evaluate(light=>document.documentElement.classList.toggle('light',light),light);
  let discard=page.locator('.rb-card').filter({hasText:'Old discard'});
  await discard.locator('.rb-thumb-trigger').click();await discard.locator('[data-action=purge]').click();
  const confirm=page.locator('#rbConfirm');await confirm.waitFor({state:'visible'});
  assert.equal(await confirm.locator('.delete-dialog-card').evaluate(e=>{const p=document.createElement('div');p.style.background='var(--bg2)';document.body.appendChild(p);const same=getComputedStyle(e).backgroundColor===getComputedStyle(p).backgroundColor;p.remove();return same;}),true);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'rbConfirmCancel');
  await page.keyboard.press('Escape');await confirm.waitFor({state:'hidden'});
  assert.ok((await (await page.request.get(base+'/fixture/state')).json()).bin_ids.includes('discard'));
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
 await page.locator('#rbConfirmGo').click();
 await page.locator('#rbConflict').waitFor({state:'hidden'});await page.locator('#rbStatus').filter({hasText:'replaced'}).waitFor();
 let state=await (await page.request.get(base+'/fixture/state')).json();
 assert.equal(state.primary_replace.name,'Old replace');assert.equal(state.master_replace.name,'Old replace');
 assert.equal(state.cloud_replace.name,'Other collection');assert.ok(!state.bin_ids.includes('replace'));
 await conflict('Old purge');await page.locator('#rbConflictPurge').click();
 await page.locator('#rbConfirmGo').click();
 await page.locator('#rbConflict').waitFor({state:'hidden'});await page.locator('#rbStatus').filter({hasText:'active file was not deleted'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();
 assert.equal(state.primary_purge.name,'New <purge>');assert.ok(!state.bin_ids.includes('purge'));
 let card=page.locator('.rb-card').filter({hasText:'Old discard'});
 await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=purge]').click();
 await page.locator('#rbConfirm').waitFor({state:'visible'});assert.match(await page.locator('#rbConfirmMessage').innerText(),/Active files are not deleted/);
 await page.locator('#rbConfirmCancel').click();assert.ok((await (await page.request.get(base+'/fixture/state')).json()).bin_ids.includes('discard'));
 await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=purge]').click();await page.locator('#rbConfirmGo').click();
 await page.locator('#rbStatus').filter({hasText:'permanently deleted'}).waitFor();
 card=page.locator('.rb-card').filter({hasText:'Old partial'});await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
 await page.locator('#rbStatus.error').filter({hasText:'Could not complete restore'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.equal(state.primary_partial.name,'Old partial');assert.ok(state.bin_ids.includes('partial'));
 await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
 await page.locator('#rbStatus').filter({hasText:'restored successfully'}).waitFor();
 assert.equal(await page.locator('#rbConflict').isVisible(),false);
 state=await (await page.request.get(base+'/fixture/state')).json();assert.ok(!state.bin_ids.includes('partial'));
 card=page.locator('.rb-card').filter({hasText:'Old restore'});await card.locator('.rb-thumb-trigger').click();await card.locator('[data-action=restore]').click();
 await page.locator('#rbStatus').filter({hasText:'restored successfully'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.equal(state.primary_restore.name,'Old restore');assert.deepEqual(state.bin_ids,[]);
 assert.equal(purgePayloads.length,2);assert.ok(purgePayloads.every(payload=>payload.bulk===undefined));
 assert.deepEqual(errors,[]);await browser.close();console.log('Recycle Bin conflict, replace, purge, cancel and restore passed');
})().catch(e=>{console.error(e);process.exit(1)});
