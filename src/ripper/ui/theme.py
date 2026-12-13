"""Dark theme with one accent colour — Feishin / Spotify hybrid."""

BACKGROUND = "#121417"
SURFACE = "#1b1e23"
RAISED = "#252a31"
BORDER = "#343b45"
TEXT = "#e8eaed"
MUTED = "#9aa3ae"
ACCENT = "#f2a33a"
DANGER = "#e5534b"
OK = "#57ab5a"

STYLE = f"""
/* ── Base ─────────────────────────────────────────────── */
QWidget {{
    background: {BACKGROUND};
    color: {TEXT};
    font-size: 13px;
    font-family: "Segoe UI", "SF Pro Text", "Helvetica Neue", sans-serif;
}}

/* ── Sidebar ──────────────────────────────────────────── */
QFrame#sidebar {{
    background: {SURFACE};
    border-right: 1px solid {BORDER};
}}
QLabel#sidebar-title {{
    color: {TEXT};
    padding: 14px 12px 8px 16px;
    background: transparent;
}}
QPushButton#sidebar-collapse {{
    background: transparent;
    border: none;
    color: {MUTED};
    font-size: 16px;
    border-radius: 4px;
}}
QPushButton#sidebar-collapse:hover {{
    background: {RAISED};
    color: {TEXT};
}}
QTreeWidget#sidebar-tree {{
    background: {SURFACE};
    border: none;
    outline: none;
    padding: 4px 0;
}}
QTreeWidget#sidebar-tree::item {{
    height: 34px;
    padding: 0 12px;
    border-radius: 6px;
    margin: 1px 8px;
}}
QTreeWidget#sidebar-tree::item:hover {{
    background: {RAISED};
}}
QTreeWidget#sidebar-tree::item:selected {{
    background: {RAISED};
    color: {ACCENT};
    border-left: 3px solid {ACCENT};
}}
QTreeWidget#sidebar-tree::branch {{
    background: transparent;
}}
QFrame#sidebar-now {{
    background: {RAISED};
    border-top: 1px solid {BORDER};
}}
QLabel#sidebar-art {{
    background: {BACKGROUND};
    border-radius: 4px;
    color: {MUTED};
    font-size: 20px;
}}
QLabel#sidebar-np-title {{
    font-weight: 600;
    font-size: 12px;
    background: transparent;
}}
QLabel#sidebar-np-artist {{
    color: {MUTED};
    font-size: 11px;
    background: transparent;
}}

/* ── Player bar ───────────────────────────────────────── */
QFrame#playerbar {{
    background: {SURFACE};
    border-top: 1px solid {BORDER};
    min-height: 76px;
}}
QFrame#playerbar QLabel,
QFrame#playerbar QCheckBox {{
    background: transparent;
}}
QLabel#player-title {{
    font-weight: 600;
    font-size: 13px;
}}
QLabel#player-artist {{
    color: {MUTED};
    font-size: 12px;
}}
QLabel#player-art {{
    background: {RAISED};
    border-radius: 4px;
    color: {MUTED};
    font-size: 22px;
}}
QPushButton#transport {{
    background: transparent;
    border: none;
    color: {TEXT};
    font-size: 16px;
    min-width: 36px;
    min-height: 36px;
    border-radius: 18px;
}}
QPushButton#transport:hover {{
    background: {RAISED};
    color: {ACCENT};
}}
QPushButton#transport-play {{
    background: {TEXT};
    color: {BACKGROUND};
    border: none;
    font-size: 16px;
    font-weight: 700;
    min-width: 40px;
    min-height: 40px;
    border-radius: 20px;
}}
QPushButton#transport-play:hover {{
    background: {ACCENT};
    color: #1a1205;
}}

/* ── Lyrics screen ────────────────────────────────────── */
QWidget#lyrics-screen {{
    background: {BACKGROUND};
}}
QFrame#lyrics-left {{
    background: {SURFACE};
    border-right: 1px solid {BORDER};
}}
QLabel#lyrics-art {{
    background: {RAISED};
    border-radius: 8px;
    color: {MUTED};
    font-size: 64px;
}}
QLabel#lyrics-title {{
    font-size: 18px;
    font-weight: 700;
    background: transparent;
}}
QLabel#lyrics-artist {{
    font-size: 14px;
    color: {MUTED};
    background: transparent;
}}
QListWidget#lyrics-lines {{
    background: transparent;
    border: none;
    outline: none;
    font-size: 18px;
    padding: 24px 48px;
}}
QListWidget#lyrics-lines::item {{
    padding: 10px 16px;
    color: {MUTED};
    border-radius: 6px;
}}
QListWidget#lyrics-lines::item:selected {{
    background: transparent;
    color: {TEXT};
    font-weight: 700;
    font-size: 20px;
}}
QWidget#lyrics-right {{
    background: {BACKGROUND};
}}

/* ── Headings & labels ────────────────────────────────── */
QLabel#heading {{
    font-size: 22px;
    font-weight: 700;
}}
QLabel#subheading {{
    font-size: 14px;
    color: {MUTED};
}}
QLabel#timer {{
    font-size: 44px;
    font-weight: 300;
}}
QLabel#muted {{
    color: {MUTED};
}}
QLabel#warning {{
    color: {ACCENT};
    font-weight: 600;
}}

/* ── Buttons ──────────────────────────────────────────── */
QPushButton {{
    background: {RAISED};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 7px 16px;
}}
QPushButton:hover {{
    border-color: {ACCENT};
}}
QPushButton:focus {{
    border: 2px solid {ACCENT};
}}
QPushButton:disabled {{
    color: #5f6772;
    border-color: {RAISED};
}}
QPushButton#record {{
    background: {DANGER};
    color: white;
    font-weight: 600;
}}
QPushButton#record:disabled {{
    background: #4a2b2b;
    color: #8d7272;
}}
QPushButton#primary {{
    background: {ACCENT};
    color: #1a1205;
    font-weight: 600;
    border: none;
}}
QPushButton#primary:hover {{
    background: #ffb84d;
}}
QPushButton#primary:disabled {{
    background: #5a4526;
    color: #9d8a68;
}}

/* ── Inputs ───────────────────────────────────────────── */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 10px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus {{
    border-color: {ACCENT};
}}

/* ── Tables & lists ───────────────────────────────────── */
QTableWidget, QListWidget {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 8px;
    gridline-color: {RAISED};
    selection-background-color: #3d3220;
    outline: none;
}}
QHeaderView::section {{
    background: {RAISED};
    border: none;
    padding: 8px 10px;
    color: {MUTED};
    font-weight: 600;
    font-size: 11px;
    text-transform: uppercase;
}}
QTableWidget::item {{
    padding: 6px 8px;
}}
QTableWidget::item:hover {{
    background: {RAISED};
}}

/* ── Checkboxes & sliders ─────────────────────────────── */
QCheckBox::indicator, QTableWidget::indicator {{
    width: 15px;
    height: 15px;
    border: 1px solid {MUTED};
    border-radius: 3px;
    background: {SURFACE};
}}
QCheckBox::indicator:checked, QTableWidget::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 12px;
    margin: -5px 0;
    border-radius: 6px;
    background: {TEXT};
}}
QSlider::handle:horizontal:hover {{
    background: {ACCENT};
}}

/* ── Album cards ──────────────────────────────────────── */
QFrame#album-card {{
    background: {SURFACE};
    border-radius: 8px;
    border: 1px solid transparent;
}}
QFrame#album-card:hover {{
    background: {RAISED};
    border-color: {BORDER};
}}
QLabel#album-card-title {{
    font-weight: 600;
    font-size: 13px;
}}
QLabel#album-card-artist {{
    color: {MUTED};
    font-size: 12px;
}}
"""
