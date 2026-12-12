"""Crash-tolerant PCM WAV / RF64 writer.

Capture masters are written byte-for-byte as the driver delivers them. The header
reserves room for an RF64 ``ds64`` chunk so recordings may exceed 4 GiB, and the
sizes are rewritten during capture so a killed process leaves a readable file.
"""

from __future__ import annotations

import contextlib
import os
import struct
from pathlib import Path

SAMPLE_BYTES = {"int16": 2, "int24": 3, "int32": 4}
_U32_MAX = 0xFFFFFFFF
_PCM_GUID = b"\x01\x00\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"


def _fmt_chunk(samplerate: int, channels: int, width: int) -> bytes:
    align = channels * width
    bits = width * 8
    tag = 1 if bits == 16 and channels <= 2 else 0xFFFE
    body = struct.pack("<HHIIHH", tag, channels, samplerate, samplerate * align, align, bits)
    if tag == 0xFFFE:
        mask = {1: 0x4, 2: 0x3}.get(channels, 0)
        body += struct.pack("<HHI", 22, bits, mask) + _PCM_GUID
    return b"fmt " + struct.pack("<I", len(body)) + body


class WavWriter:
    """Append interleaved little-endian PCM to a new file. Never overwrites."""

    def __init__(
        self,
        path: Path,
        samplerate: int,
        channels: int,
        sample_format: str,
        rf64_threshold: int = _U32_MAX,
    ) -> None:
        self.path = Path(path)
        self.frame_bytes = channels * SAMPLE_BYTES[sample_format]
        self._threshold = rf64_threshold
        self.data_bytes = 0
        # Unbuffered, so data_bytes never counts audio that has not reached the OS.
        self._file = open(self.path, "xb", buffering=0)  # noqa: SIM115 - closed in close()
        header = (
            b"RIFF\0\0\0\0WAVE"
            + b"JUNK"
            + struct.pack("<I", 28)
            + bytes(28)
            + _fmt_chunk(samplerate, channels, SAMPLE_BYTES[sample_format])
            + b"data\0\0\0\0"
        )
        self.data_offset = len(header)
        _write_all(self._file, header)
        self.sync()

    @property
    def frames(self) -> int:
        return self.data_bytes // self.frame_bytes

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            count = self._file.write(view)  # may be partial when the disk fills
            self.data_bytes += count
            view = view[count:]

    def sync(self, durable: bool = True) -> None:
        """Rewrite the size fields and push everything to disk."""
        _patch_sizes(
            self._file, self.data_offset, self.data_bytes, self.frame_bytes, self._threshold
        )
        if durable:
            os.fsync(self._file.fileno())

    def close(self) -> None:
        if self._file.closed:
            return
        try:
            if partial := self.data_bytes % self.frame_bytes:  # a write failed mid-frame
                self.data_bytes -= partial
                self._file.truncate(self.data_offset + self.data_bytes)
                self._file.seek(0, os.SEEK_END)
            if self.data_bytes % 2:
                with contextlib.suppress(OSError):  # padding must not cost us the header
                    self._file.write(b"\0")
            self.sync()
        finally:
            self._file.close()


def _write_all(file, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[file.write(view) :]


def _patch_sizes(file, data_offset: int, data_bytes: int, frame_bytes: int, threshold: int) -> None:
    end = file.tell()
    riff_size = data_offset - 8 + data_bytes + data_bytes % 2
    if riff_size > threshold:
        file.seek(0)
        ds64 = struct.pack("<IQQQI", 28, riff_size, data_bytes, data_bytes // frame_bytes, 0)
        _write_all(file, b"RF64" + struct.pack("<I", _U32_MAX) + b"WAVEds64" + ds64)
        file.seek(data_offset - 4)
        _write_all(file, struct.pack("<I", _U32_MAX))
    else:
        file.seek(4)
        _write_all(file, struct.pack("<I", riff_size))
        file.seek(data_offset - 4)
        _write_all(file, struct.pack("<I", data_bytes))
    file.seek(end)


def repair(path: Path) -> int:
    """Fix the header of a capture that was never closed. Returns the frame count.

    Only for files produced by :class:`WavWriter`. A trailing partial frame is
    cut off; no complete frame is ever discarded.
    """
    with open(path, "r+b", buffering=0) as file:
        head = file.read(256)
        if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            raise ValueError(f"not a WAV file: {path.name}")
        pos = 12
        frame_bytes = 0
        while pos + 8 <= len(head):
            chunk_id = head[pos : pos + 4]
            size = struct.unpack_from("<I", head, pos + 4)[0]
            if chunk_id == b"fmt ":
                frame_bytes = struct.unpack_from("<H", head, pos + 8 + 12)[0]
            if chunk_id == b"data":
                break
            pos += 8 + size + size % 2
        else:
            raise ValueError(f"no data chunk: {path.name}")
        if not frame_bytes:
            raise ValueError(f"no format chunk: {path.name}")
        data_offset = pos + 8
        available = file.seek(0, os.SEEK_END) - data_offset
        data_bytes = available - available % frame_bytes
        file.truncate(data_offset + data_bytes)
        file.seek(0, os.SEEK_END)
        if data_bytes % 2:
            with contextlib.suppress(OSError):
                file.write(b"\0")
        _patch_sizes(file, data_offset, data_bytes, frame_bytes, _U32_MAX)
    return data_bytes // frame_bytes
