"""Regression tests for data-safety failures found in review."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from ripper import wav
from ripper.core.coordinator import Coordinator, SaveError
from ripper.core.settings import Settings
from ripper.engine.backends import FakeBackend
from ripper.engine.capture import Recorder
from ripper.engine.client import EngineClient, EngineTimeout
from ripper.engine.ringbuffer import RingBuffer
from ripper.library.db import Database
from ripper.storage import export
from ripper.storage.session import Session

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.mark.skipif(os.name == "nt", reason="uses a file size limit")
def test_failed_write_leaves_header_matching_the_audio(tmp_path):
    """A disk that refuses to grow the file (full, quota, FAT32) must not corrupt it."""
    script = f"""
import json, resource, signal, time
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
from ripper.engine.backends import FakeBackend
from ripper.engine.capture import Recorder
resource.setrlimit(resource.RLIMIT_FSIZE, (200_001, 200_001))
events = []
r = Recorder(FakeBackend(), events.append)
r.open(0, 48000, 2, "int24")
r.start({str(tmp_path / "m.wav")!r})
time.sleep(1.5)
r.close()
print(json.dumps([e for e in events if e["event"] == "record_failed"][0]["frames"]))
"""
    src = Path(__file__).parents[1] / "src"
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(src)},
    )
    assert result.returncode == 0, result.stderr
    frames = int(result.stdout)
    audio = sf.read(tmp_path / "m.wav")[0]
    assert len(audio) == frames == sf.info(tmp_path / "m.wav").frames > 30000


@pytest.mark.parametrize("action", ["stop", "pause"])
def test_overflow_just_before_a_button_press_is_reported(tmp_path, action):
    events: list = []
    recorder = Recorder(FakeBackend(), events.append)
    recorder.open(0, 48000, 2, "int24")
    recorder.start(str(tmp_path / "m.wav"))
    with recorder._lock:  # the writer cannot run, as during a disk stall
        recorder._ring = RingBuffer(48000)
        time.sleep(0.5)
        summary = getattr(recorder, action)()
    if action == "pause":
        summary = recorder.stop()
    recorder.close()
    assert summary["gaps"] and summary["gaps"][0]["lost_frames"] > 0


@pytest.fixture
def core(tmp_path):
    client = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    coordinator = Coordinator(
        Settings(library_root=str(tmp_path / "lib"), samplerate=48000),
        Database(tmp_path / "db.sqlite"),
        client,
    )
    coordinator.open_input(coordinator.devices()[0])
    yield coordinator
    coordinator.shutdown()
    client.close()


def test_simultaneous_exports_do_not_share_files(make_session, tmp_path, monkeypatch):
    first = make_session([(1, 0.5)])
    second = make_session([(1, 0.2)])
    destination = tmp_path / "out"
    plans = [export.plan(s, destination, "{title}", "wav") for s in (first, second)]
    barrier = threading.Barrier(2)
    publish = export._publish

    def wait_then_publish(temp, final):
        barrier.wait(10)  # both files written and verified before either is moved
        publish(temp, final)

    monkeypatch.setattr(export, "_publish", wait_then_publish)
    results = {}

    def run(key, session, tracks):
        try:
            export.run(session, tracks, "wav")
            results[key] = "ok"
        except FileExistsError:
            results[key] = "refused"

    threads = [
        threading.Thread(target=run, args=(i, s, p))
        for i, (s, p) in enumerate(zip((first, second), plans, strict=True))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(results.values()) == ["ok", "refused"]
    winner = (first, second)[next(k for k, v in results.items() if v == "ok")]
    written = sf.read(plans[0][0].path, dtype="int32")[0]
    assert np.array_equal(written, sf.read(winner.master, dtype="int32")[0])


def test_queued_exports_pick_free_names_and_refuse_duplicates(core, make_session):
    sessions = [make_session([(5, 0.5)]), make_session([(5, 0.2)])]
    jobs = [core.export_session(s) for s in sessions]
    with pytest.raises(RuntimeError, match="already being exported"):
        core.export_session(sessions[1])
    for job in jobs:
        core.jobs.wait(job)
    assert [t["status"] for t in core.jobs.tasks()] == ["completed", "completed"]
    assert len(list(core.settings.exports_dir.rglob("*.flac"))) == 2


def test_unsaveable_session_is_reported_and_recoverable(core, monkeypatch):
    core.start_recording("fake", 2)
    time.sleep(0.4)
    folder = core.recording.folder

    def full(self):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Session, "save", full)
    with pytest.raises(SaveError, match="could not be saved"):
        core.stop_recording()
    assert core.recording is None
    assert core.db.events(level="error")
    monkeypatch.undo()
    [recovered] = core.recover()
    assert recovered.folder == folder and recovered.frames > 10000


def test_slow_start_never_deletes_the_recording(core, monkeypatch):
    request = core.engine.request

    def late(cmd, timeout=15.0, **args):
        result = request(cmd, timeout=timeout, **args)
        if cmd == "record_start":
            time.sleep(0.3)
            raise EngineTimeout("no answer")
        return result

    monkeypatch.setattr(core.engine, "request", late)
    with pytest.raises(EngineTimeout):
        core.start_recording("fake", 2)
    [session] = core.sessions()
    assert core.recording is None and session.status == "complete"
    assert sf.info(session.master).frames == session.frames > 0


def test_stop_after_the_engine_already_stopped_leaves_recording_state(core):
    core.start_recording("fake", 2)
    time.sleep(0.3)
    core.engine.request("record_stop")
    with pytest.raises(RuntimeError, match="not recording"):
        core.stop_recording()
    assert core.recording is None
    assert core.sessions()[0].status == "recovered"


def test_clicking_a_boundary_does_not_move_it():
    qt = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from ripper.ui.widgets import WaveformView

    app = qt.QApplication.instance() or qt.QApplication([])
    view = WaveformView()
    view.resize(1000, 200)
    view.set_audio(np.zeros((10, 2)), 1_000_000, 44100)
    view.set_segments([0, 500_000], [True, True])
    moves: list = []
    view.boundary_dragged.connect(lambda i, f: moves.append((i, f)))
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(view, left, pos=QPoint(505, 50))
    QTest.mouseMove(view, QPoint(506, 50))
    QTest.mouseRelease(view, left, pos=QPoint(506, 50))
    assert moves == [] and view.marker_frame == 500_000
    QTest.mousePress(view, left, pos=QPoint(505, 50))
    QTest.mouseMove(view, QPoint(605, 50))
    QTest.mouseRelease(view, left, pos=QPoint(605, 50))
    assert moves == [(1, 600_000)], "moves by the drag distance, not to the pointer"
    app.processEvents()


def test_lost_input_is_released_and_review_follows_settings(tmp_path, monkeypatch):
    qt = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("RIPPER_AUDIO_BACKEND", "fake")
    monkeypatch.setenv("RIPPER_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("RIPPER_FAKE_STALL_AFTER", "0.3")
    from ripper.ui.app import build

    app = qt.QApplication.instance() or qt.QApplication([])
    window, clients = build(Settings(library_root=str(tmp_path / "lib")))
    try:
        window.start()
        sent: list = []
        request = window.core.engine.request
        window.core.engine.request = lambda cmd, **a: (sent.append(cmd), request(cmd, **a))[1]
        window.recording.open_input()
        deadline = time.monotonic() + 10
        while "input_close" not in sent and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert "input_close" in sent

        window.settings.template.setText("{title}")
        window.settings.save()
        window.sidebar.navigated.emit("review")
        assert window.review.template.text() == "{title}"
    finally:
        window.close()
        for client in clients:
            client.close()


def test_writer_counts_only_what_reached_the_file(tmp_path):
    writer = wav.WavWriter(tmp_path / "a.wav", 44100, 2, "int24")
    raw = writer._file

    class Short:
        """Accepts at most 1000 bytes per call, as a nearly full disk may."""

        def __getattr__(self, name):
            return getattr(raw, name)

        def write(self, data):
            return raw.write(data[:1000])

    writer._file = Short()
    writer.write(bytes(6 * 700))
    writer.close()
    assert sf.info(tmp_path / "a.wav").frames == 700
