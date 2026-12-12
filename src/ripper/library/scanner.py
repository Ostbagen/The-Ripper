"""Add audio files from a folder to the library index. Files are never modified."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import soundfile as sf

from ripper.library.db import Database
from ripper.storage import flactags

EXTENSIONS = {".wav", ".flac", ".aif", ".aiff", ".ogg", ".opus", ".mp3"}


def _flac_extras(path: Path) -> dict:
    """Album artist, year and MusicBrainz ids that libsndfile cannot read."""
    try:
        tags, _ = flactags.read(path)
    except (flactags.FlacError, OSError):
        return {}

    def first(name: str) -> str:
        return (tags.get(name) or [""])[0]

    date = first("DATE")
    return {
        "album_artist": first("ALBUMARTIST"),
        "year": date[:4] if date[:4].isdigit() else "",
        "release_mbid": first("MUSICBRAINZ_ALBUMID"),
        "recording_mbid": first("MUSICBRAINZ_TRACKID"),
    }


def _cover(path: Path) -> str:
    for name in ("cover.jpg", "cover.png"):
        if (path.parent / name).is_file():
            return str(path.parent / name)
    return ""


def read_info(path: Path) -> dict:
    with sf.SoundFile(path) as file:
        tags = file.copy_metadata()
        number = tags.get("tracknumber", "").split("/")[0]
        extras = _flac_extras(path) if path.suffix.lower() == ".flac" else {}
        return {
            **extras,
            "cover": _cover(path),
            "path": str(path.resolve()),
            "title": tags.get("title") or path.stem,
            "artist": tags.get("artist", ""),
            "album": tags.get("album", ""),
            "track": int(number) if number.isdigit() else None,
            "duration": file.frames / file.samplerate,
            "samplerate": file.samplerate,
            "channels": file.channels,
            "codec": f"{file.format} {file.subtype}",
        }


def scan(
    db: Database, folder: Path, progress: Callable[[float, str], None] = lambda f, m: None
) -> tuple[int, list[str]]:
    paths = [
        p
        for p in sorted(Path(folder).rglob("*"))
        if p.suffix.lower() in EXTENSIONS and p.is_file() and not p.name.startswith(".")
    ]
    seen = {str(p.resolve()) for p in paths}
    added, failed = 0, []
    for index, path in enumerate(paths):
        progress(index / len(paths), f"Reading {path.name}")
        try:
            db.upsert_file(**read_info(path))
            added += 1
        except (sf.LibsndfileError, OSError, RuntimeError) as exc:
            failed.append(f"{path.name}: {exc}")
    # Files that were deleted or moved away since the last scan leave the index.
    # Nothing on disk is touched; the files themselves are never removed.
    gone = [p for p in db.files_under(str(Path(folder).resolve())) if p not in seen]
    db.remove_files(gone)
    return added, failed
