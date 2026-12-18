"""Restore a recording: click repair, rumble and hum, hiss. Every stage writes a new file; the
original capture is never changed, and each stage reads the one before it."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ripper.analysis import clicks, hiss
from ripper.core.coordinator import Coordinator
from ripper.storage import cleanup, restore, stages
from ripper.storage.session import Session
from ripper.ui.widgets import button, label


def _wrapped(text: str, name: str = "muted"):
    widget = label(text, name)
    widget.setWordWrap(True)
    return widget


class RestoreDialog(QDialog):
    finished_report = Signal(object)  # from the worker thread

    def __init__(self, coordinator: Coordinator, session: Session, parent=None) -> None:
        super().__init__(parent)
        self.core = coordinator
        self.session = session
        self.setWindowTitle("Restore")
        self.resize(700, 600)
        layout = QVBoxLayout(self)
        layout.addWidget(
            _wrapped(
                "Each step writes a new file next to your original capture, plus a difference "
                "file so you can listen to exactly what it changed. Steps run in this order, "
                "and running a step again removes the steps after it. Always listen before "
                "exporting."
            )
        )
        self.tabs = QTabWidget()
        self.tabs.addTab(self._clicks_tab(), "1. Clicks")
        self.tabs.addTab(self._filters_tab(), "2. Rumble and hum")
        self.tabs.addTab(self._hiss_tab(), "3. Hiss")
        layout.addWidget(self.tabs)
        self.chain = _wrapped("")
        layout.addWidget(self.chain)
        self.use = QCheckBox("Export the restored version")
        self.use.toggled.connect(self._use_changed)
        layout.addWidget(self.use)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Restoration result")
        layout.addWidget(self.details, 1)
        self.status = _wrapped("", "")
        layout.addWidget(self.status)
        self.revert_button = button(
            "Back to the original",
            self.revert,
            tip="Forget every restored copy and delete them. The original capture is untouched.",
        )
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.revert_button)
        row.addWidget(button("Close", self.accept))
        layout.addLayout(row)
        self.finished_report.connect(self._finished)
        self._refresh()

    # -- tabs ---------------------------------------------------------------

    def _clicks_tab(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.addWidget(
            _wrapped(
                "Finds clicks with a statistical model of the music and repairs only the ones "
                "it is confident about; anything uncertain is left as it is."
            )
        )
        self.profile = QComboBox()
        self.profile.setAccessibleName("Repair profile")
        for p in clicks.PROFILES.values():
            self.profile.addItem(p.label, p.id)
        self.profile.currentIndexChanged.connect(self._describe)
        self.profile_summary = _wrapped("")
        self.run_clicks = button("Repair clicks", self.start_clicks, "primary")
        box.addWidget(self.profile)
        box.addWidget(self.profile_summary)
        box.addWidget(self.run_clicks)
        box.addStretch(1)
        self._describe()
        return page

    def _filters_tab(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.addWidget(
            _wrapped(
                "A linear-phase filter: it changes levels only and does not smear timing. "
                "Rumble is cut below the chosen frequency. Hum is only filtered if a steady "
                "50 or 60 Hz line (and its multiples) clearly stands out in most of the "
                "recording; notes that come and go are left alone."
            )
        )
        self.rumble = QComboBox()
        self.rumble.setAccessibleName("Rumble filter")
        for hz in cleanup.RUMBLE_CUTOFFS:
            self.rumble.addItem("No rumble filter" if not hz else f"Cut below {hz} Hz", hz)
        self.rumble.setCurrentIndex(cleanup.RUMBLE_CUTOFFS.index(cleanup.DEFAULT_RUMBLE))
        self.hum = QCheckBox("Remove steady mains hum if found")
        self.hum.setChecked(True)
        self.run_filters = button("Apply filters", self.start_filters, "primary")
        box.addWidget(self.rumble)
        box.addWidget(self.hum)
        box.addWidget(self.run_filters)
        box.addStretch(1)
        return page

    def _hiss_tab(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.addWidget(
            _wrapped(
                "Generic hiss reduction: it measures the quietest level at each frequency and "
                "turns down what is close to it, by at most the limit you pick. It is not "
                "Dolby or any other noise-reduction decoder. Stronger settings can dull quiet "
                "high-frequency detail such as cymbal tails; start light."
            )
        )
        self.strength = QComboBox()
        self.strength.setAccessibleName("Hiss reduction strength")
        for s in hiss.STRENGTHS.values():
            self.strength.addItem(s.label, s.id)
        self.run_hiss = button("Reduce hiss", self.start_hiss, "primary")
        box.addWidget(self.strength)
        box.addWidget(self.run_hiss)
        box.addStretch(1)
        return page

    # -- state --------------------------------------------------------------

    def _describe(self) -> None:
        self.profile_summary.setText(clicks.PROFILES[self.profile.currentData()].summary)

    def _refresh(self) -> None:
        info = self.session.restoration
        self.revert_button.setEnabled(bool(info))
        self.use.setEnabled(bool(info))
        self.use.blockSignals(True)
        self.use.setChecked(bool(info.get("use_for_export")))
        self.use.blockSignals(False)
        done = stages.chain(self.session)
        self.chain.setText(
            "Current result: " + "  >  ".join(f"{s['label']}: {s['summary']}" for s in done)
            if done
            else "Nothing restored yet: exports use the original capture."
        )

    def _buttons(self, enabled: bool) -> None:
        for b in (self.run_clicks, self.run_filters, self.run_hiss):
            b.setEnabled(enabled)

    def _use_changed(self, on: bool) -> None:
        info = self.session.restoration
        if info:
            self.session.set_restoration({**info, "use_for_export": on})

    def revert(self) -> None:
        restore.discard(self.session)
        self.details.clear()
        self._refresh()
        self.status.setText("Back to the original. Exports will use the original capture.")

    # -- running ------------------------------------------------------------

    def _start(self, call, message: str) -> None:
        self._buttons(False)
        self.status.setText(message)
        try:
            call()
        except (RuntimeError, OSError) as exc:
            self.status.setText(str(exc))
            self._buttons(True)

    def start_clicks(self) -> None:
        self._start(
            lambda: self.core.restore_session(
                self.session, self.profile.currentData(), self.finished_report.emit
            ),
            "Repairing clicks… this can take a few minutes for a whole side.",
        )

    def start_filters(self) -> None:
        self._start(
            lambda: self.core.filter_session(
                self.session,
                self.rumble.currentData(),
                self.hum.isChecked(),
                self.finished_report.emit,
            ),
            "Filtering…",
        )

    def start_hiss(self) -> None:
        self._start(
            lambda: self.core.denoise_session(
                self.session, self.strength.currentData(), self.finished_report.emit
            ),
            "Reducing hiss…",
        )

    def _finished(self, report: dict) -> None:
        self._buttons(True)
        lines = self._summary(report)
        removed = report.get("removed_later_stages") or []
        if removed:
            lines.append("Removed because their input changed: " + ", ".join(removed))
        if report.get("clipped_samples"):
            lines.append(f"Warning: {report['clipped_samples']} samples clipped.")
        self.details.setPlainText("\n".join(lines))
        self._refresh()
        if report.get("file"):
            self.status.setText("Done. Listen to the difference file to check what was changed.")

    @staticmethod
    def _summary(report: dict) -> list[str]:
        stage = report.get("stage")
        if stage == "filters":
            lines = []
            if report.get("mains_hz"):
                found = [x for x in report["hum_lines"] if x["cut_db"] > 0]
                lines.append(
                    f"Mains hum: {report['mains_hz']:g} Hz, "
                    + (
                        "cut at "
                        + ", ".join(f"{x['hz']:g} Hz (-{x['cut_db']:.0f} dB)" for x in found)
                        if found
                        else "no steady line stood out, so nothing was cut"
                    )
                )
            if report.get("rumble_hz"):
                lines.append(
                    f"Rumble: cut below {report['rumble_hz']} Hz; level there was "
                    f"{report['below_cutoff_db']} dBFS against {report['overall_db']} dBFS overall"
                )
            if not report.get("file"):
                lines.append("Nothing was changed and no file was written.")
            else:
                lines.append(
                    f"Level change: quietest tenth {report['level_change_quietest_tenth_db']} dB, "
                    f"loudest tenth {report['level_change_loudest_tenth_db']} dB"
                )
            return lines
        if stage == "hiss":
            floor = ", ".join(
                f"{k}: {v} dBFS" for k, v in report["noise_floor_dbfs_per_band"].items()
            )
            return [
                f"Hiss reduction, up to {report['limit_db']:g} dB. Estimated noise floor: {floor}",
                f"Level change: quietest tenth {report['level_change_quietest_tenth_db']} dB, "
                f"loudest tenth {report['level_change_loudest_tenth_db']} dB "
                "(the loud passages should stay near 0)",
            ]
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
        return lines
