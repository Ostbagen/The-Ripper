"""Lyrics beside the queue: stored with the file first, online only if you allow it."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QListWidget, QVBoxLayout, QWidget

from ripper.core.coordinator import Coordinator, ProviderDisabled
from ripper.intelligence import lyrics
from ripper.ui.playback import PlayerBar
from ripper.ui.widgets import button, label


class LyricsPanel(QWidget):
    fetched = Signal(str, object)  # emitted from a worker thread

    def __init__(self, coordinator: Coordinator, player: PlayerBar) -> None:
        super().__init__()
        self.core = coordinator
        self.player = player
        self.path = ""
        self.synced: lyrics.SyncedLyrics | None = None
        self.lines = QListWidget()
        self.lines.setAccessibleName("Lyrics")
        self.lines.setWordWrap(True)
        self.source = label("", "muted")
        self.source.setWordWrap(True)
        self.find_button = button(
            "Find lyrics online",
            self.find_online,
            tip="Asks LRCLIB for this track. Off unless enabled in Settings.",
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label("Lyrics"))
        layout.addWidget(self.lines, 1)
        layout.addWidget(self.source)
        layout.addWidget(self.find_button)
        self.fetched.connect(self._fetched)
        player.position.connect(self._follow)

    def show_track(self, path: str) -> None:
        self.path = path
        self.synced = None
        self.lines.clear()
        found = self.core.local_lyrics(Path(path)) if path else None
        self._show(found)
        online = self.core.settings.online_lyrics_enabled and not self.core.settings.offline_mode
        self.find_button.setVisible(bool(path) and not found and online)

    def _show(self, found: lyrics.Found | None) -> None:
        self.lines.clear()
        self.synced = None
        if not found:
            self.source.setText("No lyrics stored with this track." if self.path else "")
            return
        names = {
            "sidecar-lrc": "a .lrc file beside the track",
            "embedded": "the file's tags",
            "sidecar-txt": "a .txt file beside the track",
            "lrclib": "LRCLIB, saved on this computer",
        }
        self.source.setText(f"From {names.get(found.source, found.source)}.")
        self.synced = found.parsed()
        if self.synced:
            for line in self.synced.lines:
                self.lines.addItem(line.text or "♪")
        else:
            for text in found.text.splitlines():
                self.lines.addItem(text)

    def _follow(self, path: str, frame: int) -> None:
        if path != self.path:
            self.show_track(path)
        rate = self.player.samplerate()
        if self.synced and rate:
            row = lyrics.line_index(self.synced, frame / rate)
            if row >= 0 and row != self.lines.currentRow():
                self.lines.setCurrentRow(row)

    def find_online(self) -> None:
        row = self.core.db.file(self.path)
        if not row:
            self.source.setText("This track is not in the library, so it cannot be looked up.")
            return
        try:
            self.core.find_lyrics(
                Path(self.path),
                row["title"],
                row["artist"] or row["album_artist"],
                row["album"],
                row["duration"],
                self.fetched.emit,
            )
        except ProviderDisabled as exc:
            self.source.setText(str(exc))
            return
        self.source.setText("Asking LRCLIB…")

    def _fetched(self, path: str, found: lyrics.Found | None) -> None:
        if path != self.path:
            return
        if found:
            self._show(found)
            self.find_button.setVisible(False)
        else:
            self.source.setText("LRCLIB has no lyrics for this track.")
