"""Update the tags of files exported earlier, after correcting the metadata.

Shows exactly what would change in each file and writes nothing until you press Update. The
audio is checked to be identical after each file; file names are not changed.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from ripper.core.coordinator import Coordinator
from ripper.storage.retag import FileChange
from ripper.storage.session import Session
from ripper.ui.widgets import button, label, table


class RetagDialog(QDialog):
    finished_report = Signal(object)  # from the worker thread

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.core = coordinator
        self.session = session
        self.items: list[FileChange] = []
        self.setWindowTitle("Update tags in exported files")
        self.resize(900, 460)
        self.intro = label(
            "Files exported from this recording whose tags differ from the details above. "
            "Only tags change; the audio is verified identical after each file. Tags other "
            "programs added are kept. File names are not changed.",
            "muted",
        )
        self.intro.setWordWrap(True)
        self.grid = table(["Update", "File", "Changes"], 2, "Files to re-tag")
        self.status = label("")
        self.status.setWordWrap(True)
        self.update_button = button("Update ticked files", self.update_files, "primary")
        self.close_button = button("Close", self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.update_button)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(self.grid, 1)
        layout.addWidget(self.status)
        layout.addLayout(row)
        self.finished_report.connect(self._finished)
        self.reload()

    def reload(self) -> None:
        self.items = self.core.retag_plan(self.session)
        self.grid.setRowCount(len(self.items))
        for r, item in enumerate(self.items):
            check = QTableWidgetItem()
            if item.actionable:
                flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                check.setFlags(flags)
                tick = Qt.CheckState.Unchecked if item.outside_edit else Qt.CheckState.Checked
                check.setCheckState(tick)
            else:
                check.setFlags(Qt.ItemFlag.NoItemFlags)
            self.grid.setItem(r, 0, check)
            self.grid.setItem(r, 1, QTableWidgetItem(item.path.name))
            detail = item.summary() if item.actionable else (item.note or "already up to date")
            if item.actionable and item.note:
                detail = f"{item.note}. {detail}"
            self.grid.setItem(r, 2, QTableWidgetItem(detail))
        todo = sum(1 for i in self.items if i.actionable)
        self.status.setText(
            f"{todo} of {len(self.items)} file(s) have tags to update."
            if self.items
            else "No exported files were found for this recording."
        )
        self.update_button.setEnabled(todo > 0)

    def ticked(self) -> list[FileChange]:
        chosen = []
        for r, item in enumerate(self.items):
            cell = self.grid.item(r, 0)
            if item.actionable and cell and cell.checkState() == Qt.CheckState.Checked:
                chosen.append(item)
        return chosen

    def update_files(self) -> None:
        chosen = self.ticked()
        if not chosen:
            self.status.setText("Tick at least one file.")
            return
        self.update_button.setEnabled(False)
        self.status.setText(f"Updating {len(chosen)} file(s)…")
        try:
            self.core.retag_session(self.session, chosen, self.finished_report.emit)
        except (RuntimeError, OSError) as exc:
            self.status.setText(str(exc))
            self.update_button.setEnabled(True)

    def _finished(self, report: dict) -> None:
        failed = [r for r in report["files"] if not r["ok"]]
        text = f"Updated {len(report['files']) - len(failed)} file(s); audio verified unchanged."
        if failed:
            text += " Not updated: " + "; ".join(
                f"{r['file'].rsplit('/', 1)[-1]} ({r.get('error', '?')})" for r in failed
            )
        self.reload()
        self.status.setText(text)
