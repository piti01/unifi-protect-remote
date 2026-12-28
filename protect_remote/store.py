"""The archive: MP4 files on disk plus a small SQLite index that can be rebuilt from the file names."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Collection, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import slug

MARKER = ".protect-remote"
MIN_FREE = 1 << 30  # keep 1 GiB free, so that a full disk never breaks the host
NAME = re.compile(r"(\d{8}T\d{6}[+-]\d{4})_(\d+)s_([A-Za-z-]+)_([A-Za-z0-9]+)_([A-Za-z0-9-]+)\.mp4")

SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY,
    instance TEXT NOT NULL,
    event TEXT NOT NULL,
    camera TEXT NOT NULL,
    camera_name TEXT NOT NULL,
    kinds TEXT NOT NULL,             -- comma separated, e.g. "person,vehicle"
    start REAL NOT NULL,             -- Unix seconds
    end REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending, done, failed
    path TEXT,                       -- relative to the storage folder
    size INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0,
    error TEXT,
    UNIQUE (instance, event)
);
CREATE INDEX IF NOT EXISTS clips_by_status ON clips (status, start);
CREATE INDEX IF NOT EXISTS clips_by_instance ON clips (instance, status, start);
CREATE TABLE IF NOT EXISTS cameras (instance TEXT, id TEXT, name TEXT, mode TEXT, PRIMARY KEY (instance, id));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class StorageError(Exception):
    """Our own disk or mount cannot take recordings right now."""


class Store:
    def __init__(self, db: Path) -> None:
        db.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.root: Path | None = None

    def close(self) -> None:
        self.db.close()

    # --- small persistent values ---

    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))

    def unset(self, key: str) -> None:
        self.db.execute("DELETE FROM meta WHERE key=?", (key,))

    # --- storage folder ---

    def open_storage(self, path: str) -> None:
        """Use `path` for recordings. The first time it is marked, and an existing archive is indexed."""
        self.root = Path(path) if path else None
        if not self.root or self.get("storage") == path:
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / MARKER).write_text("Marks this folder as mounted. Do not delete.\n")
        except OSError as err:
            raise StorageError(f"Cannot write to {path}: {err.strerror}") from err
        if not self.db.execute("SELECT 1 FROM clips LIMIT 1").fetchone():
            self.reindex()
        self.set("storage", path)

    def check_mounted(self) -> None:
        """Without the marker file, a network share is not mounted and we would fill the local disk."""
        if not self.root:
            raise StorageError("No storage folder configured")
        if not (self.root / MARKER).is_file():
            raise StorageError(
                f"{self.root} is not mounted (file {MARKER} is missing). "
                f"If the folder is really meant to be empty, create that file."
            )

    def check_storage(self) -> float:
        """Raise unless recordings can be written. Returns how much space is free, in percent."""
        self.check_mounted()
        usage = shutil.disk_usage(self.root)
        if usage.free < MIN_FREE:
            raise StorageError(f"Less than 1 GiB free in {self.root}")
        return 100 * usage.free / usage.total

    def clip_path(self, clip: sqlite3.Row) -> str:
        """Self-describing name, so the archive stays usable without this software."""
        begin = datetime.fromtimestamp(clip["start"]).astimezone()
        kinds = re.sub(r"[^A-Za-z,]", "", clip["kinds"]).replace(",", "-")
        name = f"{begin:%Y%m%dT%H%M%S%z}_{round(clip['end'] - clip['start'])}s_{kinds}"
        folder = f"{clip['instance']}/{slug(clip['camera_name']) or clip['camera']}/{begin:%Y-%m-%d}"
        return f"{folder}/{name}_{clip['camera']}_{clip['event']}.mp4"

    def reindex(self) -> int:
        """Rebuild the index from the files, e.g. after the server was reinstalled."""
        rows = []
        for folder, _, files in os.walk(self.root or ""):
            for file in files:
                parts = Path(folder, file).relative_to(self.root).parts
                match = NAME.fullmatch(file)
                if not match or len(parts) != 4:
                    continue
                when, seconds, kinds, camera, event = match.groups()
                start = datetime.strptime(when, "%Y%m%dT%H%M%S%z").timestamp()
                size = Path(folder, file).stat().st_size
                rows.append(
                    (parts[0], event, camera, parts[1], kinds.replace("-", ","), start, start + int(seconds),
                     "done", "/".join(parts), size)
                )  # fmt: skip
        self._insert("instance,event,camera,camera_name,kinds,start,end,status,path,size", rows)
        return len(rows)

    def _insert(self, columns: str, rows: Iterable[tuple]) -> int:
        marks = ",".join("?" * len(columns.split(",")))
        before = self.db.total_changes
        self.db.execute("BEGIN")
        self.db.executemany(f"INSERT OR IGNORE INTO clips ({columns}) VALUES ({marks})", rows)  # noqa: S608
        self.db.execute("COMMIT")
        return self.db.total_changes - before

    # --- queue ---

    def add(self, rows: Iterable[tuple]) -> int:
        """Queue clips as (instance, event, camera, camera_name, kinds, start, end, next_try)."""
        return self._insert("instance,event,camera,camera_name,kinds,start,end,next_try", rows)

    def next_pending(self, instance: str, busy: Collection[int] = ()) -> sqlite3.Row | None:
        """Newest first: after an outage, the latest footage matters most."""
        rows = self.db.execute(
            "SELECT * FROM clips WHERE instance=? AND status='pending' AND next_try<=? ORDER BY start DESC LIMIT ?",
            (instance, time.time(), len(busy) + 1),
        )
        return next((r for r in rows if r["id"] not in busy), None)

    def done(self, clip: int, path: str, size: int) -> None:
        self.db.execute("UPDATE clips SET status='done', path=?, size=?, error=NULL WHERE id=?", (path, size, clip))

    def failed(self, clip: sqlite3.Row, error: str, max_attempts: int) -> None:
        """Wait 1, 2, 4, ... minutes between attempts, then give up until someone presses retry."""
        attempts = clip["attempts"] + 1
        self.db.execute(
            "UPDATE clips SET attempts=?, next_try=?, error=?, status=? WHERE id=?",
            (attempts, time.time() + 60 * 2 ** (attempts - 1), error,
             "failed" if attempts >= max_attempts else "pending", clip["id"]),
        )  # fmt: skip

    def retry_failed(self, instance: str) -> int:
        return self.db.execute(
            "UPDATE clips SET status='pending', attempts=0, next_try=0 WHERE instance=? AND status='failed'",
            (instance,),
        ).rowcount

    def drop_pending(self, instance: str) -> None:
        """Forget what is not downloaded yet, because the selection of cameras or events changed."""
        self.db.execute("DELETE FROM clips WHERE instance=? AND status!='done'", (instance,))

    def forget(self, instance: str) -> None:
        """The console was removed. Its recordings stay, everything else goes."""
        self.drop_pending(instance)
        self.db.execute("DELETE FROM cameras WHERE instance=?", (instance,))
        self.db.execute("DELETE FROM meta WHERE substr(key, 1, ?)=?", (len(instance) + 1, f"{instance}:"))

    def newest(self, instance: str) -> float:
        row = self.db.execute(
            "SELECT max(start), end FROM clips WHERE instance=? AND status='done'", (instance,)
        ).fetchone()
        return row[1] or 0.0

    def expired(self, instance: str, days: float) -> list[sqlite3.Row]:
        """Recordings older than `days`, counted back from the newest one and not from today.

        A console that is stolen, broken or wiped stops delivering. Counting from the newest recording
        means that its backups then stay forever instead of silently expiring.
        """
        if not days:
            return []
        cutoff = min(self.newest(instance), time.time()) - days * 86400
        return self.db.execute(
            "SELECT id, path FROM clips WHERE instance=? AND end<? LIMIT 1000", (instance, cutoff)
        ).fetchall()

    async def prune(self, instance: str, days: float) -> int:
        """Delete expired recordings. Files go first, so a failure is simply repeated next time."""
        old = self.expired(instance, days)
        if old:
            await asyncio.to_thread(self._delete_files, [c["path"] for c in old if c["path"]])
            self.db.executemany("DELETE FROM clips WHERE id=?", [(c["id"],) for c in old])
        return len(old)

    def _delete_files(self, paths: list[str]) -> None:
        self.check_mounted()
        for path in paths:
            file = self.root / path
            file.unlink(missing_ok=True)
            for folder in list(file.parents)[:2]:  # day, camera
                try:
                    folder.rmdir()
                except OSError:  # not empty
                    break

    # --- queries for the web interface ---

    def set_cameras(self, instance: str, cameras: list[dict[str, str]]) -> None:
        self.db.execute("BEGIN")
        self.db.execute("DELETE FROM cameras WHERE instance=?", (instance,))
        self.db.executemany(
            "INSERT OR REPLACE INTO cameras VALUES (?,?,?,?)",
            [(instance, c["id"], c["name"], c["mode"]) for c in cameras],
        )
        self.db.execute("COMMIT")

    def cameras(self, instance: str) -> dict[str, dict[str, str]]:
        rows = self.db.execute("SELECT id, name, mode FROM cameras WHERE instance=? ORDER BY name", (instance,))
        return {r["id"]: dict(r) for r in rows}

    def archived_cameras(self) -> list[dict[str, str]]:
        """Every camera with recordings, also of consoles and cameras that no longer exist."""
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT instance, camera AS id, camera_name AS name, max(start) FROM clips WHERE status='done' "
                "GROUP BY instance, camera ORDER BY instance, camera_name"
            )
        ]

    def stats(self, instance: str) -> dict[str, dict[str, int]]:
        rows = self.db.execute(
            "SELECT status, count(*) AS n, sum(size) AS size FROM clips WHERE instance=? GROUP BY status",
            (instance,),
        )
        return {r["status"]: {"count": r["n"], "size": r["size"]} for r in rows}

    @staticmethod
    def _where(query: dict[str, Any]) -> tuple[str, list[Any]]:
        where, args = ["status='done'"], []
        for key, clause in {
            "instance": "instance=?",
            "camera": "camera=?",
            "kind": "instr(','||kinds||',', ','||?||',')",
            "since": "start>=?",
            "until": "start<?",
        }.items():
            if query.get(key):
                where.append(clause)
                args.append(query[key])
        if ids := query.get("ids"):
            where.append(f"id IN ({','.join('?' * len(ids))})")
            args += ids
        return " AND ".join(where), args

    def clips(self, query: dict[str, Any], limit: int = -1, offset: int = 0) -> list[sqlite3.Row]:
        where, args = self._where(query)
        sql = f"SELECT * FROM clips WHERE {where} ORDER BY start DESC, id DESC LIMIT ? OFFSET ?"  # noqa: S608
        return self.db.execute(sql, [*args, limit, offset]).fetchall()

    def count(self, query: dict[str, Any]) -> tuple[int, int]:
        where, args = self._where(query)
        row = self.db.execute(f"SELECT count(*), sum(size) FROM clips WHERE {where}", args).fetchone()  # noqa: S608
        return row[0], row[1] or 0

    def timeline(self, query: dict[str, Any], buckets: int) -> list[int]:
        """How many recordings start in each of `buckets` equal parts of the time from since to until."""
        width = (query["until"] - query["since"]) / buckets
        where, args = self._where(query)
        counts = [0] * buckets
        for part, count in self.db.execute(
            f"SELECT CAST((start-?)/? AS INTEGER), count(*) FROM clips WHERE {where} GROUP BY 1",  # noqa: S608
            [query["since"], width, *args],
        ):
            counts[min(part, buckets - 1)] += count
        return counts

    def span(self, query: dict[str, Any]) -> tuple[float, float]:
        """Start of the oldest and the newest matching recording, whatever the time range."""
        where, args = self._where(query | {"since": 0, "until": 0})
        row = self.db.execute(f"SELECT min(start), max(start) FROM clips WHERE {where}", args).fetchone()  # noqa: S608
        return row[0] or 0.0, row[1] or 0.0

    def file(self, clip_id: int) -> Path | None:
        row = self.db.execute("SELECT path FROM clips WHERE id=? AND status='done'", (clip_id,)).fetchone()
        return self.root / row[0] if row and self.root else None
