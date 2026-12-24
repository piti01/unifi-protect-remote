"""One worker per console: find finished events, download them one at a time, stay gentle."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from .config import Instance
from .protect import AuthError, CertificateChanged, Offline, ProtectClient, ProtectError
from .store import StorageError, Store

log = logging.getLogger(__name__)

SETTLE = 8  # seconds until the console has written the end of a clip to disk
OVERLAP = 900  # look back this far on every check, for events that show up late
DAY = 86400
CONTINUOUS = 600  # 24/7 footage is fetched in slices of this length
MIN_CLIP = 10  # doorbell rings last one second, which is of no use as a video
MAX_ATTEMPTS = 8


def kinds_of(event: dict) -> list[str]:
    """Map a Protect event to our event kinds."""
    if event["type"] in ("motion", "ring"):
        return [event["type"]]
    if event["type"] == "smartAudioDetect":
        return ["audio"]
    found = {"audio" if t.startswith("alrm") else re.sub(r"[^A-Za-z]", "", t)
             for t in event.get("smartDetectTypes") or []}  # fmt: skip
    return sorted(found - {""}) or ["smart"]


def wants(inst: Instance, kinds: list[str]) -> bool:
    """Detections of a type this version does not know are kept, never dropped silently."""
    known = {"motion", "person", "vehicle", "animal", "package", "licensePlate", "face", "audio", "ring"}
    return bool(set(kinds) & set(inst.events)) or (bool(inst.events) and not set(kinds) & known)


class Worker:
    def __init__(self, inst: Instance, store: Store) -> None:
        self.inst, self.store = inst, store
        self.client: ProtectClient | None = None
        self.online = False
        self.error = ""  # why the console is not reachable
        self.storage_error = ""
        self.current = ""  # what is being downloaded
        self._check = asyncio.Event()  # the console reported a finished event
        self._queue = asyncio.Event()  # there may be something to download
        self._full_check = 0.0
        self._cameras_at = 0.0

    def key(self, name: str) -> str:
        return f"{self.inst.id}:{name}"

    def wake(self) -> None:
        self._queue.set()

    async def run(self) -> None:
        self.client = ProtectClient(self.inst)
        try:
            async with asyncio.TaskGroup() as group:
                for loop in (self._sync_loop, self._listen_loop, self._download_loop):
                    group.create_task(self._forever(loop))
        finally:
            await self.client.close()

    async def _forever(self, loop) -> None:
        """A bug in one loop must neither stop the backup nor spin."""
        while True:
            try:
                await loop()
            except Exception:
                log.exception("[%s] unexpected error, continuing in a minute", self.inst.id)
                await asyncio.sleep(60)

    # --- finding events ---

    async def _sync_loop(self) -> None:
        failures = 0
        while True:
            try:
                await self.sync()
            except ProtectError as err:
                if str(err) != self.error:
                    log.warning("[%s] %s", self.inst.id, err)
                self.online, self.error = False, str(err)
                failures += 1
                # Consoles lock accounts after a few wrong passwords, so go slow there.
                slow = isinstance(err, AuthError | CertificateChanged)
                await asyncio.sleep(300 if slow else min(300, 10 * 2 ** min(failures, 5)))
                continue
            if not self.online:
                log.info("[%s] connected", self.inst.id)
            self.online, self.error, failures = True, "", 0
            self._queue.set()
            try:
                async with asyncio.timeout(self.inst.poll_seconds):
                    await self._check.wait()
                await asyncio.sleep(SETTLE)  # several events often end together: ask once
            except TimeoutError:
                pass
            self._check.clear()

    async def sync(self) -> int:
        """Queue every wanted event since the last successful check. Returns the number of new clips."""
        inst, store, now = self.inst, self.store, time.time()
        if now - self._cameras_at > 3600:
            store.set_cameras(inst.id, await self.client.cameras())
            self._cameras_at = now
        cameras = store.cameras(inst.id)

        days = min(inst.backfill_days, inst.retention_days or inst.backfill_days)
        oldest = now - days * DAY
        selection = json.dumps([inst.cameras.mode, sorted(inst.cameras.ids), sorted(inst.events), days])
        if store.get(self.key("selection")) != selection:
            store.drop_pending(inst.id)
            store.unset(self.key("synced"))
        synced = float(store.get(self.key("synced"), "0")) or oldest
        full = now - self._full_check > 3600
        begin = max(oldest, synced - (DAY if full else OVERLAP))

        rows, running = [], now
        if set(inst.events) - {"continuous"}:
            async for event in self.client.events(begin, now):
                camera = cameras.get(event.get("camera") or "")
                if not camera or not event.get("start"):
                    continue
                start, end = event["start"] / 1000, (event.get("end") or 0) / 1000
                if not end:
                    running = min(running, start)
                    continue
                kinds = kinds_of(event)
                if inst.cameras.wants(camera["id"]) and camera["mode"] != "never" and wants(inst, kinds):
                    rows.append(self._row(event["id"], camera, kinds, start, max(end, start + MIN_CLIP)))
        else:
            await self.client.cameras()  # nothing to ask for, but notice when the console is gone
        if "continuous" in inst.events:
            for camera in cameras.values():
                if camera["mode"] == "always" and inst.cameras.wants(camera["id"]):
                    first = int(begin // CONTINUOUS) * CONTINUOUS
                    for start in range(first, int(now) - CONTINUOUS, CONTINUOUS):
                        name = f"c{start}-{camera['id']}"
                        rows.append(self._row(name, camera, ["continuous"], start, start + CONTINUOUS))

        added = store.add(rows)
        store.set(self.key("selection"), selection)
        # Events that are still running are looked up again, but one that never ends must not hold us back.
        store.set(self.key("synced"), max(running, now - DAY))
        store.set(self.key("contact"), time.time())
        if full:
            self._full_check = now
        if added:
            log.info("[%s] %d new clips", inst.id, added)
        return added

    def _row(self, event: str, camera: dict, kinds: list[str], start: float, end: float) -> tuple:
        now = time.time()
        # Consoles have been seen to report times hours ahead, so never wait long for a clip to finish.
        ready = min(end + SETTLE, now + 60)
        event = re.sub(r"[^A-Za-z0-9-]", "", event)
        return self.inst.id, event, camera["id"], camera["name"], ",".join(kinds), start, end, ready

    async def _listen_loop(self) -> None:
        """Turn live updates into immediate checks. If this breaks, polling still finds everything."""
        while True:
            if not self.online:
                await asyncio.sleep(1)
                continue
            try:
                async for _ in self.client.updates():
                    self._check.set()
            except ProtectError as err:
                log.debug("[%s] %s", self.inst.id, err)
            self._check.set()  # find out quickly whether the console is gone
            await asyncio.sleep(30)

    # --- downloading ---

    async def _download_loop(self) -> None:
        trouble = 0
        while True:
            clip = self.store.next_pending(self.inst.id) if self.online else None
            if clip is None:
                self._queue.clear()
                try:
                    async with asyncio.timeout(10):
                        await self._queue.wait()
                except TimeoutError:
                    pass
                continue
            try:
                await self.download(clip)
                trouble, self.storage_error = 0, ""
            except (StorageError, OSError) as err:
                # Our side is broken. Do not touch the console again until a write can succeed.
                trouble += 1
                if str(err) != self.storage_error:
                    log.error("[%s] storage: %s", self.inst.id, err)
                self.storage_error = str(err) if isinstance(err, OSError) else ""  # the service checks the rest
            except Offline as err:
                log.warning("[%s] %s", self.inst.id, err)
                self.online = False
                self._check.set()
            except ProtectError as err:
                trouble += 1
                log.warning("[%s] clip %s: %s", self.inst.id, clip["event"], err)
                self.store.failed(clip, str(err), MAX_ATTEMPTS)
            finally:
                self.current = ""
            # The pause keeps the console responsive, and grows while things go wrong.
            await asyncio.sleep(self.inst.pause_seconds + (min(600, 5 * 2 ** min(trouble, 8)) if trouble else 0))

    async def download(self, clip) -> None:
        await asyncio.to_thread(self.store.check_storage)
        path = self.store.clip_path(clip)
        self.current = f"{clip['camera_name']}, {clip['kinds']}"
        final: Path = self.store.root / path
        part = final.with_suffix(".part")
        await asyncio.to_thread(final.parent.mkdir, parents=True, exist_ok=True)
        try:
            size = await self.client.download(clip["camera"], clip["start"], clip["end"], part)
            await asyncio.to_thread(_commit, part, final)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        self.store.done(clip["id"], path, size)
        log.info("[%s] saved %s (%.1f MB)", self.inst.id, path, size / 1e6)


def _commit(part: Path, final: Path) -> None:
    """Flush to disk before renaming, so a file with its final name is always complete."""
    with part.open("rb") as f:
        os.fsync(f.fileno())
    os.replace(part, final)
