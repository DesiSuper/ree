from web.media_cards import MEDIA_CARD_JS
from web.playlist_picker import PLAYLIST_PICKER
from web.brand import BRAND_MARKUP, BRAND_CSS, FAVICON_LINKS
from web.theme import THEME_TOKENS, WEB_SKIN
import time
import html
import ipaddress
import orjson
from aiohttp import web
from info import ADMINS
from utils import temp
from database.users_chats_db import web_db
from web.player_assets import PLAYER_UI

def fast_json(data):
    return orjson.dumps(data).decode('utf-8')


def fast_json_response(data, status=200, headers=None):
    body = orjson.dumps(data)
    res = web.Response(body=body, status=status, content_type="application/json", headers=headers)
    if len(body) >= 1024:
        res.enable_compression()
    return res


_INTERNAL_PROXY_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _is_public_ip(addr) -> bool:
    return not (addr.is_unspecified or addr.is_multicast or any(addr in net for net in _INTERNAL_PROXY_NETS))


def get_client_ip(req) -> str:
    remote = (getattr(req, "remote", None) or "").strip()
    if remote:
        try:
            remote_ip = ipaddress.ip_address(remote)
            if _is_public_ip(remote_ip):
                return str(remote_ip)
        except ValueError:
            pass

    headers = getattr(req, "headers", None) or {}
    fwd = (headers.get("X-Forwarded-For") or "").strip()
    if fwd:
        parsed = []
        for raw in fwd.split(","):
            tok = raw.strip()
            if not tok:
                continue
            try:
                parsed.append(ipaddress.ip_address(tok))
            except ValueError:
                continue
        for addr in reversed(parsed):
            if _is_public_ip(addr):
                return str(addr)
        if parsed:
            return str(parsed[-1])

    real_ip = (headers.get("X-Real-IP") or "").strip()
    if real_ip:
        try:
            return str(ipaddress.ip_address(real_ip))
        except ValueError:
            pass

    return remote or "unknown"

DEFAULT_VIEW_MODE = "text"
DEFAULT_CATALOG_MODE = DEFAULT_VIEW_MODE
DEFAULT_MEDIA_MODE = "none" if DEFAULT_VIEW_MODE == "text" else "tg"

DIRECTORY_FILTER_CSS = """<style>
        .cdd-wrap { position: relative; background: var(--bg3); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; cursor: pointer; font-weight: 700; font-size: 13px; color: var(--text); flex: 1; min-width: 100px; display: flex; justify-content: space-between; align-items: center; user-select: none; transition:0.2s; }
        .cdd-wrap:hover { border-color: var(--accent); }
        .cdd-arrow { font-size:10px; color:var(--muted); }
        .cdd-menu { position: absolute; top: calc(100% + 5px); left: 0; right: 0; background: var(--bg2); border: 1px solid var(--border); border-radius: 8px; overflow: hidden; z-index: 100; display: none; box-shadow: 0 4px 15px rgba(0,0,0,0.3); }
        .cdd-item { padding: 10px 14px; border-bottom: 1px solid var(--border); transition: 0.2s; }
        .cdd-item:last-child { border-bottom: none; }
        .cdd-item:hover { background: var(--bg3); color: var(--accent); }
        .cdd-item.selected { color: var(--accent); }
</style>"""

DIRECTORY_CSS = """

    <style>
        .dir-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }
        @media(min-width: 768px) { .dir-grid { grid-template-columns: repeat(5, 1fr); gap: 20px; } }

        .s-row-1 { display: flex; gap: 10px; margin-bottom: 12px; position: relative; }
        .s-input { flex: 1; background:var(--bg3); border:1px solid var(--border); padding:12px 16px; color:var(--text); border-radius:8px; outline:none; font-family:inherit; font-weight:600; font-size:14px; transition:0.2s; }
        .s-input:focus { border-color:var(--accent); }
        .s-spinner { display:none; position:absolute; right:14px; top:50%; transform:translateY(-50%); width:16px; height:16px; border:2px solid var(--border); border-top-color:var(--accent); border-radius:50%; animation:sSpin .6s linear infinite; }
        .s-row-1.loading .s-spinner { display:block; }
        @keyframes sSpin { to { transform:translateY(-50%) rotate(360deg); } }
        .s-btn { background:var(--accent); color:#fff; border:none; padding:0 24px; border-radius:8px; font-weight:800; cursor:pointer; transition:0.2s; white-space:nowrap; }
        .s-btn:hover { background:var(--accent-hover); transform:scale(1.02); }

        .s-row-2 { display: flex; gap: 10px; flex-wrap:wrap; align-items:center; }
    </style>
""" + DIRECTORY_FILTER_CSS + """
    <style>

        .pg-bar { display:flex; justify-content:center; align-items:center; gap:15px; margin-top:30px; }
        .pg-btn { background:var(--bg4); color:var(--text); border:1px solid var(--border); padding:8px 20px; border-radius:6px; font-weight:700; cursor:pointer; font-size:13px; transition:0.2s; }
        .pg-btn:hover:not(:disabled) { background:var(--accent); color:#fff; border-color:var(--accent); }
        .pg-btn:disabled { opacity:0.4; cursor:not-allowed; }
        .pg-info { color:var(--text); font-weight:800; font-size:14px; background:var(--bg3); padding:6px 14px; border-radius:6px; border:1px solid var(--border); }

        
        .catalog-poster-title { position:absolute; bottom:0; left:0; right:0; z-index:2; padding:10px 12px 12px; text-align:center; pointer-events:none; }
        .catalog-poster-title .act-name { font-size:14.5px; font-weight:900; color:#fff; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; letter-spacing:.5px; text-shadow:0 1px 3px #000,0 0 5px #000; }
        .catalog-poster-title[data-kind="actor"] .act-name { -webkit-text-stroke:1px #000; paint-order:stroke fill; text-shadow:-1px -1px 0 #000,1px -1px 0 #000,-1px 1px 0 #000,1px 1px 0 #000,0 1px 3px #000; }
        .card-body { display: none; }
        .grid-text-mode .poster-wrap { display: none !important; }
        .grid-text-mode .act-card { display:flex; align-items:center; padding:5px; background:var(--card); }
        .grid-text-mode .card-body { display: block !important; text-align:left !important; padding:10px 15px !important; flex:1; }
    </style>
"""

CSS = """
/* Theme-aware delete dialogs shared by the catalogue and Recycle Bin. */
.delete-dialog{position:fixed;inset:0;z-index:12010;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.42)}
.delete-dialog[hidden]{display:none}
.delete-dialog-card{width:min(460px,100%);max-height:90dvh;overflow:auto;background:var(--bg2);color:var(--text);border:1px solid var(--border);border-radius:16px;padding:20px;box-shadow:0 18px 50px #0005}
.delete-dialog-card h2{font-size:19px;line-height:1.3;margin:0 0 8px}
.delete-dialog-card p{font-size:13px;line-height:1.5;color:var(--muted);margin:0 0 12px;overflow-wrap:anywhere}
.delete-choice{display:flex;gap:10px;align-items:flex-start;padding:11px 12px;border:1px solid var(--border);border-radius:10px;cursor:pointer;margin:7px 0;background:var(--card)}
.delete-choice:has(input:checked){border-color:var(--accent);background:var(--bg3)}
.delete-choice input{margin-top:3px;accent-color:var(--accent)}
.delete-choice b{display:block;font-size:14px}.delete-choice small{display:block;color:var(--muted);font-size:12px;line-height:1.45;margin-top:3px}
.delete-select{width:100%;padding:10px;margin:4px 0 6px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px;font:inherit}
.delete-dialog-actions{display:flex;gap:8px;margin-top:16px}.delete-dialog-actions button{flex:1;min-height:42px;padding:9px;border:1px solid var(--border);border-radius:9px;background:var(--bg3);color:var(--text);font:inherit;font-size:13px;font-weight:800;cursor:pointer}.delete-dialog-actions .danger{background:var(--accent);border-color:var(--accent);color:#fff}.delete-dialog-actions button:disabled{opacity:.55;cursor:wait}
.delete-dialog :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.search-box{background:var(--card);border:1px solid var(--border);padding:16px;border-radius:12px;margin-bottom:25px;box-shadow:0 4px 15px rgba(0,0,0,.1)}
*{box-sizing:border-box;margin:0;padding:0}:root{--bg:#0a0a0c;--bg2:#111116;--bg3:#1d1d26;--bg4:#2a2a38;--accent:#e50914;--accent-hover:#b30710;--text:#ffffff;--muted:#a0a0b0;--border:#262636;--card:#14141f;--primary-p:0%;--cloud-p:0%;--archive-p:0%}.light{--bg:#f4f5f7;--bg2:#ffffff;--bg3:#eef0f4;--bg4:#dbdee6;--text:#0a0a0c;--muted:#62627a;--border:#d2d5df;--card:#ffffff}body{font-family:'DM Sans',sans-serif;background:var(--bg);color:var(--text);min-height:100vh;overflow-x:hidden;transition:.2s}.topbar{background:var(--bg2);padding:0 4%;display:flex;align-items:center;height:68px;position:sticky;top:0;z-index:100;gap:15px;box-shadow:0 4px 20px rgba(0,0,0,0.4);border-bottom:1px solid var(--border)}.logo{font-size:18px;font-weight:900;letter-spacing:1px;color:var(--accent);display:flex;align-items:center;gap:8px;text-decoration:none;flex:1}.theme-btn{margin-left:auto;background:0 0;border:1px solid var(--border);border-radius:4px;padding:6px 12px;font-size:12px;font-weight:700;color:var(--text);cursor:pointer}.theme-btn:hover{background:var(--bg3)}.search-zone{padding:20px 4%;background:var(--bg)}.search-row{display:flex;gap:10px;flex-wrap:wrap}.search-wrap{flex:1;position:relative;min-width:200px}.s-icon{position:absolute;left:15px;top:50%;transform:translateY(-50%);color:var(--muted)}.search-input{width:100%;background:var(--bg2);border:1px solid var(--border);border-radius:4px;padding:12px 15px 12px 42px;color:var(--text);font-size:15px;outline:0}.search-btn{background:var(--accent);color:#fff;border:0;border-radius:4px;padding:12px 24px;font-weight:700;cursor:pointer}.main{padding:0 4% 40px;max-width:1400px;margin:0 auto}.stats-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:20px;margin-bottom:30px}.scard{background:var(--card);padding:24px;border-radius:8px;position:relative;box-shadow:0 8px 32px rgba(0,0,0,0.2);border:1px solid var(--border);transition:0.3s}.scard:hover{transform:translateY(-2px);box-shadow:0 12px 40px rgba(0,0,0,0.4)}.scard-label{font-size:12px;font-weight:700;color:var(--muted);margin-bottom:10px;text-transform:uppercase;letter-spacing:1px}.scard-val{font-size:36px;font-weight:900;color:var(--text);margin-bottom:8px;font-family:'Courier New',monospace}.scard-sub{font-size:13px;color:var(--muted);display:flex;justify-content:between;align-items:center}.big-stat{background:linear-gradient(135deg, var(--card) 0%, var(--bg2) 100%);padding:40px 20px;border-radius:8px;text-align:center;margin-bottom:30px;border:1px solid var(--border);box-shadow:0 10px 40px rgba(0,0,0,0.3)}.big-stat-val{font-size:72px;font-weight:900;color:var(--accent);margin-bottom:10px;letter-spacing:-1px;font-family:'Courier New',monospace}.big-stat-label{font-size:14px;color:var(--muted);font-weight:700;letter-spacing:3px;text-transform:uppercase}.custom-progress-container{width:100%;height:6px;background:var(--bg4);border-radius:3px;margin:12px 0 6px;overflow:hidden}.custom-progress-bar{height:100%;border-radius:3px;transition:width 1s cubic-bezier(0.4, 0, 0.2, 1)}.custom-progress-bar.primary-fill{background:#3399ff;width:var(--primary-p)}.custom-progress-bar.cloud_fill{background:#ff9933;width:var(--cloud-p)}.custom-progress-bar.archive-fill{background:#9933ff;width:var(--archive-p)}.mode-none .poster-box{display:none}
.empty{text-align:center;padding:80px 20px;color:var(--muted);grid-column:1/-1}.empty-icon{font-size:40px;margin-bottom:15px}.toast{position:fixed;bottom:20px;right:20px;background:var(--accent);color:#fff;padding:12px 20px;border-radius:4px;font-weight:700;z-index:300;transform:translateX(150%);transition:.3s}.toast.show{transform:translateX(0)}.toast.error{background:#000;border:1px solid var(--accent)}.login-bg{background:linear-gradient(rgba(0,0,0,.8) 0,rgba(0,0,0,.4) 50%,rgba(0,0,0,.8) 100%),url('https://assets.nflxext.com/ffe/siteui/vlv3/f841d4c7-10e1-40af-bcae-07a3f8dc141a/f6d7434e-d6de-4185-a6d4-c77a2d08737b/IN-en-20220502-popsignuptwoweeks-perspective_alpha_website_medium.jpg') center/cover;background-attachment:fixed;min-height:100vh;display:flex;flex-direction:column}.light .login-bg{background:linear-gradient(rgba(255,255,255,.85) 0,rgba(255,255,255,.6) 50%,rgba(255,255,255,.9) 100%),url('https://assets.nflxext.com/ffe/siteui/vlv3/f841d4c7-10e1-40af-bcae-07a3f8dc141a/f6d7434e-d6de-4185-a6d4-c77a2d08737b/IN-en-20220502-popsignuptwoweeks-perspective_alpha_website_medium.jpg') center/cover;background-attachment:fixed}.login-wrap{flex:1;display:flex;align-items:center;justify-content:center;padding:20px;min-height:calc(100vh - 68px)}.login-card{background:var(--card);padding:50px;border-radius:12px;width:100%;max-width:450px;box-shadow:0 15px 40px rgba(0,0,0,.3);border:1px solid var(--border)}.login-card h2{font-size:32px;margin-bottom:28px;color:var(--text)}.login-card input{width:100%;background:var(--bg);border:1px solid var(--border);padding:16px;color:var(--text);margin-bottom:16px;border-radius:6px;outline:none}.login-card input:focus{border-color:var(--accent)}.login-card .submit-btn{width:100%;background:var(--accent);color:#fff;border:0;padding:16px;font-weight:700;margin-top:24px;border-radius:6px;cursor:pointer}.err-box{background:#e87c03;color:#fff;padding:10px 20px;border-radius:4px;margin-bottom:16px}.success-box{background:#28a745;color:#fff;padding:10px 20px;border-radius:4px;margin-bottom:16px}.big-stat{background:var(--card);padding:40px 20px;border-radius:4px;text-align:center;margin-bottom:30px}.big-stat-val{font-size:64px;font-weight:900;color:var(--accent);margin-bottom:10px}.big-stat-label{font-size:16px;color:var(--muted);font-weight:700;letter-spacing:2px}.edit-modal{position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:200;display:flex;align-items:center;justify-content:center;opacity:0;visibility:hidden;pointer-events:none;transition:opacity .2s,visibility 0s linear .2s;overflow-y:auto;padding:20px 10px}.edit-modal.open{opacity:1;visibility:visible;pointer-events:all;transition:opacity .2s,visibility 0s}.em-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:25px;width:100%;max-width:480px;box-shadow:0 10px 30px rgba(0,0,0,.5);position:relative;margin:auto}.em-close{position:absolute;top:15px;right:20px;background:0 0;border:0;color:var(--muted);font-size:24px;cursor:pointer;z-index:10}.em-title{font-size:18px;font-weight:700;margin-bottom:20px;display:flex;align-items:center;gap:8px}.em-input{width:100%;background:var(--bg);border:1px solid var(--border);padding:12px;color:var(--text);margin-bottom:15px;border-radius:6px;outline:none;font-size:14px}.em-input:focus{border-color:var(--accent)}.thumb-preview-box{width:100%;aspect-ratio:16/9;background:var(--bg3);border:1px solid var(--border);border-radius:6px;margin-bottom:15px;overflow:hidden;position:relative;display:flex;align-items:center;justify-content:center}.t-prev-img{max-width:100%;max-height:100%;object-fit:contain}.em-upload-btn{display:block;text-align:center;background:var(--bg4);border:1px dashed var(--border);padding:12px;border-radius:6px;cursor:pointer;font-weight:700;font-size:13px;margin-bottom:20px;transition:0.2s}.em-upload-btn:hover{background:var(--bg3);border-color:var(--text)}.em-save-btn{width:100%;background:var(--accent);color:#fff;border:0;padding:14px;font-weight:700;border-radius:6px;cursor:pointer;font-size:15px;transition:0.2s}.em-save-btn:hover{background:var(--accent-hover)}.em-save-btn:disabled{opacity:.5;cursor:not-allowed}.cropper-container-box{width:100%;aspect-ratio:16/9;margin-bottom:15px;border-radius:6px;overflow:hidden;display:none;background:#000;position:relative}.cropper-container-box cropper-canvas{position:absolute;inset:0;width:100%;height:100%}

.target-preview{border:1px solid rgba(34,197,94,.45);border-radius:11px;background:var(--bg3);padding:12px;margin-top:10px;color:var(--text)}
.target-head{display:flex;align-items:flex-start;gap:12px;min-width:0}.target-image-wrap{flex:0 0 96px;min-width:0;text-align:center}
.target-image{position:relative;display:flex;align-items:center;justify-content:center;aspect-ratio:16/9;border-radius:8px;overflow:hidden;background:var(--bg4);color:var(--muted);font-size:22px}
.target-image img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.target-image-wrap small{display:block;color:var(--muted);font-size:10px;margin-top:4px}
.target-overline{display:block;color:var(--muted);font-size:10px;font-weight:800;letter-spacing:.7px;text-transform:uppercase;margin-bottom:4px}
.target-meta{min-width:0;flex:1}.target-name{font-size:15px;font-weight:800;line-height:1.35;overflow-wrap:anywhere}.target-badges{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px}
.target-badge{border-radius:6px;background:var(--bg4);color:var(--text);padding:4px 7px;font-size:10px;font-weight:800;overflow-wrap:anywhere}.target-badge.id{background:#39230b;color:#ffd58a}.target-badge.kind{background:#103b55;color:#c2eaff}
@media(max-width:480px){.target-image-wrap{flex-basis:76px}}

#editCombinedModal .file-editor{max-width:760px;max-height:calc(100dvh - 32px);overflow-y:auto;padding:0;border-radius:18px;background:var(--bg2);box-shadow:0 24px 70px rgba(0,0,0,.5)}
.file-editor-head{padding:25px 28px 21px;border-bottom:1px solid var(--border);background:linear-gradient(115deg,rgba(229,9,20,.10),transparent 68%)}
.file-editor-kicker{font-size:10px;letter-spacing:1.5px;text-transform:uppercase;font-weight:900;color:var(--accent)}
.file-editor-head .em-title{margin:7px 38px 5px 0;font-size:22px;line-height:1.2}.file-editor-head p,.file-editor-help{font-size:12px;line-height:1.55;color:var(--muted)}
#editCombinedModal .em-close{top:17px;right:18px;width:36px;height:36px;border:1px solid var(--border);border-radius:10px;background:var(--bg3);font-size:18px}
.file-editor-content{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:20px;padding:24px 28px}
.file-editor-section{min-width:0}.file-editor-section-head{display:flex;gap:10px;align-items:flex-start;margin-bottom:17px}.file-editor-number{display:grid;place-items:center;flex:none;width:29px;height:29px;border-radius:9px;background:rgba(229,9,20,.12);color:var(--accent);font-size:11px;font-weight:900}.file-editor-section-head h3{font-size:14px;line-height:1.3}.file-editor-section-head p{font-size:11px;color:var(--muted);margin-top:3px;line-height:1.4}
.file-editor-field{display:block;margin-bottom:15px;font-size:12px;font-weight:700;color:var(--text)}.file-editor-field .em-input{margin:7px 0 0;border-radius:9px;font-family:inherit;line-height:1.4}.file-editor-field small{display:block;margin-top:6px;color:var(--muted);font-weight:400;line-height:1.45}.file-editor-field select{cursor:pointer}
.file-editor-art{padding:16px;border:1px solid var(--border);border-radius:13px;background:var(--card)}.file-editor-art .thumb-preview-box,.file-editor-art .cropper-container-box{border-radius:9px;margin-bottom:12px}.file-editor-art .thumb-preview-box{color:var(--muted);font-size:12px;text-align:center}.file-editor-art .em-upload-btn{position:relative;overflow:hidden;margin:0;padding:11px;border-radius:9px;background:var(--bg3)}.file-editor-art .em-upload-btn:focus-within{outline:2px solid var(--accent);outline-offset:2px}.file-editor-art input[type=file]{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}.file-editor-art .file-editor-help{margin-top:9px;overflow-wrap:anywhere}
.file-editor-group{border-top:1px solid var(--border);padding:20px 28px}.file-editor-group-row{display:flex;gap:8px;align-items:flex-end}.file-editor-group-row label{flex:1;min-width:0;margin:0}.file-editor-group button,.file-editor-retry{border:1px solid var(--border);border-radius:9px;background:var(--bg3);color:var(--text);padding:11px 14px;font-family:inherit;font-size:12px;font-weight:700;cursor:pointer}.file-editor-group button:disabled,.file-editor-retry:disabled{opacity:.5;cursor:not-allowed}.file-editor-group-status{font-size:12px;line-height:1.5;color:var(--muted);margin-top:9px;overflow-wrap:anywhere}.file-editor-group-status.error,.file-editor-load.error{color:#e75a64}.file-editor-group-confirm{display:flex;gap:8px;align-items:flex-start;font-size:12px;line-height:1.5;margin:10px 0}.file-editor-group-confirm input{margin-top:3px}.file-editor-group-preview[hidden],.file-editor-group-confirm[hidden],.file-editor-retry[hidden]{display:none}.file-editor-load{font-size:12px;color:var(--muted);margin-top:8px}.file-editor-retry{margin-top:8px}
.file-editor-footer{display:flex;align-items:center;justify-content:flex-end;gap:10px;padding:16px 28px;border-top:1px solid var(--border)}.file-editor-footer button{font-family:inherit}.file-editor-cancel{background:var(--bg3);border:1px solid var(--border);border-radius:9px;padding:12px 18px;color:var(--text);font-size:13px;font-weight:700;cursor:pointer}.file-editor-footer .em-save-btn{width:auto;min-width:150px;border-radius:9px;padding:12px 20px;font-size:13px}
@media(max-width:600px){#editCombinedModal .file-editor{max-height:calc(100dvh - 20px)}.file-editor-head{padding:21px 18px 17px}.file-editor-content{grid-template-columns:1fr;gap:8px;padding:20px 18px}.file-editor-group{padding:18px}.file-editor-footer{padding:14px 18px}.file-editor-footer .em-save-btn{flex:1;min-width:0}}


.poster-admin{position:absolute;bottom:0;left:0;right:0;display:flex;flex-wrap:wrap;gap:6px;padding:8px;background:transparent;opacity:0;visibility:hidden;transform:translateY(8px);transition:opacity .2s ease,transform .22s ease;pointer-events:none;z-index:4}
.file-card.admin-active .poster-admin{opacity:1;visibility:visible;transform:translateY(0);pointer-events:all}
.text-admin-row{display:none;gap:5px;padding:5px 11px 0;flex-wrap:wrap}
.admin-row{display:flex;gap:6px;width:100%}
.poster-admin .show-group-btn{display:block;position:static;transform:none;flex:1;min-width:0;padding:6px 0;border-radius:6px;font-size:11px;box-shadow:none;backdrop-filter:none;-webkit-backdrop-filter:none}
.file-card.admin-active .text-admin-row{display:flex}
.text-file-trigger:focus-visible,.grp-textinfo[role=button]:focus-visible,.grp-openhead[data-text-trigger]:focus-visible{outline:2px solid var(--accent);outline-offset:-3px}
.file-poster-trigger,.group-poster-trigger{position:absolute;inset:0;z-index:3;width:100%;height:100%;border:0;padding:0;background:transparent;cursor:pointer}
.file-poster-trigger:focus-visible,.group-poster-trigger:focus-visible{outline:3px solid var(--accent);outline-offset:-4px}
.fc-name:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.btn-edit,.btn-del{flex:1;min-width:0;padding:6px 0;border-radius:6px;font-size:11px;font-weight:700;white-space:nowrap;cursor:pointer;transition:background .12s,transform .1s;border:none;text-shadow:0 1px 3px rgba(0,0,0,.5)}
.btn-edit{background:#30313a;color:#fff;border:1px solid #777984}
.btn-edit:hover{background:#484a55;border-color:#a4a6af}
.btn-del{background:#d40813;color:#fff;border:1px solid rgba(255,255,255,.22)}
.btn-del:hover{background:#ff2330;border-color:#ff2330}

.light .btn-edit{background:#fff;color:var(--text);border-color:rgba(10,10,12,.16);box-shadow:0 2px 8px rgba(0,0,0,.12);text-shadow:none}
.light .btn-edit:hover{background:var(--bg3);color:var(--accent);border-color:var(--accent)}
.light .btn-del{background:var(--accent);color:#fff;border-color:var(--accent)}
.light .btn-del:hover{background:var(--accent-hover);border-color:var(--accent-hover)}


.res-grid{display:grid;grid-template-columns:1fr;gap:4px;margin-bottom:24px}
@media(min-width:600px){.res-grid{grid-template-columns:repeat(3,1fr);gap:14px}}
.res-grid.mode-none .poster-box{display:none}


.file-card{background:var(--card);border-radius:10px;overflow:hidden;border:1px solid var(--border);display:flex;flex-direction:column;transition:all .3s cubic-bezier(.25,.8,.25,1);cursor:pointer;position:relative;box-shadow:0 4px 10px rgba(0,0,0,0.2)}
.file-card:hover{transform:translateY(-6px) scale(1.02);border-color:var(--accent);box-shadow:0 15px 35px rgba(0,0,0,.6),0 0 15px rgba(229,9,20,.3);z-index:2}
.file-card:active{transform:scale(.96);transition:transform .1s}


@keyframes cardEnter{
  0%  {opacity:0;transform:translateY(36px) scale(0.93)}
  55% {opacity:1;transform:translateY(-5px) scale(1.015)}
  75% {transform:translateY(2px) scale(0.998)}
  100%{opacity:1;transform:translateY(0) scale(1)}
}
.card-enter{opacity:0}
.card-enter.card-visible{animation:cardEnter .6s cubic-bezier(.34,1.2,.64,1) forwards}
@media(prefers-reduced-motion:reduce){.card-enter{opacity:1}.card-enter.card-visible{animation:none}}


.poster-box{position:relative;padding-top:56.25%;background:linear-gradient(90deg, var(--bg3) 0px, var(--bg4) 50%, var(--bg3) 100%);background-size:200% 100%;animation:shimmer 1.5s infinite linear;overflow:hidden;width:100%}
@keyframes shimmer{0%{background-position:200% 0}100%{background-position:-200% 0}}


.fc-poster{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity .3s ease,transform .5s cubic-bezier(.25,1,.5,1)}
.fc-poster.loaded{opacity:1}
.file-card:hover .fc-poster{transform:scale(1.08)}

.thumb-error{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;background:#1f1f1f;z-index:2}
.poster-top{position:absolute;top:0;left:0;right:0;display:flex;align-items:center;gap:5px;padding:8px;z-index:3}
.type-chip{background:#500724;color:#f9a8d4;border:1px solid #ec4899;border-radius:5px;padding:3px 9px;font-size:10px;font-weight:800;letter-spacing:.8px;line-height:1.4}
.size-chip{background:#2e1065;color:#c4b5fd;border:1px solid #8b5cf6;border-radius:5px;padding:3px 8px;font-size:10px;font-weight:800;line-height:1.4}.dur-chip{background:#042f2e;color:#5eead4;border:1px solid #14b8a6;border-radius:5px;padding:3px 8px;font-size:10px;font-weight:800;letter-spacing:.3px;line-height:1.4;font-variant-numeric:tabular-nums}.dur-chip::before{content:"\\23F1\\00a0";font-size:9px;opacity:.75}.tc-dur{background:#042f2e;color:#5eead4;border:1px solid #14b8a6;border-radius:5px;padding:2px 8px;font-size:11px;font-weight:800;line-height:1.5;font-variant-numeric:tabular-nums}.tc-dur::before{content:"\\23F1\\00a0";font-size:10px}.res-chip{background:#082f49;color:#7dd3fc;border-radius:5px;padding:3px 8px;font-size:10px;font-weight:800;letter-spacing:.3px;border:1px solid #0ea5e9;line-height:1.4}.tc-res{background:#082f49;color:#7dd3fc;border:1px solid #0ea5e9;border-radius:5px;padding:2px 8px;font-size:11px;font-weight:800;line-height:1.5}
.res-chip,.tc-res{max-width:100%;min-width:0;overflow-wrap:anywhere}
.source-pill{margin-left:auto;border-radius:20px;padding:3px 8px;font-size:9px;font-weight:700;letter-spacing:.4px;display:inline-flex;align-items:center;gap:4px}
.source-pill.primary{background:#14532d;color:#4ade80;border:1px solid #22c55e}
.source-pill.cloud{background:#1e3a5f;color:#93c5fd;border:1px solid #60a5fa}
.source-pill.archive{background:#7c2d12;color:#fdba74;border:1px solid #fb923c}
.source-dot{width:5px;height:5px;border-radius:50%;flex-shrink:0}
.primary .source-dot{background:#22c55e;box-shadow:0 0 4px #22c55e}
.cloud .source-dot{background:#60a5fa;box-shadow:0 0 4px #60a5fa}
.archive .source-dot{background:#fb923c;box-shadow:0 0 4px #fb923c}
.source-pill.master{background:#3b0764;color:#d8b4fe;border:1px solid #a855f7}
.master .source-dot{background:#a855f7;box-shadow:0 0 4px #a855f7}
.show-group-btn{display:none;position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);z-index:3;padding:8px 14px;border-radius:10px;border:0;background:#7c3aed;color:#fff;font-size:12px;font-weight:700;cursor:pointer;box-shadow:0 6px 18px rgba(0,0,0,.45);white-space:nowrap}
.file-card.group-peek .show-group-btn{display:block}
.file-card.admin-active .show-group-btn{display:block;top:34%}
.sgm-title{font-size:17px;font-weight:800;margin:2px 0 8px;letter-spacing:.2px}
.sgm-meta{display:flex;gap:8px;align-items:center;margin:0 0 12px;flex-wrap:wrap}
.sgm-gid{background:#3b0764;color:#d8b4fe;border:1px solid #a855f7;border-radius:20px;padding:3px 10px;font-size:10px;font-weight:800;letter-spacing:.5px}
.sgm-count{background:rgba(168,85,247,.18);color:#c4b5fd;border:1px solid rgba(168,85,247,.4);border-radius:20px;padding:3px 10px;font-size:10px;font-weight:800;letter-spacing:.5px}
.sgm-list{display:flex;flex-direction:column;gap:10px}
.sgm-item{border:1px solid var(--border,rgba(255,255,255,.1));border-radius:14px;overflow:hidden;background:rgba(255,255,255,.03)}
.sgm-item .file-card{border:0;border-radius:0;box-shadow:none;margin:0}
.sgm-actions{display:flex;gap:8px;padding:8px 10px;border-top:1px solid rgba(255,255,255,.07)}
.sgm-actions a{flex:1;text-align:center;padding:9px 10px;border-radius:10px;font-size:12px;font-weight:700;text-decoration:none;cursor:pointer;font-family:inherit}
.sgm-watch{background:#2563eb;color:#fff}
.sgm-dl{background:rgba(255,255,255,.12);color:var(--text,#e5e7eb)}
.sgm-close{width:100%;padding:11px;border-radius:12px;border:1px solid var(--border,rgba(255,255,255,.2));background:transparent;color:var(--text,#e5e7eb);cursor:pointer;font-size:13px;font-weight:700;font-family:inherit;margin-top:12px}
.sg-inline{grid-column:1/-1;width:100%;margin:8px 0}
.show-group-btn.sg-on{background:rgba(239,68,68,.18);border-color:rgba(239,68,68,.45);color:#f87171}

.fc-body{padding:10px 11px 12px;flex:1;display:flex;flex-direction:column;justify-content:center}
.fc-name{color:var(--text);font-family:inherit;font-size:12.5px;font-weight:600;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;cursor:pointer;transition:color .18s;text-decoration:none;text-align:left;border:0;padding:0;background:none;width:fit-content;max-width:100%}
.fc-name:hover{color:var(--accent);text-decoration:underline;text-decoration-color:var(--accent);text-underline-offset:2px}

.fc-text-info{display:flex;align-items:center;gap:6px;padding:10px 11px 0;flex-wrap:wrap;margin-bottom:4px}
.tc-type{background:#500724;color:#f9a8d4;border:1px solid #ec4899;border-radius:5px;padding:2px 8px;font-size:10px;font-weight:800;letter-spacing:.8px}
.tc-size{background:#2e1065;color:#c4b5fd;border:1px solid #8b5cf6;border-radius:5px;padding:2px 8px;font-size:11px;font-weight:800;line-height:1.5}

.spin-wrap{display:flex;flex-direction:column;align-items:center;gap:16px;padding:60px 20px;color:var(--muted);grid-column:1/-1}
.spinner{width:36px;height:36px;border:3px solid var(--border);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}


.pagination{display:none;align-items:center;justify-content:center;gap:12px;margin-top:8px;padding-bottom:20px}
.pg-btn{background:var(--bg4);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:8px 18px;font-size:12px;font-weight:700;cursor:pointer;transition:background .15s,transform .15s,box-shadow .15s}
.pg-btn:disabled{background:var(--bg3);color:var(--muted);cursor:not-allowed;opacity:.45}
.pg-btn:not(:disabled):hover{background:var(--accent);color:#fff;border-color:var(--accent);box-shadow:0 4px 16px rgba(229,9,20,.35)}
.pg-btn:not(:disabled):active{transform:scale(.93);box-shadow:none}
.pg-info{color:var(--muted);font-size:12px;font-weight:600}


.act-card{background:var(--card);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:transform .22s cubic-bezier(.4,0,.2,1),border-color .22s,box-shadow .22s;cursor:pointer;box-shadow:0 4px 10px rgba(0,0,0,0.2)}
.act-card:hover{transform:translateY(-6px);border-color:rgba(229,9,20,.6);box-shadow:0 8px 22px rgba(229,9,20,.25)}
.act-card:active{transform:scale(0.95);transition:transform .1s}


.act-poster{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;transition:transform .4s cubic-bezier(.4,0,.2,1)}
.act-card:hover .act-poster{transform:scale(1.1)}
.act-text-card:active{transform:scale(0.98);transition:transform .06s}
.act-card:active,.act-card.is-opening,.act-text-card:active,.act-text-card.is-opening{border-color:var(--accent)!important;box-shadow:0 0 0 2px rgba(229,9,20,.4),0 0 20px rgba(229,9,20,.45)!important}
.act-card:active .act-name,.act-card.is-opening .act-name,.act-text-card:active .act-name,.act-text-card.is-opening .act-name{color:var(--accent)!important;text-shadow:0 0 12px rgba(229,9,20,.75)}
.back-pill-btn{display:inline-flex;align-items:center;gap:7px;background:var(--bg3);color:var(--text);border:1.5px solid var(--border);border-radius:10px;padding:9px 16px;font-size:13px;font-weight:800;font-family:inherit;text-decoration:none;cursor:pointer;white-space:nowrap;transition:border-color .15s,color .15s,background .15s,box-shadow .15s}
.back-pill-btn:hover{border-color:var(--accent);color:var(--accent);background:rgba(229,9,20,.08);box-shadow:0 0 14px rgba(229,9,20,.28)}
.back-pill-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.back-pill-btn:active,.back-pill-btn.is-backing{color:#fff!important;background:var(--accent)!important;border-color:var(--accent)!important;box-shadow:0 0 20px 3px rgba(229,9,20,.65)!important}
.cat-cdd{position:relative;width:100%}
.cat-native-select{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none;margin:0;padding:0}
.cat-cdd-btn{width:100%;display:flex;align-items:center;justify-content:space-between;gap:10px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:9px;padding:12px 13px;font:inherit;font-size:14px;font-weight:600;line-height:1.4;cursor:pointer;text-align:left;transition:border-color .18s,box-shadow .18s,background .18s}
.cat-cdd-btn:hover,.cat-cdd.open .cat-cdd-btn{border-color:var(--accent)}
.cat-cdd-btn:focus-visible,.cat-cdd.open .cat-cdd-btn{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(229,9,20,.14)}
.cat-cdd-val{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cat-cdd-arrow{font-size:10px;color:var(--muted);transition:transform .2s ease,color .18s;flex-shrink:0}
.cat-cdd.open .cat-cdd-arrow{transform:rotate(180deg);color:var(--accent)}
.cat-cdd-menu{position:absolute;top:calc(100% + 6px);left:0;right:0;z-index:80;background:var(--bg2);border:1.5px solid var(--border);border-radius:11px;padding:4px;box-shadow:0 12px 32px rgba(0,0,0,.45);display:none}
.cat-cdd.open .cat-cdd-menu{display:block}
.cat-cdd-opt{width:100%;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border:0;border-radius:8px;background:transparent;color:var(--text);font:inherit;font-size:13px;font-weight:700;text-align:left;cursor:pointer;transition:background .12s,color .12s}
.cat-cdd-opt:hover,.cat-cdd-opt:focus-visible{outline:none;background:var(--bg3);color:var(--accent)}
.cat-cdd-opt.selected{background:rgba(229,9,20,.12);color:var(--accent)}
.cat-cdd-dot{width:15px;height:15px;border-radius:50%;border:2px solid var(--border);flex-shrink:0;display:grid;place-items:center}
.cat-cdd-opt.selected .cat-cdd-dot{border-color:var(--accent)}
.cat-cdd-opt.selected .cat-cdd-dot::after{content:'';width:6px;height:6px;border-radius:50%;background:var(--accent)}
"""

CSS += THEME_TOKENS + WEB_SKIN

JS = """
(function(){if(localStorage.getItem('theme')==='light')document.documentElement.classList.add('light')})();
function toggleThemeFixed(){var l=document.documentElement.classList.toggle('light');localStorage.setItem('theme',l?'light':'dark');}
var sidebarPreviousFocus=null,sidebarPreviousOverflow='';
function openSidebar(){
    var sidebar=document.getElementById('sidebar'),button=document.getElementById('hamBtn');
    if(!sidebar||!button||sidebar.classList.contains('open'))return;
    sidebarPreviousFocus=document.activeElement;sidebarPreviousOverflow=document.body.style.overflow;
    document.body.style.overflow='hidden';sidebar.inert=false;sidebar.setAttribute('aria-hidden','false');
    button.setAttribute('aria-expanded','true');button.setAttribute('aria-label','Close navigation menu');
    sidebar.classList.add('open');button.classList.add('open');
    var firstLink=sidebar.querySelector('.sb-link');
    if(firstLink)firstLink.focus({preventScroll:true});
}
function toggleSidebar(){
    var sidebar=document.getElementById('sidebar');
    if(sidebar)sidebar.classList.contains('open')?closeSidebar():openSidebar();
}
function closeSidebar(){
    var sidebar=document.getElementById('sidebar'),button=document.getElementById('hamBtn');
    if(!sidebar||!button||!sidebar.classList.contains('open'))return;
    sidebar.classList.remove('open');button.classList.remove('open');
    button.setAttribute('aria-expanded','false');button.setAttribute('aria-label','Open navigation menu');
    document.body.style.overflow=sidebarPreviousOverflow;
    if(sidebarPreviousFocus&&sidebarPreviousFocus.isConnected)sidebarPreviousFocus.focus({preventScroll:true});
    sidebar.inert=true;sidebar.setAttribute('aria-hidden','true');sidebarPreviousFocus=null;
}
document.addEventListener('keydown',function(event){
    var sidebar=document.getElementById('sidebar');
    if(!sidebar||!sidebar.classList.contains('open'))return;
    if(event.key==='Escape'){event.preventDefault();closeSidebar();return;}
    if(event.key!=='Tab')return;
    var button=document.getElementById('hamBtn');
    var items=(button?[button]:[]).concat(Array.from(sidebar.querySelectorAll('a[href]')));
    if(!items.length){event.preventDefault();return;}
    var index=items.indexOf(document.activeElement);
    var next=index<0?(event.shiftKey?items.length-1:0):(index+(event.shiftKey?-1:1)+items.length)%items.length;
    event.preventDefault();items[next].focus();
});

async function fetchGroupPreview(id,signal){
    var r=await fetch('/api/group/preview?id='+encodeURIComponent(id),{cache:'no-store',signal:signal});
    var d={};try{d=await r.json();}catch(e){}
    if(!r.ok||d.error){var err=new Error(d.error||('HTTP '+r.status));err.status=r.status;throw err;}
    var g=d.group;
    if(!g||String(g.id)!==id||!(/^[0-9a-f]{64}$/).test(g.signature||''))throw new Error('Could not verify this group. Please try again.');
    return g;
}
function targetEscape(value){
    return String(value == null ? '' : value).replace(/[&<>"']/g,function(c){return '&#'+c.charCodeAt(0)+';';});
}
function targetPreviewHtml(g){
    var url=String(g.cover||''),safe=url.indexOf('/api/thumb?')===0||url.indexOf('/api/group/thumb?')===0;
    var image=safe?'<img src="'+targetEscape(url)+'" alt="Group thumbnail" onerror="this.hidden=true;this.parentElement.nextElementSibling.textContent=&quot;No image&quot;">':'';
    var kind=g.group_type==='series'?'Series / episodes':'Quality versions';
    return '<div class="target-preview"><div class="target-head"><div class="target-image-wrap">'+
        '<div class="target-image"><span aria-hidden="true">&#127916;</span>'+image+'</div><small>'+targetEscape(safe?(g.cover_label||'Preview'):'No image')+'</small></div>'+
        '<div class="target-meta"><span class="target-overline">Destination group</span><div class="target-name">'+targetEscape(g.name||'Untitled group')+'</div>'+
        '<div class="target-badges"><span class="target-badge id">GROUP #'+targetEscape(g.id)+'</span><span class="target-badge kind">'+targetEscape(kind)+'</span>'+
        '<span class="target-badge">'+targetEscape(g.count)+' files</span></div></div></div></div>';
}
var activeFid = '', activeCol = '', cropperInstance = null, fileSaveInProgress = false, fileImageReading = false;
var fileEditorSeq=0,fileEditorLoaded=false,fileGroupReady=false,fileEditorGroup='',fileEditorTarget=null,fileGroupSeq=0,fileGroupAbort=null;

var _thumbRetries = {};
function handleThumbError(fileId) {
    var img = document.getElementById('img-poster-' + fileId);
    var tries = _thumbRetries[fileId] || 0;
    
    
    
    if (img && tries < 8) {
        _thumbRetries[fileId] = tries + 1;
        var oldErr = document.getElementById('thumb-err-' + fileId);
        if (oldErr) oldErr.remove();
        img.style.opacity = '0';
        var col = 'primary';
        try { col = new URL(img.src, window.location.origin).searchParams.get('col') || 'primary'; } catch (e) {}
        setTimeout(function () {
            var current = document.getElementById('img-poster-' + fileId);
            if (current) current.src = freshThumbUrl(fileId, col);
        }, Math.min(15000, 2000 + tries * 2000));
        return;
    }
    if (img) { img.style.opacity = '0'; }
    var errBox = document.getElementById('thumb-err-' + fileId);
    if (!errBox) {
        var box = document.getElementById('poster-box-' + fileId);
        if (box) {
            var div = document.createElement('div');
            div.id = 'thumb-err-' + fileId;
            div.className = 'thumb-error';
            div.innerHTML = '<div style=\"position:absolute; inset:0; display:flex; flex-direction:column; align-items:center; justify-content:center; background:#1f1f1f; padding:10px;\"><span style=\"font-size:11px; color:var(--muted); text-align:center;\">Thumbnail failed to load</span></div>';
            box.appendChild(div);
        }
    }
}

function freshThumbUrl(fileId, col) {
    return '/api/thumb?file_id='+encodeURIComponent(fileId)+'&col='+encodeURIComponent(col||'primary')+'&v='+Date.now()+'-'+Math.random().toString(36).slice(2);
}
var _tt;
function showToast(m,t){
    t=t||'success';
    var x=document.getElementById('toast');
    if(!x){x=document.createElement('div');x.id='toast';x.className='toast';document.body.appendChild(x);}
    x.textContent=m;x.className='toast '+t+' show';
    clearTimeout(_tt);
    _tt=setTimeout(function(){x.classList.remove('show');},3000);
}

function setFileMenu(card,open){
    card.classList.toggle('admin-active',open);
    var trigger=card.querySelector('.file-poster-trigger')||card.querySelector('.text-file-trigger')||(card.matches('.text-file-trigger')?card:null);
    if(trigger)trigger.setAttribute('aria-expanded',open?'true':'false');
}
function setGroupMenu(card,open){
    card.classList.toggle('grp-active',open);
    card.querySelectorAll('.group-poster-trigger,.grp-textinfo[role=button],.grp-openhead[data-text-trigger]').forEach(function(b){b.setAttribute('aria-expanded',open?'true':'false');});
}
function toggleAdminBtns(card,e){
    if(e)e.stopPropagation();if(!card)return;
    var isActive=card.classList.contains('admin-active');
    document.querySelectorAll('.grp-card.grp-active').forEach(function(c){setGroupMenu(c,false);});
    document.querySelectorAll('.file-card.admin-active').forEach(function(c){setFileMenu(c,false);});
    if(!isActive)setFileMenu(card,true);
}
function textFileClick(card,e){
    if(e.target.closest('.fc-name,.text-admin-row'))return;
    toggleAdminBtns(card,e);
}
function textFileKey(card,e){
    if(e.target!==card||!(e.key==='Enter'||e.key===' '))return;
    e.preventDefault();e.stopPropagation();
    if(typeof selMode!=='undefined'&&selMode&&typeof toggleSel==='function')toggleSel(card);
    else toggleAdminBtns(card,e);
}

function posterTap(card,e){
    if(e)e.stopPropagation();if(!card)return;
    if(card.querySelector('.poster-admin')){toggleAdminBtns(card,e);return;}
    var was=card.classList.contains('group-peek');
    document.querySelectorAll('.file-card.group-peek').forEach(function(c){c.classList.remove('group-peek');});
    if(!was)card.classList.add('group-peek');
}
function sgWatch(fid){
    window.open('/setup_stream?file_id='+encodeURIComponent(fid||'')+'&mode=watch','_blank','noopener');
}
function sgEsc(x){return String(x==null?'':x).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}
function sgBuildGroup(d){
    
    var g0=d.group||{},isSeries=(g0.type==='series')||!!(d.episodes&&d.episodes.length);
    var raws=[];
    if(d.episodes&&d.episodes.length){
        d.episodes.forEach(function(ep,ei){
            (ep.items||[]).forEach(function(it,ii){raws.push({it:it,epLabel:ep.label||ep.custom||('E'+(ei+1)),pos:ii+1});});
        });
    }else{
        (d.items||[]).forEach(function(it,ii){raws.push({it:it,epLabel:'',pos:ii+1});});
    }
    var variants=raws.map(function(r){
        var it=r.it,fid=String(it.file_id||'');
        return {
            file_id:fid,
            name:it.name||'Untitled',
            size:it.size||'',
            duration:it.duration||'',
            res:it.label||it.res||'',
            raw_collection:'master',
            tg_thumb:'/api/thumb?file_id='+encodeURIComponent(fid)+'&col=master',
            gid:String(g0.id||''),
            group_type:isSeries?'series':String(g0.type||'quality'),
            episode_label:r.epLabel,
            episode_position:r.pos
        };
    });
    var chips=Object.create(null);
    if(isSeries){
        raws.forEach(function(r){if(r.epLabel)chips[r.epLabel]=(chips[r.epLabel]||0)+1;});
    }else{
        (d.items||[]).forEach(function(it){var l=it.label||'';if(l)chips[l]=(chips[l]||0)+1;});
    }
    var common='';
    if(variants.length&&variants.every(function(v){return v.duration&&v.duration===variants[0].duration;}))common=variants[0].duration;
    return {
        key:'sg-'+String(g0.id||'0'),
        gid:String(g0.id||''),
        num:g0.num,
        name:g0.name||'',
        title:sgEsc(g0.name||('Group '+(g0.num||g0.id||''))),
        group_type:isSeries?'series':String(g0.type||'quality'),
        count:variants.length,
        episode_count:isSeries?(g0.episode_count||variants.length):null,
        chips:Object.keys(chips).map(function(l){return {label:l,count:chips[l]};}),
        duration:common,
        tg_thumb:variants.length?variants[0].tg_thumb:'',
        variants:variants,
        manual:false,
        read_only_group:true,
        truncated:!!g0.truncated
    };
}
function sgRow(it,epLabel,group){
    
    var mode=(typeof pMode!=='undefined'&&pMode)?pMode:'tg';
    var raw=String(it.file_id||'');
    var f={
        file_id:raw,
        name:it.name||'Untitled',
        size:it.size||'',
        duration:it.duration||'',
        res:it.label||it.res||'',
        tg_thumb:'/api/thumb?file_id='+encodeURIComponent(raw)+'&col=master',
        raw_collection:'master',
        gid:(group&&group.id)||'',
        group_type:(group&&group.type)||'',
        episode_label:epLabel||''
    };
    var card=(typeof renderMediaFile==='function')
        ? renderMediaFile(f,mode,{nested:true,play:"sgWatch('"+raw.replace(/'/g,'')+"')"})
        : '<div style="padding:12px;font-size:13px;font-weight:600">'+sgEsc(f.name)+'</div>';
    var fid=encodeURIComponent(raw);
    return '<div class="sgm-item">'+card+'<div class="sgm-actions">'+
        '<a class="sgm-watch" href="/setup_stream?file_id='+fid+'&mode=watch" target="_blank" rel="noopener">&#9654; Watch</a>'+
        '<a class="sgm-dl" href="/setup_stream?file_id='+fid+'&mode=download">&#11015; Download</a>'+
        '</div></div>';
}
function toggleShowGroup(btn,fid){
    
    
    var card=btn&&btn.closest?btn.closest('.file-card'):null;
    if(!card||!card.parentNode)return;
    if(card.closest('.grp-card'))return;   
    var next=card.nextElementSibling;
    if(next&&next.classList&&next.classList.contains('sg-inline')){
        next.remove();card.style.display='';btn.classList.remove('sg-on');return;   
    }
    document.querySelectorAll('.sg-inline').forEach(function(p){
        if(p._srcCard)p._srcCard.style.display='';
        if(p._sgClose&&p._sgClose.parentNode)p._sgClose.remove();
        p.remove();
    });
    document.querySelectorAll('.show-group-btn.sg-on').forEach(function(b){b.classList.remove('sg-on');});
    if(card._sgLoading)return;
    card._sgLoading=1;
    card.style.display='none';   
    var ac=(window.AbortController)?new AbortController():null;
    var to=ac?setTimeout(function(){try{ac.abort();}catch(e){}},10000):null;
    fetch('/api/file/switches?file_id='+encodeURIComponent(fid||''),ac?{signal:ac.signal}:undefined).then(function(r){return r.json();}).then(function(d){
        card._sgLoading=0;
        if(to)clearTimeout(to);
        if(!d||!d.group||!card.parentNode){card.style.display='';return;}
        
        document.querySelectorAll('.sg-inline').forEach(function(p){
            if(p._sgObs){try{p._sgObs.disconnect();}catch(e){}}
            if(p._srcCard)p._srcCard.style.display='';
            p.remove();
        });
        var chk=card.nextElementSibling;
        if(chk&&chk.classList&&chk.classList.contains('sg-inline')){chk.remove();card.style.display='';return;}
        var panel=document.createElement('div');
        panel.className='sg-inline';
        panel._srcCard=card;
        card.parentNode.insertBefore(panel,card.nextSibling);
        btn.classList.add('sg-on');
        var g=sgBuildGroup(d);
        if(typeof groupHtml==='function'&&typeof openGroups!=='undefined'&&typeof renderMediaFile==='function'){
            try{
                openGroups[g.key]=1;
                panel.innerHTML=groupHtml(g);
                if(typeof staggerCards==='function'){staggerCards(panel);}
                else{panel.querySelectorAll('.card-enter').forEach(function(c){c.classList.remove('card-enter');});}
                
                var gc=panel.querySelector('.grp-card');
                if(gc&&window.MutationObserver){
                    var mo=new MutationObserver(function(){
                        if(!gc.classList.contains('open')){
                            if(panel._sgObs){try{panel._sgObs.disconnect();}catch(e){}}
                            if(panel.parentNode)panel.remove();
                            card.style.display='';
                            btn.classList.remove('sg-on');
                        }
                    });
                    mo.observe(gc,{attributes:true,attributeFilter:['class']});
                    panel._sgObs=mo;
                }
                return;
            }catch(e){}}
        var rows=[];
        if(d.episodes&&d.episodes.length){
            d.episodes.forEach(function(ep){
                (ep.items||[]).forEach(function(it){rows.push(sgRow(it,ep.label||ep.custom||'',d.group));});
            });
        }else{
            (d.items||[]).forEach(function(it){rows.push(sgRow(it,'',d.group));});
        }
        panel.innerHTML=rows.length?rows.join(''):'No group files found.';
        var cb=document.createElement('button');
        cb.className='sgm-close';cb.textContent='Close';
        cb.addEventListener('click',function(){
            if(panel.parentNode)panel.remove();
            card.style.display='';
            btn.classList.remove('sg-on');
        });
        panel._sgClose=cb;
        panel.appendChild(cb);
    }).catch(function(){card._sgLoading=0;if(to)clearTimeout(to);card.style.display='';});
}
document.addEventListener('click',function(){
    document.querySelectorAll('.file-card.admin-active').forEach(function(c){setFileMenu(c,false);});
    document.querySelectorAll('.file-card.group-peek').forEach(function(c){c.classList.remove('group-peek');});
});

async function deleteFile(fid,col){
    var copies=[col];
    try{
        var r=await fetch('/api/file_copies?file_id='+encodeURIComponent(fid));
        if(r.ok){var d=await r.json();if(d&&d.copies&&d.copies.length)copies=d.copies;}
    }catch(e){}
    deleteScopeModal(fid,col,copies);
}
function deleteScopeModal(fid,col,copies){
    var old=document.getElementById('deleteScopeModal');if(old)old.remove();
    var labels={primary:'Primary',cloud:'Cloud',archive:'Archive',master:'All'};
    var sources=['primary','cloud','archive'].filter(function(c){return copies.indexOf(c)>=0;});
    var opts=[{k:'all',t:'Delete from everywhere',d:'Every collection copy goes to the Recycle Bin.'}];
    if(copies.indexOf('master')>=0)opts.push({k:'master',t:'Hide from All only',d:'Hide from Search and groups; other collection copies stay safe.'});
    sources.forEach(function(c){opts.push({k:c,t:'From '+labels[c]+' only',d:'Move only this copy to the Recycle Bin.'});});
    if(sources.length)opts.push({k:'permanent',t:'Direct permanent delete',d:'Delete one selected collection copy without sending it to the Recycle Bin.'});
    var def=opts.some(function(o){return o.k===col;})?col:'all';
    var rows=opts.map(function(o){return '<label class="delete-choice"><input type="radio" name="delScope" value="'+o.k+'"'+(o.k===def?' checked':'')+'><span><b>'+o.t+'</b><small>'+o.d+'</small></span></label>';}).join('');
    var options=sources.map(function(c){return '<option value="'+c+'"'+(c===col?' selected':'')+'>'+labels[c]+'</option>';}).join('');
    var wrap=document.createElement('div');wrap.id='deleteScopeModal';wrap.className='delete-dialog';
    wrap.setAttribute('role','dialog');wrap.setAttribute('aria-modal','true');wrap.setAttribute('aria-labelledby','dsTitle');
    wrap.innerHTML='<div class="delete-dialog-card"><div id="dsChoose"><h2 id="dsTitle">Delete — from where?</h2><p>Choose what to delete. Permanent delete cannot be undone.</p>'+rows+
        '<div id="dsSourceWrap" hidden><label for="dsSource">Collection to permanently delete</label><select class="delete-select" id="dsSource">'+options+'</select></div></div>'+
        '<div id="dsConfirm" hidden><h2 id="dsConfirmTitle">Delete permanently?</h2><p id="dsWarning"></p><p>This removes the library record, not the original Telegram media.</p></div>'+
        '<div class="delete-dialog-actions"><button type="button" id="dsCancel">Cancel</button><button type="button" class="danger" id="dsGo">Continue</button></div></div>';
    var previous=document.activeElement,stage='choose',pending=false;
    document.body.appendChild(wrap);
    var go=wrap.querySelector('#dsGo'),cancel=wrap.querySelector('#dsCancel'),select=wrap.querySelector('#dsSource');
    function close(){if(pending)return;wrap.remove();document.removeEventListener('keydown',keyHandler);if(previous&&previous.isConnected)previous.focus();}
    function selected(){var p=wrap.querySelector('input[name=delScope]:checked');return p?p.value:'all';}
    function keyHandler(e){
        if(pending)return;
        if(e.key==='Escape'){e.preventDefault();if(stage==='confirm'){stage='choose';wrap.setAttribute('aria-labelledby','dsTitle');wrap.querySelector('#dsConfirm').hidden=true;wrap.querySelector('#dsChoose').hidden=false;go.textContent='Continue';cancel.textContent='Cancel';go.focus();}else close();}
        if(e.key==='Tab'){
            var focus=Array.from(wrap.querySelectorAll('input:not([disabled]),select:not([disabled]),button:not([disabled])')).filter(function(x){return x.offsetParent!==null;});
            var i=focus.indexOf(document.activeElement);if(focus.length&&((e.shiftKey&&i<=0)||(!e.shiftKey&&(i===focus.length-1||i<0)))){e.preventDefault();focus[e.shiftKey?focus.length-1:0].focus();}
        }
    }
    document.addEventListener('keydown',keyHandler);
    wrap.addEventListener('change',function(){wrap.querySelector('#dsSourceWrap').hidden=selected()!=='permanent';});
    wrap.addEventListener('click',function(e){if(e.target===wrap)close();});
    cancel.onclick=function(){if(stage==='confirm'){stage='choose';wrap.setAttribute('aria-labelledby','dsTitle');wrap.querySelector('#dsConfirm').hidden=true;wrap.querySelector('#dsChoose').hidden=false;go.textContent='Continue';cancel.textContent='Cancel';go.focus();}else close();};
    go.onclick=async function(){
        if(pending)return;
        var scope=selected(),permanent=scope==='permanent';
        if(permanent&&stage==='choose'){
            stage='confirm';wrap.setAttribute('aria-labelledby','dsConfirmTitle');wrap.querySelector('#dsChoose').hidden=true;wrap.querySelector('#dsConfirm').hidden=false;
            wrap.querySelector('#dsWarning').textContent='The active '+labels[select.value]+' copy will be permanently deleted without entering the Recycle Bin. Other collections and existing Recycle Bin entries stay safe.';
            go.textContent='Delete permanently';cancel.textContent='Back';cancel.focus();return;
        }
        if(permanent)scope=select.value;
        pending=true;go.disabled=true;cancel.disabled=true;
        try{
            var r=await fetch('/api/delete',{method:'POST',body:JSON.stringify({file_id:fid,scope:scope,permanent:permanent}),headers:{'Content-Type':'application/json'}});
            var res=await r.json();pending=false;close();
            if(res.success){showToast(permanent?'🗑️ '+labels[scope]+' copy permanently deleted':scope==='master'?'📚 Removed from All (other copies safe)':'♻️ File moved to Recycle Bin');refreshGridAfterEdit();}
            else{showToast(res.error||'Delete failed!','error');refreshGridAfterEdit();}
        }catch(e){pending=false;close();showToast('Delete failed. Check the library before retrying.','error');refreshGridAfterEdit();}
    };
    cancel.focus();
}

function setFileEditPreview(fid,col){
    var box=document.getElementById('emPreviewBox');box.style.display='flex';box.textContent='';
    var img=document.createElement('img');img.className='t-prev-img';img.alt='Current thumbnail';
    img.onerror=function(){box.textContent='No thumbnail available';};img.src=freshThumbUrl(fid,col);box.appendChild(img);
}
function editFile(fid, col, encName, encCaption){
    if(fileSaveInProgress)return;
    var currentName=decodeURIComponent(encName);
    var currentCaption=(encCaption&&encCaption!=='undefined')?decodeURIComponent(encCaption):'';
    activeFid=fid;activeCol=col;
    if(cropperInstance){cropperInstance.destroy();cropperInstance=null;}
    document.getElementById('emName').value=currentName;
    document.getElementById('emFile').value='';fileImageReading=false;
    document.getElementById('emImageHelp').textContent='Optional · Choose a new image and adjust its crop.';
    document.getElementById('cropContainer').style.display='none';
    var moveSelect=document.getElementById('emMoveCol');
    if(moveSelect){
        var isMaster=col==='master';
        Array.from(moveSelect.options).forEach(function(option){
            if(option.value==='master'){option.hidden=!isMaster;option.disabled=!isMaster;}
            else option.disabled=isMaster;
        });
        moveSelect.value=col;
        document.getElementById('emMoveColHelp').textContent=isMaster?'All is a catalog mirror, not a storage collection. Select Primary, Cloud or Archive in search to edit a specific copy.':'Choose where this file belongs.';
    }
    if(document.getElementById('emAddCaption'))document.getElementById('emAddCaption').value=currentCaption;
    setFileEditPreview(fid,col);
    document.getElementById('editCombinedModal').classList.add('open');
    document.getElementById('emQuality').value='';
    document.getElementById('emGroupId').value='';
    fileEditorGroup='';fileGroupChanged();loadFileEditorDetails();
}

function closeCombinedModal(){
    if(fileSaveInProgress){showToast('Please wait for the save to finish.');return;}
    document.getElementById('editCombinedModal').classList.remove('open');
    ++fileEditorSeq;++fileGroupSeq;if(fileGroupAbort){fileGroupAbort.abort();fileGroupAbort=null;}
    if(cropperInstance){cropperInstance.destroy();cropperInstance=null;}
}

function fileEditorStatus(message,error){var el=document.getElementById('emEditorStatus');el.textContent=message;el.classList.toggle('error',!!error);}
async function loadFileEditorDetails(){
    var seq=++fileEditorSeq,fid=activeFid,col=activeCol;
    fileEditorLoaded=false;fileGroupReady=false;document.getElementById('emSaveBtn').disabled=true;
    document.getElementById('emGroupCheck').disabled=true;document.getElementById('emEditorRetry').hidden=true;
    fileEditorStatus('Loading current quality and group…',false);
    try{
        var r=await fetch('/api/file/editor?file_id='+encodeURIComponent(fid)+'&collection='+encodeURIComponent(col),{cache:'no-store'});
        var d=await r.json().catch(function(){return {};});if(!r.ok)throw new Error(d.error||'Could not load file details.');
        if(seq!==fileEditorSeq)return;
        fileEditorGroup=String(d.group_id||'');document.getElementById('emCurrentGroup').textContent=fileEditorGroup?'Current group: #'+fileEditorGroup:'Current group: None';
        document.getElementById('emQuality').value=d.quality_override||'';
        document.getElementById('emQualityHelp').textContent='Leave blank to use detected quality'+(d.detected_quality?' ('+d.detected_quality+')':'')+'.';
        fileEditorLoaded=true;fileGroupReady=true;document.getElementById('emSaveBtn').disabled=false;document.getElementById('emGroupCheck').disabled=false;
        fileEditorStatus('',false);
    }catch(e){if(seq!==fileEditorSeq)return;fileEditorStatus(e.message||'Could not load file details.',true);document.getElementById('emEditorRetry').hidden=false;}
}
function fileGroupStatus(message,error){var el=document.getElementById('emGroupStatus');el.textContent=message;el.classList.toggle('error',!!error);}
function fileGroupId(){return document.getElementById('emGroupId').value.trim().replace(/^#/,'').trim();}
function fileGroupChanged(){
    ++fileGroupSeq;if(fileGroupAbort){fileGroupAbort.abort();fileGroupAbort=null;}fileEditorTarget=null;
    document.getElementById('emGroupPreview').hidden=true;document.getElementById('emGroupConfirmWrap').hidden=true;
    document.getElementById('emGroupConfirm').checked=false;document.getElementById('emGroupMove').disabled=true;
    fileGroupStatus('Enter a destination ID and check the group before moving.',false);
}
async function checkFileGroup(){
    if(!fileEditorLoaded||!fileGroupReady||fileSaveInProgress)return;
    fileGroupChanged();var id=fileGroupId(),seq=fileGroupSeq;
    if(!/^[0-9]{1,64}$/.test(id)){fileGroupStatus('Enter a valid numeric group ID.',true);return;}
    if(id===fileEditorGroup){fileGroupStatus('This file is already in group #'+id+'.',true);return;}
    fileGroupStatus('Looking up group #'+id+'…',false);
    var controller=new AbortController();fileGroupAbort=controller;
    try{
        var d=await fetchGroupPreview(id,controller.signal);
        if(seq!==fileGroupSeq||fileGroupId()!==id)return;
        fileEditorTarget=d;
        var preview=document.getElementById('emGroupPreview');preview.innerHTML=targetPreviewHtml(d);
        preview.hidden=false;document.getElementById('emGroupConfirmWrap').hidden=false;
        fileGroupStatus('Review the destination before moving. If the old group has fewer than two files left, it will be dissolved.',false);
    }catch(e){if(e.name!=='AbortError'&&seq===fileGroupSeq)fileGroupStatus(e.message||'Could not load group.',true);}
    finally{if(fileGroupAbort===controller)fileGroupAbort=null;}
}
function fileGroupConfirmChanged(){document.getElementById('emGroupMove').disabled=!(fileEditorTarget&&fileGroupId()===fileEditorTarget.id&&document.getElementById('emGroupConfirm').checked&&!fileSaveInProgress);}
async function moveFileFromEditor(){
    var target=fileEditorTarget;if(fileSaveInProgress||!fileEditorLoaded||!target||fileGroupId()!==target.id||!document.getElementById('emGroupConfirm').checked)return;
    fileSaveInProgress=true;document.getElementById('emSaveBtn').disabled=true;document.getElementById('emGroupCheck').disabled=true;document.getElementById('emGroupMove').disabled=true;document.getElementById('emGroupId').disabled=true;document.getElementById('emGroupConfirm').disabled=true;
    try{
        var r=await fetch('/api/group/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({group_id:target.id,items:[{id:activeFid}],expected_target:target.signature})});
        var d=await r.json().catch(function(){return {};});if(!r.ok||!d.success)throw new Error(d.code==='target_changed'?'Destination changed. Check the group again.':(d.error||'Move failed.'));
        fileEditorGroup=String(d.group_id||target.id);document.getElementById('emCurrentGroup').textContent='Current group: #'+fileEditorGroup;
        document.getElementById('emGroupId').value='';fileGroupChanged();fileGroupStatus('Moved to group #'+fileEditorGroup+'. Other edits still need to be saved.',false);refreshGridAfterEdit();
    }catch(e){
        fileGroupChanged();fileGroupReady=false;refreshGridAfterEdit();
        try{
            var state=await fetch('/api/file/editor?file_id='+encodeURIComponent(activeFid)+'&collection='+encodeURIComponent(activeCol),{cache:'no-store'});
            var current=await state.json();if(!state.ok)throw new Error('Lookup failed');
            fileEditorGroup=String(current.group_id||'');document.getElementById('emCurrentGroup').textContent=fileEditorGroup?'Current group: #'+fileEditorGroup:'Current group: None';fileGroupReady=true;
            fileGroupStatus((e.message||'Move failed.')+' Check the latest group before retrying.',true);
        }catch(syncError){fileGroupStatus((e.message||'Move failed.')+' Could not refresh the file’s group; close and reopen this editor before trying another move.',true);}
    }
    finally{fileSaveInProgress=false;document.getElementById('emSaveBtn').disabled=false;document.getElementById('emGroupCheck').disabled=!fileGroupReady;document.getElementById('emGroupId').disabled=false;document.getElementById('emGroupConfirm').disabled=false;}
}



function createThumbCropper(img){
    var lib=window.Cropper;
    if(!lib||typeof lib.Cropper!=='function'||!lib.DEFAULT_TEMPLATE)return null;
    var template=lib.DEFAULT_TEMPLATE.replace('initial-coverage="0.5" movable resizable',
        'aspect-ratio="1.7777777777777777" movable resizable keyboard');
    var cropper=new lib.Cropper(img,{template:template});
    var selection=cropper.getCropperSelection(),image=cropper.getCropperImage(),canvas=cropper.getCropperCanvas();
    if(!selection||!image||!canvas){cropper.destroy();throw new Error('Could not initialize crop tool.');}
    function contains(rect,sel){return sel.x>=rect.x-1&&sel.y>=rect.y-1&&sel.x+sel.width<=rect.x+rect.width+1&&sel.y+sel.height<=rect.y+rect.height+1;}
    
    
    cropper.thumbReady=image.$ready().then(function(){return new Promise(function(resolve){requestAnimationFrame(resolve);});}).then(function(){
        if(!canvas.isConnected)return;
        var ir=image.getBoundingClientRect(),cr=canvas.getBoundingClientRect();
        var width=Math.min(ir.width,ir.height*16/9,cr.width,cr.height*16/9)*0.8,height=width*9/16;
        if(width<1||height<1)throw new Error('The image is not ready to crop. Please try again.');
        selection.$change(ir.left-cr.left+(ir.width-width)/2,ir.top-cr.top+(ir.height-height)/2,width,height);
        selection.addEventListener('change',function(e){
            var r=image.getBoundingClientRect(),c=canvas.getBoundingClientRect();
            if(!contains({x:r.left-c.left,y:r.top-c.top,width:r.width,height:r.height},e.detail))e.preventDefault();
        });
        image.addEventListener('change',function(e){
            if(selection.width&&selection.height&&!contains(e.detail,selection))e.preventDefault();
        });
    });
    
    cropper.thumbReady.catch(function(){});
    return cropper;
}
async function exportThumbCrop(cropper){
    var selection=cropper.getCropperSelection(),image=cropper.getCropperImage();
    if(!selection||!image)throw new Error('The image is not ready to crop. Please try again.');
    await cropper.thumbReady;
    if(!selection.width||!selection.height)throw new Error('The image is not ready to crop. Please try again.');
    var canvas=await selection.$toCanvas({width:1280,height:720});
    if(!canvas)throw new Error('Could not prepare the thumbnail.');
    
    
    var output=document.createElement('canvas');output.width=1280;output.height=720;
    output.getContext('2d').drawImage(canvas,0,0,1280,720);
    var blob=await new Promise(function(resolve){output.toBlob(resolve,'image/jpeg',0.9);});
    if(!blob)throw new Error('Could not prepare the thumbnail.');
    return blob;
}
function handleLocalPreview(input){
    if(!input.files||!input.files[0])return;
    var selected=input.files[0],reader=new FileReader();fileImageReading=true;
    document.getElementById('emImageHelp').textContent='Selected: '+selected.name;
    reader.onload=function(e){
        if(!input.files||input.files[0]!==selected||!document.getElementById('editCombinedModal').classList.contains('open'))return;
        fileImageReading=false;
        if(cropperInstance){cropperInstance.destroy();cropperInstance=null;}
        var img=document.createElement('img');img.id='cropImage';img.alt='Selected thumbnail';img.style.maxWidth='100%';img.src=e.target.result;
        if(window.Cropper&&typeof window.Cropper.Cropper==='function'){
            document.getElementById('emPreviewBox').style.display='none';
            var cropWrap=document.getElementById('cropContainer');cropWrap.style.display='block';cropWrap.replaceChildren(img);
            cropperInstance=createThumbCropper(img);
        }else{
            var box=document.getElementById('emPreviewBox');box.style.display='flex';box.replaceChildren(img);
            showToast('Crop tool unavailable; the original image will be uploaded.');
        }
    };
    reader.onerror=function(){if(input.files&&input.files[0]===selected){fileImageReading=false;input.value='';showToast('Could not read the selected image.','error');}};
    reader.readAsDataURL(selected);
}

async function saveAllChanges(){
    if(fileSaveInProgress||!fileEditorLoaded)return;
    if(fileImageReading){showToast('Please wait for the image to load.','error');return;}
    var fid=activeFid,col=activeCol,newName=document.getElementById('emName').value.trim();
    var caption=document.getElementById('emAddCaption').value.trim(),moveCol=document.getElementById('emMoveCol').value;
    if(!newName){showToast('File name cannot be empty!','error');return;}
    var btn=document.getElementById('emSaveBtn'),fileInput=document.getElementById('emFile');
    var thumbUpdated=false,writeAttempted=false,finished=false,moved=false;
    async function saveMetadata(){
        var payload={file_id:fid,collection:col,new_name:newName,add_caption:caption,target_collection:moveCol,quality_override:document.getElementById('emQuality').value.trim()};
        writeAttempted=true;
        var r=await fetch('/api/edit_name',{method:'POST',body:JSON.stringify(payload),headers:{'Content-Type':'application/json'}});
        var res=await r.json().catch(function(){return {};});
        if(!r.ok||!res.success)throw new Error(res.error||'Metadata update failed.');
    }
    fileSaveInProgress=true;btn.disabled=true;btn.textContent='Saving…';
    try{
        // A move collision must be rejected before an optional thumbnail upload
        // can update other copies. After a successful move, retries use its new source.
        if(moveCol!==col){await saveMetadata();moved=true;col=moveCol;activeCol=moveCol;}
        if(fileInput.files&&fileInput.files[0]){
            var blob=fileInput.files[0];
            if(cropperInstance){
                blob=await exportThumbCrop(cropperInstance);
            }
            var fd=new FormData();fd.append('file_id',fid);fd.append('collection',col);fd.append('image',blob,'poster.jpg');
            writeAttempted=true;
            var upRes=await fetch('/api/upload_thumb',{method:'POST',body:fd});
            var upData=await upRes.json().catch(function(){return {};});
            if(upData.success||upData.partial){
                thumbUpdated=true;
                if(cropperInstance){cropperInstance.destroy();cropperInstance=null;}
                fileInput.value='';document.getElementById('emImageHelp').textContent='Optional · Choose a new image and adjust its crop.';document.getElementById('cropContainer').style.display='none';setFileEditPreview(fid,col);
            }
            if(!upRes.ok||!upData.success)throw new Error(upData.error||'Thumbnail upload failed.');
        }
        if(!moved)await saveMetadata();
        finished=true;fileSaveInProgress=false;closeCombinedModal();
        showToast('✨ File updated successfully!');
    }catch(e){
        showToast((moved?'File moved, but thumbnail update failed: ':thumbUpdated?'Thumbnail saved, but other changes failed: ':'')+(e.message||'Network error. Please retry.'),'error');
    }finally{
        fileSaveInProgress=false;btn.disabled=false;btn.textContent='Save Changes';
        
        
        if(writeAttempted||finished)refreshGridAfterEdit();
    }
}

function refreshGridAfterEdit() {
    if(typeof window.recycleRefreshAfterEdit==='function')return window.recycleRefreshAfterEdit();
    if(typeof doSearch==='function')return doSearch(curOff,true,true);
    if(typeof triggerActorSearchAjax==='function')return triggerActorSearchAjax(true);
    window.location.reload();
}
function staggerCards(container,onReveal){
    var cards=container.querySelectorAll('.card-enter');
    if(!cards.length) return null;
    function showImmediately(){
        cards.forEach(function(c){
            c.classList.remove('card-enter','card-visible');c.style.animationDelay='';
            if(typeof onReveal==='function')onReveal(c);
        });
    }
    if(typeof window.IntersectionObserver!=='function'||
       (typeof window.matchMedia==='function'&&window.matchMedia('(prefers-reduced-motion: reduce)').matches)){
        showImmediately();return null;
    }
    var seen=0,obs;
    try{
        obs=new window.IntersectionObserver(function(entries){
            entries.forEach(function(entry){
                if(!entry.isIntersecting) return;
                var c=entry.target;
                var delay=Math.min(seen,10)*0.08; seen++;
                c.style.animationDelay=delay+'s';
                c.classList.add('card-visible');
                if(typeof onReveal==='function')onReveal(c);
                var totalDur=(0.6+delay)*1000;
                setTimeout(function(){ c.classList.remove('card-enter','card-visible'); c.style.animationDelay=''; },totalDur);
                obs.unobserve(c);
            });
        },{threshold:0.08});
        cards.forEach(function(c){ obs.observe(c); });
        return obs;
    }catch(_){
        if(obs)obs.disconnect();
        showImmediately();return null;
    }
}
var _prefetchedCatalog={};
function prefetchCatalogUrl(url){
    if(!url||_prefetchedCatalog[url])return;
    _prefetchedCatalog[url]=1;
    try{
        var l=document.createElement('link');
        l.rel='prefetch';l.as='document';l.href=url;
        document.head.appendChild(l);
    }catch(_){}
}
function openCatalogCard(el,url,ev){
    if(!url)return;
    if(ev&&(ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey||ev.button===1)){
        window.open(url,'_blank','noopener');return;
    }
    if(el)el.classList.add('is-opening');
    prefetchCatalogUrl(url);
    window.location.href=url;
}
function openBackNav(el,ev){
    if(!el)return true;
    var url=el.getAttribute('href');
    if(!url)return true;
    if(ev&&(ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey||ev.button===1))return true;
    el.classList.add('is-backing');
    prefetchCatalogUrl(url);
    return true;
}
window.addEventListener('pageshow',function(){
    document.querySelectorAll('.act-card.is-opening,.act-text-card.is-opening').forEach(function(c){
        c.classList.remove('is-opening');delete c.dataset.opening;
    });
    document.querySelectorAll('.back-pill-btn.is-backing').forEach(function(b){
        b.classList.remove('is-backing');delete b.dataset.backing;
    });
});
function initCategoryPickers(root){
    var scope=root||document;
    scope.querySelectorAll('[data-cat-picker]').forEach(function(wrap){
        if(wrap.dataset.catReady==='1')return;
        wrap.dataset.catReady='1';
        var sel=wrap.querySelector('select.cat-native-select'),btn=wrap.querySelector('.cat-cdd-btn'),
            valEl=wrap.querySelector('.cat-cdd-val'),menu=wrap.querySelector('.cat-cdd-menu');
        if(!sel||!btn||!valEl||!menu)return;
        function sync(){
            var cur=sel.value,curText='';
            Array.prototype.forEach.call(sel.options,function(o){if(o.value===cur)curText=o.textContent;});
            valEl.textContent=curText||cur;
            menu.querySelectorAll('.cat-cdd-opt').forEach(function(opt){
                var active=opt.dataset.val===cur;
                opt.classList.toggle('selected',active);
                opt.setAttribute('aria-selected',active?'true':'false');
            });
        }
        function closeMenu(){wrap.classList.remove('open');btn.setAttribute('aria-expanded','false');}
        btn.addEventListener('click',function(e){
            e.preventDefault();e.stopPropagation();
            var willOpen=!wrap.classList.contains('open');
            document.querySelectorAll('[data-cat-picker].open').forEach(function(other){
                other.classList.remove('open');
                var ob=other.querySelector('.cat-cdd-btn');if(ob)ob.setAttribute('aria-expanded','false');
            });
            if(willOpen){wrap.classList.add('open');btn.setAttribute('aria-expanded','true');}
        });
        menu.addEventListener('click',function(e){
            var opt=e.target.closest('.cat-cdd-opt');
            if(!opt)return;
            e.preventDefault();e.stopPropagation();
            sel.value=opt.dataset.val;
            sel.dispatchEvent(new Event('change',{bubbles:true}));
            sync();closeMenu();
            if(e.detail===0)btn.focus();
        });
        sel.addEventListener('change',sync);
        wrap.addEventListener('keydown',function(e){
            if(e.key==='Escape'&&wrap.classList.contains('open')){e.stopPropagation();closeMenu();btn.focus();}
        });
        sync();
    });
}
if(!window._catPickerDocBound){
    window._catPickerDocBound=true;
    document.addEventListener('click',function(e){
        if(!e.target.closest('[data-cat-picker]')){
            document.querySelectorAll('[data-cat-picker].open').forEach(function(w){
                w.classList.remove('open');
                var b=w.querySelector('.cat-cdd-btn');if(b)b.setAttribute('aria-expanded','false');
            });
        }
    });
    document.addEventListener('DOMContentLoaded',function(){initCategoryPickers(document);});
}
"""

def _h(html):
    res = web.Response(text=html.encode('utf-8','replace').decode('utf-8'), content_type='text/html', charset='utf-8')
    res.enable_compression()
    return res


def render_category_picker(options, selected_value="", field_class="profile-field", *, required=True):
    esc = lambda value: html.escape(str(value or ""), quote=True)
    items = list(options)
    selected = str(selected_value or "")
    if selected and all(val != selected for val, _ in items):
        items.insert(0, (selected, selected))
    if not selected and items:
        selected = items[0][0]
    selected_label = next((lbl for val, lbl in items if val == selected), selected)
    select_opts = ''.join(
        f'<option value="{esc(val)}"{" selected" if val == selected else ""}>{esc(lbl)}</option>'
        for val, lbl in items
    )
    menu_opts = ''.join(
        f'<button type="button" class="cat-cdd-opt{" selected" if val == selected else ""}" data-val="{esc(val)}" role="option" aria-selected="{"true" if val == selected else "false"}">'
        f'<span>{esc(lbl)}</span><span class="cat-cdd-dot" aria-hidden="true"></span></button>'
        for val, lbl in items
    )
    return (
        f'<div class="{esc(field_class)}"><span>Category</span>'
        '<div class="cat-cdd" data-cat-picker>'
        f'<select name="category" class="cat-native-select" aria-hidden="true" tabindex="-1"{" required" if required else ""}>{select_opts}</select>'
        '<button type="button" class="cat-cdd-btn" aria-haspopup="listbox" aria-expanded="false">'
        f'<span class="cat-cdd-val">{esc(selected_label)}</span>'
        '<span class="cat-cdd-arrow" aria-hidden="true">&#9660;</span>'
        '</button>'
        f'<div class="cat-cdd-menu" role="listbox">{menu_opts}</div>'
        '</div></div>'
    )

async def get_auth(req):
    s_user = req.cookies.get('user_session')
    session = temp.USER_SESSIONS.get(s_user) if s_user else None
    if s_user and not session:
        try:
            session = await web_db.get_session(s_user)
            if session:
                temp.USER_SESSIONS[s_user] = session
        except Exception:
            session = None
    if session and session['expiry'] > time.time():
        tg_id = int(session['tg_id'])
        if tg_id in ADMINS: return 'admin', tg_id
        return None, None
    return None, None

NAV_MENU = (
    ("dash", "/dashboard", "🏠", "Home"),
    ("posts", "/posts", "📰", "Posts"),
    ("playlists", "/playlists", "🎬", "Playlists"),
    ("actors", "/actors", "🎭", "Actors"),
    ("stats", "/stats", "📊", "Database Stats"),
    ("recycle", "/admin/recycle", "🗑️", "Recycle Bin"),
    ("profile", "/profile", "⚙️", "Profile Settings"),
)

_HEAD_PRE = '<!DOCTYPE html><html><head>'
_HEAD_POST = (
    '</title><meta name="viewport" content="width=device-width,initial-scale=1">'
    + FAVICON_LINKS +
    '<link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;700;900&display=swap" rel="stylesheet">'
    f'<style>{CSS}{BRAND_CSS}</style>'
    '<script src="https://cdn.jsdelivr.net/npm/cropperjs@2.3.1/dist/cropper.min.js"></script>'
    f'<script>{MEDIA_CARD_JS}{JS}</script></head>'
)

_ADMIN_MODALS = """
    <div class="edit-modal" id="editCombinedModal" role="dialog" aria-modal="true" aria-labelledby="fileEditorTitle" onclick="if(event.target===this)closeCombinedModal()">
        <div class="em-card file-editor">
            <button class="em-close" type="button" aria-label="Close file editor" onclick="closeCombinedModal()">&#10005;</button>
            <header class="file-editor-head"><div class="file-editor-kicker">File library / Editor</div><h2 class="em-title" id="fileEditorTitle">Edit file</h2><p>Update the details and artwork for this file.</p></header>
            <div class="file-editor-content">
                <section class="file-editor-section" aria-labelledby="fileDetailsTitle">
                    <div class="file-editor-section-head"><span class="file-editor-number">01</span><div><h3 id="fileDetailsTitle">File details</h3><p>Make this file easier to find and organize.</p></div></div>
                    <label class="file-editor-field" for="emName">File name<input type="text" id="emName" class="em-input" autocomplete="off"></label>
                    <label class="file-editor-field" for="emAddCaption">Search tags <span style="color:var(--muted);font-weight:400">(optional)</span><input type="text" id="emAddCaption" class="em-input" placeholder="e.g. actor, 1080p, comedy"><small>Saved as the file caption and used for search.</small></label>
                    <label class="file-editor-field" for="emQuality">Quality <span style="color:var(--muted);font-weight:400">(optional override)</span><input type="text" id="emQuality" class="em-input" maxlength="40" placeholder="e.g. 720p, 1080p, 4K"><small id="emQualityHelp">Leave blank to use detected quality.</small></label>
                    <label class="file-editor-field" for="emMoveCol">Collection<select id="emMoveCol" class="em-input"><option value="master" hidden disabled>📚 All catalog (not storage)</option><option value="primary">🟢 Primary</option><option value="cloud">🔵 Cloud</option><option value="archive">🟠 Archive</option></select><small id="emMoveColHelp">Choose where this file belongs.</small></label>
                </section>
                <section class="file-editor-section" aria-labelledby="fileArtworkTitle">
                    <div class="file-editor-section-head"><span class="file-editor-number">02</span><div><h3 id="fileArtworkTitle">Thumbnail</h3><p>Use an image that represents this file.</p></div></div>
                    <div class="file-editor-art"><div class="thumb-preview-box" id="emPreviewBox"></div><div class="cropper-container-box" id="cropContainer"></div>
                    <label class="em-upload-btn">Choose image<input type="file" id="emFile" accept="image/*" onchange="handleLocalPreview(this)"></label><p class="file-editor-help" id="emImageHelp">Optional · Choose a new image and adjust its crop.</p></div>
                </section>
            </div>
            <section class="file-editor-group" aria-labelledby="fileGroupTitle">
                <div class="file-editor-section-head"><span class="file-editor-number">03</span><div><h3 id="fileGroupTitle">Group</h3><p id="emCurrentGroup">Current group: Loading…</p></div></div>
                <div class="file-editor-group-row"><label class="file-editor-field" for="emGroupId">Destination group ID<input class="em-input" id="emGroupId" type="text" inputmode="numeric" maxlength="65" placeholder="e.g. 17" oninput="fileGroupChanged()"></label><button type="button" id="emGroupCheck" onclick="checkFileGroup()" disabled>Check</button></div>
                <p class="file-editor-group-status" id="emGroupStatus" role="status" aria-live="polite"></p>
                <div class="file-editor-group-preview" id="emGroupPreview" aria-label="Destination group details" hidden></div>
                <label class="file-editor-group-confirm" id="emGroupConfirmWrap" hidden><input type="checkbox" id="emGroupConfirm" onchange="fileGroupConfirmChanged()"><span>I checked this destination and want to move the file.</span></label>
                <button type="button" id="emGroupMove" onclick="moveFileFromEditor()" disabled>Move to this group</button>
                <p class="file-editor-help">The move is saved separately. Save other file edits using Save Changes.</p>
                <p class="file-editor-load" id="emEditorStatus" role="status" aria-live="polite"></p><button class="file-editor-retry" id="emEditorRetry" type="button" onclick="loadFileEditorDetails()" hidden>Retry loading file details</button>
            </section>
            <footer class="file-editor-footer"><button class="file-editor-cancel" type="button" onclick="closeCombinedModal()">Cancel</button><button class="em-save-btn" id="emSaveBtn" type="button" onclick="saveAllChanges()" disabled>Save Changes</button></footer>
        </div>
    </div>
    """

_NAV_SHELL = ('<div class="sidebar" id="sidebar" aria-hidden="true" inert>'
    '<nav class="sb-nav" aria-label="Main navigation">{links}</nav>'
    '<div class="sb-footer"><a href="/logout" class="sb-logout"><span aria-hidden="true">🚪</span> Sign Out</a></div></div>'
    '<div class="topbar"><button class="ham-btn" id="hamBtn" type="button" aria-label="Open navigation menu" aria-controls="sidebar" aria-expanded="false" onclick="toggleSidebar()">'
    '<span class="ham-line"></span><span class="ham-line"></span><span class="ham-line"></span></button>'
    '<a class="logo" href="/dashboard" aria-label="YourX home">' + BRAND_MARKUP + '</a>'
    '<div class="topbar-right"><button class="theme-btn" onclick="toggleThemeFixed()"><span aria-hidden="true">🌗</span> Theme</button></div></div>')

_NAV_GUEST = ('<div class="topbar" style="position:absolute; width:100%; box-shadow:none; background:transparent;">'
    '<a class="logo guest-brand" href="/" aria-label="YourX home">' + BRAND_MARKUP + '</a>'
    '<div class="topbar-right"><button class="theme-btn" onclick="toggleThemeFixed()"><span aria-hidden="true">🌗</span> Theme</button></div></div>')


def build_page(title, body, cls="", active_tab="", role=None):
    if role:
        links = "".join(
            f'<a href="{href}" class="sb-link {"active" if active_tab == tab else ""}"><span class="sb-icon" aria-hidden="true">{icon}</span><span class="sb-label">{label}</span></a>'
            for tab, href, icon, label in NAV_MENU
            if role == "admin" or tab not in ("stats", "recycle", "playlists")
        )
        nav = _NAV_SHELL.format(links=links)
    else:
        nav = _NAV_GUEST

    modals = _ADMIN_MODALS if role == 'admin' else ""

    player = PLAYER_UI if role else ""
    picker = PLAYLIST_PICKER if role == 'admin' else ''
    return _h(_HEAD_PRE + '<title>' + html.escape(str(title)) + _HEAD_POST
              + f'<body class="{cls}">' + ('<script>window.PLAYLIST_ADMIN=true;</script>' if role == 'admin' else '') + nav + body + modals + picker + player + '</body></html>')


def form_wrapper(title, content, err="", msg=""):
    e = f'<div class="err-box">{html.escape(str(err))}</div>' if err else ""
    m = f'<div class="success-box">{html.escape(str(msg))}</div>' if msg else ""
    return f'<div class="login-wrap"><div class="login-card"><h2>{html.escape(str(title))}</h2>{e}{m}{content}</div></div>'
