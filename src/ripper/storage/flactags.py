"""Read and write FLAC metadata (Vorbis comments and embedded pictures).

libsndfile writes only a few tags and no pictures, so this module rewrites the
metadata blocks at the start of a FLAC file. The audio frames are copied byte for
byte; callers should still decode the result and compare samples (export does).
"""

from __future__ import annotations

import os
import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

STREAMINFO, PADDING, APPLICATION, SEEKTABLE, VORBIS_COMMENT, CUESHEET, PICTURE = range(7)
MAX_BLOCK = (1 << 24) - 1
PADDING_BYTES = 4096
COPY_BLOCK = 1 << 20


class FlacError(ValueError):
    pass


@dataclass(frozen=True)
class Picture:
    data: bytes
    mime: str
    width: int
    height: int
    kind: int = 3  # 3 = front cover
    description: str = ""


def _blocks(handle) -> tuple[list[tuple[int, bytes]], int]:
    """(type, body) for every metadata block, and the offset where audio frames start."""
    if handle.read(4) != b"fLaC":
        raise FlacError("not a FLAC file")
    blocks = []
    while True:
        header = handle.read(4)
        if len(header) < 4:
            raise FlacError("the FLAC metadata is truncated")
        last = header[0] & 0x80
        kind = header[0] & 0x7F
        size = int.from_bytes(header[1:4], "big")
        body = handle.read(size)
        if len(body) < size:
            raise FlacError("the FLAC metadata is truncated")
        blocks.append((kind, body))
        if last:
            break
    if not blocks or blocks[0][0] != STREAMINFO:
        raise FlacError("the file does not start with STREAMINFO")
    return blocks, handle.tell()


def parse_comments(body: bytes) -> tuple[str, list[tuple[str, str]]]:
    try:
        (vendor_len,) = struct.unpack_from("<I", body, 0)
        pos = 4 + vendor_len
        vendor = body[4:pos].decode("utf-8", "replace")
        (count,) = struct.unpack_from("<I", body, pos)
        pos += 4
        comments = []
        for _ in range(count):
            (size,) = struct.unpack_from("<I", body, pos)
            pos += 4
            text = body[pos : pos + size].decode("utf-8", "replace")
            pos += size
            name, sep, value = text.partition("=")
            if sep:
                comments.append((name.upper(), value))
        return vendor, comments
    except struct.error as exc:
        raise FlacError("the Vorbis comment block is damaged") from exc


def build_comments(vendor: str, comments: Iterable[tuple[str, str]]) -> bytes:
    items = [f"{name}={value}".encode() for name, value in comments]
    vendor_bytes = vendor.encode("utf-8")
    out = struct.pack("<I", len(vendor_bytes)) + vendor_bytes + struct.pack("<I", len(items))
    for item in items:
        out += struct.pack("<I", len(item)) + item
    return out


def parse_picture(body: bytes) -> Picture:
    try:
        kind, mime_len = struct.unpack_from(">II", body, 0)
        pos = 8
        mime = body[pos : pos + mime_len].decode("ascii", "replace")
        pos += mime_len
        (desc_len,) = struct.unpack_from(">I", body, pos)
        pos += 4
        description = body[pos : pos + desc_len].decode("utf-8", "replace")
        pos += desc_len
        width, height, _depth, _colors, size = struct.unpack_from(">IIIII", body, pos)
        pos += 20
        return Picture(body[pos : pos + size], mime, width, height, kind, description)
    except struct.error as exc:
        raise FlacError("a picture block is damaged") from exc


def build_picture(picture: Picture) -> bytes:
    mime = picture.mime.encode("ascii")
    description = picture.description.encode("utf-8")
    return (
        struct.pack(">II", picture.kind, len(mime))
        + mime
        + struct.pack(">I", len(description))
        + description
        + struct.pack(">IIIII", picture.width, picture.height, 24, 0, len(picture.data))
        + picture.data
    )


def read(path: Path) -> tuple[dict[str, list[str]], list[Picture]]:
    """All tags (names upper-cased, multi-valued) and embedded pictures."""
    tags: dict[str, list[str]] = {}
    pictures: list[Picture] = []
    with open(path, "rb") as handle:
        blocks, _ = _blocks(handle)
    for kind, body in blocks:
        if kind == VORBIS_COMMENT:
            for name, value in parse_comments(body)[1]:
                tags.setdefault(name, []).append(value)
        elif kind == PICTURE:
            pictures.append(parse_picture(body))
    return tags, pictures


def write(
    path: Path,
    tags: Mapping[str, str | list[str]] | None = None,
    picture: Picture | None = None,
    keep_pictures: bool = False,
) -> None:
    """Merge ``tags`` over the existing ones (same name replaces) and set the cover.

    Rewrites the file through a temporary copy and replaces it atomically.
    """
    path = Path(path)
    temp = path.with_name(f".{path.name}.tags")
    try:
        with open(path, "rb") as source:
            blocks, audio_start = _blocks(source)
            vendor = "The Ripper"
            existing: list[tuple[str, str]] = []
            for kind, body in blocks:
                if kind == VORBIS_COMMENT:
                    vendor, existing = parse_comments(body)
            replaced = {name.upper() for name in (tags or {})}
            merged = [(n, v) for n, v in existing if n not in replaced]
            for name, value in (tags or {}).items():
                values = [value] if isinstance(value, str) else value
                merged.extend((name.upper(), v) for v in values if v != "")
            kept = [
                (k, b)
                for k, b in blocks
                if k not in (VORBIS_COMMENT, PADDING)
                and (k != PICTURE or (keep_pictures and picture is None))
            ]
            out: list[tuple[int, bytes]] = [
                kept[0],
                (VORBIS_COMMENT, build_comments(vendor, merged)),
            ]
            if picture is not None:
                out.append((PICTURE, build_picture(picture)))
            out.extend(kept[1:])
            out.append((PADDING, bytes(PADDING_BYTES)))
            for _, body in out:
                if len(body) > MAX_BLOCK:
                    raise FlacError("a metadata block is too large for the FLAC format")
            with open(temp, "wb") as target:
                target.write(b"fLaC")
                for index, (kind, body) in enumerate(out):
                    flag = 0x80 if index == len(out) - 1 else 0
                    target.write(bytes([flag | kind]) + len(body).to_bytes(3, "big") + body)
                source.seek(audio_start)
                while chunk := source.read(COPY_BLOCK):
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
