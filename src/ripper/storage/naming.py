"""Turn a naming template into safe relative paths on any operating system."""

from __future__ import annotations

import re
import string
from pathlib import PurePosixPath

DEFAULT_TEMPLATE = "{album_artist}/{year} - {album}/{disc}-{track:02d} - {artist} - {title}"
FIELDS = ("album_artist", "year", "album", "disc", "track", "artist", "title")
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(10)),
    *(f"LPT{i}" for i in range(10)),
}
_MAX_BYTES = 180


def sanitise(value: str) -> str:
    return _ILLEGAL.sub("_", value).strip()


def _component(text: str) -> str:
    text = _ILLEGAL.sub("_", text)  # the template's own text needs checking too
    text = re.sub(r"\s+", " ", text).strip(" -")
    text = text.rstrip(". ").lstrip(".")
    while len(text.encode("utf-8")) > _MAX_BYTES:
        text = text[:-1]
    if text.split(".")[0].upper() in _RESERVED:
        text = "_" + text
    return text or "_"


def render(template: str, values: dict[str, object]) -> PurePosixPath:
    """Format ``template``. Only the template's own slashes create folders."""
    for _, name, _, _ in string.Formatter().parse(template):
        if name is not None and name not in FIELDS:
            raise ValueError(f"unknown naming field {{{name}}}; use {', '.join(FIELDS)}")
    safe = {k: sanitise(v) if isinstance(v, str) else v for k, v in values.items()}
    parts = [p for p in template.format(**safe).split("/") if p.strip()]
    if not parts:
        raise ValueError("the naming template produces an empty name")
    return PurePosixPath(*[_component(p) for p in parts])
