"""Shazam recognition through the third-party ShazamIO library. UNOFFICIAL. OFF BY DEFAULT.

Read this before enabling. ShazamIO is not an official Shazam or Apple product. It talks to
Shazam's private app endpoint and, to be let in, pretends to be an old Android app
(a ``Dalvik/...`` User-Agent with made-up device IDs); its own source says a browser
User-Agent is refused. Apple's Media Services terms say its services may be accessed only
with Apple's software, and not by circumventing its controls. Using this almost certainly
breaks those terms, it can stop working at any time, and it ignores this app's rule of
sending an identifying User-Agent (the library makes its own requests). It exists here
because the project owner asked for it as an explicit opt-in, on their own responsibility.

What is sent: ShazamIO computes an audio signature locally (about 12 seconds) and posts that
signature, not the audio itself, as far as I could tell from its source. Nothing here was
verified against the live service (this build environment cannot reach it), so the reply
shape below comes from the library's own models and is **untested live**. Results are
suggestions with no score, never ticked for you. Install with ``pip install shazamio``
(MIT licence, Python 3.10+; it pulls a compiled helper, ``shazamio-core``, which I did not
test on Windows or macOS).
"""

from __future__ import annotations

import asyncio
import importlib.util
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ripper.intelligence.models import Candidate
from ripper.net.http import Cancelled, NetworkError

WARNING = (
    "Unofficial: this pretends to be the Shazam mobile app to reach a private endpoint. "
    "It almost certainly breaks Apple's terms of service and may stop working at any time. "
    "Use it only if you accept that."
)
TIMEOUT = 40.0
DEFAULT_MIN_INTERVAL = 3.0  # seconds between requests; override via Settings


class ShazamError(NetworkError):
    retryable = False


def installed() -> bool:
    return importlib.util.find_spec("shazamio") is not None


Recognizer = Callable[[bytes], Awaitable[dict[str, Any]]]


async def _library_recognize(clip: bytes) -> dict[str, Any]:
    from aiohttp_retry import ExponentialRetry
    from shazamio import Shazam
    from shazamio.client import HTTPClient

    # one attempt only: the library retries by default, and a blocked client should not
    # keep knocking
    http = HTTPClient(retry_options=ExponentialRetry(attempts=1))
    try:
        return await Shazam(http_client=http).recognize(clip)
    finally:
        await http.close()


class Shazam:
    name = "shazam"

    def __init__(
        self,
        recognizer: Recognizer | None = None,
        min_interval: float = DEFAULT_MIN_INTERVAL,
    ) -> None:
        if recognizer is None and not installed():
            raise ShazamError("ShazamIO is not installed. Run: pip install shazamio")
        self._recognize = recognizer or _library_recognize
        self.min_interval = max(0.0, float(min_interval))
        self._last_request = 0.0  # monotonic time of last completed attempt

    def set_min_interval(self, seconds: float) -> None:
        self.min_interval = max(0.0, float(seconds))

    def _wait_for_slot(self, cancel: Callable[[], bool]) -> None:
        """Block until the configured gap since the last request has elapsed."""
        if self.min_interval <= 0:
            return
        while True:
            if cancel():
                raise Cancelled("cancelled")
            elapsed = time.monotonic() - self._last_request
            remaining = self.min_interval - elapsed
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.25))

    def recognize(
        self, clip: bytes, cancel: Callable[[], bool] = lambda: False
    ) -> Candidate | None:
        if cancel():
            raise Cancelled("cancelled")
        self._wait_for_slot(cancel)
        try:
            answer = asyncio.run(asyncio.wait_for(self._recognize(clip), TIMEOUT))
        except TimeoutError:
            self._last_request = time.monotonic()
            raise ShazamError("Shazam did not answer in time") from None
        except Exception as exc:  # the library raises many kinds; none may escape the job
            self._last_request = time.monotonic()
            raise ShazamError(f"Shazam: {type(exc).__name__}: {str(exc)[:120]}") from None
        self._last_request = time.monotonic()
        return parse(answer)


def parse(answer: Any) -> Candidate | None:
    if not isinstance(answer, dict):
        raise ShazamError("Shazam sent an unexpected reply")
    track = answer.get("track")
    if not answer.get("matches") or not isinstance(track, dict) or not track.get("title"):
        return None
    album, detail = "", []
    for section in track.get("sections") or []:
        if isinstance(section, dict) and section.get("type") == "SONG":
            for item in section.get("metadata") or []:
                label, text = str(item.get("title", "")), str(item.get("text", ""))
                if label == "Album":
                    album = text
                elif label in ("Label", "Released") and text:
                    detail.append(text)
    return Candidate(
        0.0,
        "",
        str(track["title"]),
        str(track.get("subtitle") or ""),
        (album,) if album else (),
        source="shazam",
        scored=False,
        note=", ".join(detail),
    )
