"""No ZIP file may ever stay behind, whatever happens to the download."""

import asyncio
import io
import os
import time
import zipfile

import pytest
from conftest import until

from protect_remote import store, zips
from protect_remote.store import StorageError
from protect_remote.zips import Zips


@pytest.fixture
def make(tmp_path):
    """run(test, files) awaits test(zips, create) and checks that all temporary files are closed in the end."""
    folder = tmp_path / "config"
    folder.mkdir()

    def run(test, files):
        rows = []
        for i, content in enumerate(files):
            (tmp_path / f"{i}.mp4").write_bytes(content)
            rows.append({"path": f"home/{i}.mp4", "start": 1.7e9, "size": len(content)})

        async def main():
            made, seen = Zips(folder), []

            async def create(limit=0):
                job = await made.create(str(len(seen)), rows, lambda c: tmp_path / c["path"][5:], limit)
                seen.append(job)
                assert list(folder.iterdir()) == []  # the file has no name, so a crash cannot leave it behind
                return job

            async with asyncio.timeout(20):
                await test(made, create)
                await made.close()
            assert [j.file for j in seen] == [None] * len(seen)

        asyncio.run(main())

    return run


def test_many_and_large_recordings_stay_in_order(make, monkeypatch):
    monkeypatch.setattr(zips, "CHUNK", 1000)
    files = [os.urandom(n) for n in (0, 1, 999, 1000, 1001, 50_000, 7, 12_000) * 5]

    async def test(made, create):
        job = await create()
        await until(lambda: job.state == "ready")
        with zipfile.ZipFile(io.BytesIO(os.pread(job.file.fileno(), job.total, 0))) as archive:
            assert archive.testzip() is None
            assert [archive.read(f"home/{i}.mp4") for i in range(len(files))] == files

    make(test, files)


def test_cancel_while_the_storage_is_slow(make, monkeypatch):
    read = zips._read

    def slow(path, chunks, stop):
        time.sleep(0.3)
        read(path, chunks, stop)

    monkeypatch.setattr(zips, "_read", slow)

    async def test(made, create):
        job = await create()
        await until(lambda: job.done)
        made.drop(job)
        assert made.jobs == {}
        await until(lambda: job.file is None, 2)

    make(test, [b"video"] * 200)


def test_a_failure_frees_the_space(make, monkeypatch):
    def broken(path, chunks, stop):
        chunks.put(b"half a video")
        chunks.put(OSError(5, "Input/output error"))

    monkeypatch.setattr(zips, "_read", broken)

    async def test(made, create):
        job = await create()
        await until(lambda: job.state == "failed")
        assert job.error == "The ZIP file could not be created: Input/output error"
        assert job.file is None

    make(test, [b"video"])


def test_forgotten_files_are_deleted(make, monkeypatch):
    monkeypatch.setattr(zips, "PATIENCE", 0.2)

    async def test(made, create):
        job = await create()
        await until(lambda: job.file is None, 3)
        assert made.jobs == {}

    make(test, [b"video"])


def test_not_too_many_and_not_without_space(make, monkeypatch):
    async def test(made, create):
        jobs = [await create() for _ in range(zips.MOST)]
        await until(lambda: all(j.state == "ready" for j in jobs))
        with pytest.raises(StorageError, match="Too many"):
            await create()
        jobs[1].state = "sent"
        await create()
        assert jobs[1].file is None
        made.drop(jobs[0])
        monkeypatch.setattr(store, "MIN_FREE", 1 << 60)
        with pytest.raises(StorageError, match="Not enough free space"):
            await create()

    make(test, [b"video"])
