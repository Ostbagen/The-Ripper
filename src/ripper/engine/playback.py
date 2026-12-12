"""File playback: reader thread -> ring buffer -> output callback."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import numpy as np
import soundfile as sf

from ripper.engine.backends import AudioBackend, Stream
from ripper.engine.ringbuffer import RingBuffer

BLOCK_FRAMES = 2048


class _Session:
    """One stream over one file region. Seeking replaces the session."""

    def __init__(
        self, player: Player, path: str, start: int, end: int | None, device: int | None
    ) -> None:
        self.path = path
        self.device = device
        self.file = sf.SoundFile(path)
        self.samplerate = self.file.samplerate
        self.channels = self.file.channels
        self.end = self.file.frames if end is None else min(end, self.file.frames)
        self.region_end = end
        self.start = max(0, min(start, self.end))
        self.file.seek(self.start)
        self.frame_bytes = self.channels * 4
        self.ring = RingBuffer(self.samplerate * self.frame_bytes)  # one second
        self.consumed = 0
        self.eof = False
        self.stop = threading.Event()
        self.player = player
        self._fill()
        try:
            self.stream: Stream = player.backend.open_output(
                device, self.samplerate, self.channels, self._on_audio
            )
        except Exception:
            self.file.close()
            raise
        self.thread = threading.Thread(target=self._run, name="playback-reader", daemon=True)

    def _on_audio(self, out, frames: int) -> None:
        view = memoryview(out).cast("B")
        if self.player.paused:
            view[:] = bytes(len(view))
            return
        got = self.ring.read_into(view)
        if got < len(view) and not self.eof:
            self.player.underruns += 1  # our buffer ran dry before the file ended
        view[got:] = bytes(len(view) - got)
        self.consumed += got // self.frame_bytes
        volume = self.player.volume
        if volume != 1.0:
            samples = np.frombuffer(view, np.float32)
            samples *= volume

    @property
    def position(self) -> int:
        return min(self.start + self.consumed, self.end)

    def _fill(self) -> None:
        while not self.eof and self.ring.capacity - self.ring.available >= (
            BLOCK_FRAMES * self.frame_bytes
        ):
            wanted = min(BLOCK_FRAMES, self.end - self.file.tell())
            if wanted <= 0:
                self.eof = True
                return
            block = self.file.read(wanted, dtype="float32", always_2d=True)
            if not len(block):
                self.eof = True
                return
            self.ring.write(np.ascontiguousarray(block))

    def _run(self) -> None:
        ticks = 0
        while not self.stop.wait(0.02):
            try:
                self._fill()
            except Exception as exc:
                self.player.emit({"event": "playback_error", "message": str(exc)})
                return
            ticks += 1
            if ticks % 5 == 0:
                self.player.emit(self.player.status())
            if self.eof and not self.ring.available:
                if not self.stop.wait(self.stream.latency):
                    self.player.emit({"event": "playback_finished", "path": self.path})
                return

    def close(self) -> None:
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join()
        try:
            self.stream.close()
        finally:
            self.file.close()


class Player:
    def __init__(self, backend: AudioBackend, emit: Callable[[dict[str, Any]], None]) -> None:
        self.backend = backend
        self.emit = emit
        self.volume = 1.0
        self.paused = False
        self.underruns = 0
        self._session: _Session | None = None

    def play(
        self,
        path: str,
        start: int = 0,
        end: int | None = None,
        device: int | None = None,
        paused: bool = False,
    ) -> dict[str, Any]:
        self.stop()
        self.paused = paused
        session = _Session(self, path, start, end, device)
        self._session = session
        try:
            session.stream.start()
        except Exception:
            self.stop()
            raise
        session.thread.start()
        return self.status()

    def status(self) -> dict[str, Any]:
        s = self._session
        if s is None:
            return {"event": "position", "path": None, "state": "stopped"}
        # What is audible now lags what has been handed to the device.
        audible = max(s.start, s.position - int(s.stream.latency * s.samplerate))
        return {
            "event": "position",
            "path": s.path,
            "state": "paused" if self.paused else "playing",
            "frame": audible,
            "frames": s.end,
            "samplerate": s.samplerate,
            "channels": s.channels,
            "underruns": self.underruns,
            "device_flags": getattr(s.stream, "flagged", 0),
        }

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def seek(self, frame: int) -> dict[str, Any]:
        s = self._session
        if s is None:
            return self.status()
        return self.play(s.path, frame, s.region_end, s.device, paused=self.paused)

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.0, min(1.0, volume))

    def stop(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()
