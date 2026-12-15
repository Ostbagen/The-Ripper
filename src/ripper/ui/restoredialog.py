"""Repair clicks in a recording. Writes a new file; the original capture is never changed."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
)

from ripper.analysis import clicks
from ripper.core.coordinator import Coordinator
from ripper.storage import restore
from ripper.storage.session import Session
from ripper.ui.widgets import button, label


class RestoreDialog(QDialog):
    finished_report = Signal(object)  # from the worker thread

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.core = coordinator
        self.session = session
        self.setWindowTitle("Repair clicks")
        self.resize(640, 460)
        intro = label(
            "Finds clicks with a statistical model of the music and repairs only the ones it is "
            "confident about; anything uncertain is left as it is. The result is a new file "
            "next to your original capture, plus a difference file so you can listen to exactly "
            "what was removed. Always listen to both before exporting. Not tuned on real "
            "records yet.",
            "muted",
        )
        intro.setWordWrap(True)
        self.profile = QComboBox()
        self.profile.setAccessibleName("Repair profile")
        for p in clicks.PROFILES.values():
            self.profile.addItem(p.label, p.id)
        self.profile.currentIndexChanged.connect(self._describe)
        self.summary = label("", "muted")
        self.summary.setWordWrap(True)
        self.use = QCheckBox("Export the repaired version")
        self.use.toggled.connect(self._use_changed)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Repair result")
        self.status = label("")
        self.status.setWordWrap(True)
        self.run_button = button("Repair clicks", self.start, "primary")
        self.revert_button = button(
            "Back to the original",
            self.revert,
            tip="Forget the repaired copy and delete it. The original capture is untouched.",
        )
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.revert_button)
        row.addWidget(self.run_button)
        row.addWidget(button("Close", self.accept))
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        top = QHBoxLayout()
        top.addWidget(label("Profile"))
        top.addWidget(self.profile, 1)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        layout.addWidget(self.use)
        layout.addWidget(self.details, 1)
        layout.addWidget(self.status)
        layout.addLayout(row)
        self.finished_report.connect(self._finished)
        self._describe()
        self._refresh()

    def _describe(self) -> None:
        self.summary.setText(clicks.PROFILES[self.profile.currentData()].summary)

    def _refresh(self) -> None:
        info = self.session.restoration
        self.revert_button.setEnabled(bool(info))
        self.use.setEnabled(bool(info))
        self.use.blockSignals(True)
        self.use.setChecked(bool(info.get("use_for_export")))
        self.use.blockSignals(False)
        if info:
            self.status.setText(
                f"Current repair: {info['profile']}, {info['repairs']} click(s) fixed. "
                f"Files: {info['file']} and {info['difference']} in the recording's folder."
            )

    def revert(self) -> None:
        restore.discard(self.session)
        self.details.clear()
        self._refresh()
        self.status.setText("Back to the original. Exports will use the original capture.")

    def _use_changed(self, on: bool) -> None:
        info = self.session.restoration
        if info:
            self.session.set_restoration({**info, "use_for_export": on})

    def start(self) -> None:
        self.run_button.setEnabled(False)
        self.status.setText("Repairing… this can take a few minutes for a whole side.")
        try:
            self.core.restore_session(
                self.session, self.profile.currentData(), self.finished_report.emit
            )
        except (RuntimeError, OSError) as exc:
            self.status.setText(str(exc))
            self.run_button.setEnabled(True)

    def _finished(self, report: dict) -> None:
        self.run_button.setEnabled(True)
        counts = report["counts"]
        fixed = counts.get("repaired", 0) + counts.get("repaired-tight", 0)
        lines = [
            f"Candidates found: {report['candidates']}",
            f"Repaired: {fixed}",
            f"Left alone, not confident enough: {counts.get('preserved', 0)}",
            f"Left alone, too wide for this profile: {counts.get('too-long', 0)}",
        ]
        if fixed:
            lines.append(f"Samples rewritten: {report['repaired_samples']}")
            lines.append(report["verified"].capitalize() + ".")
        else:
            lines.append("Nothing was changed and no file was written.")
        self.details.setPlainText("\n".join(lines))
        self._refresh()
        if fixed:
            self.status.setText("Done. Listen to the difference file to check what was removed.")
