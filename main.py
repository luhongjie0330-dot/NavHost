"""NavHost 协议解析上位机启动入口。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from navhost.main_window import APP_TITLE, MainWindow
from navhost.theme import apply_theme


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("NavHost")
    app.setApplicationDisplayName(APP_TITLE)
    app.setOrganizationName("NavHost")
    apply_theme(app)
    window = MainWindow(profiles_dir=Path(__file__).resolve().parent / "profiles")
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
