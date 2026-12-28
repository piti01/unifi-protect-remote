"""Ties configuration, archive, workers and alerts together."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path

from . import alerts, config
from .backup import Worker
from .config import Config, Instance
from .i18n import msg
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
        self.space: dict[str, tuple[int, int] | None] = {}  # console -> free and total bytes, if known
        self._checks: dict[Path | None, asyncio.Task] = {}  # by folder
        self._pruning: dict[str, asyncio.Task] = {}
        self._changed = asyncio.Event()

    async def start(self) -> None:
        self._limits()
        # A folder that is not available must not keep the consoles with other folders from starting.
        await self.store.open_storage(self.config.storage, self._own_storage(self.config), anyway=True)
        await self._restart()
        self._tasks[""] = asyncio.create_task(self._housekeeping())

    async def stop(self) -> None:
        tasks = [*self._tasks.values(), *self._pruning.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.store.close()

    async def apply(self, new: Config) -> None:
        """Save and activate a configuration. Workers of unchanged consoles keep running."""
        async with self._changing:
            await self.store.open_storage(
                new.storage, self._own_storage(new)
            )  # refuse a folder we cannot write to before saving
            config.save(self.path, new)
            removed = {i.id for i in self.config.instances} - {i.id for i in new.instances}
            self.config = new
            self._limits()
            await self._restart()
            for key in removed:
                if task := self._pruning.pop(key, None):
                    task.cancel()
                self.space.pop(key, None)
                self.store.forget(key)
            self._changed.set()  # the status shows at once what new limits mean

    def _limits(self) -> None:
        self.store.min_free = int(self.config.min_free_gb * 2**30)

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

    @staticmethod
    def _own_storage(cfg: Config) -> dict[str, str]:
        return {i.id: i.storage for i in cfg.instances}

    async def _check_storage(self, root: Path | None) -> tuple[str, tuple[int, int] | None]:
        """The problem, if any, and the free and total space. Does not get stuck on a network share that hangs."""
        if root not in self._checks:
            self._checks[root] = asyncio.create_task(asyncio.to_thread(self.store.check_storage, root))
        done, _ = await asyncio.wait({self._checks[root]}, timeout=20)
        if not done:
            return msg("{path} does not respond", path=root), None
        check = self._checks.pop(root)
        err = check.exception()
        return (str(err), getattr(err, "space", None)) if err else ("", check.result())

    async def _housekeeping(self) -> None:
        cleaned = 0.0
        while True:
            self._changed.clear()
            instances = list(self.config.instances)
            folders = {i.id: self.store.root_of(i.id) for i in instances}
            roots = list(set(folders.values()))  # consoles may share one
            found = dict(zip(roots, await asyncio.gather(*map(self._check_storage, roots)), strict=True))
            clean = time.time() - cleaned > 3600
            # Side by side, so that no console waits for another one.
            await asyncio.gather(*(self._look_after(i, *found[folders[i.id]], clean) for i in instances))
            if clean:
                cleaned = time.time()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), 30)

    async def _look_after(self, inst: Instance, storage: str, space: tuple[int, int] | None, clean: bool) -> None:
        """Alerts and clean-up of one console."""
        key = inst.id
        if inst not in self.config.instances:  # removed or changed while the folders were checked
            return
        self.space[key] = space
        if not (worker := self.workers.get(key)):
            return
        try:
            free = 100 * space[0] / space[1] if space else 0
            self.problems[key] = alerts.problems(worker, self.store, self.started, storage, free)
            await alerts.notify(worker, self.store, self.config, self.problems[key])
        except Exception:
            log.exception("[%s] housekeeping failed", key)
        # In the background: deleting on a slow share must not delay the alerts.
        running = key in self._pruning and not self._pruning[key].done()
        if clean and not running and space and key in self.workers:
            # There is a problem although the space is known: the storage is full.
            self._pruning[key] = asyncio.create_task(self._prune(inst, bool(storage)))

    async def _prune(self, inst: Instance, full: bool) -> None:
        try:
            await self.store.prune(inst.id, inst.retention_days, inst.max_gb, full)
        except (StorageError, OSError) as err:
            log.error("[%s] clean-up: %s", inst.id, err)
        except Exception:
            log.exception("[%s] clean-up failed", inst.id)
