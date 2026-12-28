"""Translations. The English text is the key, both here and in the browser.

Code just uses English. Finished messages are translated where they leave the program, by finding the entry they were
made from: "Less than 1 GiB free in /backup" matches "Less than 1 GiB free in {path}". To add a language, add a JSON
file next to de.json and its code to config.LANGUAGES and to app.js.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from .config import LANGUAGES

FOLDER = Path(__file__).parent / "static"
MESSAGES = {"reason", "when", "where"}  # placeholders that can hold another message instead of a name


@cache
def catalog(lang: str) -> dict[str, str]:
    file = FOLDER / f"{lang}.json"
    return json.loads(file.read_text("utf-8")) if lang in LANGUAGES and lang != "en" else {}


@cache
def _patterns(lang: str) -> list[tuple[re.Pattern[str], str]]:
    found = []
    for source, target in catalog(lang).items():
        parts = re.split(r"\{(\w+)\}", source)
        if len(parts) > 1:
            literal = "".join(parts[::2])
            regex = "".join(f"(?P<{p}>.*?)" if i % 2 else re.escape(p) for i, p in enumerate(parts))
            found.append((len(literal), re.compile(regex, re.DOTALL), target))
    found.sort(key=lambda f: -f[0])  # the most specific one first
    return [f[1:] for f in found]


def translate(text: str, lang: str) -> str:
    """Translate a finished message. Unknown texts, such as errors of the system, stay as they are."""
    if exact := catalog(lang).get(text):
        return exact
    for pattern, target in _patterns(lang):
        if match := pattern.fullmatch(text):
            values = {k: translate(v, lang) if k in MESSAGES else v for k, v in match.groupdict().items()}
            return target.format(**values)
    return text
