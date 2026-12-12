"""Add audio files from a folder to the library index. Files are never modified."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import soundfile as sf

from ripper.library.db import Database

EXTENSIONS = {".wav", ".flac", ".aif", ".aiff", ".ogg", ".opus", ".mp3"}


def read_info(path: Path) -> dict:
    with sf.SoundFile(path) as file:
        tags = file.copy_metadata()
        number = tags.get("tracknumber", "").split("/")[0]
        return {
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
    added, failed = 0, []
    for index, path in enumerate(paths):
        progress(index / len(paths), f"Reading {path.name}")
        try:
            db.upsert_file(**read_info(path))
            added += 1
        except (sf.LibsndfileError, OSError, RuntimeError) as exc:
            failed.append(f"{path.name}: {exc}")
    return added, failed
