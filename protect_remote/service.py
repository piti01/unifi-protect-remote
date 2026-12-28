"""Ties configuration, archive, workers and alerts together."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path

from . import alerts, config
from .backup import Worker
from .config import Config
from .store import StorageError, Store

log = logging.getLogger(__name__)


class Service:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.config = config.load(path)
        # The index is on local disk next to the configuration: SQLite and network shares don't mix.
        self.store = Store(path.parent / "protect-remote.db")
        self.started = time.time()
        self.workers: dict[str, Worker] = {}
        self.problems: dict[str, dict[str, str]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._changing = asyncio.Lock()
        self._storage_check: asyncio.Task | None = None
        self._changed = asyncio.Event()

    async def start(self) -> None:
        try:
            self.store.open_storage(self.config.storage)
        except StorageError as err:
            log.error("%s", err)  # the workers report it, too
        await self._restart()
        self._tasks[""] = asyncio.create_task(self._housekeeping())

    async def stop(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self.store.close()

    async def apply(self, new: Config) -> None:
        """Save and activate a configuration. Workers of unchanged consoles keep running."""
        async with self._changing:
            self.store.open_storage(new.storage)  # refuse a folder we cannot write to before saving
            config.save(self.path, new)
            removed = {i.id for i in self.config.instances} - {i.id for i in new.instances}
            self.config = new
            await self._restart()
            for key in removed:
                self.store.forget(key)
            self._changed.set()  # the status shows at once what new limits mean

    async def _restart(self) -> None:
        wanted = {i.id: i for i in self.config.instances if i.enabled}
        for key, worker in list(self.workers.items()):
            if wanted.get(key) != worker.inst:
                task = self._tasks.pop(key)
                task.cancel()
                # Cleaning up can hang together with a network share, and must not block the settings.
                await asyncio.wait({task}, timeout=5)
                del self.workers[key]
                self.problems.pop(key, None)
        for key, inst in wanted.items():
            if key not in self.workers:
                self.workers[key] = Worker(inst, self.store)
                self._tasks[key] = asyncio.create_task(self.workers[key].run())

    async def _check_storage(self) -> tuple[str, float]:
        """The problem, if any, and the free space in percent. Does not get stuck on a network share that hangs."""
        if not self._storage_check:
            self._storage_check = asyncio.create_task(asyncio.to_thread(self.store.check_storage))
        done, _ = await asyncio.wait({self._storage_check}, timeout=20)
        if not done:
            return f"{self.store.root} does not respond", 0
        check, self._storage_check = self._storage_check, None
        if err := check.exception():
            return str(err), 0
        return "", check.result()

    async def _housekeeping(self) -> None:
        cleaned = 0.0
        while True:
            self._changed.clear()
            storage, free = await self._check_storage()
            for key, worker in list(self.workers.items()):
                try:
                    self.problems[key] = alerts.problems(worker, self.store, self.started, storage, free)
                    await alerts.notify(worker, self.store, self.config, self.problems[key])
                    if time.time() - cleaned > 3600 and (not storage or "free" in storage):
                        while removed := await self.store.prune(key, worker.inst.retention_days):
                            log.info("[%s] removed %d expired clips", key, removed)
                except (StorageError, OSError) as err:
                    log.error("[%s] clean-up: %s", key, err)
                except Exception:
                    log.exception("[%s] housekeeping failed", key)
            if time.time() - cleaned > 3600:
                cleaned = time.time()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), 30)
