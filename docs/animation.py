#!/usr/bin/env python3
"""Render docs/animation.webp for the README: the real interface with made-up recordings. See animation.md.

Needs Chrome, Chromium, Edge or Brave, which runs invisibly with an empty profile. Nothing else is installed.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import shutil
import struct
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from fake_protect import FakeProtect, make_cert  # noqa: E402

from protect_remote import store as store_module  # noqa: E402
from protect_remote.service import Service  # noqa: E402
from protect_remote.web import create_app  # noqa: E402

OUT = Path(__file__).with_suffix(".webp")
WIDTH, HEIGHT = 1200, 780
MAX_SIZE = 3_000_000  # bytes, or the README loads slowly
MAX_SECONDS = 30
BROWSERS = [
    os.environ.get("BROWSER", ""), "google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser",
    *(f"/Applications/{n}.app/Contents/MacOS/{n}" for n in ("Google Chrome", "Chromium", "Microsoft Edge",
                                                             "Brave Browser")),
]  # fmt: skip
CONSOLES = {
    "Home": {"Front Door": 5, "Driveway": 4, "Garden": 2, "Garage": 1},
    "Office": {"Reception": 4, "Warehouse": 3, "Parking": 2},
}
EVENTS = [("motion", (), 5), ("smartDetectZone", ("person",), 4), ("smartDetectZone", ("vehicle",), 3),
          ("smartDetectZone", ("animal",), 1), ("ring", (), 1)]  # fmt: skip

# The mouse pointer and the line that explains each step. Popovers, because only those can be above the player.
OVERLAY = """
(() => {
  const add = (html, css) => {
    const el = document.createElement("div");
    el.popover = "manual";
    el.append(html);
    Object.assign(el.style, { position: "fixed", inset: "auto", margin: 0, border: 0, padding: 0, background: "none",
      pointerEvents: "none", overflow: "visible" }, css);
    document.body.append(el);
    return el;
  };
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  for (const [k, v] of Object.entries({ width: 26, height: 30, viewBox: "0 0 26 30" })) svg.setAttribute(k, v);
  for (const [k, v] of Object.entries({ d: "M2 2v21l5.500-5 3.500 8 4-1.700-3.500-7.800H19z", fill: "#111",
    stroke: "#fff", "stroke-width": 2, "stroke-linejoin": "round" })) path.setAttribute(k, v);
  svg.append(path);
  const line = add("", { left: 0, right: 0, bottom: 0, width: "100%", height: "46px", background: "#14171c",
    color: "#fff", font: "500 18px/46px system-ui", textAlign: "center" });
  const pointer = add(svg, { left: 0, top: 0 });
  window.film = {
    raise() {
      for (const el of [line, pointer]) {
        if (el.matches(":popover-open")) el.hidePopover();
        el.showPopover();
      }
    },
    say(text) { line.textContent = text; },
    move(x, y) { pointer.style.left = x - 2 + "px"; pointer.style.top = y - 2 + "px"; },
  };
  film.raise();
})()
"""

# A few seconds of a driveway at dusk with a car arriving, recorded from a canvas.
SCENE = """
(async () => {
  const c = Object.assign(document.createElement("canvas"), { width: 960, height: 540 }), g = c.getContext("2d");
  const box = (color, x, y, w, h) => { g.fillStyle = color; g.fillRect(x, y, w, h); };
  const disc = (color, x, y, r) => { g.fillStyle = color; g.beginPath(); g.arc(x, y, r, 0, 7); g.fill(); };
  const draw = (s) => {
    const sky = g.createLinearGradient(0, 0, 0, 300);
    sky.addColorStop(0, "#27406b"); sky.addColorStop(1, "#d98b5f");
    box(sky, 0, 0, 960, 300); box("#3d5240", 0, 290, 960, 250); box("#5b5f66", 0, 380, 960, 110);
    box("#e8dcc8", 560, 130, 300, 190); box("#7b3f35", 540, 100, 340, 36); box("#6a4a33", 690, 220, 60, 100);
    box("#ffe29a", 595, 175, 60, 50); box("#ffe29a", 785, 175, 50, 50);
    for (const x of [90, 200, 400]) { box("#4a3527", x, 230, 14, 80); disc("#2f4a35", x + 7, 200, 48); }
    const x = Math.min(330, -260 + s * 200);
    box("#b8323a", x, 392, 230, 48); box("#b8323a", x + 45, 355, 130, 40);
    box("#cfe3ee", x + 55, 362, 50, 30); box("#cfe3ee", x + 112, 362, 52, 30);
    for (const w of [50, 180]) { disc("#15171a", x + w, 442, 22); }
  };
  draw(0);
  const type = ["video/mp4;codecs=avc1", "video/mp4"].find((t) => MediaRecorder.isTypeSupported(t));
  if (!type) return "";
  const recorder = new MediaRecorder(c.captureStream(25), { mimeType: type, videoBitsPerSecond: 1500000 });
  const parts = [];
  recorder.ondataavailable = (e) => parts.push(e.data);
  const stopped = new Promise((r) => (recorder.onstop = r));
  recorder.start();
  const began = performance.now();
  await new Promise((r) => { const timer = setInterval(() => {
    const s = (performance.now() - began) / 1000; draw(s); if (s > 6) { clearInterval(timer); r(); } }, 40); });
  recorder.stop();
  await stopped;
  const bytes = new Uint8Array(await new Blob(parts).arrayBuffer());
  let text = "";
  for (let i = 0; i < bytes.length; i += 32768) text += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return btoa(text);
})()
"""


def animated_webp(frames: list[tuple[tuple[int, int, int, int], int, bytes]]) -> bytes:
    """Join WebP pictures, each with its place on the canvas and its time in ms, into one endless animation."""
    u24 = lambda n: struct.pack("<I", n)[:3]  # noqa: E731

    def chunk(kind: bytes, body: bytes) -> bytes:
        return kind + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)

    body = chunk(b"VP8X", b"\x02\0\0\0" + u24(WIDTH - 1) + u24(HEIGHT - 1)) + chunk(b"ANIM", b"\xff\xff\xff\xff\0\0")
    for (x, y, w, h), ms, data in frames:
        pos, picture = 12, b""
        while pos < len(data):
            kind, size = data[pos : pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
            if kind in (b"VP8 ", b"VP8L"):
                picture += chunk(kind, data[pos + 8 : pos + 8 + size])
            pos += 8 + size + size % 2
        body += chunk(b"ANMF", u24(x // 2) + u24(y // 2) + u24(w - 1) + u24(h - 1) + u24(ms) + b"\x02" + picture)
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


class Film:
    """Controls the browser and collects frames."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws, self.calls = ws, 0
        self.frames: list[tuple[tuple[int, int, int, int], int, bytes]] = []
        self.x, self.y = WIDTH * 0.55, HEIGHT * 0.6

    async def call(self, method: str, **params: object) -> dict:
        self.calls += 1
        await self.ws.send_json({"id": self.calls, "method": method, "params": params})
        while True:
            answer = await self.ws.receive_json(timeout=60)
            if answer.get("id") == self.calls:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error']}")
                return answer["result"]

    async def js(self, code: str) -> object:
        done = await self.call("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in done:
            raise RuntimeError(f"{done['exceptionDetails']}\nin {code[:200]}")
        return done["result"].get("value")

    async def wait(self, condition: str) -> None:
        end = time.monotonic() + 10
        while not await self.js(f"!!({condition})"):
            if time.monotonic() > end:
                page = await self.js("location.href + ' ' + document.body.innerText.slice(0, 600)")
                raise RuntimeError(f"Never happened: {condition}\nThe page shows: {page}")
            await asyncio.sleep(0.05)

    async def shot(self, ms: int, area: tuple[float, float, float, float] = (0, 0, WIDTH, HEIGHT)) -> None:
        """One frame. Only `area` (left, top, right, bottom) is stored, which keeps the file small."""
        x, y = max(0, int(area[0]) // 2 * 2), max(0, int(area[1]) // 2 * 2)
        w, h = min(WIDTH, int(area[2]) + 1) - x, min(HEIGHT, int(area[3]) + 1) - y
        clip = {"x": x, "y": y, "width": w, "height": h, "scale": 1}
        found = await self.call("Page.captureScreenshot", format="webp", quality=88, clip=clip)
        self.frames.append(((x, y, w, h), ms, base64.b64decode(found["data"])))

    async def mouse(self, kind: str, x: float, y: float) -> None:
        pressed = 0 if kind == "mouseReleased" else 1
        button = "none" if kind == "mouseMoved" and not self.dragging else "left"
        await self.call(
            "Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, clickCount=1,
            buttons=pressed if button == "left" else 0,
        )  # fmt: skip

    dragging = False

    async def rect(self, target: str) -> dict:
        """`target` is a JavaScript expression for an element."""
        found = await self.js(f"(({{left, top, width, height}}) => ({{left, top, width, height}}))"
                              f"({target}.getBoundingClientRect())")  # fmt: skip
        return found

    async def go(self, x: float, y: float) -> None:
        """Move the pointer, slower at both ends like a hand."""
        x0, y0, steps = self.x, self.y, 9
        for i in range(1, steps + 1):
            part = i / steps
            part = part * part * (3 - 2 * part)
            nx, ny = x0 + (x - x0) * part, y0 + (y - y0) * part
            await self.js(f"film.move({nx}, {ny})")
            await self.shot(
                45, (min(self.x, nx) - 6, min(self.y, ny) - 6, max(self.x, nx) + 30, max(self.y, ny) + 34)
            )
            self.x, self.y = nx, ny
        await self.mouse("mouseMoved", x, y)

    async def click(self, target: str, then: str = "true") -> None:
        r = await self.rect(target)
        await self.go(r["left"] + min(r["width"] / 2, 120), r["top"] + r["height"] / 2)
        await self.shot(160)
        await self.mouse("mousePressed", self.x, self.y)
        await self.mouse("mouseReleased", self.x, self.y)
        await self.wait(then)
        await asyncio.sleep(0.5)
        await self.js("film.raise()")

    async def drag(self, target: str, area: str, start: float, end: float) -> None:
        r, card = await self.rect(target), await self.rect(area)
        around = (card["left"], card["top"], card["left"] + card["width"], card["top"] + card["height"])
        await self.go(r["left"] + r["width"] * start, r["top"] + r["height"] / 2)
        await self.mouse("mousePressed", self.x, self.y)
        self.dragging = True
        for i in range(1, 15):
            self.x = r["left"] + r["width"] * (start + (end - start) * i / 14)
            await self.mouse("mouseMoved", self.x, self.y)
            await self.js(f"film.move({self.x}, {self.y})")
            await self.shot(60, around)
        self.dragging = False
        await self.mouse("mouseReleased", self.x, self.y)
        await asyncio.sleep(0.6)

    async def say(self, text: str) -> None:
        await self.js(f"film.say({json.dumps(text)})")


async def story(film: Film) -> None:
    """What the animation shows. Keep it in step with animation.md."""
    button = lambda text: f"[...document.querySelectorAll('main button')].find(b => b.textContent.includes('{text}'))"  # noqa: E731
    await film.say("All recordings of a console on a timeline")
    await film.shot(2200)
    await film.say("Drag to choose a period")
    await film.shot(300)
    await film.drag("document.querySelector('.strip')", "document.querySelector('.timeline')", 0.60, 0.74)
    await film.shot(1500)
    await film.say("Click a recording to watch or download it")
    await film.shot(500)
    await film.click("document.querySelectorAll('.clip .play')[1]", "document.querySelector('video').readyState > 2")
    began = time.monotonic()
    dialog = await film.rect("document.querySelector('dialog')")
    await film.shot(200)
    while (now := time.monotonic()) - began < 2.6:
        await film.shot(0, (dialog["left"], dialog["top"], WIDTH, dialog["top"] + dialog["height"]))
        area, _, data = film.frames.pop()
        await asyncio.sleep(max(0, 0.15 - (time.monotonic() - now)))
        film.frames.append((area, round(1000 * (time.monotonic() - now)), data))
    await film.js("document.querySelector('video').pause()")
    await film.click("document.getElementById('p-close')", "!document.querySelector('dialog').open")
    await film.say("Switch between consoles with one click")
    await film.shot(300)
    await film.click(
        "document.querySelectorAll('.consoles button')[1]", "document.querySelectorAll('.clip').length > 5"
    )
    await film.shot(1700)
    await film.say("The status shows the connection and the storage of each console")
    await film.click("document.querySelector('nav a[href=\"#/status\"]')", "document.querySelector('.ring circle')")
    await film.shot(2200)
    await film.say("See what takes up the space, by camera or by event")
    await film.click(button("By event"))
    await film.shot(2000)
    await film.say("Every console has its own cameras, events, storage and alerts")
    await film.click(
        "document.querySelector('nav a[href=\"#/settings\"]')", "document.querySelector('details.console')"
    )
    await film.shot(700)  # the whole new page, because moving the pointer stores only its surroundings
    await film.click(
        "document.querySelector('details.console summary .name')", "document.querySelector('details[open]')"
    )
    await film.shot(1900)
    await film.click(button("Storage"))
    await film.shot(1900)


async def fake_console(folder: Path, name: str, cameras: dict[str, int], video: bytes) -> FakeProtect:
    fake, dice = FakeProtect(), random.Random(name)  # noqa: S311 - always the same recordings
    fake.video = video
    fake.cameras = [fake.camera(f"cam{i}", camera) for i, camera in enumerate(cameras)]
    for _ in range(170):
        ago = dice.uniform(0.003, 7) * 86400
        hour = time.localtime(time.time() - ago).tm_hour
        if dice.random() > (1 if 7 <= hour <= 20 else 0.15):  # nights are quiet
            continue
        camera = dice.choices(range(len(cameras)), list(cameras.values()))[0]
        kind, smart, _ = dice.choices(EVENTS, [e[2] for e in EVENTS])[0]
        # Not much longer than SCENE, or every recording would be marked as incomplete.
        fake.add_event(f"cam{camera}", kind, ago, dice.uniform(10, 10.8), smart)
    folder.mkdir()
    cert, key, _ = make_cert(folder)
    await fake.start(cert, key)
    return fake


async def main() -> None:
    browser = next((found for name in BROWSERS if name and (found := shutil.which(name))), None)
    if not browser:
        sys.exit("No Chrome, Chromium, Edge or Brave found. Set BROWSER to its program file.")
    # The size of the disk of whoever renders this is nobody's business.
    disk = SimpleNamespace(total=4 * 10**12, used=14 * 10**11, free=26 * 10**11)
    store_module.shutil = SimpleNamespace(disk_usage=lambda _: disk)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        folder = Path(name).resolve()
        process = await asyncio.create_subprocess_exec(
            browser, "--headless=new", f"--user-data-dir={folder / 'profile'}", "--remote-debugging-port=0",
            "--no-first-run", "--hide-scrollbars", "--lang=en-GB", "--accept-lang=en-GB", "--mute-audio",
            "--autoplay-policy=no-user-gesture-required", "about:blank",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            await record(folder, folder / "profile" / "DevToolsActivePort")
        finally:
            process.terminate()
            await process.wait()


async def record(folder: Path, port_file: Path) -> None:
    for _ in range(200):
        if port_file.exists() and port_file.read_text().strip():
            break
        await asyncio.sleep(0.1)
    base = f"http://127.0.0.1:{port_file.read_text().split()[0]}"
    async with aiohttp.ClientSession() as http:
        async with http.put(f"{base}/json/new?about:blank") as resp:
            address = (await resp.json(content_type=None))["webSocketDebuggerUrl"]
        async with http.ws_connect(address, max_msg_size=0) as ws:
            film = Film(ws)
            await film.call("Page.enable")
            await film.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT, deviceScaleFactor=1,
                            mobile=False)  # fmt: skip
            await film.call("Emulation.setEmulatedMedia", features=[
                {"name": "prefers-color-scheme", "value": "light"},
                {"name": "prefers-reduced-motion", "value": "reduce"},
            ])  # fmt: skip
            video = base64.b64decode(str(await film.js(SCENE)))
            if not video:
                sys.exit("This browser cannot record MP4 video. Try another one.")
            fakes = {n: await fake_console(folder / n, n, cams, video) for n, cams in CONSOLES.items()}
            config = {"host": "127.0.0.1", "storage": f"{folder}/backup", "instances": [
                {"name": n, "host": "127.0.0.1", "port": f.port, "username": "backup", "password": "secret",
                 "tls": "skip", "pause_seconds": 0, "parallel_downloads": 16, "max_mbit": 0,
                 "storage": f"{folder}/{n.lower()}-backup" if n != "Home" else ""} for n, f in fakes.items()
            ]}  # fmt: skip
            (folder / "app").mkdir()
            (folder / "app" / "config.yaml").write_text(json.dumps(config))  # JSON is YAML, too
            service = Service(folder / "app" / "config.yaml")
            runner = web.AppRunner(create_app(service), shutdown_timeout=0.1)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            try:
                while any(
                    service.store.stats(n.lower()).get("done", {}).get("count") != len(f.events)
                    for n, f in fakes.items()
                ):
                    await asyncio.sleep(0.2)
                # Show addresses and folders as they would be, not those of this computer.
                await film.call("Page.addScriptToEvaluateOnNewDocument", source=(
                    "Response.prototype.json = async function () { return JSON.parse((await this.text())"
                    f".replaceAll({json.dumps(str(folder))}, '').replaceAll('127.0.0.1', '192.168.1.1')); }}"
                ))  # fmt: skip
                await film.call("Page.navigate", url=f"http://127.0.0.1:{runner.addresses[0][1]}/")
                await film.wait("document.querySelectorAll('.clip').length > 5")
                await film.js(OVERLAY)
                await film.js(f"film.move({film.x}, {film.y})")
                await story(film)
            finally:
                await runner.cleanup()
                for fake in fakes.values():
                    await fake.stop()
    data, seconds = animated_webp(film.frames), sum(f[1] for f in film.frames) / 1000
    if len(data) > MAX_SIZE or seconds > MAX_SECONDS:
        sys.exit(f"Too big: {len(data) / 1e6:.1f} MB, {seconds:.0f} s. Shorten the story.")
    OUT.write_bytes(data)
    print(f"{OUT.relative_to(ROOT)}: {len(film.frames)} frames, {seconds:.0f} s, {len(data) / 1e6:.1f} MB")


if __name__ == "__main__":
    asyncio.run(main())
