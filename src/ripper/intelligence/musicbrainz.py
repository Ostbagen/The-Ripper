"""MusicBrainz web service (ws/2) adapter: release search and lookup.

Written against the published API documentation. Not exercised against the live
service in this repository's tests (see docs/PROVIDERS.md).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from ripper.intelligence.models import MediumInfo, ReleaseInfo, TrackInfo
from ripper.net.cache import Cache
from ripper.net.http import HttpClient, Limits, NetworkError, NotFound

BASE = "https://musicbrainz.org/ws/2"
HOST = "musicbrainz.org"
# Documented limit for anonymous clients is about one request per second per IP.
LIMITS = Limits(min_interval=1.1, timeout=20.0, retries=2)
LOOKUP_INC = "recordings+artist-credits+labels+release-groups+media"


class MusicBrainzError(NetworkError):
    pass


def escape(term: str) -> str:
    """Escape a value for use inside a quoted Lucene phrase."""
    return term.replace("\\", "\\\\").replace('"', '\\"')


def build_query(
    album: str = "", artist: str = "", barcode: str = "", catalog_number: str = ""
) -> str:
    clauses = []
    if barcode:
        clauses.append(f'barcode:"{escape(barcode)}"')
    if catalog_number:
        clauses.append(f'catno:"{escape(catalog_number)}"')
    if album:
        clauses.append(f'release:"{escape(album)}"')
    if artist:
        clauses.append(f'artist:"{escape(artist)}"')
    if not clauses:
        raise ValueError("enter an album, artist, barcode or catalogue number to search")
    return " AND ".join(clauses)


def credit(entries: list[dict[str, Any]] | None) -> str:
    return "".join(
        (e.get("name") or e.get("artist", {}).get("name", "")) + e.get("joinphrase", "")
        for e in entries or []
    ).strip()


def _label(info: list[dict[str, Any]] | None) -> tuple[str, str]:
    for entry in info or []:
        name = (entry.get("label") or {}).get("name", "")
        number = entry.get("catalog-number") or ""
        if name or number:
            return name, number
    return "", ""


def parse_release(data: dict[str, Any]) -> ReleaseInfo:
    label, catno = _label(data.get("label-info"))
    media_raw = data.get("media") or []
    media: list[MediumInfo] = []
    for medium in media_raw:
        tracks = tuple(
            TrackInfo(
                position=int(t.get("position") or i + 1),
                number=str(t.get("number") or t.get("position") or i + 1),
                title=t.get("title") or (t.get("recording") or {}).get("title", ""),
                artist=credit(
                    t.get("artist-credit") or (t.get("recording") or {}).get("artist-credit")
                ),
                length_ms=t.get("length") or (t.get("recording") or {}).get("length"),
                recording_id=(t.get("recording") or {}).get("id", ""),
                track_id=t.get("id", ""),
            )
            for i, t in enumerate(medium.get("tracks") or [])
        )
        media.append(
            MediumInfo(
                position=int(medium.get("position") or len(media) + 1),
                format=medium.get("format") or "",
                title=medium.get("title") or "",
                tracks=tracks,
            )
        )
    events = data.get("release-events") or []
    country = data.get("country") or next(
        (codes[0] for e in events if (codes := (e.get("area") or {}).get("iso-3166-1-codes"))),
        "",
    )
    track_count = data.get("track-count") or sum(
        m.get("track-count") or len(m.get("tracks") or []) for m in media_raw
    )
    return ReleaseInfo(
        mbid=data["id"],
        title=data.get("title", ""),
        artist=credit(data.get("artist-credit")),
        date=data.get("date") or "",
        country=country,
        label=label,
        catalog_number=catno,
        barcode=data.get("barcode") or "",
        status=data.get("status") or "",
        release_group_id=(data.get("release-group") or {}).get("id", ""),
        formats=tuple(m.get("format") or "" for m in media_raw),
        track_count=int(track_count or 0),
        provider_score=int(data.get("score") or 0),
        media=tuple(media),
    )


class MusicBrainz:
    name = "musicbrainz"

    def __init__(self, client: HttpClient, cache: Cache | None = None, base: str = BASE) -> None:
        self.client = client
        self.cache = cache
        self.base = base.rstrip("/")
        host = base.split("//", 1)[-1].split("/", 1)[0].split(":")[0]
        client._limits.setdefault(host, LIMITS)

    def _json(self, path: str, params: dict[str, str], cancel: Callable[[], bool]) -> Any:
        key = f"{path}?{sorted(params.items())}"
        if self.cache:
            found, value = self.cache.get("musicbrainz", key)
            if found:
                if value is None:
                    raise NotFound(path)
                return value
        try:
            reply = self.client.get(f"{self.base}/{path}", {**params, "fmt": "json"}, cancel=cancel)
        except NotFound:
            if self.cache:
                self.cache.put("musicbrainz", key, None)
            raise
        try:
            value = json.loads(reply.body)
        except ValueError as exc:
            raise MusicBrainzError("MusicBrainz sent an answer that could not be read") from exc
        if self.cache:
            self.cache.put("musicbrainz", key, value)
        return value

    def search_releases(
        self,
        album: str = "",
        artist: str = "",
        barcode: str = "",
        catalog_number: str = "",
        limit: int = 10,
        cancel: Callable[[], bool] = lambda: False,
    ) -> list[ReleaseInfo]:
        query = build_query(album, artist, barcode, catalog_number)
        data = self._json("release", {"query": query, "limit": str(limit)}, cancel)
        releases = data.get("releases") if isinstance(data, dict) else None
        if not isinstance(releases, list):
            raise MusicBrainzError("MusicBrainz answered in an unexpected format")
        return [parse_release(r) for r in releases if isinstance(r, dict) and "id" in r]

    def lookup_release(self, mbid: str, cancel: Callable[[], bool] = lambda: False) -> ReleaseInfo:
        if not _looks_like_mbid(mbid):
            raise ValueError("not a MusicBrainz release id")
        data = self._json(f"release/{mbid}", {"inc": LOOKUP_INC}, cancel)
        if not isinstance(data, dict) or "id" not in data:
            raise MusicBrainzError("MusicBrainz answered in an unexpected format")
        return parse_release(data)


def _looks_like_mbid(value: str) -> bool:
    parts = value.split("-")
    return [len(p) for p in parts] == [8, 4, 4, 4, 12] and all(
        c in "0123456789abcdef" for c in value.replace("-", "")
    )
