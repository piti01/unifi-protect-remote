import asyncio
import time

import pytest
from fake_protect import FakeProtect, make_cert

from protect_remote import backup, protect, store
from protect_remote.config import Instance
from protect_remote.store import Store


@pytest.fixture(scope="session")
def cert(tmp_path_factory):
    return make_cert(tmp_path_factory.mktemp("cert"))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(backup, "SETTLE", 0)
    monkeypatch.setattr(store, "MIN_FREE", 0)
    monkeypatch.setattr(protect, "PAGE_PAUSE", 0)


@pytest.fixture
def archive(tmp_path):
    s = Store(tmp_path / "state" / "index.db")
    asyncio.run(s.open_storage(str(tmp_path / "videos")))
    yield s
    s.close()


@pytest.fixture
def console(cert):
    """run(test) starts a fake console and awaits test(fake, instance)."""

    def run(test, **settings):
        async def main():
            fake = FakeProtect()
            await fake.start(cert[0], cert[1])
            values = {
                "id": "home", "name": "Home", "host": "127.0.0.1", "port": fake.port, "username": "backup",
                "password": "secret", "fingerprint": cert[2], "pause_seconds": 0, **settings,
            }  # fmt: skip
            try:
                async with asyncio.timeout(20):
                    await test(fake, Instance(**values))
            finally:
                await fake.stop()

        asyncio.run(main())

    return run


async def until(condition, seconds=8):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "condition not met in time"
        await asyncio.sleep(0.02)
