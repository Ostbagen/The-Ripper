"""AcoustID lookups (whole-track recognition).

Facts checked on 13 Dec 2026 against pyacoustid's documentation and source: lookups are a
form POST to ``/v2/lookup`` with ``client`` (the key), ``duration``, ``fingerprint`` and
``meta``; replies hold ``status`` and ``results`` with a ``score`` from 0 to 1 and
``recordings`` with ``id``, ``title`` and ``artists``. The service allows 3 requests per
second. It is free for non-commercial use only, needs your own key, and is meant for whole
tracks, not short snippets. The HTTPS form of the address and the ``releasegroups`` reply
shape are taken from AcoustID's public docs and are **not verified against the live
service**. Matches are suggestions and are never applied automatically.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from ripper.net.http import HttpClient, Limits, NetworkError, Refused

BASE = "https://api.acoustid.org/v2"
META = "recordings releasegroups"


class AcoustIdError(NetworkError):
    pass


@dataclass(frozen=True)
class Candidate:
    score: float
    recording_mbid: str
    title: str
    artist: str
    album_titles: tuple[str, ...] = ()
    releasegroup_mbids: tuple[str, ...] = ()


class AcoustId:
    name = "acoustid"

    def __init__(self, client: HttpClient, key: str, base: str = BASE) -> None:
        if not key.strip():
            raise ValueError("an AcoustID key is needed")
        self.client = client
        self._key = key.strip()  # never logged, never part of an error message
        self.base = base.rstrip("/")
        host = self.base.split("//", 1)[1].split("/")[0]
        client._limits.setdefault(host, Limits(min_interval=0.35, timeout=20.0, retries=2))

    def lookup(
        self, duration: float, fingerprint: str, cancel: Callable[[], bool] = lambda: False
    ) -> list[Candidate]:
        form = {
            "client": self._key,
            "duration": str(round(duration)),
            "fingerprint": fingerprint,
            "meta": META,
            "format": "json",
        }
        try:
            body = self.client.get(f"{self.base}/lookup", cancel=cancel, form=form).body
        except Refused as exc:
            raise AcoustIdError(f"AcoustID refused the request: {exc}") from None
        return parse(body)


def parse(body: bytes) -> list[Candidate]:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise AcoustIdError("AcoustID sent an unreadable reply") from exc
    if not isinstance(data, dict) or data.get("status") != "ok":
        message = ""
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            message = str(data["error"].get("message", ""))[:120]
        raise AcoustIdError(f"AcoustID reported an error. {message}".strip())
    found: list[Candidate] = []
    for result in data.get("results") or []:
        score = float(result.get("score") or 0.0)
        for rec in result.get("recordings") or []:
            names = [a.get("name", "") for a in rec.get("artists") or [] if a.get("name")]
            groups = rec.get("releasegroups") or []
            found.append(
                Candidate(
                    score,
                    str(rec.get("id", "")),
                    str(rec.get("title") or ""),
                    " & ".join(names) if names else "",
                    tuple(g["title"] for g in groups if g.get("title")),
                    tuple(g["id"] for g in groups if g.get("id")),
                )
            )
    found.sort(key=lambda c: -c.score)
    return found
