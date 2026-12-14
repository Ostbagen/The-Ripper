"""Add audio files from a folder to the library index. Files are never modified."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import soundfile as sf

from ripper.library.db import Database
from ripper.storage import flactags

EXTENSIONS = {".wav", ".flac", ".aif", ".aiff", ".ogg", ".opus", ".mp3"}
COVER_NAMES = ("cover.jpg", "cover.jpeg", "cover.png", "folder.jpg", "folder.png")


def sidecar_cover(path: Path | str) -> str:
    """Path to cover.jpg/png next to the audio file, or empty string."""
    folder = Path(path).parent
    for name in COVER_NAMES:
        candidate = folder / name
        if candidate.is_file():
            return str(candidate)
    return ""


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


def _id3_extras(path: Path) -> dict:
    """Album artist, year and MusicBrainz ids from an MP3's ID3 tags."""
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        tags = ID3(path)
    except (ID3NoHeaderError, OSError):
        return {}

    def text(frame: str) -> str:
        return str(tags[frame].text[0]) if frame in tags and tags[frame].text else ""

    def user(description: str) -> str:
        frame = tags.get(f"TXXX:{description}")
        return str(frame.text[0]) if frame and frame.text else ""

    ufid = tags.get("UFID:http://musicbrainz.org")
    year = text("TDRC") or text("TYER")
    return {
        "album_artist": text("TPE2"),
        "year": year[:4] if year[:4].isdigit() else "",
        "release_mbid": user("MusicBrainz Album Id"),
        "recording_mbid": ufid.data.decode("ascii", "ignore") if ufid else "",
    }


def read_info(path: Path) -> dict:
    with sf.SoundFile(path) as file:
        tags = file.copy_metadata()
        number = tags.get("tracknumber", "").split("/")[0]
        suffix = path.suffix.lower()
        extras = (
            _flac_extras(path)
            if suffix == ".flac"
            else _id3_extras(path)
            if suffix == ".mp3"
            else {}
        )
        return {
            **extras,
            "cover": sidecar_cover(path),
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
