"""Lyrics: LRC parsing, local sources first, and an optional LRCLIB lookup.

Order of preference: a sidecar ``.lrc`` next to the audio file, lyrics embedded in the
FLAC tags, a sidecar ``.txt``, and only then, if you switched it on, LRCLIB.

Lyrics are other people's copyrighted work. The Ripper bundles none, never scrapes,
and fetches online lyrics only for tracks you ask about, when "Online lyrics" is on
(it is off by default). What you may do with them is your responsibility; see
docs/PROVIDERS.md. The LRCLIB adapter follows its public API documentation and is
not verified against the live service.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ripper.intelligence.matching import normalise, similarity
from ripper.intelligence.providers import Lyrics
from ripper.net.cache import Cache
from ripper.net.http import HttpClient, Limits, NetworkError, NotFound

LRCLIB = "https://lrclib.net"
CACHE = "lrclib2"  # a new namespace, so misses cached by the stricter old lookup are ignored
DURATION_SLACK = 20.0  # seconds: ripped tracks carry run-in and run-out silence
MAX_LYRICS_BYTES = 512 * 1024

_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META = re.compile(r"^\[([A-Za-z#]+):(.*)\]\s*$")
_WORD_TAG = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")


@dataclass(frozen=True)
class Line:
    time: float
    text: str


@dataclass(frozen=True)
class SyncedLyrics:
    lines: tuple[Line, ...]
    meta: dict[str, str] = field(default_factory=dict)

    @property
    def times(self) -> list[float]:
        return [line.time for line in self.lines]


def _seconds(minutes: str, seconds: str, fraction: str | None) -> float:
    frac = float(f"0.{fraction}") if fraction else 0.0
    return int(minutes) * 60 + int(seconds) + frac


def parse_lrc(text: str) -> SyncedLyrics | None:
    """Parse LRC text. Returns None when it has no timestamps (plain lyrics).

    Handles several stamps per line, ``[offset:ms]``, metadata tags and enhanced
    per-word ``<mm:ss.xx>`` stamps (dropped). Bad lines are skipped, not fatal.
    """
    lines: list[Line] = []
    meta: dict[str, str] = {}
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw = raw.strip("﻿ \t")
        stamps = list(_STAMP.finditer(raw))
        if not stamps:
            found = _META.match(raw)
            if found and not found.group(1).isdigit():
                meta[found.group(1).lower()] = found.group(2).strip()
            continue
        body = _WORD_TAG.sub("", raw[stamps[-1].end() :]).strip()
        for stamp in stamps:
            lines.append(Line(_seconds(*stamp.groups()), body))
    if not lines:
        return None
    try:
        offset = int(meta.get("offset", "0")) / 1000  # positive = lyrics appear sooner
    except ValueError:
        offset = 0.0
    lines = sorted((Line(max(0.0, line.time - offset), line.text) for line in lines), key=_time)
    return SyncedLyrics(tuple(lines), meta)


def _time(line: Line) -> float:
    return line.time


def line_index(lyrics: SyncedLyrics, seconds: float) -> int:
    """Index of the line being sung at ``seconds``; -1 before the first line."""
    return bisect.bisect_right(lyrics.times, seconds) - 1


def plain_text(lyrics: SyncedLyrics) -> str:
    return "\n".join(line.text for line in lyrics.lines)


@dataclass(frozen=True)
class Found:
    source: str  # sidecar-lrc | embedded | sidecar-txt | lrclib
    text: str
    synced: bool

    def parsed(self) -> SyncedLyrics | None:
        return parse_lrc(self.text) if self.synced else None


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_LYRICS_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def clean_title(title: str) -> str:
    """Drop bracketed notes and ' - Remastered' style suffixes that services rarely share."""
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", title)
    text = re.sub(
        r"\s+-\s+(remaster(ed)?|live|mono|stereo|single|radio|version|edit)\b.*$",
        "",
        text,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", text).strip()


def find_local(audio: Path) -> Found | None:
    """Lyrics stored with the track, in the order described in the module docstring."""
    text = _read_text(audio.with_suffix(".lrc"))
    if text and parse_lrc(text):
        return Found("sidecar-lrc", text, True)
    if audio.suffix.lower() == ".flac":
        from ripper.storage import flactags

        try:
            tags, _ = flactags.read(audio)
        except (OSError, flactags.FlacError):
            tags = {}
        for name in ("SYNCEDLYRICS", "LYRICS", "UNSYNCEDLYRICS"):
            embedded = "\n".join(tags.get(name, []))
            if embedded.strip():
                return Found("embedded", embedded, parse_lrc(embedded) is not None)
    text = _read_text(audio.with_suffix(".txt"))
    if text and text.strip():
        return Found("sidecar-txt", text, False)
    return None


class Lrclib:
    """Looks one track up by its names and length (``GET /api/get``)."""

    name = "lrclib"

    def __init__(self, client: HttpClient, cache: Cache | None = None, base: str = LRCLIB) -> None:
        self.client = client
        self.cache = cache
        self.base = base.rstrip("/")
        # The docs promise no limit; users report 429s, so keep the gentle 1 s default.
        host = urlsplit(self.base).hostname or ""
        client._limits.setdefault(host, Limits(min_interval=1.0, timeout=15.0, retries=2))

    def get(
        self,
        title: str,
        artist: str,
        album: str = "",
        duration: float = 0.0,
        cancel: Callable[[], bool] = lambda: False,
    ) -> Lyrics | None:
        if not title.strip() or not artist.strip():
            raise ValueError("a title and an artist are needed to look up lyrics")
        params = {"track_name": title.strip(), "artist_name": artist.strip()}
        if album.strip():
            params["album_name"] = album.strip()
        if duration > 0:
            params["duration"] = str(round(duration))
        key = "|".join(f"{k}={v}" for k, v in sorted(params.items()))
        if self.cache:
            found, value = self.cache.get(CACHE, key)
            if found:
                return Lyrics(self.name, value["text"], value["synced"]) if value else None
        result = self._lookup(params, title, artist, duration, cancel)
        if self.cache:
            self.cache.put(
                CACHE,
                key,
                None if result is None else {"text": result.text, "synced": result.synced},
            )
        return result

    def _lookup(
        self,
        params: dict[str, str],
        title: str,
        artist: str,
        duration: float,
        cancel: Callable[[], bool],
    ) -> Lyrics | None:
        # 1. The exact lookup. It is strict: the album must match and the length must be
        #    within 2 s, which a ripped track (with run-in and run-out) rarely satisfies.
        try:
            body = self.client.get(f"{self.base}/api/get", params, cancel=cancel).body
            found = self._parse(body)
            if found:
                return found
        except NotFound:
            pass
        # 2. A search by name, then pick the closest candidate ourselves.
        cleaned = clean_title(title)
        for name in dict.fromkeys((title.strip(), cleaned)):
            if not name:
                continue
            query = {"track_name": name, "artist_name": artist.strip()}
            try:
                body = self.client.get(f"{self.base}/api/search", query, cancel=cancel).body
            except NotFound:
                continue
            found = self._best(body, title, artist, duration)
            if found:
                return found
        return None

    def _best(self, body: bytes, title: str, artist: str, duration: float) -> Lyrics | None:
        import json

        try:
            data = json.loads(body)
        except ValueError as exc:
            raise NetworkError("LRCLIB sent an unreadable reply") from exc
        if not isinstance(data, list):
            return None
        scored: list[tuple[float, Lyrics]] = []
        for item in data:
            if not isinstance(item, dict) or item.get("instrumental"):
                continue
            name = str(item.get("trackName") or item.get("name") or "")
            by = str(item.get("artistName") or "")
            if similarity(clean_title(name), clean_title(title)) < 0.85:
                continue
            if similarity(by, artist) < 0.6 and normalise(artist) not in normalise(by):
                continue
            length = item.get("duration")
            gap = abs(float(length) - duration) if duration > 0 and length else 0.0
            if gap > DURATION_SLACK:
                continue  # probably a live or alternate version
            lyrics = self._parse(json.dumps(item).encode())
            if lyrics is None:
                continue
            score = similarity(name, title) + similarity(by, artist) - gap / 60
            scored.append((score + (0.2 if lyrics.synced else 0.0), lyrics))
        return max(scored, key=lambda s: s[0])[1] if scored else None

    def _parse(self, body: bytes) -> Lyrics | None:
        import json

        try:
            data = json.loads(body)
        except ValueError as exc:
            raise NetworkError("LRCLIB sent an unreadable reply") from exc
        if not isinstance(data, dict) or data.get("instrumental"):
            return None
        synced = data.get("syncedLyrics")
        if isinstance(synced, str) and parse_lrc(synced):
            return Lyrics(self.name, synced, True)
        plain = data.get("plainLyrics")
        if isinstance(plain, str) and plain.strip():
            return Lyrics(self.name, plain, False)
        return None
