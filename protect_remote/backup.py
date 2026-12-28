"""One worker per console: find finished events, download a few at a time, stay gentle."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from bisect import bisect_left
from functools import partial
from pathlib import Path

from .config import EVENT_KINDS, Instance
from .protect import AuthError, CertificateChanged, Offline, ProtectClient, ProtectError, fetch_fingerprint
from .store import StorageError, Store

log = logging.getLogger(__name__)

SETTLE = 8  # seconds until the console has written the end of a clip to disk
OVERLAP = 900  # look back this far on every check, for events that show up late
DAY = 86400
CONTINUOUS = 600  # 24/7 footage is fetched in slices of this length
MIN_CLIP = 10  # doorbell rings last one second, which is of no use as a video
MAX_ATTEMPTS = 8
SHORT = 5  # seconds that may be missing: consoles cut clips at key frames, which are up to this far apart
FRESH = 300  # a clip that ended less than this ago may be short because the console was still writing it
RECHECK = 30  # seconds until such a clip is fetched once more


def kinds_of(event: dict) -> list[str]:
    """Map a Protect event to our event kinds."""
    if event["type"] in ("motion", "ring"):
        return [event["type"]]
    if event["type"] in ("nfcCardScanned", "fingerprintIdentified"):
        return ["access"]
    if event["type"] == "smartAudioDetect":
        return ["audio"]
    found = {"audio" if t.startswith("alrm") else re.sub(r"[^A-Za-z]", "", t)
             for t in event.get("smartDetectTypes") or []}  # fmt: skip
    return sorted(found - {""}) or ["smart"]


def wants(events: list[str], kinds: list[str]) -> bool:
    """Detections of a type this version does not know are kept, never dropped silently."""
    return bool(set(kinds) & set(events)) or (bool(events) and not set(kinds) & set(EVENT_KINDS))


class Worker:
    def __init__(self, inst: Instance, store: Store) -> None:
        self.inst, self.store = inst, store
        self.client: ProtectClient | None = None
        self.online = False
        self.error = ""  # why the console is not reachable
        self.storage_error = ""
        self.current: dict[int, dict] = {}  # clips being downloaded, by id
        self._check = asyncio.Event()  # the console reported a finished event
        self._queue = asyncio.Event()  # there may be something to download
        self._retry = asyncio.Event()  # someone pressed "reconnect"
        self._searching = False  # logged in, first look at the event list still running
        self._trouble = 0  # failed downloads in a row
        self._hold = 0.0  # no download before this time
        self._full_check = 0.0
        self._cameras_at = 0.0

    def key(self, name: str) -> str:
        return f"{self.inst.id}:{name}"

    @property
    def state(self) -> str:
        if self.online:
            return "connected"
        if self.error:
            return "disconnected"
        return "searching" if self._searching else "connecting"

    def wake(self) -> None:
        self._queue.set()

    def reconnect(self) -> None:
        """Try again now instead of waiting for the next automatic attempt."""
        if self.error:
            self.error = ""
            self._retry.set()

    def retry(self) -> None:
        """Someone does not want to wait for the growing delay after failed downloads."""
        self._hold = 0.0
        self.wake()

    async def run(self) -> None:
        self.client = ProtectClient(self.inst)
        try:
            async with asyncio.TaskGroup() as group:
                for loop in (self._sync_loop, self._listen_loop):
                    group.create_task(self._forever(loop))
                for slot in range(self.inst.parallel_downloads):
                    group.create_task(self._forever(partial(self._download_loop, slot)))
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
                self.online, self.error, self._searching = False, str(err), False
                self._retry.clear()
                failures += 1
                # Consoles lock accounts after a few wrong passwords, so go slow there.
                slow = isinstance(err, AuthError | CertificateChanged)
                await _wait(self._retry, 300 if slow else min(300, 10 * 2 ** min(failures, 5)))
                continue
            if not self.online:
                log.info("[%s] connected", self.inst.id)
            self.online, self.error, failures = True, "", 0
            self._queue.set()
            if await _wait(self._check, self.inst.poll_seconds):
                await asyncio.sleep(SETTLE)  # several events often end together: ask once
            self._check.clear()

    async def sync(self) -> int:
        """Queue every wanted event since the last successful check. Returns the number of new clips."""
        inst, store, now = self.inst, self.store, time.time()
        if inst.tls == "pin" and not inst.fingerprint:
            await self._pin()
        if now - self._cameras_at > 3600:
            store.set_cameras(inst.id, await self.client.cameras())
            self._cameras_at = now
        cameras = store.cameras(inst.id)
        self._searching = True
        wanted = {c: set(inst.events_of(c)) for c, cam in cameras.items()
                  if inst.cameras.wants(c) and cam["mode"] != "never"}  # fmt: skip

        days = min(inst.backfill_days, inst.retention_days or inst.backfill_days)
        selection = json.dumps([inst.cameras.mode, sorted(inst.cameras.ids), sorted(inst.events), days])
        if inst.camera_events:
            selection += json.dumps(inst.camera_events, sort_keys=True)
        if inst.skip_motion:
            selection += json.dumps(["skip_motion", inst.skip_motion_seconds])
        first, synced = (float(store.get(self.key(name), "0")) for name in ("first", "synced"))
        if store.get(self.key("selection")) != selection:
            # `backfill_days` limits only the first look. What we knew of, but had not saved yet, is looked up again.
            missing = min(synced - OVERLAP if synced else now, store.oldest_pending(inst.id) or now)
            first = min(now - days * DAY, max(first, missing))
            store.set(self.key("first"), first)
            store.unset(self.key("synced"))
            store.drop_pending(inst.id)
            store.set(self.key("selection"), selection)
            synced = 0.0
        full = now - self._full_check > 3600
        # After an outage of any length everything is fetched that would not expire at once.
        kept = now - inst.retention_days * DAY if inst.retention_days else 0
        begin = max(first, kept, synced - (DAY if full else OVERLAP))

        rows, running = [], now
        window = round(inst.skip_motion_seconds * 1000) if inst.skip_motion else 0  # in ms, like the events
        motions: list[tuple[dict, tuple]] = []  # decided once all detections are known
        detections: dict[str, list[tuple[int, bool]]] = {}  # camera -> start in ms and whether it has ended
        if set().union(*wanted.values()) - {"continuous"}:
            async for event in self.client.events(begin - window / 1000, now):
                camera = cameras.get(event.get("camera") or "")
                if not camera or not event.get("start"):
                    continue
                start, end = event["start"] / 1000, (event.get("end") or 0) / 1000
                kinds = kinds_of(event)
                wanted_here = wants(wanted.get(camera["id"], ()), kinds)
                # Only a detection that is saved itself can stand in for the motion. A ring or card is too short.
                if inst.skip_motion and wanted_here and kinds not in (["motion"], ["ring"], ["access"]):
                    detections.setdefault(camera["id"], []).append((event["start"], bool(end)))
                if not end:
                    running = min(running, start)
                    continue
                if not wanted_here:
                    continue
                row = self._row(event["id"], camera, kinds, start, max(end, start + MIN_CLIP))
                if not inst.skip_motion or kinds != ["motion"]:
                    rows.append(row)
                elif start >= begin:  # earlier ones were decided before, when their detections were in view
                    motions.append((event, row))
        else:
            await self.client.cameras()  # nothing to ask for, but notice when the console is gone
        for event, row in motions:
            verdict = _duplicate(event["start"], detections.get(event["camera"], []), window, now)
            if verdict is None:
                running = min(running, event["start"] / 1000)  # look again
            elif not verdict:
                rows.append(row)
        for key, events in wanted.items():
            if "continuous" in events and cameras[key]["mode"] == "always":
                first = int(begin // CONTINUOUS) * CONTINUOUS
                for start in range(first, int(now) - CONTINUOUS, CONTINUOUS):
                    name = f"c{start}-{key}"
                    rows.append(self._row(name, cameras[key], ["continuous"], start, start + CONTINUOUS))

        added = store.add(rows)
        # Events that are still running are looked up again, but one that never ends must not hold us back.
        store.set(self.key("synced"), max(running, now - DAY))
        store.set(self.key("contact"), time.time())
        if full:
            self._full_check = now
        if added:
            log.info("[%s] %d new clips", inst.id, added)
        return added

    async def _pin(self) -> None:
        """Remember the certificate at the first contact, in the index: a file written by hand stays as it is."""
        inst, key = self.inst, self.key("certificate")
        saved = json.loads(self.store.get(key, "[]"))
        if saved[:2] != [inst.host, inst.port]:
            saved = [inst.host, inst.port, await fetch_fingerprint(inst.host, inst.port)]
            self.store.set(key, json.dumps(saved))
        inst.fingerprint = saved[2]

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

    async def _download_loop(self, slot: int) -> None:
        """One of several in parallel. While things go wrong only the first one tries, the others wait."""
        while True:
            held = self._hold - time.monotonic()
            if held > 0 or (self._trouble and slot):
                await asyncio.sleep(1)  # not for all of it, because of retry()
                continue
            clip = self.store.next_pending(self.inst.id, self.current) if self.online else None
            if clip is None:
                self._queue.clear()
                await _wait(self._queue, 10)
                continue
            self.current[clip["id"]] = {"camera": clip["camera_name"], "kinds": clip["kinds"]}
            try:
                await self.download(clip)
                self._trouble, self.storage_error = 0, ""
            except (StorageError, OSError) as err:
                # Our side is broken. Do not touch the console again until a write can succeed.
                self._back_off()
                if str(err) != self.storage_error:
                    log.error("[%s] storage: %s", self.inst.id, err)
                self.storage_error = str(err) if isinstance(err, OSError) else ""  # the service checks the rest
            except Offline as err:
                log.warning("[%s] %s", self.inst.id, err)
                self.online = False
                self._check.set()
            except ProtectError as err:
                self._back_off()
                log.warning("[%s] clip %s: %s", self.inst.id, clip["event"], err)
                self.store.failed(clip, str(err), MAX_ATTEMPTS)
            finally:
                del self.current[clip["id"]]
            await asyncio.sleep(self.inst.pause_seconds)  # keeps the console responsive

    def _back_off(self) -> None:
        """Wait longer after every failure. Downloads that fail together count once."""
        if time.monotonic() >= self._hold:
            self._trouble += 1
            self._hold = time.monotonic() + min(600, 5 * 2 ** min(self._trouble, 8))

    async def download(self, clip) -> None:
        root = self.store.root_of(self.inst.id)
        await asyncio.to_thread(self.store.check_storage, root)
        path = self.store.clip_path(clip)
        final: Path = root / path
        size, length = await self._fetch(clip, final)
        self.store.done(clip["id"], root, path, size, length)
        log.info("[%s] saved %s (%.1f MB)", self.inst.id, path, size / 1e6)
        if length is None:
            return
        # Part of the footage is missing. What there is has been saved, so that nothing gets lost while we wait.
        if time.time() - clip["end"] < FRESH:
            await asyncio.sleep(RECHECK)
            await asyncio.to_thread(self.store.check_storage, root)
            try:
                if longer := await self._fetch(clip, final, length):
                    size, length = longer
                    self.store.done(clip["id"], root, path, size, length)
            except ProtectError as err:
                log.warning("[%s] clip %s: %s", self.inst.id, clip["event"], err)
        if length is not None:
            wanted = clip["end"] - clip["start"]
            log.warning("[%s] %s has only %.0f of %.0f seconds", self.inst.id, path, length, wanted)

    async def _fetch(self, clip, final: Path, longer_than: float | None = None) -> tuple[int, float | None] | None:
        """Save a clip. Returns its size and, only if footage is missing, the seconds of video.

        With `longer_than`, the clip is there already. It is replaced only by a longer one, otherwise returns None.
        """
        part = final.with_suffix(".part")
        try:
            size, length = await self.client.download(clip["camera"], clip["start"], clip["end"], part)
            if length is not None and length >= clip["end"] - clip["start"] - SHORT:
                length = None
            if longer_than is not None:
                gone = not self.store.file(clip["id"])  # someone deleted it meanwhile
                if gone or (length is not None and length <= longer_than):
                    await asyncio.to_thread(part.unlink, missing_ok=True)
                    return None
            await asyncio.to_thread(_commit, part, final)
            return size, length
        except BaseException:
            await asyncio.to_thread(part.unlink, missing_ok=True)
            raise


def _duplicate(start: int, detections: list[tuple[int, bool]], window: int, now: float) -> bool | None:
    """Whether a detection started at most `window` ms before or after this motion. None: too early to say."""
    waiting = now * 1000 < start + window
    for other, ended in detections[bisect_left(detections, (start - window,)) :]:
        if other > start + window:
            break
        if ended:
            return True
        # Its clip can only be fetched when it ends. If that takes long, a duplicate is better than no footage.
        waiting = waiting or other / 1000 > now - OVERLAP
    return None if waiting else False


async def _wait(event: asyncio.Event, seconds: float) -> bool:
    """Whether the event was set in time."""
    try:
        async with asyncio.timeout(seconds):
            return await event.wait()
    except TimeoutError:
        return False


def _commit(part: Path, final: Path) -> None:
    """Flush to disk before renaming, so a file with its final name is always complete."""
    with part.open("rb") as f:
        os.fsync(f.fileno())
    os.replace(part, final)
