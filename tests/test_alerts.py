import asyncio
import base64
import smtplib
import time
from types import SimpleNamespace

import pytest

from protect_remote import alerts
from protect_remote.backup import Worker
from protect_remote.config import Alerts, Config, Instance, Smtp

HOUR = 3600
SMTP = Smtp(host="mail", sender="backup@example.com")


@pytest.fixture
def worker(archive):
    return Worker(Instance(id="home", name="Home", alerts=Alerts(to=["me@example.com"])), archive)


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send_mail", lambda smtp, to, subject, body: sent.append((to, subject, body)))
    return sent


def add_clip(store, hours):
    start = time.time() - hours * HOUR
    store.add([("home", f"e{hours}", "cam", "Cam", "motion", start, start + 1, 0)])
    store.db.execute("UPDATE clips SET status='done'")


def check(worker, store, started=0.0, storage=""):
    return alerts.problems(worker, store, started, storage)


def test_healthy(worker, archive):
    archive.set("home:contact", time.time())
    add_clip(archive, 1)
    assert check(worker, archive) == {}


def test_no_new_videos(worker, archive):
    archive.set("home:contact", time.time())
    add_clip(archive, 25)
    assert set(check(worker, archive)) == {"no_video"}
    assert check(worker, archive, started=time.time()) == {}  # just started, backlog comes first
    worker.inst.alerts.no_video_hours = 0
    assert check(worker, archive) == {}


def test_never_any_video(worker, archive):
    archive.set("home:contact", time.time())
    assert check(worker, archive) == {}
    archive.set("home:since", time.time() - 25 * HOUR)
    assert set(check(worker, archive)) == {"no_video"}


def test_offline_hides_no_video(worker, archive):
    archive.set("home:contact", time.time() - HOUR)
    add_clip(archive, 25)
    worker.error = "Cannot reach the console"
    found = check(worker, archive)
    assert set(found) == {"offline"}
    assert "Cannot reach the console" in found["offline"]
    assert check(worker, archive, started=time.time() - 60) == {}  # we were down, not the console


def test_storage(worker, archive):
    archive.set("home:contact", time.time())
    add_clip(archive, 1)
    assert check(worker, archive, storage="not mounted") == {"storage": "not mounted"}


def test_low_space(worker, archive):
    archive.set("home:contact", time.time())
    add_clip(archive, 1)
    found = lambda free, storage="": set(alerts.problems(worker, archive, 0.0, storage, free))  # noqa: E731
    assert found(10.1) == set()
    assert found(10) == {"low_space"}
    assert found(0, "full") == {"storage"}
    archive.set("home:alert:low_space", time.time())
    assert found(10.9) == {"low_space"}  # hovering around the limit is not a new mail each time
    assert found(11.1) == set()
    worker.inst.alerts.low_space_percent = 25
    assert found(20) == {"low_space"}
    worker.inst.alerts.low_space_percent = 0
    assert found(5) == set()


def test_only_chosen_alerts_are_mailed(worker, archive, outbox):
    notify = lambda found: asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), found))  # noqa: E731
    worker.inst.alerts.send = ["low_space"]
    notify({"offline": "gone", "low_space": "5%"})
    assert [m[1] for m in outbox] == ["[Home] Storage space is running low"]
    assert "still being backed up" in outbox[0][2]
    worker.inst.alerts.send = []
    notify({})
    assert len(outbox) == 1  # no all-clear for an alert that was switched off


def test_no_all_clear_while_a_bigger_problem_hides_the_alert(worker, archive, outbox):
    notify = lambda found: asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), found))  # noqa: E731
    notify({"low_space": "5%"})
    notify({"storage": "full"})
    assert [m[1] for m in outbox] == ["[Home] Storage space is running low", "[Home] Recordings cannot be stored"]
    notify({})
    assert sum("Resolved" in m[1] for m in outbox) == 2


def test_one_mail_per_problem_a_reminder_and_the_all_clear(worker, archive, outbox):
    notify = lambda found: asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), found))  # noqa: E731
    notify({"offline": "gone"})
    notify({"offline": "gone"})
    assert [m[1] for m in outbox] == ["[Home] Connection to UniFi Protect lost"]
    assert outbox[0][0] == ["me@example.com"]
    archive.set("home:alert:offline", time.time() - 25 * HOUR)
    notify({"offline": "gone"})
    assert len(outbox) == 2
    notify({})
    notify({})
    assert len(outbox) == 3
    assert outbox[2][1].startswith("[Home] Resolved")


def test_failed_mail_is_tried_again(worker, archive, outbox, monkeypatch):
    def broken(*_):
        raise OSError("no route")

    with monkeypatch.context() as m:
        m.setattr(alerts, "send_mail", broken)
        asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), {"offline": "gone"}))
    assert "no route" in archive.get("mail_error")
    asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), {"offline": "gone"}))
    assert len(outbox) == 1
    assert not archive.get("mail_error")


def test_real_smtp_conversation():
    """Send through a minimal SMTP server, so that the message format is covered, too."""
    received = []

    async def handle(reader, writer):
        writer.write(b"220 hi\r\n")
        data = False
        while line := await reader.readline():
            received.append(line.decode().rstrip())
            if data:
                data = line != b".\r\n"
                if not data:
                    writer.write(b"250 ok\r\n")
            elif line.upper().startswith(b"DATA"):
                data = True
                writer.write(b"354 go\r\n")
            else:
                if line.upper().startswith(b"QUIT"):
                    writer.write(b"221 bye\r\n")
                    break
                writer.write(b"250 ok\r\n")
        writer.close()

    async def main():
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        smtp = Smtp(host="127.0.0.1", port=server.sockets[0].getsockname()[1], security="none", sender="a@b.de")
        await asyncio.to_thread(alerts.send_mail, smtp, ["x@y.de", "z@y.de"], "[Büro] Test\nBcc: evil@x.y", "Grüße\n")
        server.close()

    asyncio.run(main())
    assert "From: a@b.de" in received
    assert "To: x@y.de, z@y.de" in received
    assert not any(line.startswith("Bcc") for line in received)
    assert sum(line.lower().startswith("rcpt to") for line in received) == 2


def test_given_up_recordings_are_reported(worker, archive):
    archive.set("home:contact", time.time())
    add_clip(archive, 1)
    archive.add([("home", "bad", "cam2", "Garage", "motion", 5, 9, 0)])
    clip = archive.next_pending("home")
    archive.failed(clip, "HTTP 403", 2)
    assert check(worker, archive) == {}  # it will be tried again
    archive.failed(archive.db.execute("SELECT * FROM clips WHERE event='bad'").fetchone(), "HTTP 403", 2)
    assert check(worker, archive) == {"failed": "Number of recordings: 1. Cameras: Garage."}
    archive.db.execute("UPDATE clips SET next_try=next_try-90000 WHERE event='bad'")
    assert check(worker, archive) == {}  # old news


def test_mail_password_with_umlauts():
    calls = []
    server = SimpleNamespace(
        ehlo_or_helo_if_needed=lambda: None, docmd=lambda *a: calls.append(a) or (235, b"ok"),
        login=lambda *a: calls.append(a),
    )  # fmt: skip
    alerts._login(server, Smtp(username="me", password="geheimü"))
    alerts._login(server, Smtp(username="me", password="plain"))
    assert base64.b64decode(calls[0][1].removeprefix("PLAIN ")).decode() == "\0me\0geheimü"
    assert calls[1] == ("me", "plain")
    server.docmd = lambda *a: (535, b"no")
    with pytest.raises(smtplib.SMTPAuthenticationError):
        alerts._login(server, Smtp(username="me", password="ü"))


def test_a_mail_that_cannot_be_written_is_shown(worker, archive, monkeypatch):
    def broken(*args):
        raise ValueError("bad address")

    monkeypatch.setattr(alerts, "send_mail", broken)
    asyncio.run(alerts.notify(worker, archive, Config(smtp=SMTP), {"offline": "x"}))
    assert archive.get("mail_error") == "bad address"
