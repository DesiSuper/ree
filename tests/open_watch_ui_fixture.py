"""Local browser fixture for the signed PM browser handoff; no Telegram required."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from stream_security import sign_params
from web import stream_routes


async def fake_watch(_message_id, _query):
    return "<!doctype html><title>Watch fixture</title><p>Player fixture</p>"


async def fixture(_request):
    raise web.HTTPFound('/open-watch/123?' + sign_params(123, 600))


stream_routes.media_watch = fake_watch
app = web.Application()
app.add_routes(stream_routes.routes)
app.router.add_get('/fixture', fixture)
web.run_app(app, host='0.0.0.0', port=8766, print=None)
