import asyncio
import time

import pytest

from protect_remote.store import MARKER, StorageError, Store

DAY = 86400


def add_done(store, event, age_days, instance="home", kinds="motion", camera="cam1", size=5):
    start = float(int(time.time() - age_days * DAY))
    store.add([(instance, event, camera, "Front Door", kinds, start, start + 10, 0)])
    clip = store.db.execute("SELECT * FROM clips WHERE event=?", (event,)).fetchone()
    path, root = store.clip_path(clip), store.root_of(instance)
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"video")
    store.done(clip["id"], root, path, size)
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
    archive.check_storage(archive.root)
    file = add_done(archive, "old", 40)
    add_done(archive, "new", 1)
    (archive.root / MARKER).unlink()
    with pytest.raises(StorageError, match="not mounted"):
        archive.check_storage(archive.root)
    with pytest.raises(StorageError):
        asyncio.run(archive.prune("home", 30))
    assert file.exists()
    assert archive.stats("home")["done"]["count"] == 2


def test_marker_is_not_recreated_after_restart(archive, tmp_path):
    (archive.root / MARKER).unlink()
    again = Store(tmp_path / "state" / "index.db")
    asyncio.run(again.open_storage(str(archive.root)))
    with pytest.raises(StorageError):
        again.check_storage(again.root)


def test_index_is_rebuilt_from_files(archive, tmp_path):
    add_done(archive, "abc123", 2, kinds="licensePlate,vehicle")
    add_done(archive, "c1700000000-cam1", 1, kinds="continuous")
    (archive.root / "home" / "notes.txt").write_text("ignore me")
    before = [tuple(r)[1:8] for r in archive.clips({})]
    fresh = Store(tmp_path / "other" / "index.db")
    asyncio.run(fresh.open_storage(str(archive.root)))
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


def test_a_console_can_have_its_own_folder(archive, tmp_path):
    shared, own = str(archive.root), str(tmp_path / "office")
    before = add_done(archive, "old", 40, "office")
    asyncio.run(archive.open_storage(shared, {"office": own, "home": ""}))
    after = add_done(archive, "new", 1, "office")
    home = add_done(archive, "h", 1)
    assert after.is_relative_to(own)
    assert home.is_relative_to(shared)
    assert {archive.file(c["id"]) for c in archive.clips({"instance": "office"})} == {before, after}
    # The former folder is gone. That must neither touch its index nor stop the clean-up of the new one.
    late = add_done(archive, "late", 35, "office")
    (tmp_path / "videos" / MARKER).unlink()
    with pytest.raises(StorageError, match="not mounted"):
        asyncio.run(archive.prune("office", 30))
    assert (before.exists(), late.exists(), after.exists()) == (True, False, True)
    archive.check_storage(archive.root_of("office"))


def test_a_folder_that_moved_is_found_again(archive, tmp_path):
    add_done(archive, "a", 1)
    office = add_done(archive, "b", 1, "office")
    asyncio.run(archive.open_storage(str(archive.root), {"office": str(tmp_path / "own")}))
    archive.root.rename(tmp_path / "moved")
    asyncio.run(archive.open_storage(str(tmp_path / "moved"), {"office": str(tmp_path / "own")}))
    found = {c["instance"]: archive.locate(c) for c in archive.clips({})}
    assert found["home"].is_relative_to(tmp_path / "moved")
    assert found["home"].exists()
    assert found["office"] == office  # an old copy elsewhere does not take over


def test_a_bad_folder_changes_nothing_or_only_itself(archive, tmp_path):
    before = archive.root
    bad = {"home": "/dev/null/x", "office": str(tmp_path / "own")}
    with pytest.raises(StorageError, match="Cannot write to /dev/null/x"):
        asyncio.run(archive.open_storage(str(before), bad))
    assert archive.root_of("home") == before
    asyncio.run(archive.open_storage(str(before), bad, anyway=True))
    archive.check_storage(archive.root_of("office"))
    with pytest.raises((StorageError, OSError)):
        archive.check_storage(archive.root_of("home"))


def test_index_of_an_older_version_is_upgraded(archive, tmp_path):
    file = add_done(archive, "a", 1)
    archive.db.execute("ALTER TABLE clips DROP COLUMN root")
    archive.db.execute("ALTER TABLE clips DROP COLUMN length")
    archive.unset("storages")
    archive.set("storage", archive.root)
    (archive.root / MARKER).unlink()
    again = Store(tmp_path / "state" / "index.db")
    asyncio.run(again.open_storage(str(archive.root)))
    assert again.file(1) == file
    with pytest.raises(StorageError):  # the folder was in use before, so the marker is not made again
        again.check_storage(again.root)


def test_usage_adds_up(archive):
    add_done(archive, "a", 3, kinds="person,vehicle", size=1)
    add_done(archive, "b", 2, kinds="person", size=10)
    add_done(archive, "c", 1, kinds="person", camera="cam2", size=100)
    add_done(archive, "d", 1, "office", size=1000)
    usage = archive.usage("home")
    assert {c["id"]: c["size"] for c in usage["camera"]} == {"cam1": 11, "cam2": 100}
    assert {k["id"]: k["size"] for k in usage["kind"]} == {"several": 1, "person": 110}


def test_deleting_a_camera(archive):
    gone, kept = add_done(archive, "a", 1), add_done(archive, "b", 2, camera="cam2")
    archive.add([("home", "c", "cam1", "Front Door", "motion", 5, 9, 0)])
    newest = archive.newest("home")
    clips = archive.clips({"instance": "home", "camera": "cam1"})
    assert asyncio.run(archive.delete(clips, ["home"])) == 1
    assert (gone.exists(), kept.exists()) == (False, True)
    assert [c["id"] for c in archive.usage("home")["camera"]] == ["cam2"]
    assert archive.newest("home") < newest
    assert archive.newest("home", deleted=True) == newest  # deleting is no reason for an alert
    archive.drop_pending("home")
    assert archive.add([("home", "a", "cam1", "Front Door", "motion", 5, 9, 0)]) == 0  # not fetched again
    assert asyncio.run(archive.prune("home", 0.5)) == 0
    assert archive.count({"ids": []}) == (0, 0)


def test_nothing_is_forgotten_if_deleting_fails(archive, tmp_path):
    file = add_done(archive, "a", 1)
    (tmp_path / "videos" / MARKER).unlink()
    with pytest.raises(StorageError, match="not mounted"):
        asyncio.run(archive.delete(archive.clips({}), ["home"]))
    assert file.exists()
    assert archive.count({})[0] == 1


def test_a_full_disk_does_not_stop_the_clean_up_forever(archive):
    old = add_done(archive, "old", 45)
    keep = add_done(archive, "last", 20)
    archive.add([("home", "waiting", "cam1", "Front Door", "motion", time.time() - 60, time.time(), 0)])
    assert asyncio.run(archive.prune("home", 30)) == 0  # normally, only what is saved counts
    assert asyncio.run(archive.prune("home", 30, full=True)) == 1
    assert (old.exists(), keep.exists()) == (False, True)


def test_the_oldest_go_when_a_console_needs_too_much_space(archive):
    files = [add_done(archive, f"e{age}", age, size=10**9) for age in (1, 2, 3)]
    other = add_done(archive, "o", 9, "office", size=10**9)
    assert asyncio.run(archive.prune("home", 0, 2)) == 1
    assert [f.exists() for f in [*files, other]] == [True, True, False, True]
    row = ("home", "e3", "cam1", "Front Door", "motion", 5, 9, 0)
    assert archive.add([row]) == 0  # not fetched from the console again
    assert asyncio.run(archive.prune("home", 0, 2)) == 0


def test_going_back_to_a_folder_that_is_not_mounted(archive, tmp_path):
    first = str(archive.root)
    asyncio.run(archive.open_storage(str(tmp_path / "second")))
    (tmp_path / "videos" / MARKER).unlink()
    with pytest.raises(StorageError, match="not mounted"):
        asyncio.run(archive.open_storage(first))
    assert not (tmp_path / "videos" / MARKER).exists()


def test_links_are_not_indexed(archive, tmp_path):
    file = add_done(archive, "a", 1)
    file.with_name(file.name.replace("_a.", "_b.")).symlink_to("/etc/hosts")
    fresh = Store(tmp_path / "other" / "index.db")
    asyncio.run(fresh.open_storage(str(archive.root)))
    assert [c["event"] for c in fresh.clips({})] == ["a"]
