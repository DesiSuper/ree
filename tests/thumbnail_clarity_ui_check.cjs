// Run against tests/group_ui_fixture.py with Playwright and Chromium available.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765';
 const opt={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)opt.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(opt),page=await browser.newPage(),errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.addInitScript(()=>{localStorage.setItem('ff_view_mode','poster');window.Telegram={WebApp:{expand(){},ready(){},initData:'fixture',colorScheme:'dark',onEvent(){},MainButton:{hide(){},show(){},setText(){}}}};});
 const clear=async locator=>{
  const value=await locator.evaluate(el=>{const s=getComputedStyle(el);return {background:s.backgroundColor,image:s.backgroundImage,filter:s.backdropFilter};});
  assert.equal(value.background,'rgba(0, 0, 0, 0)');assert.equal(value.image,'none');assert.equal(value.filter,'none');
 };
 for(const width of [390,1200]) for(const theme of ['dark','light']){
  await page.setViewportSize({width,height:850});
  for(const path of ['/actors','/posts']){
   await page.goto(base+path);await page.locator('.act-card .poster-wrap').first().waitFor();
   await page.evaluate(theme=>document.documentElement.classList.toggle('light',theme==='light'),theme);
   const card=page.locator('.act-card').first();
   const title=card.locator('.poster-wrap .catalog-poster-title');
   await title.locator('.act-name').waitFor({state:'visible'});
   await clear(title);
   const nameStyle=await title.locator('.act-name').evaluate(el=>{const s=getComputedStyle(el);return {color:s.color,stroke:s.webkitTextStrokeWidth,strokeColor:s.webkitTextStrokeColor};});
   assert.equal(nameStyle.color,'rgb(255, 255, 255)');
   if(path==='/actors'){
    assert.equal(nameStyle.stroke,'1px');assert.equal(nameStyle.strokeColor,'rgb(0, 0, 0)');
    await card.locator('.act-poster').evaluate(img=>{img.src='data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="200" height="300"%3E%3Crect width="200" height="300" fill="white"/%3E%3C/svg%3E';});
    await card.locator('.act-poster').evaluate(img=>img.decode());
    assert.equal(await title.locator('.act-name').isVisible(),true);
   }else assert.equal(nameStyle.stroke,'0px');
   assert.equal(await card.locator('.card-body').isVisible(),false);
   const bounds=await card.evaluate(el=>{const p=el.querySelector('.poster-wrap').getBoundingClientRect(),t=el.querySelector('.catalog-poster-title').getBoundingClientRect();return t.top>=p.top-1&&t.bottom<=p.bottom+1;});
   assert.equal(bounds,true,'title must remain inside the thumbnail');
   assert.equal(await card.locator('.poster-wrap').evaluate(el=>getComputedStyle(el.querySelector('div')).backdropFilter),'none');
   // Text mode still displays the name without the poster, and toggles back.
   const menu=path==='/actors'?'#dir_mode_lbl':'#post_view_lbl';
   const items=path==='/actors'?'#dir_mode_menu .cdd-item':'#post_view_menu .cdd-item';
   await page.locator(menu).click();await page.locator(items).filter({hasText:'Text'}).click();
   if(path==='/actors')await page.locator('.act-text-card .act-name').first().waitFor({state:'visible'});
   else await page.locator('.grid-text-mode .card-body .act-name').first().waitFor({state:'visible'});
   await page.locator(menu).click();await page.locator(items).filter({hasText:'Poster'}).click();
   await page.locator('.act-card .catalog-poster-title .act-name').first().waitFor({state:'visible'});
  }
  await page.goto(base+'/dashboard');await page.locator('.grp-card .grp-bottom').first().waitFor();
  await page.evaluate(theme=>document.documentElement.classList.toggle('light',theme==='light'),theme);
  await clear(page.locator('.grp-bottom').first());
  const group=page.locator('.grp-card').first();await group.locator('.group-poster-trigger').click();
  await group.locator('.poster-admin').first().waitFor({state:'visible'});await clear(group.locator('.poster-admin').first());
  const button=group.locator('.poster-admin .btn-edit').first();
  assert.equal(await button.evaluate(el=>getComputedStyle(el).backdropFilter),'none');
  assert.notEqual(await button.evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
  await page.goto(base+'/fixture/actor-cards');await page.locator('.file-poster-trigger').first().click();
  await clear(page.locator('.file-card .poster-admin').first());
  await page.locator('.file-card .playlist-thumb-add').first().click();
  await page.locator('#playlistPicker').waitFor({state:'visible'});
 }
 await page.goto(base+'/miniapp');await page.locator('#results .fc .pb').first().waitFor();
 for(const cls of ['sc','dc','rc']){
  const badge=page.locator('#results .pb .'+cls).first();await badge.waitFor();
  assert.equal(await badge.evaluate(el=>getComputedStyle(el).backdropFilter),'none');
 }
 const actions=page.locator('.mini-playlist-actions').first();await clear(actions);
 await page.locator('.mini-playlist-trigger').first().click();await actions.waitFor({state:'visible'});
 assert.equal(await actions.locator('button').first().evaluate(el=>getComputedStyle(el).backdropFilter),'none');
 assert.deepEqual(errors,[]);await browser.close();console.log('Clear thumbnail overlays, readable labels and working controls passed');
})().catch(e=>{console.error(e);process.exit(1)});
