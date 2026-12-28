"""Every text a user can see must be translated, and the catalog must not collect dead entries."""

import ast
import re
from pathlib import Path

import pytest

from protect_remote.i18n import catalog, msg, translate

ROOT = Path(__file__).parent.parent / "protect_remote"
MESSAGES = {"msg", "_failed", "tr"}  # their first text is the key
ERRORS = {
    "BadInput",
    "ConfigError",
    "StorageError",
    "ProtectError",
    "Offline",
    "NoAnswer",
    "AuthError",
    "UnknownHost",
}

# Written by the system or put together elsewhere.
OTHER = {
    "instance {}", "never", "timeout", "Connection refused", "No route to host", "Network is unreachable",
    "Name or service not known",
}  # fmt: skip


def shape(text):
    return re.sub(r"\{\w*\}", "{}", text)


def literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def server_texts():
    for file in ROOT.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ERRORS | MESSAGES:
                for arg in node.args[:2]:
                    if text := literal(arg):
                        yield text
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "__init__":
                yield from filter(None, map(literal, node.args))
    # Mails and problems are put together from pieces.
    tree = ast.parse((ROOT / "alerts.py").read_text("utf-8"))
    nested = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    nested |= {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # docstrings
    for node in ast.walk(tree):
        if id(node) not in nested and re.match(r"[A-Z].* ", literal(node) or ""):
            yield literal(node)


def page_texts():
    for file in (ROOT / "static").glob("*.js"):
        call = r'\bt\("((?:[^"\\]|\\.)*)"(?: \+\s*"((?:[^"\\]|\\.)*)")?'
        for first, second in re.findall(call, file.read_text("utf-8")):
            yield first + second
    yield from re.findall(r"data-t(?: hidden)?>([^<]+)<", (ROOT / "static" / "index.html").read_text("utf-8"))


def test_everything_is_translated():
    entries = {shape(k) for k in catalog("de")}
    used = {shape(t) for t in [*server_texts(), *page_texts()]}
    assert sorted(used - entries) == []
    assert sorted(entries - used - OTHER) == []


def test_placeholders_match():
    for source, target in catalog("de").items():
        assert sorted(re.findall(r"\{\w+\}", source)) == sorted(re.findall(r"\{\w+\}", target)), source


@pytest.mark.parametrize(
    ("text", "german"),
    [
        ("Incomplete video file", "Unvollständige Videodatei"),
        (msg("Less than {n} GB free in {path}", n="1", path="/{b}"), "Weniger als 1 GB frei in /{b}"),
        (
            msg(
                "Last contact: {when}. {reason}", when="never", reason=msg("Login failed: HTTP {status}", status=500)
            ),
            "Letzter Kontakt: nie. Anmeldung fehlgeschlagen: HTTP 500",
        ),
        ("something from the system", "something from the system"),
    ],
)
def test_finished_messages_are_recognised(text, german):
    text = str(Exception(text))  # as it arrives from an error
    assert translate(text, "de") == german
    assert translate(text, "en") == translate(text, "xx") == text
