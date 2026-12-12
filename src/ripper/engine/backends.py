"""Audio device access. PortAudio for real hardware, a synthetic backend for tests."""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import numpy as np

from ripper.wav import SAMPLE_BYTES

COMMON_RATES = (44100, 48000, 88200, 96000, 176400, 192000)

InputCallback = Callable[[Any, int, bool], None]  # data, frames, overflowed
OutputCallback = Callable[[Any, int], None]  # writable float32 buffer, frames


class Stream(Protocol):
    latency: float

    def start(self) -> None: ...
    def close(self) -> None: ...


class AudioBackend(Protocol):
    def list_devices(self, refresh: bool) -> list[dict[str, Any]]: ...

    def open_input(
        self,
        device: int | None,
        samplerate: int,
        channels: int,
        sample_format: str,
        callback: InputCallback,
    ) -> Stream: ...

    def open_output(
        self,
        device: int | None,
        samplerate: int,
        channels: int,
        callback: OutputCallback,
    ) -> Stream: ...


class _PortAudioStream:
    def __init__(self, stream, flags: list[int] | None = None) -> None:
        self._stream = stream
        self.latency = float(stream.latency)
        self._flags = flags if flags is not None else [0]

    @property
    def flagged(self) -> int:
        """Callbacks PortAudio reported as late or under/overflowing."""
        return self._flags[0]

    def start(self) -> None:
        self._stream.start()

    def close(self) -> None:
        # stop() lets buffered input reach the callback before closing.
        try:
            self._stream.stop()
        finally:
            self._stream.close()


class PortAudioBackend:
    def __init__(self) -> None:
        import sounddevice

        self._sd = sounddevice

    def list_devices(self, refresh: bool) -> list[dict[str, Any]]:
        sd = self._sd
        if refresh:  # PortAudio only notices hot-plugged devices after a restart.
            sd._terminate()
            sd._initialize()
        hostapis = sd.query_hostapis()
        default_in, default_out = sd.default.device
        devices = []
        for index, info in enumerate(sd.query_devices()):
            inputs = info["max_input_channels"]
            rates = []
            if inputs:
                for rate in COMMON_RATES:
                    try:
                        sd.check_input_settings(
                            device=index, samplerate=rate, channels=min(inputs, 2), dtype="int16"
                        )
                        rates.append(rate)
                    except Exception:
                        pass
            devices.append(
                {
                    "id": index,
                    "name": info["name"],
                    "hostapi": hostapis[info["hostapi"]]["name"],
                    "inputs": inputs,
                    "outputs": info["max_output_channels"],
                    "default_samplerate": int(info["default_samplerate"]),
                    "input_rates": rates,
                    "default_input": index == default_in,
                    "default_output": index == default_out,
                }
            )
        return devices

    def open_input(self, device, samplerate, channels, sample_format, callback) -> Stream:
        def _callback(indata, frames, _time, status) -> None:
            callback(indata, frames, bool(status.input_overflow))

        return _PortAudioStream(
            self._sd.RawInputStream(
                device=device,
                samplerate=samplerate,
                channels=channels,
                dtype=sample_format,
                callback=_callback,
                latency="high",
            )
        )

    def open_output(self, device, samplerate, channels, callback) -> Stream:
        flags = [0]

        def _callback(outdata, frames, _time, status) -> None:
            if status:
                flags[0] += 1
            callback(outdata, frames)

        return _PortAudioStream(
            self._sd.RawOutputStream(
                device=device,
                samplerate=samplerate,
                channels=channels,
                dtype="float32",
                callback=_callback,
            ),
            flags,
        )


class _ThreadStream:
    latency = 0.01

    def __init__(self, samplerate: int, tick: Callable[[int], None]) -> None:
        self._block = samplerate // 100
        self._tick = tick
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        next_time = time.monotonic()
        while not self._stop.is_set():
            self._tick(self._block)
            next_time += 0.01
            self._stop.wait(max(0.0, next_time - time.monotonic()))

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()


class FakeBackend:
    """One synthetic device producing a 440 Hz tone at half scale.

    ``RIPPER_FAKE_STALL_AFTER`` (seconds) makes the input go silent, like an
    unplugged interface.
    """

    def list_devices(self, refresh: bool) -> list[dict[str, Any]]:
        return [
            {
                "id": 0,
                "name": "Synthetic test tone",
                "hostapi": "Fake",
                "inputs": 2,
                "outputs": 2,
                "default_samplerate": 48000,
                "input_rates": list(COMMON_RATES),
                "default_input": True,
                "default_output": True,
            }
        ]

    def open_input(self, device, samplerate, channels, sample_format, callback) -> Stream:
        width = SAMPLE_BYTES[sample_format]
        stall_after = float(os.environ.get("RIPPER_FAKE_STALL_AFTER", "inf"))
        position = 0

        def tick(frames: int) -> None:
            nonlocal position
            if position / samplerate >= stall_after:
                return
            t = (np.arange(frames) + position) / samplerate
            tone = 0.5 * np.sin(2 * math.pi * 440 * t)
            ints = np.round(tone * (2**31 - 1)).astype("<i4")
            ints = np.repeat(ints, channels)
            raw = ints.view(np.uint8).reshape(-1, 4)[:, 4 - width :]
            position += frames
            callback(raw.tobytes(), frames, False)

        return _ThreadStream(samplerate, tick)

    def open_output(self, device, samplerate, channels, callback) -> Stream:
        def tick(frames: int) -> None:
            callback(bytearray(frames * channels * 4), frames)

        return _ThreadStream(samplerate, tick)


def create_backend() -> AudioBackend:
    if os.environ.get("RIPPER_AUDIO_BACKEND") == "fake":
        return FakeBackend()
    return PortAudioBackend()
