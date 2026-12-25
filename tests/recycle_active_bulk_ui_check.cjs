// Against recycle_ui_fixture.py with ACTIVE_BULK_FIXTURE=1.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8779';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage({viewport:{width:360,height:800}}),errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.goto(base+'/admin/recycle');await page.locator('#rbViewFilter').selectOption('delete');await page.locator('.rb-card').first().waitFor();
 for(const width of [320,1200,360])for(const light of [false,true]){
  await page.setViewportSize({width,height:800});await page.evaluate(light=>document.documentElement.classList.toggle('light',light),light);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 }
 assert.equal(await page.locator('#rbViewFilter').inputValue(),'delete');
 assert.equal(await page.locator('.rb-card').count(),24);
 await page.locator('#rbSelectAll').click();await page.locator('#rbSelected').filter({hasText:'30 selected'}).waitFor();
 await page.locator('#rbNext').click();await page.waitForFunction(()=>document.querySelector('#rbPage').textContent==='Page 2');
 assert.equal(await page.locator('[data-select-id]:checked').count(),6);
 await page.locator('.rb-card').filter({hasText:'Active test 00'}).locator('[data-select-id]').uncheck();
 await page.locator('#rbSelected').filter({hasText:'29 selected'}).waitFor();
 await page.locator('#rbBulkMove').click();await page.locator('#rbStatus').filter({hasText:'Choose whether'}).waitFor();
 await page.locator('#rbCopyScope').selectOption('all');await page.locator('#rbBulkMove').click();
 await page.locator('#rbConfirm').waitFor({state:'visible'});assert.match(await page.locator('#rbConfirmMessage').innerText(),/29 selected files/);
 await page.locator('#rbConfirmCancel').click();
 let state=await (await page.request.get(base+'/fixture/state')).json();assert.equal(state.active_primary.length,30);assert.equal(state.bin_ids.length,0);
 await page.locator('#rbBulkMove').click();await page.locator('#rbConfirmGo').click();
 await page.locator('#rbStatus').filter({hasText:'29 files completed'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.deepEqual(state.active_primary,['active00']);assert.deepEqual(state.active_cloud,['active00']);assert.equal(state.bin_ids.length,29);
 await page.locator('#rbViewFilter').selectOption('bin');await page.locator('.rb-card').first().waitFor();
 assert.equal(await page.locator('#rbSelected').innerText(),'0 selected');assert.equal(await page.locator('.rb-card').count(),24);
 await page.locator('#rbSearch').fill('Active test 29');await page.waitForTimeout(600);
 assert.equal(await page.locator('.rb-card').count(),1);
 await page.locator('[data-select-id]').check();await page.locator('#rbBulkRestore').click();await page.locator('#rbConfirmGo').click();
 await page.locator('#rbStatus').filter({hasText:'1 completed'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.ok(state.active_primary.includes('active29'));assert.ok(!state.bin_ids.includes('active29'));
 await page.locator('#rbViewFilter').selectOption('delete');await page.locator('#rbSearch').fill('Active test 00');await page.waitForTimeout(600);
 await page.locator('[data-select-id]').check();await page.locator('#rbCopyScope').selectOption('master');await page.locator('#rbBulkMove').click();
 await page.locator('#rbConfirmGo').click();await page.locator('#rbStatus').filter({hasText:'1 files completed'}).waitFor();
 state=await (await page.request.get(base+'/fixture/state')).json();assert.ok(!state.active_master.includes('active00'));assert.ok(state.active_primary.includes('active00'));assert.ok(state.active_cloud.includes('active00'));assert.ok(state.bin_ids.includes('active00'));
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);assert.deepEqual(errors,[]);
 await browser.close();console.log('Active and Recycle Bin filters, multi-page selection, move scopes and restore passed');
})().catch(e=>{console.error(e);process.exit(1)});
