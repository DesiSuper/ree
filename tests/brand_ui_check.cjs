const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const checkWord=async(locator,parent)=>{
 const style=await locator.evaluate(el=>{const s=getComputedStyle(el);return {weight:Number(s.fontWeight),size:parseFloat(s.fontSize),spacing:s.letterSpacing,transform:s.textTransform,shadow:s.textShadow};});
 const parentSize=await parent.evaluate(el=>parseFloat(getComputedStyle(el).fontSize));
 assert.equal(await locator.innerText(),'RdxTv');
 assert.equal(style.weight,900);assert.ok(Math.abs(style.size-parentSize*1.22)<.05);assert.equal(style.transform,'none');assert.equal(style.spacing,'normal');assert.equal(style.shadow,'none');
};
(async()=>{
 const options={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)options.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(options),page=await browser.newPage(),base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765',errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.addInitScript(()=>{window.Telegram={WebApp:{expand(){},ready(){},initData:'fixture'}};window.Plyr=class {on(){}};});
 await page.goto(base+'/dashboard');await page.locator('.grp-card').first().waitFor();
 const logo=page.locator('.topbar .logo');
 assert.equal(await logo.getAttribute('aria-label'),'RdxTv home');
 assert.equal(await logo.locator('.brand-word').innerText(),'RdxTv');
 assert.equal(await logo.locator('.brand-word').evaluate(el=>getComputedStyle(el).textTransform),'none');
 assert.equal(await logo.locator('.brand-mark').innerText(),'R');
 assert.equal(await logo.locator('.brand-mark svg').count(),0);
 assert.notEqual(await logo.locator('.brand-mark').evaluate(el=>getComputedStyle(el).backgroundImage),'none');
 assert.notEqual(await logo.locator('.brand-mark').evaluate(el=>getComputedStyle(el).boxShadow),'none');
 const mark=await logo.locator('.brand-mark').innerHTML();
 for(const width of [320,768,1200]){
   await page.setViewportSize({width,height:800});
   await checkWord(logo.locator('.brand-word'),logo);
   assert.equal(await logo.locator('.brand-mark').evaluate(el=>getComputedStyle(el).fontSize),'20px');
   const box=await logo.boundingBox(),theme=await page.locator('.topbar .theme-btn').boundingBox();
   const word=await logo.locator('.brand-word').boundingBox();
   assert.ok(box.x>=0&&word.x+word.width<theme.x,`header overlap at ${width}`);
   assert.ok(theme.x+theme.width<=width,`header overflow at ${width}`);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 }
 await page.setViewportSize({width:320,height:800});
 await page.locator('#hamBtn').click();
 const entries=[['/dashboard','🏠','Home'],['/posts','📝','Posts'],['/actors','🎭','Actors'],['/stats','📊','Database Stats'],['/profile','⚙️','Profile Settings']];
 for(const [href,icon,name] of entries){
   const link=page.locator(`.sb-link[href="${href}"]`);
   assert.equal(await link.locator('.sb-icon').textContent(),icon);
   assert.equal(await link.getAttribute('href'),href);
   assert.equal(await link.locator('.sb-icon').getAttribute('aria-hidden'),'true');
   assert.equal(await link.locator('span').last().textContent(),name);
 }
 assert.ok((await page.locator('.sb-link[href="/dashboard"]').getAttribute('class')).includes('active'));
 assert.ok((await page.locator('.sb-logout').innerText()).includes('🚪'));
 assert.equal(await page.locator('.sb-logo .brand-word').innerText(),'RdxTv');
 await checkWord(page.locator('.sb-logo .brand-word'),page.locator('.sb-logo'));
 assert.equal(await page.locator('.sb-logo .brand-mark').evaluate(el=>getComputedStyle(el).fontSize),'20px');
 await page.locator('#sbOverlay').click({position:{x:300,y:400}});
 const dark=await logo.locator('.brand-word').evaluate(el=>getComputedStyle(el).color);
 await page.locator('.theme-btn').click();
 const light=await logo.locator('.brand-word').evaluate(el=>getComputedStyle(el).color);assert.equal(dark,light);
 assert.equal(await logo.locator('.brand-mark').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(229, 9, 20)');
 await page.screenshot({path:'/tmp/rdxtv-brand.png'});
 await page.goto(base+'/posts');assert.equal(await page.locator('.topbar .brand-word').innerText(),'RdxTv');
 await page.locator('#hamBtn').click();assert.ok((await page.locator('.sb-link[href="/posts"]').getAttribute('class')).includes('active'));
 await page.goto(base+'/fixture/user-dashboard');await page.locator('#hamBtn').click();assert.equal(await page.locator('.sb-link[href="/stats"]').count(),0);
 await page.goto(base+'/miniapp');assert.equal(await page.title(),'RdxTv');assert.equal(await page.locator('.tb .logo').getAttribute('aria-label'),'RdxTv');assert.equal(await page.locator('.tb .brand-word').innerText(),'RdxTv');
 assert.equal(await page.locator('.tb .brand-mark').innerHTML(),mark);
 await checkWord(page.locator('.tb .brand-word'),page.locator('.tb .logo'));
 assert.equal(await page.locator('.tb .brand-mark').evaluate(el=>getComputedStyle(el).fontSize),'18px');
 assert.equal(await page.locator('.tb .brand-mark').evaluate(el=>getComputedStyle(el).lineHeight),'23.4px');
 await page.goto(base+'/fixture/guest');
 await checkWord(page.locator('.guest-brand .brand-word'),page.locator('.guest-brand'));
 assert.equal(await page.locator('.guest-brand .brand-mark').evaluate(el=>getComputedStyle(el).fontSize),'26px');
 const guestWord=await page.locator('.guest-brand .brand-word').boundingBox(),guestTheme=await page.locator('.topbar .theme-btn').boundingBox();
 assert.ok(guestWord.x+guestWord.width<guestTheme.x,'guest header overlaps at 320px');
 await page.goto(base+'/fixture/landing');assert.ok((await page.title()).startsWith('RdxTv'));assert.equal(await page.locator('.navbar .brand-word').innerText(),'RdxTv');
 assert.equal(await page.locator('.navbar .brand-word').evaluate(el=>getComputedStyle(el).textTransform),'none');
 assert.equal(await page.locator('.navbar .brand-mark').innerHTML(),mark);
 for(const [width,wordSize,badgeSize] of [[320,'20px','20px'],[1200,'28px','26px']]){
   await page.setViewportSize({width,height:800});
   assert.equal(await page.locator('.landing-brand').evaluate(el=>getComputedStyle(el).fontSize),wordSize);
   await checkWord(page.locator('.landing-brand .brand-word'),page.locator('.landing-brand'));
   assert.equal(await page.locator('.landing-brand .brand-mark').evaluate(el=>getComputedStyle(el).fontSize),badgeSize);
   const word=await page.locator('.landing-brand .brand-word').boundingBox(),actions=await page.locator('.header-actions').boundingBox();
   assert.ok(word.x+word.width<=actions.x,`landing header overlap at ${width}`);
   assert.ok(actions.x+actions.width<=width,`landing header overflow at ${width}`);
 }
 await page.goto(base+'/fixture/watch');
 for(const [width,size,markSize] of [[320,'20px','22px'],[1200,'24px','26px']]){
   await page.setViewportSize({width,height:800});
   await page.waitForFunction(expected=>getComputedStyle(document.querySelector('.watch-brand')).fontSize===expected,size);
   await checkWord(page.locator('.watch-brand .brand-word'),page.locator('.watch-brand'));
   assert.equal(await page.locator('.watch-brand .brand-mark').evaluate(el=>getComputedStyle(el).fontSize),markSize);
   const word=await page.locator('.watch-brand .brand-word').boundingBox(),theme=await page.locator('.navbar .theme-btn').boundingBox();
   assert.ok(word.x+word.width<=theme.x,`watch header overlap at ${width}`);
 }

 assert.deepEqual(errors,[]);await browser.close();console.log('RdxTv brand and emoji navigation: roles, themes and mobile/desktop OK');
})().catch(e=>{console.error(e);process.exit(1)});
