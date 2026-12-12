"""Recording studio: choose an input, watch levels, record, drop markers."""

from __future__ import annotations

import contextlib
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ripper.core.coordinator import Coordinator, device_key
from ripper.core.inputcheck import InputCheck
from ripper.engine.backends import COMMON_RATES
from ripper.engine.client import EngineError
from ripper.storage.session import SOURCE_FORMATS, Session
from ripper.ui.widgets import LevelMeter, LiveWaveform, button, clock, label
from ripper.wav import SAMPLE_BYTES


class RecordingPage(QWidget):
    recorded = Signal(object)  # Session
    problem = Signal(str)

    def __init__(self, coordinator: Coordinator) -> None:
        super().__init__()
        self.core = coordinator
        self.check = InputCheck()
        self.open_channels = 0
        self._devices: list[dict[str, Any]] = []
        self._outputs: list[dict[str, Any]] = []
        settings = coordinator.settings

        self.device = QComboBox()
        self.device.setAccessibleName("Input device")
        self.rate = QComboBox()
        for rate in COMMON_RATES:
            self.rate.addItem(f"{rate / 1000:g} kHz", rate)
        self.rate.setCurrentIndex(max(0, self.rate.findData(settings.samplerate)))
        self.rate.setAccessibleName("Sample rate")
        self.bit_depth = QComboBox()
        for fmt in SAMPLE_BYTES:
            self.bit_depth.addItem(f"{SAMPLE_BYTES[fmt] * 8}-bit", fmt)
        self.bit_depth.setCurrentIndex(max(0, self.bit_depth.findData(settings.sample_format)))
        self.bit_depth.setAccessibleName("Bit depth")
        self.channels = QComboBox()
        self.channels.addItem("Stereo", 2)
        self.channels.addItem("Mono", 1)
        self.channels.setCurrentIndex(max(0, self.channels.findData(settings.channels)))
        self.channels.setAccessibleName("Channels")
        for combo in (self.device, self.rate, self.bit_depth, self.channels):
            combo.activated.connect(lambda *_: self.close_input())
        self.open_button = button("Enable input", self.open_input)
        self.refresh_button = button("Rescan devices", lambda: self.load_devices(refresh=True))

        top = QHBoxLayout()
        top.addWidget(self.device, 1)
        top.addWidget(self.rate)
        top.addWidget(self.bit_depth)
        top.addWidget(self.channels)
        top.addWidget(self.open_button)
        top.addWidget(self.refresh_button)

        self.monitor_box = QCheckBox("Monitor input")
        self.monitor_box.setAccessibleName("Monitor the input through an output device")
        self.monitor_box.setToolTip(
            "Listen to the input while recording. Use headphones: speakers near the "
            "source can cause feedback."
        )
        self.monitor_box.toggled.connect(self._monitor_toggled)
        self.monitor_out = QComboBox()
        self.monitor_out.setAccessibleName("Monitoring output device")
        self.monitor_out.setMaximumWidth(260)
        self.monitor_out.activated.connect(lambda *_: self._monitor_changed())
        self.monitor_info = label("", "muted")
        monitor_row = QHBoxLayout()
        monitor_row.addWidget(self.monitor_box)
        monitor_row.addWidget(self.monitor_out)
        monitor_row.addWidget(self.monitor_info, 1)

        self.meter = LevelMeter()
        self.wave = LiveWaveform()
        self.timer = label("0:00.0", "timer")
        self.info = label("Enable an input to see levels.", "muted")
        self.warnings = label("", "warning")
        self.warnings.setWordWrap(True)

        self.record_button = button("Record", self.record, "record", "Start recording (Ctrl+R)")
        self.pause_button = button("Pause", self.pause, tip="Pause or resume (Ctrl+P)")
        self.stop_button = button("Stop", self.stop, tip="Finish and save (Ctrl+.)")
        self.marker_button = button("Add marker", self.marker, tip="Mark a track start (M)")
        controls = QHBoxLayout()
        for widget in (self.record_button, self.pause_button, self.stop_button, self.marker_button):
            widget.setMinimumSize(130, 44)
            controls.addWidget(widget)
        controls.addStretch(1)

        self.source = QComboBox()
        for name in SOURCE_FORMATS:
            self.source.addItem(name.capitalize() if name != "cd" else "CD", name)
        self.album = QLineEdit()
        self.artist = QLineEdit()
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText(
            "Cartridge, stylus, preamp, deck, tape type, speed, Dolby setting, condition"
        )
        self.notes.setMaximumHeight(70)
        form = QFormLayout()
        form.addRow("Source", self.source)
        form.addRow("Album", self.album)
        form.addRow("Album artist", self.artist)
        form.addRow("Session notes", self.notes)

        layout = QVBoxLayout(self)
        layout.addWidget(label("Recording studio", "heading"))
        layout.addLayout(top)
        layout.addWidget(self.meter)
        layout.addLayout(monitor_row)
        layout.addWidget(self.warnings)
        layout.addWidget(self.timer)
        layout.addWidget(self.info)
        layout.addWidget(self.wave, 1)
        layout.addLayout(controls)
        layout.addLayout(form)
        self._update_buttons()

    def load_devices(self, refresh: bool = False) -> list[dict[str, Any]]:
        self.close_input()
        try:
            devices = self.core.devices(refresh)
        except EngineError as exc:
            self.problem.emit(f"Could not list audio devices: {exc}")
            return []
        self._devices = [d for d in devices if d["inputs"]]
        self._outputs = [d for d in devices if d["outputs"]]
        self.monitor_out.clear()
        self.monitor_out.addItem("System default output")
        for output in self._outputs:
            self.monitor_out.addItem(f"{output['name']} ({output['hostapi']})")
        self.device.clear()
        for device in self._devices:
            self.device.addItem(f"{device['name']} ({device['hostapi']})")
        keys = [device_key(d) for d in self._devices]
        saved = self.core.settings.input_device
        if saved in keys:
            self.device.setCurrentIndex(keys.index(saved))
        else:
            for i, d in enumerate(self._devices):
                if d["default_input"]:
                    self.device.setCurrentIndex(i)
        if not self._devices:
            self.info.setText("No input devices were found.")
        self._update_buttons()
        return devices

    def open_input(self) -> None:
        index = self.device.currentIndex()
        if index < 0 or self.core.recording:
            return
        settings = self.core.settings
        settings.samplerate = self.rate.currentData()
        settings.sample_format = self.bit_depth.currentData()
        settings.channels = self.channels.currentData()
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self.core.open_input(self._devices[index])
        except EngineError as exc:
            self.open_channels = 0
            self.problem.emit(f"Could not open the input: {exc}")
        else:
            self.open_channels = result["channels"]
            self.check.reset()
            self.meter.reset()
            self.info.setText(self._space_text())
        finally:
            QGuiApplication.restoreOverrideCursor()
        self._update_buttons()

    def _monitor_device(self) -> dict[str, Any] | None:
        index = self.monitor_out.currentIndex() - 1
        return self._outputs[index] if index >= 0 else None

    def _monitor_toggled(self, on: bool) -> None:
        if not self.open_channels:
            if on:
                self.monitor_box.blockSignals(True)
                self.monitor_box.setChecked(False)
                self.monitor_box.blockSignals(False)
                self.problem.emit("Enable an input before monitoring.")
            return
        try:
            if on:
                latency = self.core.start_monitor(self._monitor_device())
                self.monitor_info.setText(f"Monitoring, about {latency * 1000:.0f} ms delay")
            else:
                self.core.stop_monitor()
                self.monitor_info.setText("")
        except EngineError as exc:
            self.monitor_box.blockSignals(True)
            self.monitor_box.setChecked(False)
            self.monitor_box.blockSignals(False)
            self.monitor_info.setText("")
            self.problem.emit(f"Monitoring failed: {exc}")

    def _monitor_changed(self) -> None:
        if self.monitor_box.isChecked():
            self._monitor_toggled(True)

    def close_input(self) -> None:
        if self.core.recording or not self.open_channels:
            return
        with contextlib.suppress(EngineError):
            self.core.engine.request("input_close")
        self.input_lost("Enable an input to see levels.")

    def input_lost(self, message: str) -> None:
        self.open_channels = 0
        self.monitor_box.blockSignals(True)
        self.monitor_box.setChecked(False)
        self.monitor_box.blockSignals(False)
        self.monitor_info.setText("")
        self.meter.reset()
        self.warnings.setText("")
        self.info.setText(message)
        self._update_buttons()

    def _space_text(self) -> str:
        s = self.core.settings
        per_minute = s.samplerate * self.open_channels * SAMPLE_BYTES[s.sample_format] * 60 / 1e6
        hours = self.core.seconds_of_space(self.open_channels) / 3600
        return (
            f"{s.samplerate / 1000:g} kHz, {SAMPLE_BYTES[s.sample_format] * 8}-bit, "
            f"{per_minute:.1f} MB per minute, about {hours:.1f} h of disk space free"
        )

    def record(self) -> None:
        if not self.open_channels or self.core.recording:
            return
        try:
            self.core.start_recording(
                self.device.currentText(),
                self.open_channels,
                source_format=self.source.currentData(),
                album=self.album.text().strip(),
                album_artist=self.artist.text().strip(),
                notes=self.notes.toPlainText().strip(),
            )
        except (EngineError, OSError, RuntimeError) as exc:
            self.problem.emit(f"Could not start recording: {exc}")
        else:
            self.wave.clear()
            self.check.reset()
            self.meter.reset()
        self._update_buttons()

    def pause(self) -> None:
        if not self.core.recording:
            return
        try:
            self.core.toggle_pause()
        except EngineError as exc:
            self.problem.emit(str(exc))
        self._update_buttons()

    def stop(self) -> None:
        if not self.core.recording:
            return
        try:
            session = self.core.stop_recording()
        except (EngineError, OSError, RuntimeError) as exc:
            self.problem.emit(f"Could not stop cleanly: {exc}")
        else:
            if session:
                self.finished(session)
        self._update_buttons()

    def finished(self, session: Session) -> None:
        for field in (self.album, self.artist):
            field.clear()
        self.notes.clear()
        self.info.setText(f"Saved {clock(session.duration)} to {session.folder}")
        self._update_buttons()
        self.recorded.emit(session)

    def marker(self) -> None:
        if not self.core.recording:
            return
        try:
            if self.core.add_marker() is not None:
                self.wave.mark()
        except (EngineError, OSError) as exc:
            self.problem.emit(str(exc))

    def _update_buttons(self) -> None:
        recording = self.core.recording is not None
        self.record_button.setEnabled(bool(self.open_channels) and not recording)
        for control in (self.pause_button, self.stop_button, self.marker_button):
            control.setEnabled(recording)
        self.pause_button.setText("Resume" if self.core.paused else "Pause")
        for widget in (
            self.device,
            self.rate,
            self.bit_depth,
            self.channels,
            self.refresh_button,
            self.source,
            self.album,
            self.artist,
            self.notes,
        ):
            widget.setEnabled(not recording)
        self.open_button.setEnabled(not recording and bool(self._devices))

    def handle_event(self, event: dict[str, Any]) -> None:
        kind = event["event"]
        if kind == "meter" and self.open_channels:
            self.meter.set_levels(event["peak"], event["clipped"])
            self.warnings.setText(
                "\n".join(self.check.add(event["peak"], event["rms"], event["clipped"]))
            )
            if self.core.recording:
                self.timer.setText(clock(event["seconds"], tenths=True))
                if event["state"] == "recording":
                    self.wave.add(max(event["peak"]))
        elif kind == "overrun":
            self.problem.emit("Audio was lost during recording; see Activity.")
        elif kind == "input_lost":
            with contextlib.suppress(EngineError):
                self.core.engine.request("input_close")
            self.input_lost("The input stopped delivering audio. Reconnect it and rescan.")
            self.problem.emit("The input device was lost. Recorded audio has been kept.")
        elif kind == "engine_exited":
            self.input_lost("The audio engine restarted. Enable the input again.")
        self._update_buttons()
