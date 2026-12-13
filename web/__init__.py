# Credit - adarsh-goel

from aiohttp import web
from web.stream_routes import routes
from web.admin_routes import register_admin_components
from web.search_api import search_routes

# =========================================
# 🚀 WEB APP INITIALIZATION
# =========================================

# client_max_size=100MB set kiya hai taaki 'Payload Too Large' error na aaye
web_app = web.Application(client_max_size=100 * 1024 * 1024)

# Routes load karna
web_app.add_routes(routes)

# load the search API routes
web_app.add_routes(search_routes)

# ⬇️ Here the master component pipeline is loaded, syncing all pages at once ⬇️
register_admin_components(web_app)
