// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
const wait = async fn => { for(let i=0;i<800;i++){if(await fn()) return; await new Promise(r=>setTimeout(r,20));}throw Error('Timed out'); };
(async()=>{
 const html=await (await fetch(base+'/playlists')).text();
 const dom=new JSDOM(html,{url:base+'/playlists',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
 const w=dom.window, d=w.document, errors=[], queries=[]; w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async(url,opts)=>{
  if(String(url).startsWith('/api/search')) {
   queries.push(String(url));let u=new URL(url,base),q=u.searchParams.get('q');
   if(q==='slow'){await new Promise(r=>setTimeout(r,900));return {ok:true,json:async()=>({results:[{file_id:'slow',name:'Stale result'}],next_offset:''})};}
   if(q==='fast')return {ok:true,json:async()=>({results:[{file_id:u.searchParams.get('offset')==='1'?'page2':'page1',name:u.searchParams.get('offset')==='1'?'Second page':'First page',tg_thumb:'https://untrusted.invalid/image'}],next_offset:u.searchParams.get('offset')==='1'?'':'1'})};
  }
  return fetch(new URL(url,base),opts);
 };
 w.prompt=()=>'<img src=x onerror=alert(1)>'; w.confirm=()=>true;
 let played=[];w.inlinePlayerFileId='';w.openInlinePlayer=(id)=>{played.push(id);w.inlinePlayerFileId=id;d.querySelector('#inlinePlayer').hidden=false;};
 const script=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('let current=null, items=[]'));
 assert.ok(script);w.eval(script.textContent);d.dispatchEvent(new w.Event('DOMContentLoaded'));
 await wait(()=>d.querySelector('#plList').textContent.includes('No playlists'));
 d.querySelector('#plName').value='My <b>playlist</b>';
 d.querySelector('#plCreate').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await wait(()=>d.querySelector('#plTitle').textContent==='My <b>playlist</b>');
 assert.equal(d.querySelector('#plTitle b'),null);
 let input=d.querySelector('#plSearch');input.value='Aurora';input.dispatchEvent(new w.Event('input',{bubbles:true}));
 await wait(()=>d.querySelectorAll('.pl-hit').length===3);
 assert.ok(queries.some(q=>q.includes('group=0') && q.includes('mode=tg')));
  assert.equal(d.querySelectorAll('.pl-hit .pl-thumb img').length,3);
  assert.ok(d.querySelector('.pl-hit .pl-thumb img').getAttribute('src').startsWith('/api/thumb?'));
  const firstThumb=d.querySelector('.pl-hit .pl-thumb img');firstThumb.dispatchEvent(new w.Event('error'));assert.equal(firstThumb.parentNode,null);
 assert.ok([...d.querySelectorAll('.pl-hit')].every(row=>row.querySelector('button').textContent.includes('Add')));
 const add=()=>[...d.querySelectorAll('.pl-hit button')].find(b=>b.textContent.includes('Add')&&!b.disabled);
 add().click();await wait(()=>d.querySelectorAll('.pl-item').length===1&&d.querySelector('#plNotice').textContent==='Saved.');
 await wait(()=>[...d.querySelectorAll('.pl-hit button')].some(b=>b.textContent==='Added'));
 add().click();await wait(()=>d.querySelectorAll('.pl-item').length===2&&d.querySelector('#plNotice').textContent==='Saved.');
 let titles=()=>[...d.querySelectorAll('.pl-item strong')].map(x=>x.textContent);
 let firstTitles=titles();assert.notEqual(firstTitles[0],firstTitles[1]);
 d.querySelector('.pl-item:nth-child(2) button[aria-label^="Move"][aria-label$="up"]').click();
 await wait(()=>titles()[0]===firstTitles[1]);assert.deepEqual(titles(),firstTitles.reverse());
 d.querySelector('#plPlayAll').click(); assert.equal(played.length,1);
 const video=d.querySelector('#inlinePlayerVideo');video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);assert.notEqual(played[0],played[1]);
 video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,2);
 d.querySelector('#plPlayAll').click();d.querySelector('#plAutoplay').checked=false;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#plAutoplay').checked=true;d.querySelector('#inlinePlayer').hidden=true;video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 d.querySelector('#inlinePlayer').hidden=false;w.inlinePlayerFileId='unrelated';video.dispatchEvent(new w.Event('ended'));assert.equal(played.length,3);
 assert.equal(d.querySelector('#plRename'),null);
 d.querySelector('.pl-item .danger').click();await wait(()=>d.querySelectorAll('.pl-item').length===1);
 input.value='slow';input.dispatchEvent(new w.Event('input',{bubbles:true}));await new Promise(r=>setTimeout(r,450));
 input.value='fast';input.dispatchEvent(new w.Event('input',{bubbles:true}));await wait(()=>d.querySelector('#plResults').textContent.includes('First page'));
 d.querySelector('#plResults .pl-more').click();await wait(()=>d.querySelector('#plResults').textContent.includes('Second page'));
 await new Promise(r=>setTimeout(r,1000));assert.ok(!d.querySelector('#plResults').textContent.includes('Stale result'));
 assert.equal(d.querySelectorAll('#plResults .pl-thumb').length,2);assert.equal(d.querySelectorAll('#plResults .pl-thumb img').length,0);
 d.querySelector('#plDelete').click();await wait(()=>!d.querySelector('#plEmpty').hidden);assert.equal(d.querySelectorAll('.pl-choice').length,0);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Playlist DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
