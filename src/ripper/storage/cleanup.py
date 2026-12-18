"""Rumble/hum filtering and hiss reduction of a whole recording, as new files.

Each stage reads the previous stage's output (see ``stages``), writes
``restored-<stamp>-<stage>.wav`` and a ``-difference.flac`` of what it changed, and a JSON
report, and never touches ``master.wav``. Unlike click repair these change every sample, so
the check is not bit-exactness but: same length, finite, clipping counted, and the report says
how much the quiet and the loud passages changed.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from ripper.analysis import filters, hiss
from ripper.storage import stages
from ripper.storage.restore import BITS, SCALE, SUBTYPE, _quantise
from ripper.storage.session import Session

RUMBLE_CUTOFFS = (0, 15, 20, 30, 40)
DEFAULT_RUMBLE = 20
BLOCK = 1 << 20
Progress = Callable[[float, str], None]


def _reader(src: sf.SoundFile) -> Callable[[int, int], np.ndarray]:
    def read(lo: int, hi: int) -> np.ndarray:
        src.seek(lo)
        return src.read(hi - lo, dtype="float64", always_2d=True)

    return read


def _stage_name(stamp: str, stage: str) -> str:
    return f"restored-{stamp}-{stage}"


def _render(
    session: Session,
    source: Path,
    stage: str,
    stamp: str,
    process: Callable[
        [Callable[[int, int], np.ndarray], int, Callable[[int, np.ndarray], None]], None
    ],
) -> tuple[Path, Path, dict]:
    """Run ``process`` over ``source`` into temp files; returns their final paths and stats."""
    bits = BITS[session.sample_format]
    folder = session.folder
    base = _stage_name(stamp, stage)
    final, final_diff = folder / f"{base}.wav", folder / f"{base}-difference.flac"
    tag = uuid.uuid4().hex
    temp, temp_diff = folder / f".{tag}.out.partial", folder / f".{tag}.diff.partial"
    clipped = 0
    try:
        with (
            sf.SoundFile(source) as src,
            sf.SoundFile(
                temp,
                "w",
                session.samplerate,
                session.channels,
                SUBTYPE[session.sample_format],
                format="RF64" if source.stat().st_size > 3_500_000_000 else "WAV",
            ) as out,
            sf.SoundFile(
                temp_diff, "w", session.samplerate, session.channels, "PCM_24", format="FLAC"
            ) as diff,
        ):
            read = _reader(src)
            total = src.frames
            written = 0

            def on_block(start: int, block: np.ndarray) -> None:
                nonlocal clipped, written
                if start != written:
                    raise RuntimeError("blocks arrived out of order")
                if not np.isfinite(block).all():
                    raise ValueError("the filter produced invalid samples")
                wanted = block * SCALE
                clipped += int((np.abs(wanted) >= 2.0**31).sum())
                result = _quantise(block, bits)
                original = np.rint(read(start, start + len(block)) * SCALE).astype(np.int64)
                out.write(result.astype("int32"))
                d = np.clip((original - result) >> 8, -(2**23) + 1, 2**23 - 1)
                diff.write((d << 8).astype("int32"))
                written += len(block)

            process(read, total, on_block)
            if written != total:
                raise OSError("the output is shorter than the input")
        stats = _level_change(source, temp)
        stats["clipped_samples"] = clipped
        temp.replace(final)
        temp_diff.replace(final_diff)
    finally:
        temp.unlink(missing_ok=True)
        temp_diff.unlink(missing_ok=True)
    return final, final_diff, stats


def _level_change(before: Path, after: Path) -> dict:
    """Level change (dB) in the quietest and the loudest tenth of the recording."""
    n = 4096
    with sf.SoundFile(before) as a, sf.SoundFile(after) as b:
        count = min(400, max(1, a.frames // n))
        starts = np.linspace(0, max(0, a.frames - n), count).astype(int)
        levels = []
        for s in starts:
            a.seek(int(s))
            b.seek(int(s))
            x = a.read(n, dtype="float64", always_2d=True)
            y = b.read(n, dtype="float64", always_2d=True)
            levels.append((float((x**2).mean()), float((y**2).mean())))
    arr = np.array(levels) + 1e-30
    order = np.argsort(arr[:, 0])
    tenth = max(1, len(order) // 10)

    def change(rows: np.ndarray) -> float:
        return float(10 * np.log10(arr[rows, 1].sum() / arr[rows, 0].sum()))

    return {
        "level_change_quietest_tenth_db": round(change(order[:tenth]), 2),
        "level_change_loudest_tenth_db": round(change(order[-tenth:]), 2),
    }


def _finish(
    session: Session,
    stage: str,
    stamp: str,
    final: Path,
    final_diff: Path,
    report: dict,
    summary: str,
    label: str,
) -> dict:
    report_name = f"restore-{stamp}-{stage}.json"
    report.update(
        {
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "session": session.id,
            "master_sha256": session.master_sha256,
            "file": final.name,
            "difference": final_diff.name,
        }
    )
    (session.folder / report_name).write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    report["removed_later_stages"] = stages.commit(
        session,
        {
            "stage": stage,
            "label": label,
            "file": final.name,
            "difference": final_diff.name,
            "report": report_name,
            "summary": summary,
            "created": report["created"],
        },
    )
    return report


def run_filters(
    session: Session,
    rumble_hz: int = DEFAULT_RUMBLE,
    hum: bool = True,
    progress: Progress = lambda fraction, message: None,
) -> dict:
    """High-pass at ``rumble_hz`` (0 = off) and notch any steady mains hum found."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    source = stages.input_for(session, "filters")
    report: dict = {"stage": "filters", "rumble_hz": rumble_hz, "hum_detection": hum}
    with sf.SoundFile(source) as src:
        read, total = _reader(src), src.frames
        mains = 0.0
        lines: list[filters.HumLine] = []
        if hum:
            progress(0.0, "Looking for mains hum")
            mains, lines = filters.scan_hum(read, total, session.samplerate)
        notches = [(x.hz, x.cut_db) for x in lines if x.cut_db > 0]
        if rumble_hz:
            low, whole = filters.subsonic_db(read, total, session.samplerate, rumble_hz)
            report["below_cutoff_db"], report["overall_db"] = round(low, 1), round(whole, 1)
    report["mains_hz"] = mains
    report["hum_lines"] = [x.as_dict() for x in lines]
    if not notches and not rumble_hz:
        report.update({"file": None, "difference": None, "note": "no steady hum found"})
        (session.folder / f"restore-{stamp}-filters.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        return report
    taps = filters.kernel(session.samplerate, rumble_hz, notches)

    def process(read, total, on_block):
        filters.apply(read, total, taps, on_block, lambda f: progress(f, "Filtering"))

    final, final_diff, stats = _render(session, source, "filters", stamp, process)
    report.update(stats)
    parts = []
    if rumble_hz:
        parts.append(f"high-pass {rumble_hz} Hz")
    if notches:
        parts.append(f"hum notches at {', '.join(f'{hz:g}' for hz, _ in notches)} Hz")
    return _finish(
        session,
        "filters",
        stamp,
        final,
        final_diff,
        report,
        "; ".join(parts),
        "Rumble and hum (" + "; ".join(parts) + ")",
    )


def run_hiss(
    session: Session,
    strength: str = hiss.DEFAULT_STRENGTH,
    progress: Progress = lambda fraction, message: None,
) -> dict:
    """Reduce steady broadband hiss. Generic noise reduction, not a Dolby decoder."""
    option = hiss.STRENGTHS[strength]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    source = stages.input_for(session, "hiss")
    with sf.SoundFile(source) as src:
        progress(0.0, "Measuring the noise floor")
        noise = hiss.noise_profile(_reader(src), src.frames)
    report: dict = {
        "stage": "hiss",
        "strength": option.id,
        "limit_db": option.limit_db,
        "note": "Generic broadband noise reduction by spectral subtraction. Not Dolby or any "
        "other noise-reduction decoder.",
        "noise_floor_dbfs_per_band": _bands(noise, session.samplerate),
    }

    def process(read, total, on_block):
        hiss.apply(
            read, total, noise, option.limit_db, on_block, lambda f: progress(f, "Reducing hiss")
        )

    final, final_diff, stats = _render(session, source, "hiss", stamp, process)
    report.update(stats)
    return _finish(
        session,
        "hiss",
        stamp,
        final,
        final_diff,
        report,
        f"up to {option.limit_db:g} dB",
        f"Hiss reduction ({option.id})",
    )


def _bands(noise: np.ndarray, samplerate: int) -> dict[str, float]:
    freqs = np.fft.rfftfreq(hiss.N, 1 / samplerate)
    norm = hiss.N * float((hiss.WINDOW**2).sum())
    mean = noise.mean(axis=0)
    out = {}
    for lo, hi in ((0, 1000), (1000, 4000), (4000, 10000), (10000, samplerate / 2)):
        sel = (freqs >= lo) & (freqs < hi)
        out[f"{lo // 1000}-{int(hi) // 1000} kHz"] = round(
            float(10 * np.log10(2 * mean[sel].sum() / norm + 1e-20) + 3.0), 1
        )
    return out
