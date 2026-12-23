// Run against tests/group_ui_fixture.py with Playwright and Chromium.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765';
 const opts={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opts.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opts),page=await browser.newPage(),errors=[];
 page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>{errors.push('unexpected native dialog');d.dismiss();});
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 for(const width of [360,1200])for(const light of [false,true]){
  await page.setViewportSize({width,height:800});await page.goto(base+'/dashboard');
  await page.evaluate(light=>document.documentElement.classList.toggle('light',light),light);
  await page.evaluate(()=>deleteScopeModal('f1','primary',['primary']));
  const modal=page.locator('#deleteScopeModal');await modal.waitFor();
  assert.equal(await modal.locator('.delete-dialog-card').evaluate(e=>{const probe=document.createElement('div');probe.style.background='var(--bg2)';document.body.appendChild(probe);const expected=getComputedStyle(probe).backgroundColor;probe.remove();return getComputedStyle(e).backgroundColor===expected;}),true);
  assert.equal(await modal.locator('input[value=primary]').isChecked(),true);
  await modal.locator('input[value=permanent]').check();
  assert.equal(await modal.locator('#dsSource').inputValue(),'primary');
  await modal.locator('#dsGo').click();
  assert.match(await modal.locator('#dsWarning').innerText(),/Other collections and existing Recycle Bin entries stay safe/);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'dsCancel');
  assert.ok((await (await page.request.get(base+'/api/file_copies?file_id=f1')).json()).copies.includes('primary'));
  await modal.locator('#dsCancel').click();await modal.locator('#dsCancel').click();
  assert.equal(await modal.count(),0);
 }
 await page.evaluate(()=>deleteScopeModal('f1','primary',['primary']));
 await page.locator('input[value=permanent]').check();await page.locator('#dsGo').click();await page.locator('#dsGo').click();
 await page.locator('#deleteScopeModal').waitFor({state:'detached'});
 assert.ok(!(await (await page.request.get(base+'/api/file_copies?file_id=f1')).json()).copies.includes('primary'));
 assert.deepEqual(errors,[]);await browser.close();console.log('Theme-aware delete dialog and confirmed direct delete passed');
})().catch(e=>{console.error(e);process.exit(1)});
