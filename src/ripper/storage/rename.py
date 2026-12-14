"""Rename and move exported files so their names match the corrected metadata.

The new name is the naming template applied to the session's current metadata, under the
folder the files were exported to. Nothing is overwritten: a name that is taken gets
" (2)", " (3)" ... like at export time. Every move is done in two steps (to a temporary
name, then to the final one) so tracks that swap places cannot collide, and if any step fails
the ones already done are put back. ``.lrc`` and ``.txt`` lyrics files beside a track move
with it, ``cover.jpg``/``cover.png`` are copied into a new album folder (never moved, other
tracks may still use the old one), and folders left empty are removed.

Every rename is written to ``rename-*.json`` in the session folder (old and new path), which
is also how re-tagging still finds a file afterwards and how ``undo`` puts things back.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ripper.storage import export, naming, retag
from ripper.storage.retag import current_path, moves_map  # noqa: F401 (re-exported)
from ripper.storage.session import Session

SIDECARS = (".lrc", ".txt")
COVERS = ("cover.jpg", "cover.jpeg", "cover.png")


@dataclass
class Move:
    old: Path
    new: Path
    note: str = ""  # why it is skipped

    @property
    def actionable(self) -> bool:
        return not self.note and self.old != self.new


def plan(session: Session, root: Path, template: str) -> list[Move]:
    """New names for the exported files that still exist. Writes nothing."""
    described = export.describe(session)
    by_start = {session.segments[i].start: i for i in described}
    found = retag.exported_files(session)
    olds = {path for path, _ in found}
    taken: set[str] = set()
    moves: list[Move] = []
    for path, entry in found:
        index = by_start.get(entry.get("start_frame", -1))
        if index is None:
            moves.append(Move(path, path, "skipped: this recording no longer has that track"))
            continue
        try:
            path.relative_to(root)
        except ValueError:
            moves.append(Move(path, path, "skipped: not inside the export folder"))
            continue
        number, title, artist = described[index]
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
        base = root / relative
        target = base.with_name(f"{base.name}{path.suffix}")
        copy = 2
        while str(target).casefold() in taken or (
            target.exists() and target not in olds and not _same_file(target, path)
        ):
            target = base.with_name(f"{base.name} ({copy}){path.suffix}")
            copy += 1
        taken.add(str(target).casefold())
        moves.append(Move(path, target))
    return moves


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def _prune(folder: Path, root: Path) -> None:
    """Remove folders left empty (apart from a cover) up to, not including, ``root``."""
    while folder != root and root in folder.parents:
        try:
            leftovers = [p for p in folder.iterdir() if p.name.lower() not in COVERS]
        except OSError:
            return
        if leftovers:
            return
        try:
            for cover in folder.iterdir():
                cover.unlink()
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def apply(
    session: Session,
    root: Path,
    chosen: list[Move],
    move_in_library: Callable[[Path, Path], None] = lambda old, new: None,
    progress: Callable[[float, str], None] = lambda fraction, message: None,
) -> dict:
    """Do the moves. All succeed or every step already taken is reversed."""
    chosen = [m for m in chosen if m.actionable]
    steps: list[tuple[Path, Path]] = []  # (from, to), in the order they happened
    done: list[Move] = []
    error = ""

    def mv(source: Path, target: Path) -> None:
        if target.exists() and not _same_file(source, target):
            raise OSError(f"{target.name} appeared meanwhile; nothing was overwritten")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(source, target)
        steps.append((source, target))

    try:
        staged: list[tuple[Move, Path]] = []
        for n, move in enumerate(chosen):
            progress(n / max(1, 2 * len(chosen)), f"Preparing {move.old.name}")
            temp = move.old.with_name(f".{uuid.uuid4().hex}.rename{move.old.suffix}")
            mv(move.old, temp)
            staged.append((move, temp))
        for n, (move, temp) in enumerate(staged):
            progress((len(chosen) + n) / max(1, 2 * len(chosen)), f"Renaming {move.new.name}")
            mv(temp, move.new)
            for suffix in SIDECARS:
                side = move.old.with_suffix(suffix)
                if side.is_file() and not move.new.with_suffix(suffix).exists():
                    mv(side, move.new.with_suffix(suffix))
            done.append(move)
    except OSError as exc:
        error = f"{exc}; the files were put back"
        for source, target in reversed(steps):
            try:
                os.rename(target, source)
            except OSError:
                error += f" (could not restore {source.name})"
        done = []
    for move in done:
        _copy_cover(move)
        move_in_library(move.old, move.new)
        _prune(move.old.parent, root)
    report = {
        "renamed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": session.id,
        "error": error,
        "moves": [{"old": str(m.old), "new": str(m.new), "ok": m in done} for m in chosen],
    }
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (session.folder / f"rename-{stamp}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report


def _copy_cover(move: Move) -> None:
    if move.old.parent == move.new.parent:
        return
    for name in COVERS:
        source, target = move.old.parent / name, move.new.parent / name
        if source.is_file() and not any((move.new.parent / c).exists() for c in COVERS):
            shutil.copy2(source, target)
            return


def undo(
    session: Session,
    report_path: Path,
    root: Path,
    move_in_library: Callable[[Path, Path], None] = lambda old, new: None,
) -> dict:
    """Put the files of one rename report back where they were, if their old names are free."""
    data = json.loads(report_path.read_text(encoding="utf-8"))
    back = [
        Move(Path(m["new"]), Path(m["old"]))
        for m in data.get("moves", [])
        if m.get("ok") and Path(m["new"]).is_file() and not Path(m["old"]).exists()
    ]
    result = apply(session, root, back, move_in_library)
    if not result["error"]:
        data["undone"] = True
        report_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return result
