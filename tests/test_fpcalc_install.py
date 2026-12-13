"""Fetching fpcalc: checksum, unpacking and lookup, with no network."""

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from ripper.analysis import fingerprint, fpcalc_install
from ripper.analysis.fpcalc_install import Build, InstallError, extract


def make_zip(content: bytes, name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(name, content)
    return buffer.getvalue()


def test_extract_checks_the_pinned_hash_first():
    data = make_zip(b"program", "dir/fpcalc.exe")
    good = Build("x.zip", hashlib.sha256(data).hexdigest(), "dir/fpcalc.exe")
    assert extract(data, good) == b"program"
    with pytest.raises(InstallError, match="checksum"):
        extract(data + b"tampered", good)


def test_extract_reports_a_missing_member():
    data = make_zip(b"x", "other")
    build = Build("x.zip", hashlib.sha256(data).hexdigest(), "dir/fpcalc.exe")
    with pytest.raises(InstallError, match="did not contain"):
        extract(data, build)


def test_every_pinned_build_is_https_and_has_a_full_hash():
    assert fpcalc_install.BASE.startswith("https://")
    for build in fpcalc_install.BUILDS.values():
        assert len(build.sha256) == 64 and build.member.startswith("chromaprint-fpcalc-")


def test_find_fpcalc_uses_the_downloaded_copy(tmp_path, monkeypatch):
    monkeypatch.delenv(fingerprint.FPCALC_ENV, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert fingerprint.find_fpcalc(tmp_path) is None
    own = fpcalc_install.installed_path(tmp_path)
    own.write_bytes(b"x")
    assert Path(fingerprint.find_fpcalc(tmp_path) or "") == own
