"""A recording session: an immutable ``master.wav`` plus an editable ``session.json``.

Track boundaries are stored as a list of segments, each knowing only where it
starts; it ends where the next begins. Editing boundaries therefore can never
create gaps or overlaps, and never touches the audio.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

from ripper import wav
from ripper.filelock import FileLock

SOURCE_FORMATS = (
    "unknown",
    "vinyl",
    "shellac",
    "cassette",
    "8-track",
    "reel-to-reel",
    "cd",
    "digital",
)
MANIFEST = "session.json"
MASTER = "master.wav"
CHECKSUM = "master.sha256"
RESTORATION = "restoration.json"
SCHEMA = 2


@dataclass
class Segment:
    start: int
    title: str = ""
    artist: str = ""
    include: bool = True
    method: str = "start"  # start | recording-marker | manual | silence
    confidence: str = ""
    evidence: str = ""
    edited: bool = False
    recording_mbid: str = ""
    track_mbid: str = ""
    # field name -> who set it ("user" or a provider name); user entries are protected
    provenance: dict[str, str] = field(default_factory=dict)


@dataclass
class Session:
    folder: Path
    id: str
    created: str
    status: str = "recording"  # recording | complete | recovered | partial
    samplerate: int = 44100
    channels: int = 2
    sample_format: str = "int24"
    device: str = ""
    source_format: str = "unknown"
    notes: str = ""
    album: str = ""
    album_artist: str = ""
    year: str = ""
    genre: str = ""
    disc: int = 1
    frames: int = 0
    problem: str = ""
    gaps: list[dict[str, int]] = field(default_factory=list)
    release: dict = field(default_factory=dict)  # the accepted release, with its evidence
    artwork: dict = field(default_factory=dict)  # the chosen cover, with its provenance
    provenance: dict[str, str] = field(default_factory=dict)
    segments: list[Segment] = field(default_factory=lambda: [Segment(0)])

    @property
    def master(self) -> Path:
        return self.folder / MASTER

    @property
    def master_sha256(self) -> str:
        """Checksum of the master, kept in its own file so edits never race it."""
        try:
            return (self.folder / CHECKSUM).read_text(encoding="ascii").split()[0]
        except (OSError, IndexError):
            return ""

    def store_checksum(self, digest: str) -> None:
        (self.folder / CHECKSUM).write_text(f"{digest}  {MASTER}\n", encoding="ascii")

    @property
    def restoration(self) -> dict:
        """The current click-repair result (kept in its own file, so no session save races it)."""
        try:
            data = json.loads((self.folder / RESTORATION).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return (
            data
            if isinstance(data, dict) and (self.folder / data.get("file", "")).is_file()
            else {}
        )

    def set_restoration(self, data: dict) -> None:
        temp = self.folder / (RESTORATION + ".tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.folder / RESTORATION)

    def clear_restoration(self) -> None:
        (self.folder / RESTORATION).unlink(missing_ok=True)

    @property
    def export_source(self) -> Path:
        """Where exports read from: the repaired copy if one is chosen, else the master."""
        info = self.restoration
        if info and info.get("use_for_export"):
            return self.folder / info["file"]
        return self.master

    @property
    def duration(self) -> float:
        return self.frames / self.samplerate

    @property
    def label(self) -> str:
        return self.album or self.folder.name

    @classmethod
    def create(cls, root: Path, **values) -> Session:
        now = datetime.now().astimezone()
        base = now.strftime("%Y-%m-%d_%H%M%S")
        folder = Path(root) / base
        counter = 2
        while True:
            try:
                folder.mkdir(parents=True)
                break
            except FileExistsError:
                folder = Path(root) / f"{base}_{counter}"
                counter += 1
        session = cls(
            folder=folder, id=uuid.uuid4().hex, created=now.isoformat(timespec="seconds"), **values
        )
        session.save()
        return session

    @classmethod
    def load(cls, folder: Path) -> Session:
        data = json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8"))
        data.pop("schema", None)
        known = {f.name for f in fields(Segment)}
        data["segments"] = [
            Segment(**{k: v for k, v in s.items() if k in known}) for s in data["segments"]
        ]
        own = {f.name for f in fields(cls)}
        return cls(folder=Path(folder), **{k: v for k, v in data.items() if k in own})

    def save(self) -> None:
        data = asdict(self)
        del data["folder"]
        data["schema"] = SCHEMA
        temp = self.folder / (MANIFEST + ".tmp")
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, self.folder / MANIFEST)

    # -- fields and where they came from -----------------------------------

    ALBUM_FIELDS = ("album", "album_artist", "year", "genre")
    TRACK_FIELDS = ("title", "artist")

    def set_album_field(self, name: str, value: str, source: str = "user") -> bool:
        """Set a release-level field; returns True if it changed. A user edit locks the field."""
        if name not in self.ALBUM_FIELDS:
            raise ValueError(f"unknown field {name}")
        changed = getattr(self, name) != value
        setattr(self, name, value)
        if changed or source == "user":
            self.provenance[name] = source
        return changed

    def set_track_field(self, index: int, name: str, value: str, source: str = "user") -> bool:
        if name not in self.TRACK_FIELDS:
            raise ValueError(f"unknown field {name}")
        segment = self.segments[index]
        changed = getattr(segment, name) != value
        setattr(segment, name, value)
        if changed or source == "user":
            segment.provenance[name] = source
        return changed

    # -- boundaries -------------------------------------------------------

    def segment_end(self, index: int) -> int:
        if index + 1 < len(self.segments):
            return self.segments[index + 1].start
        return self.frames

    def add_split(
        self, frame: int, method: str = "manual", confidence: str = "", evidence: str = ""
    ) -> int | None:
        """Split at ``frame``. Returns the new segment index, or None if not possible."""
        if frame <= 0 or (self.status != "recording" and frame >= self.frames):
            return None
        if any(s.start == frame for s in self.segments):
            return None
        segment = Segment(frame, method=method, confidence=confidence, evidence=evidence)
        self.segments.append(segment)
        self.segments.sort(key=lambda s: s.start)
        return next(i for i, s in enumerate(self.segments) if s is segment)

    def remove_split(self, index: int) -> None:
        """Merge segment ``index`` into the one before it."""
        if index <= 0:
            raise ValueError("the first track starts at the beginning of the recording")
        del self.segments[index]

    def move_split(self, index: int, frame: int) -> int:
        """Move the start of segment ``index``, staying between its neighbours."""
        if index <= 0:
            raise ValueError("the first track starts at the beginning of the recording")
        low = self.segments[index - 1].start + 1
        high = self.segment_end(index) - 1
        frame = max(low, min(frame, high))
        self.segments[index].start = frame
        self.segments[index].edited = True
        return frame

    # -- lifecycle --------------------------------------------------------

    def finalise(self, frames: int, status: str, problem: str = "") -> None:
        self.frames = frames
        self.status = status
        self.problem = problem
        self.segments = [s for s in self.segments if s.start == 0 or s.start < frames]
        self.save()
        protect(self.master)


def protect(path: Path) -> None:
    """Mark a finished master read-only."""
    if path.exists():
        os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)


def sha256_file(path: Path, progress: Callable[[float], None] | None = None) -> str:
    digest = hashlib.sha256()
    total = max(1, path.stat().st_size)
    done = 0
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
            done += len(block)
            if progress:
                progress(done / total)
    return digest.hexdigest()


def list_sessions(root: Path) -> tuple[list[Session], list[str]]:
    """All readable sessions, newest first, plus a message for each unreadable one."""
    sessions, problems = [], []
    if not Path(root).is_dir():
        return [], []
    for manifest in Path(root).glob(f"*/{MANIFEST}"):
        try:
            sessions.append(Session.load(manifest.parent))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            problems.append(f"{manifest.parent.name}: {exc}")
    sessions.sort(key=lambda s: s.created, reverse=True)
    return sessions, problems


def recover_interrupted(root: Path) -> list[Session]:
    """Repair recordings whose writer died. Live recordings are left alone."""
    recovered = []
    for session in list_sessions(root)[0]:
        if session.status != "recording":
            continue
        lock = FileLock(session.master.with_suffix(".lock"))
        if not lock.acquire():
            continue
        try:
            if not session.master.exists():
                session.status = "partial"
                session.problem = "recording ended before any audio was written"
                session.save()
            else:
                frames = wav.repair(session.master)
                session.finalise(frames, "recovered", "recording was interrupted")
            recovered.append(session)
        except (OSError, ValueError) as exc:
            session.problem = f"could not recover: {exc}"
            session.save()
        finally:
            lock.release()
    return recovered
