#!/usr/bin/env python3
"""Test, version and build a release. See SKILL.md."""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import venv
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INIT, PYPROJECT, CHANGELOG = ROOT / "protect_remote/__init__.py", ROOT / "pyproject.toml", ROOT / "CHANGELOG.md"
COMPOSE = ROOT / "compose.yaml"  # names the image of exactly this release


def next_version(tags: list[str], today: date) -> str:
    """2026-12, then 2026-12a, 2026-12b, ..."""
    month = f"{today:%Y-%m}"
    used = [t[len(month) :] for t in tags if re.fullmatch(re.escape(month) + "[a-z]?", t)]
    if not used:
        return month
    last = max(used)
    if last == "z":
        sys.exit(f"No letters left for {month}")
    return month + (chr(ord(last) + 1) if last else "a")


def python_version(version: str) -> str:
    """Python packages need PEP 440 numbers: 2026-12 is 2026.12.0 and 2026-12b is 2026.12.2."""
    year, month, letter = re.fullmatch(r"(\d{4})-(\d\d)([a-z]?)", version).groups()
    return f"{year}.{int(month)}.{ord(letter) - 96 if letter else 0}"


def notes(text: str, title: str) -> str:
    """The changelog section with this title."""
    match = re.search(rf"^## {re.escape(title)}\b[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match[1].strip() if match else ""


def run(*cmd: object, **kw: object) -> str:
    done = subprocess.run([str(c) for c in cmd], cwd=ROOT, text=True, capture_output=True, **kw)
    if done.returncode:
        sys.exit(f"FAILED: {' '.join(map(str, cmd))}\n{done.stdout}{done.stderr}")
    return done.stdout.strip()


def check() -> None:
    """Lint, format and tests side by side; every failure is shown."""
    py = sys.executable
    commands = {
        "lint": [py, "-m", "ruff", "check", "."],
        "format": [py, "-m", "ruff", "format", "--check", "."],
    }
    for file in sorted((ROOT / "tests").glob("test_*.py")):  # independent of each other
        commands[file.stem] = [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", file]
    running = {
        name: subprocess.Popen(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for name, cmd in commands.items()
    }
    failed = []
    for name, process in running.items():
        output = process.communicate()[0].strip()
        print(f"{name}: {output.splitlines()[-1] if output else 'ok'}")
        if process.returncode:
            failed.append(f"--- {name} ---\n{output}")
    if failed:
        sys.exit("\n".join(failed))


def smoke_test(wheel: Path, version: str) -> None:
    """Install the wheel into an empty environment, start it and expect the web interface to answer."""
    with tempfile.TemporaryDirectory() as folder:
        venv.create(folder, with_pip=True)
        run(f"{folder}/bin/pip", "install", "-q", "--disable-pip-version-check", wheel)
        if (found := run(f"{folder}/bin/protect-remote", "--version", env={})) != version:
            sys.exit(f"FAILED: the installed package says it is {found}")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        config = Path(folder, "config.yaml")
        config.write_text(f"host: 127.0.0.1\nport: {port}\n")
        server = subprocess.Popen([f"{folder}/bin/protect-remote", "-c", config], cwd=folder)
        try:
            for path in ("healthz", "", "static/app.js", "static/style.css", "static/icon.svg"):
                for attempt in range(50):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/{path}", timeout=5).read()
                        break
                    except urllib.error.HTTPError as err:
                        sys.exit(f"FAILED: /{path} answers {err}")
                    except OSError:
                        if attempt == 49 or server.poll() is not None:
                            sys.exit("FAILED: the installed package does not start")
                        time.sleep(0.2)
        finally:
            server.terminate()
            server.wait(10)
    print("installed package: starts and answers")


def build() -> None:
    if run("git", "status", "--porcelain"):
        sys.exit("Commit or stash your changes first")
    if (branch := run("git", "branch", "--show-current")) != "main":
        sys.exit(f"Releases are built from main, not {branch}")
    changelog = CHANGELOG.read_text()
    if not notes(changelog, "Unreleased"):
        sys.exit("CHANGELOG.md has nothing under '## Unreleased'")
    version = next_version(run("git", "tag").split(), date.today())
    print(f"Building {version}")
    check()

    files = (INIT, PYPROJECT, CHANGELOG, COMPOSE)
    before = {file: file.read_text() for file in files}
    try:
        INIT.write_text(re.sub(r'__version__ = ".*"', f'__version__ = "{version}"', before[INIT]))
        PYPROJECT.write_text(
            re.sub(r'^version = ".*"', f'version = "{python_version(version)}"', before[PYPROJECT], flags=re.M)
        )
        COMPOSE.write_text(re.sub(r"(image: \S+:)\S+", rf"\g<1>{version}", before[COMPOSE]))
        CHANGELOG.write_text(changelog.replace("## Unreleased", f"## Unreleased\n\n## {version}", 1))
        shutil.rmtree(ROOT / "dist", ignore_errors=True)
        shutil.rmtree(ROOT / "build", ignore_errors=True)  # stale files would end up in the wheel
        run(sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", "-w", "dist", ".")
        (wheel,) = (ROOT / "dist").glob("*.whl")
        smoke_test(wheel, version)
        run("git", "commit", "-qm", f"Release {version}", *files)
    except BaseException:
        for file, text in before.items():
            file.write_text(text)
        raise
    run("git", "tag", "-a", version, "-m", f"Release {version}")
    print(
        f"Built {wheel.relative_to(ROOT)} and tagged {version}.\nTo publish: git push --atomic origin main {version}"
    )


def main() -> None:
    match sys.argv[1:]:
        case ["next"]:
            print(next_version(run("git", "tag").split(), date.today()))
        case ["check"]:
            check()
        case ["build"]:
            build()
        case ["notes", version]:
            print(notes(CHANGELOG.read_text(), version))
        case _:
            sys.exit("Usage: release.py next | check | build | notes VERSION")


if __name__ == "__main__":
    main()
