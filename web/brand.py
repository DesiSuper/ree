BRAND_MARKUP = '''<span class="brand-mark" aria-hidden="true">R</span><span class="brand-word">RdxTv</span>'''

BRAND_CSS = """
.brand-mark{display:inline-block;flex:0 0 auto;background:var(--accent,var(--ac,var(--red,#e50914)));color:#fff;padding:2px 7px;border-radius:3px;font-size:18px;font-weight:900;line-height:1}
.brand-word{color:inherit;font-family:'DM Sans',system-ui,-apple-system,sans-serif;font-size:1.15em;font-style:normal;font-weight:900;line-height:1;letter-spacing:-.02em;-webkit-text-stroke:.2px currentColor;white-space:nowrap;text-transform:none}
.guest-brand{font-size:24px!important}
.guest-brand .brand-mark{font-size:24px}
.sb-logo .brand-mark{font-size:18px}
.tb .brand-mark{font-size:16px;line-height:1.4}
.landing-brand .brand-mark{font-size:24px;padding:2px 8px}
.watch-brand .brand-mark{font-size:24px}
@media(max-width:768px){.watch-brand .brand-mark{font-size:20px;padding:2px 6px}}
@media(max-width:600px){.landing-brand .brand-mark{font-size:18px}}
@media(max-width:400px){
  .topbar{gap:6px;padding:0 10px}
  .topbar .theme-btn{padding:6px 7px;white-space:nowrap}
  .landing-brand + .header-actions{gap:5px}
  .landing-brand + .header-actions .theme-btn,.landing-brand + .header-actions .admin-btn{padding:6px}
}
"""
