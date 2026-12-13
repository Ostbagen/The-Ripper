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

    def __init__(self, recognizer: Recognizer | None = None) -> None:
        if recognizer is None and not installed():
            raise ShazamError("ShazamIO is not installed. Run: pip install shazamio")
        self._recognize = recognizer or _library_recognize

    def recognize(
        self, clip: bytes, cancel: Callable[[], bool] = lambda: False
    ) -> Candidate | None:
        if cancel():
            raise Cancelled("cancelled")
        try:
            answer = asyncio.run(asyncio.wait_for(self._recognize(clip), TIMEOUT))
        except TimeoutError:
            raise ShazamError("Shazam did not answer in time") from None
        except Exception as exc:  # the library raises many kinds; none may escape the job
            raise ShazamError(f"Shazam: {type(exc).__name__}: {str(exc)[:120]}") from None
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
