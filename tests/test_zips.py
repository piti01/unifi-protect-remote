"""Several recordings are read at once, but the ZIP file is always complete and in order."""

import asyncio
import io
import threading
import time
import zipfile

import pytest

from protect_remote import zips


def clips(tmp_path, contents):
    for i, content in enumerate(contents):
        (tmp_path / f"{i}.mp4").write_bytes(content)
    return [(f"home/{i}.mp4", 1.7e9, tmp_path / f"{i}.mp4") for i in range(len(contents))]


def test_many_and_large_recordings_stay_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(zips, "CHUNK", 1000)
    contents = [bytes([i]) * (i * 700) for i in range(30)]  # the first one is empty
    out, sizes = io.BytesIO(), []

    async def send(data, content):
        out.write(data)
        sizes.append(content)

    asyncio.run(zips.write(clips(tmp_path, contents), send))
    assert sum(sizes) == sum(map(len, contents))
    with zipfile.ZipFile(out) as archive:
        assert archive.testzip() is None
        assert [archive.read(name) for name in archive.namelist()] == contents


def test_recordings_are_read_in_parallel_but_not_without_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(zips, "CHUNK", 1000)
    read, lock, now, most, total = zips._read_at, threading.Lock(), 0, 0, 0

    def slow(path, position):
        nonlocal now, most, total
        with lock:
            now, total = now + 1, total + 1
            most = max(most, now)
        time.sleep(0.01)
        with lock:
            now -= 1
        return read(path, position)

    monkeypatch.setattr(zips, "_read_at", slow)

    async def main():
        stuck = asyncio.Event()  # a browser that does not take any data

        async def send(data, content):
            await stuck.wait()

        task = asyncio.create_task(zips.write(clips(tmp_path, [bytes(50_000)] * 10), send))
        await asyncio.sleep(0.4)
        assert most == zips.READERS
        assert total <= zips.READERS * (zips.AHEAD + 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        before = total
        await asyncio.sleep(0.05)
        assert total == before  # nobody reads on for a cancelled download

    asyncio.run(main())
