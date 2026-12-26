// Against recycle_ui_fixture.py with RESOLUTION_FAILED_FIXTURE=1.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8779';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage({viewport:{width:360,height:800}}),errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.goto(base+'/admin/recycle');
 assert.equal(await page.locator('#editCombinedModal').isHidden(),true);
 assert.equal(await page.locator('#rbViewFilter').inputValue(),'bin');
 await page.locator('#rbViewFilter').selectOption('failed');
 await page.locator('[data-edit-failed]').first().waitFor();
 assert.equal(await page.locator('#rbCount').innerText(),'26 items');
 assert.equal(await page.locator('[data-edit-failed]').count(),24);
 assert.equal(await page.locator('#rbBulk').isVisible(),false);
 assert.equal(await page.locator('#rbFailedHelp').isVisible(),true);
 await page.locator('#rbNext').click();
 await page.waitForFunction(()=>document.querySelector('#rbPage').textContent==='Page 2');
 assert.equal(await page.locator('[data-edit-failed]').count(),2);
 await page.locator('#rbSearch').fill('Failed <film> 00');
 await page.waitForFunction(()=>document.querySelector('#rbCount').textContent==='1 item');
 await page.locator('[data-edit-failed]').click();
 await page.locator('#emSaveBtn:not([disabled])').waitFor();
 assert.equal(await page.locator('#emName').inputValue(),'Failed <film> 00');
 assert.equal(await page.locator('#emAddCaption').inputValue(),'Tag & quote "yes"');
 assert.equal(await page.locator('#emFile').count(),1);
 await page.locator('#emName').fill('Edited film');
 await page.locator('#emAddCaption').fill('New caption');
 await page.locator('#emQuality').fill('4K');
 await page.locator('#emSaveBtn').click();
 await page.locator('#editCombinedModal').waitFor({state:'hidden'});
 assert.equal(await page.locator('#rbViewFilter').inputValue(),'failed');
 const r=await page.request.get(base+'/api/recycle/resolution-failed?q=Edited%20film');
 const data=await r.json();
 assert.equal(data.total,1);assert.equal(data.items[0].caption,'New caption');
 const edit=await (await page.request.get(base+'/api/file/editor?collection=master&file_id=failed00')).json();
 assert.equal(edit.quality_override,'4K');
 for(const width of [320,1200,360]){
  await page.setViewportSize({width,height:800});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 }
 assert.deepEqual(errors,[]);
 await browser.close();console.log('Resolution failure filter and shared file editor passed');
})().catch(e=>{console.error(e);process.exit(1)});
