"""Feishin-inspired expandable sidebar navigation."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

# (id, label, is_library_child)
NAV_ITEMS = [
    ("home", "Home", True),
    ("favorites", "Favorites", True),
    ("albums", "Albums", True),
    ("tracks", "Tracks", True),
    ("album_artists", "Album Artists", True),
    ("artists", "Artists", True),
    ("genres", "Genres", True),
    ("recording", "Recording studio", False),
    ("review", "Track review", False),
    ("activity", "Activity", False),
    ("settings", "Settings", False),
]


class Sidebar(QFrame):
    """Left navigation: expandable Library section + app pages."""

    navigated = Signal(str)  # page id

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("sidebar")
        self.setFixedWidth(220)
        self._collapsed = False
        self._current = "recording"

        # Header
        header = QHBoxLayout()
        self.title = QLabel("The Ripper")
        self.title.setObjectName("sidebar-title")
        font = QFont()
        font.setWeight(QFont.Weight.DemiBold)
        font.setPointSize(13)
        self.title.setFont(font)
        self.collapse_btn = QPushButton("«")
        self.collapse_btn.setObjectName("sidebar-collapse")
        self.collapse_btn.setFixedSize(28, 28)
        self.collapse_btn.setToolTip("Collapse sidebar")
        self.collapse_btn.clicked.connect(self.toggle_collapse)
        header.addWidget(self.title, 1)
        header.addWidget(self.collapse_btn)

        # Tree
        self.tree = QTreeWidget()
        self.tree.setObjectName("sidebar-tree")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(16)
        self.tree.setRootIsDecorated(True)
        self.tree.setAnimated(True)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.itemClicked.connect(self._on_click)

        self._library = QTreeWidgetItem(["Library"])
        self._library.setData(0, Qt.ItemDataRole.UserRole, "library")
        self._library.setExpanded(True)
        font = self._library.font(0)
        font.setWeight(QFont.Weight.DemiBold)
        self._library.setFont(0, font)
        self.tree.addTopLevelItem(self._library)

        self._items: dict[str, QTreeWidgetItem] = {}
        for page_id, label, under_library in NAV_ITEMS:
            item = QTreeWidgetItem([label])
            item.setData(0, Qt.ItemDataRole.UserRole, page_id)
            self._items[page_id] = item
            if under_library:
                self._library.addChild(item)
            else:
                self.tree.addTopLevelItem(item)

        # Now-playing mini (placeholder art area at bottom)
        self.now_playing = QFrame()
        self.now_playing.setObjectName("sidebar-now")
        self.now_playing.setFixedHeight(64)
        now_layout = QHBoxLayout(self.now_playing)
        now_layout.setContentsMargins(10, 8, 10, 8)
        self.art = QLabel("♪")
        self.art.setObjectName("sidebar-art")
        self.art.setFixedSize(48, 48)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.np_title = QLabel("Nothing playing")
        self.np_title.setObjectName("sidebar-np-title")
        self.np_artist = QLabel("")
        self.np_artist.setObjectName("sidebar-np-artist")
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(self.np_title)
        text_col.addWidget(self.np_artist)
        text_col.addStretch(1)
        now_layout.addWidget(self.art)
        now_layout.addLayout(text_col, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.now_playing)

        self.select("recording")

    def select(self, page_id: str) -> None:
        self._current = page_id
        for pid, item in self._items.items():
            item.setSelected(pid == page_id)
        if page_id in {
            "home",
            "favorites",
            "albums",
            "tracks",
            "album_artists",
            "artists",
            "genres",
        }:
            self._library.setExpanded(True)

    def set_now_playing(self, title: str, artist: str) -> None:
        self.np_title.setText(title or "Nothing playing")
        self.np_artist.setText(artist or "")

    def toggle_collapse(self) -> None:
        self._collapsed = not self._collapsed
        if self._collapsed:
            self.setFixedWidth(56)
            self.title.hide()
            self.now_playing.hide()
            self.collapse_btn.setText("»")
            self.collapse_btn.setToolTip("Expand sidebar")
            # Show only icons / short labels would need custom delegate; for now keep text truncated
            self.tree.setIndentation(4)
        else:
            self.setFixedWidth(220)
            self.title.show()
            self.now_playing.show()
            self.collapse_btn.setText("«")
            self.collapse_btn.setToolTip("Collapse sidebar")
            self.tree.setIndentation(16)

    def _on_click(self, item: QTreeWidgetItem, _column: int) -> None:
        page_id = item.data(0, Qt.ItemDataRole.UserRole)
        if page_id == "library":
            item.setExpanded(not item.isExpanded())
            return
        if page_id and page_id != self._current:
            self.select(page_id)
            self.navigated.emit(page_id)
