"""Desktop application entry point."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

from . import __version__
from .comparison_page import ComparisonPage
from .manual_page import ManualPage
from .map_locations_page import MapLocationsPage
from .ui_style import APP_STYLESHEET
from .workshop_page import WorkshopPage


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self.setWindowTitle(f"未转变者汉化 v{__version__}")
        self.resize(1160, 740)
        self.setMinimumSize(780, 540)
        if saved_geom := self._settings.value("window/geometry"):
            self.restoreGeometry(saved_geom)

        self.tabs = QTabWidget()
        self.manual_page = ManualPage(settings=self._settings)
        self.workshop_page = WorkshopPage(self.manual_page, self.tabs, settings=self._settings)
        self.comparison_page = ComparisonPage(self.manual_page, self.workshop_page, self.tabs, settings=self._settings)
        self.map_locations_page = MapLocationsPage(settings=self._settings)

        self.tabs.addTab(self.workshop_page, "批量处理")
        self.tabs.addTab(self.manual_page, "人工汉化")
        self.tabs.addTab(self.comparison_page, "版本对照")
        self.tabs.addTab(self.map_locations_page, "地图地名汉化")

        wrapper = QWidget()
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(10, 10, 10, 8)
        wrapper_layout.addWidget(self.tabs)
        self.setCentralWidget(wrapper)
        self.statusBar().showMessage("English.dat 始终只读｜保存 Schinese.dat 支持半成品写入并在覆盖前自动 .bak 备份")

    def closeEvent(self, event) -> None:
        if not self.manual_page.persist_before_close():
            event.ignore()
            return
        if not self.map_locations_page.persist_before_close():
            event.ignore()
            return
        self.workshop_page.persist_before_close()
        self.comparison_page.persist_before_close()
        self._settings.setValue("window/geometry", self.saveGeometry())
        self._settings.sync()
        super().closeEvent(event)


def _app_icon() -> QIcon:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    icon_file = base / "packaging" / "app.ico"
    return QIcon(str(icon_file)) if icon_file.is_file() else QIcon()


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(APP_STYLESHEET)
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
