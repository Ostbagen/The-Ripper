import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf
from conftest import png

from ripper.storage import flactags

ffprobe = shutil.which("ffprobe")
ffmpeg = shutil.which("ffmpeg")


@pytest.fixture
def flac(tmp_path):
    path = tmp_path / "t.flac"
    t = np.arange(48000) / 48000
    audio = np.stack([0.4 * np.sin(2 * np.pi * 440 * t), 0.2 * np.sin(2 * np.pi * 660 * t)], 1)
    with sf.SoundFile(path, "w", 48000, 2, "PCM_24", format="FLAC") as f:
        f.title = "Old title"
        f.write(audio)
    return path


def samples(path):
    return sf.read(path, dtype="int32")[0]


def test_tags_merge_and_audio_is_untouched(flac):
    before = samples(flac)
    flactags.write(flac, {"TITLE": "New", "ALBUMARTIST": "Band", "ARTIST": ["A", "B"]})
    tags, pictures = flactags.read(flac)
    assert tags["TITLE"] == ["New"] and tags["ALBUMARTIST"] == ["Band"]
    assert tags["ARTIST"] == ["A", "B"] and pictures == []
    assert np.array_equal(samples(flac), before)
    flactags.write(flac, {"ALBUM": "LP"})
    assert flactags.read(flac)[0]["TITLE"] == ["New"], "untouched tags survive later writes"


def test_picture_roundtrip_and_replacement(flac):
    cover = png()
    flactags.write(flac, {}, flactags.Picture(cover, "image/png", 600, 600))
    _, [picture] = flactags.read(flac)
    assert picture.data == cover and (picture.width, picture.kind) == (600, 3)
    flactags.write(flac, {"ALBUM": "x"})
    assert flactags.read(flac)[1] == [], "a new write without a picture removes the old one"
    flactags.write(flac, {}, flactags.Picture(cover, "image/png", 600, 600))
    flactags.write(flac, {"ALBUM": "x"}, keep_pictures=True)
    assert len(flactags.read(flac)[1]) == 1


def test_unicode_and_rejects_non_flac(flac, tmp_path):
    flactags.write(flac, {"TITLE": "Sjömansvisa – 夜明け"})
    assert flactags.read(flac)[0]["TITLE"] == ["Sjömansvisa – 夜明け"]
    other = tmp_path / "x.flac"
    other.write_bytes(b"RIFFnotflac")
    with pytest.raises(flactags.FlacError):
        flactags.read(other)
    with pytest.raises(flactags.FlacError):
        flactags.write(other, {"A": "b"})
    assert other.read_bytes() == b"RIFFnotflac"
    assert not list(tmp_path.glob(".*.tags"))


@pytest.mark.skipif(not (ffprobe and ffmpeg), reason="needs ffprobe and ffmpeg")
def test_an_independent_decoder_accepts_the_result(flac):
    flactags.write(
        flac,
        {"TITLE": "Checked", "MUSICBRAINZ_ALBUMID": "abc"},
        flactags.Picture(png(), "image/png", 600, 600),
    )
    probe = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format_tags=title,musicbrainz_albumid",
            "-show_entries",
            "stream=codec_name,width,height",
            "-of",
            "default=nw=1",
            str(flac),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "tag:title=checked" in probe.lower()
    assert "width=600" in probe, "ffprobe sees the embedded cover as a video stream"
    decode = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(flac), "-map", "0:a", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    assert decode.returncode == 0 and decode.stderr.strip() == "", decode.stderr
