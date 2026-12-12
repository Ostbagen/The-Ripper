"""Find a release online and review what it would change, field by field.

Nothing is applied until you press Apply. Fields you typed yourself are shown
unticked: ticking one is how you agree to replace it.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QTableWidgetItem,
    QVBoxLayout,
)

from ripper.core import metadata
from ripper.core.coordinator import Coordinator, ProviderDisabled
from ripper.intelligence.matching import Match
from ripper.intelligence.models import ArtworkFile, ArtworkImage
from ripper.storage.session import Session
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
        self.resize(900, 720)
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

        self.status = label("", "muted")
        self.status.setWordWrap(True)
        self.candidates = table(
            ["Release", "Artist", "Details", "Match", "Tracks"], 0, "Candidate releases"
        )
        self.candidates.itemSelectionChanged.connect(self._selected)
        self.evidence = QPlainTextEdit(readOnly=True)
        self.evidence.setAccessibleName("Why this release matched")
        self.evidence.setMaximumHeight(80)

        self.diff = table(["Apply", "Field", "Now", "Suggested"], 3, "Changes this release makes")
        self.diff.itemChanged.connect(lambda *_: self._update_apply())

        self.art_status = label("", "muted")
        self.art_list = table(["Image", "Notes"], 1, "Cover art available for this release")
        art_row = QHBoxLayout()
        self.find_art = button("Find cover art", self.search_art)
        self.use_art = button("Use selected image", self.download_art)
        art_row.addWidget(self.find_art)
        art_row.addWidget(self.use_art)
        art_row.addWidget(self.art_status, 1)

        self.apply_button = button("Apply ticked changes", self.apply, "primary")
        self.reject_button = button(
            "Not this release",
            self.reject,
            tip="Remember that this is the wrong release for this search.",
        )
        bottom = QHBoxLayout()
        bottom.addWidget(self.reject_button)
        bottom.addStretch(1)
        bottom.addWidget(button("Close", self.close))
        bottom.addWidget(self.apply_button)

        self.search_button = button("Search MusicBrainz", self.search, "primary")
        layout = QVBoxLayout(self)
        layout.addWidget(label("Find release", "heading"))
        layout.addWidget(
            label(
                "Results are suggestions. Check them against your sleeve before applying.",
                "muted",
            )
        )
        layout.addLayout(form)
        layout.addWidget(self.search_button)
        layout.addWidget(self.status)
        layout.addWidget(self.candidates, 2)
        layout.addWidget(self.evidence)
        layout.addWidget(self.diff, 3)
        layout.addLayout(art_row)
        layout.addWidget(self.art_list, 1)
        layout.addLayout(bottom)

        self.results.connect(self._show_results)
        self.images.connect(self._show_images)
        self.downloaded.connect(self._downloaded)
        self._timer = QTimer(self, interval=400)
        self._timer.timeout.connect(self._poll)
        self._update_apply()
        self._show_current_cover()

    # -- search -----------------------------------------------------------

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

    # -- decisions --------------------------------------------------------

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

    def reject(self) -> None:
        match = self.current
        if match:
            self.core.remember_choice(self._key, match.release.mbid, False)
            self.status.setText("Noted. This release will rank lower for this search.")

    # -- artwork ----------------------------------------------------------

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
        self._show_current_cover()
        self.applied.emit()

    def _show_current_cover(self) -> None:
        art = self.session.artwork
        if art.get("path"):
            self.art_status.setText(
                f"Cover chosen: {art.get('width')} x {art.get('height')} "
                f"from {art.get('provider')}. It is embedded in FLAC exports "
                "and saved beside the tracks."
            )

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)
