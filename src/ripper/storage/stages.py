"""The chain of restoration stages applied to a recording, each a new file.

Order matters, so it is fixed: click repair first (clicks would otherwise ring through the
filters), then the rumble/hum filter, then hiss reduction. Each stage reads the output of the
stage before it (or the original capture) and writes a new ``restored-*.wav`` plus a
``-difference.flac`` of exactly what it changed. ``master.wav`` is never opened for writing.

``restoration.json`` in the session folder records the chain. Running a stage again replaces
it and removes the stages after it, because their input has changed.
"""

from __future__ import annotations

from pathlib import Path

from ripper.storage.session import Session

ORDER = ("clicks", "filters", "hiss")
TITLES = {"clicks": "Click repair", "filters": "Rumble and hum", "hiss": "Hiss reduction"}


def chain(session: Session) -> list[dict]:
    """The stages in order; also understands the single-stage file older versions wrote."""
    info = session.restoration
    if not info:
        return []
    if "stages" in info:
        return list(info["stages"])
    return [
        {
            "stage": "clicks",
            "label": f"Click repair ({info.get('profile', '')})",
            "file": info["file"],
            "difference": info.get("difference", ""),
            "report": info.get("report", ""),
            "summary": f"{info.get('repairs', 0)} clicks repaired",
            "created": info.get("created", ""),
        }
    ]


def input_for(session: Session, stage: str) -> Path:
    """What ``stage`` should read: the output of the last stage before it, else the master."""
    before = [s for s in chain(session) if ORDER.index(s["stage"]) < ORDER.index(stage)]
    return session.folder / before[-1]["file"] if before else session.master


def commit(session: Session, entry: dict) -> list[str]:
    """Record a finished stage; returns the labels of later stages removed because of it."""
    info = session.restoration
    position = ORDER.index(entry["stage"])
    old = chain(session)
    keep = [s for s in old if ORDER.index(s["stage"]) < position]
    dropped = [s for s in old if ORDER.index(s["stage"]) >= position]
    session.set_restoration(
        {
            "file": entry["file"],
            "use_for_export": info.get("use_for_export", True) if info else True,
            "stages": [*keep, entry],
        }
    )
    _delete(session, dropped)
    return [s["label"] for s in dropped if s["stage"] != entry["stage"]]


def discard(session: Session) -> None:
    """Back to the original: forget the chain and delete its derived files."""
    old = chain(session)
    session.clear_restoration()
    _delete(session, old)


def labels(session: Session) -> list[str]:
    return [s["label"] for s in chain(session)]


def _delete(session: Session, stages: list[dict]) -> None:
    for s in stages:
        for key in ("file", "difference"):
            if s.get(key):
                (session.folder / s[key]).unlink(missing_ok=True)
