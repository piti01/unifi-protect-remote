import asyncio
import time

import pytest

from protect_remote.store import MARKER, StorageError, Store

DAY = 86400


def add_done(store, event, age_days, instance="home", kinds="motion", camera="cam1"):
    start = float(int(time.time() - age_days * DAY))
    store.add([(instance, event, camera, "Front Door", kinds, start, start + 10, 0)])
    clip = store.db.execute("SELECT * FROM clips WHERE event=?", (event,)).fetchone()
    path = store.clip_path(clip)
    file = store.root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"video")
    store.done(clip["id"], path, 5)
    return file


def test_events_are_queued_once_and_newest_first(archive):
    row = lambda e, start: ("home", e, "cam1", "Front", "motion", start, start + 5, 0)  # noqa: E731
    assert archive.add([row("a", 1), row("b", 2)]) == 2
    assert archive.add([row("a", 1), row("c", 3)]) == 1
    assert archive.next_pending("home")["event"] == "c"


def test_failures_back_off_then_stop(archive):
    archive.add([("home", "a", "cam1", "Front", "motion", 1, 5, 0)])
    clip = archive.next_pending("home")
    archive.failed(clip, "boom", 2)
    assert archive.next_pending("home") is None
    clip = archive.db.execute("SELECT * FROM clips").fetchone()
    assert 50 < clip["next_try"] - time.time() < 70
    archive.failed(clip, "boom", 2)
    assert archive.stats("home")["failed"]["count"] == 1
    assert archive.retry_failed("home") == 1
    assert archive.next_pending("home")


def test_prune_deletes_old_files_only(archive):
    old, new = add_done(archive, "old", 40), add_done(archive, "new", 1)
    assert asyncio.run(archive.prune("home", 30)) == 1
    assert not old.parent.exists()
    assert new.exists()
    assert asyncio.run(archive.prune("home", 0)) == 0


def test_backups_of_a_dead_console_never_expire(archive):
    files = [add_done(archive, f"e{age}", age) for age in (400, 390, 380)]
    assert asyncio.run(archive.prune("home", 30)) == 0
    assert all(f.exists() for f in files)


def test_future_timestamps_do_not_expire_everything(archive):
    keep = add_done(archive, "now", 1)
    add_done(archive, "wrong-clock", -4000)
    asyncio.run(archive.prune("home", 30))
    assert keep.exists()


def test_unmounted_share_is_noticed(archive):
    archive.check_storage()
    file = add_done(archive, "old", 40)
    add_done(archive, "new", 1)
    (archive.root / MARKER).unlink()
    with pytest.raises(StorageError, match="not mounted"):
        archive.check_storage()
    with pytest.raises(StorageError):
        asyncio.run(archive.prune("home", 30))
    assert file.exists()
    assert archive.stats("home")["done"]["count"] == 2


def test_marker_is_not_recreated_after_restart(archive, tmp_path):
    (archive.root / MARKER).unlink()
    again = Store(tmp_path / "state" / "index.db")
    again.open_storage(str(archive.root))
    with pytest.raises(StorageError):
        again.check_storage()


def test_index_is_rebuilt_from_files(archive, tmp_path):
    add_done(archive, "abc123", 2, kinds="licensePlate,vehicle")
    add_done(archive, "c1700000000-cam1", 1, kinds="continuous")
    (archive.root / "home" / "notes.txt").write_text("ignore me")
    before = [tuple(r)[1:8] for r in archive.clips({})]
    fresh = Store(tmp_path / "other" / "index.db")
    fresh.open_storage(str(archive.root))
    after = [tuple(r)[1:8] for r in fresh.clips({})]
    assert [r[:3] + r[4:] for r in after] == [r[:3] + r[4:] for r in before]
    assert fresh.file(1).exists()


def test_filters(archive):
    add_done(archive, "a", 3, kinds="person,vehicle")
    add_done(archive, "b", 1, instance="office", camera="cam9")
    assert archive.count({})[0] == 2
    assert archive.count({"kind": "vehicle"})[0] == 1
    assert archive.count({"kind": "vehi"})[0] == 0
    assert archive.count({"instance": "office"})[0] == 1
    assert archive.count({"camera": "cam9"})[0] == 1
    assert archive.count({"since": time.time() - 2 * DAY})[0] == 1
    assert archive.count({"until": time.time() - 2 * DAY})[0] == 1
