"""The persistent player bar and the logic that connects it to the queue."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QSlider, QVBoxLayout

from ripper.core.coordinator import Coordinator, device_key
from ripper.core.playqueue import PlayQueue, QueueItem
from ripper.engine.client import EngineError
from ripper.ui.widgets import button, clock, label


class PlayerBar(QFrame):
    queue_changed = Signal()
    position = Signal(str, int)  # path, frame
    failed = Signal(str)

    def __init__(self, coordinator: Coordinator) -> None:
        super().__init__()
        self.setObjectName("playerbar")
        self.core = coordinator
        self.queue = PlayQueue()
        self.state = "stopped"
        self._status: dict[str, Any] = {}
        self._devices: list[dict[str, Any]] = []

        self.title = label("Nothing playing")
        self.artist = label("", "muted")
        names = QVBoxLayout()
        names.addWidget(self.title)
        names.addWidget(self.artist)

        self.play_button = button("Play", self.toggle, "primary", "Play or pause (Space)")
        transport = QHBoxLayout()
        transport.addWidget(button("Previous", self.previous))
        transport.addWidget(self.play_button)
        transport.addWidget(button("Stop", self.stop))
        transport.addWidget(button("Next", self.next))

        self.elapsed = label("0:00", "muted")
        self.total = label("0:00", "muted")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName("Playback position")
        self.seek.setRange(0, 1000)
        self.seek.sliderReleased.connect(self._seek)
        progress = QHBoxLayout()
        progress.addWidget(self.elapsed)
        progress.addWidget(self.seek, 1)
        progress.addWidget(self.total)
        centre = QVBoxLayout()
        centre.addLayout(transport)
        centre.addLayout(progress)

        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("Volume")
        self.volume.setRange(0, 100)
        self.volume.setValue(round(coordinator.settings.volume * 100))
        self.volume.setFixedWidth(110)
        self.volume.valueChanged.connect(self._volume)
        self.output = QComboBox()
        self.output.setAccessibleName("Output device")
        self.output.setMaximumWidth(220)
        self.output.activated.connect(self._pick_output)

        layout = QHBoxLayout(self)
        layout.addLayout(names, 2)
        layout.addLayout(centre, 4)
        layout.addWidget(label("Volume", "muted"))
        layout.addWidget(self.volume)
        layout.addWidget(self.output)

    def set_devices(self, devices: list[dict[str, Any]]) -> None:
        self._devices = [d for d in devices if d["outputs"]]
        self.output.clear()
        self.output.addItem("System default output")
        for device in self._devices:
            self.output.addItem(f"{device['name']} ({device['hostapi']})")
            if device_key(device) == self.core.settings.output_device:
                self.output.setCurrentIndex(self.output.count() - 1)

    def _device_id(self) -> int | None:
        index = self.output.currentIndex() - 1
        return self._devices[index]["id"] if index >= 0 else None

    def _pick_output(self, index: int) -> None:
        self.core.settings.output_device = device_key(self._devices[index - 1]) if index > 0 else ""
        if self.state != "stopped" and self.queue.current:
            self._start(self.queue.current, self._status.get("frame", 0))

    def _request(self, cmd: str, **args: Any) -> Any:
        try:
            return self.core.engine.request(cmd, **args)
        except EngineError as exc:
            self.failed.emit(str(exc))
            return None

    def play_items(self, items: list[QueueItem], start: int = 0) -> None:
        item = self.queue.replace(items, start)
        if item:
            self._start(item)
        self.queue_changed.emit()

    def play_index(self, index: int) -> None:
        if item := self.queue.jump(index):
            self._start(item)
            self.queue_changed.emit()

    def _start(self, item: QueueItem, frame: int | None = None) -> None:
        self._request("set_volume", volume=self.volume.value() / 100)
        status = self._request(
            "play",
            path=item.path,
            start=item.start if frame is None else frame,
            end=item.end,
            device=self._device_id(),
        )
        if status is None:
            self._reset()
            return
        self.title.setText(item.title)
        self.artist.setText(item.artist)
        self._show(status)

    def toggle(self) -> None:
        if self.state == "playing":
            self._request("play_pause")
            self.state = "paused"
        elif self.state == "paused":
            self._request("play_resume")
            self.state = "playing"
        elif item := self.queue.current or (self.queue.jump(0) if self.queue.items else None):
            self._start(item)
            self.queue_changed.emit()
        self.play_button.setText("Pause" if self.state == "playing" else "Play")

    def stop(self) -> None:
        self._request("play_stop")
        self._reset()

    def _reset(self) -> None:
        self.state = "stopped"
        self._status = {}
        self.play_button.setText("Play")
        self.seek.setValue(0)
        self.elapsed.setText("0:00")
        self.position.emit("", 0)

    def next(self, finished: bool = False) -> None:
        if item := self.queue.advance(finished):
            self._start(item)
            self.queue_changed.emit()
        else:
            self.stop()

    def previous(self) -> None:
        if item := self.queue.previous():
            self._start(item)
            self.queue_changed.emit()

    def _seek(self) -> None:
        item = self.queue.current
        if self.state == "stopped" or not item:
            return
        end = self._status.get("frames", 0)
        frame = item.start + int((end - item.start) * self.seek.value() / 1000)
        if status := self._request("play_seek", frame=frame):
            self._show(status)

    def samplerate(self) -> int:
        return int(self._status.get("samplerate", 0))

    def _volume(self, value: int) -> None:
        self.core.settings.volume = value / 100
        self._request("set_volume", volume=value / 100)

    def _show(self, status: dict[str, Any]) -> None:
        item = self.queue.current
        if status["state"] == "stopped" or not item or status["path"] != item.path:
            return
        self._status = status
        self.state = status["state"]
        self.play_button.setText("Pause" if self.state == "playing" else "Play")
        rate = status["samplerate"]
        length = max(1, status["frames"] - item.start)
        done = max(0, status["frame"] - item.start)
        if not self.seek.isSliderDown():
            self.seek.setValue(int(1000 * done / length))
        self.elapsed.setText(clock(done / rate))
        self.total.setText(clock(length / rate))
        self.position.emit(status["path"], status["frame"])

    def handle_event(self, event: dict[str, Any]) -> None:
        if event["event"] == "position" and self.state != "stopped":
            self._show(event)
        elif event["event"] == "playback_finished" and self.state != "stopped":
            if self.queue.current and event["path"] == self.queue.current.path:
                self.next(finished=True)
        elif event["event"] in ("playback_error", "engine_exited"):
            self._reset()
