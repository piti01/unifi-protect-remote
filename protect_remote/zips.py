"""ZIP files for the browser: put together on the local disk first, then sent at full speed.

A ZIP file can be large, so none may ever be left behind. Its temporary file has no name in the file system: the
operating system frees the space as soon as we close it or stop running, even after a crash. We close it when the
download is complete, when someone cancels, or when nobody has asked for it for a while.
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from . import store
from .store import StorageError

log = logging.getLogger(__name__)

READERS = 4  # recordings read at once: on a network share, most of the time is spent waiting for each file
CHUNK = 1 << 21
AHEAD = 3  # chunks each reader may be ahead, so that memory stays below READERS * AHEAD * CHUNK
MOST = 3  # ZIP files at the same time
PATIENCE = 600  # seconds without any sign of the browser until a ZIP file is given up
AGAIN = 60  # seconds after a complete download, because some phones ask twice


class Stopped(Exception):
    pass


@dataclass(eq=False)
class Zip:
    id: str
    name: str
    total: int  # bytes to do in the current state
    file: BinaryIO | None
    state: str = "building"  # building, ready, sending, sent, failed
    done: int = 0
    error: str = ""
    seen: float = field(default_factory=time.monotonic)
    stop: threading.Event = field(default_factory=threading.Event)
    busy: int = 0  # who uses the file right now
    run: int = 0  # only the last download counts
    transports: set[asyncio.BaseTransport] = field(default_factory=set)

    def release(self) -> None:
        """Free the space as soon as nobody uses the file any more."""
        if self.file and not self.busy and (self.stop.is_set() or self.state == "failed"):
            self.file.close()
            self.file = None


class Zips:
    def __init__(self, folder: Path) -> None:
        # Not /tmp, which often is in memory.
        self.folder = folder
        self.jobs: dict[str, Zip] = {}
        self._tasks: set[asyncio.Task] = set()

    async def create(
        self, key: str, clips: list[sqlite3.Row], locate: Callable[[sqlite3.Row], Path], limit: float
    ) -> Zip:
        """Start a ZIP file of at most `limit` gigabytes, or of any size if that is 0."""
        total = sum(c["size"] for c in clips)
        if limit and total > limit * 1e9:
            raise StorageError(
                f"The selection is too large for one ZIP file. The limit is {limit:g} GB "
                "and can be changed in the settings."
            )
        if len(self.jobs) >= MOST:
            if not (old := next((j for j in self.jobs.values() if j.state in ("sent", "failed")), None)):
                raise StorageError("Too many ZIP files at once. Download or cancel the others first.")
            self.drop(old)
        promised = sum(j.total - j.done for j in self.jobs.values() if j.state == "building")
        free = (await asyncio.to_thread(shutil.disk_usage, self.folder)).free
        if free - promised - total < store.MIN_FREE:
            raise StorageError(f"Not enough free space for the ZIP file in {self.folder}")
        try:
            file = await asyncio.to_thread(tempfile.TemporaryFile, dir=self.folder)
        except OSError as err:
            raise StorageError(f"Cannot write to {self.folder}: {err.strerror}") from err
        job = self.jobs[key] = Zip(key, f"recordings-{datetime.now():%Y%m%d-%H%M%S}.zip", total, file)
        task = asyncio.create_task(self._make(job, [(c["path"], c["start"], locate(c)) for c in clips]))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._expire(job)
        return job

    def drop(self, job: Zip) -> None:
        """Cancel whatever still happens with this ZIP file and delete it."""
        self.jobs.pop(job.id, None)
        job.stop.set()
        for transport in job.transports:
            transport.abort()
        job.release()

    async def close(self) -> None:
        for job in list(self.jobs.values()):
            self.drop(job)
        if self._tasks:  # a network share may hang, but then the space is freed when the process ends
            await asyncio.wait(self._tasks, timeout=5)

    def _expire(self, job: Zip) -> None:
        if job.stop.is_set():
            return
        left = job.seen + (AGAIN if job.state == "sent" else PATIENCE) - time.monotonic()
        if left <= 0:
            log.info("deleted a ZIP file that nobody needs any more")
            self.drop(job)
        else:
            asyncio.get_running_loop().call_later(min(left, AGAIN), self._expire, job)

    async def _make(self, job: Zip, clips: list[tuple[str, float, Path]]) -> None:
        job.busy += 1
        try:
            await asyncio.to_thread(_build, job, clips)
            job.total = job.file.seek(0, os.SEEK_END)
            job.state, job.done = "ready", 0
        except Stopped:
            pass
        except Exception as err:
            log.exception("cannot create a ZIP file")
            reason = getattr(err, "strerror", None) or err
            job.state, job.error = "failed", str(StorageError(f"The ZIP file could not be created: {reason}"))
        finally:
            job.busy -= 1
            job.seen = time.monotonic()
            job.release()


def _build(job: Zip, clips: list[tuple[str, float, Path]]) -> None:
    """Runs in a thread. Several recordings are read ahead, and written in order."""
    waiting, reading, missing = iter(clips), deque(), []
    pool = ThreadPoolExecutor(READERS, "zip")
    try:
        with zipfile.ZipFile(job.file, "w", zipfile.ZIP_STORED) as archive:  # video does not compress
            while True:
                while len(reading) < READERS and (clip := next(waiting, None)):
                    chunks: queue.Queue = queue.Queue(AHEAD)
                    pool.submit(_read, clip[2], chunks, job.stop)
                    reading.append((clip, chunks))
                if not reading:
                    break
                (path, start, _), chunks = reading.popleft()
                chunk = _patiently(chunks.get, job.stop)
                if isinstance(chunk, OSError):
                    missing.append(path)
                    continue
                info = zipfile.ZipInfo(path, datetime.fromtimestamp(start).timetuple()[:6])
                with archive.open(info, "w", force_zip64=True) as entry:
                    while chunk:
                        if isinstance(chunk, OSError):
                            raise chunk
                        entry.write(chunk)
                        job.done += len(chunk)
                        chunk = _patiently(chunks.get, job.stop)
            if missing:
                archive.writestr("MISSING.txt", "Not found in the storage folder:\n" + "\n".join(missing))
        job.file.flush()
    except BaseException:
        job.stop.set()  # the readers must not wait for us any more
        raise
    finally:
        pool.shutdown(wait=False)


def _read(path: Path, chunks: queue.Queue, stop: threading.Event) -> None:
    """Pass on the content, then an empty chunk, or the error."""
    try:
        try:
            with path.open("rb", buffering=0) as source:
                while chunk := source.read(CHUNK):
                    _patiently(lambda timeout, chunk=chunk: chunks.put(chunk, timeout=timeout), stop)
            last: bytes | OSError = b""
        except OSError as err:
            last = err
        _patiently(lambda timeout: chunks.put(last, timeout=timeout), stop)
    except Stopped:
        pass


def _patiently(action: Callable, stop: threading.Event):
    """Wait for a queue, but notice when everything was cancelled."""
    while not stop.is_set():
        try:
            return action(timeout=0.2)
        except (queue.Empty, queue.Full):
            continue
    raise Stopped
