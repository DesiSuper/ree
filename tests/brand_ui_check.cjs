const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');

async function checkBrand(logo){
  assert.equal(await logo.locator('.brand-mark').getAttribute('aria-hidden'),'true');
  assert.equal(await logo.locator('.brand-mark svg').count(),1);
  assert.equal(await logo.locator('.brand-mark svg .brand-symbol').getAttribute('fill'),'#fff');
  assert.equal(await logo.locator('.brand-word').innerText(),'YourX');
  assert.equal(await logo.locator('.brand-sub').innerText(),'PRO SUITE');
  const style=await logo.evaluate(el=>{
    const mark=el.querySelector('.brand-mark'),word=el.querySelector('.brand-word'),sub=el.querySelector('.brand-sub');
    const m=getComputedStyle(mark),w=getComputedStyle(word),s=getComputedStyle(sub);
    const mb=mark.getBoundingClientRect(),wb=word.getBoundingClientRect(),sb=sub.getBoundingClientRect();
    return {background:m.backgroundImage,radius:parseFloat(m.borderRadius),shadow:m.boxShadow,
      mark:mb.toJSON(),word:wb.toJSON(),sub:sb.toJSON(),wordColor:w.color,subColor:s.color,
      wordStyle:w.fontStyle,wordWeight:Number(w.fontWeight),wordShadow:w.textShadow,
      wordFamily:w.fontFamily,wordSize:parseFloat(w.fontSize),logoSize:parseFloat(getComputedStyle(el).fontSize),
      wordTransform:w.textTransform,subStyle:s.fontStyle,subTransform:s.textTransform};
  });
  assert.notEqual(style.background,'none');assert.ok(style.radius>0);assert.equal(style.shadow,'none');
  assert.ok(Math.abs(style.mark.width-style.mark.height)<1,'square badge');
  assert.ok(style.mark.x+style.mark.width<=style.word.x,'word follows badge');
  assert.ok(style.sub.y>=style.word.y+style.word.height-1,'subtitle below word');
  assert.equal(style.wordStyle,'normal');assert.equal(style.wordWeight,900);
  assert.match(style.wordFamily,/system-ui/);
  assert.ok(Math.abs(style.wordSize-style.logoSize*1.08)<.05,'prominent wordmark');
  assert.equal(style.wordShadow,'none');assert.equal(style.wordTransform,'none');
  assert.equal(style.subStyle,'normal');assert.equal(style.subTransform,'uppercase');
  return style;
}

(async()=>{
 const options={headless:true,args:['--no-sandbox','--disable-dev-shm-usage']};
 if(process.env.CHROMIUM_PATH)options.executablePath=process.env.CHROMIUM_PATH;
 const browser=await chromium.launch(options),page=await browser.newPage(),base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765',errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():r.abort());
 await page.addInitScript(()=>{window.Telegram={WebApp:{expand(){},ready(){},initData:'fixture'}};window.Plyr=class {on(){}};});
 await page.goto(base+'/dashboard');await page.locator('.grp-card').first().waitFor();
 const logo=page.locator('.topbar .logo');
 assert.equal(await logo.getAttribute('aria-label'),'YourX home');
 for(const width of [320,390,768,1200]){
   await page.setViewportSize({width,height:800});
   for(const theme of ['dark','light']){
     await page.evaluate(t=>document.documentElement.classList.toggle('light',t==='light'),theme);
     const style=await checkBrand(logo),themeBox=await page.locator('.topbar .theme-btn').boundingBox();
     assert.ok(style.word.x+style.word.width<themeBox.x,`header overlap ${theme} ${width}`);
     assert.ok(style.sub.x+style.sub.width<themeBox.x,`subtitle overlap ${theme} ${width}`);
     assert.ok(themeBox.x+themeBox.width<=width,`header overflow ${width}`);
     assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
   }
 }
 await page.evaluate(()=>document.documentElement.classList.remove('light'));
 const dark=await checkBrand(logo);
 await page.evaluate(()=>document.documentElement.classList.add('light'));
 const light=await checkBrand(logo);
 assert.notEqual(dark.wordColor,light.wordColor,'word adapts to theme');
 assert.notEqual(dark.subColor,light.subColor,'subtitle adapts to theme');
 await page.setViewportSize({width:320,height:800});
 await page.locator('#hamBtn').click();
 for(const [href,icon,name] of [['/dashboard','🏠','Home'],['/posts','📝','Posts'],['/actors','🎭','Actors'],['/stats','📊','Database Stats'],['/profile','⚙️','Profile Settings']]){
   const link=page.locator(`.sb-link[href="${href}"]`);
   assert.equal(await link.locator('.sb-icon').textContent(),icon);
   assert.equal(await link.locator('.sb-icon').getAttribute('aria-hidden'),'true');
   assert.equal(await link.locator('span').last().textContent(),name);
 }
 assert.ok((await page.locator('.sb-link[href="/dashboard"]').getAttribute('class')).includes('active'));
 assert.ok((await page.locator('.sb-logout').innerText()).includes('🚪'));
 await checkBrand(page.locator('.sb-logo'));
 await page.locator('#sbOverlay').click({position:{x:300,y:400}});
 await page.goto(base+'/posts');await checkBrand(page.locator('.topbar .logo'));
 await page.goto(base+'/fixture/user-dashboard');await page.locator('#hamBtn').click();assert.equal(await page.locator('.sb-link[href="/stats"]').count(),0);
 await page.goto(base+'/miniapp');assert.equal(await page.title(),'YourX');assert.equal(await page.locator('.tb .logo').getAttribute('aria-label'),'YourX');await checkBrand(page.locator('.tb .logo'));
 await page.goto(base+'/fixture/guest');await checkBrand(page.locator('.guest-brand'));
 const guest=await page.locator('.guest-brand .brand-copy').boundingBox(),guestTheme=await page.locator('.topbar .theme-btn').boundingBox();
 assert.ok(guest.x+guest.width<guestTheme.x,'guest header overlap');
 for(const [path,selector,other] of [['/fixture/landing','.landing-brand','.header-actions'],['/fixture/watch','.watch-brand','.navbar .theme-btn']]){
   await page.goto(base+path);
   for(const width of [320,768,1200]){
     await page.setViewportSize({width,height:800});
     for(const theme of ['dark','light']){
       await page.evaluate(t=>document.documentElement.classList.toggle('light',t==='light'),theme);
       const style=await checkBrand(page.locator(selector)),otherBox=await page.locator(other).boundingBox();
       assert.ok(Math.max(style.word.x+style.word.width,style.sub.x+style.sub.width)<=otherBox.x,`${path} header overlap ${width}`);
       assert.ok(otherBox.x+otherBox.width<=width,`${path} header overflow ${width}`);
     }
   }
 }
 assert.deepEqual(errors,[]);await browser.close();console.log('YourX brand: reference layout, themes, navigation and responsive headers OK');
})().catch(e=>{console.error(e);process.exit(1)});
