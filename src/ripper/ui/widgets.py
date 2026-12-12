"""Level meters, waveforms and small layout helpers."""

from __future__ import annotations

import time
from collections import deque

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QWidget,
)

from ripper.core.inputcheck import db
from ripper.ui import theme


def clock(seconds: float, tenths: bool = False) -> str:
    seconds = max(0.0, seconds)
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    text = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
    return f"{text}.{int(seconds * 10) % 10}" if tenths else text


def button(text: str, slot, name: str = "", tip: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.clicked.connect(lambda *_: slot())
    if name:
        widget.setObjectName(name)
    if tip:
        widget.setToolTip(tip)
    return widget


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)  # tags and file names are not markup
    if name:
        widget.setObjectName(name)
    return widget


def table(headers: list[str], stretch: int, accessible: str) -> QTableWidget:
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().setVisible(False)
    widget.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    widget.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    widget.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    widget.setAccessibleName(accessible)
    return widget


class LevelMeter(QWidget):
    """Peak per channel on a -60..0 dBFS scale, with peak hold and a latched CLIP."""

    FLOOR = -60.0

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(64)
        self.setAccessibleName("Input level meter")
        self.reset()

    def reset(self) -> None:
        self._peak: list[float] = [0.0, 0.0]
        self._hold: list[tuple[float, float]] = [(0.0, 0.0), (0.0, 0.0)]
        self._clipped = [False, False]
        self.update()

    def set_levels(self, peak: list[float], clipped: list[bool]) -> None:
        now = time.monotonic()
        if len(peak) != len(self._peak):
            self.reset()
            self._peak = [0.0] * len(peak)
            self._hold = [(0.0, 0.0)] * len(peak)
            self._clipped = [False] * len(peak)
        for i, value in enumerate(peak):
            self._peak[i] = value
            held, since = self._hold[i]
            if value >= held or now - since > 1.5:
                self._hold[i] = (value, now)
            self._clipped[i] |= clipped[i]
        self.update()

    def mousePressEvent(self, _event) -> None:
        self._clipped = [False] * len(self._clipped)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        count = len(self._peak)
        height = self.height() / count
        names = ["L", "R"] if count == 2 else [str(i + 1) for i in range(count)]
        left, right = 24, 110

        def x(value: float) -> float:
            level = max(self.FLOOR, min(0.0, db(value)))
            return left + (1 - level / self.FLOOR) * (self.width() - left - right)

        for i in range(count):
            top = i * height + 4
            bar = height - 8
            painter.setPen(QColor(theme.MUTED))
            painter.drawText(QRectF(0, top, left, bar), Qt.AlignmentFlag.AlignVCenter, names[i])
            painter.fillRect(QRectF(left, top, x(1.0) - left, bar), QColor(theme.RAISED))
            hot = db(self._peak[i]) > -6
            painter.fillRect(
                QRectF(left, top, x(self._peak[i]) - left, bar),
                QColor(theme.ACCENT if hot else theme.OK),
            )
            held = self._hold[i][0]
            painter.fillRect(QRectF(x(held) - 1, top, 2, bar), QColor(theme.TEXT))
            text = (
                "CLIP"
                if self._clipped[i]
                else (f"{db(held):.1f} dB" if db(held) > self.FLOOR else "-inf")
            )
            painter.setPen(QColor(theme.DANGER if self._clipped[i] else theme.TEXT))
            painter.drawText(
                QRectF(self.width() - right + 10, top, right - 10, bar),
                Qt.AlignmentFlag.AlignVCenter,
                text,
            )


class LiveWaveform(QWidget):
    """Scrolling peaks of what has been recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(110)
        self.setAccessibleName("Live recording waveform")
        self._values: deque[tuple[float, bool]] = deque(maxlen=2000)
        self._mark = False

    def clear(self) -> None:
        self._values.clear()
        self.update()

    def add(self, peak: float) -> None:
        self._values.append((peak, self._mark))
        self._mark = False
        self.update()

    def mark(self) -> None:
        self._mark = True

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.SURFACE))
        middle = self.height() / 2
        visible = list(self._values)[-max(1, self.width() // 2) :]
        for i, (peak, marked) in enumerate(visible):
            x = i * 2
            if marked:
                painter.fillRect(QRectF(x, 0, 2, self.height()), QColor(theme.TEXT))
            tall = max(1.0, peak * (middle - 4))
            painter.fillRect(QRectF(x, middle - tall, 1.5, tall * 2), QColor(theme.ACCENT))


class WaveformView(QWidget):
    """Whole-recording overview with a cursor and draggable track boundaries."""

    cursor_moved = Signal(int)
    boundary_dragged = Signal(int, int)  # segment index, frame (on release)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(170)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Recording waveform. Arrow keys move the cursor.")
        self.peaks = np.zeros((0, 2), np.float32)
        self.frames = 0
        self.samplerate = 44100
        self.starts: list[int] = [0]
        self.included: list[bool] = [True]
        self.marker_frame = 0
        self.playhead: int | None = None
        self._drag: tuple[int, int] | None = None  # boundary index, new frame
        self._press: tuple[int, float] | None = None  # boundary index, pointer x

    def set_audio(self, peaks: np.ndarray, frames: int, samplerate: int) -> None:
        self.peaks, self.frames, self.samplerate = peaks, frames, samplerate
        self.marker_frame = 0
        self.playhead = None
        self.update()

    def set_segments(self, starts: list[int], included: list[bool]) -> None:
        self.starts, self.included = starts, included
        self.update()

    def _x(self, frame: int) -> float:
        return frame / max(1, self.frames) * self.width()

    def _frame(self, x: float) -> int:
        return int(max(0.0, min(1.0, x / max(1, self.width()))) * self.frames)

    def _boundary_at(self, x: float) -> int | None:
        near = [(abs(self._x(s) - x), i) for i, s in enumerate(self.starts) if i]
        distance, index = min(near, default=(99.0, 0))
        return index if distance <= 6 else None

    def _set_cursor(self, frame: int) -> None:
        self.marker_frame = max(0, min(frame, max(0, self.frames - 1)))
        self.cursor_moved.emit(self.marker_frame)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        index = self._boundary_at(x)
        if index is None:
            self._set_cursor(self._frame(x))
        else:
            self._press = (index, x)

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._press:
            index, origin = self._press
            if self._drag or abs(x - origin) >= QApplication.startDragDistance():
                offset = int((x - origin) / max(1, self.width()) * self.frames)
                self._drag = (index, max(0, min(self.starts[index] + offset, self.frames)))
                self.update()
            return
        over = self._boundary_at(x) is not None
        self.setCursor(Qt.CursorShape.SizeHorCursor if over else Qt.CursorShape.CrossCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        press, drag = self._press, self._drag
        self._press = self._drag = None
        if drag:
            self.boundary_dragged.emit(*drag)
        elif press:  # a click on a boundary puts the cursor exactly there
            self._set_cursor(self.starts[press[0]])

    def keyPressEvent(self, event) -> None:
        step = self.samplerate // 10
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            step *= 50
        if event.key() == Qt.Key.Key_Left:
            self._set_cursor(self.marker_frame - step)
        elif event.key() == Qt.Key.Key_Right:
            self._set_cursor(self.marker_frame + step)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.SURFACE))
        width, height = self.width(), self.height()
        middle = height / 2
        for i, start in enumerate(self.starts):
            end = self.starts[i + 1] if i + 1 < len(self.starts) else self.frames
            area = QRectF(self._x(start), 0, self._x(end) - self._x(start), height)
            if not self.included[i]:
                painter.fillRect(area, QColor("#101113"))
            painter.setPen(QColor(theme.MUTED))
            text = f"{i + 1}" if self.included[i] else "skip"
            painter.drawText(area.adjusted(6, 4, 0, 0), Qt.AlignmentFlag.AlignTop, text)
        if len(self.peaks):
            painter.setPen(QPen(QColor(theme.ACCENT), 1))
            edges = np.linspace(0, len(self.peaks), width + 1).astype(int)
            for x in range(width):
                low_i = min(edges[x], len(self.peaks) - 1)
                chunk = self.peaks[low_i : max(low_i + 1, edges[x + 1])]
                low, high = float(chunk[:, 0].min()), float(chunk[:, 1].max())
                painter.drawLine(
                    QPointF(x + 0.5, middle - high * (middle - 18)),
                    QPointF(x + 0.5, middle - low * (middle - 18) + 1),
                )
        for i, start in enumerate(self.starts):
            if i:
                frame = self._drag[1] if self._drag and self._drag[0] == i else start
                painter.fillRect(QRectF(self._x(frame) - 1, 0, 2, height), QColor(theme.TEXT))
                painter.fillRect(
                    QRectF(self._x(frame) - 5, height - 12, 10, 12), QColor(theme.TEXT)
                )
        painter.setPen(QPen(QColor("#6cb6ff"), 1, Qt.PenStyle.DashLine))
        painter.drawLine(
            QPointF(self._x(self.marker_frame), 0), QPointF(self._x(self.marker_frame), height)
        )
        if self.playhead is not None:
            painter.setPen(QPen(QColor(theme.OK), 2))
            painter.drawLine(
                QPointF(self._x(self.playhead), 0), QPointF(self._x(self.playhead), height)
            )
