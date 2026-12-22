from aiohttp import web
from web.stream_routes import routes
from web.admin_routes import register_admin_components
from web.search_api import search_routes
from web.brand_routes import brand_routes


web_app = web.Application(client_max_size=100 * 1024 * 1024)

web_app.add_routes(routes)

web_app.add_routes(brand_routes)

web_app.add_routes(search_routes)

register_admin_components(web_app)
