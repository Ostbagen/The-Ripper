"""Drive the real engine process with the synthetic audio backend."""

import os
import queue
import signal
import time

import numpy as np
import pytest
import soundfile as sf

from ripper.engine.client import EngineClient, EngineError
from ripper.storage.session import Session, recover_interrupted

FAKE = {"RIPPER_AUDIO_BACKEND": "fake"}


class Harness:
    def __init__(self, env=FAKE):
        self.events: queue.Queue = queue.Queue()
        self.client = EngineClient(self.events.put, env=env)

    def wait_for(self, name, timeout=10.0, where=lambda e: True):
        deadline = time.monotonic() + timeout
        while True:
            event = self.events.get(timeout=max(0.01, deadline - time.monotonic()))
            if event["event"] == name and where(event):
                return event

    def open(self, fmt="int24"):
        return self.client.request(
            "input_open", device=0, samplerate=48000, channels=2, sample_format=fmt
        )


@pytest.fixture
def engine():
    harness = Harness()
    yield harness
    harness.client.close()


@pytest.mark.parametrize("fmt", ["int16", "int24", "int32"])
def test_record_pause_mark_stop(engine, tmp_path, fmt):
    engine.open(fmt)
    meter = engine.wait_for("meter")
    assert meter["state"] == "monitoring" and meter["peak"][0] == pytest.approx(0.5, abs=0.01)
    path = str(tmp_path / "master.wav")
    engine.client.request("record_start", path=path)
    time.sleep(0.5)
    mark = engine.client.request("record_mark")["frame"]
    time.sleep(0.2)
    paused_at = engine.client.request("record_pause")["frames"]
    time.sleep(0.5)
    assert engine.client.request("record_resume")["frames"] == paused_at
    time.sleep(0.3)
    summary = engine.client.request("record_stop")
    assert summary["error"] is None and summary["gaps"] == []
    assert 0 < mark < paused_at < summary["frames"]
    assert summary["frames"] / 48000 == pytest.approx(1.0, abs=0.25)
    audio, rate = sf.read(path)
    assert rate == 48000 and len(audio) == summary["frames"]
    assert np.abs(audio).max() == pytest.approx(0.5, abs=0.001)
    assert np.array_equal(audio[:, 0], audio[:, 1])
    assert not (tmp_path / "master.lock").exists()


def test_continuous_audio_has_no_discontinuities(engine, tmp_path):
    engine.open()
    engine.client.request("record_start", path=str(tmp_path / "m.wav"))
    time.sleep(3)
    engine.client.request("record_stop")
    audio = sf.read(tmp_path / "m.wav")[0][:, 0]
    # A 440 Hz tone at 48 kHz never moves more than this between samples.
    assert np.abs(np.diff(audio)).max() < 0.5 * 2 * np.pi * 440 / 48000 * 1.01


def test_errors_are_reported_and_engine_keeps_running(engine, tmp_path):
    with pytest.raises(EngineError, match="not recording"):
        engine.client.request("record_stop")
    with pytest.raises(EngineError, match="no input is open"):
        engine.client.request("record_start", path=str(tmp_path / "m.wav"))
    assert engine.client.request("list_devices")[0]["name"] == "Synthetic test tone"


def test_closing_the_parent_finalises_the_recording(tmp_path):
    harness = Harness()
    harness.open()
    harness.client.request("record_start", path=str(tmp_path / "m.wav"))
    time.sleep(0.5)
    harness.client.close()
    assert harness.client.process.returncode == 0
    assert sf.info(tmp_path / "m.wav").frames > 12000


@pytest.mark.skipif(os.name == "nt", reason="uses SIGKILL")
def test_killed_engine_leaves_a_recoverable_master(tmp_path):
    harness = Harness()
    session = Session.create(tmp_path, samplerate=48000)
    harness.open()
    harness.client.request("record_start", path=str(session.master))
    time.sleep(2.5)
    assert recover_interrupted(tmp_path) == [], "a live recording must not be touched"
    os.kill(harness.client.process.pid, signal.SIGKILL)
    harness.wait_for("engine_exited")
    assert sf.info(session.master).frames > 40000, "header is refreshed during capture"
    [recovered] = recover_interrupted(tmp_path)
    assert recovered.frames >= sf.info(session.master).frames > 80000


def test_unplugged_input_stops_and_keeps_the_audio(tmp_path):
    harness = Harness({**FAKE, "RIPPER_FAKE_STALL_AFTER": "1.0"})
    try:
        harness.open()
        harness.client.request("record_start", path=str(tmp_path / "m.wav"))
        failed = harness.wait_for("record_failed")
        assert "stopped delivering audio" in failed["error"]
        assert sf.info(tmp_path / "m.wav").frames == failed["frames"] > 30000
    finally:
        harness.client.close()


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_disk_full_is_reported(monkeypatch, tmp_path):
    from ripper.engine.backends import FakeBackend
    from ripper.engine.capture import Recorder

    events = []
    recorder = Recorder(FakeBackend(), events.append)
    recorder.open(0, 48000, 2, "int24")
    recorder.start(str(tmp_path / "m.wav"))
    time.sleep(0.3)

    def full(data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recorder._writer, "write", full)
    time.sleep(0.3)
    recorder.close()
    [failed] = [e for e in events if e["event"] == "record_failed"]
    assert "No space left" in failed["error"]
    assert sf.info(tmp_path / "m.wav").frames == failed["frames"] > 0


def test_playback_region_seek_pause_and_finish(engine, make_session):
    session = make_session([(3, 0.5)], rate=48000)
    engine.client.request("play", path=str(session.master), start=0, end=24000)
    engine.client.request("play_pause")
    paused = engine.wait_for("position", where=lambda e: e["state"] == "paused")
    assert paused["frames"] == 24000
    engine.client.request("play_resume")
    assert engine.wait_for("playback_finished")["path"] == str(session.master)
    status = engine.client.request("play", path=str(session.master))
    assert status["state"] == "playing"
    assert engine.client.request("play_seek", frame=100_000)["frame"] >= 99_000
    engine.client.request("play_stop")


def test_monitoring_plays_the_input_without_touching_the_recording(tmp_path):
    import numpy as np

    from ripper.engine.backends import FakeBackend
    from ripper.engine.capture import Recorder

    heard = bytearray()

    class Listening(FakeBackend):
        def open_output(self, device, samplerate, channels, callback):
            from ripper.engine.backends import _ThreadStream

            def tick(frames):
                out = bytearray(frames * channels * 4)
                callback(out, frames)
                heard.extend(out)

            return _ThreadStream(samplerate, tick)

    recorder = Recorder(Listening(), lambda e: None)
    recorder.open(0, 48000, 2, "int24")
    recorder.start(str(tmp_path / "m.wav"))
    info = recorder.monitor_start(None, 0.5)
    assert 0 < info["latency"] < 0.2
    time.sleep(1.0)
    recorder.monitor_stop()
    recorder.stop()
    recorder.close()
    samples = np.frombuffer(bytes(heard), np.float32)
    assert np.abs(samples).max() == pytest.approx(0.25, abs=0.01), "volume applies, tone is audible"
    assert (np.abs(samples) > 0.01).sum() > 20000
    audio = sf.read(tmp_path / "m.wav")[0]
    assert np.abs(audio).max() == pytest.approx(0.5, abs=0.001), "the master is not scaled"


def test_monitor_needs_an_open_input():
    harness = Harness()
    try:
        with pytest.raises(EngineError, match="enable the input first"):
            harness.client.request("monitor_start")
        harness.open()
        assert harness.client.request("monitor_start")["latency"] > 0
        assert harness.wait_for("meter", where=lambda e: e["monitor_latency"])["monitor_latency"]
        harness.client.request("monitor_stop")
    finally:
        harness.client.close()
