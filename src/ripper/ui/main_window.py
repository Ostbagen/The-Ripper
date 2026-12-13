"""Navigation, pages, the player bar and the bridge from background threads."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ripper.core.coordinator import Coordinator
from ripper.ui.lyricsscreen import LyricsScreen
from ripper.ui.pages import ActivityPage, LibraryPage, SettingsPage
from ripper.ui.playback import PlayerBar
from ripper.ui.recording import RecordingPage
from ripper.ui.review import ReviewPage
from ripper.ui.sidebar import Sidebar

# Map sidebar page ids → stack index or library sub-view
PAGE_MAP = {
    "home": ("library", "home"),
    "favorites": ("library", "favorites"),
    "albums": ("library", "albums"),
    "tracks": ("library", "tracks"),
    "album_artists": ("library", "album_artists"),
    "artists": ("library", "artists"),
    "genres": ("library", "genres"),
    "recording": ("recording", None),
    "review": ("review", None),
    "activity": ("activity", None),
    "settings": ("settings", None),
}

STACK_ORDER = ["library", "recording", "review", "activity", "settings", "lyrics"]


class MainWindow(QMainWindow):
    engine_event = Signal(object)  # emitted from the engine reader thread
    jobs_changed = Signal()  # emitted from job threads

    def __init__(self, coordinator: Coordinator, restart_engine: Callable[[], Any]) -> None:
        super().__init__()
        self.core = coordinator
        self._restart_engine = restart_engine
        self._restarts = 0
        self._previous_page: str | None = None
        self.setWindowTitle("The Ripper")
        self.resize(1280, 860)

        self.player = PlayerBar(coordinator)
        self.library = LibraryPage(coordinator, self.player)
        self.recording = RecordingPage(coordinator)
        self.review = ReviewPage(coordinator, self.player)
        self.activity = ActivityPage(coordinator)
        self.settings = SettingsPage(coordinator)
        self.lyrics = LyricsScreen(coordinator, self.player)

        self.sidebar = Sidebar()
        self.sidebar.navigated.connect(self._navigate)

        self.stack = QStackedWidget()
        for page in (
            self.library,
            self.recording,
            self.review,
            self.activity,
            self.settings,
            self.lyrics,
        ):
            self.stack.addWidget(page)

        body = QHBoxLayout()
        body.setSpacing(0)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self.sidebar)
        body.addWidget(self.stack, 1)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(body, 1)
        layout.addWidget(self.player)
        self.setCentralWidget(central)

        # Engine / jobs bridge
        self.engine_event.connect(self._on_engine_event, Qt.ConnectionType.QueuedConnection)
        self._refresh = QTimer(self, singleShot=True, interval=200)
        self._refresh.timeout.connect(self._jobs_refresh)
        self.jobs_changed.connect(self._schedule_refresh, Qt.ConnectionType.QueuedConnection)
        coordinator.jobs.on_change = self.jobs_changed.emit

        for source in (self.recording, self.review, self.settings):
            source.problem.connect(self.notify)
        self.player.failed.connect(lambda m: self.notify(f"Playback: {m}"))
        self.player.now_playing.connect(self.sidebar.set_now_playing)
        self.player.lyrics_requested.connect(self._show_lyrics)
        self.lyrics.closed.connect(self._hide_lyrics)
        self.review.status.connect(self.notify)
        self.recording.recorded.connect(self._recorded)
        self.settings.saved.connect(lambda: self.notify("Settings saved."))
        self.settings.saved.connect(self.review.load_export_settings)

        # Shortcuts
        self._shortcut("Space", self.player.toggle)
        self._shortcut("Ctrl+R", self.recording.record)
        self._shortcut("Ctrl+P", self.recording.pause)
        self._shortcut("Ctrl+.", self.recording.stop)
        self._shortcut("M", self.recording.marker)
        self._shortcut("Ctrl+1", partial(self._navigate, "home"))
        self._shortcut("Ctrl+2", partial(self._navigate, "recording"))
        self._shortcut("Ctrl+3", partial(self._navigate, "review"))
        self._shortcut("Ctrl+4", partial(self._navigate, "activity"))
        self._shortcut("Ctrl+5", partial(self._navigate, "settings"))
        self._shortcut("Ctrl+B", self.sidebar.toggle_collapse)
        self._shortcut("Ctrl+L", self._show_lyrics)
        self._shortcut("Esc", self._hide_lyrics)

        self._navigate("recording")

    def start(self) -> None:
        """Recover interrupted work, then look for devices."""
        recovered = self.core.recover()
        if recovered:
            self.notify(f"Recovered {len(recovered)} interrupted recording(s). See Track review.")
        self.player.set_devices(self.recording.load_devices())

    def _shortcut(self, keys: str, action: Callable[[], None]) -> None:
        QShortcut(QKeySequence(keys), self).activated.connect(action)

    def notify(self, message: str) -> None:
        self.statusBar().showMessage(message, 8000)

    def _navigate(self, page_id: str) -> None:
        target = PAGE_MAP.get(page_id)
        if not target:
            return
        stack_name, sub_view = target
        index = STACK_ORDER.index(stack_name)
        self.stack.setCurrentIndex(index)
        self.sidebar.select(page_id)
        self.sidebar.show()

        page = self.stack.widget(index)
        if page is self.library:
            self.library.show_view(sub_view or "tracks")
            self.library.reload()
        elif page is self.review:
            self.review.reload()
        elif page is self.activity:
            self.activity.reload()

    def _show_lyrics(self) -> None:
        # Remember where we were so Close / Esc returns there
        current = self.stack.currentIndex()
        if STACK_ORDER[current] != "lyrics":
            self._previous_page = STACK_ORDER[current]
        self.stack.setCurrentIndex(STACK_ORDER.index("lyrics"))
        self.sidebar.hide()
        self.lyrics.open_for_current()

    def _hide_lyrics(self) -> None:
        if self.stack.currentIndex() != STACK_ORDER.index("lyrics"):
            return
        self.sidebar.show()
        if self._previous_page and self._previous_page in PAGE_MAP:
            # Restore a library sub-view if possible
            self._navigate(self._previous_page if self._previous_page != "library" else "tracks")
        elif self._previous_page in STACK_ORDER:
            self.stack.setCurrentIndex(STACK_ORDER.index(self._previous_page))
        else:
            self._navigate("tracks")

    def _recorded(self, session) -> None:
        self._navigate("review")
        self.review.reload(select=session)

    def _schedule_refresh(self) -> None:
        if not self._refresh.isActive():
            self._refresh.start()

    def _jobs_refresh(self) -> None:
        self.activity.reload()
        self.library.reload()
        self.review.jobs_changed()
        latest = self.core.jobs.tasks(1)
        if latest and latest[0]["finished"]:
            self.notify(latest[0]["message"])

    @Slot(object)
    def _on_engine_event(self, event: dict[str, Any]) -> None:
        try:
            ended = self.core.handle_event(event)
        except (OSError, RuntimeError) as exc:
            ended = None
            self.notify(str(exc))
        if event["event"] == "engine_exited":
            self._engine_exited()
        self.recording.handle_event(event)
        self.player.handle_event(event)
        if ended:
            self.recording.finished(ended)
            self.notify(f"Recording stopped early: {ended.problem}")

    def _engine_exited(self) -> None:
        self._restarts += 1
        if self._restarts > 3:
            self.notify("The audio engine keeps stopping. Please restart the application.")
            return
        self.core.engine = self._restart_engine()
        self.core.recover()
        self.notify("The audio engine stopped and was restarted. See Activity.")

    def closeEvent(self, event) -> None:
        if self.core.recording:
            answer = QMessageBox.question(
                self, "Recording in progress", "Stop the recording, save it and quit?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        try:
            self.core.shutdown()
        except Exception as exc:  # the engine still finalises when its input closes
            self.core.db.log("error", "Shutdown problem", detail=str(exc))
        self.core.settings.save()
        event.accept()
