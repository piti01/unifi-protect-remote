"""ZIP files for the browser, put together while it downloads them. Nothing is written to a disk."""

from __future__ import annotations

import asyncio
import os
import zipfile
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

READERS = 4  # recordings read at once: on a network share, most of the time is spent waiting for each file
CHUNK = 1 << 21
AHEAD = 2  # chunks that wait for each reader, so memory stays below READERS * (AHEAD + 1) * CHUNK for each download
MOST = 3  # downloads at the same time
KEEP = 20  # selections that are remembered


@dataclass(eq=False)
class Zip:
    """A selection of recordings, and how far its download is."""

    ids: list[int]
    name: str
    total: int  # bytes
    done: int = 0
    state: str = "waiting"  # waiting, running, done, failed
    run: int = 0  # some phones ask twice, only the last request counts
    running: int = 0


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


def _read_at(path: Path, position: int) -> bytes:
    """Opens the file for each piece, so that none stays open after a cancelled download. Refuses symbolic links."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return os.pread(fd, CHUNK, position)
    finally:
        os.close(fd)


async def _read(pool: ThreadPoolExecutor, path: Path, chunks: asyncio.Queue) -> None:
    """Pass on the content, then an empty chunk, or the error."""
    position, chunk = 0, b"start"
    while chunk:
        try:
            chunk = await asyncio.get_running_loop().run_in_executor(pool, _read_at, path, position)
        except OSError as err:
            await chunks.put(err)
            return
        position += len(chunk)
        await chunks.put(chunk)


async def write(clips: Iterable[tuple[str, float, Path]], send: Callable[[bytes, int], Awaitable[None]]) -> None:
    """Read several recordings (name, start, file) ahead and send them in order, with the size of their content."""
    waiting, reading, tasks, missing = iter(clips), deque(), set(), []
    buffer, pool = _Buffer(), ThreadPoolExecutor(READERS, "zip")  # its own threads, because a share may hang
    try:
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:  # video does not compress
            while True:
                while len(reading) < READERS and (clip := next(waiting, None)):
                    chunks: asyncio.Queue = asyncio.Queue(AHEAD)
                    task = asyncio.create_task(_read(pool, clip[2], chunks))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                    reading.append((clip, chunks))
                if not reading:
                    break
                (name, start, _), chunks = reading.popleft()
                chunk = await chunks.get()
                if isinstance(chunk, OSError):
                    missing.append(name)
                    continue
                info = zipfile.ZipInfo(name, datetime.fromtimestamp(start).timetuple()[:6])
                with archive.open(info, "w", force_zip64=True) as entry:
                    while chunk:
                        entry.write(chunk)
                        await send(buffer.take(), len(chunk))
                        chunk = await chunks.get()
                        if isinstance(chunk, OSError):
                            raise chunk
            if missing:
                archive.writestr("MISSING.txt", "Not found in the storage folder:\n" + "\n".join(missing))
        await send(buffer.take(), 0)
    finally:
        for task in tasks:
            task.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
