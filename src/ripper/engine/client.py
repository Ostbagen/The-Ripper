"""Parent-side handle to the engine process."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any


class EngineError(RuntimeError):
    pass


class EngineTimeout(EngineError):
    """No answer yet. The command may still be carried out."""


class EngineClient:
    """Spawns ``python -m ripper.engine`` and talks to it.

    ``on_event`` is called from a background thread.
    """

    def __init__(
        self, on_event: Callable[[dict[str, Any]], None], env: dict[str, str] | None = None
    ) -> None:
        self._on_event = on_event
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._next_id = 0
        self._closing = False
        child_env = {**os.environ, **(env or {})}
        package_root = str(Path(__file__).resolve().parents[2])
        child_env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [package_root, child_env.get("PYTHONPATH")])
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "ripper.engine"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=child_env,
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def _read(self) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            message = json.loads(line)
            if "event" in message and "id" not in message:
                self._on_event(message)
                continue
            with self._lock:
                waiter = self._pending.pop(message.get("id"), None)
            if waiter:
                waiter.put(message)
        with self._lock:
            waiters, self._pending = list(self._pending.values()), {}
        for waiter in waiters:
            waiter.put({"ok": False, "error": "the audio engine stopped"})
        if not self._closing:
            self._on_event({"event": "engine_exited"})

    def request(self, cmd: str, timeout: float = 15.0, **args: Any) -> Any:
        waiter: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            self._pending[request_id] = waiter
            try:
                assert self.process.stdin
                self.process.stdin.write(
                    json.dumps({"id": request_id, "cmd": cmd, "args": args}) + "\n"
                )
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                self._pending.pop(request_id, None)
                raise EngineError("the audio engine is not running") from exc
        try:
            reply = waiter.get(timeout=timeout)
        except queue.Empty:
            raise EngineTimeout(f"the audio engine did not answer '{cmd}'") from None
        if not reply["ok"]:
            raise EngineError(reply["error"])
        return reply["result"]

    def close(self) -> None:
        """Ask the engine to finalise and exit. It is never force-killed mid-write."""
        self._closing = True
        try:
            assert self.process.stdin
            self.process.stdin.close()
            self.process.wait(timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass
