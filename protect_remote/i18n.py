"""Translations. The English text is the key, both here and in the browser.

Code uses English. A message with values is made with msg(), which remembers its parts, so that it can be translated
where it leaves the program. To add a language, add a JSON file next to de.json and
its code to LANGUAGES here and in ui.js.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

FOLDER = Path(__file__).parent / "static"
LANGUAGES = ["en", "de"]


class Message(str):
    """Finished English text that still knows what it was made from."""

    key: str
    values: dict[str, object]

    def __str__(self) -> str:  # str(error) must not lose the parts
        return self


def msg(key: str, **values: object) -> Message:
    text = Message(key.format(**values))
    text.key, text.values = key, values
    return text


@cache
def catalog(lang: str) -> dict[str, str]:
    return json.loads((FOLDER / f"{lang}.json").read_text("utf-8")) if lang in LANGUAGES and lang != "en" else {}


def translate(text: str, lang: str) -> str:
    """Unknown texts, such as errors of the system, stay as they are."""
    if isinstance(text, Message):
        values = {k: translate(v, lang) if isinstance(v, str) else v for k, v in text.values.items()}
        return catalog(lang).get(text.key, text.key).format(**values)
    return catalog(lang).get(text, text)
