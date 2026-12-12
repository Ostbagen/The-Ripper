"""Application entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from ripper.core.coordinator import Coordinator
from ripper.core.settings import Settings, config_dir
from ripper.engine.client import EngineClient
from ripper.filelock import FileLock
from ripper.library.db import Database
from ripper.ui.main_window import MainWindow
from ripper.ui.theme import STYLE


def build(settings: Settings) -> tuple[MainWindow, list[EngineClient]]:
    clients: list[EngineClient] = []
    window: MainWindow

    def new_engine() -> EngineClient:
        clients.append(EngineClient(lambda event: window.engine_event.emit(event)))
        return clients[-1]

    db = Database(config_dir() / "library.sqlite")
    window = MainWindow(Coordinator(settings, db, new_engine()), new_engine)
    return window, clients


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("The Ripper")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    config_dir().mkdir(parents=True, exist_ok=True)
    instance = FileLock(config_dir() / "app.lock")
    if not instance.acquire():
        QMessageBox.information(None, "The Ripper", "The Ripper is already running.")
        return 1
    window, clients = build(Settings.load())
    window.show()
    window.start()
    try:
        return app.exec()
    finally:
        for client in clients:
            client.close()
        instance.release()


if __name__ == "__main__":
    raise SystemExit(main())
