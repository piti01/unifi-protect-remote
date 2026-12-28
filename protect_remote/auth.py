"""Which requests are answered, and the one place where logins will be added.

There is no login yet. Every request passes `middleware`. It refuses host names that are not ours, asks `authenticate`
who is calling, and refuses all routes that are not PUBLIC when the answer is None. To add a login, let `authenticate`
check a session cookie, add the routes /api/login and /api/logout to PUBLIC, and show a form in static/app.js when the
server answers with status 401.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from aiohttp import web

from .i18n import msg

PUBLIC = {"/", "/static/{name}", "/healthz", "/api/session"}
USER = web.RequestKey("user", object)
LOCAL = (".local", ".lan", ".internal", ".home.arpa", ".fritz.box")  # nobody on the internet can register these


class UnknownHost(Exception):
    pass


async def authenticate(request: web.Request) -> str | None:
    return "anonymous"


def is_ours(host: str, allowed: list[str]) -> bool:
    """Whether a Host header names this server.

    Another website can point its own name to our address, and a browser then treats us as part of that website. It
    cannot do that with an address, or with names that exist only in a local network.
    """
    try:
        name = (urlsplit(f"//{host}").hostname or "").rstrip(".")
    except ValueError:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and ("." not in name or name.endswith(LOCAL) or name in allowed)


def middleware(hosts):
    """`hosts` returns the names from the settings."""

    @web.middleware
    async def check(request: web.Request, handler) -> web.StreamResponse:
        resource = request.match_info.route.resource
        route = resource.canonical if resource else ""
        if route != "/healthz" and not is_ours(request.host, hosts()):  # monitoring may use any name
            raise UnknownHost(
                msg('Unknown address {host}. Add it to "hosts" in config.yaml.', host=request.host[:100])
            )
        request[USER] = user = await authenticate(request)
        if user is None and route not in PUBLIC:
            return web.json_response({"error": "Login required"}, status=401)
        return await handler(request)

    return check
