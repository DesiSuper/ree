"""Shared streaming-inspired palette for the web app and Telegram Mini App."""

THEME_TOKENS = r'''
:root {
  color-scheme: dark;
  --bg:#141414; --bg2:#181818; --bg3:#262626; --bg4:#333333;
  --card:#1c1c1c; --text:#f5f5f1; --muted:#b3b3b3; --border:#383838;
  --accent:#e50914; --accent-hover:#b20710;
  --header-bg:rgba(20,20,20,.94); --surface-wash:rgba(255,255,255,.025);
  --surface-shadow:0 12px 32px rgba(0,0,0,.28); --focus-ring:rgba(229,9,20,.25);
}
html.light, body.light {
  color-scheme: light;
  --bg:#f3f3f3; --bg2:#ffffff; --bg3:#ebebeb; --bg4:#dedede;
  --card:#ffffff; --text:#171717; --muted:#5e5e5e; --border:#d2d2d2;
  --header-bg:rgba(255,255,255,.95); --surface-wash:rgba(0,0,0,.025);
  --surface-shadow:0 10px 26px rgba(0,0,0,.08); --focus-ring:rgba(229,9,20,.18);
}
'''

WEB_SKIN = r'''
/* Restrained cinematic surfaces; page-specific layouts remain unchanged. */
.topbar{background:var(--header-bg);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);box-shadow:0 4px 18px rgba(0,0,0,.18)}
/* A softly animated drawer, shared by every authenticated page. */
.ham-btn{width:42px;height:42px;align-items:center;justify-content:center;gap:5px;border-radius:10px;flex-shrink:0}
.ham-btn:hover{background:var(--bg3)}
.ham-line{width:22px;height:2px;border-radius:2px;transform-origin:center;transition:transform .28s ease,opacity .2s ease}
.ham-btn.open .ham-line:first-child{transform:translateY(7px) rotate(45deg)}
.ham-btn.open .ham-line:nth-child(2){opacity:0}
.ham-btn.open .ham-line:last-child{transform:translateY(-7px) rotate(-45deg)}
.sidebar-overlay{background:rgba(0,0,0,.56);transition:opacity .36s ease}
.sidebar{width:min(320px,88vw);height:100dvh;visibility:hidden;overflow:hidden;
  transform:translate3d(-100%,0,0);transition:transform .42s cubic-bezier(.22,1,.36,1),visibility 0s linear .42s}
.sidebar.open{visibility:visible;transform:translate3d(0,0,0);transition:transform .42s cubic-bezier(.22,1,.36,1),visibility 0s;box-shadow:14px 0 40px rgba(0,0,0,.28)}
.sb-header{align-items:center;min-height:76px;padding:18px 20px}
.sb-close{display:grid;place-items:center;width:40px;height:40px;border-radius:50%;line-height:1;transition:background .18s,color .18s}
.sb-close:hover{background:var(--bg3);color:var(--text)}
.sb-nav{min-height:0;overflow-y:auto;overscroll-behavior:contain;padding:20px 14px}
.sb-section{padding:8px 14px 12px;letter-spacing:.08em;text-transform:uppercase}
.sb-link{border-radius:10px;padding:13px 14px;opacity:0;transform:translateX(-12px);transition:opacity .24s ease,transform .35s cubic-bezier(.22,1,.36,1),background .18s,color .18s}
.sidebar.open .sb-link{opacity:1;transform:translateX(0)}
.sidebar.open .sb-link:nth-of-type(1){transition-delay:.04s}
.sidebar.open .sb-link:nth-of-type(2){transition-delay:.07s}
.sidebar.open .sb-link:nth-of-type(3){transition-delay:.10s}
.sidebar.open .sb-link:nth-of-type(4){transition-delay:.13s}
.sidebar.open .sb-link:nth-of-type(5){transition-delay:.16s}
.sidebar.open .sb-link:nth-of-type(6){transition-delay:.19s}
.sidebar.open .sb-link:nth-of-type(7){transition-delay:.22s}
.sb-footer{padding:14px;padding-bottom:max(14px,env(safe-area-inset-bottom))}
.sb-logout{border-radius:10px;transition:background .18s,color .18s}
.sb-link:not(.active):hover,.sb-logout:hover{background:var(--bg3);color:var(--text)}
.sb-link.active{box-shadow:0 4px 14px rgba(229,9,20,.24)}
.theme-btn{border-radius:6px;transition:background .18s,border-color .18s}
.theme-btn:hover{border-color:var(--muted)}
.search-box{background:linear-gradient(145deg,var(--surface-wash),transparent 70%),var(--card);box-shadow:var(--surface-shadow)}
.search-input:focus,.s-input:focus,.login-card input:focus,.em-input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--focus-ring)}
.search-btn,.s-btn,.submit-btn,.em-save-btn{transition:background .18s,box-shadow .18s}
.search-btn:hover,.s-btn:hover,.submit-btn:hover,.em-save-btn:hover{box-shadow:0 5px 18px rgba(229,9,20,.25)}
.scard,.big-stat,.file-card,.act-card{box-shadow:var(--surface-shadow)}
.file-card:hover,.act-card:hover{box-shadow:0 16px 34px rgba(0,0,0,.35)}
.login-bg{background:radial-gradient(ellipse at 75% 15%,rgba(229,9,20,.18),transparent 38%),linear-gradient(145deg,#090909 0%,#1b1b1b 52%,#090909 100%);background-attachment:fixed}
.light .login-bg{background:radial-gradient(ellipse at 75% 15%,rgba(229,9,20,.08),transparent 38%),linear-gradient(145deg,#f8f8f8,#e9e9e9);background-attachment:fixed}
.login-card{box-shadow:0 22px 64px rgba(0,0,0,.28)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media(prefers-reduced-motion:reduce){.topbar,.theme-btn,.sidebar,.sidebar.open,.sidebar-overlay,.ham-line,.sb-link,.file-card,.act-card{transition:none}.sidebar.open .sb-link{transition-delay:0s}}
/* Top-down menu */
.topbar .ham-btn{order:3;background:none}.topbar .topbar-right{margin-left:auto}
.ham-line{width:16px;height:1.5px}
.ham-btn.open .ham-line:first-child{transform:translateY(6.5px) rotate(45deg)}
.ham-btn.open .ham-line:last-child{transform:translateY(-6.5px) rotate(-45deg)}
.sidebar{top:68px;width:100%;height:calc(100dvh - 68px);border:0;transform:none;clip-path:inset(0 0 100% 0);transition:clip-path .25s ease-in-out,visibility 0s .25s}
.sidebar.open{transform:none;clip-path:inset(0);box-shadow:none;transition:clip-path .33s cubic-bezier(.65,0,.35,1),visibility 0s}
.sidebar .sb-header,.sidebar .sb-section,.sidebar .sb-icon,.sidebar-overlay{display:none}
.sidebar .sb-nav{flex:1;padding:12px 20px}
.sidebar .sb-link,.sidebar .sb-link.active{display:flex;justify-content:space-between;padding:18px 0;border-radius:0;border-bottom:1px solid var(--border);background:none;box-shadow:none;color:var(--text);font-size:15px}
.sidebar .sb-link::after{content:"+";font-size:22px;font-weight:300;color:var(--muted)}
.sidebar .sb-link,.sidebar .sb-footer{transform:none;opacity:0;transition:opacity 0s .25s}
.sidebar.open .sb-link,.sidebar.open .sb-footer{opacity:1;transition:opacity .2s ease}
.sidebar.open .sb-link:nth-of-type(1){transition-delay:0.17s}
.sidebar.open .sb-link:nth-of-type(2){transition-delay:0.21s}
.sidebar.open .sb-link:nth-of-type(3){transition-delay:0.25s}
.sidebar.open .sb-link:nth-of-type(4){transition-delay:0.29s}
.sidebar.open .sb-link:nth-of-type(5){transition-delay:0.33s}
.sidebar.open .sb-link:nth-of-type(6){transition-delay:0.37s}
.sidebar.open .sb-link:nth-of-type(7){transition-delay:0.41s}
.sidebar.open .sb-footer{transition-delay:.41s}
.sidebar .sb-footer{display:flex;gap:10px;padding:20px;padding-bottom:max(20px,env(safe-area-inset-bottom))}
.sidebar .sb-logout{flex:1;justify-content:center;padding:12px;background:var(--text);color:var(--bg)}
@media(prefers-reduced-motion:reduce){.sidebar,.sidebar.open,.sidebar .sb-link,.sidebar .sb-footer{transition:none}.sidebar.open .sb-link,.sidebar.open .sb-footer{transition-delay:0s}}
'''

MINI_SKIN = r'''
:root,body.light{--ac:var(--accent);--txt:var(--text);--mu:var(--muted);--br:var(--border)}
.tb{background:var(--header-bg);box-shadow:0 4px 18px rgba(0,0,0,.18);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px)}
.sz{background:var(--bg)}
.sw:focus-within{border-color:var(--accent);box-shadow:0 0 0 3px var(--focus-ring)}
.cb,.cm,.fc{box-shadow:var(--surface-shadow)}
.fc:hover{box-shadow:0 14px 28px rgba(0,0,0,.3)}
.sh,.pb{background:linear-gradient(90deg,var(--bg3),var(--bg4),var(--bg3));background-size:200% 100%}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media(prefers-reduced-motion:reduce){.ce{opacity:1}.ce.cv{animation:none}.fc,.fp{transition:none}}
'''

WATCH_SKIN = r'''
.navbar{background:linear-gradient(to bottom,var(--header-bg),transparent)}
.theme-btn{border-radius:6px}
.inline-player-card{box-shadow:var(--surface-shadow)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
'''
