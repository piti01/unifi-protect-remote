"""HTTP interface: a small JSON API plus three static files."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import zipfile
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import web

from . import __version__, alerts, auth
from . import config as conf
from .i18n import translate
from .protect import CertificateChanged, ProtectClient, ProtectError, fetch_fingerprint
from .service import Service
from .store import StorageError

log = logging.getLogger(__name__)
SERVICE = web.AppKey("service", Service)
STATIC = Path(__file__).parent / "static"
FILES = {f.name for f in STATIC.iterdir()}
CHECKED = web.AppKey("checked", set)  # connections that worked, so that saving does not log in again
routes = web.RouteTableDef()


class BadInput(Exception):
    pass


def tr(request: web.Request, text: str) -> str:
    """In the language of the page, which sends it as Accept-Language."""
    return translate(text, request.headers.get("Accept-Language", "")[:2].lower())


@web.middleware
async def errors(request: web.Request, handler) -> web.StreamResponse:
    # Browsers send cross-site JSON only after a preflight, which we never answer. This stops foreign
    # websites from changing settings of a server in the visitor's network.
    if request.method not in ("GET", "HEAD") and request.content_type != "application/json":
        return web.json_response({"error": "Expected application/json"}, status=415)
    try:
        resp = await handler(request)
    except (BadInput, conf.ConfigError, StorageError, ProtectError) as err:
        body = {"error": tr(request, str(err))}
        if isinstance(err, CertificateChanged):
            body["fingerprint"] = err.fingerprint
        resp = web.json_response(body, status=400)
    if not resp.prepared:
        resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
    return resp


async def _json(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError as err:
        raise BadInput("Invalid JSON") from err
    if not isinstance(data, dict):
        raise BadInput("Expected an object")
    return data


# --- pages ---


@routes.get("/")
async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@routes.get("/static/{name}")
async def static(request: web.Request) -> web.FileResponse:
    name = request.match_info["name"]
    if name not in FILES:
        raise web.HTTPNotFound
    return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


@routes.get("/healthz")
async def healthz(request: web.Request) -> web.Response:
    """For external monitoring. Always 200 while running; `ok` is false when a console has a problem."""
    found = request.app[SERVICE].problems
    return web.json_response({"ok": not any(found.values()), "problems": {k: list(v) for k, v in found.items()}})


@routes.get("/api/session")
async def session(request: web.Request) -> web.Response:
    return web.json_response({"user": request[auth.USER], "version": __version__})


# --- status and settings ---


@routes.get("/api/status")
async def status(request: web.Request) -> web.Response:
    service = request.app[SERVICE]
    store, out = service.store, []
    favorite = service.config.favorite
    for inst in sorted(service.config.instances, key=lambda i: i.id != favorite):
        worker = service.workers.get(inst.id)
        out.append(
            {
                "id": inst.id,
                "name": inst.name,
                "enabled": inst.enabled,
                "state": worker.state if worker else "paused",
                "error": tr(request, worker.error) if worker else "",
                "current": list(worker.current.values()) if worker else [],
                "problems": {k: tr(request, v) for k, v in service.problems.get(inst.id, {}).items()},
                "contact": float(store.get(f"{inst.id}:contact", "0")),
                "newest": store.newest(inst.id),
                "clips": store.stats(inst.id),
                "storage": {"path": str(store.root_of(inst.id) or ""), "space": service.space.get(inst.id)},
            }
        )
    return web.json_response(
        {
            "setup": service.config.needs_setup,
            "instances": out,  # the favorite comes first
            "favorite": favorite,
            "mail_error": tr(request, store.get("mail_error")),
            "archive": store.archived_cameras(),
            "kinds": conf.EVENT_KINDS,
        }
    )


@routes.get("/api/usage/{instance}")
async def usage(request: web.Request) -> web.Response:
    """What the recordings of a console need, by camera and by kind of event."""
    return web.json_response(request.app[SERVICE].store.usage(request.match_info["instance"]))


def _public(cfg: conf.Config) -> dict[str, Any]:
    """The configuration without passwords; `has_password` tells the form that one is stored."""
    data = asdict(cfg)
    for part in [data["smtp"], *data["instances"]]:
        part["has_password"] = bool(part.pop("password"))
    return data


def _restore_password(part: dict[str, Any], old: conf.Instance | conf.Smtp | None) -> None:
    """Fill in a stored password the form left empty, but never let it go to a different server."""
    part.pop("has_password", None)
    if part.get("password") or not old or not old.password:
        return
    if (part.get("host"), part.get("port")) != (old.host, old.port):
        raise BadInput("The server address changed. Please enter the password again.")
    part["password"] = old.password


async def _connect(app: web.Application, inst: conf.Instance) -> list[dict[str, str]]:
    """Log in and list the cameras. The first contact also stores the certificate to pin in `inst`."""
    if inst.tls == "pin" and not inst.fingerprint:
        inst.fingerprint = await fetch_fingerprint(inst.host, inst.port)
    client = ProtectClient(inst)
    try:
        cameras = await client.cameras()
    finally:
        await client.close()
    app[CHECKED].add(inst.connection)
    return sorted(cameras, key=lambda c: c["name"].lower())


def _instance(service: Service, key: Any) -> conf.Instance | None:
    return next((i for i in service.config.instances if i.id == key), None)


async def _set_instances(service: Service, instances: list[conf.Instance]) -> None:
    """Parsing again checks the names and finds a new favorite when the old one is gone."""
    await service.apply(conf.parse(asdict(replace(service.config, instances=instances))))


@routes.get("/api/config")
async def get_config(request: web.Request) -> web.Response:
    service = request.app[SERVICE]
    data = _public(service.config)
    for inst in data["instances"]:
        inst["known_cameras"] = list(service.store.cameras(inst["id"]).values())
    data["defaults"] = _public(conf.Config(instances=[conf.Instance()]))["instances"][0]
    return web.json_response(data)


@routes.put("/api/config")
async def put_config(request: web.Request) -> web.Response:
    service, data = request.app[SERVICE], await _json(request)
    data.pop("defaults", None)
    if data.get("smtp"):
        if not isinstance(data["smtp"], dict):
            raise BadInput("smtp: expected a mapping")
        if not data["smtp"].get("username"):
            data["smtp"]["password"] = ""
            data["smtp"].pop("has_password", None)
        else:
            _restore_password(data["smtp"], service.config.smtp)
    instances = data.get("instances") or []
    if not isinstance(instances, list) or not all(isinstance(i, dict) for i in instances):
        raise BadInput("instances: expected a list of mappings")
    for inst in instances:
        _restore_password(inst, _instance(service, inst.get("id")))
        inst.pop("known_cameras", None)
    new = conf.parse(data)
    for inst in new.instances:
        old = _instance(service, inst.id)
        known = (old and old.connection == inst.connection) or inst.connection in request.app[CHECKED]
        if inst.enabled and not known:
            await _connect(request.app, inst)
    await service.apply(new)
    return web.json_response({"ok": True})


@routes.post("/api/instances")
async def add_instance(request: web.Request) -> web.Response:
    """Add one console, but only if the connection works. Its backup starts right away."""
    service, data = request.app[SERVICE], await _json(request)
    data.pop("known_cameras", None)
    data.pop("has_password", None)
    data.pop("id", None)
    inst = conf.parse({"instances": [data]}).instances[0]
    conf.parse({"instances": [asdict(i) for i in [*service.config.instances, inst]]})  # is the name still free?
    cameras = await _connect(request.app, inst)
    await _set_instances(service, [*service.config.instances, inst])  # may have changed while connecting
    service.store.set_cameras(inst.id, cameras)
    return web.json_response({"id": inst.id, "cameras": len(cameras)})


@routes.delete("/api/instances/{instance}")
async def delete_instance(request: web.Request) -> web.Response:
    """Stop the backup of a console at once and forget it. Its recordings stay."""
    service, key = request.app[SERVICE], request.match_info["instance"]
    if not _instance(service, key):
        raise web.HTTPNotFound
    await _set_instances(service, [i for i in service.config.instances if i.id != key])
    return web.json_response({"ok": True})


@routes.post("/api/reconnect/{instance}")
async def reconnect(request: web.Request) -> web.Response:
    if worker := request.app[SERVICE].workers.get(request.match_info["instance"]):
        worker.reconnect()
    return web.json_response({"ok": True})


@routes.post("/api/test-instance")
async def test_instance(request: web.Request) -> web.Response:
    """Try a connection without saving it."""
    service, data = request.app[SERVICE], await _json(request)
    data.pop("known_cameras", None)
    _restore_password(data, _instance(service, data.get("id")))
    inst = conf.parse({"instances": [data]}).instances[0]
    cameras = await _connect(request.app, inst)
    return web.json_response({"fingerprint": inst.fingerprint, "cameras": cameras})


@routes.post("/api/test-mail")
async def test_mail(request: web.Request) -> web.Response:
    service, data = request.app[SERVICE], await _json(request)
    smtp = data.get("smtp")
    if not isinstance(smtp, dict):
        raise BadInput("smtp: expected a mapping")
    if smtp.get("username"):
        _restore_password(smtp, service.config.smtp)
    smtp.pop("has_password", None)
    to = str(data.get("to") or "")
    if "@" not in to:
        raise BadInput("Enter an address to send the test to")
    try:
        await asyncio.to_thread(
            alerts.send_mail, conf.parse({"smtp": smtp}).smtp, [to], tr(request, "UniFi Protect Remote test"),
            tr(request, "E-mail alerts work.") + "\n",
        )  # fmt: skip
    except (OSError, ValueError, smtplib.SMTPException) as err:
        raise BadInput(f"Sending failed: {err}") from err
    return web.json_response({"ok": True})


@routes.post("/api/retry/{instance}")
async def retry(request: web.Request) -> web.Response:
    service, key = request.app[SERVICE], request.match_info["instance"]
    count = service.store.retry_failed(key)
    if worker := service.workers.get(key):
        worker.wake()
    return web.json_response({"count": count})


# --- recordings ---


def _query(request: web.Request) -> dict[str, Any]:
    query: dict[str, Any] = {k: request.query.get(k) for k in ("instance", "camera", "kind")}
    try:
        for key in ("since", "until"):
            query[key] = float(request.query.get(key) or 0)
        query["ids"] = [int(i) for i in request.query.get("ids", "").split(",") if i][:1000]
    except ValueError as err:
        raise BadInput("Invalid filter") from err
    return query


@routes.get("/api/clips")
async def clips(request: web.Request) -> web.Response:
    store, query = request.app[SERVICE].store, _query(request)
    try:
        offset = max(0, int(request.query.get("offset", 0)))
    except ValueError as err:
        raise BadInput("Invalid offset") from err
    columns = ("id", "instance", "camera", "camera_name", "kinds", "start", "end", "size")
    rows = [{c: r[c] for c in columns} for r in store.clips(query, 100, offset)]
    count, size = store.count(query)
    return web.json_response({"clips": rows, "count": count, "size": size})


@routes.get("/api/timeline")
async def timeline(request: web.Request) -> web.Response:
    """Number of recordings in equal parts of a time range, plus the time the whole archive spans."""
    store, query = request.app[SERVICE].store, _query(request)
    try:
        buckets = min(500, max(1, int(request.query.get("buckets", 100))))
    except ValueError as err:
        raise BadInput("Invalid filter") from err
    first, last = store.span(query)
    counts = store.timeline(query, buckets) if query["since"] < query["until"] else []
    return web.json_response({"counts": counts, "first": first, "last": last})


@routes.get(r"/api/clips/{id:\d+}/video")
async def video(request: web.Request) -> web.FileResponse:
    """Plays in the browser with range requests, or downloads with ?download=1."""
    file = request.app[SERVICE].store.file(int(request.match_info["id"]))
    if not file or not await asyncio.to_thread(file.is_file):
        raise web.HTTPNotFound(text=tr(request, "This file is missing in the storage folder"))
    headers = {"Content-Type": "video/mp4", "Cache-Control": "private, max-age=3600"}
    if request.query.get("download"):
        headers["Content-Disposition"] = f'attachment; filename="{file.name}"'
    return web.FileResponse(file, chunk_size=1 << 18, headers=headers)


class _Buffer:
    """Write-only target for zipfile that hands the bytes on in pieces."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data += data
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data, self.data = bytes(self.data), bytearray()
        return data


@routes.get("/api/zip")
async def download_zip(request: web.Request) -> web.StreamResponse:
    """Stream the selected clips (?ids=1,2) or everything a filter matches, without a temporary file."""
    store, query = request.app[SERVICE].store, _query(request)
    rows = store.clips(query)
    if not rows:
        raise web.HTTPNotFound(text=tr(request, "No recordings selected"))
    name = f"recordings-{datetime.now():%Y%m%d-%H%M%S}.zip"
    resp = web.StreamResponse(
        headers={"Content-Type": "application/zip", "Content-Disposition": f'attachment; filename="{name}"'}
    )
    await resp.prepare(request)
    buffer, missing = _Buffer(), []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:  # video does not compress
        for row in rows:
            try:
                source = await asyncio.to_thread(store.locate(row).open, "rb")
            except OSError:
                missing.append(row["path"])
                continue
            with source:
                info = zipfile.ZipInfo(row["path"], datetime.fromtimestamp(row["start"]).timetuple()[:6])
                with archive.open(info, "w", force_zip64=True) as entry:
                    while chunk := await asyncio.to_thread(source.read, 1 << 20):
                        entry.write(chunk)
                        await resp.write(buffer.take())
        if missing:
            archive.writestr("MISSING.txt", "Not found in the storage folder:\n" + "\n".join(missing))
    await resp.write(buffer.take())
    await resp.write_eof()
    return resp


def create_app(service: Service) -> web.Application:
    app = web.Application(middlewares=[errors, auth.middleware], client_max_size=1 << 20)
    app[SERVICE] = service
    app[CHECKED] = set()
    app.add_routes(routes)

    async def lifecycle(_: web.Application):
        await service.start()
        yield
        await service.stop()

    app.cleanup_ctx.append(lifecycle)
    return app
