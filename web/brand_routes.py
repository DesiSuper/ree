"""Public, static browser icons for the YourX brand."""
from pathlib import Path

from aiohttp import web

brand_routes = web.RouteTableDef()
_STATIC_DIR = Path(__file__).resolve().parent / 'static'
_ICON_HEADERS = {'Cache-Control': 'public, max-age=86400'}


@brand_routes.get('/favicon.ico')
async def favicon(_request):
    return web.FileResponse(_STATIC_DIR / 'favicon.ico', headers=_ICON_HEADERS)


@brand_routes.get('/brand-icon-32.png')
async def brand_icon_32(_request):
    return web.FileResponse(_STATIC_DIR / 'brand-icon-32.png', headers=_ICON_HEADERS)


@brand_routes.get('/brand-icon-192.png')
async def brand_icon_192(_request):
    return web.FileResponse(_STATIC_DIR / 'brand-icon-192.png', headers=_ICON_HEADERS)
