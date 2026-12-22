from aiohttp import web
from web.login_routes import login_routes
from web.dashboard_routes import dashboard_routes
from web.stats_routes import stats_routes
from web.profile_routes import profile_routes
from web.actor_routes import actor_routes
from web.post_routes import post_routes
from web.recycle_routes import recycle_routes
from web.playlist_routes import playlist_routes

admin_routes = web.RouteTableDef()

def register_admin_components(app: web.Application):
    app.add_routes(login_routes)
    app.add_routes(dashboard_routes)
    app.add_routes(stats_routes)
    app.add_routes(profile_routes)
    app.add_routes(actor_routes)
    app.add_routes(post_routes)
    app.add_routes(recycle_routes)
    app.add_routes(playlist_routes)
    app.add_routes(admin_routes)
