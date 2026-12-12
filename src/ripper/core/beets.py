"""Optional bridge to an external beets install (https://beets.io).

The Ripper does not need beets and never bundles or forks it. If ``beet`` is on the PATH
the user may hand an exported folder to it. Only the options documented in beets'
command-line reference are used (``import --pretend``, ``-q``, ``-C``, ``-W``, ``-l``).

Status: a prototype tested against a stub ``beet`` script, **not against a real beets
install**. beets has its own configuration, library and prompts, so we run it quietly,
never let it copy or rewrite tags unless asked, and show its output unchanged.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TIMEOUT = 3600.0


class BeetsError(RuntimeError):
    pass


@dataclass(frozen=True)
class BeetsResult:
    command: tuple[str, ...]
    returncode: int
    output: str


def find(path: str | None = None) -> str | None:
    """The ``beet`` executable, or None. Nothing is installed or downloaded."""
    return shutil.which("beet", path=path)


def import_command(
    beet: str,
    folder: Path,
    *,
    pretend: bool = True,
    copy: bool = False,
    write: bool = False,
    log: Path | None = None,
) -> list[str]:
    """Build the command. Defaults are the safe ones: preview only, no copy, no tag writes."""
    command = [beet, "import"]
    if pretend:
        command.append("--pretend")
    else:
        command.append("-q")  # autotag without prompting; uncertain matches are skipped
        if not copy:
            command.append("-C")
        if not write:
            command.append("-W")
        if log:
            command += ["-l", str(log)]
    command.append(str(folder))
    return command


def run(
    command: list[str],
    cancelled: Callable[[], bool] = lambda: False,
    timeout: float = TIMEOUT,
) -> BeetsResult:
    """Run a command built by :func:`import_command`, capturing all output."""
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    except OSError as exc:
        raise BeetsError(f"could not start beets: {exc}") from exc
    waited = 0.0
    while True:
        try:
            output, _ = process.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            waited += 0.2
            if cancelled() or waited > timeout:
                process.kill()
                process.communicate()
                raise BeetsError("beets was stopped") from None
    return BeetsResult(tuple(command), process.returncode, output)
