"""The rules of docs/interface.md that a machine can check."""

import re
from pathlib import Path

from protect_remote.alerts import TITLES
from protect_remote.config import ALERT_KINDS, Alerts

STATIC = Path(__file__).parent.parent / "protect_remote" / "static"
SCRIPTS = {f.name: f.read_text("utf-8") for f in STATIC.glob("*.js")}
UNITLESS = {"port", "parallel_downloads"}


def test_number_fields_have_their_unit_behind_the_field():
    fields = re.findall(r'\bfield\([\w.]+, "(\w+)", t\("([^"]+)"\)(.*)', SCRIPTS["settings.js"])
    assert len(fields) > 15  # the pattern still matches the code
    for key, label, rest in fields:
        assert "," not in label, f"{key}: the unit belongs behind the field, not in the name"
        if 'type: "number"' in rest and key not in UNITLESS:
            assert "unit:" in rest, f"{key}: a number needs a unit"


def test_inputs_are_labelled_lines():
    """Fields come from field() or line(), so everything stays on one grid."""
    found = re.findall(r'className: "field[" ]', "".join(SCRIPTS.values()))
    assert len(found) == 1, "build settings with field() or line()"


def test_no_colors_or_styles_in_scripts():
    for name, text in SCRIPTS.items():
        assert not re.search(r"""["'`]#[0-9a-fA-F]{3,8}["'`]|\brgba?\(|\bhsla?\(""", text), name
        for style in re.findall(r"\bstyle: (.{0,12})", text):
            assert re.match(r"`(width|left|--level): ", style), f"{name}: {style}"
        assert set(re.findall(r"\.style\.(\w+)", text)) <= {"left", "width", "setProperty"}, name
        assert set(re.findall(r"setProperty\((.{9})", text)) <= {'"--ratio"'}, name


def test_no_html_from_strings():
    for name, text in SCRIPTS.items():
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", text), name


def test_every_alert_can_be_chosen_and_is_on():
    assert Alerts().send == ALERT_KINDS
    assert set(TITLES) == set(ALERT_KINDS)
    assert set(re.findall(r'\balert\("(\w+)"', SCRIPTS["settings.js"])) == set(ALERT_KINDS)
    names = re.search(r"const problemName = .*", SCRIPTS["app.js"])[0]
    assert set(re.findall(r"(\w+): t\(", names)) == set(ALERT_KINDS)
