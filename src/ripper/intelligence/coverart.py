"""Cover Art Archive adapter: list and fetch release artwork, with provenance.

Written against the published API documentation, not tested against the live service.
"""

from __future__ import annotations

import hashlib
import json
import struct
import urllib.parse
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from ripper.intelligence.models import ArtworkFile, ArtworkImage
from ripper.net.http import HttpClient, Limits, NetworkError, NotFound, Refused

BASE = "https://coverartarchive.org"
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 100_000_000  # refuse absurd dimensions
ALLOWED = {"image/jpeg": ".jpg", "image/png": ".png"}
UPGRADE_HOSTS = ("coverartarchive.org", "archive.org")


def image_size(data: bytes) -> tuple[int, int, str]:
    """(width, height, content type) read from the header; raises ValueError if unsupported."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return width, height, "image/png"
    if data[:2] == b"\xff\xd8":
        pos = 2
        while pos + 9 < len(data):
            if data[pos] != 0xFF:
                pos += 1
                continue
            marker = data[pos + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                pos += 2
                continue
            length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
            if marker in range(0xC0, 0xD0) and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
                return width, height, "image/jpeg"
            pos += 2 + length
    raise ValueError("not a JPEG or PNG image")


def _https(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "http" and (parts.hostname or "").endswith(UPGRADE_HOSTS):
        return urllib.parse.urlunsplit(parts._replace(scheme="https"))
    return url


class CoverArtArchive:
    name = "coverartarchive"

    def __init__(self, client: HttpClient, base: str = BASE) -> None:
        self.client = client
        self.base = base.rstrip("/")
        host = base.split("//", 1)[-1].split("/", 1)[0].split(":")[0]
        client._limits.setdefault(host, Limits(min_interval=0.5, timeout=30.0, retries=2))

    def list_images(
        self, release_mbid: str, cancel: Callable[[], bool] = lambda: False
    ) -> list[ArtworkImage]:
        try:
            reply = self.client.get(f"{self.base}/release/{release_mbid}/", cancel=cancel)
        except NotFound:
            return []  # no artwork for this release is an answer, not an error
        try:
            data = json.loads(reply.body)
            raw = data["images"]
        except (ValueError, KeyError, TypeError) as exc:
            raise NetworkError("the artwork list could not be read") from exc
        images = []
        for item in raw:
            thumbs = item.get("thumbnails") or {}
            images.append(
                ArtworkImage(
                    image_id=str(item.get("id", "")),
                    url=_https(item.get("image", "")),
                    thumbnail_url=_https(thumbs.get("500") or thumbs.get("large") or ""),
                    types=tuple(item.get("types") or ()),
                    front=bool(item.get("front")),
                    back=bool(item.get("back")),
                    comment=item.get("comment") or "",
                    approved=bool(item.get("approved", True)),
                )
            )
        # Front cover first, then other approved images; unapproved ones last.
        images.sort(key=lambda i: (not i.approved, not i.front, not i.back))
        return images

    def fetch(
        self,
        image: ArtworkImage | str,
        folder: Path,
        cancel: Callable[[], bool] = lambda: False,
        use_thumbnail: bool = False,
    ) -> ArtworkFile:
        """Download an image into ``folder`` (named by its checksum) with its provenance."""
        if isinstance(image, str):
            url = image
        else:
            url = image.thumbnail_url if use_thumbnail and image.thumbnail_url else image.url
        reply = self.client.get(
            url, accept="image/jpeg,image/png", cancel=cancel, max_bytes=MAX_IMAGE_BYTES
        )
        try:
            width, height, content_type = image_size(reply.body)
        except ValueError as exc:
            raise Refused(f"the artwork is not a supported image: {exc}") from exc
        if width * height > MAX_PIXELS or width < 1 or height < 1:
            raise Refused("the artwork has unreasonable dimensions")
        digest = hashlib.sha256(reply.body).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{digest[:24]}{ALLOWED[content_type]}"
        if not path.exists():
            temp = path.with_suffix(".partial")
            temp.write_bytes(reply.body)
            temp.replace(path)
        return ArtworkFile(
            path=str(path),
            checksum=digest,
            width=width,
            height=height,
            content_type=content_type,
            source_url=url,
            provider=self.name,
            retrieved_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
