#!/usr/bin/env python3
"""Compare everything this project relies on with what is current. Changes nothing. See SKILL.md."""

from __future__ import annotations

import ast
import difflib
import json
import re
import sys
import tomllib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[3]
REVIEWED = json.loads(Path(__file__).with_name("reviewed.json").read_text())

# The parts of uiprotect that protect.py follows. Everything else there is about devices we do not use.
WATCHED = {
    "api.py": [
        "private_api_path", "private_ws_path", "authenticate", "_update_last_token_cookie", "request",
        "get_events_raw", "_get_event_paginate", "get_camera_video",
    ],
    "data/types.py": ["EventType", "SmartDetectObjectType", "SmartDetectAudioType"],
    "data/websocket.py": [
        "_PACKET_STRUCT", "WSPacketFrameHeader", "WSJSONPacketFrame", "BaseWSPacketFrame", "WSPacket",
    ],
}  # fmt: skip


def fetch(url: str) -> tuple[str, str]:
    """The final address after redirects, and the content."""
    request = urllib.request.Request(url, headers={"User-Agent": "dependency-check"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=30) as resp:  # noqa: S310
        return resp.url, resp.read().decode()


def latest_release(repo: str) -> str:
    return fetch(f"https://github.com/{repo}/releases/latest")[0].rsplit("/", 1)[1].removeprefix("v")


# --- private API, seen through uiprotect ---


def pieces(source: str, names: list[str]) -> dict[str, str]:
    """The code of the named functions, classes and constants, without comments and docstrings."""
    found = {}
    for node in ast.walk(ast.parse(source)):
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        name = getattr(node, "name", None) or getattr(targets[0], "id", None)
        if name not in names or name in found or not isinstance(node, ast.stmt):
            continue
        for part in ast.walk(node):
            if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and ast.get_docstring(part):
                part.body = part.body[1:] or [ast.Pass()]
        found[name] = ast.unparse(node)
    return found


def api_diff(old: str, new: str) -> tuple[list[str], list[str]]:
    """What changed between two versions, and which parts can no longer be found in the new one."""

    def load(version: str, file: str) -> dict[str, str]:
        base = "https://raw.githubusercontent.com/uilibs/uiprotect"
        return pieces(fetch(f"{base}/v{version}/src/uiprotect/{file}")[1], WATCHED[file])

    diff, missing = [], []
    for file, names in WATCHED.items():
        before, after = load(old, file), load(new, file)
        missing += [f"{file}: {name}" for name in names if name not in after]
        for name in names:
            a, b = before.get(name, "").splitlines(), after.get(name, "").splitlines()
            diff += difflib.unified_diff(a, b, f"{old} {file} {name}", f"{new} {file} {name}", lineterm="")
    return diff, missing


def check_private_api() -> list[str]:
    old, new = REVIEWED["uiprotect"], latest_release("uilibs/uiprotect")
    diff, missing = api_diff(old, new)
    out = [f"! {name} not found in uiprotect {new}: find where it went and update WATCHED" for name in missing]
    if diff:
        out.append(f"! uiprotect {old} -> {new}: {len(diff)} changed lines matter to us, see: dependencies.py api")
    elif old != new:
        out.append(f"! uiprotect {old} -> {new}: nothing we use has changed, note {new} in reviewed.json")
    return out or [f"  uiprotect {new} is reviewed"]


def check_official_api() -> list[str]:
    """Once it can list events and export video, we no longer need the private API."""
    old = REVIEWED["official_api"]
    new = re.search(r"/v([\d.]+)/", fetch("https://developer.ui.com/protect")[0])[1]
    paths = json.loads(fetch(f"https://developer.ui.com/protect/v{new}/openapi.json")[1])["paths"]
    useful = [p for p in paths if re.search("event|export|record|video|clip", p) and p != "/v1/subscribe/events"]
    out = [f"! official API {new} has {path}: could it replace the private API?" for path in useful]
    if old != new:
        out.append(f"! official API {old} -> {new}: note it in reviewed.json")
    return out or [f"  official API {new} still cannot list events or export video"]


# --- packages, image, actions ---


def fixed_in(vulnerabilities: list[dict]) -> str:
    """The oldest version without these known vulnerabilities, "?" if one is not fixed, "" if there are none."""
    open_ones = [v["fixed_in"] for v in vulnerabilities if not v.get("withdrawn")]
    if not all(open_ones):
        return "?"
    return str(max((min(map(Version, fixes)) for fixes in open_ones), default=""))


def pypi(name: str, version: str = "") -> dict:
    return json.loads(fetch("https://pypi.org/pypi/" + "/".join(filter(None, [name, version, "json"])))[1])


def check_requirement(text: str) -> list[str]:
    """Does our range admit the newest version, and no version with known vulnerabilities at its lower end?"""
    req, out = Requirement(text), []
    package = pypi(req.name)
    latest = package["info"]["version"]
    if not req.specifier.contains(latest):
        out.append(f"! {text}: {latest} is out and excluded")
    allowed = [v for v, files in package["releases"].items() if files and req.specifier.contains(v)]
    lowest = min(allowed, key=Version, default="")
    if lowest and (fix := fixed_in(pypi(req.name, lowest)["vulnerabilities"])):
        out.append(f"! {text}: allows versions with known vulnerabilities, fixed in {fix}")
    return out or [f"  {text}: newest is {latest}"]


def check_installed(name: str, version: str) -> list[str]:
    """Packages in this environment, including those that others bring along."""
    out, latest = [], pypi(name)["info"]["version"]
    if fix := fixed_in(pypi(name, version)["vulnerabilities"]):
        out.append(f"! {name} {version} is installed and has known vulnerabilities, fixed in {fix}")
    if Version(latest) > Version(version):
        out.append(f"! {name} {version} is installed, {latest} is out")
    return out


def check_python() -> list[str]:
    minor = int(re.search(r"^FROM python:3\.(\d+)-slim", (ROOT / "Dockerfile").read_text(), re.M)[1])
    try:
        fetch(f"https://hub.docker.com/v2/repositories/library/python/tags/3.{minor + 1}-slim")
    except urllib.error.HTTPError as err:
        if err.code != 404:
            raise
        return [f"  python:3.{minor}-slim is the newest"]
    return [f"! python:3.{minor}-slim: 3.{minor + 1} is out (Dockerfile and the matrix in ci.yml)"]


def check_action(name: str, used: str) -> list[str]:
    latest = latest_release(name)
    return [f"! {name}@v{used}: {latest} is out" if latest.split(".")[0] != used else f"  {name}@v{used}: {latest}"]


def check() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    direct = project["project"]["dependencies"] + project["project"]["optional-dependencies"]["dev"]
    workflows = "".join(f.read_text() for f in (ROOT / ".github/workflows").glob("*.yml"))
    actions = sorted(set(re.findall(r"uses: ([\w-]+/[\w-]+)@[0-9a-f]{40} # v(\d+)", workflows)))
    installed = sorted({(d.name, d.version) for d in distributions() if d.name != project["project"]["name"]})
    jobs = {
        "UniFi Protect": [(check_private_api,), (check_official_api,)],
        "Python packages": [(check_requirement, r) for r in direct + project["build-system"]["requires"]],
        "Installed here": [(check_installed, *i) for i in installed],
        "Image and workflows": [(check_python,), *((check_action, *a) for a in actions)],
    }
    findings = failures = 0
    with ThreadPoolExecutor(8) as pool:
        running = {title: [(job, pool.submit(*job)) for job in group] for title, group in jobs.items()}
        for title, group in running.items():
            print(title)
            lines = []
            for job, future in group:
                try:
                    lines += future.result()
                except Exception as err:  # one source that is down must not hide the others, nor look fine
                    failures += 1
                    lines.append(f"? {' '.join([job[0].__name__, *job[1:]])}: not checked, {err!r}")
            findings += sum(line.startswith("!") for line in lines)
            print("\n".join(lines or ["  all current, no known vulnerabilities"]))
    print(f"\n{findings} to look at (!), {failures} not checked (?)")
    sys.exit(1 if failures else 0)


def main() -> None:
    match sys.argv[1:]:
        case ["check"]:
            check()
        case ["api", *versions] if len(versions) <= 2:
            old = versions[0] if versions else REVIEWED["uiprotect"]
            new = versions[1] if len(versions) > 1 else latest_release("uilibs/uiprotect")
            diff, missing = api_diff(old, new)
            print("\n".join(diff + [f"NOT FOUND: {m}" for m in missing]) or f"{old} -> {new}: nothing we use changed")
        case _:
            sys.exit("Usage: dependencies.py check | api [OLD [NEW]]")


if __name__ == "__main__":
    main()
