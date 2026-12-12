"""Loopback through a real PortAudio device. Opt in with RIPPER_HARDWARE_TEST=1.

Needs the default output to be audible on the default input (for example a
PulseAudio null sink and its monitor).
"""

import os
import time

import numpy as np
import pytest
import soundfile as sf

from ripper.engine.client import EngineClient

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(not os.environ.get("RIPPER_HARDWARE_TEST"), reason="opt-in"),
]


@pytest.mark.parametrize("rate,fmt", [(44100, "int16"), (48000, "int24"), (96000, "int24")])
def test_loopback(tmp_path, rate, fmt):
    # Longer than the recording: some virtual sinks lose the end of a short stream.
    t = np.arange(rate * 15) / rate
    tone = 0.4 * np.sin(2 * np.pi * 1000 * t)
    sf.write(tmp_path / "tone.wav", np.stack([tone, tone * 0.5], 1), rate, "PCM_24")
    client = EngineClient(lambda event: None)
    try:
        client.request("input_open", device=None, samplerate=rate, channels=2, sample_format=fmt)
        client.request("record_start", path=str(tmp_path / "rec.wav"))
        client.request("play", path=str(tmp_path / "tone.wav"))
        time.sleep(5)
        summary = client.request("record_stop")
    finally:
        client.close()
    assert summary["error"] is None and summary["gaps"] == []
    assert summary["short_seconds"] < 0.5
    audio, got_rate = sf.read(tmp_path / "rec.wav")
    assert got_rate == rate and len(audio) / rate == pytest.approx(5, abs=0.4)
    loud = np.flatnonzero(np.abs(audio[:, 0]) > 0.2)
    body = audio[loud[0] + rate // 2 : loud[0] + 3 * rate]
    # A percentile, not the maximum: loopbacks may overshoot briefly as playback starts.
    assert np.percentile(np.abs(body), 99, axis=0) == pytest.approx([0.4, 0.2], abs=0.02)
    spectrum = np.abs(np.fft.rfft(body[:, 0]))
    assert np.argmax(spectrum) * rate / len(body) == pytest.approx(1000, abs=2)
