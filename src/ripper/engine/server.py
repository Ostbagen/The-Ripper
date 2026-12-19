"""Engine process: JSON-lines commands on stdin, replies and events on stdout.

Request  {"id": 1, "cmd": "record_start", "args": {"path": "..."}}
Reply    {"id": 1, "ok": true, "result": {...}} or {"id": 1, "ok": false, "error": "..."}
Event    {"event": "meter", ...}

If the parent process disappears (stdin closes) or the engine is asked to
terminate, an active recording is finalised before exit.
"""

from __future__ import annotations

import json
import queue
import signal
import sys
import threading
from collections.abc import Callable
from typing import Any, TextIO

from ripper.engine.backends import AudioBackend, create_backend
from ripper.engine.capture import Recorder
from ripper.engine.playback import Player

_DROPPABLE = {"meter", "position"}


class _Sender:
    """Writes messages from its own thread so a slow reader never stalls audio."""

    def __init__(self, out: TextIO) -> None:
        self._out = out
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def send(self, message: dict[str, Any]) -> None:
        if message.get("event") in _DROPPABLE and self._queue.qsize() > 50:
            return
        self._queue.put(message)

    def _run(self) -> None:
        while (message := self._queue.get()) is not None:
            try:
                self._out.write(json.dumps(message) + "\n")
                self._out.flush()
            except (OSError, ValueError):
                return

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=2)


class Engine:
    def __init__(self, backend: AudioBackend, send: Callable[[dict[str, Any]], None]) -> None:
        self.backend = backend
        self.recorder = Recorder(backend, send)
        self.player = Player(backend, send)
        r, p = self.recorder, self.player
        self.commands: dict[str, Callable[..., Any]] = {
            "list_devices": self._list_devices,
            "input_open": r.open,
            "input_close": r.close,
            "record_start": r.start,
            "record_pause": r.pause,
            "record_resume": r.resume,
            "record_mark": r.mark,
            "monitor_start": r.monitor_start,
            "monitor_stop": r.monitor_stop,
            "monitor_volume": r.monitor_volume,
            "record_stop": r.stop,
            "play": p.play,
            "play_pause": p.pause,
            "play_resume": p.resume,
            "play_seek": p.seek,
            "play_dsp": p.set_dsp,
            "play_stop": p.stop,
            "set_volume": p.set_volume,
        }

    def _list_devices(self, refresh: bool = False):
        busy = self.recorder.is_open or self.player.status()["state"] != "stopped"
        return self.backend.list_devices(refresh and not busy)

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            command = self.commands[request["cmd"]]
            result = command(**request.get("args", {}))
            return {"id": request.get("id"), "ok": True, "result": result}
        except Exception as exc:  # report every failure to the caller
            return {"id": request.get("id"), "ok": False, "error": str(exc) or type(exc).__name__}

    def shutdown(self) -> None:
        self.player.stop()
        self.recorder.close()


def main() -> int:
    protocol_out = sys.stdout
    sys.stdout = sys.stderr  # stray prints must not corrupt the protocol
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent decides when we stop

    def _terminate(*_: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _terminate)
    sender = _Sender(protocol_out)
    engine = Engine(create_backend(), sender.send)
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except json.JSONDecodeError:
                continue
            if request.get("cmd") == "shutdown":
                break
            sender.send(engine.handle(request))
    finally:
        engine.shutdown()
        sender.close()
    return 0
