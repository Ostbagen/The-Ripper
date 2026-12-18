"""Rumble, hum and hiss stages: effect on synthetic defects, safety, and the stage chain."""

import numpy as np
import pytest
import soundfile as sf

from ripper.analysis import filters, hiss
from ripper.storage import cleanup, export, naming, restore, stages
from ripper.storage.session import Session

RATE = 44100


def build(tmp_path, audio):
    session = Session.create(tmp_path / "Sessions", samplerate=RATE, sample_format="int24")
    sf.write(session.master, audio, RATE, subtype="PCM_24")
    session.finalise(len(audio), "complete")
    return session


def amplitude(x, hz):
    seg = x[RATE * 2 : -RATE * 2]
    w = np.hanning(len(seg))
    spectrum = np.abs(np.fft.rfft(seg * w)) * 2 / w.sum()
    return spectrum[np.argmin(abs(np.fft.rfftfreq(len(seg), 1 / RATE) - hz))]


def hummy(seconds=16.0, mains=50.0, seed=0):
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    music = 0.2 * np.sin(2 * np.pi * 330 * t) + 0.1 * np.sin(2 * np.pi * 1200 * t)
    music += 0.02 * rng.standard_normal(n)
    hum = 0.02 * np.sin(2 * np.pi * mains * t) + 0.01 * np.sin(2 * np.pi * 2 * mains * t + 1)
    rumble = 0.05 * np.sin(2 * np.pi * 8 * t)
    return np.stack([music + hum + rumble, music + 0.8 * hum + rumble], axis=1)


@pytest.mark.parametrize("mains", [50.0, 60.0])
def test_hum_and_rumble_are_removed_and_the_music_is_not(tmp_path, mains):
    audio = hummy(mains=mains)
    session = build(tmp_path, audio)
    report = cleanup.run_filters(session, 20, True)
    assert report["mains_hz"] == mains
    assert [line["hz"] for line in report["hum_lines"] if line["cut_db"] > 0] == [
        mains,
        2 * mains,
    ]
    out, _ = sf.read(session.folder / report["file"], dtype="float64")
    assert amplitude(out[:, 0], mains) < 0.1 * amplitude(audio[:, 0], mains)
    assert amplitude(out[:, 0], 8) < 0.05 * amplitude(audio[:, 0], 8)
    for hz in (330, 1200):  # the music passes within a hair
        assert abs(amplitude(out[:, 0], hz) / amplitude(audio[:, 0], hz) - 1) < 0.005
    assert abs(report["level_change_loudest_tenth_db"]) < 1.0
    assert report["clipped_samples"] == 0


@pytest.mark.parametrize("seed", [3, 4, 5, 6])
def test_music_with_notes_near_the_mains_harmonics_is_not_notched(tmp_path, seed):
    rng = np.random.default_rng(seed)
    n = RATE * 16
    t = np.arange(n) / RATE
    x = np.zeros(n)
    for i in range(32):  # bass notes that come and go, some right on 50 or 100 Hz
        a, b = i * RATE // 2, (i + 1) * RATE // 2
        pitch = rng.choice([98.0, 103.8, 110.0, 130.8, 100.4, 49.5])
        x[a:b] = 0.2 * np.sin(2 * np.pi * pitch * t[a:b])
    x += 0.02 * rng.standard_normal(n)
    session = build(tmp_path, np.stack([x, x], axis=1))
    report = cleanup.run_filters(session, 0, True)
    assert report["file"] is None and "no steady hum" in report["note"], report["hum_lines"][:3]
    assert not session.restoration


@pytest.mark.parametrize("amp", [0.02, 0.004, 0.001])
def test_even_faint_steady_hum_is_found(tmp_path, amp):
    rng = np.random.default_rng(0)
    n = RATE * 16
    t = np.arange(n) / RATE
    x = 0.2 * np.sin(2 * np.pi * 330 * t) + 0.02 * rng.standard_normal(n)
    x += amp * np.sin(2 * np.pi * 50 * t) + amp / 2 * np.sin(2 * np.pi * 100 * t)
    session = build(tmp_path, np.stack([x, x], axis=1))
    report = cleanup.run_filters(session, 0, True)
    assert report["file"] and report["mains_hz"] == 50.0
    assert sum(1 for line in report["hum_lines"] if line["cut_db"] > 0) >= 2


def test_no_filters_chosen_and_no_hum_changes_nothing(tmp_path):
    rng = np.random.default_rng(1)
    session = build(tmp_path, 0.05 * rng.standard_normal((RATE * 8, 2)))
    report = cleanup.run_filters(session, 0, True)
    assert report["file"] is None
    assert not list(session.folder.glob("restored-*"))


def test_hiss_drops_in_gaps_and_the_music_is_kept(tmp_path):
    rng = np.random.default_rng(0)
    n = RATE * 16
    t = np.arange(n) / RATE
    on = (t % 4) < 2.5
    tone = on * (0.2 * np.sin(2 * np.pi * 330 * t) + 0.1 * np.sin(2 * np.pi * 4000 * t))
    noisy = np.stack([tone, tone], axis=1) + 0.01 * rng.standard_normal((n, 2))
    session = build(tmp_path, noisy)
    report = cleanup.run_hiss(session, "medium")
    out, _ = sf.read(session.folder / report["file"], dtype="float64")
    gap = (t % 4 >= 2.7) & (t % 4 < 3.9) & (t > 1) & (t < 15)
    rms = lambda a: np.sqrt((a**2).mean())  # noqa: E731
    assert 20 * np.log10(rms(out[gap, 0]) / rms(noisy[gap, 0])) < -6.0
    for hz in (330, 4000):
        assert abs(amplitude(out[:, 0][on], hz) / amplitude(noisy[:, 0][on], hz) - 1) < 0.02
    assert abs(report["level_change_loudest_tenth_db"]) < 0.5
    assert report["level_change_quietest_tenth_db"] < -3.0
    assert "Not Dolby" in report["note"]
    assert report["strength"] == "medium"


def test_hiss_strengths_are_ordered():
    limits = [hiss.STRENGTHS[k].limit_db for k in ("light", "medium", "strong")]
    assert limits == sorted(limits) and hiss.DEFAULT_STRENGTH == "light"


def test_stages_chain_in_order_and_never_touch_the_master(tmp_path):
    clean = hummy(10.0)
    rng = np.random.default_rng(2)
    clean[40000:40003, 0] += 0.5
    session = build(tmp_path, clean + 0.01 * rng.standard_normal(clean.shape))
    before = session.master.read_bytes()
    cleanup.run_hiss(session, "light")
    restore.run(session, "balanced")  # an earlier stage replaces the later one
    assert [s["stage"] for s in stages.chain(session)] == ["clicks"]
    cleanup.run_filters(session, 20, True)
    cleanup.run_hiss(session, "light")
    chain = stages.chain(session)
    assert [s["stage"] for s in chain] == ["clicks", "filters", "hiss"]
    assert session.export_source.name == chain[-1]["file"]
    assert stages.input_for(session, "hiss").name == chain[1]["file"]
    assert stages.input_for(session, "clicks") == session.master
    for entry in chain:
        assert (session.folder / entry["file"]).is_file()
        assert (session.folder / entry["difference"]).is_file()
        assert (session.folder / entry["report"]).is_file()
    assert session.master.read_bytes() == before
    report = restore.run(session, "conservative")  # re-running clicks drops what came after
    assert [s["stage"] for s in stages.chain(session)] == ["clicks"]
    assert len(list(session.folder.glob("restored-*.wav"))) == 1 and report["profile"]
    restore.discard(session)
    assert not list(session.folder.glob("restored-*")) and session.export_source == session.master


def test_export_reports_the_whole_chain(tmp_path):
    session = build(tmp_path, hummy(10.0))
    session.set_track_field(0, "title", "One")
    cleanup.run_filters(session, 20, True)
    cleanup.run_hiss(session, "light")
    tracks = export.plan(session, tmp_path / "out", naming.DEFAULT_TEMPLATE, "flac")
    report = export.run(session, tracks, "flac", source=session.export_source)
    assert len(report["restoration"]) == 2 and "Hiss reduction" in report["processing"]
    exported, _ = sf.read(tracks[0].path, dtype="int32", always_2d=True)
    chain_out, _ = sf.read(session.export_source, dtype="int32", always_2d=True)
    assert np.array_equal(exported, chain_out[: len(exported)])


def test_a_stage_can_be_cancelled_without_leaving_files(tmp_path):
    from ripper.core.jobs import Cancelled

    session = build(tmp_path, hummy(10.0))

    def stop(fraction, message):
        if fraction > 0.5:
            raise Cancelled

    with pytest.raises(Cancelled):
        cleanup.run_hiss(session, "light", stop)
    assert not list(session.folder.glob("restored-*")) and not list(
        session.folder.glob(".*partial")
    )
    assert not session.restoration


def test_a_kernel_cuts_what_it_was_asked_to_cut():
    taps = filters.kernel(RATE, 0, [(50.0, 20.0)])
    lags = np.arange(-filters.HALF, filters.HALF + 1)
    gain = abs(taps @ np.cos(2 * np.pi * 50.0 / RATE * lags))
    assert abs(-20 * np.log10(gain) - 20.0) < 1.0
    assert abs(taps @ np.cos(2 * np.pi * 150.0 / RATE * lags) - 1) < 0.01


def test_dialog_runs_the_three_stages_in_order(tmp_path):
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
        session = build(tmp_path, hummy(12.0))
        dialog = RestoreDialog(core, session)

        def wait(stage_count):
            deadline = time.time() + 60
            while len(stages.chain(session)) < stage_count and time.time() < deadline:
                app.processEvents()
                time.sleep(0.02)
            app.processEvents()

        assert dialog.rumble.currentData() == 20 and dialog.hum.isChecked()
        dialog.start_filters()
        wait(1)
        assert "Mains hum: 50 Hz" in dialog.details.toPlainText()
        dialog.start_hiss()
        wait(2)
        assert [s["stage"] for s in stages.chain(session)] == ["filters", "hiss"]
        assert "Not Dolby" not in dialog.details.toPlainText()  # the wording lives in the report
        assert "Hiss reduction" in dialog.chain.text() and dialog.revert_button.isEnabled()
        dialog.revert()
        assert not session.restoration
        dialog.close()
    finally:
        core.shutdown()
        engine.close()
