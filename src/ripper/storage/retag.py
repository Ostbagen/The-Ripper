"""Update the tags of files that were exported earlier, after the metadata was corrected.

Only tags change. For every file the audio is decoded before and after and the two must be
identical, the work is done on a temporary copy, and the original is replaced atomically only
once that check passes. The session's own metadata is the source of truth, so values the user
typed in the Review page win; nothing is ever removed from a file (only non-empty values are
written, over the tags of the same name), and files whose title or artist were changed outside
the app since the export are listed but not ticked, so they are never overwritten unasked.

Tracks are found through the ``export-*.json`` reports in the session folder. A file is only
re-tagged if its boundaries still match a track of the session; if the boundaries moved the
audio is no longer the same cut and a new export is the right tool. File names are not changed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ripper.storage import export, flactags, mp3, vorbis
from ripper.storage.session import Session

FIELDS = (
    "title",
    "artist",
    "album",
    "album_artist",
    "track",
    "track_total",
    "disc",
    "year",
    "genre",
    "release_mbid",
    "recording_mbid",
)
KINDS = {
    ".flac": "flac",
    ".wav": "wav",
    ".aiff": "aiff",
    ".aif": "aiff",
    ".mp3": "mp3",
    ".ogg": "ogg",
    ".opus": "opus",
}


@dataclass
class FileChange:
    path: Path
    fmt: str
    index: int
    changes: dict[str, tuple[str, str]] = field(default_factory=dict)  # field -> (now, new)
    cover_changed: bool = False
    note: str = ""  # why it is skipped or needs care
    outside_edit: bool = False  # title/artist differ from what the export wrote

    @property
    def actionable(self) -> bool:
        return not self.note.startswith("skipped") and bool(self.changes or self.cover_changed)

    def summary(self) -> str:
        parts = [f"{name}: '{old}' -> '{new}'" for name, (old, new) in self.changes.items()]
        if self.cover_changed:
            parts.append("cover")
        return "; ".join(parts)


def _first(values: list[str] | None) -> str:
    return values[0] if values else ""


def _year(text: str) -> str:
    return text[:4] if text[:4].isdigit() else ""


def _number(text: str) -> str:
    head = text.split("/")[0].strip()
    return str(int(head)) if head.isdigit() else ""


def _sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()  # noqa: S324 (compares pictures, not security)


def read_tags(path: Path, fmt: str) -> dict[str, str]:
    """The tags this module manages, in one shape for every format ("cover" is a digest)."""
    out = dict.fromkeys(FIELDS, "")
    out["cover"] = ""
    if fmt == "flac":
        tags, pictures = flactags.read(path)
        out.update(
            title=_first(tags.get("TITLE")),
            artist=_first(tags.get("ARTIST")),
            album=_first(tags.get("ALBUM")),
            album_artist=_first(tags.get("ALBUMARTIST")),
            track=_number(_first(tags.get("TRACKNUMBER"))),
            track_total=_number(_first(tags.get("TRACKTOTAL"))),
            disc=_number(_first(tags.get("DISCNUMBER"))),
            year=_year(_first(tags.get("DATE"))),
            genre=_first(tags.get("GENRE")),
            release_mbid=_first(tags.get("MUSICBRAINZ_ALBUMID")),
            recording_mbid=_first(tags.get("MUSICBRAINZ_TRACKID")),
        )
        out["cover"] = _sha(pictures[0].data) if pictures else ""
    elif fmt in ("ogg", "opus"):
        from mutagen.flac import Picture
        from mutagen.oggopus import OggOpus
        from mutagen.oggvorbis import OggVorbis

        audio: Any = (OggVorbis if fmt == "ogg" else OggOpus)(path)
        got: dict[str, list[str]] = {}
        for key, values in (audio.tags or {}).items():
            got[str(key).lower()] = list(values)
        out.update(
            title=_first(got.get("title")),
            artist=_first(got.get("artist")),
            album=_first(got.get("album")),
            album_artist=_first(got.get("albumartist")),
            track=_number(_first(got.get("tracknumber"))),
            track_total=_number(_first(got.get("tracktotal"))),
            disc=_number(_first(got.get("discnumber"))),
            year=_year(_first(got.get("date"))),
            genre=_first(got.get("genre")),
            release_mbid=_first(got.get("musicbrainz_albumid")),
            recording_mbid=_first(got.get("musicbrainz_trackid")),
        )
        block = _first(got.get("metadata_block_picture"))
        if block:
            out["cover"] = _sha(Picture(base64.b64decode(block)).data)
    else:
        from mutagen.aiff import AIFF
        from mutagen.id3 import ID3, ID3NoHeaderError
        from mutagen.wave import WAVE

        id3: Any
        try:
            id3 = ID3(path) if fmt == "mp3" else (WAVE(path) if fmt == "wav" else AIFF(path)).tags
        except ID3NoHeaderError:
            id3 = None
        if id3 is None:
            return out

        def text(frame: str) -> str:
            return str(id3[frame].text[0]) if frame in id3 and id3[frame].text else ""

        def user(description: str) -> str:
            frame = id3.get(f"TXXX:{description}")
            return str(frame.text[0]) if frame and frame.text else ""

        ufid = id3.get("UFID:http://musicbrainz.org")
        track = text("TRCK").split("/")
        out.update(
            title=text("TIT2"),
            artist=text("TPE1"),
            album=text("TALB"),
            album_artist=text("TPE2"),
            track=_number(track[0]),
            track_total=_number(track[1]) if len(track) > 1 else "",
            disc=_number(text("TPOS")),
            year=_year(text("TDRC") or text("TYER")),
            genre=text("TCON"),
            release_mbid=user("MusicBrainz Album Id"),
            recording_mbid=ufid.data.decode("ascii", "ignore") if ufid else "",
        )
        for key in id3:
            if key.startswith("APIC") and id3[key].type == 3:
                out["cover"] = _sha(id3[key].data)
                break
    return out


def wanted(session: Session, index: int, number: int, count: int, title: str, artist: str) -> dict:
    """What the session says this file's tags should be (non-empty values only)."""
    segment = session.segments[index]
    musicbrainz = session.release.get("provider") == "musicbrainz"
    values = {
        "title": title,
        "artist": artist,
        "album": session.album,
        "album_artist": session.album_artist,
        "track": str(number),
        "track_total": str(count),
        "disc": str(session.disc) if session.disc else "",
        "year": _year(session.year),
        "genre": session.genre,
        "release_mbid": session.release.get("mbid", "") if musicbrainz else "",
        "recording_mbid": segment.recording_mbid if musicbrainz else "",
    }
    return {k: v for k, v in values.items() if v}


def _cover_bytes(session: Session) -> bytes | None:
    path = session.artwork.get("path")
    try:
        return Path(path).read_bytes() if path else None
    except OSError:
        return None


def moves_map(session: Session) -> dict[Path, Path]:
    """Old path -> latest path, from the session's rename reports (oldest first)."""
    mapping: dict[Path, Path] = {}
    for report in sorted(session.folder.glob("rename-*.json")):
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("undone"):
            continue
        for item in data.get("moves", []):
            if item.get("ok"):
                mapping[Path(item["old"])] = Path(item["new"])
    return mapping


def current_path(session: Session, path: Path, mapping: dict[Path, Path] | None = None) -> Path:
    """Follow rename reports from a path in an old export report to where the file is now."""
    mapping = moves_map(session) if mapping is None else mapping
    seen: set[Path] = set()
    while path in mapping and path not in seen:
        seen.add(path)
        path = mapping[path]
    return path


def exported_files(session: Session) -> list[tuple[Path, dict]]:
    """(file, report entry) for every exported file that still exists, newest report first.

    Paths are where the files are now, following any renames done since the export.
    """
    found: dict[Path, dict] = {}
    mapping = moves_map(session)
    for report_path in sorted(session.folder.glob("export-*.json"), reverse=True):
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for entry in report.get("tracks", []):
            path = current_path(session, Path(entry.get("file", "")), mapping)
            if path.is_file() and path not in found:
                found[path] = entry
    return list(found.items())


def plan(session: Session) -> list[FileChange]:
    """Compare every exported file with the session's metadata. Writes nothing."""
    described = export.describe(session)
    count = len(described)
    by_start = {session.segments[i].start: i for i in described}
    cover = _cover_bytes(session)
    changes: list[FileChange] = []
    for path, entry in exported_files(session):
        fmt = KINDS.get(path.suffix.lower(), "")
        if not fmt:
            continue
        index = by_start.get(entry.get("start_frame", -1))
        item = FileChange(path, fmt, index if index is not None else -1)
        if index is None or session.segment_end(index) != entry.get("end_frame"):
            item.note = "skipped: the boundaries changed since this was exported; export again"
            changes.append(item)
            continue
        number, title, artist = described[index]
        try:
            now = read_tags(path, fmt)
        except Exception as exc:  # unreadable or damaged tags: leave the file alone
            item.note = f"skipped: could not read its tags ({type(exc).__name__})"
            changes.append(item)
            continue
        for name, value in wanted(session, index, number, count, title, artist).items():
            if now[name] != value:
                item.changes[name] = (now[name], value)
        if cover and now["cover"] != _sha(cover):
            item.cover_changed = True
        exported_title = str(entry.get("title", ""))
        exported_artist = str(entry.get("artist", ""))
        item.outside_edit = bool(
            (now["title"] and exported_title and now["title"] != exported_title)
            or (now["artist"] and exported_artist and now["artist"] != exported_artist)
        )
        if item.outside_edit and item.actionable:
            item.note = "its title or artist were changed outside The Ripper; not ticked"
        changes.append(item)
    return changes


def _audio_digest(path: Path) -> str:
    return export._sample_digest(path)


def apply(
    session: Session,
    chosen: list[FileChange],
    progress: Callable[[float, str], None] = lambda fraction, message: None,
) -> dict:
    """Write the chosen changes. Each file is verified before it replaces the original."""
    described = export.describe(session)
    count = len(described)
    cover = _cover_bytes(session)
    picture = None
    if cover:
        from ripper.intelligence import coverart

        try:
            width, height, mime = coverart.image_size(cover)
            picture = (cover, mime, width, height)
        except ValueError:
            picture = None
    results = []
    for n, item in enumerate(chosen):
        progress(n / max(1, len(chosen)), f"Updating {item.path.name}")
        record: dict = {"file": str(item.path), "before": {}, "after": {}, "ok": False}
        temp = item.path.with_name(f".{uuid.uuid4().hex}.retag{item.path.suffix}")
        try:
            if not item.actionable:
                record["error"] = item.note or "nothing to change"
                results.append(record)
                continue
            number, title, artist = described[item.index]
            planned = export.PlannedTrack(
                session.segments[item.index].start,
                session.segment_end(item.index),
                item.path,
                number,
                title,
                artist,
                item.index,
            )
            record["before"] = read_tags(item.path, item.fmt)
            before_digest = _audio_digest(item.path)
            shutil.copy2(item.path, temp)
            _write(session, temp, item.fmt, planned, count, picture)
            if _audio_digest(temp) != before_digest:
                raise OSError("the audio changed while writing tags; the file was left untouched")
            record["after"] = read_tags(temp, item.fmt)
            os.replace(temp, item.path)
            record["ok"] = True
        except Exception as exc:  # one bad file must not stop the rest
            record["error"] = str(exc)
        finally:
            temp.unlink(missing_ok=True)
        results.append(record)
    report = {
        "retagged_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": session.id,
        "files": results,
    }
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (session.folder / f"retag-{stamp}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report


def _write(
    session: Session,
    path: Path,
    fmt: str,
    track: export.PlannedTrack,
    count: int,
    picture: tuple[bytes, str, int, int] | None,
) -> None:
    if fmt == "flac":
        tags = {**export._comments(session, track, count)}
        flactags.write(
            path,
            tags,
            flactags.Picture(*picture) if picture else None,
            keep_pictures=picture is None,
        )
    elif fmt in ("ogg", "opus"):
        vorbis.write_tags(path, fmt, export._comments(session, track, count), picture, merge=True)
    else:
        cover = (picture[0], picture[1]) if picture else None
        mp3.write_tags(path, export._id3_tags(session, track, count), cover, fmt, merge=True)
