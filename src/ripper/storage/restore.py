"""Click repair of a whole recording, as a new file next to the untouched master.

Writes three things into the session folder, never over anything:

* ``restored-<stamp>.wav``: the master with only the confidently detected clicks rewritten
* ``restored-<stamp>-difference.flac``: original minus restored, so you can listen to exactly
  what was removed (silent where nothing changed; 24-bit, saturating at full scale)
* ``restore-<stamp>.json``: every candidate with its confidence and what was done

Every sample outside a reported repair is checked to be bit-identical to the master before the
result is published. If nothing needs repairing, no audio file is written at all.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from ripper.analysis import clicks
from ripper.storage.session import Session

BITS = {"int16": 16, "int24": 24, "int32": 32}
SUBTYPE = {"int16": "PCM_16", "int24": "PCM_24", "int32": "PCM_32"}
SCALE = float(2**31)
MAX_LISTED = 50000
NOTE = (
    "Thresholds and confidence weights are starting points tuned on synthetic material; "
    "confidence is a score, not a probability. Reconstruction is per channel."
)


def _quantise(values: np.ndarray, bits: int) -> np.ndarray:
    step = 2 ** (32 - bits)
    q = np.rint(values * SCALE / step) * step
    return np.clip(q, -(2.0**31), 2.0**31 - step).astype(np.int64)


def run(
    session: Session,
    profile_id: str = clicks.DEFAULT_PROFILE,
    progress: Callable[[float, str], None] = lambda fraction, message: None,
) -> dict:
    """Repair clicks in the master; returns the report (``report["file"]`` is None if no change)."""
    profile = clicks.PROFILES[profile_id]
    bits = BITS[session.sample_format]
    floor = 2.0 ** -(bits - 2)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = session.folder
    final = folder / f"restored-{stamp}.wav"
    final_diff = folder / f"restored-{stamp}-difference.flac"
    tag = uuid.uuid4().hex
    temp = folder / f".{tag}.restored.partial"
    temp_diff = folder / f".{tag}.difference.partial"
    events: list[clicks.Event] = []
    channels = session.channels
    size = session.master.stat().st_size
    wav_format = "RF64" if size > 3_500_000_000 else "WAV"
    clipped = 0
    try:
        with (
            sf.SoundFile(session.master) as src,
            sf.SoundFile(
                temp,
                "w",
                session.samplerate,
                channels,
                SUBTYPE[session.sample_format],
                format=wav_format,
            ) as out,
            sf.SoundFile(
                temp_diff, "w", session.samplerate, channels, "PCM_24", format="FLAC"
            ) as diff,
        ):
            total = src.frames
            pending = np.zeros((clicks.CONTEXT, channels), dtype=np.int64)
            pending_mask = np.zeros((clicks.CONTEXT, channels), dtype=bool)
            for start in range(0, total, clicks.BLOCK):
                core_end = min(start + clicks.BLOCK, total)
                lo = max(0, start - clicks.CONTEXT)
                hi = min(total, core_end + clicks.CONTEXT)
                src.seek(lo)
                raw = src.read(hi - lo, dtype="int32", always_2d=True)
                chunk = raw.astype("float64") / SCALE
                work, found = clicks.process_block(
                    chunk, (start - lo, core_end - lo), lo, profile, session.samplerate, floor
                )
                events.extend(found)
                changed = work != chunk
                c0, c1 = start - lo, core_end - lo
                original = raw[c0:c1].astype(np.int64)
                result = original.copy()
                # repairs carried over from the previous block's tail
                n = min(len(result), len(pending))
                result[:n][pending_mask[:n]] = pending[:n][pending_mask[:n]]
                pending_mask[:] = False
                if changed.any():
                    new = _quantise(work, bits)
                    core = changed[c0:c1]
                    result[core] = new[c0:c1][core]
                    tail = changed[c1:]
                    m = min(len(tail), len(pending))
                    pending[:m][tail[:m]] = new[c1 : c1 + m][tail[:m]]
                    pending_mask[:m] = tail[:m]
                out.write(result.astype("int32"))
                d = np.clip((original - result) >> 8, -(2**23) + 1, 2**23 - 1)
                clipped += int((np.abs(original - result) >> 8 >= 2**23).sum())
                diff.write((d << 8).astype("int32"))
                progress(core_end / total, "Repairing clicks")
        repairs = [e for e in events if e.action.startswith("repaired")]
        report = _report(session, profile, events, repairs, clipped, stamp)
        if not repairs:
            report["file"] = None
            report["difference"] = None
            _write_report(folder, stamp, report)
            return report
        _verify(session.master, temp, repairs, channels)
        report["verified"] = "every sample outside the listed repairs is identical to the master"
        temp.replace(final)
        temp_diff.replace(final_diff)
        report["file"], report["difference"] = final.name, final_diff.name
        _write_report(folder, stamp, report)
    finally:
        temp.unlink(missing_ok=True)
        temp_diff.unlink(missing_ok=True)
    previous = session.restoration
    session.set_restoration(
        {
            "profile": profile.id,
            "file": final.name,
            "difference": final_diff.name,
            "report": f"restore-{stamp}.json",
            "repairs": len(repairs),
            "created": report["created"],
            "use_for_export": True,
        }
    )
    for key in ("file", "difference"):  # superseded derived files; the master is never touched
        if previous.get(key) and previous[key] != session.restoration.get(key):
            (folder / previous[key]).unlink(missing_ok=True)
    return report


def _report(
    session: Session,
    profile: clicks.Profile,
    events: list[clicks.Event],
    repairs: list[clicks.Event],
    clipped: int,
    stamp: str,
) -> dict:
    counts: dict[str, int] = {}
    for e in events:
        counts[e.action] = counts.get(e.action, 0) + 1
    listed = sorted(events, key=lambda e: (e.start, e.channel))
    return {
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "session": session.id,
        "master_sha256": session.master_sha256,
        "profile": profile.id,
        "settings": {
            "k_high": profile.k_high,
            "k_low": profile.k_low,
            "max_ms": profile.max_ms,
            "repair_at": profile.repair_at,
            "maybe_at": profile.maybe_at,
            "maybe_margin_db": profile.maybe_margin_db,
        },
        "candidates": len(events),
        "counts": counts,
        "repaired_samples": sum(e.end - e.start for e in repairs),
        "difference_clipped_samples": clipped,
        "note": NOTE,
        "events": [e.as_dict() for e in listed[:MAX_LISTED]],
        "events_truncated": len(listed) > MAX_LISTED,
    }


def _write_report(folder: Path, stamp: str, report: dict) -> None:
    path = folder / f"restore-{stamp}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def _verify(master: Path, restored: Path, repairs: list[clicks.Event], channels: int) -> None:
    """Outside the repairs the two files must match sample for sample."""
    spans: list[list[tuple[int, int]]] = [[] for _ in range(channels)]
    for e in repairs:
        spans[e.channel].append((e.start, e.end))
    block = 1 << 18
    with sf.SoundFile(master) as a, sf.SoundFile(restored) as b:
        if a.frames != b.frames:
            raise OSError("the repaired file has a different length")
        for start in range(0, a.frames, block):
            x = a.read(block, dtype="int32", always_2d=True)
            y = b.read(block, dtype="int32", always_2d=True)
            differs = x != y
            if not differs.any():
                continue
            allowed = np.zeros_like(differs)
            for ch, items in enumerate(spans):
                for lo, hi in items:
                    if hi > start and lo < start + len(x):
                        allowed[max(0, lo - start) : hi - start, ch] = True
            if (differs & ~allowed).any():
                raise OSError("verification failed: audio changed outside the reported repairs")


def discard(session: Session) -> None:
    """Go back to the original: forget the repaired copy and delete its derived files."""
    info = session.restoration
    session.clear_restoration()
    for key in ("file", "difference"):
        if info.get(key):
            (session.folder / info[key]).unlink(missing_ok=True)
