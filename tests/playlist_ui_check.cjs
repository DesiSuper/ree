// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
const wait = async fn => { for(let i=0;i<800;i++){if(await fn()) return; await new Promise(r=>setTimeout(r,20));}throw Error('Timed out'); };
(async()=>{
 const html=await (await fetch(base+'/playlists')).text();
 const dom=new JSDOM(html,{url:base+'/playlists',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
 const w=dom.window, d=w.document, errors=[], queries=[]; let forceMissing=false; w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async(url,opts)=>{
  if(String(url)==='/api/playlists'&&opts&&opts.method==='POST'&&JSON.parse(opts.body).name==='Fail')return {ok:false,status:503,json:async()=>({error:'Could not create playlist.'})};
  if(String(url).startsWith('/api/search')) {
   queries.push(String(url));let u=new URL(url,base),q=u.searchParams.get('q');
   if(q==='slow'){await new Promise(r=>setTimeout(r,900));return {ok:true,json:async()=>({results:[{file_id:'slow',name:'Stale result'}],next_offset:''})};}
   if(q==='fast')return {ok:true,json:async()=>({results:[{file_id:u.searchParams.get('offset')==='1'?'page2':'page1',name:u.searchParams.get('offset')==='1'?'Second page':'First page',tg_thumb:'https://untrusted.invalid/image'}],next_offset:u.searchParams.get('offset')==='1'?'':'1'})};
  }
  const response=await fetch(new URL(url,base),opts);
  if(forceMissing&&String(url).match(/^\/api\/playlists\/[0-9a-f]+$/)&&(!opts.method||opts.method==='GET')){
   const data=await response.json();data.items=data.items.map(item=>({...item,available:false,name:'Unavailable video'}));return {ok:true,json:async()=>data};
  }
  return response;
 };
 w.prompt=()=>'<img src=x onerror=alert(1)>'; w.confirm=()=>true;
 w.localStorage.setItem('ff_view_mode','poster');w.PLAYLIST_ADMIN=true;
 const scrolled=[];w.matchMedia=()=>({matches:true});w.HTMLElement.prototype.scrollIntoView=function(){scrolled.push(this.id);};
 const common=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('function renderMediaFile('));assert.ok(common);w.eval(common.textContent);
 let played=[];w.inlinePlayerFileId='';w.openInlinePlayer=(id)=>{played.push(id);w.inlinePlayerFileId=id;d.querySelector('#inlinePlayer').hidden=false;};
 const script=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('let current=null, items=[]'));
 assert.ok(script);w.eval(script.textContent);d.dispatchEvent(new w.Event('DOMContentLoaded'));
 await wait(()=>d.querySelector('#plList').textContent.includes('No playlists'));
 assert.equal(d.querySelector('.pl-hero'),null);assert.ok(!html.includes('Give your favourite videos a place'));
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
 assert.equal(d.querySelector('.pl-choice-meta').textContent,'0 videos');assert.equal(d.querySelector('#plEmpty').hidden,true);
 let input=d.querySelector('#plSearch');input.value='Aurora';input.dispatchEvent(new w.Event('input',{bubbles:true}));
 await wait(()=>d.querySelectorAll('.pl-hit').length===3);
 assert.ok(queries.some(q=>q.includes('group=0') && q.includes('mode=tg')));
  assert.equal(d.querySelectorAll('.pl-hit .pl-thumb img').length,3);
  assert.ok(d.querySelector('.pl-hit .pl-thumb img').getAttribute('src').startsWith('/api/thumb?'));
  const firstThumb=d.querySelector('.pl-hit .pl-thumb img');firstThumb.dispatchEvent(new w.Event('error'));assert.equal(firstThumb.parentNode,null);
 assert.ok([...d.querySelectorAll('.pl-hit')].every(row=>row.querySelector('button').textContent.includes('Add')));
 const add=()=>[...d.querySelectorAll('.pl-hit button')].find(b=>b.textContent.includes('Add')&&!b.disabled);
 add().click();await wait(()=>d.querySelectorAll('#plVideos .file-card').length===1&&d.querySelector('#plNotice').textContent==='Saved.');
 await wait(()=>[...d.querySelectorAll('.pl-hit button')].some(b=>b.textContent==='Added'));
 add().click();await wait(()=>d.querySelectorAll('#plVideos .file-card').length===2&&d.querySelector('#plNotice').textContent==='Saved.');
 let titles=()=>[...d.querySelectorAll('#plVideos .file-card .fc-name')].map(x=>x.textContent);
 assert.equal(d.querySelectorAll('#plVideos .poster-box img').length,2);
 assert.ok(d.querySelector('#plVideos .poster-box img').getAttribute('src').includes('/api/thumb?'));
 assert.equal(d.querySelectorAll('#plVideos .poster-admin').length,2);
 let firstTitles=titles();assert.notEqual(firstTitles[0],firstTitles[1]);
 let up=d.querySelector('#plVideos .file-card:nth-child(2) [data-pl-action="up"]');assert.ok(up);w.playlistCardAction(up,new w.Event('click'));
 assert.ok(d.querySelector('#plVideos .file-card:first-child [data-pl-action="up"]').disabled);
 await wait(()=>titles()[0]===firstTitles[1]);assert.deepEqual(titles(),firstTitles.reverse());assert.equal(d.querySelector('.pl-choice-meta').textContent,'2 videos');
 const firstCard=d.querySelector('#plVideos .file-card');const trigger=firstCard.querySelector('.file-poster-trigger');w.posterTap(firstCard,new w.Event('click'));assert.equal(trigger.getAttribute('aria-expanded'),'true');
 w.playlistCardPlay(firstCard);assert.equal(played.length,1);played=[];
 d.querySelector('#plPlayAll').click(); assert.equal(played.length,1);
 const video=d.querySelector('#inlinePlayerVideo');
 // Clicking the expanded name collapses the collection without stopping playback.
 d.querySelector('#plTitle').click();assert.equal(d.querySelector('#plDetail').hidden,true);assert.equal(d.querySelector('.pl-choice').getAttribute('aria-expanded'),'false');
 video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);assert.notEqual(played[0],played[1]);
 d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);assert.equal(d.querySelector('.pl-choice').getAttribute('aria-expanded'),'true');
 d.querySelector('.pl-choice').click();assert.equal(d.querySelector('#plDetail').hidden,true);d.querySelector('.pl-choice').click();await wait(()=>!d.querySelector('#plDetail').hidden);
 video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);
 d.querySelector('#plPlayAll').click();d.querySelector('#plAutoplay').checked=false;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#plAutoplay').checked=true;d.querySelector('#inlinePlayer').hidden=true;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#inlinePlayer').hidden=false;w.inlinePlayerFileId='unrelated';video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 assert.equal(d.querySelector('#plRename'),null);
 d.querySelector('#plView').value='none';d.querySelector('#plView').dispatchEvent(new w.Event('change'));assert.equal(d.querySelectorAll('#plVideos .fc-text-info').length,2);assert.equal(w.localStorage.getItem('ff_view_mode'),'text');
 d.querySelector('#plView').value='tg';d.querySelector('#plView').dispatchEvent(new w.Event('change'));assert.equal(d.querySelectorAll('#plVideos .poster-box img').length,2);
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
 d.querySelector('#plDelete').click();await wait(()=>!d.querySelector('#plEmpty').hidden);assert.equal(d.querySelectorAll('.pl-choice').length,0);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Playlist DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
