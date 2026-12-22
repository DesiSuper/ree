// Run against tests/group_ui_fixture.py with jsdom installed (see tests/README.md).
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const base = process.env.ALL2_UI_URL || 'http://127.0.0.1:8765';
const wait = async fn => {
  for (let i=0; i<150; i++) { if (await fn()) return; await new Promise(r=>setTimeout(r,20)); }
  throw new Error('Timed out waiting for post editor');
};
(async()=>{
  const html = await (await fetch(base+'/admin/create_post')).text();
  const virtualConsole = new VirtualConsole();
  const dom = new JSDOM(html, {url:base+'/admin/create_post',runScripts:'outside-only',virtualConsole});
  const {window:w} = dom, doc=w.document;
  const errors=[]; w.addEventListener('error', e=>errors.push(e.message));
  w.HTMLElement.prototype.scrollIntoView=function(){};
  let submitted=null;
  w.fetch = async (url, options={})=>{
    if (options.method === 'POST') {
      submitted = Array.from(options.body.entries());
      // The post API is exercised separately by the Python integration test.
      return {ok:false,json:async()=>({success:false,error:'Fixture save response'})};
    }
    return fetch(new URL(url, base), options);
  };
  const editorScript = Array.from(doc.querySelectorAll('script')).find(s=>s.textContent.includes("var form=document.getElementById('postEditorForm')"));
  assert.ok(editorScript,'post editor script exists');
  w.eval(editorScript.textContent);
  const click=selector=>{const el=doc.querySelector(selector);assert.ok(el,selector);el.click();};
  const groupInput=doc.querySelector('#postGroupSearch');
  click('#postGroupBrowse');
  await wait(()=>!doc.querySelector('#postGroupResults').hidden && doc.querySelectorAll('#postGroupResults .post-hit').length>=2);
  let series=Array.from(doc.querySelectorAll('#postGroupResults .post-hit')).find(e=>e.textContent.includes('The Long Way Home'));
  assert.ok(series.textContent.includes('Series'));
  series.click();
  await wait(()=>doc.querySelectorAll('.selected-video').length===2);
  assert.equal(doc.querySelector('[name=title]').value,'The Long Way Home');
  const headings=()=>Array.from(doc.querySelectorAll('[name=video_heading]')).map(e=>e.value);
  const ids=()=>Array.from(doc.querySelectorAll('[name=video_id]')).map(e=>e.value);
  assert.deepEqual(headings(),['S01E01','S01E02']);
  assert.deepEqual(ids(),['s1','s2']);
  doc.querySelector('[name=title]').value='My custom title';
  doc.querySelector('[name=video_heading]').value='My custom heading';
  click('#postGroupBrowse');
  await wait(()=>!doc.querySelector('#postGroupResults').hidden && doc.querySelectorAll('#postGroupResults .post-hit').length>=2);
  series=Array.from(doc.querySelectorAll('#postGroupResults .post-hit')).find(e=>e.textContent.includes('The Long Way Home'));
  series.click();
  await wait(()=>doc.querySelector('#postGroupFeedback').textContent.includes('already selected'));
  assert.equal(doc.querySelectorAll('.selected-video').length,2);
  assert.equal(doc.querySelector('[name=video_heading]').value,'My custom heading');
  assert.equal(doc.querySelector('[name=title]').value,'My custom title');
  groupInput.value='#11';groupInput.dispatchEvent(new w.Event('input',{bubbles:true}));
  await wait(()=>!doc.querySelector('#postGroupResults').hidden && doc.querySelector('#postGroupResults').textContent.includes('Aurora Rising'));
  click('#postGroupResults .post-hit');
  await wait(()=>doc.querySelectorAll('.selected-video').length===5);
  assert.equal(doc.querySelector('[name=title]').value,'My custom title');
  assert.deepEqual(headings().slice(2),['Download Links','Download Links','Download Links']);
  doc.querySelectorAll('.selected-video [data-action=remove]')[1].click();
  assert.equal(doc.querySelectorAll('.selected-video').length,4);
  doc.querySelector('[name=description]').value='A description';
  doc.querySelector('#postEditorForm').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
  await wait(()=>submitted!==null && doc.querySelector('#postEditorError').textContent==='Fixture save response');
  assert.equal(submitted.filter(([k])=>k==='video_id').length,4);
  assert.ok(submitted.some(([k,v])=>k==='video_heading'&&v==='My custom heading'));
  assert.deepEqual(errors,[]);
  console.log('Post group editor DOM integration passed');
  dom.window.close();
})().catch(e=>{console.error(e);process.exitCode=1;});
