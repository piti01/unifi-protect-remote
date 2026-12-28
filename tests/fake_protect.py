"""A stand-in for a UniFi Protect console: TLS, login, cameras, events, export and live updates.

Used by the tests, and by hand: python tests/fake_protect.py --video some.mp4
Then set up 127.0.0.1, port 7443, user "backup", password "secret". A new event ends every 20 seconds.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import ssl
import struct
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

from aiohttp import web


def box(kind: bytes, body: bytes = b"") -> bytes:
    return struct.pack("!I4s", len(body) + 8, kind) + body


def mp4(moov: bytes) -> bytes:
    return box(b"ftyp", b"isom0000") + box(b"mdat", b"v" * 300_000) + box(b"moov", moov)


def mp4_of(seconds: float) -> bytes:
    """A file whose header says how long it is."""
    return mp4(box(b"mvhd", struct.pack("!5I", 0, 0, 0, 1000, round(seconds * 1000)) + bytes(80)))


MP4 = mp4(b"m" * 64)  # does not say how long it is


def make_cert(folder: Path) -> tuple[Path, Path, str]:
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=unifi.local",
         "-keyout", key, "-out", cert],
        check=True, capture_output=True,
    )  # fmt: skip
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return cert, key, hashlib.sha256(der).hexdigest()


def frame(data: dict, deflate: bool) -> bytes:
    raw = json.dumps(data).encode()
    raw = zlib.compress(raw) if deflate else raw
    return struct.pack("!bbbbi", 1, 1, deflate, 0, len(raw)) + raw


class FakeProtect:
    def __init__(self) -> None:
        self.cameras = [self.camera("cam1", "Front Door"), self.camera("cam2", "Garage")]
        self.events: list[dict] = []
        self.video = MP4
        self.lengths: list[float] = []  # seconds of video in the next exports, then `video` again
        self.logins = 0
        self.exports: list[dict] = []
        self.event_queries: list[dict] = []
        self.parallel = self.max_parallel = 0
        self.export_mode = "ok"  # ok, error, truncated, html
        self.export_delay = 0.0
        self.known_types: set[str] | None = None  # answer 400 to others, like an old version
        self.sessions: set[str] = set()
        self.sockets: set[web.WebSocketResponse] = set()
        self.runner: web.AppRunner | None = None
        self.port = 0
        self.files: tuple[Path, Path] | None = None
        self.deaf = False  # never answers when the client closes the live connection

    @staticmethod
    def camera(key: str, name: str, mode: str = "detections") -> dict:
        return {"id": key, "name": name, "isAdoptedByOther": False, "recordingSettings": {"mode": mode}}

    def add_event(self, camera="cam1", kind="motion", ago=60.0, length: float | None = 10.0, smart=()) -> dict:
        start = int((time.time() - ago) * 1000)
        event = {
            "id": f"{len(self.events):024x}", "type": kind, "camera": camera, "start": start,
            "end": None if length is None else start + int(length * 1000), "smartDetectTypes": list(smart),
            "modelKey": "event",
        }  # fmt: skip
        self.events.append(event)
        return event

    async def announce(self, event: dict) -> None:
        action = {"action": "update", "modelKey": "event", "id": event["id"], "newUpdateId": "x"}
        # Consoles have been seen to send shifted times here, so the client must not use them.
        payload = {"end": event["end"] + 3 * 3600 * 1000}
        for ws in list(self.sockets):
            await ws.send_bytes(b"garbage")
            await ws.send_bytes(frame(action, False) + frame(payload, True))

    def _check(self, request: web.Request) -> None:
        if request.cookies.get("TOKEN") not in self.sessions:
            raise web.HTTPUnauthorized

    async def _login(self, request: web.Request) -> web.Response:
        self.logins += 1
        body = await request.json()
        if (body["username"], body["password"]) != ("backup", "secret"):
            raise web.HTTPUnauthorized
        token = f"t{self.logins}"
        self.sessions.add(token)
        resp = web.json_response({})
        resp.set_cookie("TOKEN", token, httponly=True, secure=True)
        return resp

    async def _cameras(self, request: web.Request) -> web.Response:
        self._check(request)
        return web.json_response(self.cameras)

    async def _events(self, request: web.Request) -> web.Response:
        self._check(request)
        q = request.query
        types = set(q.getall("types"))
        self.event_queries.append(dict(q))
        if self.known_types is not None and types - self.known_types:
            raise web.HTTPBadRequest
        assert q["orderDirection"] == "ASC"
        found = [e for e in self.events if int(q["start"]) <= e["start"] <= int(q["end"]) and e["type"] in types]
        return web.json_response(sorted(found, key=lambda e: e["start"])[: int(q["limit"])])

    async def _export(self, request: web.Request) -> web.StreamResponse:
        self._check(request)
        self.exports.append(dict(request.query))
        self.parallel += 1
        self.max_parallel = max(self.max_parallel, self.parallel)
        try:
            await asyncio.sleep(self.export_delay)
            if self.export_mode == "error":
                raise web.HTTPInternalServerError
            if self.export_mode == "html":
                return web.Response(text="<html>", content_type="text/html")
            video = mp4_of(self.lengths.pop(0)) if self.lengths else self.video
            body = video[:-20] if self.export_mode == "truncated" else video
            resp = web.StreamResponse()  # chunked, without a length, like the real one
            await resp.prepare(request)
            await resp.write(body)
            await resp.write_eof()
            return resp
        finally:
            self.parallel -= 1

    async def _updates(self, request: web.Request) -> web.WebSocketResponse:
        self._check(request)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        try:
            while self.deaf:
                await asyncio.sleep(0.1)
            async for _ in ws:
                pass
        finally:
            self.sockets.discard(ws)
        return ws

    async def start(self, cert: Path, key: Path, port: int = 0) -> None:
        self.files = cert, key
        app = web.Application()
        app.router.add_post("/api/auth/login", self._login)
        app.router.add_get("/proxy/protect/api/cameras", self._cameras)
        app.router.add_get("/proxy/protect/api/events", self._events)
        app.router.add_get("/proxy/protect/api/video/export", self._export)
        app.router.add_get("/proxy/protect/ws/updates", self._updates)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", port or self.port, ssl_context=ctx).start()
        self.port = self.runner.addresses[0][1]

    async def stop(self) -> None:
        for ws in list(self.sockets):
            await ws.close()
        if self.runner:
            await self.runner.cleanup()
            self.runner = None


async def demo(video: Path | None, port: int) -> None:
    fake = FakeProtect()
    fake.cameras += [fake.camera("cam3", "Garden <b>& Pool</b>", "always"), fake.camera("cam4", "Old Shed", "never")]
    if video:
        fake.video = video.read_bytes()
    choices = [("motion", ()), ("smartDetectZone", ("person",)), ("smartDetectZone", ("person", "vehicle")),
               ("ring", ()), ("smartAudioDetect", ("alrmSmoke",)), ("nfcCardScanned", ())]  # fmt: skip
    for _ in range(150):
        kind, smart = random.choice(choices)
        camera, ago = random.choice(["cam1", "cam2", "cam3"]), random.uniform(60, 3 * 86400)
        fake.add_event(camera, kind, ago, 12, smart)
        if kind == "smartDetectZone":  # consoles often list the same moment as motion, too
            fake.add_event(camera, "motion", ago + random.uniform(-2, 2), 12)
    with tempfile.TemporaryDirectory() as folder:
        cert, key, _ = make_cert(Path(folder))
        await fake.start(cert, key, port)
        print(f"Fake console on 127.0.0.1:{fake.port}, user backup, password secret", flush=True)
        while True:
            await asyncio.sleep(20)
            kind, smart = random.choice(choices)
            await fake.announce(fake.add_event("cam1", kind, 12, 12, smart))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path)
    parser.add_argument("--port", type=int, default=7443)
    options = parser.parse_args()
    asyncio.run(demo(options.video, options.port))
