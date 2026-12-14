"""Rename exported files so their names match the corrected details.

Shows every old and new name first. Nothing is overwritten, everything is done or put back,
and the last rename can be undone from here.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from ripper.core.coordinator import Coordinator
from ripper.storage.rename import Move
from ripper.storage.session import Session
from ripper.ui.widgets import button, label, table


class RenameDialog(QDialog):
    finished_report = Signal(object)  # from the worker thread

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.core = coordinator
        self.session = session
        self.moves: list[Move] = []
        self.setWindowTitle("Rename exported files")
        self.resize(980, 460)
        intro = label(
            "New names come from your naming template and the details above. Nothing is "
            "overwritten (a taken name gets (2)), lyrics files go with their track, a cover "
            "is copied into a new album folder, and empty folders are removed. All the files "
            "are renamed or none are.",
            "muted",
        )
        intro.setWordWrap(True)
        self.grid = table(["Rename", "Now", "New name"], 2, "Files to rename")
        self.status = label("")
        self.status.setWordWrap(True)
        self.rename_button = button("Rename ticked files", self.rename_files, "primary")
        self.undo_button = button("Undo last rename", self.undo_last)
        row = QHBoxLayout()
        row.addWidget(self.undo_button)
        row.addStretch(1)
        row.addWidget(self.rename_button)
        row.addWidget(button("Close", self.accept))
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.grid, 1)
        layout.addWidget(self.status)
        layout.addLayout(row)
        self.finished_report.connect(self._finished)
        self.reload()

    def _reports(self):
        return sorted(
            p
            for p in self.session.folder.glob("rename-*.json")
            if '"undone": true' not in p.read_text(encoding="utf-8")
            and '"ok": true' in p.read_text(encoding="utf-8")
        )

    def reload(self) -> None:
        self.moves = self.core.rename_plan(self.session)
        root = str(self.core.settings.exports_dir)
        self.grid.setRowCount(len(self.moves))

        def shown(path) -> str:
            text = str(path)
            return text[len(root) :].lstrip("/\\") if text.startswith(root) else text

        for r, move in enumerate(self.moves):
            check = QTableWidgetItem()
            if move.actionable:
                check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                check.setCheckState(Qt.CheckState.Checked)
            else:
                check.setFlags(Qt.ItemFlag.NoItemFlags)
            self.grid.setItem(r, 0, check)
            self.grid.setItem(r, 1, QTableWidgetItem(shown(move.old)))
            new = move.note or (shown(move.new) if move.actionable else "already named correctly")
            self.grid.setItem(r, 2, QTableWidgetItem(new))
        todo = sum(1 for m in self.moves if m.actionable)
        self.status.setText(
            f"{todo} of {len(self.moves)} file(s) would get a new name."
            if self.moves
            else "No exported files were found for this recording."
        )
        self.rename_button.setEnabled(todo > 0)
        self.undo_button.setEnabled(bool(self._reports()))

    def ticked(self) -> list[Move]:
        chosen = []
        for r, move in enumerate(self.moves):
            cell = self.grid.item(r, 0)
            if move.actionable and cell and cell.checkState() == Qt.CheckState.Checked:
                chosen.append(move)
        return chosen

    def rename_files(self) -> None:
        chosen = self.ticked()
        if not chosen:
            self.status.setText("Tick at least one file.")
            return
        self.rename_button.setEnabled(False)
        self.status.setText(f"Renaming {len(chosen)} file(s)…")
        try:
            self.core.rename_session(self.session, chosen, self.finished_report.emit)
        except (RuntimeError, OSError) as exc:
            self.status.setText(str(exc))
            self.rename_button.setEnabled(True)

    def undo_last(self) -> None:
        reports = self._reports()
        if not reports:
            return
        result = self.core.undo_rename(self.session, reports[-1])
        self.reload()
        self.status.setText(
            result["error"] or f"Put {sum(1 for m in result['moves'] if m['ok'])} file(s) back."
        )

    def _finished(self, report: dict) -> None:
        self.reload()
        done = sum(1 for m in report["moves"] if m["ok"])
        self.status.setText(report["error"] or f"Renamed {done} file(s).")
