"""Playlist interface; files are added one at a time from the existing library."""


def playlist_page_body(default_mode='tg'):
    return r'''<style>
.pl-page{max-width:1360px;margin:0 auto;padding:22px clamp(14px,3vw,36px) 60px}
.pl-page *{box-sizing:border-box}
.pl-side-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-bottom:15px;border-bottom:1px solid var(--border)}
.pl-side-head h1{margin:0;color:var(--text);font-size:21px;font-weight:900;letter-spacing:-.4px;line-height:1.2}
.pl-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:36px;padding:8px 11px;border:1px solid var(--border);border-radius:8px;background:var(--bg3);color:var(--text);font:inherit;font-size:12px;font-weight:800;white-space:nowrap;cursor:pointer;transition:background .15s,border-color .15s}
.pl-btn:hover:not(:disabled){border-color:var(--accent)}.pl-btn.primary{border-color:var(--accent);background:var(--accent);color:#fff}.pl-btn.primary:hover:not(:disabled){background:var(--accent-hover)}.pl-btn.danger{color:#e36972;background:transparent}.light .pl-btn.danger{color:#ad1f2c}.pl-btn:disabled{opacity:.42;cursor:not-allowed}
.pl-btn:focus-visible,.pl-choice:focus-visible,.pl-title-toggle:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.pl-create{margin-top:13px;padding:12px;border:1px solid var(--border);border-radius:10px;background:var(--bg3)}
.pl-create[hidden],.pl-empty[hidden],.pl-results[hidden],#plDetail[hidden],.pl-more[hidden]{display:none!important}
.pl-create label{display:block;margin-bottom:7px;color:var(--text);font-size:12px;font-weight:800}.pl-create-actions{display:flex;gap:7px;margin-top:9px}.pl-create-actions .primary{flex:1}.pl-hint,.pl-muted{margin:0;color:var(--muted);font-size:11px;line-height:1.5}.pl-create .pl-hint{margin-top:8px}
.pl-input{min-width:0;width:100%;padding:10px 11px;border:1px solid var(--border);border-radius:8px;background:var(--bg);color:var(--text);font:inherit;font-size:13px;outline:none}.pl-input::placeholder{color:var(--muted)}.pl-input:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(229,9,20,.1)}
.pl-grid{display:grid;grid-template-columns:minmax(0,1fr);align-items:start;gap:12px;margin-top:16px}
.pl-list{display:contents}.pl-list-empty{grid-column:1/-1;margin:0;padding:20px 4px;color:var(--muted);font-size:13px;line-height:1.5}
.pl-entry{min-width:0}.pl-entry.active{display:none}
.pl-choice{display:block;width:100%;padding:0;overflow:hidden;text-align:left;border:1px solid var(--border);border-radius:10px;background:var(--card);color:var(--text);font:inherit;cursor:pointer;box-shadow:0 4px 10px rgba(0,0,0,.16);transition:border-color .18s,transform .18s}
.pl-choice:hover{border-color:var(--accent);transform:translateY(-3px)}.pl-choice:disabled{opacity:.6;cursor:wait}
.pl-cover{position:relative;display:grid;place-items:center;width:100%;aspect-ratio:16/9;overflow:hidden;background:var(--bg3);color:var(--muted)}
.pl-cover img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.pl-choice-icon svg,.pl-search-icon svg{display:block;width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}.pl-search-icon svg{width:16px;height:16px}
.pl-cover-count{position:absolute;right:8px;bottom:8px;display:flex;align-items:center;gap:5px;padding:5px 7px;border-radius:6px;background:rgba(0,0,0,.76);color:#fff;font-size:10px;font-weight:800;line-height:1}.pl-cover-count svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.pl-choice-copy{display:block;padding:11px 12px 12px;min-width:0}.pl-choice-name{display:-webkit-box;overflow:hidden;-webkit-line-clamp:2;-webkit-box-orient:vertical;color:var(--text);font-size:13px;font-weight:700;line-height:1.45;overflow-wrap:anywhere}.pl-choice-meta{display:block;margin-top:5px;color:var(--muted);font-size:11px;font-weight:600}.pl-more{display:flex;margin:16px auto 0}
.pl-state{margin-bottom:12px;padding:10px 13px;border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:8px;background:var(--bg2);color:var(--text);font-size:12px;line-height:1.5;overflow-wrap:anywhere}.pl-state:empty{display:none}
.pl-empty{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.pl-detail{grid-column:1/-1;min-width:0;padding:20px;scroll-margin-top:84px;border:1px solid var(--accent);border-radius:10px;background:var(--card)}.pl-detail-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;padding-bottom:17px;border-bottom:1px solid var(--border)}.pl-detail-copy{min-width:0}.pl-detail-copy h2{margin:0 0 5px;font-size:20px;line-height:1.3}.pl-title-toggle{padding:0;border:0;background:none;color:var(--text);font:inherit;font-weight:900;text-align:left;overflow-wrap:anywhere;cursor:pointer}.pl-title-toggle:hover{color:var(--accent)}.pl-detail-hint{margin-left:6px;color:var(--muted);font-size:12px}.pl-detail-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.pl-section{margin-top:20px}.pl-section-heading h3{margin:0;color:var(--text);font-size:14px;font-weight:900}.pl-search-wrap{position:relative;display:flex;align-items:center;margin-top:9px}.pl-search-icon{position:absolute;left:12px;color:var(--muted);pointer-events:none}.pl-search-wrap .pl-input{padding-left:37px;background:var(--bg3)}
.pl-results{overflow:auto;max-height:360px;margin-top:8px;border:1px solid var(--border);border-radius:9px;background:var(--bg)}.pl-hit{display:flex;align-items:center;gap:10px;padding:10px;border-bottom:1px solid var(--border)}.pl-hit:last-child{border-bottom:0}.pl-thumb{position:relative;display:grid;place-items:center;flex:none;width:90px;aspect-ratio:16/9;overflow:hidden;border-radius:6px;background:var(--bg3);color:var(--muted);font-size:18px}.pl-thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.pl-copy{flex:1;min-width:0}.pl-copy strong{display:block;color:var(--text);font-size:12px;overflow-wrap:anywhere}.pl-copy small{display:block;margin-top:4px;color:var(--muted);font-size:10px}
.pl-toolbar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}.pl-toolbar-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}.pl-video-mode,.pl-toggle{display:flex;align-items:center;gap:6px;color:var(--muted);font-size:11px;font-weight:700}.pl-video-mode select{min-height:34px;padding:6px 8px}.pl-toggle{padding:8px 9px;border:1px solid var(--border);border-radius:8px;cursor:pointer}.pl-toggle input{accent-color:var(--accent)}
.pl-videos{display:grid;grid-template-columns:1fr;gap:9px;margin:10px 0 0}.pl-videos .poster-top{flex-wrap:wrap;align-content:flex-start}.pl-videos .btn-edit:disabled,.pl-videos .btn-del:disabled{opacity:.4;cursor:not-allowed}.pl-videos .pl-placeholder{grid-column:1/-1}.pl-placeholder{padding:22px 10px;color:var(--muted);font-size:12px;line-height:1.5;text-align:center}.pl-unavailable .fc-body{gap:7px}.pl-unavailable-actions{display:flex;gap:5px;flex-wrap:wrap}.pl-unavailable-actions .pl-btn{flex:1}
@media(min-width:600px){.pl-videos{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:768px){.pl-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(min-width:1100px){.pl-videos{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:700px){.pl-page{padding:14px 12px 45px}.pl-grid{gap:12px;margin-top:14px}.pl-detail{padding:15px}.pl-detail-head{flex-wrap:wrap}.pl-thumb{width:78px}}
@media(max-width:440px){.pl-detail-head{gap:10px}.pl-detail-actions{width:100%}.pl-detail-actions .primary{flex:1}.pl-thumb{width:70px}.pl-hit .pl-btn{padding:7px}.pl-toolbar-actions{width:100%;justify-content:space-between}}
@media(prefers-reduced-motion:reduce){.pl-page *{transition:none!important}}
</style>
<main class="pl-page">
 <div class="pl-side-head"><h1>Playlists</h1><button type="button" id="plCreateToggle" class="pl-btn primary" aria-expanded="false" aria-controls="plCreate">＋ New playlist</button></div>
 <form id="plCreate" class="pl-create" hidden><label for="plName">Playlist name</label><input id="plName" class="pl-input" maxlength="120" placeholder="Enter a name" required><p class="pl-hint">The name cannot be changed later.</p><div class="pl-create-actions"><button type="submit" id="plCreateSubmit" class="pl-btn primary">Create</button><button type="button" id="plCreateCancel" class="pl-btn">Cancel</button></div></form>
 <div id="plNotice" class="pl-state" role="status" aria-live="polite"></div>
 <div class="pl-grid" aria-label="Your playlists">
  <div id="plList" class="pl-list"><p class="pl-list-empty">Loading…</p></div>
  <div id="plDetail" class="pl-detail" hidden>
    <div class="pl-detail-head"><div class="pl-detail-copy"><h2><button type="button" id="plTitle" class="pl-title-toggle" aria-expanded="true" aria-controls="plDetail">Playlist</button><span class="pl-detail-hint" aria-hidden="true">⌃</span></h2><p id="plMeta" class="pl-muted"></p></div><div class="pl-detail-actions"><button type="button" id="plPlayAll" class="pl-btn primary">▶ Play all</button><button type="button" id="plDelete" class="pl-btn danger">Delete</button></div></div>
    <section class="pl-section" aria-labelledby="plAddHeading"><div class="pl-section-heading"><h3 id="plAddHeading">Add videos</h3></div><div class="pl-search-wrap"><span class="pl-search-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m16 16 4 4"/></svg></span><input id="plSearch" class="pl-input" type="search" autocomplete="off" placeholder="Search videos..." aria-label="Search library videos"></div><div id="plResults" class="pl-results" hidden></div></section>
    <section class="pl-section" aria-labelledby="plQueueHeading"><div class="pl-toolbar"><div class="pl-section-heading"><h3 id="plQueueHeading">Videos</h3></div><div class="pl-toolbar-actions"><label class="pl-video-mode" for="plView">View <select id="plView" class="pl-btn"><option value="tg">Poster</option><option value="none">Text</option></select></label><label class="pl-toggle"><input type="checkbox" id="plAutoplay" checked> Play next</label></div></div><div id="plVideos" class="pl-videos res-grid"></div></section>
   </div>
 </div>
 <div id="plEmpty" class="pl-empty">Select a playlist to see its videos.</div>
 <button type="button" id="plMore" class="pl-btn pl-more" hidden>Load more</button>
</main>
<script>
(function(){
 const $=id=>document.getElementById(id), list=$('plList'), results=$('plResults'), search=$('plSearch');
 let current=null, items=[], listed=[], next=null, busy=false, expanded=false, viewMode=MediaView.media('__DEFAULT_MEDIA_MODE__'), searchToken=0, searchTimer=null, searchOffset='', searchQuery='', activePlayback=null;
 function report(msg){$('plNotice').textContent=msg||'';}
 function reveal(element,block){if(!element||typeof element.scrollIntoView!=='function')return;let reduced=typeof window.matchMedia==='function'&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;element.scrollIntoView({behavior:reduced?'auto':'smooth',block:block});}
 async function api(url,options){let r=await fetch(url,Object.assign({cache:'no-store'},options||{}));let d=await r.json().catch(()=>({}));if(!r.ok||d.error){let e=new Error(d.error||'Request failed. Please retry.');e.status=r.status;throw e;}return d;}
 function button(label,callback,classes){let b=document.createElement('button');b.type='button';b.className='pl-btn'+(classes?' '+classes:'');b.textContent=label;b.disabled=busy;b.addEventListener('click',callback);return b;}
 function renderList(){
   list.replaceChildren();
   if(!listed.length){let p=document.createElement('p');p.className='pl-list-empty';p.textContent='No playlists yet. Select New playlist to create one.';list.appendChild(p);}
   let selected=-1;
   listed.forEach((p,index)=>{
     let active=!!(expanded&&current&&current.id===p.id);if(active)selected=index;
     let entry=document.createElement('div');entry.className='pl-entry'+(active?' active':'');entry.dataset.playlistId=p.id;entry.style.order=String(index*2);
     let b=document.createElement('button');b.type='button';b.className='pl-choice';b.disabled=busy;b.setAttribute('aria-expanded',active?'true':'false');b.setAttribute('aria-controls','plDetail');
     let cover=document.createElement('span');cover.className='pl-cover';
     let icon=document.createElement('span');icon.className='pl-choice-icon';icon.setAttribute('aria-hidden','true');
     icon.innerHTML='<svg viewBox="0 0 24 24"><path d="M4 6h11M4 11h11M4 16h7"/><path d="m16 14 4 2.5-4 2.5z"/></svg>';cover.appendChild(icon);
     if(typeof p.cover==='string'&&p.cover.startsWith('/api/thumb?')){let img=document.createElement('img');img.alt='';img.loading='lazy';img.decoding='async';img.addEventListener('error',()=>img.remove());img.src=p.cover;cover.appendChild(img);}
     let badge=document.createElement('span');badge.className='pl-cover-count';badge.setAttribute('aria-hidden','true');badge.innerHTML='<svg viewBox="0 0 24 24"><path d="M4 6h11M4 11h11M4 16h7"/><path d="m16 14 4 2.5-4 2.5z"/></svg>';let number=document.createElement('span');number.textContent=String(p.count);badge.appendChild(number);cover.appendChild(badge);
     let copy=document.createElement('span');copy.className='pl-choice-copy';let name=document.createElement('span');name.className='pl-choice-name';name.textContent=p.name;
     let count=document.createElement('small');count.className='pl-choice-meta';count.textContent=p.count+(p.count===1?' video':' videos');copy.append(name,count);
     b.append(cover,copy);b.addEventListener('click',()=>openPlaylist(p.id));entry.appendChild(b);list.appendChild(entry);
   });
   $('plDetail').style.order=String(selected<0?-1:selected*2+1);
   $('plMore').hidden=next===null;$('plMore').disabled=busy;
 }
 async function loadList(append){let offset=append?next:0;if(offset===null)return;let data=await api('/api/playlists?offset='+encodeURIComponent(offset));listed=append?listed.concat(data.playlists.filter(p=>!listed.some(old=>old.id===p.id))):data.playlists;next=data.next_offset;renderList();}
 function paintDetail(){
   $('plEmpty').hidden=!!(current&&expanded);$('plDetail').hidden=!(current&&expanded);renderList();
   $('plDelete').disabled=busy;search.disabled=busy;$('plCreateToggle').disabled=busy;$('plCreateSubmit').disabled=busy;$('plCreateCancel').disabled=busy;$('plName').disabled=busy;
   if(busy)results.querySelectorAll('button').forEach(b=>b.disabled=true);
   if(!current||!expanded)return;
   $('plTitle').textContent=current.name;$('plTitle').setAttribute('aria-label','Close playlist '+current.name);$('plMeta').textContent=items.length+' / 500 videos · Shared with admins';$('plPlayAll').disabled=busy||!items.some(x=>x.available);
   let videos=$('plVideos');videos.replaceChildren();$('plView').value=viewMode;videos.classList.toggle('mode-none',viewMode==='none');if(!items.length){let p=document.createElement('div');p.className='pl-placeholder';p.textContent='No videos yet. Search above to add one.';videos.appendChild(p);return;}
   items.forEach((item,index)=>{
     if(!item.available){let card=document.createElement('div');card.className='file-card pl-unavailable';let body=document.createElement('div');body.className='fc-body';let title=document.createElement('strong');title.textContent='Unavailable video';let note=document.createElement('small');note.className='pl-muted';note.textContent='No longer in library — remove or restore it.';let actions=document.createElement('div');actions.className='pl-unavailable-actions';let up=button('↑',()=>move(index,-1)),down=button('↓',()=>move(index,1)),remove=button('Remove',()=>mutate({action:'remove',file_id:item.file_id}),'danger');up.disabled=busy||index===0;down.disabled=busy||index===items.length-1;up.setAttribute('aria-label','Move unavailable video up');down.setAttribute('aria-label','Move unavailable video down');actions.append(up,down,remove);body.append(title,note,actions);card.appendChild(body);videos.appendChild(card);return;}
     let disabled=busy?' disabled':'';
     let actions='<button type="button" class="btn-edit" data-pl-action="up" onclick="playlistCardAction(this,event)"'+(busy||index===0?' disabled':'')+'>↑</button>'+
       '<button type="button" class="btn-edit" data-pl-action="down" onclick="playlistCardAction(this,event)"'+(busy||index===items.length-1?' disabled':'')+'>↓</button>'+
       '<button type="button" class="btn-del" data-pl-action="remove" onclick="playlistCardAction(this,event)"'+disabled+'>Remove</button>';
     let holder=document.createElement('div');holder.innerHTML=renderMediaFile(item,viewMode,{nested:true,admin:true,actions:actions,play:"playlistCardPlay(this.closest('.file-card'))"});let card=holder.firstElementChild;
     card.querySelectorAll('[data-pl-action="up"]').forEach(b=>b.setAttribute('aria-label','Move '+item.name+' up'));
     card.querySelectorAll('[data-pl-action="down"]').forEach(b=>b.setAttribute('aria-label','Move '+item.name+' down'));
     videos.appendChild(card);
   });
 }
 function closePlaylist(){if(busy||!expanded)return;let id=current&&current.id;expanded=false;clearTimeout(searchTimer);++searchToken;results.hidden=true;paintDetail();let entry=Array.from(list.querySelectorAll('.pl-entry')).find(el=>el.dataset.playlistId===id);let choice=entry&&entry.querySelector('.pl-choice');if(choice)choice.focus();}
 async function openPlaylist(id){if(busy)return;if(current&&current.id===id&&expanded){closePlaylist();return;}let same=current&&current.id===id,opened=false,focusTitle=!!(document.activeElement&&document.activeElement.classList.contains('pl-choice'));busy=true;if(!same)activePlayback=null;clearTimeout(searchTimer);search.value='';results.hidden=true;++searchToken;renderList();try{let data=await api('/api/playlists/'+encodeURIComponent(id));current=data.playlist;items=data.items;expanded=true;opened=true;report('');}catch(e){report(e.message);}finally{busy=false;paintDetail();if(opened&&focusTitle)$('plTitle').focus({preventScroll:true});if(opened&&typeof window.matchMedia==='function'&&window.matchMedia('(max-width: 700px)').matches)reveal($('plDetail'),'start');}}
 window.playlistCardPlay=function(card){if(card&&!busy)playFrom(card.dataset.fid);};
 window.playlistCardAction=function(button,event){if(event)event.stopPropagation();if(busy)return;let card=button.closest('.file-card'),index=card&&items.findIndex(i=>i.file_id===card.dataset.fid);if(index==null||index<0)return;let action=button.dataset.plAction;if(action==='up')move(index,-1);else if(action==='down')move(index,1);else if(action==='remove')mutate({action:'remove',file_id:card.dataset.fid});};
 $('plTitle').addEventListener('click',closePlaylist);
 function setCreateOpen(open){$('plCreate').hidden=!open;$('plCreateToggle').setAttribute('aria-expanded',open?'true':'false');if(open)$('plName').focus();}
 $('plCreateToggle').addEventListener('click',()=>{if(!busy)setCreateOpen($('plCreate').hidden);});
 $('plCreateCancel').addEventListener('click',()=>{if(!busy){setCreateOpen(false);$('plCreateToggle').focus();}});
 $('plView').addEventListener('change',()=>{viewMode=$('plView').value==='none'?'none':'tg';MediaView.set(viewMode);paintDetail();});
 MediaView.subscribe(value=>{let mode=value==='text'?'none':'tg';if(mode!==viewMode){viewMode=mode;paintDetail();}});
 async function refresh(id){let data=await api('/api/playlists/'+encodeURIComponent(id));current=data.playlist;items=data.items;await loadList(false);paintDetail();}
 async function mutate(change){if(!current||busy)return;let id=current.id;busy=true;paintDetail();try{await api('/api/playlists/'+encodeURIComponent(id),{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.assign({version:current.version},change))});await refresh(id);report('Saved.');}catch(e){report(e.message);if(e.status===409){try{await refresh(id);}catch(_){} }}finally{busy=false;paintDetail();if(!results.hidden&&search.value.trim().length>=2)findVideos(false);}}
 function move(index,delta){let order=items.map(x=>x.file_id),target=index+delta;if(target<0||target>=order.length)return;[order[index],order[target]]=[order[target],order[index]];mutate({action:'reorder',file_ids:order});}
 function playFrom(id){let item=items.find(x=>x.file_id===id);if(!item||!item.available)return;activePlayback={playlist:current.id,file:id};openInlinePlayer(id,item.name);}
 $('plPlayAll').addEventListener('click',()=>{let first=items.find(x=>x.available);if(first)playFrom(first.file_id);});
 document.addEventListener('DOMContentLoaded',()=>{let video=$('inlinePlayerVideo');if(!video)return;video.addEventListener('ended',()=>{let modal=$('inlinePlayer');if(!$('plAutoplay').checked||!activePlayback||!current||activePlayback.playlist!==current.id||!modal||modal.hidden||typeof inlinePlayerFileId==='undefined'||inlinePlayerFileId!==activePlayback.file)return;let index=items.findIndex(x=>x.file_id===activePlayback.file),following=items[index+1];if(index<0||!following){activePlayback=null;return;}if(!following.available){activePlayback=null;report('The next video is unavailable. Restore or remove it to continue.');return;}playFrom(following.file_id);});});
 $('plCreate').addEventListener('submit',async e=>{e.preventDefault();if(busy)return;let name=$('plName').value.trim();if(!name){report('Enter a playlist name.');return;}busy=true;paintDetail();try{let data=await api('/api/playlists',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});$('plName').value='';setCreateOpen(false);await loadList(false);busy=false;await openPlaylist(data.playlist.id);report('Playlist created.');}catch(error){report(error.message);}finally{busy=false;paintDetail();}});
 $('plDelete').addEventListener('click',async()=>{if(!current||busy||!window.confirm('Delete this playlist? Videos in the library will not be deleted.'))return;let id=current.id,version=current.version;busy=true;try{await api('/api/playlists/'+encodeURIComponent(id),{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({version})});current=null;items=[];expanded=false;activePlayback=null;clearTimeout(searchTimer);++searchToken;results.hidden=true;await loadList(false);report('Playlist deleted. Library videos were not deleted.');}catch(e){report(e.message);if(e.status===409){try{await refresh(id);}catch(_){}}}finally{busy=false;paintDetail();}});
 $('plMore').addEventListener('click',async()=>{if(busy)return;busy=true;try{await loadList(true);}catch(e){report(e.message);}finally{busy=false;paintDetail();}});
 function message(text){results.replaceChildren();let p=document.createElement('div');p.className='pl-placeholder';p.textContent=text;results.appendChild(p);results.hidden=false;}
 async function findVideos(more){let q=search.value.trim();if(!current||q.length<2){++searchToken;results.hidden=true;return;}if(!more||q!==searchQuery){searchQuery=q;searchOffset='';more=false;}let token=++searchToken,id=current.id;if(!more)message('Searching…');try{let data=await api('/api/search?q='+encodeURIComponent(q)+'&mode=tg&group=0&offset='+encodeURIComponent(more?searchOffset:0));if(token!==searchToken||!current||current.id!==id)return;if(!more)results.replaceChildren();else{let old=results.querySelector('.pl-more');if(old)old.remove();}let files=data.results||[];if(!more&&!files.length){message('No matching videos found.');return;}files.forEach(file=>{let row=document.createElement('div');row.className='pl-hit';let thumb=document.createElement('div');thumb.className='pl-thumb';thumb.setAttribute('aria-hidden','true');thumb.textContent='▶';if(typeof file.tg_thumb==='string'&&file.tg_thumb.startsWith('/api/thumb?')){let img=document.createElement('img');img.alt='';img.loading='lazy';img.addEventListener('error',()=>img.remove());img.src=file.tg_thumb;thumb.appendChild(img);}let copy=document.createElement('div');copy.className='pl-copy';let title=document.createElement('strong');title.textContent=file.name||'Untitled video';let meta=document.createElement('small');meta.textContent=[file.res,file.duration,file.size].filter(Boolean).join(' · ');copy.append(title,meta);let exists=items.some(x=>x.file_id===file.file_id);let add=button(exists?'Added':'＋ Add',()=>mutate({action:'add',file_id:file.file_id}),'primary');add.disabled=busy||exists;row.append(thumb,copy,add);results.appendChild(row);});searchOffset=data.next_offset||'';if(searchOffset){let moreBtn=button('Load more',()=>findVideos(true));moreBtn.classList.add('pl-more');results.appendChild(moreBtn);}results.hidden=false;}catch(e){if(token===searchToken)message(e.message);}}
 search.addEventListener('input',()=>{clearTimeout(searchTimer);++searchToken;if(search.value.trim().length<2){results.hidden=true;return;}searchTimer=setTimeout(()=>findVideos(false),350);});search.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();clearTimeout(searchTimer);findVideos(false);}});
 loadList(false).catch(e=>report(e.message));
})();
</script>'''.replace('__DEFAULT_MEDIA_MODE__', default_mode)
