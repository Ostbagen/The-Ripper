"""Full lyrics screen: album art on the left, scrollable/synced lyrics on the right."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ripper.core.coordinator import Coordinator, ProviderDisabled
from ripper.intelligence import lyrics
from ripper.ui.playback import PlayerBar
from ripper.ui.widgets import button, label


class LyricsScreen(QWidget):
    """Split view: large art + track info | scrollable lyrics (synced when available)."""

    closed = Signal()
    fetched = Signal(str, object)  # path, Found | None — from worker thread

    def __init__(self, coordinator: Coordinator, player: PlayerBar) -> None:
        super().__init__()
        self.setObjectName("lyrics-screen")
        self.core = coordinator
        self.player = player
        self.path = ""
        self.synced: lyrics.SyncedLyrics | None = None
        self._rows: list = []  # parallel to list items for highlighting

        # ── Left panel: art + metadata ────────────────────────
        self.art = QLabel("♪")
        self.art.setObjectName("lyrics-art")
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art.setMinimumSize(280, 280)
        self.art.setMaximumSize(420, 420)
        self.art.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.title = label("", "lyrics-title")
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPointSize(18)
        font.setWeight(QFont.Weight.DemiBold)
        self.title.setFont(font)

        self.artist = label("", "lyrics-artist")
        self.artist.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.artist.setWordWrap(True)

        self.album = label("", "muted")
        self.album.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.source = label("", "muted")
        self.source.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source.setWordWrap(True)

        left = QVBoxLayout()
        left.setSpacing(12)
        left.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.addStretch(1)
        left.addWidget(self.art, 0, Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self.title)
        left.addWidget(self.artist)
        left.addWidget(self.album)
        left.addWidget(self.source)
        left.addStretch(2)

        left_frame = QFrame()
        left_frame.setObjectName("lyrics-left")
        left_frame.setLayout(left)
        left_frame.setMinimumWidth(320)
        left_frame.setMaximumWidth(480)

        # ── Right panel: lyrics or search CTA ─────────────────
        self.lines = QListWidget()
        self.lines.setObjectName("lyrics-lines")
        self.lines.setAccessibleName("Lyrics")
        self.lines.setWordWrap(True)
        self.lines.setSpacing(6)
        self.lines.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.lines.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # Empty state with search button centred
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_msg = label("No lyrics for this track", "muted")
        self.empty_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_btn = QPushButton("🔍  Search for lyrics")
        self.search_btn.setObjectName("primary")
        self.search_btn.setFixedHeight(40)
        self.search_btn.setMinimumWidth(200)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self.find_online)
        empty_layout.addWidget(self.empty_msg)
        empty_layout.addSpacing(16)
        empty_layout.addWidget(self.search_btn, 0, Qt.AlignmentFlag.AlignCenter)

        self.right_stack = QVBoxLayout()
        self.right_stack.setContentsMargins(0, 0, 0, 0)
        self.right_stack.addWidget(self.lines, 1)
        self.right_stack.addWidget(self.empty, 1)

        right = QWidget()
        right.setObjectName("lyrics-right")
        right.setLayout(self.right_stack)

        # ── Top bar with close ────────────────────────────────
        self.close_btn = button("✕  Close", self._close, tip="Close lyrics (Esc)")
        top = QHBoxLayout()
        top.addStretch(1)
        top.addWidget(self.close_btn)

        # ── Assemble ──────────────────────────────────────────
        body = QHBoxLayout()
        body.setSpacing(0)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(left_frame, 2)
        body.addWidget(right, 3)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addLayout(body, 1)

        self.fetched.connect(self._fetched)
        player.position.connect(self._follow)
        player.now_playing.connect(self._on_track_change)

        self._show_empty(True)

    # ── Public API ────────────────────────────────────────────

    def open_for_current(self) -> None:
        """Show lyrics for whatever is playing (or last known path)."""
        item = self.player.queue.current
        if item:
            self.show_track(item.path, item.title, item.artist)
        elif self.path:
            self.show_track(self.path)
        else:
            self.title.setText("Nothing playing")
            self.artist.setText("")
            self.album.setText("")
            self._show_empty(True)
            self.empty_msg.setText("Play a track to see lyrics")
            self.search_btn.setVisible(False)

    def show_track(self, path: str, title: str = "", artist: str = "") -> None:
        self.path = path
        self.synced = None
        self.lines.clear()
        self._rows = []

        row = self.core.db.file(path) if path else None
        if row:
            self.title.setText(row["title"] or title or Path(path).stem)
            self.artist.setText(row["artist"] or artist)
            self.album.setText(
                (row["album"] or "") + (f"  ·  {row['year']}" if row["year"] else "")
            )
            cover = row["cover"] if "cover" in row.keys() else ""
            self._load_art(cover or "")
        else:
            self.title.setText(title or (Path(path).stem if path else ""))
            self.artist.setText(artist)
            self.album.setText("")
            self.art.setText("♪")
            self.art.setPixmap(QPixmap())

        found = self.core.local_lyrics(Path(path)) if path else None
        self._show(found)

    # ── Internals ─────────────────────────────────────────────

    def _load_art(self, cover_path: str) -> None:
        if cover_path and Path(cover_path).is_file():
            pix = QPixmap(cover_path)
            if not pix.isNull():
                self.art.setPixmap(
                    pix.scaled(
                        360,
                        360,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self.art.setText("")
                return
        self.art.setPixmap(QPixmap())
        self.art.setText("♪")

    def _show(self, found: lyrics.Found | None) -> None:
        self.lines.clear()
        self._rows = []
        self.synced = None
        if not found:
            self.source.setText("")
            self._show_empty(True)
            online = (
                self.core.settings.online_lyrics_enabled and not self.core.settings.offline_mode
            )
            self.search_btn.setVisible(bool(self.path) and online)
            self.empty_msg.setText(
                "No lyrics for this track"
                if self.path
                else "Play a track to see lyrics"
            )
            if self.path and not online:
                self.empty_msg.setText(
                    "No lyrics stored with this track.\n"
                    "Enable online lyrics in Settings to search."
                )
            return

        names = {
            "sidecar-lrc": "Synced · .lrc file",
            "embedded": "From file tags",
            "sidecar-txt": "Plain text sidecar",
            "lrclib": "LRCLIB (saved locally)",
        }
        self.source.setText(names.get(found.source, found.source))
        self.synced = found.parsed()
        self._show_empty(False)

        if self.synced:
            for line in self.synced.lines:
                item = QListWidgetItem(line.text or "♪")
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                self.lines.addItem(item)
                self._rows.append(line)
        else:
            for text in found.text.splitlines():
                item = QListWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                self.lines.addItem(item)

    def _show_empty(self, empty: bool) -> None:
        self.lines.setVisible(not empty)
        self.empty.setVisible(empty)

    def _follow(self, path: str, frame: int) -> None:
        if path and path != self.path:
            item = self.player.queue.current
            title = item.title if item else ""
            artist = item.artist if item else ""
            self.show_track(path, title, artist)
        rate = self.player.samplerate()
        if self.synced and rate and self.lines.count():
            row = lyrics.line_index(self.synced, frame / rate)
            if 0 <= row < self.lines.count() and row != self.lines.currentRow():
                self.lines.setCurrentRow(row)
                self.lines.scrollToItem(
                    self.lines.item(row),
                    QListWidget.ScrollHint.PositionAtCenter,
                )

    def _on_track_change(self, title: str, artist: str) -> None:
        item = self.player.queue.current
        if item and self.isVisible():
            self.show_track(item.path, title, artist)

    def find_online(self) -> None:
        row = self.core.db.file(self.path) if self.path else None
        if not row:
            self.empty_msg.setText("This track is not in the library, so it cannot be looked up.")
            self.search_btn.setVisible(False)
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
            self.empty_msg.setText(str(exc))
            self.search_btn.setVisible(False)
            return
        self.empty_msg.setText("Searching LRCLIB…")
        self.search_btn.setEnabled(False)

    def _fetched(self, path: str, found: lyrics.Found | None) -> None:
        self.search_btn.setEnabled(True)
        if path != self.path:
            return
        if found:
            self._show(found)
        else:
            self.empty_msg.setText("No lyrics found for this track.")
            self.search_btn.setVisible(True)

    def _close(self) -> None:
        self.closed.emit()
