"""Automatic click repair: detection, safety rules, files written, export from the repair."""

import json

import numpy as np
import pytest
import soundfile as sf

from ripper.analysis import clicks
from ripper.core.jobs import Cancelled
from ripper.storage import export, naming, restore, stages
from ripper.storage.session import Session

RATE = 44100


def music(seconds=6.0, seed=1):
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    x = 0.2 * np.sin(2 * np.pi * 220 * t) + 0.1 * np.sin(2 * np.pi * 660 * t + 1)
    x += 0.05 * np.sin(2 * np.pi * 1750 * t) + 0.01 * rng.standard_normal(n)
    for k in range(int(seconds * 2) - 2):  # snare-like attacks: legitimate transients
        s = int((0.4 + k * 0.5) * RATE)
        x[s : s + 2000] += 0.5 * rng.standard_normal(2000) * np.exp(-np.arange(2000) / 300)
    return np.stack([x, 0.8 * x + 0.05 * np.roll(x, 3)], axis=1)


def with_clicks(clean, count=24, seed=2):
    rng = np.random.default_rng(seed)
    bad = clean.copy()
    where = []
    for i in range(count):
        s = int(rng.integers(5000, len(clean) - 5000))
        ch = i % 2
        amp = rng.choice([-1, 1]) * rng.uniform(0.3, 0.6)
        if i % 2 == 0:
            m = int(rng.integers(1, 4))
            bad[s : s + m, ch] += amp * rng.uniform(0.7, 1, m)
        else:
            m = int(rng.integers(20, 50))
            tt = np.arange(m)
            ring = np.exp(-tt / (RATE * 2e-4)) * np.sin(2 * np.pi * 4000 * tt / RATE)
            bad[s : s + m, ch] += amp * ring
        where.append((s, m, ch))
    return bad, where


def build(tmp_path, audio):
    session = Session.create(tmp_path / "Sessions", samplerate=RATE)
    sf.write(session.master, audio, RATE, subtype="PCM_24")
    session.finalise(len(audio), "complete")
    return session


def test_conservative_profile_repairs_obvious_clicks_and_leaves_music_alone(tmp_path):
    clean = music()
    bad, where = with_clicks(clean)
    session = build(tmp_path, bad)
    report = restore.run(session, "conservative")
    repaired = [e for e in report["events"] if e["action"].startswith("repaired")]
    assert len(repaired) >= len(where) // 2
    near = lambda e: any(  # noqa: E731
        e["channel"] == c and e["start_frame"] <= s + m + 4 and e["end_frame"] >= s - 4
        for s, m, c in where
    )
    assert all(near(e) for e in repaired), "a repair landed away from every injected click"
    restored, _ = sf.read(session.folder / report["file"], dtype="float64")
    before = np.linalg.norm(bad - clean)
    assert np.linalg.norm(restored - clean) < 0.8 * before


def test_audio_outside_the_reported_repairs_is_bit_identical(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)
    report = restore.run(session, "balanced")
    a, _ = sf.read(session.master, dtype="int32", always_2d=True)
    b, _ = sf.read(session.folder / report["file"], dtype="int32", always_2d=True)
    changed = a != b
    assert changed.any()
    allowed = np.zeros_like(changed)
    for e in report["events"]:
        if e["action"].startswith("repaired"):
            allowed[e["start_frame"] : e["end_frame"], e["channel"]] = True
    assert not (changed & ~allowed).any()
    assert report["verified"]


def test_the_master_is_never_modified(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)
    before = session.master.read_bytes()
    restore.run(session, "aggressive")
    assert session.master.read_bytes() == before


def test_difference_file_is_original_minus_restored(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)
    report = restore.run(session, "balanced")
    a, _ = sf.read(session.master, dtype="int32", always_2d=True)
    b, _ = sf.read(session.folder / report["file"], dtype="int32", always_2d=True)
    d, _ = sf.read(session.folder / report["difference"], dtype="int32", always_2d=True)
    assert np.array_equal(d >> 8, np.clip((a.astype("int64") - b) >> 8, -(2**23) + 1, 2**23 - 1))
    assert np.abs(d).max() > 0


def test_clean_audio_writes_no_file_and_leaves_nothing_behind(tmp_path):
    session = build(tmp_path, music())
    report = restore.run(session, "conservative")
    assert report["file"] is None and report["counts"].get("repaired", 0) == 0
    assert not session.restoration
    assert not list(session.folder.glob("restored-*")) and not list(
        session.folder.glob(".*partial")
    )
    assert list(session.folder.glob("restore-*.json"))  # the report still says what was seen


def test_conservative_does_not_touch_sharp_musical_attacks(tmp_path):
    session = build(tmp_path, music(seed=5))
    for profile in ("conservative", "balanced"):
        report = restore.run(session, profile)
        assert report["counts"].get("repaired", 0) == 0, profile


def test_wide_events_are_left_alone_and_reported(tmp_path):
    clean = music(3.0)
    bad = clean.copy()
    bad[40000:40600, 0] += 0.5 * np.hanning(600) * np.sin(np.arange(600))  # ~13 ms
    session = build(tmp_path, bad)
    report = restore.run(session, "conservative")
    assert not any(e["samples"] > 90 and e["action"] == "repaired" for e in report["events"])


def test_report_lists_confidence_and_reason(tmp_path):
    bad, _ = with_clicks(music(), count=12)
    session = build(tmp_path, bad)
    report = restore.run(session, "aggressive")
    assert report["profile"] == "aggressive" and report["note"]
    for event in report["events"]:
        assert {"confidence", "action", "audibility_margin_db", "stereo"} <= event.keys()
    saved = json.loads((session.folder / stages.chain(session)[-1]["report"]).read_text())
    assert saved["counts"] == report["counts"]


def test_rerun_replaces_the_derived_files_only(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)
    first = restore.run(session, "conservative")
    second = restore.run(session, "balanced")
    assert not (session.folder / first["file"]).exists()
    assert (session.folder / second["file"]).exists() and session.master.exists()
    restore.discard(session)
    assert not session.restoration and not list(session.folder.glob("restored-*"))


def test_cancelling_leaves_no_partial_files(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)

    def stop(fraction, message):
        if fraction > 0.3:
            raise Cancelled

    with pytest.raises(Cancelled):
        restore.run(session, "balanced", stop)
    assert not list(session.folder.glob("restored-*")) and not list(
        session.folder.glob(".*partial")
    )
    assert not session.restoration


def test_exports_come_from_the_repair_when_chosen(tmp_path):
    bad, _ = with_clicks(music())
    session = build(tmp_path, bad)
    session.set_track_field(0, "title", "One")
    restore.run(session, "balanced")
    assert session.export_source.name.startswith("restored-")
    tracks = export.plan(session, tmp_path / "out", naming.DEFAULT_TEMPLATE, "flac")
    report = export.run(session, tracks, "flac", source=session.export_source)
    exported, _ = sf.read(tracks[0].path, dtype="int32", always_2d=True)
    repaired, _ = sf.read(session.export_source, dtype="int32", always_2d=True)
    assert np.array_equal(exported, repaired[: len(exported)])
    assert report["click_repair"] == "balanced" and "Click repair" in report["processing"]
    info = session.restoration
    session.set_restoration({**info, "use_for_export": False})
    assert session.export_source == session.master


def test_ar_interpolation_recovers_a_damaged_tone():
    t = np.arange(4000) / RATE
    x = 0.3 * np.sin(2 * np.pi * 440 * t) + 0.1 * np.sin(2 * np.pi * 1320 * t)
    a = clicks.fit_ar(x, 32)
    damaged = x.copy()
    damaged[2000:2060] += 0.8
    est, method = clicks.reconstruct(damaged, 2000, 2060, a)
    assert method == "ar" and np.abs(est - x[2000:2060]).max() < 0.01


def test_every_profile_is_described():
    assert clicks.DEFAULT_PROFILE == "conservative"
    ks = [clicks.PROFILES[p].k_high for p in ("conservative", "balanced", "aggressive")]
    assert ks == sorted(ks, reverse=True)
    assert all(p.summary for p in clicks.PROFILES.values())


@pytest.mark.parametrize("offset", [-40, -20, -3, 0, 2])
def test_a_click_on_a_block_boundary_is_repaired_whole(tmp_path, offset):
    clean = music(3.0)
    bad = clean.copy()
    s = clicks.BLOCK * 3 + offset
    tt = np.arange(40)
    bad[s : s + 40, 0] += 0.5 * np.exp(-tt / 9) * np.sin(2 * np.pi * 4000 * tt / RATE)
    session = build(tmp_path, bad)
    report = restore.run(session, "balanced")
    near = [e for e in report["events"] if abs(e["start_frame"] - s) < 300]
    assert len(near) == 1 and near[0]["action"] == "repaired"  # one event, not split by the block
    restored, _ = sf.read(session.folder / report["file"], dtype="float64")
    first = slice(max(s, near[0]["start_frame"]), near[0]["end_frame"])
    # the sharp onset is repaired; a quiet, predictable ringing tail may remain (a known limit)
    assert np.abs(restored[first, 0] - clean[first, 0]).max() < 0.25


def test_dialog_repairs_in_the_background_and_reverts(tmp_path):
    import time

    from PySide6.QtWidgets import QApplication

    from ripper.core.coordinator import Coordinator
    from ripper.core.settings import Settings
    from ripper.engine.client import EngineClient
    from ripper.library.db import Database
    from ripper.ui.restoredialog import RestoreDialog

    app = QApplication.instance() or QApplication([])
    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    core = Coordinator(
        Settings(library_root=str(tmp_path / "lib")),
        Database(tmp_path / "db.sqlite"),
        engine,
        cache_dir=tmp_path / "cache",
    )
    try:
        bad, _ = with_clicks(music())
        session = build(tmp_path, bad)
        dialog = RestoreDialog(core, session)
        assert dialog.profile.currentData() == "conservative"  # the safe default
        assert not dialog.revert_button.isEnabled()
        dialog.start_clicks()
        deadline = time.time() + 30
        while not session.restoration and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
        assert session.restoration and "Repaired:" in dialog.details.toPlainText()
        assert dialog.use.isChecked() and dialog.revert_button.isEnabled()
        dialog.use.setChecked(False)
        assert session.export_source == session.master
        dialog.revert()
        assert not session.restoration and not list(session.folder.glob("restored-*"))
        dialog.close()
    finally:
        core.shutdown()
        engine.close()


def test_verdicts_barely_depend_on_where_the_analysis_blocks_fall():
    """The same audio, started a few thousand samples later, should give mostly the same repairs."""
    rng = np.random.default_rng(7)
    bad = music(8.0, seed=3)
    for i in range(120):  # many quiet, borderline clicks
        s = int(rng.integers(5000, len(bad) - 5000))
        amp = rng.choice([-1, 1]) * rng.uniform(0.04, 0.3)
        if i % 2 == 0:
            bad[s : s + int(rng.integers(1, 4)), i % 2] += amp
        else:
            tt = np.arange(30)
            ring = np.exp(-tt / 8) * np.sin(2 * np.pi * 4000 * tt / RATE)
            bad[s : s + 30, i % 2] += amp * ring
    profile = clicks.PROFILES["balanced"]

    def repairs(signal, offset):
        found = []
        n = len(signal)
        for start in range(0, n, clicks.BLOCK):
            end = min(start + clicks.BLOCK, n)
            lo, hi = max(0, start - clicks.CONTEXT), min(n, end + clicks.CONTEXT)
            _, events = clicks.process_block(
                signal[lo:hi], (start - lo, end - lo), lo, profile, RATE, 2.0**-22
            )
            found += [
                (e.channel, e.start + offset, e.end + offset)
                for e in events
                if e.action.startswith("repaired")
            ]
        return found

    base = repairs(bad, 0)
    assert len(base) > 20
    for shift in (3001, 7777, 12345):
        base_part = [e for e in base if e[1] > shift + 8000]
        other = repairs(bad[shift:], shift)
        kept = sum(
            any(c == c2 and s <= e2 and e >= s2 for c2, s2, e2 in other) for c, s, e in base_part
        )
        assert kept / len(base_part) >= 0.75, (shift, kept, len(base_part))
