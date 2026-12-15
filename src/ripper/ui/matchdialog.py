"""Find a release online and review what it would change, field by field.

Nothing is applied until you press Apply. Fields you typed yourself are shown
unticked: ticking one is how you agree to replace it.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ripper.core import metadata
from ripper.core.coordinator import Coordinator, ProviderDisabled
from ripper.intelligence.matching import Match
from ripper.intelligence.models import ArtworkFile, ArtworkImage
from ripper.storage import cover as cover_mod
from ripper.storage.session import Session
from ripper.ui.sections import Section, section_splitter
from ripper.ui.widgets import button, label, table

CONFIDENCE = {"high": "High", "medium": "Medium", "low": "Low"}


class MatchDialog(QDialog):
    results = Signal(object, str)  # emitted from worker threads
    images = Signal(object)
    downloaded = Signal(object)
    applied = Signal()

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find release")
        self.setMinimumSize(560, 420)
        self._fit_to_screen(860, 700)
        self.core = coordinator
        self.session = session
        self._matches: list[Match] = []
        self._changes: list[metadata.Change] = []
        self._images: list[ArtworkImage] = []
        self._key = ""
        self._job = ""
        self._filling = False

        self.album = QLineEdit(session.album, placeholderText="Album title")
        self.artist = QLineEdit(session.album_artist, placeholderText="Album artist")
        self.barcode = QLineEdit(session.release.get("barcode") or "", placeholderText="Barcode")
        self.catalog = QLineEdit(
            session.release.get("catalog_number") or "", placeholderText="Catalogue number"
        )
        for widget in (self.album, self.artist, self.barcode, self.catalog):
            widget.setAccessibleName(widget.placeholderText())
            widget.returnPressed.connect(self.search)
        form = QFormLayout()
        form.addRow("Album", self.album)
        form.addRow("Artist", self.artist)
        form.addRow("Barcode", self.barcode)
        form.addRow("Catalogue no.", self.catalog)
        self.search_button = button("Search MusicBrainz", self.search, "primary")
        search_body = QWidget()
        search_layout = QVBoxLayout(search_body)
        search_layout.setContentsMargins(4, 0, 4, 0)
        search_layout.addLayout(form)
        search_layout.addWidget(self.search_button)

        self.candidates = table(
            ["Release", "Artist", "Details", "Match", "Tracks"], 0, "Candidate releases"
        )
        self.candidates.itemSelectionChanged.connect(self._selected)
        self.evidence = QPlainTextEdit(readOnly=True)
        self.evidence.setAccessibleName("Why this release matched")
        self.evidence.setMaximumHeight(70)
        pick_body = QWidget()
        pick_layout = QVBoxLayout(pick_body)
        pick_layout.setContentsMargins(4, 0, 4, 0)
        pick_layout.addWidget(self.candidates, 1)
        pick_layout.addWidget(self.evidence)

        self.diff = table(["Apply", "Field", "Now", "Suggested"], 3, "Changes this release makes")
        self.diff.itemChanged.connect(lambda *_: self._update_apply())
        self.reject_button = button(
            "Not this release",
            self.reject_release,
            tip="Remember that this is the wrong release for this search.",
        )
        review_body = QWidget()
        review_layout = QVBoxLayout(review_body)
        review_layout.setContentsMargins(4, 0, 4, 0)
        review_layout.addWidget(self.diff, 1)
        review_layout.addWidget(self.reject_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.art_status = label("", "muted")
        self.art_status.setWordWrap(True)
        self.art_list = table(["Image", "Notes"], 1, "Cover art available for this release")
        self.find_art = button("Find cover art", self.search_art)
        self.use_art = button("Use selected image", self.download_art)
        art_row = QHBoxLayout()
        art_row.addWidget(self.find_art)
        art_row.addWidget(self.use_art)
        art_row.addWidget(self.art_status, 1)
        art_body = QWidget()
        art_layout = QVBoxLayout(art_body)
        art_layout.setContentsMargins(4, 0, 4, 0)
        art_layout.addLayout(art_row)
        art_layout.addWidget(self.art_list, 1)

        self.sections = {
            "search": Section("1. What album is it?", search_body),
            "pick": Section("2. Pick a release", pick_body),
            "review": Section("3. Review the changes", review_body),
            "art": Section("4. Cover art (optional)", art_body, expanded=False),
        }
        splitter = section_splitter(list(self.sections.values()))

        self.status = label("", "muted")
        self.status.setWordWrap(True)
        self.apply_button = button("Apply ticked changes", self.apply, "primary")
        self.close_button = button("Close", self.close)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.close_button)
        bottom.addWidget(self.apply_button)

        layout = QVBoxLayout(self)
        layout.addWidget(
            label(
                "Results are suggestions. Check them against your sleeve before applying.",
                "muted",
            )
        )
        layout.addWidget(splitter, 1)
        layout.addLayout(bottom)

        self.results.connect(self._show_results)
        self.images.connect(self._show_images)
        self.downloaded.connect(self._downloaded)
        self._timer = QTimer(self, interval=400)
        self._timer.timeout.connect(self._poll)
        self._update_apply()
        self._show_current_cover()

    def _fit_to_screen(self, width: int, height: int) -> None:
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:
            width, height = (
                min(width, int(screen.width() * 0.9)),
                min(height, int(screen.height() * 0.85)),
            )
        self.resize(width, height)

    def search(self) -> None:
        album, artist = self.album.text().strip(), self.artist.text().strip()
        barcode, catalog = self.barcode.text().strip(), self.catalog.text().strip()
        if not (album or barcode or catalog):
            self.status.setText("Enter an album title, a barcode or a catalogue number first.")
            return
        try:
            self._job = self.core.find_releases(
                self.session,
                album,
                artist,
                barcode,
                catalog,
                lambda _id, matches, key: self.results.emit(matches, key),
            )
        except ProviderDisabled as exc:
            self.status.setText(str(exc))
            return
        self.status.setText("Searching MusicBrainz…")
        self.search_button.setEnabled(False)
        self._timer.start()

    def _poll(self) -> None:
        job = next((t for t in self.core.jobs.tasks() if t["id"] == self._job), None)
        if not job or job["status"] in ("queued", "running"):
            return
        self._timer.stop()
        self.search_button.setEnabled(True)
        self.find_art.setEnabled(True)
        if job["status"] == "failed":
            self.status.setText(f"{job['message']}. Your recording is not affected.")

    def _show_results(self, matches: list[Match], key: str) -> None:
        self._matches, self._key = matches, key
        self.candidates.setRowCount(len(matches))
        for row, m in enumerate(matches):
            r = m.release
            details = ", ".join(x for x in (r.year, r.country, r.label, r.catalog_number) if x)
            confidence = f"{CONFIDENCE[m.confidence]} ({m.score:.0%})"
            if m.ambiguous:
                confidence += ", similar to another"
            for col, text in enumerate(
                (r.title, r.artist, details, confidence, str(r.track_count))
            ):
                self.candidates.setItem(row, col, QTableWidgetItem(text))
        if not matches:
            self.status.setText("MusicBrainz found no releases. Try fewer or different words.")
            return
        self.status.setText(
            f"{len(matches)} candidate(s). Pick one to see what it would change."
            + (" Several look alike, so please choose carefully." if matches[0].ambiguous else "")
        )
        self.sections["search"].set_expanded(False)
        self.sections["pick"].set_expanded(True)
        self.sections["review"].set_expanded(True)
        self.candidates.selectRow(0)

    @property
    def current(self) -> Match | None:
        row = self.candidates.currentRow()
        return self._matches[row] if 0 <= row < len(self._matches) else None

    def _selected(self) -> None:
        match = self.current
        self.diff.blockSignals(True)
        self.diff.setRowCount(0)
        self._changes = []
        if match:
            self._changes = metadata.plan(self.session, match)
            lines = list(match.evidence) + list(match.notes)
            if match.alignment is None:
                lines.append("The recorded tracks could not be placed on this release.")
            self.evidence.setPlainText("\n".join(lines))
            self.diff.setRowCount(len(self._changes))
            for row, c in enumerate(self._changes):
                tick = QTableWidgetItem()
                tick.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                tick.setCheckState(
                    Qt.CheckState.Unchecked if c.protected else Qt.CheckState.Checked
                )
                self.diff.setItem(row, 0, tick)
                self.diff.setItem(row, 1, QTableWidgetItem(c.label))
                self.diff.setItem(
                    row, 2, QTableWidgetItem(c.old + ("  (you typed this)" if c.protected else ""))
                )
                self.diff.setItem(row, 3, QTableWidgetItem(c.new))
        self.diff.blockSignals(False)
        self._update_apply()

    def _update_apply(self) -> None:
        self.apply_button.setEnabled(self.current is not None)
        self.reject_button.setEnabled(self.current is not None)

    def _ticked(self) -> set[str]:
        return {
            c.key
            for row, c in enumerate(self._changes)
            if (item := self.diff.item(row, 0)) and item.checkState() == Qt.CheckState.Checked
        }

    def apply(self) -> None:
        match = self.current
        if not match:
            return
        applied = metadata.apply(self.session, match, self._ticked())
        try:
            self.session.save()
        except OSError as exc:
            self.status.setText(f"Could not save: {exc}")
            return
        self.core.remember_choice(self._key, match.release.mbid, True)
        self.status.setText(
            f"Applied {len(applied)} change(s). Nothing is written to files until you export."
        )
        self._selected()
        self.applied.emit()

    def reject_release(self) -> None:
        match = self.current
        if match:
            self.core.remember_choice(self._key, match.release.mbid, False)
            self.status.setText("Noted. This release will rank lower for this search.")

    def search_art(self) -> None:
        match = self.current
        mbid = match.release.mbid if match else self.session.release.get("mbid")
        if not mbid:
            self.art_status.setText("Choose a release first.")
            return
        try:
            self._job = self.core.find_artwork(
                mbid, self.session.label, lambda _m, images: self.images.emit(images)
            )
        except ProviderDisabled as exc:
            self.art_status.setText(str(exc))
            return
        self.art_status.setText("Looking for cover art…")
        self._timer.start()

    def _show_images(self, images: list[ArtworkImage]) -> None:
        self._images = images
        self.art_list.setRowCount(len(images))
        for row, image in enumerate(images):
            kind = ", ".join(image.types) or "Image"
            self.art_list.setItem(row, 0, QTableWidgetItem(kind))
            self.art_list.setItem(row, 1, QTableWidgetItem(image.comment))
        self.art_status.setText(
            f"{len(images)} image(s) listed." if images else "No cover art is listed."
        )
        if images:
            self.art_list.selectRow(0)

    def download_art(self) -> None:
        row = self.art_list.currentRow()
        if not 0 <= row < len(self._images):
            self.art_status.setText("Select an image first.")
            return
        try:
            self.core.download_artwork(
                self._images[row],
                self.session.folder / "artwork",
                self.session.label,
                self.downloaded.emit,
            )
        except ProviderDisabled as exc:
            self.art_status.setText(str(exc))
            return
        self.art_status.setText("Downloading…")

    def _downloaded(self, file: ArtworkFile) -> None:
        self.session.artwork = {
            "path": file.path,
            "checksum": file.checksum,
            "width": file.width,
            "height": file.height,
            "content_type": file.content_type,
            "source_url": file.source_url,
            "provider": file.provider,
            "retrieved_at": file.retrieved_at,
        }
        try:
            self.session.save()
        except OSError as exc:
            self.art_status.setText(f"Could not save: {exc}")
            return

        # Also push the cover into the library: sidecar cover.jpg + embed FLAC/MP3.
        image_path = Path(file.path)
        written, embedded, warnings = cover_mod.apply_to_library(
            self.core.db,
            image_path,
            album=self.session.album,
            album_artist=self.session.album_artist,
            session_id=self.session.id,
        )
        parts = [
            f"Cover chosen: {file.width} x {file.height} from {file.provider}.",
            "It will be embedded on export and saved as cover.jpg beside tracks.",
        ]
        if written or embedded:
            parts.append(
                f"Updated library: {written} folder(s) got cover.jpg, "
                f"{embedded} file(s) embedded."
            )
        if warnings:
            parts.append(warnings[0])
        self.art_status.setText(" ".join(parts))
        self._show_current_cover()
        self.applied.emit()

    def _show_current_cover(self) -> None:
        art = self.session.artwork
        if art.get("path"):
            self.art_status.setText(
                f"Cover chosen: {art.get('width')} x {art.get('height')} "
                f"from {art.get('provider')}. It is embedded in FLAC/MP3 and "
                "saved as cover.jpg beside the tracks."
            )

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)
