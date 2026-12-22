# These versioned, public icons in web/static mirror BRAND_MARKUP's X mark.
# Regenerate them and increment the version when the mark changes.
FAVICON_LINKS = (
    '<link rel="icon" href="/favicon.ico?v=1" sizes="any">'
    '<link rel="icon" href="/brand-icon-32.png?v=1" type="image/png" sizes="32x32">'
    '<link rel="icon" href="/brand-icon-192.png?v=1" type="image/png" sizes="192x192">'
    '<link rel="apple-touch-icon" href="/brand-icon-192.png?v=1" sizes="192x192">'
)

BRAND_MARKUP = '''<span class="brand-mark" aria-hidden="true"><svg viewBox="0 0 100 100" focusable="false" xmlns="http://www.w3.org/2000/svg"><path fill="#cf0017" d="M0 17 L38 17 L60 53 L0 100 Z"/><path fill="#ee0019" d="M100 18 L63 18 L43 51 L100 100 Z"/><path fill="#ff2c3a" d="M0 89 L35 43 L55 63 L17 100 L0 100 Z"/><path fill="#ff4047" d="M100 88 L65 43 L45 63 L82 100 L100 100 Z"/><path class="brand-symbol" fill="#fff" d="M11 18 H36 L50 35 L63.5 18 H89 L66 48 C56 60 56 66 65 76 L72 88 H28 L35 78 C44 67 44 60 35 48 Z"/></svg></span><span class="brand-copy"><span class="brand-word">YourX</span><span class="brand-sub">PRO SUITE</span></span>'''

BRAND_CSS = """
.brand-mark{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;width:1.32em;height:1.32em;border-radius:.28em;overflow:hidden;background:#f5091e;background-image:linear-gradient(135deg,#ec0016,#ff3040);font-size:1.5em;line-height:1;box-shadow:none}
.brand-mark svg{display:block;width:100%;height:100%;flex:none;stroke:none}
.brand-copy{display:inline-flex;flex:0 0 auto;flex-direction:column;align-items:flex-start;gap:.23em;letter-spacing:0;line-height:1}
.brand-word{color:var(--text,var(--txt,#fff));font-family:system-ui,-apple-system,'Segoe UI',sans-serif;font-size:1.08em;font-style:normal;font-weight:900;line-height:1;letter-spacing:-.025em;text-shadow:none;white-space:nowrap;text-transform:none}
.brand-sub{color:var(--muted,var(--mu,#b3b3b3));font-family:Arial,sans-serif;font-size:max(.5em,8px);font-style:normal;font-weight:500;line-height:1;letter-spacing:.18em;white-space:nowrap;text-transform:uppercase}
.guest-brand{font-size:24px!important}
@media(max-width:400px){
  .topbar{gap:6px;padding:0 10px}
  .topbar .theme-btn{padding:6px 7px;white-space:nowrap}
  .landing-brand + .header-actions{gap:5px}
  .landing-brand + .header-actions .theme-btn,.landing-brand + .header-actions .admin-btn{padding:6px}
}
"""
