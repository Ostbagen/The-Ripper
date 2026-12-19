"""Live restoration during playback: same result as offline, click-free switching."""

import threading
import time

import numpy as np
import pytest
import soundfile as sf
from test_cleanup import hummy
from test_restore import with_clicks

from ripper.engine import dsp
from ripper.engine.backends import FakeBackend, _ThreadStream
from ripper.engine.playback import Player
from ripper.storage import cleanup, restore
from ripper.storage.session import Session

RATE = 44100


def build(tmp_path, audio):
    session = Session.create(tmp_path / "Sessions", samplerate=RATE, sample_format="int24")
    sf.write(session.master, audio, RATE, subtype="PCM_24")
    session.finalise(len(audio), "complete")
    return session


def wet(session, settings):
    """Every wet block of a file, joined (computed directly, with the worker idle)."""
    chain = dsp.LiveChain(str(session.master), dsp.DspSettings())
    try:
        config = dsp.DspSettings.from_dict(settings)
        blocks = (session.frames + dsp.BLOCK - 1) // dsp.BLOCK
        return np.concatenate([chain._compute(config, k) for k in range(blocks)]).astype("float64")
    finally:
        chain.close()


def test_live_filters_and_hiss_match_the_offline_stages(tmp_path):
    session = build(
        tmp_path, hummy(10.0) + 0.01 * np.random.default_rng(5).standard_normal((441000, 2))
    )
    cleanup.run_filters(session, 20, True)
    offline, _ = sf.read(session.export_source, dtype="float64")
    live = wet(session, {"rumble_hz": 20, "hum": True})
    mid = slice(RATE, -RATE)  # the file's ends differ slightly: the offline stage reads zeros there
    assert np.abs(live[mid] - offline[mid]).max() < 1e-5
    restore.discard(session)
    cleanup.run_hiss(session, "medium")
    offline, _ = sf.read(session.export_source, dtype="float64")
    live = wet(session, {"hiss": "medium"})
    assert np.abs(live[mid] - offline[mid]).max() < 1e-5


def test_live_click_repair_matches_offline_across_block_boundaries(tmp_path):
    bad, where = with_clicks(hummy(10.0), count=30, seed=4)
    session = build(tmp_path, bad)
    restore.run(session, "balanced")
    offline, _ = sf.read(session.export_source, dtype="float64")
    live = wet(session, {"clicks": "balanced"})
    dry, _ = sf.read(session.master, dtype="float64")
    assert np.abs(offline - dry).max() > 0.05, "the test needs repairs to compare"
    assert np.abs(live - offline).max() < 1e-5


def test_settings_are_checked():
    assert not dsp.DspSettings().enabled
    assert dsp.DspSettings.from_dict({"hiss": "light"}).enabled
    for bad in ({"clicks": "aggressive"}, {"hiss": "extreme"}, {"rumble_hz": 500}):
        with pytest.raises(ValueError):
            dsp.DspSettings.from_dict(bad)


class Listening(FakeBackend):
    """Collects what would reach the speakers, in real time."""

    def __init__(self):
        self.heard = bytearray()
        self.lock = threading.Lock()

    def open_output(self, device, samplerate, channels, callback):
        def tick(frames):
            out = bytearray(frames * channels * 4)
            callback(out, frames)
            with self.lock:
                self.heard.extend(out)

        return _ThreadStream(samplerate, tick)

    def samples(self):
        with self.lock:
            return np.frombuffer(bytes(self.heard), np.float32).reshape(-1, 2).copy()


def wait_until(predicate, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def amplitude(x, hz):
    w = np.hanning(len(x))
    spectrum = np.abs(np.fft.rfft(x * w)) * 2 / w.sum()
    return spectrum[np.argmin(abs(np.fft.rfftfreq(len(x), 1 / RATE) - hz))]


def test_switching_live_restoration_while_playing_is_click_free(tmp_path):
    clean = hummy(14.0)
    session = build(tmp_path, clean)
    backend = Listening()
    player = Player(backend, lambda e: None)
    try:
        player.play(str(session.master), dsp={"rumble_hz": 20, "hum": True})
        assert wait_until(lambda: player.status()["dsp"]["active"]), player.status()["dsp"]
        at = backend.samples().shape[0]
        time.sleep(1.5)
        player.set_dsp()  # everything off
        assert wait_until(lambda: not player.status()["dsp"]["active"], 3.0)
        time.sleep(1.0)
        player.set_dsp(rumble_hz=20, hum=True)
        assert wait_until(lambda: player.status()["dsp"]["active"], 10.0)
        time.sleep(1.5)
        status = player.status()
        heard = backend.samples()[:, 0]
    finally:
        player.stop()
    assert status["underruns"] == 0 and status["dsp"]["dropouts"] == 0
    # the hum is gone while processing is on, and back while it is off
    on = heard[at + RATE // 4 : at + int(1.3 * RATE)]
    assert amplitude(on, 50.0) < 0.15 * amplitude(clean[:, 0][RATE : RATE + len(on)], 50.0)
    # no click at any switch: the largest step between samples stays near the music's own
    step = np.abs(np.diff(heard)).max()
    assert step < 1.5 * np.abs(np.diff(clean[:, 0])).max() + 0.01, step
    assert status["dsp"]["supported"] and status["dsp"]["settings"]["hum"]
