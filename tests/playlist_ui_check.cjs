// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
const wait = async fn => { for(let i=0;i<800;i++){if(await fn()) return; await new Promise(r=>setTimeout(r,20));}throw Error('Timed out'); };
(async()=>{
 const html=await (await fetch(base+'/playlists')).text();
 const dom=new JSDOM(html,{url:base+'/playlists',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
 const w=dom.window, d=w.document, errors=[], queries=[]; let forceMissing=false,forceAddFailure=false; w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async(url,opts)=>{
  if(String(url)==='/api/playlists'&&opts&&opts.method==='POST'&&JSON.parse(opts.body).name==='Fail')return {ok:false,status:503,json:async()=>({error:'Could not create playlist.'})};
  if(String(url).startsWith('/api/playlists?') && ['reduced','unsupported'].includes(new URL(url,base).searchParams.get('q'))) {
   const q=new URL(url,base).searchParams.get('q');return {ok:true,json:async()=>({playlists:[{id:q,name:q,count:0}],next_offset:null})};
  }
  if(String(url).startsWith('/api/playlists?') && new URL(url,base).searchParams.get('q')==='pages') {
   const offset=new URL(url,base).searchParams.get('offset');return {ok:true,json:async()=>({playlists:[{id:offset==='0'?'p1':'p2',name:offset==='0'?'Page one':'Page two',count:0}],next_offset:offset==='0'?50:null})};
  }
  if(String(url).startsWith('/api/playlists?') && new URL(url,base).searchParams.get('q')==='old-query') {
   await new Promise(r=>setTimeout(r,900));return {ok:true,json:async()=>({playlists:[{id:'old',name:'Stale playlist',count:0}],next_offset:null})};
  }
  if(String(url).startsWith('/api/search')) {
   queries.push(String(url));let u=new URL(url,base),q=u.searchParams.get('q');
   if(q==='slow'){await new Promise(r=>setTimeout(r,900));return {ok:true,json:async()=>({results:[{file_id:'slow',name:'Stale result'}],next_offset:''})};}
   if(q==='fast')return {ok:true,json:async()=>({results:[{file_id:u.searchParams.get('offset')==='1'?'page2':'page1',name:u.searchParams.get('offset')==='1'?'Second page':'First page',tg_thumb:'https://untrusted.invalid/image'}],next_offset:u.searchParams.get('offset')==='1'?'':'1'})};
  }
  if(forceAddFailure&&opts.method==='PATCH'&&JSON.parse(opts.body).action==='add')return {ok:false,status:503,json:async()=>({error:'Could not add video.'})};
  const response=await fetch(new URL(url,base),opts);
  if(forceMissing&&String(url).match(/^\/api\/playlists\/[0-9a-f]+$/)&&(!opts.method||opts.method==='GET')){
   const data=await response.json();data.items=data.items.map(item=>({...item,available:false,name:'Unavailable video'}));return {ok:true,json:async()=>data};
  }
  return response;
 };
 w.prompt=()=>'<img src=x onerror=alert(1)>'; w.confirm=()=>true;
 w.localStorage.setItem('ff_view_mode','poster');w.PLAYLIST_ADMIN=true;
 const scrolled=[], observers=[];let reducedMotion=false;w.matchMedia=query=>({matches:query.includes('prefers-reduced-motion')?reducedMotion:true});w.HTMLElement.prototype.scrollIntoView=function(){scrolled.push(this.id);};
 class MockObserver {constructor(cb,options){this.cb=cb;this.options=options;this.targets=new Set();this.disconnected=false;observers.push(this);}observe(el){this.targets.add(el);}unobserve(el){this.targets.delete(el);}disconnect(){this.targets.clear();this.disconnected=true;}fire(targets,isIntersecting=true){this.cb(targets.map(target=>({target,isIntersecting})));}}
 w.IntersectionObserver=MockObserver;
 const sharedScript=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('function staggerCards('));assert.ok(sharedScript);const shared=sharedScript.textContent;w.eval(shared.slice(shared.indexOf('function staggerCards('),shared.indexOf('var _prefetchedCatalog=')));
 // Shared animation must reveal cards even on older WebViews, reduced-motion
 // browsers, or if an observer cannot be created. The callback still runs.
 const probe=d.createElement('div');probe.innerHTML='<div class="card-enter"></div>';let revealed=0;
 delete w.IntersectionObserver;w.staggerCards(probe,()=>revealed++);assert.equal(revealed,1);assert.ok(!probe.firstChild.classList.contains('card-enter'));
 probe.firstChild.classList.add('card-enter');w.IntersectionObserver=MockObserver;reducedMotion=true;w.staggerCards(probe,()=>revealed++);assert.equal(revealed,2);assert.ok(!probe.firstChild.classList.contains('card-enter'));
 probe.firstChild.classList.add('card-enter');reducedMotion=false;w.IntersectionObserver=class {constructor(){throw Error('unsupported');}};w.staggerCards(probe,()=>revealed++);assert.equal(revealed,3);assert.ok(!probe.firstChild.classList.contains('card-enter'));w.IntersectionObserver=MockObserver;
 const revealCards=selector=>{const targets=[...d.querySelectorAll(selector)];for(const obs of observers){const matched=targets.filter(el=>obs.targets.has(el));if(matched.length)obs.fire(matched);}return targets;};
 const common=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('function renderMediaFile('));assert.ok(common);w.eval(common.textContent);
 const picker=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('window.openPlaylistPicker=function'));assert.ok(picker);w.eval(picker.textContent);
 const toastMessages=[],actualShowToast=w.showToast;w.showToast=(message,type)=>{toastMessages.push(message);actualShowToast(message,type);};
 let played=[];w.inlinePlayerFileId='';w.openInlinePlayer=(id)=>{played.push(id);w.inlinePlayerFileId=id;d.querySelector('#inlinePlayer').hidden=false;};
 const script=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('let current=null, items=[]'));
 assert.ok(script);w.eval(script.textContent);d.dispatchEvent(new w.Event('DOMContentLoaded'));
 await wait(()=>d.querySelector('#plList').textContent.includes('No playlists'));
 assert.equal(d.querySelector('.pl-hero'),null);assert.ok(!html.includes('Give your favourite videos a place'));
 assert.match(html,/\.pl-grid\{display:grid;grid-template-columns:minmax\(0,1fr\)/);
 assert.match(html,/@media\(min-width:768px\)\{\.pl-grid\{grid-template-columns:repeat\(3,minmax\(0,1fr\)\)/);
 assert.equal(d.querySelector('#plViewLabel').textContent,'🖼️ Poster');assert.ok(d.querySelector('#plViewMenu [data-val=tg]').classList.contains('selected'));
 assert.equal(d.querySelector('#plEmpty').hidden,false);assert.equal(d.querySelector('#plDetail').hidden,true);
 assert.equal(d.querySelector('#plCreate').hidden,true);assert.equal(d.querySelector('#plCreateToggle').getAttribute('aria-expanded'),'false');
 d.querySelector('#plCreateToggle').click();assert.equal(d.querySelector('#plCreate').hidden,false);assert.equal(d.activeElement,d.querySelector('#plName'));
 d.querySelector('#plCreateCancel').click();assert.equal(d.querySelector('#plCreate').hidden,true);assert.equal(d.activeElement,d.querySelector('#plCreateToggle'));
 d.querySelector('#plCreateToggle').click();assert.equal(d.querySelector('#plCreateToggle').getAttribute('aria-expanded'),'true');
 d.querySelector('#plName').value='Fail';d.querySelector('#plCreate').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await wait(()=>d.querySelector('#plNotice').textContent.includes('Could not create playlist'));
 assert.equal(d.querySelector('#plCreate').hidden,false);assert.equal(d.querySelector('#plName').value,'Fail');assert.equal(d.querySelector('#plName').disabled,false);
 d.querySelector('#plName').value='My <b>playlist</b>';
 d.querySelector('#plCreate').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await wait(()=>d.querySelector('#plTitle').textContent==='My <b>playlist</b>');
 assert.equal(d.querySelector('#plTitle b'),null);assert.equal(d.querySelector('#plCreate').hidden,true);assert.equal(d.querySelector('#plCreateToggle').getAttribute('aria-expanded'),'false');assert.ok(scrolled.includes('plDetail'));assert.equal(d.querySelector('#plTitle').getAttribute('aria-label'),'Close playlist My <b>playlist</b>');
 assert.ok(d.querySelector('.pl-choice-icon svg'));assert.equal(d.querySelector('.pl-choice-name').textContent,'My <b>playlist</b>');assert.equal(d.querySelector('.pl-choice-name b'),null);
 assert.equal(d.querySelector('.pl-choice-meta'),null);assert.equal(d.querySelector('.pl-cover-count span').textContent,'0');assert.equal(d.querySelector('.pl-choice').getAttribute('aria-label'),'My <b>playlist</b>, 0 videos');assert.equal(d.querySelector('#plEmpty').hidden,true);
 const header=d.querySelector('.pl-side-head'), listSearchWrap=d.querySelector('#plListSearch').parentElement, actions=d.querySelector('.pl-head-actions');
 const panel=d.querySelector('.pl-search-panel');assert.equal(panel.parentElement,header);assert.ok(panel.classList.contains('search-box'));assert.equal(listSearchWrap.parentElement,panel);assert.equal(actions.parentElement,panel);assert.ok(listSearchWrap.classList.contains('s-row-1'));assert.ok(d.querySelector('#plListSearch').classList.contains('s-input'));assert.ok(actions.classList.contains('s-row-2'));assert.equal(listSearchWrap.nextElementSibling,actions);
 assert.equal(w.getComputedStyle(d.querySelector('#plViewMenu')).display,'none');assert.equal(w.getComputedStyle(d.querySelector('#plViewWrap')).position,'relative');assert.equal(w.getComputedStyle(d.querySelector('#plViewMenu')).position,'absolute');assert.equal(d.querySelector('#plView').closest('#plDetail'),null);assert.equal(d.querySelector('#plView').parentElement.parentElement,d.querySelector('#plCreateToggle').parentElement);
 const pickMode=mode=>{d.querySelector('#plView').click();assert.equal(d.querySelector('#plView').getAttribute('aria-expanded'),'true');assert.notEqual(w.getComputedStyle(d.querySelector('#plViewMenu')).display,'none');d.querySelector('#plViewMenu [data-val='+mode+']').click();assert.equal(d.querySelector('#plView').getAttribute('aria-expanded'),'false');assert.equal(w.getComputedStyle(d.querySelector('#plViewMenu')).display,'none');assert.ok(d.querySelector('#plViewMenu [data-val='+mode+']').classList.contains('selected'));assert.equal(d.activeElement,d.querySelector('#plView'));};
 d.querySelector('#plView').click();d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));assert.equal(d.querySelector('#plView').getAttribute('aria-expanded'),'false');assert.equal(d.activeElement,d.querySelector('#plView'));
 d.querySelector('#plView').click();d.querySelector('#plCreateToggle').click();assert.equal(d.querySelector('#plView').getAttribute('aria-expanded'),'false');d.querySelector('#plCreateCancel').click();
 // The top filter works even while the playlist is collapsed.
 d.querySelector('#plTitle').click();assert.equal(d.querySelector('#plDetail').hidden,true);
 let initialEntry=d.querySelector('.pl-entry');assert.ok(initialEntry.classList.contains('card-enter'));let oldObserver=observers.find(o=>o.targets.has(initialEntry));assert.ok(oldObserver);assert.equal(oldObserver.options.threshold,0.08);oldObserver.fire([initialEntry],false);assert.ok(!initialEntry.classList.contains('card-visible'));
 pickMode('none');assert.ok(oldObserver.disconnected);let currentEntry=d.querySelector('.pl-entry');assert.ok(currentEntry.classList.contains('card-enter'));revealCards('.pl-entry.card-enter');assert.ok(currentEntry.classList.contains('card-visible'));assert.equal(currentEntry.style.animationDelay,'0s');
 assert.ok(d.querySelector('#plGrid').classList.contains('mode-none'));assert.equal(w.getComputedStyle(d.querySelector('.pl-cover')).display,'none');assert.notEqual(w.getComputedStyle(d.querySelector('.pl-text-count')).display,'none');assert.equal(d.querySelector('.pl-text-count').textContent,'0');
 pickMode('tg');assert.ok(!d.querySelector('.pl-entry').classList.contains('card-enter'));assert.ok(!d.querySelector('#plGrid').classList.contains('mode-none'));assert.equal(w.getComputedStyle(d.querySelector('.pl-text-count')).display,'none');
 d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);
 const created=(await (await fetch(base+'/api/playlists')).json()).playlists.find(p=>p.name==='My <b>playlist</b>');
 const extras=[];for(const name of ['Second collection','Third collection']){let r=await fetch(base+'/api/playlists',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});extras.push((await r.json()).playlist);}
 let input=d.querySelector('#plSearch');input.value='Aurora';input.dispatchEvent(new w.Event('input',{bubbles:true}));
 await wait(()=>d.querySelectorAll('.pl-hit').length===3);
 assert.ok(queries.some(q=>q.includes('group=0') && q.includes('mode=tg')));
  assert.equal(d.querySelectorAll('.pl-hit .pl-thumb img').length,3);
  assert.ok(d.querySelector('.pl-hit .pl-thumb img').getAttribute('src').startsWith('/api/thumb?'));
  const firstThumb=d.querySelector('.pl-hit .pl-thumb img');firstThumb.dispatchEvent(new w.Event('error'));assert.equal(firstThumb.parentNode,null);
 assert.ok([...d.querySelectorAll('.pl-hit')].every(row=>row.querySelector('button').textContent.includes('Add')));
 const add=()=>[...d.querySelectorAll('.pl-hit button')].find(b=>b.textContent.includes('Add')&&!b.disabled);
 add().click();await wait(()=>d.querySelectorAll('#plVideos .file-card').length===1&&d.querySelector('#plNotice').textContent==='Saved.');const toast=d.querySelector('#toast');assert.equal(toast.textContent,'✅ Added to playlist: My <b>playlist</b>');assert.equal(toast.querySelector('b'),null);assert.ok(toast.classList.contains('show'));assert.deepEqual(toastMessages,['✅ Added to playlist: My <b>playlist</b>']);
 await wait(()=>[...d.querySelectorAll('.pl-hit button')].some(b=>b.textContent==='Added'));
 await wait(()=>d.querySelectorAll('.pl-choice').length===3);assert.ok(d.querySelector('.pl-entry.active'));assert.equal(w.getComputedStyle(d.querySelector('.pl-entry.active')).display,'none');
 let displayed=d.querySelector('.pl-entry.active .pl-choice');assert.ok(displayed.children[0].classList.contains('pl-cover'));assert.ok(displayed.children[1].classList.contains('pl-choice-copy'));
 assert.ok(displayed.querySelector('.pl-cover img').getAttribute('src').includes('file_id=a1'));assert.equal(d.querySelector('#plDetail').style.order,'1');
 const coverImage=displayed.querySelector('.pl-cover img');coverImage.dispatchEvent(new w.Event('error'));assert.equal(coverImage.parentNode,null);assert.ok(displayed.querySelector('.pl-choice-icon svg'));
 forceAddFailure=true;add().click();await wait(()=>d.querySelector('#plNotice').textContent.includes('Could not add video.'));assert.equal(toast.textContent,'✅ Added to playlist: My <b>playlist</b>');assert.equal(d.querySelectorAll('#plVideos .file-card').length,1);assert.equal(toastMessages.length,1);forceAddFailure=false;await wait(()=>add());
 add().click();await wait(()=>d.querySelectorAll('#plVideos .file-card').length===2&&d.querySelector('#plNotice').textContent==='Saved.');assert.equal(toastMessages.length,2);
 let titles=()=>[...d.querySelectorAll('#plVideos .file-card .fc-name')].map(x=>x.textContent);
 let animatedVideos=[...d.querySelectorAll('#plVideos .file-card')];assert.equal(animatedVideos.length,2);assert.ok(animatedVideos.every(card=>card.classList.contains('card-enter')));revealCards('#plVideos .file-card.card-enter');assert.ok(animatedVideos.every(card=>card.classList.contains('card-visible')));assert.equal(animatedVideos[1].style.animationDelay,'0.08s');
 assert.equal(d.querySelectorAll('#plVideos .poster-box img').length,2);
 assert.ok(d.querySelector('#plVideos .poster-box img').getAttribute('src').includes('/api/thumb?'));
 assert.equal(d.querySelectorAll('#plVideos .poster-admin').length,2);
 let firstTitles=titles();assert.notEqual(firstTitles[0],firstTitles[1]);
 let up=d.querySelector('#plVideos .file-card:nth-child(2) [data-pl-action="up"]');assert.ok(up);w.playlistCardAction(up,new w.Event('click'));
 assert.ok(d.querySelector('#plVideos .file-card:first-child [data-pl-action="up"]').disabled);
 await wait(()=>titles()[0]===firstTitles[1]);assert.equal(toastMessages.length,2);assert.equal(d.querySelectorAll('#plVideos .card-enter').length,0);assert.deepEqual(titles(),firstTitles.reverse());assert.equal(d.querySelector('.pl-cover-count span').textContent,'2');assert.equal(d.querySelector('.pl-choice-meta'),null);assert.equal(d.querySelector('.pl-choice').getAttribute('aria-label'),'My <b>playlist</b>, 2 videos');assert.ok(d.querySelector('.pl-entry.active .pl-cover img').getAttribute('src').includes('file_id=a2'));
 const firstCard=d.querySelector('#plVideos .file-card');const trigger=firstCard.querySelector('.file-poster-trigger');w.posterTap(firstCard,new w.Event('click'));assert.equal(trigger.getAttribute('aria-expanded'),'true');
 w.playlistCardPlay(firstCard);assert.equal(played.length,1);played=[];
 d.querySelector('#plPlayAll').click(); assert.equal(played.length,1);
 const video=d.querySelector('#inlinePlayerVideo');
 // Clicking the expanded name collapses the collection without stopping playback.
 d.querySelector('#plTitle').click();assert.equal(d.querySelector('#plDetail').hidden,true);assert.equal(d.querySelector('.pl-choice').getAttribute('aria-expanded'),'false');assert.equal(d.activeElement,d.querySelector('.pl-choice'));
 video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);assert.notEqual(played[0],played[1]);
 d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);assert.equal(d.querySelector('.pl-choice').getAttribute('aria-expanded'),'true');
 d.querySelector('.pl-choice').click();assert.equal(d.querySelector('#plDetail').hidden,true);d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);
 video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);
 d.querySelector('#plPlayAll').click();d.querySelector('#plAutoplay').checked=false;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#plAutoplay').checked=true;d.querySelector('#inlinePlayer').hidden=true;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#inlinePlayer').hidden=false;w.inlinePlayerFileId='unrelated';video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 assert.equal(d.querySelector('#plRename'),null);
 pickMode('none');assert.equal(d.querySelectorAll('#plVideos .fc-text-info').length,2);assert.equal(w.localStorage.getItem('ff_view_mode'),'text');assert.ok(d.querySelector('#plGrid').classList.contains('mode-none'));assert.equal(d.querySelector('.pl-text-count').textContent,'2');
 pickMode('tg');assert.equal(d.querySelectorAll('#plVideos .poster-box img').length,2);
 w.localStorage.setItem('ff_view_mode','text');w.dispatchEvent(new w.StorageEvent('storage',{key:'ff_view_mode',newValue:'text'}));assert.equal(d.querySelector('#plViewLabel').textContent,'📄 Text');assert.ok(d.querySelector('#plGrid').classList.contains('mode-none'));
 w.localStorage.setItem('ff_view_mode','poster');w.dispatchEvent(new w.StorageEvent('storage',{key:'ff_view_mode',newValue:'poster'}));assert.equal(d.querySelector('#plViewLabel').textContent,'🖼️ Poster');assert.equal(d.querySelectorAll('#plVideos .poster-box img').length,2);
 // Name search covers the complete server-side list and ignores stale responses.
 const listSearch=d.querySelector('#plListSearch');const searchList=value=>{listSearch.value=value;listSearch.dispatchEvent(new w.Event('input',{bubbles:true}));};
 d.querySelector('#plPlayAll').click();const beforeSearchEnded=played.length;searchList('old-query');assert.equal(d.querySelector('#plDetail').hidden,true);assert.ok(d.querySelector('#plListSearchRow').classList.contains('loading'));assert.equal(w.getComputedStyle(d.querySelector('#plListSearchRow .s-spinner')).display,'block');video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,beforeSearchEnded+1);await new Promise(r=>setTimeout(r,400));searchList('SECOND');await wait(()=>d.querySelectorAll('.pl-choice').length===1&&d.querySelector('.pl-choice-name').textContent==='Second collection');assert.equal(w.getComputedStyle(d.querySelector('#plListSearchRow .s-spinner')).display,'none');
 await new Promise(r=>setTimeout(r,1000));assert.ok(!d.querySelector('#plList').textContent.includes('Stale playlist'));
 searchList('pages');await wait(()=>d.querySelector('#plList').textContent.includes('Page one')&&!d.querySelector('#plMore').hidden);revealCards('.pl-entry.card-enter');d.querySelector('#plMore').click();await wait(()=>d.querySelector('#plList').textContent.includes('Page two'));assert.equal(d.querySelectorAll('.pl-choice').length,2);assert.equal(d.querySelector('#plMore').hidden,true);assert.ok(!d.querySelector('.pl-entry[data-playlist-id=p1]').classList.contains('card-enter'));assert.ok(d.querySelector('.pl-entry[data-playlist-id=p2]').classList.contains('card-enter'));
 reducedMotion=true;searchList('reduced');await wait(()=>d.querySelector('.pl-choice-name')?.textContent==='reduced');assert.ok(!d.querySelector('.pl-entry').classList.contains('card-enter'));reducedMotion=false;
 delete w.IntersectionObserver;searchList('unsupported');await wait(()=>d.querySelector('.pl-choice-name')?.textContent==='unsupported');assert.ok(!d.querySelector('.pl-entry').classList.contains('card-enter'));w.IntersectionObserver=MockObserver;
 searchList('no-such-playlist');await wait(()=>d.querySelector('#plList').textContent.includes('No matching playlists'));
 searchList('');await wait(()=>d.querySelectorAll('.pl-choice').length===3);
 d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);
 // Another playlist opens in its own position, and its title collapses back to the card.
 d.querySelector('#plTitle').click();let second=d.querySelectorAll('.pl-choice')[1],secondName=second.querySelector('.pl-choice-name').textContent;second.focus();second.click();
 await wait(()=>d.querySelector('#plTitle').textContent===secondName&&!d.querySelector('#plDetail').hidden);assert.equal(d.querySelector('#plDetail').style.order,'3');assert.equal(d.activeElement,d.querySelector('#plTitle'));
 d.querySelector('#plTitle').click();assert.equal(d.activeElement,d.querySelectorAll('.pl-choice')[1]);d.querySelector('.pl-choice').click();await wait(()=>d.querySelector('#plTitle').textContent==='My <b>playlist</b>'&&!d.querySelector('#plDetail').hidden);
 w.playlistCardAction(d.querySelector('#plVideos .file-card [data-pl-action=remove]'),new w.Event('click'));await wait(()=>d.querySelectorAll('#plVideos .file-card').length===1);
 input.value='slow';input.dispatchEvent(new w.Event('input',{bubbles:true}));await new Promise(r=>setTimeout(r,450));
 input.value='fast';input.dispatchEvent(new w.Event('input',{bubbles:true}));await wait(()=>d.querySelector('#plResults').textContent.includes('First page'));
 d.querySelector('#plResults .pl-more').click();await wait(()=>d.querySelector('#plResults').textContent.includes('Second page'));
 await new Promise(r=>setTimeout(r,1000));assert.ok(!d.querySelector('#plResults').textContent.includes('Stale result'));
 assert.equal(d.querySelectorAll('#plResults .pl-thumb').length,2);assert.equal(d.querySelectorAll('#plResults .pl-thumb img').length,0);
 // A late search must not reopen the results after collapsing the playlist.
 input.value='slow';input.dispatchEvent(new w.Event('input',{bubbles:true}));await new Promise(r=>setTimeout(r,450));d.querySelector('#plTitle').click();
 await new Promise(r=>setTimeout(r,1000));assert.equal(d.querySelector('#plResults').hidden,true);assert.equal(d.querySelector('#plDetail').hidden,true);
 forceMissing=true;d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);
 assert.equal(d.querySelectorAll('#plVideos .pl-unavailable').length,1);assert.equal(d.querySelector('#plVideos .pl-unavailable .fc-name'),null);
 d.querySelector('#plVideos .pl-unavailable .danger').click();await wait(()=>d.querySelector('#plVideos').textContent.includes('No videos yet'));
 d.querySelector('#plDelete').click();await wait(()=>!d.querySelector('#plEmpty').hidden);assert.equal(d.querySelectorAll('.pl-choice').length,2);
 for(const p of extras){const r=await fetch(base+'/api/playlists/'+p.id,{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:p.version})});assert.equal(r.status,200);}
 assert.ok(created.id);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Playlist DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
