"""Admin review screen for publishing posts from saved groups."""


def build_bulk_post_editor():
    return r'''<style>
.bulk-wrap{max-width:1000px;margin:auto;padding:24px 16px 65px}.bulk-card{background:var(--bg2);border:1px solid var(--border);border-radius:14px;padding:18px;margin:14px 0}.bulk-wrap h1{font-size:24px}.bulk-wrap p,.bulk-muted{font-size:13px;line-height:1.5;color:var(--muted)}.bulk-bar{display:flex;flex-wrap:wrap;gap:9px;align-items:center}.bulk-btn{background:var(--bg3);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:10px 13px;font:inherit;font-weight:800;cursor:pointer}.bulk-btn.primary{background:var(--accent);color:#fff;border-color:var(--accent)}.bulk-btn:disabled{opacity:.5;cursor:not-allowed}.bulk-field{display:flex;flex-direction:column;gap:6px;font-size:12px;font-weight:700;min-width:0;margin:9px 0}.bulk-input{box-sizing:border-box;width:100%;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:10px;font:inherit;font-size:14px}.bulk-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(140px,.6fr);gap:10px}.bulk-row{border:1px solid var(--border);border-radius:12px;padding:14px;margin:10px 0;background:var(--bg2)}.bulk-row-title{display:flex;align-items:flex-start;gap:10px;overflow-wrap:anywhere}.bulk-row-title input{margin-top:4px}.bulk-row h3{font-size:15px;margin:0}.bulk-row .bulk-muted{margin:5px 0}.bulk-status{font-size:12px;line-height:1.4;overflow-wrap:anywhere}.bulk-preview{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto}.bulk-wrap fieldset{border:0;padding:0;margin:0;min-width:0}.bulk-alert{padding:11px;border:1px solid var(--border);border-radius:8px;color:var(--text);overflow-wrap:anywhere}.bulk-alert:empty{display:none}@media(max-width:550px){.bulk-grid{grid-template-columns:1fr}.bulk-wrap{padding:16px 12px 50px}}
</style>
<main class="bulk-wrap"><a class="back-pill-btn" href="/posts">← Back to posts</a><h1>Posts from groups</h1>
<p>Load existing groups, review them and publish. Category and description will be left empty for admins to fill later. No posts are created until you confirm.</p>
<p>Files and labels are copied when published, not kept in sync. Posts previously created by this tool are skipped. Older manually created posts cannot be detected automatically; check for duplicates first.</p>
<div id="bulkNotice" class="bulk-alert" role="status" aria-live="polite"></div>
<fieldset id="bulkControls"><section class="bulk-card"><h2>1. Load groups</h2><div class="bulk-bar"><button id="bulkLoad" type="button" class="bulk-btn">Load next 50</button><button id="bulkLoadAll" type="button" class="bulk-btn">Load all groups</button><button id="bulkSelect" type="button" class="bulk-btn">Select all loaded</button><button id="bulkClear" type="button" class="bulk-btn">Clear selection</button></div><p id="bulkCount">No groups loaded.</p></section>
<section class="bulk-card"><h2>2. Review groups</h2><p>Open Preview to check episode and quality labels. Missing files or changed groups will be skipped for manual review.</p><div id="bulkRows"></div></section>
<section class="bulk-card"><h2>3. Publish</h2><p>Selected groups with a title will be submitted without category or description. Publication runs in small batches; keep this page open.</p><button id="bulkPublish" type="button" class="bulk-btn primary">Review and publish selected</button> <a href="/posts">View posts</a></section></fieldset>
<button id="bulkStop" type="button" class="bulk-btn" hidden>Stop after current batch</button></main>
<script>
(function(){
 const $=id=>document.getElementById(id), rows=$('bulkRows'), notice=$('bulkNotice'), controls=$('bulkControls');
 let cursor='', done=false, loading=false, publishing=false, stopped=false, count=0;
 function report(text){notice.textContent=text;}
 function update(){let cards=Array.from(rows.querySelectorAll('.bulk-row')), chosen=cards.filter(c=>c.querySelector('.bulk-check:checked')).length;
   $('bulkCount').textContent=cards.length+' groups loaded · '+chosen+' selected'+(done?' · all groups loaded':'');$('bulkLoad').disabled=loading||done;$('bulkLoadAll').disabled=loading||done;}
 function field(label,tag,klass,value){let wrap=document.createElement('label');wrap.className='bulk-field';wrap.textContent=label;let el=document.createElement(tag);el.className='bulk-input '+klass;if(value)el.value=value;wrap.appendChild(el);return [wrap,el];}
 function addGroup(group){
   let card=document.createElement('article');card.className='bulk-row';card.dataset.id=group.id;card.dataset.signature=group.signature;
   let top=document.createElement('div');top.className='bulk-row-title';let check=document.createElement('input');check.type='checkbox';check.className='bulk-check';check.checked=!group.published&&!group.conflict;check.disabled=!!(group.published||group.conflict);check.setAttribute('aria-label','Select '+(group.name||('group '+group.id)));check.addEventListener('change',update);
   let detail=document.createElement('div'), heading=document.createElement('h3');heading.textContent=group.name||'Untitled group';let info=document.createElement('p');info.className='bulk-muted';info.textContent='#'+group.id+' · '+(group.type==='series'?'Series':'Quality')+' · '+group.count+' files'+(group.published?' · Already published by this tool':group.conflict?' · ID conflict, review manually':'');detail.append(heading,info);top.append(check,detail);card.append(top);
   let [titleWrap,title]=field('Post title','input','bulk-title',group.name||('Group #'+group.id));title.maxLength=250;card.append(titleWrap);
   let previewButton=document.createElement('button');previewButton.type='button';previewButton.className='bulk-btn';previewButton.textContent='Preview files';let preview=document.createElement('p');preview.className='bulk-muted bulk-preview';preview.hidden=true;
   previewButton.addEventListener('click',async()=>{if(!preview.hidden){preview.hidden=true;return;}preview.hidden=false;preview.textContent='Loading…';previewButton.disabled=true;try{let r=await fetch('/api/post/group?id='+encodeURIComponent(group.id),{cache:'no-store'}),d=await r.json();if(!r.ok||d.error)throw Error(d.error||'Could not load files.');preview.textContent=(d.videos||[]).map(v=>v.heading+' · '+v.label+' — '+v.name).join('\n')||'No available files.';if(d.missing)preview.textContent+='\n⚠ '+d.missing+' missing files; this group cannot be published.';}catch(e){preview.textContent=e.message||'Could not load files.';}finally{previewButton.disabled=false;}});
   let status=document.createElement('p');status.className='bulk-status';status.setAttribute('aria-live','polite');card.append(previewButton,preview,status);if(check.disabled)title.disabled=true;rows.appendChild(card);
 }
 async function loadOne(){if(done)return;let response=await fetch('/api/post/bulk/groups?after='+encodeURIComponent(cursor),{cache:'no-store'}),data=await response.json();if(!response.ok||data.error)throw Error(data.error||'Could not load groups.');(data.groups||[]).forEach(addGroup);count+=(data.groups||[]).length;cursor=data.next||'';done=!cursor;update();}
 async function load(all){if(loading||done)return;loading=true;update();try{do{await loadOne();report('Loaded '+count+' groups. No posts have been published.');}while(all&&!done);}catch(e){report(e.message||'Loading failed. Retry to continue.');}finally{loading=false;update();}}
 $('bulkLoad').addEventListener('click',()=>load(false));$('bulkLoadAll').addEventListener('click',()=>load(true));
 $('bulkSelect').addEventListener('click',()=>{rows.querySelectorAll('.bulk-check:not(:disabled)').forEach(c=>c.checked=true);update();});$('bulkClear').addEventListener('click',()=>{rows.querySelectorAll('.bulk-check').forEach(c=>c.checked=false);update();});
 $('bulkStop').addEventListener('click',()=>{stopped=true;report('Stopping after the current batch.');});
 $('bulkPublish').addEventListener('click',async()=>{
   if(publishing||loading)return;let selected=Array.from(rows.querySelectorAll('.bulk-check:checked')).map(c=>c.closest('.bulk-row'));
   if(!selected.length){report('Select at least one group.');return;}
   let items=selected.map(c=>({id:c.dataset.id,signature:c.dataset.signature,title:c.querySelector('.bulk-title').value.trim()}));
   let invalid=items.findIndex(i=>!i.title||Array.from(i.title).length>250);if(invalid>=0){let item=items[invalid];report(!item.title?'Enter a title for group #'+item.id+'.':'The title for group #'+item.id+' exceeds 250 characters. Shorten it before publishing.');selected[invalid].scrollIntoView({block:'center'});return;}
   if(!window.confirm('Publish '+items.length+' posts now without category or description? Admins can add them later.'))return;
   publishing=true;stopped=false;controls.disabled=true;$('bulkStop').hidden=false;let created=0,exists=0,failed=0,processed=0;
   try{for(let start=0;start<items.length&&!stopped;start+=25){let chunk=items.slice(start,start+25), controller=new AbortController(), timer=setTimeout(()=>controller.abort(),60000),response,data;
     try{response=await fetch('/api/post/bulk/publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({groups:chunk}),signal:controller.signal});data=await response.json();if(!response.ok||data.error)throw Error(data.error||'Batch failed.');}finally{clearTimeout(timer);}
     if(!Array.isArray(data.results)||data.results.length!==chunk.length||chunk.some((item,i)=>!data.results[i]||data.results[i].id!==item.id))throw Error('Unexpected response. Check posts before retrying.');
     data.results.forEach(result=>{let card=selected.find(c=>c.dataset.id===result.id),status=card.querySelector('.bulk-status'),check=card.querySelector('.bulk-check');if(result.status==='created'||result.status==='exists'){if(result.status==='created')created++;else exists++;check.checked=false;check.disabled=true;status.textContent=result.status==='created'?'Published':'Already published';let link=document.createElement('a');link.href='/post/'+encodeURIComponent(result.post_id);link.textContent=' · View post';status.appendChild(link);}else{failed++;status.textContent=result.error||'Failed; retry this group.';}});processed+=chunk.length;report('Processed '+processed+'/'+items.length+' · Published '+created+' · Already published '+exists+' · Need review '+failed+'.');update();}
     if(stopped)report('Stopped after '+processed+' of '+items.length+'. Published '+created+'; remaining groups are still selected.');
   }catch(e){report('Stopped after '+processed+' of '+items.length+': '+(e.name==='AbortError'?'request timed out':e.message)+'. Some posts in the last batch may have been created; retry is safe for posts made by this tool.');}
   finally{controls.disabled=false;$('bulkStop').hidden=true;publishing=false;update();}
 });
 update();
})();
</script>'''
