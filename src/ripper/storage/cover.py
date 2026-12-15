"""Write cover.jpg beside tracks and embed pictures into FLAC / MP3 files."""

from __future__ import annotations

from pathlib import Path

from ripper.intelligence import coverart
from ripper.library.db import Database
from ripper.library.scanner import sidecar_cover
from ripper.storage import flactags

# Prefer a stable name so scanners and the UI always find the same file.
SIDECAR_NAME = "cover.jpg"


def resolve_cover(audio_path: str | Path, db_cover: str = "") -> str:
    """Best available cover path for display: sidecar first, then DB field."""
    side = sidecar_cover(audio_path)
    if side:
        return side
    if db_cover and Path(db_cover).is_file():
        return db_cover
    return ""


def write_sidecar(folder: Path, image_path: Path) -> Path | None:
    """Copy artwork to ``folder/cover.jpg`` (or .png). Returns the written path."""
    try:
        data = image_path.read_bytes()
        _width, _height, mime = coverart.image_size(data)
    except (OSError, ValueError):
        return None
    suffix = ".png" if mime == "image/png" else ".jpg"
    target = folder / f"cover{suffix}"
    try:
        if target.exists():
            # Refresh so a newly chosen cover replaces a stale one.
            target.write_bytes(data)
        else:
            target.write_bytes(data)
    except OSError:
        return None
    return target


def embed_into_file(audio: Path, image_path: Path) -> str | None:
    """Embed front cover into a FLAC or MP3. Returns an error message or None."""
    try:
        data = image_path.read_bytes()
        width, height, mime = coverart.image_size(data)
    except (OSError, ValueError) as exc:
        return str(exc)
    suffix = audio.suffix.lower()
    try:
        if suffix == ".flac":
            if len(data) > flactags.MAX_BLOCK - 1024:
                return "cover too large to embed in FLAC"
            flactags.write(
                audio,
                picture=flactags.Picture(data, mime, width, height),
                keep_pictures=False,
            )
        elif suffix == ".mp3":
            _embed_mp3(audio, data, mime)
        else:
            return None  # WAV/AIFF/Ogg: sidecar only
    except (OSError, ValueError, flactags.FlacError) as exc:
        return str(exc)
    return None


def _embed_mp3(audio: Path, data: bytes, mime: str) -> None:
    """Add/replace the front-cover APIC without wiping other ID3 frames."""
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError

    try:
        tags = ID3(audio)
    except ID3NoHeaderError:
        tags = ID3()
    # Drop existing front covers so we do not stack duplicates.
    for key in list(tags.keys()):
        if key.startswith("APIC") and getattr(tags[key], "type", None) == 3:
            del tags[key]
    tags.add(
        APIC(
            encoding=1,
            mime=mime,
            type=3,
            desc="Front cover",
            data=data,
        )
    )
    tags.save(audio, v2_version=3)


def apply_to_library(
    db: Database,
    image_path: Path,
    *,
    album: str = "",
    album_artist: str = "",
    session_id: str | None = None,
) -> tuple[int, int, list[str]]:
    """Write sidecars + embed into matching library tracks.

    Matches by session_id when set, otherwise by album (+ album artist if given).
    Returns (sidecars_written, files_embedded, warnings).
    """
    if not image_path.is_file():
        return 0, 0, ["artwork file is missing"]

    if session_id:
        rows = db.execute("SELECT * FROM files WHERE session_id = ?", (session_id,))
    elif album:
        if album_artist:
            rows = db.execute(
                "SELECT * FROM files WHERE album = ? AND "
                "(album_artist = ? OR (album_artist = '' AND artist = ?))",
                (album, album_artist, album_artist),
            )
        else:
            rows = db.execute("SELECT * FROM files WHERE album = ?", (album,))
    else:
        rows = []

    folders: set[Path] = set()
    embedded = 0
    warnings: list[str] = []
    for row in rows:
        path = Path(row["path"])
        if not path.is_file():
            continue
        folders.add(path.parent)
        err = embed_into_file(path, image_path)
        if err:
            warnings.append(f"{path.name}: {err}")
        elif path.suffix.lower() in {".flac", ".mp3"}:
            embedded += 1

    written = 0
    cover_path = ""
    for folder in folders:
        target = write_sidecar(folder, image_path)
        if target:
            written += 1
            cover_path = str(target)

    if cover_path:
        for row in rows:
            db.execute(
                "UPDATE files SET cover = ? WHERE path = ?",
                (
                    cover_path
                    if Path(row["path"]).parent == Path(cover_path).parent
                    else sidecar_cover(row["path"]) or cover_path,
                    row["path"],
                ),
            )
            # Prefer the sidecar that actually sits next to each file.
            side = sidecar_cover(row["path"])
            if side:
                db.execute("UPDATE files SET cover = ? WHERE path = ?", (side, row["path"]))

    return written, embedded, warnings
