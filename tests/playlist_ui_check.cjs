// Start tests/group_ui_fixture.py, then run with jsdom available on NODE_PATH.
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
const wait = async fn => { for(let i=0;i<800;i++){if(await fn()) return; await new Promise(r=>setTimeout(r,20));}throw Error('Timed out'); };
(async()=>{
 const html=await (await fetch(base+'/playlists')).text();
 const dom=new JSDOM(html,{url:base+'/playlists',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
 const w=dom.window, d=w.document, errors=[], queries=[]; w.addEventListener('error',e=>errors.push(e.message));
 w.fetch=async(url,opts)=>fetch(new URL(url,base),opts);
 w.confirm=()=>true;
 let played=[];w.inlinePlayerFileId='';w.openInlinePlayer=(id)=>{played.push(id);w.inlinePlayerFileId=id;d.querySelector('#inlinePlayer').hidden=false;};
 const script=[...d.querySelectorAll('script')].find(s=>s.textContent.includes('let current=null, items=[]'));
 assert.ok(script);w.eval(script.textContent);d.dispatchEvent(new w.Event('DOMContentLoaded'));
 await wait(()=>d.querySelector('#plList').textContent.includes('No playlists'));
 d.querySelector('#plName').value='My <b>playlist</b>';
 d.querySelector('#plCreate').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await wait(()=>d.querySelector('#plTitle').textContent==='My <b>playlist</b>');
 assert.equal(d.querySelector('#plTitle b'),null);
 assert.equal(d.querySelector('#plSearch'),null);assert.equal(d.querySelector('#plRename'),null);
 // The playlist page no longer adds videos. Seed via the thumbnail's underlying API.
 const list=await (await fetch(base+'/api/playlists')).json(), playlist=list.playlists[0];
 for(const [fid,version] of [['a1',1],['a2',2]]){
  const r=await fetch(base+'/api/playlists/'+playlist.id,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'add',file_id:fid,version})});assert.equal(r.status,200);
 }
 d.querySelector('.pl-choice').click();await wait(()=>d.querySelectorAll('.pl-item').length===2);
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
 d.querySelector('.pl-item .danger').click();await wait(()=>d.querySelectorAll('.pl-item').length===1);
 d.querySelector('#plDelete').click();await wait(()=>!d.querySelector('#plEmpty').hidden);assert.equal(d.querySelectorAll('.pl-choice').length,0);
 assert.deepEqual(errors,[]);dom.window.close();console.log('Playlist DOM integration passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
