"""Minimal client for the parts of the private UniFi Protect API that a backup needs.

Everything that knows how UniFi talks lives in this file. The official integration API cannot export
recordings or list past events, see docs/evaluation.md. The calls follow github.com/uilibs/uiprotect.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import ssl
import struct
import time
import zlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, BinaryIO

import aiohttp

from .config import Instance
from .i18n import msg

log = logging.getLogger(__name__)
API = "/proxy/protect/api/"
_CORE = ["motion", "ring", "smartDetectZone", "smartAudioDetect"]
_ZONES = [*_CORE, "smartDetectLine", "smartDetectLoiterZone"]
# Older Protect versions reject a request with types they don't know, so it is repeated with fewer.
EVENT_TYPES = [[*_ZONES, "nfcCardScanned", "fingerprintIdentified"], _ZONES, _CORE]
PAGE = 100
PAGE_PAUSE = 0.5  # a long backfill must not monopolise the console's database
CHUNK = 1 << 20
MAX_UPDATE = 1 << 24  # bytes of a live update, also after unpacking it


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
        raise Offline(
            msg("Cannot connect to {host}:{port}: {reason}", host=host, port=port, reason=_why(err))
        ) from err
    cert = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    writer.close()
    return hashlib.sha256(cert).hexdigest()


def decode_update(data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a binary WebSocket message into its action and payload, each an 8-byte header plus JSON."""
    frames, pos = [], 0
    for _ in range(2):
        _, fmt, deflated, _, size = struct.unpack_from("!bbbbi", data, pos)
        raw = data[pos + 8 : pos + 8 + size]
        raw = zlib.decompressobj().decompress(raw, MAX_UPDATE) if deflated else raw
        content = json.loads(raw) if fmt == 1 else {}
        if size < 0 or not isinstance(content, dict):
            raise ValueError("not a live update")
        frames.append(content)
        pos += 8 + size
    return frames[0], frames[1]


def _create(target: Path) -> BinaryIO:
    """The folder is made only now, because deleting recordings meanwhile removes empty ones."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    return target.open("xb")  # never through a symbolic link that someone put there


def _camera(data: Any) -> dict[str, str] | None:
    """What we need of a camera, checked: the id becomes part of file names, and the name is shown to people."""
    if not isinstance(data, dict) or not isinstance(data.get("id"), str):
        return None
    if not re.fullmatch(r"[A-Za-z0-9]{1,64}", data["id"]):
        return None
    settings = data.get("recordingSettings")
    name = re.sub(r"[\x00-\x1f\x7f\ud800-\udfff]", "", str(data.get("name") or data.get("type") or data["id"]))
    return {
        "id": data["id"],
        "name": name[:200],
        "mode": str(settings.get("mode", "")) if isinstance(settings, dict) else "",
    }


def _is_event(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    times = [data.get("start"), data.get("end") or 0]
    return (
        bool(re.search(r"[A-Za-z0-9]", str(data.get("id"))))
        and isinstance(data["id"], str)
        and isinstance(data.get("type"), str)
        and isinstance(data.get("camera") or "", str)
        and all(type(t) in (int, float) and 0 <= t < 1e14 for t in times)
        and all(isinstance(t, str) for t in data.get("smartDetectTypes") or [])
    )


def _duration(f: BinaryIO, pos: int, end: int) -> float | None:
    """Seconds according to the header in the "moov" box between `pos` and `end`, None if it does not say."""
    for _ in range(16):  # the header is the first box in practice
        f.seek(pos)
        head = f.read(40)
        if pos + 40 > end or len(head) < 40:
            return None
        length, kind, version = struct.unpack_from("!I4sB", head)
        if kind == b"mvhd":
            scale, units = struct.unpack_from("!IQ" if version else "!II", head, 28 if version else 20)
            unknown = 2**64 - 1 if version else 2**32 - 1
            return units / scale if scale and units not in (0, unknown) else None
        if length < 8:
            return None
        pos += length
    return None


def check_mp4(path: Path) -> float | None:
    """Walk the top-level MP4 boxes, so that a truncated or non-video answer never counts as a backup.

    Returns the seconds of video, or None if the file does not say.
    """
    size, pos, seen, seconds = path.stat().st_size, 0, set(), None
    with path.open("rb") as f:
        while pos < size:
            f.seek(pos)
            head = f.read(16)
            if len(head) < 8:
                raise ProtectError("Incomplete video file")
            length, kind = struct.unpack_from("!I4s", head)
            body = pos + (16 if length == 1 else 8)
            if length == 1 and len(head) == 16:
                length = struct.unpack_from("!Q", head, 8)[0]
            elif length == 0:  # box extends to the end of the file
                length = size - pos
            if length < 8 or pos + length > size:
                raise ProtectError("Incomplete video file")
            if kind == b"moov":
                seconds = _duration(f, body, pos + length)
            seen.add(kind)
            pos += length
    if not {b"ftyp", b"moov", b"mdat"} <= seen:
        raise ProtectError("The console did not return a video")
    return seconds


class ProtectClient:
    def __init__(self, inst: Instance) -> None:
        self.inst = inst
        host = f"[{inst.host}]" if ":" in inst.host else inst.host
        self.base = f"https://{host}:{inst.port}"
        self._login_lock = asyncio.Lock()
        self._logged_in = 0.0
        self._event_types = 0  # which of EVENT_TYPES this console understands
        self._line_free = 0.0  # when the bandwidth limit allows the next chunk
        # unsafe=True: consoles are mostly addressed by IP, for which cookies are refused otherwise.
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))

    @property
    def ssl(self) -> bool | aiohttp.Fingerprint:
        if self.inst.tls != "pin":
            return self.inst.tls == "verify"
        if not self.inst.fingerprint:
            raise Offline("The console's certificate is not known yet.")  # never send the password without a check
        return aiohttp.Fingerprint(bytes.fromhex(self.inst.fingerprint))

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
                    raise Offline(msg("Login failed: HTTP {status}", status=resp.status))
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
            raise Offline(msg("UniFi Protect is not running (HTTP {status})", status=resp.status))
        raise ProtectError(msg("HTTP {status} for {path}", status=resp.status, path=path), resp.status)

    async def _list(self, path: str, **kw: Any) -> list:
        resp = await self._get(path, **kw)
        try:
            data = await resp.json(content_type=None)
            if not isinstance(data, list):
                raise ValueError("not a list")
            return data
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise ProtectError(
                msg("Unreadable answer for {path}: {reason}", path=path, reason=str(err) or "timeout")
            ) from err
        finally:
            resp.release()

    async def cameras(self) -> list[dict[str, str]]:
        """Adopted cameras as id, name and recording mode (always, detections, schedule, never)."""
        found = []
        for data in await self._list("cameras"):
            if camera := _camera(data):
                if not data.get("isAdoptedByOther"):
                    found.append(camera)
            else:
                log.warning("ignored a camera with invalid data")
        return found

    async def events(self, start: float, end: float) -> AsyncIterator[dict[str, Any]]:
        """Camera events that started between two Unix times, oldest first, running ones included."""
        seen: set[str] = set()
        cursor = int(start * 1000)
        while True:
            params = [("start", cursor), ("end", int(end * 1000)), ("limit", PAGE), ("orderDirection", "ASC")]
            try:
                page = await self._list(
                    "events", params=params + [("types", t) for t in EVENT_TYPES[self._event_types]]
                )
            except ProtectError as err:
                if err.status != 400 or self._event_types == len(EVENT_TYPES) - 1:
                    raise
                left_out = set(EVENT_TYPES[self._event_types])
                self._event_types += 1
                left_out -= set(EVENT_TYPES[self._event_types])
                log.warning("[%s] the console does not know the events %s", self.inst.id, ", ".join(sorted(left_out)))
                continue
            valid = [e for e in page if _is_event(e)]
            if len(valid) < len(page):
                log.warning("ignored %d events with invalid data", len(page) - len(valid))
            fresh = [e for e in valid if e["id"] not in seen]
            for event in fresh:
                seen.add(event["id"])
                yield event
            if len(page) < PAGE or not fresh:
                return
            cursor = max(e["start"] for e in valid)
            await asyncio.sleep(PAGE_PAUSE)

    async def download(self, camera: str, start: float, end: float, target: Path) -> tuple[int, float | None]:
        """Stream one clip into `target`. Returns its size and, if known, the seconds of video.

        OSError means our own storage failed.
        """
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
        return size, await asyncio.to_thread(check_mp4, target)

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
            async with self.http.ws_connect(
                url, ssl=self.ssl, heartbeat=30, max_msg_size=MAX_UPDATE, timeout=patience
            ) as ws:
                async for message in ws:
                    if message.type is not aiohttp.WSMsgType.BINARY:
                        continue
                    try:
                        action, payload = decode_update(message.data)
                    except (struct.error, ValueError, zlib.error):
                        continue
                    if action.get("modelKey") == "event" and payload.get("end"):
                        yield
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise Offline(msg("Live updates failed: {reason}", reason=str(err) or "timeout")) from err


async def _read(resp: aiohttp.ClientResponse) -> bytes:
    """Up to CHUNK bytes; separates network errors from the OSErrors of local storage."""
    parts, size = [], 0
    try:
        while size < CHUNK and (part := await resp.content.read(CHUNK - size)):
            parts.append(part)
            size += len(part)
    except (aiohttp.ClientError, OSError, TimeoutError) as err:
        raise ProtectError(msg("Download interrupted: {reason}", reason=str(err) or "timeout")) from err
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
            raise Offline(msg("Cannot reach the console: {reason}", reason=_why(err))) from err
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise NoAnswer(msg("The console did not answer: {reason}", reason=str(err) or "timeout")) from err

    async def __aenter__(self) -> aiohttp.ClientResponse:
        self.resp = await self.start()
        return self.resp

    async def __aexit__(self, *_: object) -> None:
        self.resp.release()
