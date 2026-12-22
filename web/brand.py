BRAND_MARKUP = '''<span class="brand-mark" aria-hidden="true">Y</span><span class="brand-copy"><span class="brand-word">YourX</span><span class="brand-sub">PRO SUITE</span></span>'''

BRAND_CSS = """
.brand-mark{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;width:1.32em;height:1.32em;border-radius:.28em;background:#f5091e;background-image:linear-gradient(135deg,#ec0016,#ff3040);color:#fff;font-family:Arial,sans-serif;font-size:1.5em;font-style:normal;font-weight:900;line-height:1;letter-spacing:0;text-shadow:none;box-shadow:none}
.brand-copy{display:inline-flex;flex:0 0 auto;flex-direction:column;align-items:flex-start;gap:.23em;letter-spacing:0;line-height:1}
.brand-word{color:var(--text,var(--txt,#fff));font-family:system-ui,-apple-system,'Segoe UI',sans-serif;font-size:1.08em;font-style:normal;font-weight:900;line-height:1;letter-spacing:-.025em;text-shadow:none;white-space:nowrap;text-transform:none}
.brand-sub{color:var(--muted,var(--mu,#b3b3b3));font-family:Arial,sans-serif;font-size:max(.5em,8px);font-style:italic;font-weight:700;line-height:1;letter-spacing:.13em;white-space:nowrap;text-transform:uppercase}
.guest-brand{font-size:24px!important}
@media(max-width:400px){
  .topbar{gap:6px;padding:0 10px}
  .topbar .theme-btn{padding:6px 7px;white-space:nowrap}
  .landing-brand + .header-actions{gap:5px}
  .landing-brand + .header-actions .theme-btn,.landing-brand + .header-actions .admin-btn{padding:6px}
}
"""
