"""Recording: audio callback -> ring buffer -> writer thread -> master file.

The callback only copies bytes. Metering, disk writes and all reporting happen on
the writer thread, which drains the ring in order.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from ripper import wav
from ripper.engine.backends import AudioBackend, Stream
from ripper.engine.levels import measure, to_float
from ripper.engine.monitor import Monitor
from ripper.engine.ringbuffer import RingBuffer
from ripper.filelock import FileLock
from ripper.wav import SAMPLE_BYTES, WavWriter

RING_SECONDS = 10
STALL_SECONDS = 2.0
START_TIMEOUT = 8.0
METER_INTERVAL = 0.05
SYNC_INTERVAL = 1.0

Emit = Callable[[dict[str, Any]], None]


class Recorder:
    def __init__(self, backend: AudioBackend, emit: Emit) -> None:
        self._backend = backend
        self._emit = emit
        self._lock = threading.RLock()  # guards writer state; never taken by the callback
        self._stream: Stream | None = None
        self._thread: threading.Thread | None = None
        self._stop_thread = threading.Event()
        self._writer: WavWriter | None = None
        self._file_lock: FileLock | None = None
        self._paused = False
        self._ring = RingBuffer(1)
        self._format: tuple[int, int, str] | None = None
        self._lost_frames = 0
        self._overflows = 0
        self._seen = (0, 0)
        self._gaps: list[dict[str, int]] = []
        self._last_callback = 0.0
        self._first_audio = threading.Event()
        self._latency = 0.0
        self._active_since = 0.0
        self._active_seconds = 0.0
        self._monitor: Monitor | None = None

    @property
    def is_recording(self) -> bool:
        return self._writer is not None

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    # -- input stream -----------------------------------------------------

    def open(self, device: int | None, samplerate: int, channels: int, sample_format: str):
        """Start metering an input. Nothing is written until :meth:`start`."""
        if self.is_recording:
            raise RuntimeError("stop the recording before changing the input")
        self.close()
        frame_bytes = channels * SAMPLE_BYTES[sample_format]
        self._ring = RingBuffer(samplerate * frame_bytes * RING_SECONDS)
        self._format = (samplerate, channels, sample_format)
        self._lost_frames = self._overflows = 0
        self._seen = (0, 0)
        self._first_audio.clear()
        stream = self._backend.open_input(
            device, samplerate, channels, sample_format, self._on_audio
        )
        self._stop_thread.clear()
        self._thread = threading.Thread(target=self._run, name="capture-writer", daemon=True)
        self._thread.start()
        self._stream = stream
        try:
            stream.start()
        except Exception:
            self.close()
            raise
        # Some devices take seconds to start. Recording must not be offered before
        # audio is actually arriving, or the opening of a take is silently lost.
        if not self._first_audio.wait(START_TIMEOUT):
            self.close()
            raise RuntimeError("the input device opened but delivered no audio")
        self._latency = stream.latency
        return {"latency": stream.latency}

    def monitor_start(self, device: int | None = None, volume: float = 1.0) -> dict[str, Any]:
        with self._lock:
            if self._stream is None or self._format is None:
                raise RuntimeError("enable the input first")
            self.monitor_stop()
            rate, channels, _ = self._format
            monitor = Monitor(self._backend, device, rate, channels, self._latency)
            monitor.volume = max(0.0, min(1.0, volume))
            self._monitor = monitor
            return {"latency": monitor.latency}

    def monitor_stop(self) -> None:
        with self._lock:
            monitor, self._monitor = self._monitor, None
        if monitor is not None:
            with contextlib.suppress(Exception):
                monitor.close()

    def monitor_volume(self, volume: float) -> None:
        if self._monitor:
            self._monitor.volume = max(0.0, min(1.0, volume))

    def monitor_latency(self) -> float | None:
        return self._monitor.latency if self._monitor else None

    def close(self) -> None:
        self.monitor_stop()
        if self.is_recording:
            self.stop()
        stream, self._stream = self._stream, None
        if stream is not None:
            with contextlib.suppress(Exception):  # an unplugged device may fail to close
                stream.close()
        self._stop_thread.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        self._thread = None

    def _on_audio(self, data, frames: int, overflowed: bool) -> None:
        self._last_callback = time.monotonic()
        self._first_audio.set()
        if overflowed:
            self._overflows += 1
        if not self._ring.write(data):
            self._lost_frames += frames

    # -- recording --------------------------------------------------------

    def start(self, path: str) -> dict[str, Any]:
        with self._lock:
            if self._stream is None or self._format is None:
                raise RuntimeError("no input is open")
            if self._writer is not None:
                raise RuntimeError("already recording")
            self._drain()  # audio from before the button press is not part of the take
            target = Path(path)
            lock = FileLock(target.with_suffix(".lock"))
            if not lock.acquire():
                raise RuntimeError("another process is writing this recording")
            try:
                self._writer = WavWriter(target, *self._format)
            except Exception:
                lock.release()
                raise
            self._file_lock = lock
            self._paused = False
            self._active_seconds = 0.0
            self._active_since = time.monotonic()
            self._gaps = []
            self._seen = (self._lost_frames, self._overflows)
        return {"path": str(target)}

    def pause(self) -> dict[str, Any]:
        self._wait_for_tail()
        with self._lock:
            self._require_recording()
            self._drain()
            self._check_gaps()
            if not self._paused:
                self._active_seconds += time.monotonic() - self._active_since
            self._paused = True
            assert self._writer
            self._writer.sync()
            return {"frames": self._writer.frames}

    def resume(self) -> dict[str, Any]:
        with self._lock:
            self._require_recording()
            self._drain()  # discard what arrived while paused
            self._check_gaps()  # losses while paused are not part of the take
            if self._paused:
                self._active_since = time.monotonic()
            self._paused = False
            assert self._writer
            return {"frames": self._writer.frames}

    def mark(self) -> dict[str, Any]:
        """Frame position of "now", including audio still waiting in the ring."""
        with self._lock:
            writer = self._require_recording()
            buffered = 0 if self._paused else self._ring.available // writer.frame_bytes
            return {"frame": writer.frames + buffered}

    def _wait_for_tail(self) -> None:
        """Audio heard just before a button press is still inside the driver."""
        if self._writer is not None and not self._paused and self._stream is not None:
            time.sleep(min(self._latency, 1.0))

    def stop(self) -> dict[str, Any]:
        self._wait_for_tail()
        with self._lock:
            writer = self._require_recording()
            self._drain()
            self._check_gaps()
            if self._writer is None:  # the final drain hit a write error
                return self._summary(writer, "write failed")
            return self._finish(writer, None)

    def _require_recording(self) -> WavWriter:
        if self._writer is None:
            raise RuntimeError("not recording")
        return self._writer

    def _summary(self, writer: WavWriter, error: str | None) -> dict[str, Any]:
        assert self._format
        active = self._active_seconds
        if not self._paused:
            active += time.monotonic() - self._active_since
        return {
            # How much less audio arrived than the clock says should have: catches
            # drivers that drop data without reporting an overflow.
            "short_seconds": round(max(0.0, active - writer.frames / self._format[0]), 3),
            "path": str(writer.path),
            "frames": writer.frames,
            "gaps": list(self._gaps),
            "error": error,
        }

    def _finish(self, writer: WavWriter, error: str | None) -> dict[str, Any]:
        self._writer = None
        try:
            writer.close()
        except OSError as exc:
            error = error or f"could not finalise the file: {exc}"
        summary = self._summary(writer, error)
        if error:  # report what is really on disk, with a header that agrees
            with contextlib.suppress(OSError, ValueError):
                summary["frames"] = wav.repair(writer.path)
        if self._file_lock:
            self._file_lock.release()
            self._file_lock = None
        return summary

    def _fail(self, message: str) -> None:
        writer = self._writer
        if writer is None:
            return
        self._emit({"event": "record_failed", **self._finish(writer, message)})

    # -- writer thread ----------------------------------------------------

    def _drain(self) -> np.ndarray | None:
        """Move everything in the ring to disk (if recording). Caller holds the lock."""
        assert self._format
        _, channels, sample_format = self._format
        frame_bytes = channels * SAMPLE_BYTES[sample_format]
        size = self._ring.available - self._ring.available % frame_bytes
        if not size:
            return None
        data = self._ring.read(size)
        if self._writer is not None and not self._paused:
            try:
                self._writer.write(data)
            except OSError as exc:
                self._fail(f"writing to disk failed: {exc.strerror or exc}")
        block = to_float(data, sample_format, channels)
        if self._monitor is not None:
            self._monitor.feed(block)
        return block

    def _check_gaps(self) -> None:
        lost, overflows = self._lost_frames, self._overflows
        if (lost, overflows) == self._seen:
            return
        new_lost = lost - self._seen[0]
        self._seen = (lost, overflows)
        if self._writer is None or self._paused:
            return
        gap = {"frame": self._writer.frames, "lost_frames": new_lost}
        self._gaps.append(gap)
        self._emit({"event": "overrun", **gap})

    def _run(self) -> None:
        assert self._format
        samplerate = self._format[0]
        last_meter = last_sync = time.monotonic()
        blocks: list[np.ndarray] = []
        while not self._stop_thread.wait(0.01):
            now = time.monotonic()
            with self._lock:
                try:
                    block = self._drain()
                    self._check_gaps()
                    if self._writer is not None and now - last_sync >= SYNC_INTERVAL:
                        self._writer.sync()
                        last_sync = now
                except OSError as exc:
                    block = None
                    self._fail(f"writing to disk failed: {exc.strerror or exc}")
                frames = self._writer.frames if self._writer else 0
                state = (
                    "monitoring"
                    if self._writer is None
                    else "paused"
                    if self._paused
                    else "recording"
                )
            if block is not None:
                blocks.append(block)
            if blocks and now - last_meter >= METER_INTERVAL:
                peak, rms, clipped = measure(np.concatenate(blocks))
                blocks.clear()
                last_meter = now
                self._emit(
                    {
                        "event": "meter",
                        "peak": peak,
                        "rms": rms,
                        "clipped": clipped,
                        "frames": frames,
                        "seconds": frames / samplerate,
                        "state": state,
                        "monitor_latency": self.monitor_latency(),
                    }
                )
            if self._first_audio.is_set() and now - self._last_callback > STALL_SECONDS:
                with self._lock:
                    self._fail("the input device stopped delivering audio")
                self._emit({"event": "input_lost"})
                break
