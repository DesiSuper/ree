// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {JSDOM,VirtualConsole}=require('jsdom');
const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765';
const wait=async fn=>{for(let i=0;i<500;i++){if(await fn())return;await new Promise(r=>setTimeout(r,20));}throw Error('Timed out');};
(async()=>{
 const create=await fetch(base+'/api/playlists',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'<img src=x> Collection'})});
 assert.equal(create.status,201);const p=(await create.json()).playlist;
 const html=await (await fetch(base+'/dashboard')).text();
 const dom=new JSDOM(html,{url:base+'/dashboard',runScripts:'outside-only',virtualConsole:new VirtualConsole()});const w=dom.window,d=w.document,errors=[];
 w.addEventListener('error',e=>errors.push(e.message));w.PLAYLIST_ADMIN=true;
 let reqs=[],forceEmpty=false;w.INLINE_PLAYER_HEADERS={'X-Telegram-Init-Data':'fixture'};
 w.fetch=async(url,opts={})=>{reqs.push({url:String(url),options:opts});
  if(String(url).startsWith('/api/playlists?')&&forceEmpty)return {ok:true,json:async()=>({playlists:[],next_offset:null})};
  if(String(url)==='/api/playlists'&&opts.method==='POST'&&JSON.parse(opts.body).name==='Network failure')throw Error('network down');
  if(String(url)==='/api/playlists'&&opts.method==='POST'&&JSON.parse(opts.body).name==='Failure')return {ok:false,status:503,json:async()=>({error:'Could not create playlist. Check before retrying.'})};
  if(String(url)==='/api/playlists'&&opts.method==='POST'&&JSON.parse(opts.body).name==='Slow creation')await new Promise(r=>setTimeout(r,450));
  return fetch(new URL(url,base),opts);};
 const common=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('function renderMediaFile('));assert.ok(common);w.eval(common.textContent);
 const picker=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('window.openPlaylistPicker=function'));assert.ok(picker);w.eval(picker.textContent);
 const desktopMessages=[],baseShowToast=w.showToast;w.showToast=(message,type)=>{desktopMessages.push(message);baseShowToast(message,type);};
 const file={file_id:'a1',name:'Aurora',raw_collection:'primary',tg_thumb:'',size:'1 MB'};
 let holder=d.createElement('div');d.body.appendChild(holder);holder.innerHTML=w.renderMediaFile(file,'tg',{admin:true,play:'void(0)'});
 assert.ok(holder.querySelector('.poster-box .poster-admin .playlist-thumb-add'));
 assert.equal(w.getComputedStyle(holder.querySelector('.poster-admin')).visibility,'hidden');
 const trigger=holder.querySelector('.file-poster-trigger');trigger.addEventListener('click',e=>w.posterTap(holder.firstChild,e));trigger.click();
 assert.ok(holder.firstChild.classList.contains('admin-active'));assert.equal(trigger.getAttribute('aria-expanded'),'true');
 assert.equal(w.getComputedStyle(holder.querySelector('.poster-admin')).visibility,'visible');
 assert.equal(holder.querySelectorAll('.fc-body .playlist-thumb-add').length,0);
 let cardClicked=0;holder.firstChild.addEventListener('click',()=>cardClicked++);
 holder.querySelector('.playlist-thumb-add').addEventListener('click',e=>w.openPlaylistPicker(e.currentTarget,e));
 holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));
 assert.equal(cardClicked,0);assert.equal(d.querySelector('.playlist-picker-option img'),null);assert.ok(d.querySelector('.playlist-picker-option').textContent.includes('<img'));
 d.querySelector('.playlist-picker-option').click();await wait(()=>d.querySelector('.playlist-picker-status').textContent.includes('Added to'));
 const toast=d.querySelector('#toast');assert.equal(d.querySelector('#playlistPicker').hidden,true);assert.equal(toast.textContent,'✅ Added to playlist: <img src=x> Collection');assert.equal(toast.querySelector('img'),null);assert.ok(toast.classList.contains('show'));assert.ok(toast.classList.contains('playlist-toast'));assert.equal(toast.getAttribute('role'),'status');assert.equal(w.getComputedStyle(toast).zIndex,'12001');assert.deepEqual(desktopMessages,['✅ Added to playlist: <img src=x> Collection']);
 let detail=await (await fetch(base+'/api/playlists/'+p.id)).json();assert.deepEqual(detail.items.map(i=>i.file_id),['a1']);
 assert.equal(reqs.find(r=>r.url.startsWith('/api/playlists?')).options.headers['X-Telegram-Init-Data'],'fixture');
 assert.ok(reqs.find(r=>r.url.startsWith('/api/playlists?')).url.includes('covers=0'));
 d.querySelector('.playlist-picker-close').click();holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));d.querySelector('.playlist-picker-option').click();
 await wait(()=>d.querySelector('.playlist-picker-status').textContent.includes('already'));assert.equal(d.querySelector('#playlistPicker').hidden,false);assert.equal(toast.textContent,'✅ Added to playlist: <img src=x> Collection');assert.equal(desktopMessages.length,1);
 d.querySelector('.playlist-picker-close').click();
 // Create from the picker, keep the name fixed and add the selected video atomically.
 holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));
 const openNew=d.querySelector('.playlist-picker-new'),form=d.querySelector('#playlistPickerForm'),name=d.querySelector('#playlistPickerName'),status=d.querySelector('.playlist-picker-status');
 assert.equal(form.hidden,true);openNew.click();assert.equal(form.hidden,false);assert.equal(openNew.getAttribute('aria-expanded'),'true');assert.equal(d.activeElement,name);assert.equal(name.maxLength,120);
 form.querySelector('.playlist-picker-cancel').click();assert.equal(form.hidden,true);assert.equal(d.activeElement,openNew);openNew.click();
 name.value='   ';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));assert.equal(status.textContent,'Enter a playlist name.');
 name.value='Failure';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(()=>status.textContent.includes('Check before retrying'));assert.equal(d.querySelector('#playlistPicker').hidden,false);assert.equal(toast.textContent,'✅ Added to playlist: <img src=x> Collection');assert.equal(form.hidden,false);assert.equal(name.disabled,false);assert.equal(name.value,'Failure');
 name.value='Network failure';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(()=>status.textContent.includes('Could not confirm creation'));assert.ok(status.textContent.includes('Check your playlists'));
 const beforePosts=reqs.filter(r=>r.url==='/api/playlists'&&r.options.method==='POST').length;name.value='Fresh <img src=x>  ';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));assert.equal(name.disabled,true);form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(()=>status.textContent.includes('and added the video'));
 const posts=reqs.filter(r=>r.url==='/api/playlists'&&r.options.method==='POST');assert.equal(posts.length,beforePosts+1);assert.deepEqual(JSON.parse(posts.at(-1).options.body),{name:'Fresh <img src=x>',file_id:'a1'});assert.equal(posts.at(-1).options.headers['X-Telegram-Init-Data'],'fixture');assert.equal(form.hidden,true);assert.equal(d.querySelector('#playlistPicker').hidden,true);assert.equal(desktopMessages.length,2);assert.equal(toast.textContent,'✅ Added to playlist: Fresh <img src=x>');assert.equal(toast.querySelector('img'),null);
 let freshList=(await (await fetch(base+'/api/playlists?covers=0')).json()).playlists;let fresh=freshList.find(item=>item.name==='Fresh <img src=x>');assert.ok(fresh);assert.equal(fresh.count,1);assert.deepEqual((await (await fetch(base+'/api/playlists/'+fresh.id)).json()).items.map(item=>item.file_id),['a1']);
 d.querySelector('.playlist-picker-close').click();holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));let freshOption=[...d.querySelectorAll('.playlist-picker-option')].find(el=>el.textContent.includes('Fresh <img'));assert.ok(freshOption);assert.equal(freshOption.querySelector('img'),null);assert.equal(freshOption.querySelector('small').textContent,'1 video');
 // Closing an in-flight create must not alter a later picker session or video.
 openNew.click();name.value='Slow creation';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));d.querySelector('.playlist-picker-close').click();
 d.body.click();assert.ok(!holder.firstChild.classList.contains('admin-active'));assert.equal(trigger.getAttribute('aria-expanded'),'false');
 holder.innerHTML=w.renderMediaFile({...file,file_id:'a2'},'tg',{admin:true,play:'void(0)'});let secondBtn=holder.querySelector('.playlist-thumb-add');secondBtn.addEventListener('click',e=>w.openPlaylistPicker(secondBtn,e));secondBtn.click();await wait(()=>d.querySelector('.playlist-picker-option'));await new Promise(r=>setTimeout(r,600));assert.equal(status.textContent,'');assert.equal(desktopMessages.length,2);assert.equal(d.querySelector('#playlistPicker').hidden,false);assert.equal(toast.textContent,'✅ Added to playlist: Fresh <img src=x>');
 freshList=(await (await fetch(base+'/api/playlists?covers=0')).json()).playlists;let slow=freshList.find(item=>item.name==='Slow creation');assert.ok(slow);assert.deepEqual((await (await fetch(base+'/api/playlists/'+slow.id)).json()).items.map(item=>item.file_id),['a1']);
 d.querySelector('.playlist-picker-close').click();
 d.body.click();
 // Individual group members and read-only previews use the same card, but text mode has no thumbnail.
 holder.innerHTML=w.renderMediaFile({...file,file_id:'a2',gid:'11'},'tg',{nested:true,admin:true,play:'void(0)'});assert.ok(holder.querySelector('.poster-admin .playlist-thumb-add'));
 holder.innerHTML=w.renderMediaFile(file,'tg',{nested:true,play:'void(0)'});assert.ok(holder.querySelector('.poster-admin .playlist-thumb-add'));assert.ok(holder.querySelector('.file-poster-trigger'));
 holder.innerHTML=w.renderMediaFile(file,'none',{admin:true,play:'void(0)'});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 w.PLAYLIST_ADMIN=false;holder.innerHTML=w.renderMediaFile(file,'tg',{admin:false,play:'void(0)'});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 // Mini app must only show the button for an authenticated admin and include it inside the thumbnail.
 holder.innerHTML=w.renderMediaFile(file,'tg',{mini:true,playlist:false});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 holder.innerHTML=w.renderMediaFile(file,'tg',{mini:true,playlist:true});assert.ok(holder.querySelector('.pb .mini-playlist-actions .playlist-thumb-add'));
 let miniPlays=0;holder.firstChild.addEventListener('click',()=>miniPlays++);
 const miniTrigger=holder.querySelector('.mini-playlist-trigger');
 const err=d.createElement('div');err.className='te';err.innerHTML='<button class="rb">Retry</button>';holder.querySelector('.pb').appendChild(err);
 assert.equal(w.getComputedStyle(err).pointerEvents,'none');assert.equal(w.getComputedStyle(err.querySelector('.rb')).pointerEvents,'auto');
 assert.equal(w.getComputedStyle(holder.querySelector('.mini-playlist-actions')).visibility,'hidden');
 miniTrigger.addEventListener('click',e=>w.toggleMiniPlaylistMenu(miniTrigger,e));miniTrigger.click();assert.equal(miniPlays,0);assert.equal(miniTrigger.getAttribute('aria-expanded'),'true');
 assert.equal(w.getComputedStyle(holder.querySelector('.mini-playlist-actions')).visibility,'visible');assert.equal(w.getComputedStyle(err).visibility,'hidden');d.body.click();assert.equal(miniTrigger.getAttribute('aria-expanded'),'false');holder.querySelector('.fn').click();assert.equal(miniPlays,1);
 // The shared picker calls the mini-app's own toast implementation, too.
 const desktopShowToast=w.showToast,miniToasts=[],scheduled=[],cancelled=[],realSetTimeout=w.setTimeout,realClearTimeout=w.clearTimeout;
 w.setTimeout=(fn,delay)=>{scheduled.push({fn,delay});return scheduled.length;};w.clearTimeout=id=>cancelled.push(id);
 const miniSource=fs.readFileSync(path.join(__dirname,'../web/miniapp.html'),'utf8');const miniToast=miniSource.slice(miniSource.indexOf('var miniToastTimer;'),miniSource.indexOf('function state('));assert.ok(miniToast.includes('clearTimeout(miniToastTimer)'));w.eval("function Q1(s,p=document){return p.querySelector(s)}\n"+miniToast);w.showToast=message=>{miniToasts.push(message);w.toast(message);};
 // The shared picker also creates from a Telegram mini-app thumbnail.
 holder.innerHTML=w.renderMediaFile({...file,file_id:'a2'},'tg',{mini:true,playlist:true});let miniAdd=holder.querySelector('.playlist-thumb-add');miniAdd.addEventListener('click',e=>w.openPlaylistPicker(miniAdd,e));miniAdd.click();await wait(()=>d.querySelector('.playlist-picker-option'));openNew.click();name.value='Mini collection';form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(()=>status.textContent.includes('and added the video'));assert.equal(d.querySelector('#playlistPicker').hidden,true);assert.deepEqual(miniToasts,['✅ Added to playlist: Mini collection']);assert.equal(scheduled.at(-1).delay,3000);const firstMiniTimer=scheduled.length;w.showToast('Second toast');assert.ok(cancelled.includes(firstMiniTimer));w.setTimeout=realSetTimeout;w.clearTimeout=realClearTimeout;const miniCreated=(await (await fetch(base+'/api/playlists?covers=0')).json()).playlists.find(item=>item.name==='Mini collection');assert.ok(miniCreated);assert.deepEqual((await (await fetch(base+'/api/playlists/'+miniCreated.id)).json()).items.map(item=>item.file_id),['a2']);assert.equal(reqs.filter(r=>r.url==='/api/playlists'&&r.options.method==='POST').at(-1).options.headers['X-Telegram-Init-Data'],'fixture');d.querySelector('.playlist-picker-close').click();
 forceEmpty=true;miniAdd.click();await wait(()=>d.querySelector('.playlist-picker-empty'));assert.ok(d.querySelector('.playlist-picker-empty').textContent.includes('Create one above'));assert.equal(openNew.disabled,false);openNew.click();assert.equal(form.hidden,false);d.querySelector('.playlist-picker-close').click();forceEmpty=false;
 // When the host has no toast implementation, success stays visible in the picker.
 const fallback=(await (await fetch(base+'/api/playlists',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'Fallback'})})).json()).playlist;delete w.showToast;miniAdd.click();await wait(()=>[...d.querySelectorAll('.playlist-picker-option')].some(el=>el.textContent.includes('Fallback')));[...d.querySelectorAll('.playlist-picker-option')].find(el=>el.textContent.includes('Fallback')).click();await wait(()=>status.textContent==='Added to Fallback.');assert.equal(d.querySelector('#playlistPicker').hidden,false);assert.equal(miniToasts.length,2);assert.equal((await (await fetch(base+'/api/playlists/'+fallback.id)).json()).items[0].file_id,'a2');d.querySelector('.playlist-picker-close').click();w.showToast=desktopShowToast;
 holder.innerHTML=w.renderMediaFile(file,'none',{mini:true,playlist:true});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Thumbnail playlist picker DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
