"""The archive: MP4 files on disk plus a small SQLite index that can be rebuilt from the file names."""

from __future__ import annotations

import asyncio
import json
import logging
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
from .i18n import msg

log = logging.getLogger(__name__)

MARKER = ".protect-remote"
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
    status TEXT NOT NULL DEFAULT 'pending',   -- pending, done, failed, deleted
    path TEXT,                       -- relative to root
    size INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0,
    error TEXT,
    root TEXT,                       -- storage folder that holds the file, which may no longer be the current one
    length REAL,                     -- seconds of video, only if footage is missing
    UNIQUE (instance, event)
);
CREATE INDEX IF NOT EXISTS clips_by_status ON clips (status, start);
DROP INDEX IF EXISTS clips_by_instance;  -- until 2026-12g
CREATE INDEX IF NOT EXISTS clips_of_instance ON clips (instance, status, start, size);
CREATE TABLE IF NOT EXISTS cameras (instance TEXT, id TEXT, name TEXT, mode TEXT, PRIMARY KEY (instance, id));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


DELETED = "UPDATE clips SET status='deleted', root=NULL, path=NULL, size=0 WHERE id=?"


class StorageError(Exception):
    """Our own disk or mount cannot take recordings right now."""

    space: tuple[int, int] | None = None  # free and total bytes, if it only is full


def _failed(text: str, err: OSError, path: str = "") -> StorageError:
    return StorageError(msg(text, reason=err.strerror or str(err), path=path))


def _not_mounted(root: Path) -> StorageError:
    return StorageError(
        msg(
            "{path} is not mounted (file {file} is missing). "
            "If the folder is really meant to be empty, create that file.",
            path=root, file=MARKER,
        )
    )  # fmt: skip


def is_recording(path: Path) -> bool:
    """Not a symbolic link: whoever can write to the storage must not make us hand out other files of this server."""
    return path.is_file() and not path.is_symlink()


def _open_folder(root: Path, known: bool) -> list[tuple]:
    """Mark a folder as mounted and list the recordings in it, as rows for the index. Blocking.

    A folder that was used before must still have its mark, or a share that is not mounted would get a new one.
    """
    if known and not (root / MARKER).is_file():
        raise _not_mounted(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("Marks this folder as mounted. Do not delete.\n")
    rows = []
    for folder, _, files in os.walk(root):
        for file in files:
            parts = Path(folder, file).relative_to(root).parts
            match = NAME.fullmatch(file)
            if not match or len(parts) != 4 or not is_recording(Path(folder, file)):
                continue
            when, seconds, kinds, camera, event = match.groups()
            start = datetime.strptime(when, "%Y%m%dT%H%M%S%z").timestamp()
            size = Path(folder, file).stat().st_size
            rows.append(
                (parts[0], event, camera, parts[1], kinds.replace("-", ","), start, start + int(seconds),
                 "done", "/".join(parts), size, str(root))
            )  # fmt: skip
    return rows


class Store:
    def __init__(self, db: Path) -> None:
        db.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        columns = [c["name"] for c in self.db.execute("PRAGMA table_info(clips)")]
        if "length" not in columns:  # until 2026-12i
            self.db.execute("ALTER TABLE clips ADD COLUMN length REAL")
        if "root" not in columns:  # until 2026-12d
            self.db.execute("ALTER TABLE clips ADD COLUMN root TEXT")
            self.db.execute("UPDATE clips SET root=? WHERE status='done'", (self.get("storage") or None,))
        self.min_free = 1 << 30
        self.root: Path | None = None
        self.roots: dict[str, Path] = {}  # of consoles with a folder of their own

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

    # --- storage folders: one for everything, and others for consoles that have their own ---

    def root_of(self, instance: str) -> Path | None:
        """Where new recordings of this console go."""
        return self.roots.get(instance, self.root)

    async def open_storage(self, default: str, own: dict[str, str] | None = None, anyway: bool = False) -> None:
        """Use these folders. The first time one is marked, and recordings that are already in it are indexed.

        If a folder cannot be used, nothing changes, or with `anyway` the others are used and this one stays unmarked.
        """
        roots = {instance: Path(path) for instance, path in (own or {}).items() if path}
        root = Path(default) if default else None
        wanted = {str(path) for path in [*roots.values(), root] if path}
        opened = {str(Path(p)) for p in json.loads(self.get("storages", "[]")) or [self.get("storage")] if p}
        known = opened | set(json.loads(self.get("known_storages", "[]")))
        found = {}
        for path in sorted(wanted - opened):
            try:
                found[path] = await asyncio.to_thread(_open_folder, Path(path), path in known)
            except (OSError, StorageError) as err:
                error = (
                    err if isinstance(err, StorageError) else _failed("Cannot write to {path}: {reason}", err, path)
                )
                if not anyway:
                    raise error from err
                log.error("%s", error)
                wanted.remove(path)
        self.root, self.roots = root, roots
        for path, rows in found.items():
            self._adopt(Path(path), rows)
        self.set("storages", json.dumps(sorted(wanted)))
        self.set("known_storages", json.dumps(sorted(known | wanted)))

    def _adopt(self, root: Path, rows: list[tuple]) -> None:
        """Index the recordings found in a folder, e.g. after the server was reinstalled or the folder moved."""
        self._insert("instance,event,camera,camera_name,kinds,start,end,status,path,size,root", rows)
        # Known ones are now here, but a folder of another console may just hold an old copy.
        moved = [(r[8], r[9], r[10], r[0], r[1]) for r in rows if self.root_of(r[0]) == root]
        self.db.execute("BEGIN")
        self.db.executemany(
            "UPDATE clips SET status='done', path=?, size=?, root=?, error=NULL WHERE instance=? AND event=?", moved
        )
        self.db.execute("COMMIT")

    def check_mounted(self, root: Path | None) -> None:
        """Without the marker file, a network share is not mounted and we would fill the local disk."""
        if not root:
            raise StorageError("No storage folder configured")
        if not (root / MARKER).is_file():
            raise _not_mounted(root)

    def check_storage(self, root: Path | None) -> tuple[int, int]:
        """Raise unless recordings can be written. Returns the free and the total space in bytes."""
        self.check_mounted(root)
        usage = shutil.disk_usage(root)
        if usage.free < self.min_free:
            error = StorageError(msg("Less than {n} GB free in {path}", n=f"{self.min_free / 2**30:g}", path=root))
            error.space = usage.free, usage.total
            raise error
        return usage.free, usage.total

    def clip_path(self, clip: sqlite3.Row) -> str:
        """Self-describing name, so the archive stays usable without this software."""
        begin = datetime.fromtimestamp(clip["start"]).astimezone()
        kinds = re.sub(r"[^A-Za-z,]", "", clip["kinds"]).replace(",", "-")
        name = f"{begin:%Y%m%dT%H%M%S%z}_{round(clip['end'] - clip['start'])}s_{kinds}"
        folder = f"{clip['instance']}/{slug(clip['camera_name']) or clip['camera']}/{begin:%Y-%m-%d}"
        return f"{folder}/{name}_{clip['camera']}_{clip['event']}.mp4"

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

    def done(self, clip: int, root: Path, path: str, size: int, length: float | None = None) -> None:
        self.db.execute(
            "UPDATE clips SET status='done', root=?, path=?, size=?, length=?, error=NULL WHERE id=?",
            (str(root), path, size, length, clip),
        )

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
        self.db.execute("DELETE FROM clips WHERE instance=? AND status IN ('pending', 'failed')", (instance,))

    def forget(self, instance: str) -> None:
        """The console was removed. Its recordings stay, everything else goes."""
        self.db.execute("DELETE FROM clips WHERE instance=? AND status!='done'", (instance,))
        self.db.execute("DELETE FROM cameras WHERE instance=?", (instance,))
        self.db.execute("DELETE FROM meta WHERE substr(key, 1, ?)=?", (len(instance) + 1, f"{instance}:"))

    def oldest_pending(self, instance: str) -> float | None:
        return self.db.execute(
            "SELECT min(start) FROM clips WHERE instance=? AND status IN ('pending', 'failed')", (instance,)
        ).fetchone()[0]

    def failing(self, instance: str) -> tuple[int, str]:
        """How many recordings were given up during the last day, and the names of their cameras."""
        rows = self.db.execute(
            "SELECT camera_name, count(*) FROM clips WHERE instance=? AND status='failed' AND next_try>? "
            "GROUP BY 1 ORDER BY 1",
            (instance, time.time() - 86400),
        ).fetchall()
        return sum(r[1] for r in rows), ", ".join(r[0] for r in rows)

    def newest(self, instance: str, deleted: bool = False) -> float:
        """End of the newest recording, on request also of those that someone deleted here."""
        row = self.db.execute(
            "SELECT max(start), end FROM clips WHERE instance=? AND status IN ('done', ?)",
            (instance, "deleted" if deleted else "done"),
        ).fetchone()
        return row[1] or 0.0

    def expired(self, instance: str, days: float, full: bool = False) -> list[sqlite3.Row]:
        """Recordings older than `days`, counted back from the newest one and not from today.

        A console that is stolen, broken or wiped stops delivering. Counting from the newest recording
        means that its backups then stay forever instead of silently expiring.

        If our disk is full, nothing new can be saved. Then recordings that wait for space count as well, or nothing
        would ever expire again.
        """
        if not days:
            return []
        newest = self.newest(instance)
        if full:
            waiting = "SELECT max(start) FROM clips WHERE instance=? AND status='pending'"
            newest = max(newest, self.db.execute(waiting, (instance,)).fetchone()[0] or 0)
        cutoff = min(newest, time.time()) - days * 86400
        return self.db.execute(
            "SELECT id, root, path FROM clips WHERE instance=? AND end<?", (instance, cutoff)
        ).fetchall()

    def oversize(self, instance: str, max_gb: float) -> list[sqlite3.Row]:
        """The oldest recordings beyond the space this console may use."""
        if not max_gb:
            return []
        total = "sum(size) OVER (ORDER BY start DESC, id DESC) AS total"
        rows = f"SELECT id, root, path, {total} FROM clips WHERE instance=? AND status='done'"  # noqa: S608
        return self.db.execute(
            f"SELECT id, root, path FROM ({rows}) WHERE total>?",  # noqa: S608
            (instance, max_gb * 1e9),
        ).fetchall()

    async def prune(self, instance: str, days: float, max_gb: float = 0, full: bool = False) -> int:
        """Delete expired recordings, and the oldest ones if there are too many."""
        count, error = await self._remove(self.expired(instance, days, full), "DELETE FROM clips WHERE id=?")
        # These may be recent enough to be found on the console again, so the index remembers them as deleted.
        more, failure = await self._remove(self.oversize(instance, max_gb), DELETED)
        count, error = count + more, error or failure
        if count:
            log.info("[%s] removed %d expired clips", instance, count)
        if error:
            raise error
        return count

    async def delete(self, clips: list[sqlite3.Row], consoles: Collection[str]) -> int:
        """Delete recordings because someone asked for it.

        They stay in the index as deleted, or the next check would fetch them from the console again. Only for
        consoles that are not in `consoles` any more, nothing remains.
        """
        count, error = await self._remove(clips, DELETED)
        self.db.execute(
            "DELETE FROM clips WHERE status='deleted' AND instance NOT IN (SELECT value FROM json_each(?))",
            (json.dumps(list(consoles)),),
        )
        log.info("deleted %d clips on request", count)
        if isinstance(error, OSError):
            raise _failed("Cannot delete recordings: {reason}", error) from error
        if error:
            raise error
        return count

    async def _remove(self, clips: list[sqlite3.Row], sql: str) -> tuple[int, Exception | None]:
        """Delete files, then run `sql` for each clip. In this order, a failure is simply repeated next time."""
        by_root: dict[str | None, list[sqlite3.Row]] = {}
        for clip in clips:
            by_root.setdefault(clip["root"], []).append(clip)
        count, error = 0, None
        for root, old in by_root.items():
            for part in (old[i : i + 1000] for i in range(0, len(old), 1000)):
                try:
                    if files := [c["path"] for c in part if c["path"]]:
                        await asyncio.to_thread(self._delete_files, Path(root) if root else None, files)
                except (StorageError, OSError) as err:  # a former folder that is gone must not stop the others
                    error = err
                    break
                self.db.execute("BEGIN")
                self.db.executemany(sql, [(c["id"],) for c in part])
                self.db.execute("COMMIT")
                count += len(part)
        return count, error

    def _delete_files(self, root: Path | None, paths: list[str]) -> None:
        self.check_mounted(root)
        for path in paths:
            file = root / path
            file.unlink(missing_ok=True)
            for folder in list(file.parents)[:3]:  # day, camera, console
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
            "SELECT status, count(*) AS n, sum(size) AS size FROM clips WHERE instance=? AND status!='deleted' "
            "GROUP BY status",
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
        if "ids" in query:  # as JSON, because the number of parameters is limited
            where.append("id IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(query["ids"]))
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

    def usage(self, instance: str) -> dict[str, list[dict[str, Any]]]:
        """Bytes per camera and per kind of event. Clips with several kinds count as "several", so sums are right."""
        rows = self.db.execute(
            "SELECT camera, camera_name, kinds, sum(size) AS size, max(start) FROM clips "
            "WHERE instance=? AND status='done' GROUP BY camera, kinds ORDER BY 5",
            (instance,),
        ).fetchall()
        cameras: dict[str, dict[str, Any]] = {}
        kinds: dict[str, int] = {}
        for row in rows:  # the newest name of a camera comes last
            size = cameras.get(row["camera"], {"size": 0})["size"] + row["size"]
            cameras[row["camera"]] = {"id": row["camera"], "name": row["camera_name"], "size": size}
            kind = "several" if "," in row["kinds"] else row["kinds"]
            kinds[kind] = kinds.get(kind, 0) + row["size"]
        return {"camera": list(cameras.values()), "kind": [{"id": k, "size": n} for k, n in kinds.items()]}

    def locate(self, clip: sqlite3.Row) -> Path:
        return Path(clip["root"] or "/", clip["path"])

    def file(self, clip_id: int) -> Path | None:
        row = self.db.execute("SELECT root, path FROM clips WHERE id=? AND status='done'", (clip_id,)).fetchone()
        return self.locate(row) if row else None
