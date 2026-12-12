"""Cut tracks out of a master. The master is only ever opened for reading."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import soundfile as sf

from ripper.intelligence import coverart
from ripper.storage import flactags, naming
from ripper.storage.session import Session

FORMATS = {"flac": "FLAC", "wav": "WAV", "aiff": "AIFF"}
SUBTYPES = {"int16": "PCM_16", "int24": "PCM_24", "int32": "PCM_32"}
BLOCK = 65536


@dataclass(frozen=True)
class PlannedTrack:
    start: int
    end: int
    path: Path
    number: int
    title: str
    artist: str
    index: int = 0  # position in session.segments


def plan(session: Session, destination: Path, template: str, fmt: str) -> list[PlannedTrack]:
    """Decide file names without writing anything (this is also the dry run)."""
    if fmt not in FORMATS:
        raise ValueError(f"unsupported export format: {fmt}")
    if not sf.check_format(FORMATS[fmt], SUBTYPES[session.sample_format]):
        raise ValueError(
            f"{fmt.upper()} cannot hold {session.sample_format} audio here; choose WAV or AIFF"
        )
    tracks: list[PlannedTrack] = []
    taken: set[str] = set()
    number = 0
    for index, segment in enumerate(session.segments):
        end = session.segment_end(index)
        if not segment.include or end <= segment.start:
            continue
        number += 1
        title = segment.title or f"Track {number:02d}"
        artist = segment.artist or session.album_artist or "Unknown Artist"
        relative = naming.render(
            template,
            {
                "album_artist": session.album_artist or "Unknown Artist",
                "album": session.album or "Unknown Album",
                "year": session.year,
                "disc": session.disc,
                "track": number,
                "artist": artist,
                "title": title,
            },
        )
        base = Path(destination) / relative
        path = base.with_name(f"{base.name}.{fmt}")
        copy = 2
        while path.exists() or str(path).casefold() in taken:
            path = base.with_name(f"{base.name} ({copy}).{fmt}")
            copy += 1
        taken.add(str(path).casefold())
        tracks.append(PlannedTrack(segment.start, end, path, number, title, artist, index))
    if not tracks:
        raise ValueError("no tracks are selected for export")
    return tracks


def run(
    session: Session,
    tracks: list[PlannedTrack],
    fmt: str,
    progress: Callable[[float, str], None] = lambda fraction, message: None,
) -> dict:
    """Write each track, read it back and compare samples before reporting success.

    ``progress`` may raise to cancel; finished tracks stay, the one in progress
    is removed.
    """
    total = sum(t.end - t.start for t in tracks)
    done = 0
    written = []
    warnings: list[str] = []
    cover = _load_cover(session, warnings)
    for track in tracks:
        track.path.parent.mkdir(parents=True, exist_ok=True)
        temp = track.path.with_name(f".{uuid.uuid4().hex}.partial")
        try:
            expected = hashlib.sha256()
            with sf.SoundFile(session.master) as master:
                master.seek(track.start)
                with sf.SoundFile(
                    temp,
                    "w",
                    session.samplerate,
                    session.channels,
                    SUBTYPES[session.sample_format],
                    format=FORMATS[fmt],
                ) as out:
                    _tag(out, session, track)
                    remaining = track.end - track.start
                    while remaining:
                        block = master.read(min(BLOCK, remaining), dtype="int32", always_2d=True)
                        if not len(block):
                            raise OSError("the master is shorter than the track boundaries")
                        out.write(block)
                        expected.update(block.tobytes())
                        remaining -= len(block)
                        done += len(block)
                        progress(done / total, f"Writing {track.path.name}")
            if fmt == "flac":
                flactags.write(temp, _vorbis_tags(session, track, len(tracks)), cover)
            if _sample_digest(temp) != expected.hexdigest():
                raise OSError(f"verification failed for {track.path.name}")
            _publish(temp, track.path)
        finally:
            temp.unlink(missing_ok=True)
        written.append(
            {
                "file": str(track.path),
                "start_frame": track.start,
                "end_frame": track.end,
                "title": track.title,
                "artist": track.artist,
                "verified": True,
            }
        )
    _write_cover_files(session, tracks, warnings)
    report = {
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": session.id,
        "master_sha256": session.master_sha256,
        "source_format": session.source_format,
        "release": session.release or None,
        "artwork": session.artwork or None,
        "warnings": warnings,
        "format": fmt,
        "processing": "none (sample-exact copy of the master)",
        "capture_gaps": session.gaps,
        "tracks": written,
    }
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (session.folder / f"export-{stamp}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_cue(session)
    return report


def _vorbis_tags(session: Session, track: PlannedTrack, count: int) -> dict[str, str]:
    segment = session.segments[track.index]
    tags = {
        "ALBUMARTIST": session.album_artist,
        "TRACKTOTAL": str(count),
        "DISCNUMBER": str(session.disc),
    }
    release = session.release
    if release.get("provider") == "musicbrainz":
        tags.update(
            {
                "MUSICBRAINZ_ALBUMID": release.get("mbid", ""),
                "MUSICBRAINZ_RELEASEGROUPID": release.get("release_group_id", ""),
                "LABEL": release.get("label", ""),
                "CATALOGNUMBER": release.get("catalog_number", ""),
                "BARCODE": release.get("barcode", ""),
                "RELEASECOUNTRY": release.get("country", ""),
                # Picard's names: "TRACKID" is the recording, "RELEASETRACKID" the track.
                "MUSICBRAINZ_TRACKID": segment.recording_mbid,
                "MUSICBRAINZ_RELEASETRACKID": segment.track_mbid,
            }
        )
    return {k: v for k, v in tags.items() if v}


def _load_cover(session: Session, warnings: list[str]) -> flactags.Picture | None:
    path = session.artwork.get("path")
    if not path:
        return None
    try:
        data = Path(path).read_bytes()
        width, height, mime = coverart.image_size(data)
    except (OSError, ValueError) as exc:
        warnings.append(f"The chosen cover could not be used: {exc}")
        return None
    if len(data) > flactags.MAX_BLOCK - 1024:
        warnings.append("The cover is too large to embed in FLAC; it was saved next to the tracks")
        return None
    return flactags.Picture(data, mime, width, height)


def _write_cover_files(session: Session, tracks: list[PlannedTrack], warnings: list[str]) -> None:
    """Put the cover beside the tracks (cover.jpg/png), never replacing a file."""
    path = session.artwork.get("path")
    if not path or not Path(path).is_file():
        return
    suffix = Path(path).suffix.lower()
    for folder in {t.path.parent for t in tracks}:
        target = folder / f"cover{suffix}"
        try:
            with open(target, "xb") as handle:
                handle.write(Path(path).read_bytes())
        except FileExistsError:
            continue
        except OSError as exc:
            warnings.append(f"Could not write {target.name}: {exc}")


def _tag(out: sf.SoundFile, session: Session, track: PlannedTrack) -> None:
    tags = {
        "title": track.title,
        "artist": track.artist,
        "album": session.album,
        "date": session.year,
        "genre": session.genre,
        "tracknumber": str(track.number),
        "comment": f"Source: {session.source_format}",
        "software": "The Ripper",
    }
    for name, value in tags.items():
        if value:
            setattr(out, name, value)


def _sample_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with sf.SoundFile(path) as file:
        while len(block := file.read(BLOCK, dtype="int32", always_2d=True)):
            digest.update(block.tobytes())
    return digest.hexdigest()


def _publish(temp: Path, final: Path) -> None:
    """Move into place without ever replacing an existing file."""
    try:
        os.link(temp, final)
    except FileExistsError:
        raise
    except OSError:  # filesystem without hard links (e.g. exFAT)
        if final.exists():
            raise FileExistsError(final) from None
        os.rename(temp, final)


def write_cue(session: Session) -> Path:
    """Describe the continuous master's track boundaries (1/75 s resolution)."""

    def clean(text: str) -> str:
        return text.replace('"', "'").replace("\n", " ")

    lines = []
    if session.album_artist:
        lines.append(f'PERFORMER "{clean(session.album_artist)}"')
    if session.album:
        lines.append(f'TITLE "{clean(session.album)}"')
    lines.append(f'FILE "{session.master.name}" WAVE')
    for number, segment in enumerate(session.segments, 1):
        ticks = segment.start * 75 // session.samplerate
        minutes, seconds, frames = ticks // 4500, ticks // 75 % 60, ticks % 75
        lines.append(f"  TRACK {number:02d} AUDIO")
        lines.append(f'    TITLE "{clean(segment.title or f"Track {number:02d}")}"')
        if segment.artist:
            lines.append(f'    PERFORMER "{clean(segment.artist)}"')
        lines.append(f"    INDEX 01 {minutes:02d}:{seconds:02d}:{frames:02d}")
    path = session.folder / "master.cue"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
