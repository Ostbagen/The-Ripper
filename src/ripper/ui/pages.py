"""Library, activity and settings pages."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QSpinBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ripper.core import secrets
from ripper.core.coordinator import Coordinator
from ripper.core.playqueue import REPEAT_MODES, QueueItem
from ripper.storage import naming
from ripper.ui.lyricspanel import LyricsPanel
from ripper.ui.playback import PlayerBar
from ripper.ui.widgets import button, clock, label, table


class LibraryPage(QWidget):
    def __init__(self, coordinator: Coordinator, player: PlayerBar) -> None:
        super().__init__()
        self.core = coordinator
        self.player = player
        self._rows: list = []

        self.search = QLineEdit(placeholderText="Search title, artist or album")
        self.search.setAccessibleName("Search library")
        self.search.textChanged.connect(lambda *_: self.reload())
        header = QHBoxLayout()
        header.addWidget(label("Library", "heading"))
        header.addWidget(self.search, 1)
        header.addWidget(button("Add folder", self.add_folder))

        self.table = table(["#", "Title", "Artist", "Album", "Time", "Source"], 1, "Library tracks")
        self.table.cellDoubleClicked.connect(lambda row, _: self.play(row))
        self.empty = label("No tracks yet. Export a recording or add a folder.", "muted")
        actions = QHBoxLayout()
        actions.addWidget(button("Play", self.play, "primary"))
        actions.addWidget(button("Play next", lambda: self.enqueue(next_=True)))
        actions.addWidget(button("Add to queue", self.enqueue))
        actions.addStretch(1)
        left = QVBoxLayout()
        left.addWidget(self.empty)
        left.addWidget(self.table, 1)
        left.addLayout(actions)

        self.queue = QListWidget()
        self.queue.setAccessibleName("Playback queue")
        self.queue.itemDoubleClicked.connect(lambda item: player.play_index(self.queue.row(item)))
        shuffle = QCheckBox("Shuffle")
        shuffle.toggled.connect(lambda on: setattr(player.queue, "shuffle", on))
        repeat = QComboBox()
        repeat.setAccessibleName("Repeat mode")
        for mode in REPEAT_MODES:
            repeat.addItem(f"Repeat: {mode}", mode)
        repeat.currentIndexChanged.connect(
            lambda i: setattr(player.queue, "repeat", REPEAT_MODES[i])
        )
        modes = QHBoxLayout()
        modes.addWidget(shuffle)
        modes.addWidget(repeat)
        edit = QHBoxLayout()
        edit.addWidget(button("Up", lambda: self._move(-1)))
        edit.addWidget(button("Down", lambda: self._move(1)))
        edit.addWidget(button("Remove", self._remove))
        edit.addWidget(button("Clear", self._clear))
        right = QVBoxLayout()
        right.addWidget(label("Queue"))
        right.addWidget(self.queue, 1)
        right.addLayout(modes)
        right.addLayout(edit)
        self.lyrics = LyricsPanel(coordinator, player)
        right.addWidget(self.lyrics, 1)

        body = QHBoxLayout()
        body.addLayout(left, 3)
        body.addLayout(right, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addLayout(body, 1)
        player.queue_changed.connect(self.show_queue)

    def reload(self) -> None:
        self._rows = self.core.db.files(self.search.text())
        self.table.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            values = [
                str(row["track"] or ""),
                row["title"],
                row["artist"],
                row["album"],
                clock(row["duration"]),
                row["source_format"],
            ]
            for c, value in enumerate(values):
                self.table.setItem(r, c, QTableWidgetItem(value))
        self.empty.setVisible(not self._rows and not self.search.text())

    def _item(self, row) -> QueueItem:
        return QueueItem(row["path"], row["title"], row["artist"])

    def play(self, row: int | None = None) -> None:
        row = max(0, self.table.currentRow()) if row is None else row
        if self._rows:
            self.player.play_items([self._item(r) for r in self._rows], row)

    def enqueue(self, next_: bool = False) -> None:
        selected = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=next_)
        for row in selected:
            item = self._item(self._rows[row])
            (self.player.queue.add_next if next_ else self.player.queue.append)(item)
        self.show_queue()

    def show_queue(self) -> None:
        self.queue.clear()
        for i, item in enumerate(self.player.queue.items):
            marker = "▶ " if i == self.player.queue.index else ""
            self.queue.addItem(
                f"{marker}{item.title}" + (f"  —  {item.artist}" if item.artist else "")
            )

    def _move(self, step: int) -> None:
        row = self.queue.currentRow()
        if row >= 0:
            self.player.queue.move(row, row + step)
            self.show_queue()
            self.queue.setCurrentRow(max(0, min(row + step, self.queue.count() - 1)))

    def _remove(self) -> None:
        row = self.queue.currentRow()
        if row >= 0:
            if row == self.player.queue.index:
                self.player.stop()
            self.player.queue.remove(row)
            self.show_queue()

    def _clear(self) -> None:
        self.player.stop()
        self.player.queue.clear()
        self.show_queue()

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a music folder")
        if folder:
            self.core.scan_folder(Path(folder))


def _elapsed(start: str, end: str | None) -> str:
    finish = datetime.fromisoformat(end) if end else datetime.now().astimezone()
    return clock((finish - datetime.fromisoformat(start)).total_seconds())


class ActivityPage(QWidget):
    def __init__(self, coordinator: Coordinator) -> None:
        super().__init__()
        self.core = coordinator
        self._tasks: list = []
        self._events: list = []

        self.tasks = table(
            ["Task", "For", "Status", "Progress", "Elapsed", "Result"], 5, "Background tasks"
        )
        tasks_header = QHBoxLayout()
        tasks_header.addWidget(label("Activity", "heading"))
        tasks_header.addStretch(1)
        tasks_header.addWidget(button("Cancel selected task", self.cancel))

        self.search = QLineEdit(placeholderText="Search the log")
        self.search.setAccessibleName("Search the activity log")
        self.level = QComboBox()
        self.level.setAccessibleName("Filter by severity")
        for name, value in (("All entries", ""), ("Warnings", "warning"), ("Errors", "error")):
            self.level.addItem(name, value)
        self.search.textChanged.connect(lambda *_: self.reload())
        self.level.currentIndexChanged.connect(lambda *_: self.reload())
        filters = QHBoxLayout()
        filters.addWidget(self.search, 1)
        filters.addWidget(self.level)

        self.log = table(["Time", "Level", "For", "What happened"], 3, "Activity log")
        self.log.itemSelectionChanged.connect(self._detail)
        self.detail = QPlainTextEdit(readOnly=True, placeholderText="Details of the selected entry")
        self.detail.setMaximumHeight(100)

        layout = QVBoxLayout(self)
        layout.addLayout(tasks_header)
        layout.addWidget(self.tasks, 1)
        layout.addLayout(filters)
        layout.addWidget(self.log, 2)
        layout.addWidget(self.detail)

    def reload(self) -> None:
        self._tasks = self.core.jobs.tasks()
        self.tasks.setRowCount(len(self._tasks))
        for r, t in enumerate(self._tasks):
            progress = "" if t["progress"] is None else f"{t['progress']:.0%}"
            values = [
                t["kind"],
                t["subject"],
                t["status"],
                progress,
                _elapsed(t["started"], t["finished"]),
                t["message"],
            ]
            for c, value in enumerate(values):
                self.tasks.setItem(r, c, QTableWidgetItem(value))
        self._events = self.core.db.events(self.search.text(), self.level.currentData())
        self.log.setRowCount(len(self._events))
        for r, e in enumerate(self._events):
            values = [e["time"][:19].replace("T", " "), e["level"], e["subject"], e["message"]]
            for c, value in enumerate(values):
                self.log.setItem(r, c, QTableWidgetItem(value))

    def _detail(self) -> None:
        row = self.log.currentRow()
        if 0 <= row < len(self._events):
            self.detail.setPlainText(self._events[row]["detail"] or self._events[row]["message"])

    def cancel(self) -> None:
        row = self.tasks.currentRow()
        if 0 <= row < len(self._tasks):
            self.core.jobs.cancel(self._tasks[row]["id"])


class SettingsPage(QWidget):
    problem = Signal(str)
    saved = Signal()

    def __init__(self, coordinator: Coordinator) -> None:
        super().__init__()
        self.core = coordinator
        self.root = QLineEdit(coordinator.settings.library_root)
        folder = QHBoxLayout()
        folder.addWidget(self.root, 1)
        folder.addWidget(button("Choose", self.choose))
        self.template = QLineEdit(coordinator.settings.naming_template)
        form = QFormLayout()
        form.addRow("Library folder", folder)
        form.addRow("Naming template", self.template)
        form.addRow("", label("Fields: " + ", ".join(f"{{{f}}}" for f in naming.FIELDS), "muted"))
        self.offline = QCheckBox("Offline mode: never connect to the internet")
        self.musicbrainz = QCheckBox("Allow MusicBrainz lookups (sends album and artist names)")
        self.artwork = QCheckBox("Allow cover art downloads (Cover Art Archive)")
        self.online_lyrics = QCheckBox(
            "Allow online lyrics lookups (LRCLIB). Lyrics are copyrighted: your responsibility"
        )
        self.acoustid = QCheckBox(
            "Allow track recognition (AcoustID, non-commercial use, sends fingerprints)"
        )
        self.acoustid_key = QLineEdit(placeholderText="Your AcoustID key")
        self.acoustid_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.acoustid_key.setAccessibleName("AcoustID key")
        self.audd = QCheckBox(
            "Allow audD recognition (PAID, uploads about 20 s of audio per track)"
        )
        self.audd_token = QLineEdit(placeholderText="Your audD token")
        self.audd_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.audd_token.setAccessibleName("audD token")
        self.audd_limit = QSpinBox(minimum=0, maximum=100000, suffix=" requests / month")
        self.audd_limit.setAccessibleName("audD monthly request limit")
        self.local_prints = QCheckBox("Recognise tracks from my own library first (free, offline)")
        self.remember = QCheckBox("Remember a track in my library when I apply its name")
        self.library_count = label("", "muted")
        self.contact = QLineEdit(placeholderText="Optional email or web address")
        self.contact.setAccessibleName("Contact for the User-Agent")
        form.addRow("Network", self.offline)
        form.addRow("", self.musicbrainz)
        form.addRow("", self.artwork)
        form.addRow("", self.online_lyrics)
        form.addRow("", self.acoustid)
        form.addRow("AcoustID key", self.acoustid_key)
        form.addRow("", self.audd)
        form.addRow("audD token", self.audd_token)
        form.addRow("audD limit", self.audd_limit)
        form.addRow("", self.local_prints)
        form.addRow("", self.remember)
        forget = button(
            "Forget my fingerprint library",
            self.forget_library,
            tip="Deletes the remembered fingerprints and names. Your recordings are not touched.",
        )
        form.addRow(self.library_count, forget)
        form.addRow("Contact", self.contact)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Settings", "heading"))
        layout.addLayout(form)
        layout.addWidget(button("Save settings", self.save, "primary"))
        note = label(
            "Nothing goes online unless you press a button that says so. Release searches send "
            "the album, artist, barcode or catalogue number to MusicBrainz and then read the "
            "releases' track lists. Lyrics lookups send title, artist, album and length to "
            "LRCLIB. AcoustID receives audio fingerprints, not audio. audD is the exception: "
            "if you turn it on, about 20 s of audio per track is uploaded, and it costs money. "
            "The contact address, if given, is added to the program's identification. Capture, "
            "playback, export and your local fingerprint library work with no network at all.",
            "muted",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)

    def showEvent(self, event) -> None:
        self.refresh()
        super().showEvent(event)

    def refresh(self) -> None:
        self.root.setText(self.core.settings.library_root)
        self.template.setText(self.core.settings.naming_template)
        s = self.core.settings
        self.offline.setChecked(s.offline_mode)
        self.musicbrainz.setChecked(s.musicbrainz_enabled)
        self.artwork.setChecked(s.artwork_enabled)
        self.online_lyrics.setChecked(s.online_lyrics_enabled)
        self.acoustid.setChecked(s.acoustid_enabled)
        self.acoustid_key.clear()
        self.audd.setChecked(s.audd_enabled)
        self.audd_limit.setValue(s.audd_monthly_limit)
        self.audd_token.clear()
        self.audd_token.setPlaceholderText(
            "A token is set" if secrets.audd_token() else "Your audD token"
        )
        self.local_prints.setChecked(s.local_fingerprints_enabled)
        self.remember.setChecked(s.remember_confirmed)
        self.library_count.setText(
            f"{self.core.db.fingerprint_count()} remembered tracks; audD used this month: "
            f"{self.core.db.requests_this_month('audd')}"
        )
        self.acoustid_key.setPlaceholderText(
            "A key is set" if secrets.acoustid_key() else "Your AcoustID key"
        )
        self.contact.setText(s.contact)

    def choose(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Library folder", self.root.text())
        if folder:
            self.root.setText(folder)

    def forget_library(self) -> None:
        self.core.db.forget_fingerprints()
        self.library_count.setText("0 remembered tracks")

    def save(self) -> None:
        if self.core.recording:
            self.problem.emit("Stop the recording before changing settings.")
            return
        root = Path(self.root.text()).expanduser()
        try:
            naming.render(
                self.template.text(),
                {
                    "album_artist": "a",
                    "year": "1",
                    "album": "b",
                    "disc": 1,
                    "track": 1,
                    "artist": "a",
                    "title": "t",
                },
            )
            if not root.is_absolute():
                raise ValueError("the library folder must be a full path")
            root.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError) as exc:
            self.problem.emit(f"Not saved: {exc}")
            return
        self.core.settings.library_root = str(root)
        self.core.settings.naming_template = self.template.text()
        s = self.core.settings
        s.offline_mode = self.offline.isChecked()
        s.musicbrainz_enabled = self.musicbrainz.isChecked()
        s.artwork_enabled = self.artwork.isChecked()
        s.online_lyrics_enabled = self.online_lyrics.isChecked()
        s.acoustid_enabled = self.acoustid.isChecked()
        s.audd_enabled = self.audd.isChecked()
        s.audd_monthly_limit = self.audd_limit.value()
        s.local_fingerprints_enabled = self.local_prints.isChecked()
        s.remember_confirmed = self.remember.isChecked()
        notes = []
        for field, save, name in (
            (self.audd_token, secrets.save_audd_token, "audD token"),
            (self.acoustid_key, secrets.save_acoustid_key, "AcoustID key"),
        ):
            typed = field.text().strip()
            if typed:
                notes.append(f"{name}: {save(typed)}")
                field.clear()
        s.contact = self.contact.text().strip()
        s.save()
        self.saved.emit()
        for note in notes:  # after "Settings saved.", so a keychain problem is not hidden
            self.problem.emit(note)
        if notes:
            self.refresh()
