// Against recycle_ui_fixture.py with ACTIVE_BULK_FIXTURE=1.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8779';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage();let calls=0;
 await page.route('**/api/recycle/active-execute',r=>{calls++;return calls===2?r.abort('failed'):r.continue();});
 await page.goto(base+'/admin/recycle');await page.locator('#rbViewFilter').selectOption('delete');await page.locator('.rb-card').first().waitFor();
 await page.locator('#rbSelectAll').click();await page.locator('#rbSelected').filter({hasText:'30 selected'}).waitFor();
 await page.locator('#rbCopyScope').selectOption('all');await page.locator('#rbBulkMove').click();await page.locator('#rbConfirmGo').click();
 await page.locator('#rbStatus').filter({hasText:'Check the library and Recycle Bin before retrying'}).waitFor();
 assert.equal(calls,2);assert.match(await page.locator('#rbStatus').innerText(),/^1 files completed/);
 const state=await (await page.request.get(base+'/fixture/state')).json();assert.equal(state.active_primary.length,29);
 await page.locator('#rbViewFilter').selectOption('bin');assert.equal(await page.locator('#rbSelected').innerText(),'0 selected');
 await browser.close();console.log('Interrupted bulk move stops, reports partial outcome and clears selection on mode change');
})().catch(e=>{console.error(e);process.exit(1)});
