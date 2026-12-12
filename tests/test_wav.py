import numpy as np
import pytest
import soundfile as sf

from ripper import wav
from ripper.engine.ringbuffer import RingBuffer
from ripper.filelock import FileLock


@pytest.mark.parametrize("fmt,width", [("int16", 2), ("int24", 3), ("int32", 4)])
@pytest.mark.parametrize("channels", [1, 2, 4])
def test_header_is_readable_and_samples_are_exact(tmp_path, fmt, width, channels):
    data = np.random.default_rng(1).integers(0, 256, 1001 * channels * width, np.uint8).tobytes()
    writer = wav.WavWriter(tmp_path / "a.wav", 96000, channels, fmt)
    writer.write(data)
    writer.close()
    with sf.SoundFile(tmp_path / "a.wav") as file:
        assert (file.samplerate, file.channels, file.frames) == (96000, channels, 1001)
        read = file.read(dtype="int32", always_2d=True)
    raw = np.frombuffer(data, np.uint8).reshape(-1, width)
    wide = np.zeros((len(raw), 4), np.uint8)
    wide[:, 4 - width :] = raw
    assert np.array_equal(read.reshape(-1), wide.view("<i4")[:, 0])


def test_never_overwrites(tmp_path):
    (tmp_path / "a.wav").write_bytes(b"precious")
    with pytest.raises(FileExistsError):
        wav.WavWriter(tmp_path / "a.wav", 44100, 2, "int16")
    assert (tmp_path / "a.wav").read_bytes() == b"precious"


def test_large_files_switch_to_rf64(tmp_path):
    writer = wav.WavWriter(tmp_path / "big.wav", 44100, 2, "int16", rf64_threshold=1000)
    writer.write(bytes(4 * 5000))
    writer.close()
    assert (tmp_path / "big.wav").read_bytes()[:4] == b"RF64"
    assert sf.info(tmp_path / "big.wav").frames == 5000


def test_repair_recovers_unsynced_audio_and_drops_only_a_partial_frame(tmp_path):
    writer = wav.WavWriter(tmp_path / "a.wav", 44100, 2, "int24")
    writer.write(bytes(6 * 100 + 4))  # header still says zero; 4 stray bytes
    writer._file.flush()
    assert wav.repair(tmp_path / "a.wav") == 100
    assert sf.info(tmp_path / "a.wav").frames == 100


def test_ring_buffer_wraps_and_refuses_overflow():
    ring = RingBuffer(10)
    assert ring.write(b"abcdefg")
    assert ring.read(5) == b"abcde"
    assert ring.write(b"hijklmn")
    assert not ring.write(b"xx")
    assert ring.read() == b"fghijklmn"


def test_file_lock_excludes_a_second_holder(tmp_path):
    first, second = FileLock(tmp_path / "x.lock"), FileLock(tmp_path / "x.lock")
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()
