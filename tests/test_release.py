import importlib.util
import re
from datetime import date
from pathlib import Path

import pytest

from protect_remote import __version__

PATH = Path(__file__).parent.parent / ".claude/skills/release/release.py"
spec = importlib.util.spec_from_file_location("release", PATH)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ([], "2026-12"),
        (["2026-11", "2026-11a", "v1", "2026-12-beta"], "2026-12"),
        (["2026-12"], "2026-12a"),
        (["2026-12b", "2026-12", "2026-12a"], "2026-12c"),
    ],
)
def test_next_version(tags, expected):
    assert release.next_version(tags, date(2026, 12, 24)) == expected


def test_alphabet_ends():
    with pytest.raises(SystemExit):
        release.next_version(["2026-12z"], date(2026, 12, 24))


def test_python_version():
    assert [release.python_version(v) for v in ("2026-12", "2026-12a", "2027-01c")] == [
        "2026.12.0", "2026.12.1", "2027.1.3",
    ]  # fmt: skip


def test_notes():
    text = "# Changelog\n\n## Unreleased\n\n## 2026-12a\n\n- Two\n\n## 2026-12\n\n- One\n"
    assert release.notes(text, "Unreleased") == ""
    assert release.notes(text, "2026-12a") == "- Two"
    assert release.notes(text, "2026-12") == "- One"


def test_compose_uses_the_image_of_this_version():
    assert re.search(r"image: \S+:(\S+)", release.COMPOSE.read_text())[1] == __version__
