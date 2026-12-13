"""AudD recognition (paid; sends a short audio clip).

Checked against AudD's public docs on 13 Dec 2026: ``POST https://api.audd.io/`` with
``api_token`` and a multipart ``file`` (standard endpoint: up to 10 MB). Success replies
carry ``status: "success"`` and ``result`` (an object with ``artist``, ``title``, ``album``,
``release_date``, ``label``, ``timecode``, ``song_link``) or ``null`` for no match; errors
carry ``status: "error"``. The first 300 requests are free, then it is paid. The standard
endpoint gives no confidence score, so results here are marked unscored. The docs I read say
nothing about how long uploaded audio is kept or whether commercial use is restricted: read
AudD's terms and privacy policy before enabling. Not verified against the live service.

Unlike AcoustID, **audio leaves the computer** (about 20 seconds per track), and every
request costs money, so retries are off and a monthly cap is enforced by the caller.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from ripper.intelligence.models import Candidate
from ripper.net.http import HttpClient, Limits, NetworkError, Refused, multipart

BASE = "https://api.audd.io/"
MAX_UPLOAD = 9 * 1024 * 1024  # the standard endpoint's limit is 10 MB


class AuddError(NetworkError):
    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code

    @property
    def auth_failed(self) -> bool:
        """900 invalid token, 901 no token and the free allowance is used up."""
        return self.code in (900, 901)


class Audd:
    name = "audd"

    def __init__(self, client: HttpClient, token: str, base: str = BASE) -> None:
        if not token.strip():
            raise ValueError("an audD token is needed")
        self.client = client
        self._token = token.strip()  # never logged, never part of an error message
        self.base = base
        host = urlsplit(base).hostname or ""
        # No retries: a repeated paid request could be billed twice.
        client._limits.setdefault(host, Limits(min_interval=0.5, timeout=60.0, retries=0))

    def uses(self, token: str) -> bool:
        return self._token == token.strip()

    def recognize(
        self, clip: bytes, cancel: Callable[[], bool] = lambda: False
    ) -> Candidate | None:
        if len(clip) > MAX_UPLOAD:
            raise AuddError("the audio clip is too large to send")
        body = multipart({"api_token": self._token}, "file", "clip.flac", clip, "audio/flac")
        try:
            reply = self.client.get(self.base, cancel=cancel, upload=body, retries=0).body
        except Refused as exc:
            raise AuddError(f"audD refused the request: {exc}") from None
        return parse(reply)


def parse(body: bytes) -> Candidate | None:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise AuddError("audD sent an unreadable reply") from exc
    if not isinstance(data, dict):
        raise AuddError("audD sent an unexpected reply")
    if data.get("status") != "success":
        error = data.get("error")
        message, code = "", 0
        if isinstance(error, dict):
            raw = error.get("error_code")
            code = int(raw) if isinstance(raw, int | str) and str(raw).isdigit() else 0
            message = f"{raw or ''} {error.get('error_message', '')}".strip()
        text = f"audD reported an error. {message[:160]}".strip()
        if code in (900, 901):
            text = (
                f"audD refused the request (error {code}): the token is missing or invalid, or "
                "its free allowance is used up (a shared test token only allows about 10 "
                "requests). Put your own api_token from dashboard.audd.io in Settings."
            )
        raise AuddError(text, code)
    result = data.get("result")
    if isinstance(result, list):
        result = result[0] if result else None
    if not isinstance(result, dict) or not result.get("title"):
        return None
    album = str(result.get("album") or "")
    detail = ", ".join(str(result[k]) for k in ("release_date", "label") if result.get(k))
    return Candidate(
        0.0,
        "",
        str(result["title"]),
        str(result.get("artist") or ""),
        (album,) if album else (),
        source="audd",
        scored=False,
        note=detail,
    )
