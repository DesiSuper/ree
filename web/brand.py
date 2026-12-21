BRAND_MARKUP = '''<span class="brand-mark" aria-hidden="true">R</span><span class="brand-word">RdxTv</span>'''

BRAND_CSS = """
.brand-mark{display:inline-block;flex:0 0 auto;background:var(--accent,var(--ac,var(--red,#e50914)));background-image:linear-gradient(145deg,#ff535b 0%,#e50914 48%,#ab0710 100%);color:#fff;padding:3px 8px;border-radius:4px;font-size:20px;font-weight:900;line-height:1;text-shadow:0 1px 1px rgba(60,0,0,.55);box-shadow:inset 0 1px 0 rgba(255,255,255,.5),inset 0 -2px 0 rgba(80,0,0,.28),0 3px 0 #83050c,0 5px 9px rgba(0,0,0,.28)}
.brand-word{color:inherit;font-family:'DM Sans',system-ui,-apple-system,sans-serif;font-size:1.22em;font-style:normal;font-weight:900;line-height:1;letter-spacing:-.02em;-webkit-text-stroke:.2px currentColor;text-shadow:0 1px 0 #a80710,0 2px 0 #83050c,0 3px 5px rgba(0,0,0,.32);white-space:nowrap;text-transform:none}
.guest-brand{font-size:24px!important}
.guest-brand .brand-mark{font-size:26px}
.sb-logo .brand-mark{font-size:20px}
.tb .brand-mark{font-size:18px;line-height:1.3}
.landing-brand .brand-mark{font-size:26px;padding:3px 8px}
.watch-brand .brand-mark{font-size:26px}
@media(max-width:768px){.watch-brand .brand-mark{font-size:22px;padding:3px 7px}}
@media(max-width:600px){.landing-brand .brand-mark{font-size:20px}}
@media(max-width:400px){
  .topbar{gap:6px;padding:0 10px}
  .topbar .theme-btn{padding:6px 7px;white-space:nowrap}
  .landing-brand + .header-actions{gap:5px}
  .landing-brand + .header-actions .theme-btn,.landing-brand + .header-actions .admin-btn{padding:6px}
}
"""
