// Real browser theme and layout smoke test against tests/group_ui_fixture.py.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
(async()=>{
 const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765';
 const options={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)options.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(options),page=await browser.newPage(),errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.addInitScript(()=>{
  window.Telegram={WebApp:{expand(){},ready(){},initData:'fixture',colorScheme:'dark',onEvent(name,fn){window._tgTheme=fn},MainButton:{hide(){},show(){},setText(){}}}};
 });
 for(const path of ['/dashboard','/playlists','/actors','/posts','/fixture/watch']){
  for(const width of [320,390,1024,1440]){
   await page.setViewportSize({width,height:850});
   await page.goto(base+path,{waitUntil:'domcontentloaded'});
   await page.evaluate(()=>{localStorage.setItem('theme','dark');document.documentElement.classList.remove('light')});
   await page.waitForTimeout(250);
   assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(20, 20, 20)',path+' dark background');
   assert.equal(await page.evaluate(()=>getComputedStyle(document.body).color),'rgb(245, 245, 241)',path+' dark text');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,path+' overflow '+width);
   await page.locator('.theme-btn').first().click();await page.waitForTimeout(250);
   assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(243, 243, 243)',path+' light background');
   assert.equal(await page.evaluate(()=>getComputedStyle(document.body).color),'rgb(23, 23, 23)',path+' light text');
   if(path!=='/fixture/watch')assert.equal(await page.locator('#sidebar').evaluate(el=>getComputedStyle(el).boxShadow),'none','closed sidebar should not cast a shadow');
  }
 }
 const thumbRequests=[];page.on('request',req=>{if(req.url().includes('/api/thumb?'))thumbRequests.push(req);});
 await page.setViewportSize({width:390,height:850});
 await page.evaluate(()=>localStorage.setItem('ff_view_mode','poster'));
 await page.goto(base+'/miniapp',{waitUntil:'domcontentloaded'});
 await page.locator('#results .fc .fp.on').first().waitFor();
 assert.ok(thumbRequests.some(req=>req.headers()['x-telegram-init-data']==='fixture'),'mini app poster retains authenticated loading');
 assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(20, 20, 20)');
 assert.equal(await page.evaluate(()=>getComputedStyle(document.body).color),'rgb(245, 245, 241)');
 await page.evaluate(()=>{Telegram.WebApp.colorScheme='light';window._tgTheme()});
 assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),'rgb(243, 243, 243)');
 assert.equal(await page.evaluate(()=>getComputedStyle(document.body).color),'rgb(23, 23, 23)');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 assert.deepEqual(errors,[]);await browser.close();console.log('Streaming theme: dark/light, Mini App and responsive pages passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
