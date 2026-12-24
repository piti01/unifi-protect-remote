"""The one place where logins will be added.

There is no login yet. Every request passes `middleware`, which asks `authenticate` who is calling and
refuses all routes that are not PUBLIC when the answer is None. To add a login, let `authenticate`
check a session cookie, add the routes /api/login and /api/logout to PUBLIC, and show a form in
static/app.js where it handles status 401.
"""

from __future__ import annotations

from aiohttp import web

PUBLIC = {"/", "/static/{name}", "/healthz", "/api/session"}
USER = web.RequestKey("user", object)


async def authenticate(request: web.Request) -> str | None:
    return "anonymous"


@web.middleware
async def middleware(request: web.Request, handler) -> web.StreamResponse:
    request[USER] = user = await authenticate(request)
    resource = request.match_info.route.resource
    if user is None and (resource is None or resource.canonical not in PUBLIC):
        return web.json_response({"error": "Login required"}, status=401)
    return await handler(request)
