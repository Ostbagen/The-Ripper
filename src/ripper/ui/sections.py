"""Collapsible, resizable sections for dialogs that hold several steps."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSplitter, QToolButton, QVBoxLayout, QWidget

QWIDGETSIZE_MAX = 16777215


class Section(QWidget):
    """A titled block whose body can be folded away to leave just the title bar."""

    toggled = Signal(bool)

    def __init__(self, title: str, body: QWidget, expanded: bool = True) -> None:
        super().__init__()
        self.body = body
        self.header = QToolButton()
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setAutoRaise(True)
        self.header.setSizePolicy(
            self.header.sizePolicy().horizontalPolicy(), self.header.sizePolicy().verticalPolicy()
        )
        self.header.setStyleSheet(
            "QToolButton { font-weight: 600; text-align: left; padding: 4px; border: none; }"
            "QToolButton:checked { background: transparent; }"
        )
        self.header.setAccessibleName(f"{title} section, press to fold or unfold")
        self.header.toggled.connect(self.set_expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.header)
        layout.addWidget(body, 1)
        self.header.setChecked(expanded)
        self.set_expanded(expanded)

    def set_title(self, title: str) -> None:
        self.header.setText(title)

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        if self.header.isChecked() != expanded:
            self.header.setChecked(expanded)  # re-enters through the toggled signal
            return
        self.header.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.body.setVisible(expanded)
        if expanded:
            self.setMaximumHeight(QWIDGETSIZE_MAX)
        else:
            self.setMaximumHeight(self.header.sizeHint().height() + 6)
        self.toggled.emit(expanded)


def section_splitter(sections: list[Section]) -> QSplitter:
    """Stack sections vertically with draggable dividers between them."""
    splitter = QSplitter(Qt.Orientation.Vertical)
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(7)
    for section in sections:
        splitter.addWidget(section)
    for i in range(len(sections)):
        splitter.setStretchFactor(i, 1)
    return splitter
