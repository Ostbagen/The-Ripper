"""Dark theme with one accent colour."""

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
QWidget {{ background: {BACKGROUND}; color: {TEXT}; font-size: 13px; }}
QListWidget#nav {{ background: {SURFACE}; border: none; padding: 8px 0; font-size: 14px; }}
QListWidget#nav::item {{ padding: 10px 16px; }}
QListWidget#nav::item:selected {{ background: {RAISED}; color: {ACCENT};
    border-left: 3px solid {ACCENT}; }}
QFrame#playerbar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
QFrame#playerbar QLabel, QFrame#playerbar QCheckBox {{ background: transparent; }}
QLabel#heading {{ font-size: 20px; font-weight: 600; }}
QLabel#timer {{ font-size: 44px; font-weight: 300; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#warning {{ color: {ACCENT}; font-weight: 600; }}
QPushButton {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 5px;
    padding: 6px 14px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:focus {{ border: 2px solid {ACCENT}; }}
QPushButton:disabled {{ color: #5f6772; border-color: {RAISED}; }}
QPushButton#record {{ background: {DANGER}; color: white; font-weight: 600; }}
QPushButton#record:disabled {{ background: #4a2b2b; color: #8d7272; }}
QPushButton#primary {{ background: {ACCENT}; color: #1a1205; font-weight: 600; }}
QPushButton#primary:disabled {{ background: #5a4526; color: #9d8a68; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{ background: {SURFACE};
    border: 1px solid {BORDER}; border-radius: 4px; padding: 5px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
QTableWidget, QListWidget {{ background: {SURFACE}; border: 1px solid {BORDER};
    gridline-color: {RAISED}; selection-background-color: #4a3a1f; }}
QHeaderView::section {{ background: {RAISED}; border: none; padding: 6px; color: {MUTED}; }}
QCheckBox::indicator, QTableWidget::indicator {{ width: 14px; height: 14px;
    border: 1px solid {MUTED}; border-radius: 3px; background: {SURFACE}; }}
QCheckBox::indicator:checked, QTableWidget::indicator:checked {{ background: {ACCENT};
    border-color: {ACCENT}; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 12px; margin: -5px 0; border-radius: 6px;
    background: {TEXT}; }}
"""
