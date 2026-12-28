"""Minimal client for the parts of the private UniFi Protect API that a backup needs.

Everything that knows how UniFi talks lives in this file. The official integration API cannot export
recordings or list past events, see docs/evaluation.md. The calls follow github.com/uilibs/uiprotect.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import ssl
import struct
import time
import zlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, BinaryIO

import aiohttp

from .config import Instance

API = "/proxy/protect/api/"
EVENT_TYPES = [
    "motion", "ring", "smartDetectZone", "smartDetectLine", "smartDetectLoiterZone", "smartAudioDetect",
]  # fmt: skip
CORE_EVENT_TYPES = ["motion", "ring", "smartDetectZone", "smartAudioDetect"]
PAGE = 100
PAGE_PAUSE = 0.5  # a long backfill must not monopolise the console's database
CHUNK = 1 << 20


class ProtectError(Exception):
    """The console answered, but not with what was asked for."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Offline(ProtectError):
    """The console cannot be reached or does not let us in."""


class NoAnswer(Offline):
    """The connection was made, but the console did not answer this request."""


class AuthError(Offline):
    """Wrong credentials, or too many logins. Retrying quickly makes it worse."""


class CertificateChanged(Offline):
    def __init__(self, fingerprint: str) -> None:
        super().__init__("The console's TLS certificate changed. Trust the new one in the settings if expected.")
        self.fingerprint = fingerprint


def _why(err: Exception) -> str:
    """The reason in few words. asyncio hides "Connection refused" behind "Connect call failed (address)"."""
    text = getattr(err, "strerror", None) or str(err) or "timeout"
    return os.strerror(err.errno) if text.startswith("Connect call failed") else text


async def fetch_fingerprint(host: str, port: int) -> str:
    """SHA-256 of the certificate a console presents, used to pin it on first contact."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        async with asyncio.timeout(15):
            _, writer = await asyncio.open_connection(host, port, ssl=ctx)
    except (OSError, TimeoutError) as err:
        raise Offline(f"Cannot connect to {host}:{port}: {_why(err)}") from err
    cert = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    writer.close()
    return hashlib.sha256(cert).hexdigest()


def decode_update(data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a binary WebSocket message into its action and payload, each an 8-byte header plus JSON."""
    frames, pos = [], 0
    for _ in range(2):
        _, fmt, deflated, _, size = struct.unpack_from("!bbbbi", data, pos)
        raw = data[pos + 8 : pos + 8 + size]
        raw = zlib.decompress(raw) if deflated else raw
        frames.append(json.loads(raw) if fmt == 1 else {})
        pos += 8 + size
    return frames[0], frames[1]


def _create(target: Path) -> BinaryIO:
    """The folder is made only now, because deleting recordings meanwhile removes empty ones."""
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.open("wb")


def check_mp4(path: Path) -> None:
    """Walk the top-level MP4 boxes, so that a truncated or non-video answer never counts as a backup."""
    size, pos, seen = path.stat().st_size, 0, set()
    with path.open("rb") as f:
        while pos < size:
            f.seek(pos)
            head = f.read(16)
            if len(head) < 8:
                raise ProtectError("Incomplete video file")
            length, kind = struct.unpack_from("!I4s", head)
            if length == 1 and len(head) == 16:
                length = struct.unpack_from("!Q", head, 8)[0]
            elif length == 0:  # box extends to the end of the file
                length = size - pos
            if length < 8 or pos + length > size:
                raise ProtectError("Incomplete video file")
            seen.add(kind)
            pos += length
    if not {b"ftyp", b"moov", b"mdat"} <= seen:
        raise ProtectError("The console did not return a video")


class ProtectClient:
    def __init__(self, inst: Instance) -> None:
        self.inst = inst
        host = f"[{inst.host}]" if ":" in inst.host else inst.host
        self.base = f"https://{host}:{inst.port}"
        self.ssl: bool | aiohttp.Fingerprint = inst.tls == "verify"
        if inst.tls == "pin" and inst.fingerprint:
            self.ssl = aiohttp.Fingerprint(bytes.fromhex(inst.fingerprint))
        self._login_lock = asyncio.Lock()
        self._logged_in = 0.0
        self._event_types = EVENT_TYPES
        self._line_free = 0.0  # when the bandwidth limit allows the next chunk
        # unsafe=True: consoles are mostly addressed by IP, for which cookies are refused otherwise.
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))

    async def close(self) -> None:
        await self.http.close()

    async def _login(self, stale: float) -> None:
        async with self._login_lock:
            if self._logged_in != stale:  # another task has logged in meanwhile
                return
            self.http.cookie_jar.clear()
            body = {"username": self.inst.username, "password": self.inst.password, "rememberMe": True}
            async with self._send("POST", "/api/auth/login", json=body) as resp:
                if resp.status == 429:
                    raise AuthError("Too many logins, the console is blocking us for a while")
                if resp.status in (401, 403):
                    raise AuthError("Login failed: wrong username or password")
                if resp.status == 499:
                    raise AuthError("This account uses two-factor login. Create a local-access-only account.")
                if resp.status != 200:
                    raise Offline(f"Login failed: HTTP {resp.status}")
            self._logged_in = time.monotonic()

    def _send(self, method: str, path: str, **kw: Any) -> _Request:
        kw.setdefault("timeout", aiohttp.ClientTimeout(total=60, sock_connect=15))
        return _Request(self.http.request(method, self.base + path, ssl=self.ssl, allow_redirects=False, **kw))

    async def _get(self, path: str, **kw: Any) -> aiohttp.ClientResponse:
        """GET with one re-login. The caller must release the response."""
        for _ in range(2):
            if not self._logged_in:
                await self._login(0.0)
            session = self._logged_in
            resp = await self._send("GET", API + path, **kw).start()
            if resp.status == 200:
                return resp
            resp.release()
            if resp.status != 401:
                break
            await self._login(session)
        if resp.status == 401:
            raise AuthError("The console rejects our session")
        if resp.status == 403:
            raise ProtectError("Permission denied. The account needs access to this camera and its recordings.")
        if resp.status in (502, 503, 504) and not path.startswith("video/"):
            raise Offline(f"UniFi Protect is not running (HTTP {resp.status})")
        raise ProtectError(f"HTTP {resp.status} for {path}", resp.status)

    async def _json(self, path: str, **kw: Any) -> Any:
        resp = await self._get(path, **kw)
        try:
            return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise ProtectError(f"Unreadable answer for {path}: {err or 'timeout'}") from err
        finally:
            resp.release()

    async def cameras(self) -> list[dict[str, str]]:
        """Adopted cameras as id, name and recording mode (always, detections, schedule, never)."""
        return [
            {
                "id": c["id"],
                "name": c.get("name") or c.get("type") or c["id"],
                "mode": (c.get("recordingSettings") or {}).get("mode", ""),
            }
            for c in await self._json("cameras")
            if not c.get("isAdoptedByOther") and str(c["id"]).isalnum()  # the id becomes part of file names
        ]

    async def events(self, start: float, end: float) -> AsyncIterator[dict[str, Any]]:
        """Camera events that started between two Unix times, oldest first, running ones included."""
        seen: set[str] = set()
        cursor = int(start * 1000)
        while True:
            params = [("start", cursor), ("end", int(end * 1000)), ("limit", PAGE), ("orderDirection", "ASC")]
            try:
                page = await self._json("events", params=params + [("types", t) for t in self._event_types])
            except ProtectError as err:
                if err.status != 400 or self._event_types is CORE_EVENT_TYPES:
                    raise
                self._event_types = CORE_EVENT_TYPES  # older Protect versions reject types they don't know
                continue
            fresh = [e for e in page if e["id"] not in seen]
            for event in fresh:
                seen.add(event["id"])
                yield event
            if len(page) < PAGE or not fresh:
                return
            cursor = max(e["start"] for e in page)
            await asyncio.sleep(PAGE_PAUSE)

    async def download(self, camera: str, start: float, end: float, target: Path) -> int:
        """Stream one clip into `target` and return its size. OSError means our own storage failed."""
        params = {"camera": camera, "start": round(start * 1000), "end": round(end * 1000), "channel": 0}
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=180)
        try:
            resp = await self._get("video/export", params=params, timeout=timeout)
        except NoAnswer as err:  # a problem of this clip, or it would be retried forever
            raise ProtectError(str(err)) from err
        size = 0
        # Disk access runs in threads: a hanging network mount must not freeze the web interface.
        try:
            file = await asyncio.to_thread(_create, target)
            try:
                while chunk := await _read(resp):
                    await asyncio.to_thread(file.write, chunk)
                    size += len(chunk)
                    await self._throttle(len(chunk))
            finally:
                await asyncio.to_thread(file.close)
        finally:
            resp.close()
        await asyncio.to_thread(check_mp4, target)
        return size

    async def _throttle(self, size: int) -> None:
        """Keep all parallel downloads together below the bandwidth limit."""
        if self.inst.max_mbit:
            now = time.monotonic()
            self._line_free = max(self._line_free, now) + size * 8 / (self.inst.max_mbit * 1e6)
            await asyncio.sleep(self._line_free - now)

    async def updates(self) -> AsyncIterator[None]:
        """Yield whenever an event has finished. Only a wake-up call: data always comes from events()."""
        if not self._logged_in:
            await self._login(0.0)
        url = self.base + "/proxy/protect/ws/updates"
        try:
            # A short goodbye, or stopping the backup of a silent console would take ten seconds.
            patience = aiohttp.ClientWSTimeout(ws_close=1)
            async with self.http.ws_connect(url, ssl=self.ssl, heartbeat=30, max_msg_size=0, timeout=patience) as ws:
                async for msg in ws:
                    if msg.type is not aiohttp.WSMsgType.BINARY:
                        continue
                    try:
                        action, payload = decode_update(msg.data)
                    except (struct.error, ValueError, zlib.error):
                        continue
                    if action.get("modelKey") == "event" and payload.get("end"):
                        yield
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise Offline(f"Live updates failed: {err or 'timeout'}") from err


async def _read(resp: aiohttp.ClientResponse) -> bytes:
    """Up to CHUNK bytes; separates network errors from the OSErrors of local storage."""
    parts, size = [], 0
    try:
        while size < CHUNK and (part := await resp.content.read(CHUNK - size)):
            parts.append(part)
            size += len(part)
    except (aiohttp.ClientError, OSError, TimeoutError) as err:
        raise ProtectError(f"Download interrupted: {err or 'timeout'}") from err
    return b"".join(parts)


class _Request:
    """Wraps an aiohttp request so that transport failures surface as Offline."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx

    async def start(self) -> aiohttp.ClientResponse:
        try:
            return await self.ctx
        except aiohttp.ServerFingerprintMismatch as err:
            raise CertificateChanged(err.got.hex()) from err
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as err:
            raise Offline(f"Cannot reach the console: {_why(err)}") from err
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise NoAnswer(f"The console did not answer: {err or 'timeout'}") from err

    async def __aenter__(self) -> aiohttp.ClientResponse:
        self.resp = await self.start()
        return self.resp

    async def __aexit__(self, *_: object) -> None:
        self.resp.release()
