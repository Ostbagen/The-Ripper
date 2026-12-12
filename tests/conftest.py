import struct
import zlib

import numpy as np
import pytest
from fakeserver import Server

from ripper.storage.session import Session
from ripper.wav import WavWriter


def tone_with_gaps(rate: int, parts: list[tuple[float, float]]) -> np.ndarray:
    """parts: (seconds, amplitude) -> stereo int24 samples held in int32."""
    pieces = []
    for seconds, amplitude in parts:
        t = np.arange(int(seconds * rate)) / rate
        pieces.append(amplitude * np.sin(2 * np.pi * 440 * t))
    signal = np.concatenate(pieces)
    ints = np.round(signal * (2**23 - 1)).astype("<i4") << 8
    return np.stack([ints, -ints], axis=1).astype("<i4")


def pcm24(samples: np.ndarray) -> bytes:
    return samples.reshape(-1).view(np.uint8).reshape(-1, 4)[:, 1:].tobytes()


@pytest.fixture
def make_session(tmp_path):
    def build(parts=((1.0, 0.5),), rate=44100, **details) -> Session:
        session = Session.create(tmp_path / "Sessions", samplerate=rate, **details)
        samples = tone_with_gaps(rate, list(parts))
        writer = WavWriter(session.master, rate, 2, "int24")
        writer.write(pcm24(samples))
        writer.close()
        session.finalise(len(samples), "complete")
        return session

    return build


def pytest_configure(config):
    config.addinivalue_line("markers", "hardware: needs a working PortAudio device")


def png(width: int = 600, height: int = 600) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\0" + bytes([40, 90, 200]) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()
