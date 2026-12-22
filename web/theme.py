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
.sidebar.open{box-shadow:14px 0 40px rgba(0,0,0,.28)}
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
@media(prefers-reduced-motion:reduce){.topbar,.theme-btn,.sb-link,.file-card,.act-card{transition:none}}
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
