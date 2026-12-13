"""Recognise tracks by fingerprint (AcoustID) and review the suggestions.

Only fingerprints leave the computer, never audio. Nothing is applied until you press
Apply, and names you typed yourself are left unticked.
"""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from ripper.core.coordinator import Coordinator, ProviderDisabled
from ripper.intelligence.acoustid import Candidate
from ripper.storage.session import Session
from ripper.ui.widgets import button, label, table

CONFIDENT = 0.9
SHOWN = 3


class IdentifyDialog(QDialog):
    results = Signal(object)
    applied = Signal()
    search_release = Signal(str, str)  # album, artist to prefill Find release

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Identify tracks")
        self.resize(860, 560)
        self.core, self.session = coordinator, session
        self._rows: list[tuple[int, Candidate]] = []
        self._job = ""
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        self.grid = table(
            ["Apply", "Track", "Match", "Title", "Artist", "Album"], 3, "Recognition suggestions"
        )
        self.run_button = button("Identify tracks", self.run, "primary")
        self.apply_button = button("Apply ticked names", self.apply, "primary")
        self.apply_button.setEnabled(False)
        self.release_button = button("Use for release search", self.use_for_release)
        self.release_button.setEnabled(False)
        bottom = QHBoxLayout()
        bottom.addWidget(self.release_button)
        bottom.addStretch(1)
        bottom.addWidget(button("Close", self.close))
        bottom.addWidget(self.apply_button)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Identify tracks", "heading"))
        layout.addWidget(
            label(
                "Each track's fingerprint is sent to AcoustID (free for non-commercial use). "
                "Matches are suggestions: a high score on a live or remastered version can still "
                "name the wrong release.",
                "muted",
            )
        )
        layout.addWidget(self.run_button)
        layout.addWidget(self.status)
        layout.addWidget(self.grid, 1)
        layout.addLayout(bottom)
        self.results.connect(self._show)
        self._timer = QTimer(self, interval=400)
        self._timer.timeout.connect(self._poll)

    def run(self) -> None:
        try:
            self._job = self.core.identify_tracks(
                self.session, lambda _id, found: self.results.emit(found)
            )
        except ProviderDisabled as exc:
            self.status.setText(str(exc))
            return
        self.status.setText("Fingerprinting and asking AcoustID…")
        self.run_button.setEnabled(False)
        self._timer.start()

    def _poll(self) -> None:
        job = next((t for t in self.core.jobs.tasks() if t["id"] == self._job), None)
        if not job or job["status"] in ("queued", "running"):
            return
        self._timer.stop()
        self.run_button.setEnabled(True)
        if job["status"] == "failed":
            self.status.setText(f"{job['message']}. Your recording is not affected.")

    def _show(self, found: dict[int, list[Candidate] | str]) -> None:
        self.grid.blockSignals(True)
        self.grid.setRowCount(0)
        self._rows = []
        notes: list[str] = []
        for index in sorted(found):
            outcome = found[index]
            if isinstance(outcome, str):
                notes.append(f"Track {index + 1}: {outcome}")
                continue
            if not outcome:
                notes.append(f"Track {index + 1}: no match found")
            for rank, cand in enumerate(outcome[:SHOWN]):
                self._rows.append((index, cand))
                row = self.grid.rowCount()
                self.grid.insertRow(row)
                segment = self.session.segments[index]
                typed = any(segment.provenance.get(f) == "user" for f in ("title", "artist"))
                tick = QTableWidgetItem()
                tick.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                best = rank == 0 and cand.score >= CONFIDENT and not typed
                tick.setCheckState(Qt.CheckState.Checked if best else Qt.CheckState.Unchecked)
                self.grid.setItem(row, 0, tick)
                cells = (
                    str(index + 1) + ("  (you typed a name)" if typed else ""),
                    f"{cand.score:.0%}",
                    cand.title,
                    cand.artist,
                    ", ".join(cand.album_titles[:2]),
                )
                for col, text in enumerate(cells, start=1):
                    self.grid.setItem(row, col, QTableWidgetItem(text))
        self.grid.blockSignals(False)
        matched = len({i for i, _ in self._rows})
        self.status.setText(
            f"{matched} of {len(found)} tracks have suggestions. "
            + " ".join(notes[:4])
            + (" …" if len(notes) > 4 else "")
        )
        self.apply_button.setEnabled(bool(self._rows))
        self.release_button.setEnabled(bool(self._rows))

    def apply(self) -> None:
        count = 0
        chosen: set[int] = set()
        for row, (index, cand) in enumerate(self._rows):
            item = self.grid.item(row, 0)
            if not item or item.checkState() != Qt.CheckState.Checked or index in chosen:
                continue
            chosen.add(index)  # one name per track: the first ticked row wins
            self.session.set_track_field(index, "title", cand.title, "acoustid")
            if cand.artist and cand.artist != self.session.album_artist:
                self.session.set_track_field(index, "artist", cand.artist, "acoustid")
            self.session.segments[index].recording_mbid = cand.recording_mbid
            count += 1
        try:
            self.session.save()
        except OSError as exc:
            self.status.setText(f"Could not save: {exc}")
            return
        self.status.setText(f"Applied names to {count} track(s). Nothing is written to files yet.")
        self.applied.emit()

    def use_for_release(self) -> None:
        albums = Counter(a for _, c in self._rows if c.score >= 0.5 for a in c.album_titles[:1])
        artists = Counter(c.artist for _, c in self._rows if c.score >= 0.5 and c.artist)
        album = albums.most_common(1)[0][0] if albums else ""
        artist = artists.most_common(1)[0][0] if artists else ""
        self.search_release.emit(album, artist)
        self.close()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)
