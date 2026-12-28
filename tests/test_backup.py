import asyncio
import json
import struct
import time
import zlib

import pytest
from conftest import until
from fake_protect import MP4, box, mp4, mp4_of

from protect_remote import backup, protect
from protect_remote.backup import Worker, kinds_of, wants
from protect_remote.config import Cameras, Instance
from protect_remote.protect import (
    AuthError,
    CertificateChanged,
    Offline,
    ProtectClient,
    ProtectError,
    decode_update,
)

DAY = 86400


def done(store):
    return store.stats("home").get("done", {}).get("count", 0)


async def with_worker(inst, store, body):
    worker = Worker(inst, store)
    task = asyncio.create_task(worker.run())
    try:
        await body(worker)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def synced(inst, store):
    worker = Worker(inst, store)
    worker.client = ProtectClient(inst)
    try:
        return await worker.sync()
    finally:
        await worker.client.close()


def test_backfill_and_live_event(console, archive):
    async def test(fake, inst):
        for i in range(5):
            fake.add_event(ago=3600 * (i + 1))

        async def body(worker):
            await until(lambda: done(archive) == 5 and fake.sockets)
            await fake.announce(fake.add_event("cam2", "smartDetectZone", 12, 12, ["person"]))
            await until(lambda: done(archive) == 6)

        await with_worker(inst, archive, body)
        newest = archive.clips({})[0]
        assert newest["kinds"] == "person"
        assert archive.file(newest["id"]).read_bytes() == MP4
        assert fake.logins == 1
        assert fake.max_parallel <= 2
        assert not list(archive.root.rglob("*.part"))

    console(test)


def test_paging_finds_every_event(console, archive, monkeypatch):
    monkeypatch.setattr(protect, "PAGE", 10)

    async def test(fake, inst):
        for i in range(35):
            fake.add_event(ago=60 + i)
        assert await synced(inst, archive) == 35
        assert await synced(inst, archive) == 0

    console(test)


def test_running_event_is_fetched_when_it_ends(console, archive):
    async def test(fake, inst):
        event = fake.add_event(ago=7200, length=None)
        worker = Worker(inst, archive)
        worker.client = ProtectClient(inst)
        assert await worker.sync() == 0
        event["end"] = event["start"] + 7000_000
        assert await worker.sync() == 1
        await worker.client.close()

    console(test)


def test_selection_of_cameras_and_events(console, archive):
    async def test(fake, inst):
        fake.cameras.append(fake.camera("cam3", "Off", "never"))
        fake.add_event("cam1", "motion")
        fake.add_event("cam2", "motion")
        fake.add_event("cam3", "motion")
        fake.add_event("cam1", "smartDetectZone", smart=["person"])
        fake.add_event("gone", "motion")
        await synced(inst, archive)
        rows = archive.db.execute("SELECT camera, kinds FROM clips").fetchall()
        assert sorted(map(tuple, rows)) == [("cam1", "person")]
        # Changing the selection looks at the whole period again.
        inst.events, inst.cameras = ["motion"], Cameras("include", ["cam2"])
        await synced(inst, archive)
        rows = archive.db.execute("SELECT camera, kinds FROM clips").fetchall()
        assert sorted(map(tuple, rows)) == [("cam2", "motion")]

    console(test, events=["person"], cameras=Cameras("exclude", ["cam2"]))


def test_continuous_footage_only_of_cameras_that_always_record(console, archive):
    async def test(fake, inst):
        fake.cameras.append(fake.camera("cam3", "Yard", "always"))
        count = await synced(inst, archive)
        assert 5 <= count <= 6
        clips = archive.db.execute("SELECT * FROM clips ORDER BY start").fetchall()
        assert {c["camera"] for c in clips} == {"cam3"}
        assert all(a["end"] == b["start"] for a, b in zip(clips, clips[1:], strict=False))

    console(test, events=["continuous"], backfill_days=1 / 24)


def test_old_protect_version_without_new_event_types(console, archive):
    async def test(fake, inst):
        fake.known_types = {"motion", "ring", "smartDetectZone", "smartAudioDetect"}
        fake.add_event()
        assert await synced(inst, archive) == 1
        fake.known_types |= {"smartDetectLine", "smartDetectLoiterZone"}  # not that old: only cards are unknown
        fake.add_event(kind="smartDetectLine", smart=["person"])
        assert await synced(inst, archive) == 1

    console(test)


def test_fingerprints_and_cards(console, archive):
    async def test(fake, inst):
        fake.add_event(kind="nfcCardScanned", length=0)
        fake.add_event(kind="fingerprintIdentified", length=0, ago=90)
        assert await synced(inst, archive) == 2
        clips = archive.db.execute("SELECT kinds, end - start AS length FROM clips").fetchall()
        assert {(c["kinds"], round(c["length"])) for c in clips} == {("access", 10)}
        inst.events.remove("access")
        archive.drop_pending("home")
        assert await synced(inst, archive) == 0

    console(test)


@pytest.mark.parametrize(
    "ago, lengths, exports, saved",
    [
        (60, [28], 1, None),  # cut at a key frame
        (60, [8, 30], 2, None),  # the console was still writing it
        (60, [8, 12], 2, 12),
        (60, [8, 3], 2, 8),  # the longer one stays
        (9000, [8], 1, 8),  # will not get longer any more
    ],
)
def test_a_short_clip_is_saved_and_fetched_once_more(console, archive, ago, lengths, exports, saved):
    async def test(fake, inst):
        fake.lengths = list(lengths)
        fake.add_event(ago=ago, length=30)

        async def body(worker):
            await until(lambda: len(fake.exports) == exports and not worker.current)
            await asyncio.sleep(0.2)

        await with_worker(inst, archive, body)
        clip = archive.clips({})[0]
        assert (len(fake.exports), clip["length"]) == (exports, saved)
        assert protect.check_mp4(archive.locate(clip)) == (saved or lengths[-1])
        assert not list(archive.root.rglob("*.part"))

    console(test)


@pytest.mark.parametrize("problem", ["error", "deleted"])
def test_the_second_attempt_never_harms(console, archive, monkeypatch, problem):
    """A failure keeps the short clip, and one that someone deleted meanwhile does not come back."""
    monkeypatch.setattr(backup, "RECHECK", 0.5)

    async def test(fake, inst):
        fake.lengths = [8, 30]
        fake.add_event(length=30)

        async def body(worker):
            await until(lambda: done(archive))
            if problem == "error":
                fake.export_mode = "error"
            else:
                await archive.delete(archive.clips({}), ["home"])
            await until(lambda: len(fake.exports) == 2 and not worker.current)

        await with_worker(inst, archive, body)
        files = list(archive.root.rglob("*.mp4"))
        if problem == "error":
            assert archive.clips({})[0]["length"] == 8
            assert protect.check_mp4(files[0]) == 8
        else:
            assert not files and not archive.clips({})

    console(test)


@pytest.mark.parametrize("mode", ["error", "truncated", "html"])
def test_bad_clip_is_not_saved_and_backs_off(console, archive, mode):
    async def test(fake, inst):
        fake.export_mode = mode
        fake.add_event()

        async def body(worker):
            await until(lambda: fake.exports)
            await asyncio.sleep(0.5)

        await with_worker(inst, archive, body)
        clip = archive.db.execute("SELECT * FROM clips").fetchone()
        assert (clip["status"], clip["attempts"]) == ("pending", 1)
        assert clip["error"]
        assert len(fake.exports) == 1
        assert not [p for p in (archive.root / "home").rglob("*") if p.is_file()]

    console(test)


def test_broken_storage_does_not_hammer_the_console(console, archive):
    """The predecessor crashed consoles by downloading over and over while its target was unavailable."""

    async def test(fake, inst):
        fake.add_event()
        (archive.root / ".protect-remote").unlink()

        async def body(worker):
            await until(lambda: worker.online)
            await asyncio.sleep(0.5)

        await with_worker(inst, archive, body)
        assert fake.exports == []
        clip = archive.db.execute("SELECT * FROM clips").fetchone()
        assert (clip["status"], clip["attempts"]) == ("pending", 0)

    console(test)


def test_expired_session_logs_in_again_once(console):
    async def test(fake, inst):
        client = ProtectClient(inst)
        await client.cameras()
        fake.sessions.clear()
        await asyncio.gather(client.cameras(), client.cameras(), client.cameras())
        await client.close()
        assert fake.logins == 2

    console(test)


def test_wrong_password_and_unreachable(console):
    async def test(fake, inst):
        client = ProtectClient(inst)
        client.inst.password = "wrong"
        with pytest.raises(AuthError, match="wrong username or password"):
            await client.cameras()
        assert fake.logins == 1
        await fake.stop()
        await client.close()
        client = ProtectClient(inst)
        with pytest.raises(Offline, match="Cannot reach the console: Connection refused"):
            await client.cameras()
        await client.close()

    console(test)


def test_changed_certificate_is_refused_before_the_password_is_sent(console, cert):
    async def test(fake, inst):
        inst.fingerprint = "00" * 32
        client = ProtectClient(inst)
        with pytest.raises(CertificateChanged) as err:
            await client.cameras()
        await client.close()
        assert err.value.fingerprint == cert[2]
        assert fake.logins == 0
        assert await protect.fetch_fingerprint("127.0.0.1", fake.port) == cert[2]

    console(test)


def test_certificate_check_can_be_skipped_or_strict(console):
    async def test(fake, inst):
        inst.tls = "skip"
        inst.fingerprint = "00" * 32  # a leftover pin must not matter
        client = ProtectClient(inst)
        assert len(await client.cameras()) == 2
        await client.close()
        inst.tls = "verify"
        client = ProtectClient(inst)
        with pytest.raises(Offline, match="certificate"):
            await client.cameras()
        await client.close()
        assert fake.logins == 1

    console(test)


def test_reconnects_after_an_outage(console, archive, cert, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(backup.asyncio, "sleep", lambda s: real_sleep(min(s, 0.1)))
    real_wait = backup._wait
    monkeypatch.setattr(backup, "_wait", lambda event, s: real_wait(event, min(s, 0.1)))

    async def test(fake, inst):
        async def body(worker):
            await until(lambda: worker.online and fake.sockets)
            await fake.stop()
            await until(lambda: not worker.online)
            assert worker.error
            fake.add_event()
            await fake.start(cert[0], cert[1])
            await until(lambda: done(archive) == 1)

        await with_worker(inst, archive, body)

    console(test)


def test_bandwidth_limit(console, tmp_path):
    async def test(fake, inst):
        inst.max_mbit = 4  # 300 kB take 0.6 s
        client = ProtectClient(inst)
        began = time.monotonic()
        await client.download("cam1", 1, 2, tmp_path / "x.mp4")
        assert time.monotonic() - began > 0.5
        await client.close()

    console(test)


def test_kinds():
    event = lambda kind, *smart: kinds_of({"type": kind, "smartDetectTypes": list(smart)})  # noqa: E731
    assert event("motion") == ["motion"]
    assert event("smartDetectZone", "vehicle", "person") == ["person", "vehicle"]
    assert event("smartAudioDetect", "alrmSmoke") == ["audio"]
    assert event("smartDetectLine") == ["smart"]
    assert event("nfcCardScanned") == event("fingerprintIdentified") == ["access"]
    assert wants(["person"], ["person", "vehicle"])
    assert not wants(["person"], ["vehicle"])
    assert wants(["person"], ["drone"])  # unknown detections are never dropped silently
    assert not wants([], ["drone"])


def test_events_can_differ_per_camera(console, archive):
    async def test(fake, inst):
        fake.cameras.append(fake.camera("cam3", "Garden"))
        for camera in ("cam1", "cam2", "cam3"):
            fake.add_event(camera, "motion")
            fake.add_event(camera, "smartDetectZone", smart=["person"])
        assert await synced(inst, archive) == 3
        found = {(r["camera"], r["kinds"]) for r in archive.db.execute("SELECT * FROM clips")}
        assert found == {("cam1", "motion"), ("cam2", "person"), ("cam2", "motion")}

    console(test, events=["motion"], camera_events={"cam2": ["motion", "person"], "cam3": []})


def saved(store):
    return sorted((r["camera"], r["kinds"]) for r in store.db.execute("SELECT * FROM clips"))


@pytest.mark.parametrize("on", [True, False])
def test_motion_is_skipped_next_to_a_detection(console, archive, on):
    async def test(fake, inst):
        def pair(ago, apart, camera="cam1", kind="smartDetectZone", smart=("person",)):
            motion = fake.add_event("cam1", ago=ago)
            other = fake.add_event(camera, kind, smart=smart)
            other["start"] = motion["start"] + apart
            other["end"] = other["start"] + 10_000

        pair(1000, 3000)
        pair(2000, -3000)
        assert await synced(inst, archive) == (2 if on else 4)
        assert ("cam1", "motion") not in saved(archive) or not on
        # None of these stands in for the motion.
        pair(3000, 3001)
        pair(4000, -3001)
        pair(5000, 0, camera="cam2")
        pair(6000, 0, smart=("vehicle",))  # not backed up
        pair(7000, 0, kind="ring", smart=())
        archive.unset("home:synced")
        await synced(inst, archive)
        assert saved(archive).count(("cam1", "motion")) == (5 if on else 7)

    console(test, events=["motion", "person", "ring"], skip_motion=on)


def test_switching_off_skipping_fetches_the_motion(console, archive):
    async def test(fake, inst):
        fake.add_event()
        fake.add_event(kind="smartDetectZone", smart=["person"])
        await synced(inst, archive)
        assert saved(archive) == [("cam1", "person")]
        inst.skip_motion = False
        await synced(inst, archive)
        assert saved(archive) == [("cam1", "motion"), ("cam1", "person")]

    console(test, skip_motion=True)


def test_motion_waits_for_a_running_detection_but_not_forever(console, archive, monkeypatch):
    async def test(fake, inst):
        fake.add_event(ago=100)
        person = fake.add_event(ago=99, kind="smartDetectZone", smart=["person"], length=None)
        assert await synced(inst, archive) == 0
        person["end"] = person["start"] + 60_000
        assert await synced(inst, archive) == 1
        assert saved(archive) == [("cam1", "person")]

        fake.add_event("cam2", ago=50)
        fake.add_event("cam2", "smartDetectZone", 49, None, ["person"])
        assert await synced(inst, archive) == 0
        monkeypatch.setattr(backup, "OVERLAP", 40)
        assert await synced(inst, archive) == 1
        assert ("cam2", "motion") in saved(archive)

    console(test, skip_motion=True)


def test_fresh_motion_waits_until_a_detection_could_have_started(console, archive):
    async def test(fake, inst):
        motion = fake.add_event(ago=5, length=1)
        assert await synced(inst, archive) == 0
        motion["start"] -= 60_000
        motion["end"] -= 60_000
        assert await synced(inst, archive) == 1

    console(test, skip_motion=True, skip_motion_seconds=30)


def test_detection_just_before_the_checked_period_still_counts(console, archive, monkeypatch):
    monkeypatch.setattr(backup, "OVERLAP", 0)

    async def test(fake, inst):
        fake.add_event("cam1", "smartDetectZone", 101, smart=["person"])
        fake.add_event("cam1", "motion", 99)
        worker = Worker(inst, archive)
        worker.client = ProtectClient(inst)
        await worker.sync()
        archive.db.execute("DELETE FROM clips")
        archive.set("home:synced", time.time() - 100)
        await worker.sync()
        await worker.client.close()
        assert saved(archive) == [("cam1", "person")]

    console(test, skip_motion=True)


@pytest.mark.parametrize("limit", [1, 3])
def test_parallel_downloads(console, archive, limit):
    async def test(fake, inst):
        fake.export_delay = 0.1
        for i in range(8):
            fake.add_event(ago=60 + i)
        await with_worker(inst, archive, lambda worker: until(lambda: done(archive) == 8))
        assert fake.max_parallel == limit
        assert len(fake.exports) == 8  # no clip twice

    console(test, parallel_downloads=limit)


def test_only_one_download_tries_while_things_go_wrong(console, archive):
    async def test(fake, inst):
        fake.export_mode = "error"
        for i in range(8):
            fake.add_event(ago=60 + i)

        async def body(worker):
            await until(lambda: worker._trouble)
            await asyncio.sleep(0.5)
            assert len(fake.exports) <= 3  # the ones in flight, then a pause
            assert worker._trouble == 1

        await with_worker(inst, archive, body)

    console(test, parallel_downloads=3)


def test_bandwidth_limit_is_shared(console, archive):
    async def test(fake, inst):
        for i in range(4):
            fake.add_event(ago=60 + i)
        began = time.monotonic()
        await with_worker(inst, archive, lambda worker: until(lambda: done(archive) == 4))
        assert time.monotonic() - began > 4 * len(MP4) * 8 / 10e6 * 0.95

    console(test, parallel_downloads=4, max_mbit=10)


def test_reconnect_does_not_wait_for_the_next_attempt(console, archive):
    async def test(fake, inst):
        await fake.stop()

        async def body(worker):
            assert worker.state == "connecting"
            await until(lambda: worker.state == "disconnected")
            await fake.start(*cert_files)
            worker.reconnect()
            assert worker.state == "connecting"
            await until(lambda: worker.state == "connected", 3)

        cert_files = fake.files
        await with_worker(inst, archive, body)

    console(test)


def test_mp4_check(tmp_path):
    file = tmp_path / "x.mp4"
    file.write_bytes(MP4)
    assert protect.check_mp4(file) is None
    file.write_bytes(mp4_of(12.5))
    assert protect.check_mp4(file) == 12.5
    long = struct.pack("!IQQIQ", 1 << 24, 0, 0, 1000, 7000) + bytes(80)  # version 1 has 64-bit times
    file.write_bytes(mp4(box(b"free", bytes(40)) + box(b"mvhd", long)))
    assert protect.check_mp4(file) == 7
    # Nonsense, or a header that does not know: never an error, and never "too short".
    header = lambda scale, units: box(b"mvhd", struct.pack("!5I", 0, 0, 0, scale, units) + bytes(80))  # noqa: E731
    for moov in (header(0, 5), header(1000, 0), header(1000, 2**32 - 1), b"", bytes(100), box(b"mvhd"),
                 b"\xff" * 100, box(b"free") * 50):  # fmt: skip
        file.write_bytes(mp4(moov))
        assert protect.check_mp4(file) is None
    for bad in (b"", MP4[:1000], b"<html>nope</html>"):
        file.write_bytes(bad)
        with pytest.raises(ProtectError):
            protect.check_mp4(file)


async def synced_worker(inst, archive):
    worker = Worker(inst, archive)
    worker.client = ProtectClient(inst)
    await worker.sync()
    return worker


def test_no_backfill_still_saves_what_comes_later(console, archive):
    async def test(fake, inst):
        fake.add_event(ago=60)
        worker = await synced_worker(inst, archive)
        assert archive.stats("home") == {}
        fake.add_event(ago=-0.05, length=0.01)
        await asyncio.sleep(0.2)
        assert await worker.sync() == 1
        await worker.client.close()

    console(test, backfill_days=0)


def test_a_long_outage_leaves_no_gap(console, archive):
    async def test(fake, inst):
        worker = await synced_worker(inst, archive)
        archive.set("home:synced", time.time() - 14 * DAY)
        archive.set("home:first", time.time() - 90 * DAY)
        for days in (1, 6, 10, 13):
            fake.add_event(ago=days * DAY)
        # Not even if the selection is changed before the console is back.
        inst.events.remove("audio")
        assert await worker.sync() == 4
        inst.events.remove("ring")  # nothing is downloaded yet
        await worker.sync()
        assert archive.stats("home")["pending"]["count"] == 4
        await worker.client.close()

    console(test)


def test_an_unknown_certificate_is_remembered(console, archive, cert):
    async def test(fake, inst):
        with pytest.raises(Offline, match="not known yet"):
            await ProtectClient(inst).cameras()
        worker = await synced_worker(inst, archive)
        assert inst.fingerprint == cert[2]
        await worker.client.close()
        inst.fingerprint = ""  # after a restart, from the same file
        archive.set("home:certificate", json.dumps([inst.host, inst.port, "00" * 32]))
        with pytest.raises(CertificateChanged):
            await synced_worker(inst, archive)

    console(test, fingerprint="")


def test_strange_answers_of_a_console(console, archive):
    async def test(fake, inst):
        fake.cameras += [
            None,
            5,
            {},
            {"id": "../x"},
            {"id": "cam9", "name": "a\nb" + "x" * 999, "recordingSettings": 5},
        ]
        good = fake.add_event()
        for change in (
            {"id": None},
            {"id": "//"},
            {"start": "1"},
            {"end": 1e99},
            {"smartDetectTypes": [5]},
            {"camera": []},
        ):
            fake.events.append(good | change)
        fake.events = [e for e in fake.events if isinstance(e["start"], int)]
        worker = await synced_worker(inst, archive)
        assert archive.stats("home")["pending"]["count"] == 1
        cameras = archive.cameras("home")
        assert set(cameras) == {"cam1", "cam2", "cam9"}
        assert cameras["cam9"]["name"].startswith("abx")
        assert len(cameras["cam9"]["name"]) == 200
        await worker.client.close()

    console(test)


def test_strange_live_updates():
    bomb = zlib.compress(bytes(50_000_000))
    head = lambda size, deflated=0: struct.pack("!bbbbi", 1, 1, deflated, 0, size)  # noqa: E731
    for data in (b"", b"x" * 7, head(-5) + b"{}", head(2) + b"[]", head(len(bomb), 1) + bomb):
        with pytest.raises((struct.error, ValueError, zlib.error)):
            decode_update(data)


def test_try_again_does_not_wait(archive):
    worker = Worker(Instance(id="home"), archive)
    worker._back_off()
    assert worker._hold > time.monotonic()
    worker.retry()
    assert worker._hold <= time.monotonic()
