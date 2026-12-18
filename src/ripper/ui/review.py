"""Track review: adjust boundaries, name tracks, listen and export."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ripper.analysis import peaks
from ripper.core.coordinator import Coordinator
from ripper.core.playqueue import QueueItem
from ripper.storage import mp3, vorbis
from ripper.storage.export import FORMATS, LOSSY
from ripper.storage.session import SOURCE_FORMATS, Session
from ripper.ui.identifydialog import IdentifyDialog
from ripper.ui.matchdialog import MatchDialog
from ripper.ui.playback import PlayerBar
from ripper.ui.renamedialog import RenameDialog
from ripper.ui.restoredialog import RestoreDialog
from ripper.ui.retagdialog import RetagDialog
from ripper.ui.widgets import WaveformView, button, clock, label, table


class ReviewPage(QWidget):
    problem = Signal(str)
    status = Signal(str)
    suggestions = Signal(str, object)  # emitted from a worker thread
    release_splits = Signal(str, object)

    def __init__(self, coordinator: Coordinator, player: PlayerBar) -> None:
        super().__init__()
        self.core = coordinator
        self.player = player
        self.session: Session | None = None
        self._sessions: list[Session] = []
        self._filling = False
        self._peaks_missing = False
        settings = coordinator.settings

        self.picker = QComboBox()
        self.picker.setAccessibleName("Recording session")
        self.picker.activated.connect(lambda i: self.show_session(self._sessions[i]))
        header = QHBoxLayout()
        header.addWidget(label("Track review", "heading"))
        header.addWidget(self.picker, 1)
        header.addWidget(
            button(
                "Find release online…",
                self.find_release,
                tip="Look the album up on MusicBrainz and review suggested names.",
            )
        )
        header.addWidget(button("Open folder", self.open_folder))

        self.album = QLineEdit(placeholderText="Album")
        self.artist = QLineEdit(placeholderText="Album artist")
        self.year = QLineEdit(placeholderText="Year")
        self.year.setMaximumWidth(80)
        self.genre = QLineEdit(placeholderText="Genre")
        self.disc = QSpinBox(prefix="Disc ", minimum=1, maximum=99)
        self.source = QComboBox()
        for name in SOURCE_FORMATS:
            self.source.addItem(f"Source: {name}", name)
        details = QHBoxLayout()
        for widget in (self.album, self.artist, self.year, self.genre, self.disc, self.source):
            widget.setAccessibleName(
                getattr(widget, "placeholderText", lambda: "")() or "Release detail"
            )
            details.addWidget(widget)
        for edit in (self.album, self.artist, self.year, self.genre):
            edit.editingFinished.connect(self._save_details)
        self.disc.valueChanged.connect(lambda *_: self._save_details())
        self.source.activated.connect(lambda *_: self._save_details())
        self.notes = QPlainTextEdit(placeholderText="Session notes")
        self.notes.setMaximumHeight(48)
        self.notes.textChanged.connect(self._save_details)
        self.problem_label = label("", "warning")
        self.problem_label.setWordWrap(True)

        self.wave = WaveformView()
        self.wave.cursor_moved.connect(self._cursor_moved)
        self.wave.boundary_dragged.connect(self.move_boundary)
        self.cursor_label = label("Cursor 0:00.0", "muted")

        self.threshold = QDoubleSpinBox(
            minimum=-80, maximum=-10, value=settings.silence_threshold_db, suffix=" dBFS"
        )
        self.threshold.setAccessibleName("Silence threshold")
        self.gap = QDoubleSpinBox(
            minimum=0.3, maximum=10, singleStep=0.1, value=settings.silence_min_gap, suffix=" s"
        )
        self.gap.setAccessibleName("Minimum gap length")
        tools = QHBoxLayout()
        tools.addWidget(button("Play from cursor", self.play_from_cursor))
        tools.addWidget(button("Play selected track", self.play_track))
        tools.addWidget(button("Split at cursor", self.split))
        tools.addWidget(button("Merge into previous", self.merge))
        tools.addStretch(1)
        tools.addWidget(self.cursor_label)
        tools.addStretch(1)
        tools.addWidget(self.threshold)
        tools.addWidget(self.gap)
        tools.addWidget(
            button(
                "Suggest splits",
                self.suggest,
                tip="Look for quiet gaps. Suggestions need your review.",
            )
        )

        tools.addWidget(
            button(
                "Splits from release",
                self.suggest_from_release,
                tip="After Find release: look for gaps near where the release says tracks end.",
            )
        )
        tools.addWidget(
            button(
                "Identify tracks…",
                self.identify,
                tip="Recognise tracks by fingerprint (AcoustID). Off unless enabled in Settings.",
            )
        )

        tools.addWidget(
            button(
                "Update exported tags…",
                self.retag,
                tip="Write corrected titles, album details and cover into files exported earlier.",
            )
        )

        tools.addWidget(
            button(
                "Restore…",
                self.open_restore,
                tip=(
                    "Repair clicks, filter rumble and hum, reduce hiss. Each step makes a new "
                    "file; the original is never changed."
                ),
            )
        )
        tools.addWidget(
            button(
                "Rename exported files…",
                self.rename_exports,
                tip="Rename files exported earlier to match the corrected details.",
            )
        )

        self.tracks = table(
            ["Export", "Start", "Length", "Title", "Artist", "Boundary from"],
            3,
            "Tracks in this recording",
        )
        self.tracks.setEditTriggers(
            self.tracks.EditTrigger.DoubleClicked
            | self.tracks.EditTrigger.EditKeyPressed
            | self.tracks.EditTrigger.AnyKeyPressed
        )
        self.tracks.itemChanged.connect(self._item_changed)

        self.format = QComboBox()
        self.format.setAccessibleName("Export format")
        for name in FORMATS:
            self.format.addItem(name.upper(), name)
        self.format.setCurrentIndex(max(0, self.format.findData(settings.export_format)))
        self.quality = QComboBox()
        self.quality.setAccessibleName("Export quality")
        self.quality.activated.connect(lambda *_: self._export_settings())
        self.template = QLineEdit(settings.naming_template)
        self.template.setAccessibleName("Naming template")
        self.template.editingFinished.connect(self._export_settings)
        self.format.activated.connect(lambda *_: self._export_settings())
        self._show_quality()
        export_row = QHBoxLayout()
        export_row.addWidget(self.format)
        export_row.addWidget(self.quality)
        export_row.addWidget(self.template, 1)
        export_row.addWidget(button("Preview names", self.preview))
        export_row.addWidget(button("Export tracks", self.export, "primary"))
        self.preview_box = QPlainTextEdit(readOnly=True, placeholderText="File names preview")
        self.preview_box.setMaximumHeight(72)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addLayout(details)
        layout.addWidget(self.notes)
        layout.addWidget(self.problem_label)
        layout.addWidget(self.wave)
        layout.addLayout(tools)
        layout.addWidget(self.tracks, 1)
        layout.addLayout(export_row)
        layout.addWidget(self.preview_box)

        self.suggestions.connect(self._apply_suggestions)
        self.release_splits.connect(self._apply_release_splits)
        player.position.connect(self._follow)

    # -- loading ----------------------------------------------------------

    def load_export_settings(self) -> None:
        self.template.setText(self.core.settings.naming_template)
        self.format.setCurrentIndex(max(0, self.format.findData(self.core.settings.export_format)))
        self._show_quality()

    def reload(self, select: Session | None = None) -> None:
        self.load_export_settings()
        active = self.core.recording.id if self.core.recording else None
        self._sessions = [s for s in self.core.sessions() if s.id != active and s.frames]
        wanted = select or self.session
        self.picker.clear()
        for s in self._sessions:
            self.picker.addItem(f"{s.label}  ({clock(s.duration)}, {s.status})")
        ids = [s.id for s in self._sessions]
        if not ids:
            self.session = None
            return
        index = ids.index(wanted.id) if wanted and wanted.id in ids else 0
        self.picker.setCurrentIndex(index)
        self.show_session(self._sessions[index])

    def show_session(self, session: Session) -> None:
        self.session = session
        self._filling = True
        self.album.setText(session.album)
        self.artist.setText(session.album_artist)
        self.year.setText(session.year)
        self.genre.setText(session.genre)
        self.disc.setValue(session.disc)
        self.source.setCurrentIndex(max(0, self.source.findData(session.source_format)))
        self.notes.setPlainText(session.notes)
        self._filling = False
        issues = []
        if session.problem:
            issues.append(f"This recording is incomplete: {session.problem}.")
        if session.gaps:
            issues.append(f"Audio was lost in {len(session.gaps)} place(s) during capture.")
        self.problem_label.setText(" ".join(issues))
        self.problem_label.setVisible(bool(issues))
        self.preview_box.clear()
        self._load_peaks()
        self._fill_tracks()

    def _load_peaks(self) -> None:
        if not self.session:
            return
        cache = self.session.folder / "peaks.npy"
        self._peaks_missing = not cache.exists() and self.core.jobs.busy
        try:
            if self._peaks_missing:
                data = peaks.np.zeros((0, 2))
            else:
                data = peaks.load_or_compute(self.session.master)
        except (OSError, RuntimeError) as exc:
            self.problem.emit(f"Could not read the recording: {exc}")
            return
        self.wave.set_audio(data, self.session.frames, self.session.samplerate)

    def jobs_changed(self) -> None:
        if self._peaks_missing:
            self._load_peaks()

    def _fill_tracks(self, select: int = 0) -> None:
        session = self.session
        if not session:
            return
        self._filling = True
        self.tracks.setRowCount(len(session.segments))
        for row, segment in enumerate(session.segments):
            include = QTableWidgetItem(str(row + 1))
            include.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            include.setCheckState(
                Qt.CheckState.Checked if segment.include else Qt.CheckState.Unchecked
            )
            origin = {
                "start": "start of recording",
                "recording-marker": "your marker",
                "manual": "added by hand",
                "silence": "silence",
                "release-length": "release lengths",
            }[segment.method]
            if segment.confidence:
                origin += f" ({segment.confidence} confidence)"
            if segment.edited:
                origin += ", moved"
            length = (session.segment_end(row) - segment.start) / session.samplerate
            cells = [
                include,
                self._fixed(clock(segment.start / session.samplerate, tenths=True)),
                self._fixed(clock(length, tenths=True)),
                QTableWidgetItem(segment.title),
                QTableWidgetItem(segment.artist),
                self._fixed(origin),
            ]
            cells[-1].setToolTip(segment.evidence)
            for column, name in ((3, "title"), (4, "artist")):
                source = segment.provenance.get(name)
                if source:
                    cells[column].setToolTip(
                        "Typed by you" if source == "user" else f"Suggested by {source}"
                    )
            for column, cell in enumerate(cells):
                self.tracks.setItem(row, column, cell)
        self.tracks.selectRow(min(select, len(session.segments) - 1))
        self._filling = False
        self.wave.set_segments(
            [s.start for s in session.segments], [s.include for s in session.segments]
        )

    @staticmethod
    def _fixed(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        return item

    # -- editing ----------------------------------------------------------

    def _save(self) -> None:
        if self.session:
            try:
                self.session.save()
            except OSError as exc:
                self.problem.emit(f"Could not save your changes: {exc}")

    def _save_details(self) -> None:
        s = self.session
        if self._filling or not s:
            return
        for name, edit in (
            ("album", self.album),
            ("album_artist", self.artist),
            ("year", self.year),
            ("genre", self.genre),
        ):
            value = edit.text().strip()
            if value != getattr(s, name):
                s.set_album_field(name, value, "user")
        s.disc = self.disc.value()
        s.source_format = self.source.currentData()
        s.notes = self.notes.toPlainText()
        self._save()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or not self.session:
            return
        segment = self.session.segments[item.row()]
        if item.column() == 0:
            segment.include = item.checkState() == Qt.CheckState.Checked
            self.wave.set_segments(self.wave.starts, [s.include for s in self.session.segments])
        elif item.column() in (3, 4):
            name = "title" if item.column() == 3 else "artist"
            value = item.text().strip()
            if value != getattr(segment, name):
                self.session.set_track_field(item.row(), name, value, "user")
                item.setToolTip("Typed by you")
        self._save()

    def _cursor_moved(self, frame: int) -> None:
        if self.session:
            self.cursor_label.setText(
                f"Cursor {clock(frame / self.session.samplerate, tenths=True)}"
            )

    def find_release(self) -> None:
        if not self.session:
            return
        dialog = MatchDialog(self.core, self.session, self)
        dialog.applied.connect(lambda: self.show_session(dialog.session))
        dialog.exec()

    def split(self) -> None:
        if self.session:
            index = self.session.add_split(self.wave.marker_frame)
            if index is None:
                self.problem.emit("Move the cursor inside a track before splitting.")
                return
            self._save()
            self._fill_tracks(index)

    def merge(self) -> None:
        row = self.tracks.currentRow()
        if self.session and row > 0:
            self.session.remove_split(row)
            self._save()
            self._fill_tracks(row - 1)
        elif row == 0:
            self.problem.emit("The first track has nothing before it to merge into.")

    def move_boundary(self, index: int, frame: int) -> None:
        if self.session:
            self.session.move_split(index, frame)
            self._save()
            self._fill_tracks(index)

    def suggest(self) -> None:
        if not self.session:
            return
        self.core.settings.silence_threshold_db = self.threshold.value()
        self.core.settings.silence_min_gap = self.gap.value()
        self.core.analyse_splits(self.session, self.suggestions.emit)

    def suggest_from_release(self) -> None:
        if not self.session:
            return
        try:
            self.core.analyse_release_splits(self.session, self.release_splits.emit)
        except RuntimeError as exc:
            self.status.emit(str(exc))

    def _apply_release_splits(self, session_id: str, found) -> None:
        if self.session and self.session.id == session_id:
            added = self.core.apply_suggestions(self.session, found, "release-length")
            self._fill_tracks()
            self.status.emit(
                f"{added} boundaries proposed from the release's track lengths. Check each."
                if added
                else "The release lengths gave no new boundaries."
            )

    def identify(self) -> None:
        if not self.session:
            return
        dialog = IdentifyDialog(self.core, self.session, self)
        dialog.applied.connect(lambda: self.show_session(dialog.session))
        dialog.search_release.connect(self._release_search_from)
        dialog.exec()

    def retag(self) -> None:
        if not self.session:
            return
        RetagDialog(self.core, self.session, self).exec()

    def open_restore(self) -> None:
        if not self.session:
            return
        RestoreDialog(self.core, self.session, self).exec()

    def rename_exports(self) -> None:
        if not self.session:
            return
        RenameDialog(self.core, self.session, self).exec()

    def _release_search_from(self, album: str, artist: str) -> None:
        if not self.session:
            return
        dialog = MatchDialog(self.core, self.session, self)
        dialog.album.setText(album or dialog.album.text())
        dialog.artist.setText(artist or dialog.artist.text())
        dialog.applied.connect(lambda: self.show_session(dialog.session))
        dialog.exec()

    def _apply_suggestions(self, session_id: str, found) -> None:
        if self.session and self.session.id == session_id:
            added = self.core.apply_suggestions(self.session, found)
            self._fill_tracks()
            self.status.emit(
                f"{added} boundaries suggested. Listen to each before exporting."
                if added
                else "No new gaps found. Try a higher threshold or a shorter gap."
            )

    # -- listening and export ---------------------------------------------

    def _item(self, start: int, end: int, title: str) -> QueueItem:
        assert self.session
        return QueueItem(str(self.session.master), title, self.session.label, start, end)

    def play_from_cursor(self) -> None:
        if self.session:
            self.player.play_items(
                [self._item(self.wave.marker_frame, self.session.frames, "Recording preview")]
            )

    def play_track(self) -> None:
        row = self.tracks.currentRow()
        if self.session and row >= 0:
            segment = self.session.segments[row]
            self.player.play_items(
                [
                    self._item(
                        segment.start,
                        self.session.segment_end(row),
                        segment.title or f"Track {row + 1}",
                    )
                ]
            )

    def _follow(self, path: str, frame: int) -> None:
        mine = self.session is not None and path == str(self.session.master)
        self.wave.playhead = frame if mine else None
        self.wave.update()

    def _show_quality(self) -> None:
        """Offer the quality choices of the selected lossy format; hide them for lossless ones."""
        fmt = self.format.currentData()
        self.quality.setVisible(fmt in LOSSY)
        self.quality.clear()
        if fmt not in LOSSY:
            return
        table = {
            "mp3": mp3.QUALITIES,
            "ogg": vorbis.VORBIS_QUALITIES,
            "opus": vorbis.OPUS_QUALITIES,
        }[fmt]
        for q in table.values():
            self.quality.addItem(q.label, q.id)
        self.quality.setCurrentIndex(
            max(0, self.quality.findData(self.core.settings.quality_for(fmt)))
        )

    def _export_settings(self) -> None:
        settings = self.core.settings
        previous = settings.export_format
        settings.export_format = self.format.currentData()
        if settings.export_format != previous:
            self._show_quality()  # new format: list its qualities, keep each format's own choice
        elif self.quality.isVisibleTo(self) and self.quality.currentData():
            field = {"mp3": "mp3_quality", "ogg": "ogg_quality", "opus": "opus_quality"}
            setattr(settings, field[settings.export_format], self.quality.currentData())
        settings.naming_template = self.template.text()

    def preview(self) -> None:
        if not self.session:
            return
        self._export_settings()
        try:
            planned = self.core.export_plan(self.session)
        except (ValueError, OSError) as exc:
            self.preview_box.setPlainText(str(exc))
            return
        root = self.core.settings.exports_dir
        self.preview_box.setPlainText(
            f"Into {root}\n" + "\n".join(str(Path(t.path).relative_to(root)) for t in planned)
        )

    def export(self) -> None:
        if not self.session:
            return
        self._export_settings()
        try:
            self.core.export_session(self.session)
        except (ValueError, OSError, RuntimeError) as exc:
            self.problem.emit(f"Cannot export: {exc}")
        else:
            self.status.emit("Export started. Progress is shown in Activity.")

    def open_folder(self) -> None:
        if self.session:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.session.folder)))
