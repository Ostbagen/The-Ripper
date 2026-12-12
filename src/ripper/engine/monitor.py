"""Input monitoring: hear the input through an output device while recording.

The capture writer thread feeds converted audio in; the output callback only
copies. Monitoring never delays or blocks the recording: if the output cannot keep
up, monitor audio is dropped, not recorded audio.
"""

from __future__ import annotations

import numpy as np

from ripper.engine.backends import AudioBackend, Stream
from ripper.engine.ringbuffer import RingBuffer

MAX_BACKLOG = 0.12  # seconds; beyond this the oldest monitor audio is skipped
TARGET_BACKLOG = 0.03


class Monitor:
    def __init__(
        self,
        backend: AudioBackend,
        device: int | None,
        samplerate: int,
        channels: int,
        input_latency: float,
    ) -> None:
        self._rate = samplerate
        self._frame_bytes = channels * 4
        self._ring = RingBuffer(int(samplerate * self._frame_bytes * 0.5))
        self.volume = 1.0
        self._skip = 0
        self._input_latency = input_latency
        self._stream: Stream = backend.open_output(device, samplerate, channels, self._on_output)
        self._stream.start()

    @property
    def latency(self) -> float:
        """Estimated delay from input to speakers, in seconds."""
        backlog = self._ring.available / self._frame_bytes / self._rate
        return self._input_latency + self._stream.latency + 0.01 + backlog

    def feed(self, block: np.ndarray) -> None:
        """Called from the capture writer thread with (frames, channels) floats."""
        backlog = self._ring.available / self._frame_bytes / self._rate
        if backlog > MAX_BACKLOG:
            # The two device clocks drift apart; resynchronise by dropping the
            # newest audio rather than touching the consumer side.
            self._skip += 1
            return
        data = np.ascontiguousarray(block * self.volume, dtype=np.float32)
        self._ring.write(data)

    def _on_output(self, out, frames: int) -> None:
        view = memoryview(out).cast("B")
        got = self._ring.read_into(view)
        view[got:] = bytes(len(view) - got)

    def close(self) -> None:
        self._stream.close()
