import io
import zipfile

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer
from conftest import until
from fake_protect import MP4

from protect_remote import auth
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
        assert status["instances"][0]["online"] is True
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


def test_zip_of_selection_and_of_everything(site):
    async def test(client, fake, form):
        store = await set_up(client, fake, form)
        ids = [c["id"] for c in (await call(client, "GET", "/api/clips"))["clips"]]
        resp = await client.get(f"/api/zip?ids={ids[0]},{ids[1]}")
        with zipfile.ZipFile(io.BytesIO(await resp.read())) as archive:
            assert archive.testzip() is None
            assert len(archive.namelist()) == 2
            assert archive.read(archive.namelist()[0]) == MP4
        store.file(ids[0]).unlink()
        resp = await client.get("/api/zip")
        with zipfile.ZipFile(io.BytesIO(await resp.read())) as archive:
            assert sorted(archive.namelist())[0] == "MISSING.txt"
            assert len(archive.namelist()) == 3
        assert (await client.get("/api/zip?ids=999")).status == 404
        assert (await client.get("/api/zip?ids=1;drop")).status == 400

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
            resp = await client.request(route.method, path.replace("{id}", "1").replace("{name}", "app.js"), json={})
            assert (resp.status == 401) == (path not in auth.PUBLIC), path

    site(test)
