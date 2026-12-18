// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert=require('node:assert/strict');
const {JSDOM,VirtualConsole}=require('jsdom');
const base=process.env.ALL2_UI_URL||'http://127.0.0.1:8765';
const wait=async fn=>{for(let i=0;i<500;i++){if(await fn())return;await new Promise(r=>setTimeout(r,20));}throw Error('Timed out');};
(async()=>{
 const create=await fetch(base+'/api/playlists',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'<img src=x> Collection'})});
 assert.equal(create.status,201);const p=(await create.json()).playlist;
 const html=await (await fetch(base+'/dashboard')).text();
 const dom=new JSDOM(html,{url:base+'/dashboard',runScripts:'outside-only',virtualConsole:new VirtualConsole()});const w=dom.window,d=w.document,errors=[];
 w.addEventListener('error',e=>errors.push(e.message));w.PLAYLIST_ADMIN=true;
 let reqs=[];w.INLINE_PLAYER_HEADERS={'X-Telegram-Init-Data':'fixture'};
 w.fetch=async(url,opts={})=>{reqs.push({url:String(url),options:opts});return fetch(new URL(url,base),opts);};
 const common=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('function renderMediaFile('));assert.ok(common);w.eval(common.textContent);
 const picker=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('window.openPlaylistPicker=function'));assert.ok(picker);w.eval(picker.textContent);
 const file={file_id:'a1',name:'Aurora',raw_collection:'primary',tg_thumb:'',size:'1 MB'};
 let holder=d.createElement('div');d.body.appendChild(holder);holder.innerHTML=w.renderMediaFile(file,'tg',{admin:true,play:'void(0)'});
 assert.ok(holder.querySelector('.poster-box .playlist-thumb-add'));
 assert.equal(holder.querySelectorAll('.fc-body .playlist-thumb-add').length,0);
 let cardClicked=0;holder.firstChild.addEventListener('click',()=>cardClicked++);
 holder.querySelector('.playlist-thumb-add').addEventListener('click',e=>w.openPlaylistPicker(e.currentTarget,e));
 holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));
 assert.equal(cardClicked,0);assert.equal(d.querySelector('.playlist-picker-option img'),null);assert.ok(d.querySelector('.playlist-picker-option').textContent.includes('<img'));
 d.querySelector('.playlist-picker-option').click();await wait(()=>d.querySelector('.playlist-picker-status').textContent.includes('Added to'));
 let detail=await (await fetch(base+'/api/playlists/'+p.id)).json();assert.deepEqual(detail.items.map(i=>i.file_id),['a1']);
 assert.equal(reqs.find(r=>r.url.startsWith('/api/playlists?')).options.headers['X-Telegram-Init-Data'],'fixture');
 d.querySelector('.playlist-picker-close').click();holder.querySelector('.playlist-thumb-add').click();await wait(()=>d.querySelector('.playlist-picker-option'));d.querySelector('.playlist-picker-option').click();
 await wait(()=>d.querySelector('.playlist-picker-status').textContent.includes('already'));
 d.querySelector('.playlist-picker-close').click();
 // Individual group members and read-only previews use the same card, but text mode has no thumbnail.
 holder.innerHTML=w.renderMediaFile({...file,file_id:'a2',gid:'11'},'tg',{nested:true,admin:true,play:'void(0)'});assert.ok(holder.querySelector('.poster-box .playlist-thumb-add'));
 holder.innerHTML=w.renderMediaFile(file,'none',{admin:true,play:'void(0)'});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 w.PLAYLIST_ADMIN=false;holder.innerHTML=w.renderMediaFile(file,'tg',{admin:false,play:'void(0)'});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 // Mini app must only show the button for an authenticated admin and include it inside the thumbnail.
 holder.innerHTML=w.renderMediaFile(file,'tg',{mini:true,playlist:false});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 holder.innerHTML=w.renderMediaFile(file,'tg',{mini:true,playlist:true});assert.ok(holder.querySelector('.pb .playlist-thumb-add'));
 holder.innerHTML=w.renderMediaFile(file,'none',{mini:true,playlist:true});assert.equal(holder.querySelector('.playlist-thumb-add'),null);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Thumbnail playlist picker DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
