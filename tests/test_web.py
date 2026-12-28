import asyncio
import io
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from aiohttp import ClientError
from aiohttp.test_utils import TestClient, TestServer
from conftest import until
from fake_protect import MP4, make_cert

from protect_remote import auth, zips
from protect_remote.service import Service
from protect_remote.web import create_app


@pytest.fixture
def site(console, tmp_path):
    """run(test) awaits test(client, fake, form) with a freshly installed server and a fake console."""

    def run(test):
        async def main(fake, inst):
            client = TestClient(TestServer(create_app(Service(tmp_path / "cfg" / "config.yaml"))))
            await client.start_server()
            connection = {"name": "Home", "host": inst.host, "port": inst.port, "username": "backup",
                          "password": "secret"}  # fmt: skip
            form = {
                "storage": str(tmp_path / "videos"),
                "instances": [connection | {"pause_seconds": 0, "alerts": {"to": ["me@example.com"]}}],
            }
            try:
                await test(client, fake, form)
            finally:
                await client.close()

        console(main)

    return run


async def call(client, method, path, body=None, status=200):
    resp = await client.request(method, path, json=body)
    assert resp.status == status, await resp.text()
    return await resp.json()


async def set_up(client, fake, form, events=3):
    for i in range(events):
        fake.add_event(ago=3600 * (i + 1))
    found = await call(client, "POST", "/api/test-instance", form["instances"][0])
    form["instances"][0]["fingerprint"] = found["fingerprint"]
    await call(client, "PUT", "/api/config", form)
    store = client.app[next(k for k in client.app if "service" in str(k))].store
    await until(lambda: store.count({})[0] == events)
    return store


def test_setup_from_nothing_to_running_backup(site, tmp_path):
    async def test(client, fake, form):
        assert (await call(client, "GET", "/api/status"))["setup"] is True
        found = await call(client, "POST", "/api/test-instance", form["instances"][0])
        assert [c["name"] for c in found["cameras"]] == ["Front Door", "Garage"]
        assert len(found["fingerprint"]) == 64
        await set_up(client, fake, form)
        status = await call(client, "GET", "/api/status")
        assert status["setup"] is False
        assert status["instances"][0]["state"] == "connected"
        saved = yaml.safe_load((tmp_path / "cfg" / "config.yaml").read_text())
        assert saved["instances"][0]["password"] == "secret"

    site(test)


def test_passwords_never_leave_the_server(site):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        cfg = await call(client, "GET", "/api/config")
        assert "secret" not in str(cfg)
        assert cfg["instances"][0]["has_password"] is True
        # What the form received can be saved again, and the stored password survives.
        cfg["instances"][0]["name"] = "Renamed"
        await call(client, "PUT", "/api/config", cfg)
        inst = (await call(client, "GET", "/api/config"))["instances"][0]
        assert (inst["id"], inst["name"], inst["has_password"]) == ("home", "Renamed", True)
        # But it is not sent to another address, neither by saving nor by testing.
        inst["host"] = "attacker.example"
        for method, path, body in (
            ("PUT", "/api/config", cfg | {"instances": [inst]}),
            ("POST", "/api/test-instance", inst),
        ):
            error = await call(client, method, path, body, 400)
            assert "enter the password again" in error["error"]

    site(test)


def test_list_play_and_download(site):
    async def test(client, fake, form):
        store = await set_up(client, fake, form)
        page = await call(client, "GET", "/api/clips")
        assert page["count"] == 3
        assert page["size"] == 3 * len(MP4)
        clip = page["clips"][0]
        resp = await client.get(f"/api/clips/{clip['id']}/video", headers={"Range": "bytes=4-7"})
        assert (resp.status, await resp.read()) == (206, b"ftyp")
        resp = await client.get(f"/api/clips/{clip['id']}/video?download=1")
        assert resp.content_type == "video/mp4"
        assert "attachment" in resp.headers["Content-Disposition"]
        assert await resp.read() == MP4
        store.file(clip["id"]).unlink()
        assert (await client.get(f"/api/clips/{clip['id']}/video")).status == 404
        assert (await client.get("/api/clips/999/video")).status == 404

    site(test)


async def make_zip(client, ids):
    return "/api/zip/" + (await call(client, "POST", "/api/zip", {"ids": ids}))["id"]


def test_zip_of_a_selection(site):
    async def test(client, fake, form):
        store = await set_up(client, fake, form)
        ids = [c["id"] for c in (await call(client, "GET", "/api/clips"))["clips"]]
        path = await make_zip(client, ids[:2])
        assert (await call(client, "GET", path + "/progress"))["state"] == "waiting"
        for _ in range(2):  # some phones ask twice
            resp = await client.get(path)
            assert "attachment" in resp.headers["Content-Disposition"]
            data = await resp.read()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert archive.testzip() is None
            assert len(archive.namelist()) == 2
            assert archive.read(archive.namelist()[0]) == MP4
        found = await call(client, "GET", path + "/progress")
        assert found == {"state": "done", "done": 2 * len(MP4), "total": 2 * len(MP4)}
        store.file(ids[0]).unlink()
        path = await make_zip(client, [*ids, *range(10**6, 10**6 + 40000)])  # more than SQLite takes as parameters
        with zipfile.ZipFile(io.BytesIO(await (await client.get(path)).read())) as archive:
            assert sorted(archive.namelist())[0] == "MISSING.txt"
            assert len(archive.namelist()) == 3
        for bad in ({}, {"ids": []}, {"ids": [999]}, {"ids": ["1"]}, {"ids": "1"}):
            await call(client, "POST", "/api/zip", bad, 400)
        assert (await client.get("/api/zip/unknown")).status == 404

    site(test)


def test_cancelled_and_too_many_zip_downloads(site):
    async def test(client, fake, form):
        store = await set_up(client, fake, form, events=1)
        clip = (await call(client, "GET", "/api/clips"))["clips"][0]["id"]
        store.file(clip).write_bytes(bytes(50_000_000))  # more than the connection takes without being read
        paths = [await make_zip(client, [clip]) for _ in range(zips.MOST + 1)]
        running = [await client.get(path) for path in paths[: zips.MOST]]
        assert (await client.get(paths[-1])).status == 400
        assert "Too many" in (await call(client, "POST", "/api/zip", {"ids": [clip]}, 400))["error"]
        for resp in running:
            resp.close()
        for path in paths[: zips.MOST]:
            while (await call(client, "GET", path + "/progress"))["state"] == "running":
                await asyncio.sleep(0.02)
        assert len(await (await client.get(paths[-1])).read()) > 50_000_000

    site(test)


def test_a_zip_that_fails_does_not_look_complete(site, monkeypatch):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        ids = [c["id"] for c in (await call(client, "GET", "/api/clips"))["clips"]]
        read = zips._read_at

        def broken(path, position):
            if position:
                raise OSError("share is gone")
            return read(path, position)

        monkeypatch.setattr(zips, "_read_at", broken)
        path = await make_zip(client, ids)
        with pytest.raises(ClientError):
            await (await client.get(path)).read()
        assert (await call(client, "GET", path + "/progress"))["state"] == "failed"

    site(test)


def test_pages(site):
    async def test(client, fake, form):
        await set_up(client, fake, form, events=5)

        async def ages(query):
            page = await call(client, "GET", "/api/clips?" + query)
            assert page["count"] == 5
            return [round((time.time() - c["start"]) / 3600) for c in page["clips"]]

        assert await ages("limit=2") == [1, 2]
        assert await ages("limit=2&offset=4") == [5]
        assert await ages("limit=1000000") == [1, 2, 3, 4, 5]
        assert await ages("limit=0") == [1]
        await call(client, "GET", "/api/clips?limit=x", status=400)

    site(test)


def test_deleted_recordings_stay_deleted(site, tmp_path):
    async def test(client, fake, form):
        store = await set_up(client, fake, form)
        first, *rest = (await call(client, "GET", "/api/clips"))["clips"]
        file = store.file(first["id"])
        assert await call(client, "POST", "/api/clips/delete", {"ids": [first["id"]]}) == {"count": 1}
        assert not file.exists()
        assert (await client.get(f"/api/clips/{first['id']}/video")).status == 404
        # Other settings make the server look at the past days again.
        cfg = await call(client, "GET", "/api/config")
        cfg["instances"][0]["backfill_days"] = 6
        contact = store.get("home:contact")
        await call(client, "PUT", "/api/config", cfg)
        await until(lambda: store.get("home:contact") != contact)
        await asyncio.sleep(0.3)
        assert store.stats("home") == {"done": {"count": 2, "size": 2 * len(MP4)}}
        # All of a camera, but all of a console only after it was removed.
        for bad in ({}, {"ids": []}, {"instance": "home"}, {"camera": "cam1"}, {"instance": ["home"], "camera": "x"}):
            await call(client, "POST", "/api/clips/delete", bad, 400)
        assert store.count({})[0] == 2
        await call(client, "DELETE", "/api/instances/home", {})
        assert await call(client, "POST", "/api/clips/delete", {"instance": "home"}) == {"count": 2}
        assert store.db.execute("SELECT count(*) FROM clips").fetchone()[0] == 0
        assert [f.name for f in (tmp_path / "videos").iterdir()] == [".protect-remote"]

    site(test)


def test_foreign_websites_cannot_change_anything(site):
    async def test(client, fake, form):
        resp = await client.post("/api/test-mail", data="{}", headers={"Content-Type": "text/plain"})
        assert resp.status == 415
        resp = await client.get("/")
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
        assert (await client.get("/static/..%2fweb.py")).status == 404

    site(test)


def test_bad_settings_change_nothing(site, tmp_path):
    async def test(client, fake, form):
        for bad in ({"storage": "relative"}, {"storage": "/dev/null/x"}, {"storage": 5, "port": "x"}):
            await call(client, "PUT", "/api/config", form | bad, 400)
        await call(client, "PUT", "/api/config", {"smtp": 5}, 400)
        await call(client, "PUT", "/api/config", {"instances": [5]}, 400)
        assert not (tmp_path / "cfg" / "config.yaml").exists()

    site(test)


def test_a_login_can_be_added(site, monkeypatch):
    """Everything but the listed public routes is closed as soon as authenticate() says so."""

    async def nobody(request):
        return None

    async def test(client, fake, form):
        monkeypatch.setattr(auth, "authenticate", nobody)
        for route in client.app.router.routes():
            if route.method == "HEAD":
                continue
            path = route.resource.canonical
            url = path.replace("{name}", "app.js").replace("{instance}", "home")
            resp = await client.request(route.method, re.sub(r"\{id.*?\}+", "1", url), json={})
            assert (resp.status == 401) == (path not in auth.PUBLIC), path

    site(test)


def test_other_websites_cannot_pretend_to_be_us(site):
    async def test(client, fake, form):
        for host, status in (("evil.example", 403), ("evil.example:80", 403), ("[", 403), ("nas:8080", 200),
                             ("nas.local", 200), ("[::1]:80", 200), ("backup.example.com", 403)):  # fmt: skip
            assert (await client.get("/api/session", headers={"Host": host})).status == status, host
        assert (await client.get("/healthz", headers={"Host": "any.example"})).status == 200
        cfg = await call(client, "GET", "/api/config")
        await call(client, "PUT", "/api/config", cfg | {"hosts": ["Backup.example.com"]})
        assert (await client.get("/", headers={"Host": "backup.example.com"})).status == 200

    site(test)


JUNK = [None, True, -1, 1.5, 10**30, "", "x" * 5000, "a\x00b", "\ud800", "../../etc/passwd", "' OR 1=1 --",
        [], [[]], {}, {"a": {}}, [None], ["\n"]]  # fmt: skip


def test_no_input_causes_an_internal_error(site):
    """Every route gets nonsense in every place. It must be refused with a message, never crash or be saved."""

    async def test(client, fake, form):
        await set_up(client, fake, form, events=1)
        good = await call(client, "GET", "/api/config")
        fields = {"PUT /api/config": good, "POST /api/test-instance": good["instances"][0],
                  "POST /api/instances": good["instances"][0] | {"password": "secret"},
                  "POST /api/test-mail": {"smtp": good["smtp"], "to": "a@b.c"},
                  "POST /api/clips/delete": {"ids": [999], "instance": "x", "camera": "y"},
                  "POST /api/zip": {"ids": [999]}, }  # fmt: skip
        tried = 0
        for route in client.app.router.routes():
            path = route.resource.canonical
            if route.method == "HEAD":
                continue
            name = f"{route.method} {path}"
            body = fields.get(name, {})
            requests = []
            for junk in JUNK:
                text = str(junk).encode("utf-8", "replace").decode()
                url = path.split("{")[0] + (quote(text, safe="") + path.split("}")[-1] if "{" in path else "")
                if route.method == "GET":
                    keys = ("instance", "camera", "kind", "since", "until", "offset", "limit", "buckets", "download")
                    requests += [(url, {"params": {key: text}}) for key in keys]
                else:
                    requests += [(url, {"json": junk})] + [(url, {"json": body | {key: junk}}) for key in body]
            if route.method != "GET":
                requests += [(path, {"data": d, "headers": {"Content-Type": "application/json"}})
                             for d in (b"", b"{", b"\xff", b"[" * 100000, b'{"a":' * 5000)]  # fmt: skip
            for url, options in requests:
                resp = await client.request(route.method, url, **options)
                assert resp.status < 500, (name, url, options)
                tried += 1
        for query in ("since=nan", "until=inf", "since=-inf&until=inf", "since=1e300"):
            await call(client, "GET", "/api/timeline?" + query, status=400)
        assert tried > 1000

    site(test)


def test_a_weaker_check_needs_the_password_again(site):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        inst = (await call(client, "GET", "/api/config"))["instances"][0]
        logins = fake.logins
        for change in ({"tls": "skip"}, {"tls": "skip", "fingerprint": ""}):
            error = await call(client, "POST", "/api/test-instance", inst | change, 400)
            assert "enter the password again" in error["error"]
        # A form that lost the certificate must not make us trust just any.
        await fake.stop()
        await fake.start(*make_cert(tmp := Path(tempfile.mkdtemp()))[:2])
        shutil.rmtree(tmp)
        error = await call(client, "POST", "/api/test-instance", inst | {"fingerprint": ""}, 400)
        assert "certificate changed" in error["error"]
        assert fake.logins == logins

    site(test)


def test_a_console_that_was_saved_switched_off_gets_its_certificate(site):
    async def test(client, fake, form):
        form["instances"][0]["enabled"] = False
        await call(client, "PUT", "/api/config", form)
        cfg = await call(client, "GET", "/api/config")
        assert cfg["instances"][0]["fingerprint"] == ""
        cfg["instances"][0]["enabled"] = True
        await call(client, "PUT", "/api/config", cfg)
        assert len((await call(client, "GET", "/api/config"))["instances"][0]["fingerprint"]) == 64

    site(test)


def test_links_in_the_storage_lead_nowhere(site, tmp_path):
    async def test(client, fake, form):
        store = await set_up(client, fake, form, events=1)
        clip = (await call(client, "GET", "/api/clips"))["clips"][0]["id"]
        file = store.file(clip)
        file.unlink()
        file.symlink_to(tmp_path / "cfg" / "config.yaml")
        assert (await client.get(f"/api/clips/{clip}/video")).status == 404
        with zipfile.ZipFile(io.BytesIO(await (await client.get(await make_zip(client, [clip]))).read())) as archive:
            assert archive.namelist() == ["MISSING.txt"]

    site(test)


def test_a_console_is_checked_before_it_is_added(site):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        second = form["instances"][0] | {"name": "Office", "fingerprint": ""}
        for bad, message in (
            ({"password": "wrong"}, "wrong username or password"),
            ({"port": 1}, ": Connection refused"),
            ({"name": "Home"}, "unique"),
        ):
            assert message in (await call(client, "POST", "/api/instances", second | bad, 400))["error"]
        assert len((await call(client, "GET", "/api/config"))["instances"]) == 1
        assert await call(client, "POST", "/api/instances", second) == {"id": "office", "cameras": 2}
        cfg = await call(client, "GET", "/api/config")
        assert len(cfg["instances"][1]["fingerprint"]) == 64
        assert len(cfg["instances"][1]["known_cameras"]) == 2
        # Changing a connection is checked, too. Other settings can be saved while the console is away.
        fake.sessions.clear()
        await fake.stop()
        cfg["instances"][0]["retention_days"] = 5
        await call(client, "PUT", "/api/config", cfg)
        cfg["instances"][0] |= {"username": "other"}
        assert "Cannot reach" in (await call(client, "PUT", "/api/config", cfg, 400))["error"]

    site(test)


def test_saving_does_not_log_in_again_after_a_test(site):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        assert fake.logins == 2  # the test and the worker

    site(test)


def test_delete_a_console_while_it_downloads(site, tmp_path):
    async def test(client, fake, form):
        store = await set_up(client, fake, form)
        fake.deaf = True
        fake.export_delay = 60
        second = form["instances"][0] | {"name": "Office"}
        await call(client, "POST", "/api/instances", second)

        async def office():
            return (await call(client, "GET", "/api/status"))["instances"][1]

        while len((await office())["current"]) < 2:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.2)  # the live connection is up as well
        began = time.monotonic()
        await call(client, "DELETE", "/api/instances/office", {})
        assert time.monotonic() - began < 4
        assert [i["id"] for i in (await call(client, "GET", "/api/status"))["instances"]] == ["home"]
        assert "office" not in (tmp_path / "cfg" / "config.yaml").read_text().lower()
        assert store.stats("office") == {}
        assert not list((tmp_path / "videos").rglob("*.part"))
        await call(client, "DELETE", "/api/instances/home", {})
        status = await call(client, "GET", "/api/status")
        assert status["setup"] is False  # the recordings are still there and must stay reachable
        assert (await call(client, "GET", "/api/clips?instance=home"))["count"] == 3
        fake.deaf = False

    site(test)


def test_favorite_console(site):
    async def test(client, fake, form):
        async def shown():
            status = await call(client, "GET", "/api/status")
            return status["favorite"], [i["id"] for i in status["instances"]]

        await set_up(client, fake, form, events=0)
        assert await shown() == ("home", ["home"])
        await call(client, "POST", "/api/instances", form["instances"][0] | {"name": "Office"})
        assert await shown() == ("home", ["home", "office"])  # a new console does not take over
        cfg = await call(client, "GET", "/api/config")
        await call(client, "PUT", "/api/config", cfg | {"favorite": "office"})
        assert await shown() == ("office", ["office", "home"])
        await call(client, "DELETE", "/api/instances/office", {})
        assert await shown() == ("home", ["home"])
        assert (await call(client, "GET", "/api/config"))["favorite"] == "home"

    site(test)


def test_storage_problems_concern_only_their_console(site, tmp_path):
    async def test(client, fake, form):
        await set_up(client, fake, form)
        office = form["instances"][0] | {"name": "Office", "storage": str(tmp_path / "office")}
        await call(client, "POST", "/api/instances", office)

        async def consoles():
            return {i["id"]: i for i in (await call(client, "GET", "/api/status"))["instances"]}

        while (await consoles())["office"]["clips"].get("done", {}).get("count") != 3:
            await asyncio.sleep(0.05)
        assert len(list((tmp_path / "office" / "office").rglob("*.mp4"))) == 3
        (tmp_path / "office" / ".protect-remote").unlink()
        await call(client, "PUT", "/api/config", await call(client, "GET", "/api/config"))  # checks at once
        while not (found := await consoles())["office"]["problems"]:
            await asyncio.sleep(0.05)
        assert set(found["office"]["problems"]) == {"storage"}
        assert found["home"]["problems"] == {}
        assert found["office"]["storage"] == {"path": str(tmp_path / "office"), "space": None}
        assert found["home"]["storage"]["space"][1] > 0
        assert sum(c["size"] for c in (await call(client, "GET", "/api/usage/home"))["camera"]) == 3 * len(MP4)

    site(test)


def test_timeline(site):
    async def test(client, fake, form):
        await set_up(client, fake, form)  # one, two and three hours ago
        now = time.time()
        path = f"/api/timeline?instance=home&since={now - 9000}&until={now}&buckets=5"  # 30 minutes each
        found = await call(client, "GET", path)
        assert found["counts"] == [1, 0, 1, 0, 0]
        assert now - found["first"] == pytest.approx(3 * 3600, abs=60)  # also outside the range
        assert now - found["last"] == pytest.approx(3600, abs=60)
        assert (await call(client, "GET", "/api/timeline?instance=other"))["counts"] == []
        await call(client, "GET", "/api/timeline?buckets=x", status=400)

    site(test)
