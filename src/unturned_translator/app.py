"""Desktop application entry point."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

from . import __version__
from .asset_browser_page import AssetBrowserPage
from .comparison_page import ComparisonPage
from .manual_page import ManualPage, ManualQueueItem
from .map_locations_page import MapLocationsPage
from .settings_page import SettingsPage
from .ui_style import ToastBanner, apply_theme, load_theme_config
from .workshop_page import WorkshopPage


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        apply_theme(load_theme_config(self._settings))

        self.setWindowTitle(f"未转变者汉化 v{__version__}")
        self.resize(1200, 780)
        self.setMinimumSize(780, 540)
        if saved_geom := self._settings.value("window/geometry"):
            self.restoreGeometry(saved_geom)

        self.tabs = QTabWidget()
        self.manual_page = ManualPage(settings=self._settings)
        self.workshop_page = WorkshopPage(self.manual_page, self.tabs, settings=self._settings)
        self.comparison_page = ComparisonPage(self.manual_page, self.workshop_page, self.tabs, settings=self._settings)
        self.map_locations_page = MapLocationsPage(settings=self._settings)
        self.asset_browser_page = AssetBrowserPage(settings=self._settings)
        self.settings_page = SettingsPage(settings=self._settings)

        self.tabs.addTab(self.workshop_page, "批量处理")
        self.tabs.addTab(self.manual_page, "人工汉化")
        self.tabs.addTab(self.comparison_page, "版本对照")
        self.tabs.addTab(self.map_locations_page, "地图地名汉化")
        self.tabs.addTab(self.asset_browser_page, "资产浏览器")
        self.tabs.addTab(self.settings_page, "设置")

        wrapper = QWidget()
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(10, 10, 10, 8)
        wrapper_layout.addWidget(self.tabs)
        self.setCentralWidget(wrapper)
        self.statusBar().showMessage("English.dat 始终只读｜后台异步扫描不卡顿｜保存覆盖前自动 .bak 备份")

        self.toast = ToastBanner(self)
        self.settings_page.theme_changed.connect(self._on_theme_changed)
        self.settings_page.preview_settings_changed.connect(self._on_preview_or_paths_changed)
        self.settings_page.paths_changed.connect(self._on_preview_or_paths_changed)

        self.asset_browser_page.open_in_manual_requested.connect(self._open_asset_in_manual)
        self.asset_browser_page.preview_toggles_synced.connect(self._on_drawer_preview_synced)
        self.asset_browser_page.browser_prefs_synced.connect(self.settings_page.sync_external_browser_prefs)

        for page in (
            self.workshop_page,
            self.manual_page,
            self.comparison_page,
            self.map_locations_page,
            self.asset_browser_page,
            self.settings_page,
        ):
            page.notify_requested.connect(self.show_toast)

    def _on_theme_changed(self) -> None:
        self.workshop_page.refresh_theme()
        self.manual_page.refresh_theme()
        self.comparison_page.refresh_theme()
        self.map_locations_page.refresh_theme()
        self.asset_browser_page.refresh_theme()

    def _on_preview_or_paths_changed(self) -> None:
        self.manual_page.apply_preview_settings()
        self.asset_browser_page.apply_settings()

    def _on_drawer_preview_synced(self, en_3d: bool, en_2d: bool) -> None:
        self.settings_page.sync_external_preview_toggles(en_3d, en_2d)
        self.manual_page.apply_preview_settings()

    def _open_asset_in_manual(self, english_dat: Path) -> None:
        if not english_dat.is_file():
            return
        item = ManualQueueItem(english_dat, Path(english_dat.parent.name) / english_dat.name)
        if self.manual_page.open_queue([item], root_label=str(english_dat.parent), queue_title="资产浏览器跳转"):
            self.tabs.setCurrentWidget(self.manual_page)

    def show_toast(self, message: str, tone: str = "info") -> None:
        self.statusBar().showMessage(message, 5000)
        if self.settings_page.toast_enabled():
            self.toast.show_message(message, tone=tone)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "toast"):
            self.toast.reposition()

    def closeEvent(self, event) -> None:
        if not self.manual_page.persist_before_close():
            event.ignore()
            return
        if not self.map_locations_page.persist_before_close():
            event.ignore()
            return
        self.workshop_page.persist_before_close()
        self.comparison_page.persist_before_close()
        self.asset_browser_page.persist_before_close()
        self._settings.setValue("window/geometry", self.saveGeometry())
        self._settings.sync()
        super().closeEvent(event)


def _app_icon() -> QIcon:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    icon_file = base / "packaging" / "app.ico"
    return QIcon(str(icon_file)) if icon_file.is_file() else QIcon()


def main() -> int:
    app = QApplication(sys.argv)
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
