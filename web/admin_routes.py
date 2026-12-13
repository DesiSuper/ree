from aiohttp import web
from web.login_routes import login_routes
from web.dashboard_routes import dashboard_routes
from web.stats_routes import stats_routes
from web.profile_routes import profile_routes
from web.actor_routes import actor_routes  
from web.post_routes import post_routes  # <-- new post route import (Step 1)
from web.recycle_routes import recycle_routes

# define a master route table
admin_routes = web.RouteTableDef()

def register_admin_components(app: web.Application):
    """Master pipeline that syncs all the different file routes into one server engine"""
    app.add_routes(login_routes)
    app.add_routes(dashboard_routes)
    app.add_routes(stats_routes)
    app.add_routes(profile_routes)
    app.add_routes(actor_routes)       
    app.add_routes(post_routes)        # <-- synced post routes into the server engine (Step 2)
    app.add_routes(recycle_routes)
    app.add_routes(admin_routes)
