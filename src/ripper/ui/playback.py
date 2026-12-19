"""The persistent Spotify-style player bar and queue logic."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSlider,
    QToolButton,
    QVBoxLayout,
)

from ripper.core.coordinator import Coordinator, device_key
from ripper.core.playqueue import PlayQueue, QueueItem
from ripper.engine.client import EngineError
from ripper.storage.cover import resolve_cover
from ripper.ui.widgets import button, clock, label


class PlayerBar(QFrame):
    queue_changed = Signal()
    position = Signal(str, int)  # path, frame
    failed = Signal(str)
    now_playing = Signal(str, str)  # title, artist — for sidebar
    lyrics_requested = Signal()  # open the full lyrics screen

    def __init__(self, coordinator: Coordinator) -> None:
        super().__init__()
        self.setObjectName("playerbar")
        self.core = coordinator
        self.queue = PlayQueue()
        self.state = "stopped"
        self._status: dict[str, Any] = {}
        self._devices: list[dict[str, Any]] = []

        # ── Left: art + metadata ──────────────────────────────
        self.art = QLabel("♪")
        self.art.setObjectName("player-art")
        self.art.setFixedSize(56, 56)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art.setScaledContents(False)

        self.title = label("Nothing playing", "player-title")
        self.artist = label("", "player-artist")
        names = QVBoxLayout()
        names.setSpacing(2)
        names.setContentsMargins(0, 4, 0, 4)
        names.addWidget(self.title)
        names.addWidget(self.artist)
        names.addStretch(1)

        left = QHBoxLayout()
        left.setSpacing(12)
        left.addWidget(self.art)
        left.addLayout(names, 1)

        # ── Centre: transport + progress ─────────────────────
        self.prev_btn = button("⏮", self.previous, "transport", "Previous")
        self.play_button = button("▶", self.toggle, "transport-play", "Play or pause (Space)")
        self.next_btn = button("⏭", self.next, "transport", "Next")
        self.stop_btn = button("⏹", self.stop, "transport", "Stop")

        transport = QHBoxLayout()
        transport.setSpacing(6)
        transport.addStretch(1)
        transport.addWidget(self.prev_btn)
        transport.addWidget(self.play_button)
        transport.addWidget(self.next_btn)
        transport.addWidget(self.stop_btn)
        transport.addStretch(1)

        self.elapsed = label("0:00", "muted")
        self.total = label("0:00", "muted")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName("Playback position")
        self.seek.setRange(0, 1000)
        self.seek.sliderReleased.connect(self._seek)
        progress = QHBoxLayout()
        progress.setSpacing(8)
        progress.addWidget(self.elapsed)
        progress.addWidget(self.seek, 1)
        progress.addWidget(self.total)

        centre = QVBoxLayout()
        centre.setSpacing(4)
        centre.addLayout(transport)
        centre.addLayout(progress)

        # ── Right: lyrics + volume + device + queue ──────────
        self.lyrics_btn = button("🎤", self._request_lyrics, "transport", "Lyrics")
        self.lyrics_btn.setToolTip("Show lyrics")

        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("Volume")
        self.volume.setRange(0, 100)
        self.volume.setValue(round(coordinator.settings.volume * 100))
        self.volume.setFixedWidth(100)
        self.volume.valueChanged.connect(self._volume)

        self.output = QComboBox()
        self.output.setAccessibleName("Output device")
        self.output.setMaximumWidth(180)
        self.output.activated.connect(self._pick_output)

        self.queue_btn = button("☰", self._toggle_queue_hint, "transport", "Queue")

        self.live = QToolButton()
        self.live.setText("Restore")
        self.live.setCheckable(True)
        self.live.setChecked(coordinator.settings.live_on)
        self.live.setAccessibleName("Live restoration")
        self.live.setToolTip(
            "Restore while playing: switch on to hear it, off to hear the original. "
            "The arrow chooses what it does."
        )
        self.live.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.live.setMenu(self._live_menu())
        self.live.toggled.connect(self._live_toggled)
        self.live_status = label("", "muted")

        right = QHBoxLayout()
        right.setSpacing(10)
        right.addWidget(self.live_status)
        right.addWidget(self.live)
        right.addWidget(self.lyrics_btn)
        right.addWidget(label("🔊", "muted"))
        right.addWidget(self.volume)
        right.addWidget(self.output)
        right.addWidget(self.queue_btn)

        # ── Assemble ──────────────────────────────────────────
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(24)
        layout.addLayout(left, 2)
        layout.addLayout(centre, 5)
        layout.addLayout(right, 2)

    # ── Live restoration ──────────────────────────────────────

    def _choice_menu(self, menu: QMenu, title: str, options, current, setter) -> None:
        group = QActionGroup(menu)
        group.setExclusive(True)
        menu.addSection(title)
        for text, value in options:
            action = QAction(text, menu, checkable=True)
            action.setChecked(value == current)
            action.triggered.connect(lambda _=False, v=value: setter(v))
            group.addAction(action)
            menu.addAction(action)

    def _live_menu(self) -> QMenu:
        s = self.core.settings
        menu = QMenu(self)
        self._choice_menu(
            menu,
            "Clicks",
            [("Off", ""), ("Conservative", "conservative"), ("Balanced", "balanced")],
            s.live_clicks,
            lambda v: self._set_live("live_clicks", v),
        )
        self._choice_menu(
            menu,
            "Rumble",
            [("Off", 0), ("Cut below 15 Hz", 15), ("Cut below 20 Hz", 20), ("Cut below 30 Hz", 30)],
            s.live_rumble_hz,
            lambda v: self._set_live("live_rumble_hz", v),
        )
        menu.addSection("Hum")
        hum = QAction("Remove steady mains hum if found", menu, checkable=True)
        hum.setChecked(s.live_hum)
        hum.toggled.connect(lambda on: self._set_live("live_hum", on))
        menu.addAction(hum)
        self._choice_menu(
            menu,
            "Hiss (generic noise reduction, not Dolby)",
            [("Off", ""), ("Light", "light"), ("Medium", "medium"), ("Strong", "strong")],
            s.live_hiss,
            lambda v: self._set_live("live_hiss", v),
        )
        return menu

    def _set_live(self, name: str, value: Any) -> None:
        setattr(self.core.settings, name, value)
        if not self.live.isChecked():
            self.live.setChecked(True)  # choosing something means you want to hear it
        else:
            self._push_live()

    def _live_toggled(self, on: bool) -> None:
        self.core.settings.live_on = on
        self._push_live()

    def _push_live(self) -> None:
        if self.state != "stopped":
            self._show_live(self._request("play_dsp", **self.core.settings.live_dsp()))

    def _show_live(self, status: dict[str, Any] | None) -> None:
        dsp = (status or {}).get("dsp")
        if not dsp or not self.core.settings.live_on or not dsp["settings"]:
            self.live_status.setText("")
        elif not dsp["supported"]:
            self.live_status.setText("mono/stereo only")
        elif dsp["error"]:
            self.live_status.setText("restoration failed")
            self.live_status.setToolTip(dsp["error"])
        elif not any(dsp["settings"].values()):
            self.live_status.setText("nothing chosen")
        elif dsp["active"]:
            self.live_status.setText("restoring")
        else:
            self.live_status.setText("preparing…")

    # ── Public API (unchanged contract) ───────────────────────

    def set_devices(self, devices: list[dict[str, Any]]) -> None:
        self._devices = [d for d in devices if d["outputs"]]
        self.output.clear()
        self.output.addItem("System default")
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
            dsp=self.core.settings.live_dsp(),
        )
        if status is None:
            self._reset()
            return
        self.title.setText(item.title)
        self.artist.setText(item.artist)
        self._set_art(item.path)
        self.now_playing.emit(item.title, item.artist)
        self._show(status)

    def _set_art(self, path: str) -> None:
        row = self.core.db.file(path)
        db_cover = row["cover"] if row and "cover" in row.keys() else ""  # noqa: SIM118 (sqlite3.Row)
        cover = resolve_cover(path, db_cover or "")
        if cover:
            pix = QPixmap(cover)
            if not pix.isNull():
                self.art.setPixmap(
                    pix.scaled(
                        56,
                        56,
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self.art.setText("")
                return
        self.art.setPixmap(QPixmap())
        self.art.setText("♪")

    def toggle(self) -> None:
        if self.state == "playing":
            self._request("play_pause")
            self.state = "paused"
            self.play_button.setText("▶")
        elif self.state == "paused":
            self._request("play_resume")
            self.state = "playing"
            self.play_button.setText("⏸")
        elif item := self.queue.current or (self.queue.jump(0) if self.queue.items else None):
            self._start(item)
            self.queue_changed.emit()
        else:
            self.play_button.setText("▶")

    def stop(self) -> None:
        self._request("play_stop")
        self._reset()

    def _reset(self) -> None:
        self.state = "stopped"
        self._status = {}
        self.play_button.setText("▶")
        self.seek.setValue(0)
        self.elapsed.setText("0:00")
        self.title.setText("Nothing playing")
        self.artist.setText("")
        self.art.setPixmap(QPixmap())
        self.art.setText("♪")
        self.now_playing.emit("", "")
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
        self._show_live(status)
        self.state = status["state"]
        self.play_button.setText("⏸" if self.state == "playing" else "▶")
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

    def _request_lyrics(self) -> None:
        self.lyrics_requested.emit()

    def _toggle_queue_hint(self) -> None:
        # Placeholder — queue lives in LibraryPage for now; future popover
        pass
