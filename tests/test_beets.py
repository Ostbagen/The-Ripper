"""The beets bridge, exercised with a stub `beet` script (real beets is not required)."""

import os
import stat
import sys
import threading

import pytest

from ripper.core import beets


@pytest.fixture
def stub(tmp_path):
    script = tmp_path / "bin" / "beet"
    script.parent.mkdir()
    script.write_text(
        f"#!{sys.executable}\nimport sys, time\n"
        "if 'sleep' in sys.argv: time.sleep(30)\n"
        "print('args:', ' '.join(sys.argv[1:]))\nsys.exit(3 if 'fail' in sys.argv else 0)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


@pytest.mark.skipif(os.name == "nt", reason="the stub is a shell-style script")
def test_finding_and_running(stub, tmp_path):
    assert beets.find(str(tmp_path / "empty")) is None
    beet = beets.find(str(stub.parent))
    assert beet == str(stub)
    preview = beets.import_command(beet, tmp_path / "Album")
    assert preview[1:3] == ["import", "--pretend"]
    result = beets.run(preview)
    assert result.returncode == 0 and "--pretend" in result.output


def test_commands_are_safe_by_default(tmp_path):
    cmd = beets.import_command("beet", tmp_path, pretend=False)
    assert cmd[:5] == ["beet", "import", "-q", "-C", "-W"]
    cmd = beets.import_command("beet", tmp_path, pretend=False, copy=True, write=True)
    assert "-C" not in cmd and "-W" not in cmd


@pytest.mark.skipif(os.name == "nt", reason="the stub is a shell-style script")
def test_failure_missing_program_and_cancel(stub, tmp_path):
    assert beets.run([str(stub), "fail"]).returncode == 3
    with pytest.raises(beets.BeetsError):
        beets.run([str(tmp_path / "nope")])
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    with pytest.raises(beets.BeetsError, match="stopped"):
        beets.run([str(stub), "sleep"], cancelled=stop.is_set)
