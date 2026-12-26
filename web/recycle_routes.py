import hashlib
import re
import time
import uuid
from urllib.parse import quote

from bson import BSON
from aiohttp import web

from database import ia_filterdb as recycle_db

from database.ia_filterdb import (
    get_recycle_original,
    list_recycle_files,
    purge_recycle_file,
    recycle_file_count,
    restore_recycle_file,
)
from utils import get_size
from web.web_assets import (
    DIRECTORY_FILTER_CSS,
    build_page,
    fast_json,
    get_auth,
)

recycle_routes = web.RouteTableDef()

_CSS = """<style>
.rb-page{max-width:1400px;margin:0 auto;padding:34px 4% 70px;color:var(--text)}
.rb-page *{box-sizing:border-box}
.rb-head{display:flex;align-items:flex-end;justify-content:space-between;gap:20px;margin-bottom:22px}
.rb-eyebrow{font-size:10px;font-weight:900;letter-spacing:1.5px;text-transform:uppercase;color:var(--accent);margin-bottom:7px}
.rb-title{font-size:clamp(28px,4vw,40px);line-height:1.05;letter-spacing:-1.2px;margin:0 0 7px}
.rb-sub{font-size:13px;line-height:1.55;color:var(--muted);max-width:680px;margin:0}
.rb-headside{display:flex;align-items:center;gap:9px;flex-wrap:wrap;justify-content:flex-end}
.rb-count{font-size:12px;font-weight:800;color:var(--muted);background:var(--bg3);border:1px solid var(--border);padding:8px 12px;border-radius:999px;white-space:nowrap}
.rb-toolbar{display:flex;gap:8px;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:10px;margin-bottom:10px}
.rb-search{flex:1;min-width:0;background:var(--bg);border:1px solid var(--border);border-radius:8px;color:var(--text);font:inherit;font-size:13px;padding:11px 13px;outline:none}
.rb-search:focus{border-color:var(--accent)}
.rb-scope{max-width:42%;min-width:110px;background:var(--bg3);border:1px solid var(--border);border-radius:8px;color:var(--text);font:inherit;font-size:12px;font-weight:800;padding:9px;cursor:pointer}.rb-scope:focus-visible{outline:2px solid var(--accent)}.rb-bulk [hidden]{display:none!important}.rb-card .rb-active-thumb{display:grid;place-items:center;flex:none;width:92px;height:72px;border-radius:8px;overflow:hidden;background:var(--bg3)}.rb-active-thumb img{width:100%;height:100%;object-fit:cover}.rb-grid.mode-text .rb-active-thumb{display:none}.rb-grid.mode-poster .rb-active-thumb{width:100%;height:auto;aspect-ratio:16/9}
.rb-filters{display:flex;gap:8px;margin:0 0 12px}
.rb-filters .cdd-wrap{flex:1;min-width:0;font-size:13px}
.rb-filters .cdd-wrap.open{border-color:var(--accent)}
.rb-filters .cdd-wrap.open .cdd-menu{display:block}
.rb-filters .cdd-btn{flex:1;min-width:0;padding:0;border:0;background:none;color:inherit;font:inherit;text-align:left;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer}
.rb-filters .cdd-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.rb-filters .cdd-item{display:block;width:100%;background:none;border:0;border-bottom:1px solid var(--border);color:var(--text);font:inherit;text-align:left;cursor:pointer}
.rb-filters .cdd-item:last-child{border-bottom:0}
.rb-filters .cdd-item:hover{background:var(--bg3);color:var(--accent)}
.rb-filters .cdd-item.selected{color:var(--accent)}
.rb-btn{border:1px solid var(--border);border-radius:8px;background:var(--bg3);color:var(--text);font:inherit;font-size:12px;font-weight:800;padding:10px 14px;cursor:pointer;transition:.15s}
.rb-btn:hover{border-color:var(--accent);color:var(--accent)}
.rb-btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.rb-btn.primary:hover{background:var(--accent-hover);border-color:var(--accent-hover);color:#fff}
.rb-status{min-height:20px;font-size:12px;line-height:1.5;color:var(--muted);margin:4px 2px 12px}
.rb-status.error{color:#e75a64}
.rb-bulk{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0 12px}.rb-bulk[hidden]{display:none}.rb-bulk span{font-size:12px;color:var(--muted)}.rb-select{display:flex;align-items:center;gap:5px;font-size:12px;font-weight:700;color:var(--text);padding:5px}.rb-select input{accent-color:var(--accent);width:18px;height:18px}.rb-bulk button:disabled{opacity:.5;cursor:not-allowed}
.rb-grid{display:grid;grid-template-columns:1fr;gap:10px}
@media(min-width:720px){.rb-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(min-width:1120px){.rb-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
.rb-card{position:relative;display:flex;gap:12px;min-width:0;background:var(--card);border:1px solid var(--border);border-radius:11px;padding:11px;transition:border-color .15s}
.rb-card:hover{border-color:var(--muted)}
.rb-card.rb-active{z-index:40;border-color:var(--accent)}
.rb-thumb-wrap{position:relative;flex:none;width:92px;height:72px;border-radius:8px;overflow:hidden;background:var(--bg3);border:1px solid var(--border)}
.rb-thumb{width:100%;height:100%;display:grid;place-items:center;color:var(--muted);font-size:22px}
.rb-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.rb-thumb-trigger{position:absolute;inset:0;z-index:4;width:100%;height:100%;border:0;padding:0;background:transparent;cursor:pointer}
.rb-thumb-trigger::after{content:'⋮';position:absolute;top:4px;right:4px;width:22px;height:22px;display:grid;place-items:center;border-radius:6px;background:rgba(0,0,0,.62);color:#fff;font-size:16px;line-height:1;opacity:0;transition:opacity .15s;pointer-events:none}
.rb-thumb-wrap:hover .rb-thumb-trigger::after,.rb-card.rb-active .rb-thumb-trigger::after{opacity:1}
.rb-thumb-trigger:focus-visible{outline:3px solid var(--accent);outline-offset:-4px}
.rb-body{position:relative;min-width:0;flex:1;display:flex;flex-direction:column;gap:5px}
.rb-name{display:-webkit-box;width:100%;padding:0;border:0;background:none;color:var(--text);font:inherit;font-size:13px;font-weight:800;line-height:1.35;text-align:left;cursor:pointer;overflow-wrap:anywhere;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.rb-name:hover{color:var(--accent);text-decoration:underline;text-underline-offset:2px}
.rb-name:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:3px}
.rb-more{display:none;position:absolute;right:0;top:0;z-index:6;width:28px;height:26px;align-items:center;justify-content:center;border:1px solid var(--border);border-radius:7px;background:var(--bg3);color:var(--text);font:inherit;font-size:17px;font-weight:900;line-height:1;cursor:pointer}
.rb-more:hover{border-color:var(--accent);color:var(--accent)}
.rb-more:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.rb-meta{display:flex;flex-wrap:wrap;gap:5px;align-items:center;font-size:10px;font-weight:700;color:var(--muted)}
.rb-chip{background:var(--bg3);border:1px solid var(--border);border-radius:5px;padding:2px 6px;white-space:nowrap}
.rb-chip.primary{color:#4ade80;border-color:rgba(34,197,94,.5)}
.rb-chip.cloud{color:#93c5fd;border-color:rgba(96,165,250,.5)}
.rb-chip.archive{color:#fdba74;border-color:rgba(251,146,60,.5)}
.rb-date{font-size:10px;color:var(--muted);line-height:1.4}
.rb-actions{display:none;position:absolute;top:8px;right:8px;z-index:45;min-width:172px;flex-direction:column;gap:5px;padding:6px;background:var(--bg2);border:1px solid var(--accent);border-radius:10px;box-shadow:0 12px 30px rgba(0,0,0,.32)}
.rb-card.rb-active .rb-actions{display:flex}
.rb-actions .rb-btn{width:100%;padding:9px 11px;font-size:11px;text-align:left}
.rb-btn.restore{color:#22c55e;border-color:rgba(34,197,94,.45);background:rgba(34,197,94,.08)}
.rb-btn.restore:hover{background:rgba(34,197,94,.16);border-color:#22c55e;color:#22c55e}
.rb-btn.purge{color:#ff8b93;border-color:rgba(229,9,20,.45);background:rgba(229,9,20,.08)}
.rb-btn.purge:hover{background:rgba(229,9,20,.18);border-color:var(--accent);color:#fff}
.rb-conflict[hidden]{display:none}
.rb-conflict{position:fixed;inset:0;z-index:12000;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.7)}
.rb-conflict-card{width:min(460px,100%);max-height:90dvh;overflow:auto;background:var(--bg2);color:var(--text);border:1px solid var(--border);border-radius:14px;padding:20px;box-shadow:0 20px 60px #0008}
.rb-conflict-card h2{font-size:19px;line-height:1.3;margin:0 0 10px}.rb-conflict-card p{font-size:13px;color:var(--muted);line-height:1.5;margin:0 0 10px;overflow-wrap:anywhere}.rb-conflict-card strong{color:var(--text)}
.rb-conflict-actions{display:flex;flex-direction:column;gap:8px;margin-top:16px}.rb-conflict-actions button{width:100%;text-align:center}.rb-conflict-actions button:disabled{opacity:.5;cursor:wait}.rb-conflict-error{color:#e75a64!important}.rb-conflict-error:empty{display:none}
.rb-empty{grid-column:1/-1;text-align:center;padding:64px 20px;color:var(--muted);border:1px dashed var(--border);border-radius:12px;background:var(--card)}
.rb-empty b{display:block;color:var(--text);font-size:15px;margin-bottom:6px}
.rb-pager{display:flex;align-items:center;justify-content:center;gap:12px;margin-top:20px}
.rb-pageinfo{font-size:12px;font-weight:800;color:var(--muted);min-width:90px;text-align:center}
.rb-pager .rb-btn:disabled{opacity:.4;cursor:not-allowed}
.rb-grid.mode-text{grid-template-columns:1fr}
.rb-grid.mode-text .rb-card{padding:12px 14px}
.rb-grid.mode-text .rb-thumb-wrap{display:none}
.rb-grid.mode-text .rb-body{padding-right:34px}
.rb-grid.mode-text .rb-more{display:inline-flex}
.rb-grid.mode-text .rb-actions{top:42px}
/* Poster mode mirrors the main catalogue: a full-width 16:9 poster on top,
   with the filename and metadata underneath. */
@media(min-width:600px){.rb-grid.mode-poster{grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}}
.rb-grid.mode-poster .rb-card{gap:0;padding:0;flex-direction:column}
.rb-grid.mode-poster .rb-card:hover{border-color:var(--accent)}
.rb-grid.mode-poster .rb-thumb-wrap{display:block;width:100%;height:auto;padding-top:56.25%;flex:none;border:0;border-radius:10px 10px 0 0}
.rb-grid.mode-poster .rb-thumb{position:absolute;inset:0;width:100%;height:100%;font-size:34px}
.rb-grid.mode-poster .rb-body{position:static;padding:10px 12px 12px;gap:6px}
.rb-grid.mode-poster .rb-actions{top:8px;right:8px;bottom:auto;left:auto;flex-direction:column;min-width:156px}
.rb-grid.mode-poster .rb-actions .rb-btn{flex:0 0 auto;width:100%}
@media(max-width:560px){.rb-page{padding:25px 16px 55px}.rb-head{align-items:flex-start;flex-direction:column}.rb-headside{justify-content:flex-start}.rb-search{font-size:13px}.rb-thumb-wrap{width:78px;height:64px}.rb-actions{left:8px;right:8px;top:auto;bottom:8px;min-width:0;flex-direction:row}.rb-actions .rb-btn{flex:1;min-width:0;width:auto}.rb-grid.mode-text .rb-actions{top:auto}}
@media(prefers-reduced-motion:reduce){.rb-page *{transition:none!important}}
</style>"""

_JS = """<script>
(function(){
  var offset=0,limit=24,total=0,query='',collection='all',busy=false,pending=false,actionBusy=false,selected=new Set(),viewMode='bin',visibleVersions={},selectedVersions={};
  var grid=document.getElementById('rbGrid'),status=document.getElementById('rbStatus');
  var count=document.getElementById('rbCount'),page=document.getElementById('rbPage');
  var prev=document.getElementById('rbPrev'),next=document.getElementById('rbNext');
  var search=document.getElementById('rbSearch'),viewFilter=document.getElementById('rbViewFilter'),copyScope=document.getElementById('rbCopyScope');
  var colLabel=document.getElementById('rbColLabel'),colBtn=document.getElementById('rbColBtn');
  var modeLabel=document.getElementById('rbModeLabel'),modeBtn=document.getElementById('rbModeBtn');
  var conflict=document.getElementById('rbConflict'),conflictId='',conflictRevision='',conflictBusy=false,conflictReturn=null;
  var conflictReplace=document.getElementById('rbConflictReplace'),conflictPurge=document.getElementById('rbConflictPurge'),conflictCancel=document.getElementById('rbConflictCancel');
  var mode=(typeof MediaView!=='undefined')?MediaView.get('__DEFAULT_VIEW_MODE__'):'__DEFAULT_VIEW_MODE__';
  function esc(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}
  function setStatus(text,error){status.textContent=text||'';status.classList.toggle('error',!!error);}
  function dateText(ts){if(!ts)return 'Unknown date';try{return new Date(Number(ts)*1000).toLocaleString();}catch(e){return 'Unknown date';}}
  function closeFilterMenus(except){
    document.querySelectorAll('.rb-filters .cdd-wrap.open').forEach(function(w){
      if(w===except)return;
      w.classList.remove('open');
      var b=w.querySelector('.cdd-btn');if(b)b.setAttribute('aria-expanded','false');
    });
  }
  function closeMenus(except){
    document.querySelectorAll('.rb-card.rb-active').forEach(function(c){
      if(c===except)return;
      c.classList.remove('rb-active');
      c.querySelectorAll('[data-menu]').forEach(function(b){b.setAttribute('aria-expanded','false');});
    });
  }
  function setMode(value,save){
    mode=(value==='text')?'text':'poster';
    grid.className='rb-grid mode-'+mode;
    modeLabel.textContent=mode==='text'?'📄 Text':'🖼️ Poster';
    modeBtn.setAttribute('aria-label','View mode filter: '+(mode==='text'?'Text':'Poster'));
    document.querySelectorAll('#rbModeMenu .cdd-item').forEach(function(i){
      i.classList.toggle('selected',i.dataset.val===mode);
    });
    if(save&&typeof MediaView!=='undefined')MediaView.set(mode);
  }
  function selectFilter(menu,val){
    menu.querySelectorAll('.cdd-item').forEach(function(i){i.classList.toggle('selected',i.dataset.val===val);});
  }
  function thumb(item){
    var u=String(item.thumb||''),inner;
    if(new RegExp('^(https?://|/)','i').test(u))inner='<img src="'+esc(u)+'" alt="" loading="lazy" onerror="this.parentNode.textContent=&#39;🎬&#39;">';
    else inner='🎬';
    return '<div class="rb-thumb-wrap"><div class="rb-thumb">'+inner+'</div>'+
      '<button type="button" class="rb-thumb-trigger" data-menu aria-expanded="false" aria-label="Show restore and delete options for this file"></button></div>';
  }
  function card(item){
    var col=String(item.collection||'primary').toLowerCase(),gid= String(item.group_id||'');
    var playable=item.playable?'1':'0';
    return '<article class="rb-card" data-id="'+esc(item.id)+'"><label class="rb-select"><input type="checkbox" data-select-id="'+esc(item.id)+'" '+(selected.has(item.id)?'checked':'')+' aria-label="Select '+esc(item.file_name||'deleted file')+'">Select</label>'+thumb(item)+
      '<div class="rb-body">'+
      '<button type="button" class="rb-name" data-play data-id="'+esc(item.id)+'" data-name="'+esc(item.file_name||'Deleted file')+'" data-playable="'+playable+'" title="'+esc(item.file_name||'Deleted file')+'" aria-label="Play '+esc(item.file_name||'this file')+'">'+esc(item.file_name||'Deleted file')+'</button>'+
      '<button type="button" class="rb-more" data-menu aria-expanded="false" aria-label="Show restore and delete options">&#8942;</button>'+
      '<div class="rb-meta"><span class="rb-chip '+esc(col)+'">'+esc(col.toUpperCase())+'</span>'+
      (item.file_size?'<span class="rb-chip">'+esc(item.file_size)+'</span>':'')+
      (gid?'<span class="rb-chip">GROUP #'+esc(gid)+'</span>':'')+'</div>'+
      '<div class="rb-date">Deleted '+esc(dateText(item.deleted_at))+(item.deleted_by?' · by #'+esc(item.deleted_by):'')+'</div>'+
      '<div class="rb-actions" role="menu" aria-label="Recycle Bin actions">'+
      '<button type="button" class="rb-btn restore" role="menuitem" data-action="restore" data-id="'+esc(item.id)+'">♻️ Restore</button>'+
      '<button type="button" class="rb-btn purge" role="menuitem" data-action="purge" data-id="'+esc(item.id)+'">🗑 Delete forever</button></div>'+
      '</div></article>';
  }
  function activeName(item){
    var id=esc(item.id),name=esc(item.file_name||'Untitled file');
    return '<button type="button" class="rb-name" data-play data-id="'+id+'" data-name="'+name+'" data-active-collection="'+esc(item.collection||'')+'" title="'+name+'" aria-label="Play '+name+'">'+name+'</button>';
  }
  function activeCard(item){
    var id=esc(item.id),name=esc(item.file_name||'Untitled file'),col=esc(String(item.collection||'').toUpperCase());
    return '<article class="rb-card" data-id="'+id+'"><label class="rb-select"><input type="checkbox" data-select-id="'+id+'" '+(selected.has(item.id)?'checked':'')+' aria-label="Select '+name+'">Select</label><div class="rb-active-thumb"><img src="'+esc(item.thumb||'')+'" alt="" loading="lazy"></div><div class="rb-body">'+activeName(item)+'<div class="rb-meta"><span class="rb-chip">'+col+'</span>'+(item.file_size?'<span class="rb-chip">'+esc(item.file_size)+'</span>':'')+'</div></div></article>';
  }
  function failedCard(item){
    var id=esc(item.id),name=esc(item.file_name||'Untitled file');
    return '<article class="rb-card" data-id="'+id+'"><div class="rb-active-thumb"><img src="'+esc(item.thumb||'')+'" alt="" loading="lazy"></div><div class="rb-body">'+activeName(item)+'<div class="rb-meta"><span class="rb-chip">'+esc(String(item.collection||'').toUpperCase())+'</span>'+(item.file_size?'<span class="rb-chip">'+esc(item.file_size)+'</span>':'')+'</div><button type="button" class="rb-btn" data-edit-failed data-id="'+id+'" data-col="'+esc(item.collection)+'" data-name="'+name+'" data-caption="'+esc(item.caption||'')+'">Edit file</button></div></article>';
  }
  function clearSelection(){selected.clear();selectedVersions={};grid.querySelectorAll('[data-select-id]').forEach(function(c){c.checked=false;});updateSelection();}
  function updateSelection(){
    document.getElementById('rbBulk').hidden=viewMode==='failed';
    document.getElementById('rbFailedHelp').hidden=viewMode!=='failed';
    document.getElementById('rbSelected').textContent=selected.size+' selected';
    ['rbBulkRestore','rbBulkPurge','rbBulkMove','rbClearSelection'].forEach(function(id){document.getElementById(id).disabled=!selected.size||actionBusy;});
    document.getElementById('rbBulkRestore').hidden=viewMode!=='bin';document.getElementById('rbBulkPurge').hidden=viewMode!=='bin';
    document.getElementById('rbBulkMove').hidden=viewMode!=='delete';copyScope.hidden=viewMode!=='delete'||collection!=='all';
    document.getElementById('rbSelectAll').disabled=busy||actionBusy;search.disabled=actionBusy;viewFilter.disabled=actionBusy;copyScope.disabled=actionBusy;
    document.querySelectorAll('.rb-filters button,[data-select-id]').forEach(function(el){el.disabled=actionBusy;});
    if(actionBusy){prev.disabled=true;next.disabled=true;}else if(!busy){prev.disabled=offset<=0;next.disabled=offset+limit>=total;}
  }
  async function load(){
    if(busy){pending=true;return;}
    busy=true;pending=false;
    var loadingView=viewMode;setStatus(viewMode==='bin'?'Loading Recycle Bin…':viewMode==='failed'?'Loading resolution failures…':'Loading active files…');prev.disabled=true;next.disabled=true;
    try{
      var endpoint=loadingView==='bin'?'/api/recycle/list':loadingView==='failed'?'/api/recycle/resolution-failed':'/api/recycle/active-list';
      var r=await fetch(endpoint+'?offset='+offset+'&limit='+limit+'&q='+encodeURIComponent(query)+'&col='+encodeURIComponent(collection),{cache:'no-store'});
      var d=await r.json();
      if(loadingView!==viewMode){pending=true;return;}
      if(!r.ok)throw new Error(d.error||'Could not load files.');
      total=Number(d.total)||0;
      visibleVersions={};if(loadingView==='delete')(d.items||[]).forEach(function(item){visibleVersions[item.id]=item.revision;});
      count.textContent=total+(total===1?' item':' items');
      page.textContent='Page '+(Math.floor(offset/limit)+1);
      grid.innerHTML=(d.items&&d.items.length)?d.items.map(loadingView==='bin'?card:loadingView==='failed'?failedCard:activeCard).join(''):'<div class="rb-empty"><b>'+(query||collection!=='all'?'No files match these filters':loadingView==='bin'?'Recycle Bin is empty':loadingView==='failed'?'No recorded resolution failures':'No active files')+'</b>'+(loadingView==='bin'?'Deleted files will appear here for admin restore.':loadingView==='failed'?'Failures recorded by repair will appear here.':'Search for active files to move to the Recycle Bin.')+'</div>';
      prev.disabled=offset<=0;next.disabled=offset+limit>=total;updateSelection();
      setStatus('');
    }catch(e){setStatus(e.message||'Could not load the Recycle Bin.',true);grid.innerHTML='';}
    finally{busy=false;updateSelection();if(pending){pending=false;load();}}
  }
  async function post(path,payload){
    var r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    var d=await r.json().catch(function(){return {};});
    if(!r.ok||!d.success){var err=new Error(d.error||'The operation failed.');err.data=d;err.status=r.status;throw err;}
    return d;
  }
  function confirmRecycle(title,message,action){
    return new Promise(function(resolve){
      var dialog=document.getElementById('rbConfirm'),previous=document.activeElement;
      var cancel=document.getElementById('rbConfirmCancel'),ok=document.getElementById('rbConfirmGo');
      document.getElementById('rbConfirmTitle').textContent=title;
      document.getElementById('rbConfirmMessage').textContent=message;
      ok.textContent=action;dialog.hidden=false;cancel.focus();
      function finish(value){dialog.hidden=true;document.removeEventListener('keydown',key,true);cancel.onclick=null;ok.onclick=null;dialog.onclick=null;if(previous&&previous.isConnected)previous.focus();resolve(value);}
      function key(e){if(e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();finish(false);}else if(e.key==='Tab'){if((e.shiftKey&&document.activeElement===cancel)||(!e.shiftKey&&document.activeElement===ok)){e.preventDefault();(e.shiftKey?ok:cancel).focus();}}}
      document.addEventListener('keydown',key,true);cancel.onclick=function(){finish(false);};ok.onclick=function(){finish(true);};dialog.onclick=function(e){if(e.target===dialog)finish(false);};
    });
  }
  function showConflict(id,data,returnTo){
    conflictId=id;conflictRevision=data.revision||'';
    if(returnTo)conflictReturn=returnTo;
    document.getElementById('rbConflictCollection').textContent=String(data.collection||'').toUpperCase();
    document.getElementById('rbConflictName').textContent=data.current_name||'Untitled file';
    document.getElementById('rbConflictError').textContent='';
    conflict.hidden=false;conflictReplace.focus();
  }
  function closeConflict(){
    if(conflictBusy)return;
    conflict.hidden=true;conflictId='';conflictRevision='';
    if(conflictReturn&&conflictReturn.isConnected)conflictReturn.focus();
    conflictReturn=null;
  }
  async function resolveConflict(action){
    if(conflictBusy||!conflictId)return;
    var replace=action==='replace';
    conflictBusy=true;
    if(!await confirmRecycle(replace?'Replace existing file?':'Delete from Recycle Bin?',replace?'The current library record will be replaced by the Recycle Bin version. Its current admin-set thumbnail will be kept.':'Only this Recycle Bin entry will be permanently deleted. The active file stays unchanged.',replace?'Replace':'Delete forever')){conflictBusy=false;return;}
    [conflictReplace,conflictPurge,conflictCancel].forEach(function(b){b.disabled=true;});
    document.getElementById('rbConflictError').textContent='';
    try{
      await post(replace?'/api/recycle/restore':'/api/recycle/purge',replace?{id:conflictId,replace:true,revision:conflictRevision}:{id:conflictId});
      selected.delete(conflictId);conflictBusy=false;closeConflict();await load();
      if(!status.classList.contains('error'))setStatus(replace?'Existing file replaced with the Recycle Bin version.':'Recycle Bin entry permanently deleted. The active file was not deleted.');
    }catch(e){
      if(e.data&&e.data.conflict){showConflict(conflictId,e.data,null);document.getElementById('rbConflictError').textContent='The existing file changed. Review it before choosing again.';}
      else document.getElementById('rbConflictError').textContent=e.message||'The operation failed.';
    }finally{conflictBusy=false;[conflictReplace,conflictPurge,conflictCancel].forEach(function(b){b.disabled=false;});}
  }
  conflictReplace.addEventListener('click',function(){resolveConflict('replace');});
  conflictPurge.addEventListener('click',function(){resolveConflict('purge');});
  conflictCancel.addEventListener('click',closeConflict);
  function toggleMenu(card,trigger){
    if(!card)return;
    var was=card.classList.contains('rb-active');
    closeMenus(card);
    if(was){card.classList.remove('rb-active');trigger.setAttribute('aria-expanded','false');return;}
    card.classList.add('rb-active');trigger.setAttribute('aria-expanded','true');
  }
  function pickFilter(item){
    var wrap=item.closest('.cdd-wrap'),which=wrap&&wrap.dataset.filter,val=item.dataset.val||'';
    if(which==='col'){
      if(collection!==val){clearSelection();}collection=val;copyScope.value='';updateSelection();colLabel.textContent=item.dataset.label||val;colBtn.setAttribute('aria-label','Collection filter: '+(item.dataset.label||val));
      selectFilter(document.getElementById('rbColMenu'),val);offset=0;closeFilterMenus();load();return;
    }
    setMode(val,true);closeFilterMenus();
  }
  grid.addEventListener('change',function(event){var box=event.target.closest('[data-select-id]');if(!box)return;if(box.checked){selected.add(box.dataset.selectId);if(viewMode==='delete')selectedVersions[box.dataset.selectId]=visibleVersions[box.dataset.selectId];}else{selected.delete(box.dataset.selectId);delete selectedVersions[box.dataset.selectId];}updateSelection();});
  grid.addEventListener('click',async function(event){
    closeFilterMenus();
    var edit=event.target.closest('[data-edit-failed]');
    if(edit&&viewMode==='failed'){
      event.preventDefault();
      if(typeof editFile==='function')editFile(edit.dataset.id,edit.dataset.col,encodeURIComponent(edit.dataset.name||''),encodeURIComponent(edit.dataset.caption||''));
      return;
    }
    var trigger=event.target.closest('[data-menu]');
    if(trigger){event.preventDefault();event.stopPropagation();toggleMenu(trigger.closest('.rb-card'),trigger);return;}
    var name=event.target.closest('[data-play]');
    if(name){
      event.preventDefault();closeMenus();
      var activeCol=name.dataset.activeCollection;
      if(!activeCol&&name.dataset.playable!=='1'){setStatus('This record has no Telegram media reference to play.',true);return;}
      if(typeof openInlinePlayer==='function')openInlinePlayer(name.dataset.id,name.dataset.name||name.textContent,!activeCol,activeCol);
      else setStatus('The video player is not available on this page.',true);
      return;
    }
    var button=event.target.closest('button[data-action]');if(!button||busy||actionBusy)return;
    event.preventDefault();event.stopPropagation();
    var action=button.dataset.action,id=button.dataset.id;
    actionBusy=true;updateSelection();
    if(action==='purge'&&!await confirmRecycle('Delete from Recycle Bin?','This entry will be permanently deleted and cannot be restored from the Recycle Bin. Active files are not deleted.','Delete forever')){actionBusy=false;updateSelection();return;}
    var card=button.closest('.rb-card'),returnTo=card&&card.querySelector(mode==='text'?'.rb-more':'.rb-thumb-trigger');
    closeMenus();
    actionBusy=true;button.disabled=true;setStatus(action==='restore'?'Restoring file…':'Deleting file permanently…');
    try{
      await post(action==='restore'?'/api/recycle/restore':'/api/recycle/purge',{id:id});
      selected.delete(id);await load();
      if(!status.classList.contains('error'))setStatus(action==='restore'?'File restored successfully.':'Recycle Bin entry permanently deleted.');
    }catch(e){
      button.disabled=false;
      if(action==='restore'&&e.data&&e.data.conflict){setStatus('');showConflict(id,e.data,returnTo);}
      else setStatus(e.message||'The operation failed.',true);
    }finally{actionBusy=false;updateSelection();}
  });
  document.addEventListener('click',function(event){
    closeMenus();
    var item=event.target.closest('.rb-filters .cdd-item');
    if(item){event.preventDefault();pickFilter(item);return;}
    var wrap=event.target.closest('.rb-filters .cdd-wrap');
    if(wrap){
      event.preventDefault();var was=wrap.classList.contains('open');closeFilterMenus(wrap);
      if(!was){wrap.classList.add('open');var b=wrap.querySelector('.cdd-btn');if(b)b.setAttribute('aria-expanded','true');}
      return;
    }
    closeFilterMenus();
    if(!event.target.closest('.rb-card'))closeMenus();
  });
  document.addEventListener('keydown',function(event){
    if(!conflict.hidden){
      if(event.key==='Escape'){event.preventDefault();closeConflict();return;}
      if(event.key==='Tab'&&!conflictBusy){
        var buttons=[conflictReplace,conflictPurge,conflictCancel],i=buttons.indexOf(document.activeElement);
        if((event.shiftKey&&i<=0)||(!event.shiftKey&&(i===buttons.length-1||i<0))){event.preventDefault();buttons[event.shiftKey?buttons.length-1:0].focus();}
      }
      return;
    }
    if(event.key==='Escape'){closeFilterMenus();closeMenus();}
  });
  var searchTimer;
  search.addEventListener('input',function(){
    clearSelection();
    clearTimeout(searchTimer);
    searchTimer=setTimeout(function(){var nextQuery=search.value.trim();if(nextQuery!==query)selected.clear();query=nextQuery;offset=0;load();},300);
  });
  search.addEventListener('keydown',function(event){
    if(event.key==='Enter'){event.preventDefault();clearTimeout(searchTimer);var nextQuery=search.value.trim();if(nextQuery!==query)selected.clear();query=nextQuery;offset=0;load();}
  });
  prev.addEventListener('click',function(){if(offset>0&&!busy){offset=Math.max(0,offset-limit);load();}});
  next.addEventListener('click',function(){if(!busy&&offset+limit<total){offset+=limit;load();}});
  document.getElementById('rbClearSelection').onclick=clearSelection;
  viewFilter.addEventListener('change',function(){viewMode=viewFilter.value;clearSelection();offset=0;copyScope.value='';search.placeholder=viewMode==='bin'?'Search deleted file names…':'Search active names or captions…';search.setAttribute('aria-label',viewMode==='bin'?'Search deleted files':'Search active files');updateSelection();load();});
  window.recycleRefreshAfterEdit=function(){load();};
  document.getElementById('rbSelectAll').onclick=async function(){
    if(viewMode==='failed'||busy||actionBusy)return;if(search.value.trim()!==query){setStatus('Wait for the current search to finish.',true);return;}actionBusy=true;updateSelection();setStatus('Selecting all matching entries…');
    try{var r=await fetch((viewMode==='bin'?'/api/recycle/select-all':'/api/recycle/active-select-all')+'?q='+encodeURIComponent(query)+'&col='+encodeURIComponent(collection),{cache:'no-store'}),d=await r.json();if(!r.ok)throw new Error(d.error||'Selection failed.');selectedVersions={};if(viewMode==='bin')selected=new Set(d.ids);else{selected=new Set((d.items||[]).map(function(i){selectedVersions[i.id]=i.revision;return i.id;}));}grid.querySelectorAll('[data-select-id]').forEach(function(c){c.checked=selected.has(c.dataset.selectId);});setStatus(selected.size+' entries selected across all pages.');}
    catch(e){setStatus(e.message||'Selection failed.',true);}finally{actionBusy=false;updateSelection();}
  };
  async function bulkRecycle(action){
    if(actionBusy||busy||!selected.size)return;actionBusy=true;updateSelection();
    var ids=Array.from(selected),purge=action==='purge';
    if(!await confirmRecycle(purge?'Permanently delete selected entries?':'Restore selected entries?',purge?('Permanently delete '+ids.length+' selected Recycle Bin entries? This cannot be undone. Active files and Telegram media are not deleted. Bulk deletion does not send files to the Delete Channel.'):('Restore '+ids.length+' selected entries? Existing library copies will not be overwritten; conflicts will stay in the bin.'),purge?'Delete forever':'Restore')){actionBusy=false;updateSelection();return;}
    var ok=0,failed=0,conflicts=0,uncertain=false;
    for(var i=0;i<ids.length;i++){
      setStatus((purge?'Deleting ':'Restoring ')+(i+1)+' / '+ids.length+'…');
      try{await post('/api/recycle/'+action,purge?{id:ids[i],bulk:true}:{id:ids[i]});selected.delete(ids[i]);ok++;}
      catch(e){if(!e.data||e.status>=500){uncertain=true;break;}if(e.data.conflict)conflicts++;else failed++;}
    }
    actionBusy=false;await load();updateSelection();
    setStatus(ok+' completed; '+conflicts+' conflicts skipped; '+failed+' failed.'+(uncertain?' Connection interrupted: check the library and Recycle Bin before retrying.':''),!!(failed||conflicts||uncertain));
  }
  async function bulkMove(){
    if(actionBusy||busy||!selected.size)return;
    var scope=collection==='all'?copyScope.value:collection;
    if(!scope){setStatus('Choose whether to hide from All or move every source copy.',true);copyScope.focus();return;}
    actionBusy=true;updateSelection();
    var ids=Array.from(selected),preview;
    try{preview=await post('/api/recycle/active-preview',{view:collection,scope:scope,items:ids.map(function(id){return {id:id,revision:selectedVersions[id]};})});}
    catch(e){actionBusy=false;updateSelection();setStatus(e.message||'Could not prepare preview.',true);return;}
    var desc=scope==='master'?'Hide these files from All only; source copies stay in their collections.':scope==='all'?'Move the captured copies from Primary, Cloud and Archive to the Recycle Bin.':'Move only the '+scope.toUpperCase()+' copies to the Recycle Bin. Other collections stay unchanged.';
    if(!await confirmRecycle('Move selected files?',preview.files+' selected files, '+preview.copies+' captured copies. '+desc+' Existing Recycle Bin entries will not be overwritten.','Move to Recycle Bin')){actionBusy=false;updateSelection();return;}
    var ok=0,failed=0,uncertain=false;
    for(var i=0;i<ids.length;i++){
      setStatus('Moving '+(i+1)+' / '+ids.length+'…');
      try{await post('/api/recycle/active-execute',{token:preview.token,id:ids[i]});selected.delete(ids[i]);delete selectedVersions[ids[i]];ok++;}
      catch(e){if(!e.data||e.status>=500||e.data.code==='preview_expired'){uncertain=true;break;}failed++;}
    }
    actionBusy=false;await load();updateSelection();
    setStatus(ok+' files completed; '+failed+' need attention.'+(failed||uncertain?' Check the library and Recycle Bin before retrying.':''),!!(failed||uncertain));
  }
  document.getElementById('rbBulkMove').onclick=bulkMove;
  document.getElementById('rbBulkRestore').onclick=function(){bulkRecycle('restore');};
  document.getElementById('rbBulkPurge').onclick=function(){bulkRecycle('purge');};
  if(typeof MediaView!=='undefined'&&MediaView.subscribe){
    MediaView.subscribe(function(value){if(value==='text'||value==='poster')setMode(value,false);});
  }
  setMode(mode,false);
  load();
})();
</script>"""

def _page_body():
    default_mode = "poster"
    mode_label = "🖼️ Poster"
    mode_selected = " selected"
    return (
        DIRECTORY_FILTER_CSS
        + _CSS
        + '<main class="rb-page">'
        '<header class="rb-head"><div><div class="rb-eyebrow">Admin workspace</div>'
        '<h1 class="rb-title">Recycle Bin</h1>'
        '<p class="rb-sub">Choose Delete to find active files and move them to the Recycle Bin. '
        'Choose Recycle Bin to restore entries or delete them permanently.</p></div>'
        '<div class="rb-headside"><span class="rb-count" id="rbCount">Loading…</span>'
        '<a class="rb-back back-pill-btn" href="/dashboard" onclick="return openBackNav(this,event)" onpointerenter="prefetchCatalogUrl(\'/dashboard\')" ontouchstart="prefetchCatalogUrl(\'/dashboard\')">← Back</a></div></header>'
        '<div class="rb-toolbar"><input class="rb-search" id="rbSearch" type="search" '
        'placeholder="Search deleted file names…" autocomplete="off" aria-label="Search deleted files">'
        '<select class="rb-scope" id="rbViewFilter" aria-label="File filter"><option value="delete">Delete</option><option value="bin" selected>Recycle Bin</option><option value="failed">Resolution Failed</option></select></div>'
        '<p class="rb-sub" id="rbFailedHelp" hidden>Only failures recorded after this feature was deployed are shown. Editing quality does not verify resolution; a successful repair probe clears the failure.</p>'
        '<div class="rb-filters">'
        '<div class="cdd-wrap" data-filter="col" id="rbColWrap">'
        '<button type="button" class="cdd-btn" id="rbColBtn" aria-label="Collection filter: All" aria-expanded="false" aria-controls="rbColMenu">'
        '<span id="rbColLabel">All</span></button><span class="cdd-arrow" aria-hidden="true">▼</span>'
        '<div class="cdd-menu" id="rbColMenu">'
        '<button type="button" class="cdd-item selected" data-val="all" data-label="All">All</button>'
        '<button type="button" class="cdd-item" data-val="primary" data-label="🟢 Primary">🟢 Primary</button>'
        '<button type="button" class="cdd-item" data-val="cloud" data-label="🔵 Cloud">🔵 Cloud</button>'
        '<button type="button" class="cdd-item" data-val="archive" data-label="🟠 Archive">🟠 Archive</button>'
        '</div></div>'
        '<div class="cdd-wrap" data-filter="mode" id="rbModeWrap">'
        '<button type="button" class="cdd-btn" id="rbModeBtn" aria-label="View mode filter: ' + ("Text" if default_mode == "text" else "Poster") + '" aria-expanded="false" aria-controls="rbModeMenu">'
        '<span id="rbModeLabel">' + mode_label + '</span></button><span class="cdd-arrow" aria-hidden="true">▼</span>'
        '<div class="cdd-menu" id="rbModeMenu">'
        '<button type="button" class="cdd-item' + (mode_selected if default_mode == "poster" else "") + '" data-val="poster" data-label="🖼️ Poster">🖼️ Poster</button>'
        '<button type="button" class="cdd-item' + (mode_selected if default_mode == "text" else "") + '" data-val="text" data-label="📄 Text">📄 Text</button>'
        '</div></div></div>'
        '<div class="rb-bulk" id="rbBulk"><button class="rb-btn" type="button" id="rbSelectAll">Select all matching pages</button><span id="rbSelected">0 selected</span><button class="rb-btn" type="button" id="rbClearSelection" disabled>Clear</button><select class="rb-scope" id="rbCopyScope" aria-label="Choose deletion scope" hidden><option value="">Choose scope</option><option value="master">Hide from All only</option><option value="all">Move all source copies</option></select><button class="rb-btn primary" type="button" id="rbBulkMove" disabled hidden>Move selected to Recycle Bin</button><button class="rb-btn restore" type="button" id="rbBulkRestore" disabled>Restore selected</button><button class="rb-btn purge" type="button" id="rbBulkPurge" disabled>Delete selected forever</button></div>'
        '<div class="rb-status" id="rbStatus" role="status" aria-live="polite"></div>'
        '<div class="rb-conflict" id="rbConflict" role="dialog" aria-modal="true" aria-labelledby="rbConflictTitle" aria-describedby="rbConflictInfo" hidden>'
        '<div class="rb-conflict-card"><h2 id="rbConflictTitle">File already exists</h2>'
        '<p id="rbConflictInfo">A file with this ID already exists in <strong id="rbConflictCollection"></strong>: <strong id="rbConflictName"></strong>.</p>'
        '<p>Replace the existing record with the Recycle Bin version, or permanently delete only the Recycle Bin entry. Other collections are not deleted.</p>'
        '<p id="rbConflictError" class="rb-conflict-error" role="alert"></p><div class="rb-conflict-actions">'
        '<button type="button" class="rb-btn primary" id="rbConflictReplace">Replace existing file</button>'
        '<button type="button" class="rb-btn purge" id="rbConflictPurge">Permanently delete from Recycle Bin</button>'
        '<button type="button" class="rb-btn" id="rbConflictCancel">Cancel</button></div></div></div>'
        '<div class="delete-dialog" id="rbConfirm" role="dialog" aria-modal="true" aria-labelledby="rbConfirmTitle" aria-describedby="rbConfirmMessage" hidden>'
        '<div class="delete-dialog-card"><h2 id="rbConfirmTitle"></h2><p id="rbConfirmMessage"></p>'
        '<div class="delete-dialog-actions"><button type="button" id="rbConfirmCancel">Cancel</button>'
        '<button type="button" class="danger" id="rbConfirmGo">Delete forever</button></div></div></div>'
        '<div class="rb-grid mode-' + default_mode + '" id="rbGrid"></div>'
        '<div class="rb-pager"><button type="button" class="rb-btn" id="rbPrev" disabled>Previous</button>'
        '<span class="rb-pageinfo" id="rbPage">Page 1</span>'
        '<button type="button" class="rb-btn" id="rbNext" disabled>Next</button></div>'
        '</main>'
        + _JS.replace("__DEFAULT_VIEW_MODE__", default_mode)
    )


@recycle_routes.get('/admin/recycle')
async def recycle_page(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.HTTPFound('/dashboard')
    return build_page('Recycle Bin - YourX', _page_body(), '', 'recycle', role)


# The preview captures the exact copies an admin confirmed. Tokens are short
# lived, process-local and consumed per file so a restart or replay fails closed.
_ACTIVE_PREVIEWS = {}
_ACTIVE_PREVIEW_TTL = 30 * 60
_ACTIVE_SELECTION_LIMIT = 5000
_ACTIVE_PREVIEW_BYTES = 8 * 1024 * 1024


def _active_query(req):
    collection = str(req.query.get('col', 'all') or 'all').lower()
    if collection not in ('all', 'primary', 'cloud', 'archive'):
        raise ValueError('Invalid collection.')
    source = 'master' if collection == 'all' else collection
    col = recycle_db.FILE_COLLECTIONS.get(source)
    if col is None:
        raise ValueError('This collection is unavailable.')
    query = str(req.query.get('q', '') or '').strip()[:120]
    regex = re.compile(re.escape(query), re.IGNORECASE) if query else None
    flt = {'$or': [{'file_name': regex}, {'caption': regex}]} if regex else {}
    return source, col, flt


def _active_revision(doc):
    return hashlib.sha256(BSON.encode(doc)).hexdigest()


@recycle_routes.get('/api/recycle/active-list')
async def api_recycle_active_list(req):
    return await _active_list(req, failed=False)


@recycle_routes.get('/api/recycle/resolution-failed')
async def api_recycle_resolution_failed(req):
    return await _active_list(req, failed=True)


async def _active_list(req, *, failed):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    try:
        source, col, flt = _active_query(req)
        if failed:
            flt = {'$and': [flt, {recycle_db.RESOLUTION_FAILURE_FIELD: True}]} if flt else {recycle_db.RESOLUTION_FAILURE_FIELD: True}
        offset = max(0, int(req.query.get('offset', 0)))
        limit = max(1, min(int(req.query.get('limit', 24)), 100))
        total = await col.count_documents(flt)
        docs = await col.find(flt).sort('_id', -1).skip(offset).limit(limit).to_list(length=limit)
        items = []
        for doc in docs:
            fid = doc.get('_id')
            if not isinstance(fid, str):
                continue  # Only string media IDs are supported by the delete API.
            try:
                size = get_size(doc.get('file_size') or 0)
            except (TypeError, ValueError):
                size = ''
            item = {'id': fid, 'file_name': str(doc.get('file_name') or 'Untitled file'),
                    'collection': source, 'file_size': size, 'revision': _active_revision(doc),
                    'group_id': str(doc.get('group_id') or ''),
                    'thumb': '/api/thumb?file_id=' + quote(fid, safe='') + '&col=' + source}
            if failed:
                item['caption'] = str(doc.get('caption') or '')
            items.append(item)
        return web.json_response({'total': total, 'items': items}, dumps=fast_json,
                                 headers={'Cache-Control': 'no-store'})
    except (TypeError, ValueError) as exc:
        return web.json_response({'error': str(exc) or 'Invalid page.'}, status=400, dumps=fast_json)
    except Exception:
        return web.json_response({'error': 'Could not load active files.'}, status=503, dumps=fast_json)


@recycle_routes.get('/api/recycle/active-select-all')
async def api_recycle_active_select_all(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    try:
        _, col, flt = _active_query(req)
        items, size = [], 0
        async for doc in col.find(flt).limit(_ACTIVE_SELECTION_LIMIT + 1):
            if len(items) >= _ACTIVE_SELECTION_LIMIT:
                return web.json_response({'error': 'More than 5,000 files match. Narrow the search before selecting all.'}, status=400, dumps=fast_json)
            if not isinstance(doc.get('_id'), str):
                return web.json_response({'error': 'Some records have unsupported IDs; narrow the search.'}, status=400, dumps=fast_json)
            raw = BSON.encode(doc)
            size += len(raw)
            if size > _ACTIVE_PREVIEW_BYTES:
                return web.json_response({'error': 'Selection is too large. Narrow the search.'}, status=400, dumps=fast_json)
            items.append({'id': doc['_id'], 'revision': hashlib.sha256(raw).hexdigest()})
        return web.json_response({'items': items}, dumps=fast_json,
                                 headers={'Cache-Control': 'no-store'})
    except ValueError as exc:
        return web.json_response({'error': str(exc)}, status=400, dumps=fast_json)
    except Exception:
        return web.json_response({'error': 'Could not select active files. Nothing was changed.'}, status=503, dumps=fast_json)


@recycle_routes.post('/api/recycle/active-preview')
async def api_recycle_active_preview(req):
    role, owner = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    try:
        data = await req.json()
        items, view, scope = data.get('items'), data.get('view'), data.get('scope')
        if (not isinstance(items, list) or not 0 < len(items) <= _ACTIVE_SELECTION_LIMIT
                or view not in ('all', 'primary', 'cloud', 'archive')
                or scope not in (('all', 'master') if view == 'all' else (view,))):
            raise ValueError('Invalid selection or scope.')
        versions = {}
        for item in items:
            fid, rev = item.get('id'), item.get('revision')
            if (not isinstance(fid, str) or not fid or len(fid) > 512 or fid in versions
                    or not isinstance(rev, str) or not re.fullmatch(r'[0-9a-f]{64}', rev)):
                raise ValueError('Invalid selected file.')
            versions[fid] = rev
        view_col = recycle_db.FILE_COLLECTIONS.get('master' if view == 'all' else view)
        if view_col is None:
            raise ValueError('Collection is unavailable.')
        current, snapshot_bytes = {}, 0
        async for doc in view_col.find({'_id': {'$in': list(versions)}}):
            snapshot_bytes += len(BSON.encode(doc))
            if snapshot_bytes > _ACTIVE_PREVIEW_BYTES:
                raise ValueError('Selection is too large.')
            current[doc['_id']] = doc
        if len(current) != len(versions) or any(_active_revision(current[fid]) != rev for fid, rev in versions.items()):
            return web.json_response({'error': 'Some selected files changed. Refresh and select them again; nothing was deleted.'}, status=409, dumps=fast_json)
        targets = {fid: {} for fid in versions}
        if scope == 'master' or view != 'all':
            for fid, doc in current.items():
                targets[fid][scope] = doc
        else:
            for name in ('primary', 'cloud', 'archive'):
                col = recycle_db.FILE_COLLECTIONS.get(name)
                if col is None:
                    raise ValueError('A source collection is unavailable.')
                async for doc in col.find({'_id': {'$in': list(versions)}}):
                    snapshot_bytes += len(BSON.encode(doc))
                    if snapshot_bytes > _ACTIVE_PREVIEW_BYTES:
                        raise ValueError('Selection is too large.')
                    targets[doc['_id']][name] = doc
            if scope == 'all':
                for fid, copies in targets.items():
                    if not copies:
                        copies['master'] = current[fid]  # orphan: preserve it in the bin
        if any(not copies for copies in targets.values()):
            return web.json_response({'error': 'Some selected files are no longer available. Refresh and select again.'}, status=409, dumps=fast_json)
        now = time.monotonic()
        for token, preview in list(_ACTIVE_PREVIEWS.items()):
            if preview['expires'] <= now or preview['owner'] == owner:
                _ACTIVE_PREVIEWS.pop(token, None)
        if len(_ACTIVE_PREVIEWS) >= 20:
            return web.json_response({'error': 'Too many active previews. Try again later.'}, status=503, dumps=fast_json)
        token = uuid.uuid4().hex
        _ACTIVE_PREVIEWS[token] = {'owner': owner, 'expires': now + _ACTIVE_PREVIEW_TTL,
                                   'targets': targets, 'scope': scope}
        return web.json_response({'success': True, 'token': token, 'files': len(targets),
                                  'copies': sum(map(len, targets.values()))}, dumps=fast_json)
    except (ValueError, TypeError, AttributeError):
        return web.json_response({'error': 'Invalid or oversized selection. Select fewer files and try again.'}, status=400, dumps=fast_json)
    except Exception:
        return web.json_response({'error': 'Could not prepare preview. Nothing was deleted.'}, status=503, dumps=fast_json)


@recycle_routes.post('/api/recycle/active-execute')
async def api_recycle_active_execute(req):
    role, owner = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    try:
        data = await req.json()
        token, fid = data.get('token'), data.get('id')
        preview = _ACTIVE_PREVIEWS.get(token) if isinstance(token, str) else None
        if not preview or preview['owner'] != owner or preview['expires'] <= time.monotonic() or fid not in preview['targets']:
            return web.json_response({'error': 'Preview expired or file already processed. Refresh before retrying.', 'code': 'preview_expired'}, status=409, dumps=fast_json)
        copies = preview['targets'].pop(fid)  # claim before the first await; never execute twice
        if not preview['targets']:
            _ACTIVE_PREVIEWS.pop(token, None)
        from web import search_api
        failed, moved = 0, 0
        for name, snapshot in copies.items():
            if name == 'master':
                ok = await recycle_db.hide_from_master(fid, deleted_by=owner, expected_doc=snapshot)
            else:
                ok = await recycle_db.delete_single_file(fid, name, deleted_by=owner, expected_doc=snapshot)
            if ok:
                moved += 1
            else:
                failed += 1
            try:
                if name == 'master' and ok:
                    await search_api.cleanup_bot_delete_results([('master', fid)])
                elif name != 'master' and (ok or not await recycle_db.FILE_COLLECTIONS[name].find_one({'_id': fid}, {'_id': 1})):
                    # The record may have been deleted even if subsequent mirror
                    # cleanup failed; still reconcile its group metadata.
                    await search_api._cleanup_deleted_copy(fid, name)
            except Exception:
                failed += 1
        if preview['scope'] == 'all':
            for col in recycle_db.source_file_collections().values():
                if await col.find_one({'_id': fid}, {'_id': 1}):
                    failed += 1  # A changed, failed or newly added source remains.
                    break
        for name in recycle_db.FILE_COLLECTIONS:
            search_api.thumb_cache.pop(f'{name}:{fid}', None)
        search_api._invalidate_search_caches()
        if failed:
            return web.json_response({'error': 'Some copies or group cleanup could not be completed. Check the library and bin before retrying.', 'moved': moved}, status=409, dumps=fast_json)
        return web.json_response({'success': True, 'moved': moved}, dumps=fast_json)
    except Exception:
        return web.json_response({'error': 'Operation interrupted. Check the library and Recycle Bin before retrying.'}, status=500, dumps=fast_json)


@recycle_routes.get('/api/recycle/list')
async def api_recycle_list(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'},
                                 status=403, dumps=fast_json)
    try:
        offset = max(0, int(req.query.get('offset', 0)))
        limit = max(1, min(int(req.query.get('limit', 24)), 100))
    except (TypeError, ValueError):
        return web.json_response({'error': 'Invalid page.'}, status=400, dumps=fast_json)
    q = str(req.query.get('q', '') or '').strip()[:120]
    collection = str(req.query.get('col', 'all') or 'all').lower()
    if collection not in ('all', 'primary', 'cloud', 'archive'):
        collection = 'all'
    try:
        total, docs = await list_recycle_files(q, offset, limit, collection)
    except Exception:
        return web.json_response({'error': 'Could not load the Recycle Bin. Please try again.'},
                                 status=503, dumps=fast_json, headers={'Cache-Control': 'no-store'})
    items = []
    for doc in docs:
        original = doc.get('original') or {}
        raw_size = original.get('file_size') or 0
        try:
            size = get_size(raw_size) if raw_size else ''
        except (TypeError, ValueError):
            size = ''
        items.append({
            'id': str(doc.get('_id', '')),
            'file_id': str(doc.get('file_id', '')),
            'file_name': str(original.get('file_name') or doc.get('file_name') or 'Deleted file'),
            'file_size': size,
            'collection': str(doc.get('source_col') or ''),
            'deleted_at': int(doc.get('deleted_at') or 0),
            'deleted_by': doc.get('deleted_by'),
            'group_id': str(original.get('group_id') or ''),
            'thumb': str(original.get('thumb_url') or ''),
            'playable': bool(str(original.get('file_ref') or '').strip()),
        })
    return web.json_response({'total': total, 'offset': offset, 'limit': limit,
                              'items': items}, dumps=fast_json,
                             headers={'Cache-Control': 'no-store'})


@recycle_routes.get('/api/recycle/select-all')
async def api_recycle_select_all(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    q = str(req.query.get('q', '') or '').strip()[:120]
    collection = str(req.query.get('col', 'all') or 'all').lower()
    if collection not in ('all', 'primary', 'cloud', 'archive'):
        return web.json_response({'error': 'Invalid collection.'}, status=400, dumps=fast_json)
    flt = {}
    if q:
        flt['file_name'] = re.compile(re.escape(q), re.IGNORECASE)
    if collection != 'all':
        flt['source_col'] = collection
    try:
        docs = await recycle_db.recycle_bin.find(flt, {'_id': 1}).limit(5001).to_list(length=5001)
    except Exception:
        return web.json_response({'error': 'Could not select entries. No entries were changed.'}, status=503, dumps=fast_json)
    if len(docs) > 5000:
        return web.json_response({'error': 'More than 5,000 entries match. Narrow the search before selecting all.'}, status=400, dumps=fast_json)
    return web.json_response({'ids': [str(doc['_id']) for doc in docs]}, dumps=fast_json,
                             headers={'Cache-Control': 'no-store'})


@recycle_routes.post('/api/recycle/active-stream')
async def api_recycle_active_stream(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'}, status=403, dumps=fast_json)
    try:
        data = await req.json()
    except Exception:
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    if not isinstance(data, dict):
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    fid, source = data.get('id'), data.get('collection')
    if (not isinstance(fid, str) or not fid.strip() or len(fid) > 512
            or source not in ('master', 'primary', 'cloud', 'archive')):
        return web.json_response({'error': 'Invalid file or collection.'}, status=400, dumps=fast_json)
    col = recycle_db.FILE_COLLECTIONS.get(source)
    if col is None:
        return web.json_response({'error': 'This collection is unavailable.'}, status=503, dumps=fast_json)
    try:
        doc = await col.find_one({'_id': fid}, {'file_ref': 1, 'file_id': 1})
    except Exception:
        return web.json_response({'error': 'Could not load the active file.'}, status=503, dumps=fast_json)
    if doc is None:
        return web.json_response({'error': 'This active file is no longer in the selected collection.'}, status=404, dumps=fast_json)
    ref = doc.get('file_ref') or doc.get('file_id') or fid
    if not isinstance(ref, str) or not ref.strip():
        return web.json_response({'error': 'This record has no Telegram media reference to play.'}, status=400, dumps=fast_json)
    try:
        from web.search_api import _tunnel_stream
        url = await _tunnel_stream(ref.strip(), 'inline', resolve=False)
    except Exception as exc:
        from web.search_api import logger as search_logger
        search_logger.warning('Active file preview failed for %s: %s', fid, exc)
        if 'still connecting' in str(exc).lower():
            return web.json_response({'error': str(exc)}, status=503, dumps=fast_json)
        return web.json_response({'error': 'Telegram could not open this media. It may have expired.'}, status=502, dumps=fast_json)
    return web.json_response({'url': url}, dumps=fast_json, headers={'Cache-Control': 'no-store'})


@recycle_routes.post('/api/recycle/stream')
async def api_recycle_stream(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'},
                                 status=403, dumps=fast_json)
    try:
        data = await req.json()
    except Exception:
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    if not isinstance(data, dict):
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    original = await get_recycle_original(str(data.get('id') or ''))
    if not isinstance(original, dict) or not original:
        return web.json_response({'error': 'This item is no longer in the Recycle Bin.'},
                                 status=404, dumps=fast_json)
    file_ref = str(original.get('file_ref') or '').strip()
    if not file_ref:
        return web.json_response({'error': 'This record has no Telegram media reference to play.'},
                                 status=400, dumps=fast_json)
    try:
        from web.search_api import _tunnel_stream
        url = await _tunnel_stream(file_ref, 'inline')
    except Exception as e:
        from web.search_api import logger as search_logger
        search_logger.warning("Recycle preview failed for %s: %s", data.get('id'), e)
        if "still connecting" in str(e):
            return web.json_response({'error': str(e)}, status=503, dumps=fast_json)
        return web.json_response({'error': 'Telegram could not open this media. It may have expired.'},
                                 status=502, dumps=fast_json)
    return web.json_response({'url': url}, dumps=fast_json, headers={'Cache-Control': 'no-store'})


@recycle_routes.post('/api/recycle/restore')
async def api_recycle_restore(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'},
                                 status=403, dumps=fast_json)
    try:
        data = await req.json()
    except Exception:
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    if not isinstance(data, dict):
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    replace = data.get('replace', False)
    revision = data.get('revision')
    if not isinstance(replace, bool) or (replace and (not isinstance(revision, str) or len(revision) != 64)):
        return web.json_response({'error': 'Invalid replacement confirmation.'}, status=400, dumps=fast_json)
    original = await get_recycle_original(str(data.get('id') or ''))
    result = await restore_recycle_file(str(data.get('id') or ''), replace=replace, revision=revision)
    # A failed operation can still have written part of a restore. Don't leave
    # cached search results or thumbnails showing the pre-restore record.
    try:
        from web.search_api import _invalidate_search_caches, thumb_cache, FILE_COLLECTIONS
        _invalidate_search_caches()
        fid = (original or {}).get('_id')
        if fid is not None:
            prefixes = [f'{name}:{fid}' for name in FILE_COLLECTIONS]
            for key in thumb_cache.keys():
                if any(key == prefix or key.startswith(prefix + ':') for prefix in prefixes):
                    thumb_cache.pop(key, None)
    except Exception:
        pass
    if not result.get('ok'):
        if result.get('conflict'):
            return web.json_response({key: result[key] for key in
                                      ('error', 'conflict', 'collection', 'current_name', 'revision')},
                                     status=409, dumps=fast_json)
        status = 409 if result.get('changed') else 400
        return web.json_response({'error': result.get('error') or 'Could not restore.'},
                                 status=status, dumps=fast_json)
    return web.json_response({'success': True, 'replaced': bool(result.get('replaced')),
                              'collection': result.get('collection') or ''},
                             dumps=fast_json)


@recycle_routes.post('/api/recycle/purge')
async def api_recycle_purge(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'},
                                 status=403, dumps=fast_json)
    try:
        data = await req.json()
    except Exception:
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    if not isinstance(data, dict):
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)
    bulk = data.get('bulk', False)
    if not isinstance(bulk, bool):
        return web.json_response({'error': 'Invalid deletion mode.'}, status=400, dumps=fast_json)
    if not await purge_recycle_file(str(data.get('id') or ''), send_to_channel=not bulk):
        return web.json_response({'error': 'This item is unavailable or another restore is in progress. Please refresh.'},
                                 status=409, dumps=fast_json)
    return web.json_response({'success': True}, dumps=fast_json)


@recycle_routes.get('/api/recycle/count')
async def api_recycle_count(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Core Admin Authorization Required!'},
                                 status=403, dumps=fast_json)
    try:
        count = await recycle_file_count()
    except Exception:
        return web.json_response({'error': 'Could not count Recycle Bin entries. Please try again.'},
                                 status=503, dumps=fast_json, headers={'Cache-Control': 'no-store'})
    return web.json_response({'count': count}, dumps=fast_json,
                             headers={'Cache-Control': 'no-store'})
