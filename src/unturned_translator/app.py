"""Desktop application entry point built on PySide6-Fluent-Widgets (Win11 Fluent Design)."""

from __future__ import annotations

import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QKeySequenceEdit, QWidget
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
    SystemThemeListener,
)

from . import __version__
from .asset_browser_page import AssetBrowserPage
from .async_worker import BackgroundTaskRunner
from .comparison_page import ComparisonPage
from .core.diagnostics import init_logging, log_error
from .core.updater import UpdateInfo, check_latest_release
from .error_dialog import show_error_dialog
from .manual_page import ManualPage, ManualQueueItem
from .map_locations_page import MapLocationsPage
from .preferences import AppPreferences
from .settings_page import SettingsPage
from .shortcuts import SHORTCUT_SPECS
from .ui_style import apply_theme
from .update_ui import UpdateDetailDialog, UpdateNoticePopup
from .workshop_page import WorkshopPage


class _FluentNavAdapter(QObject):
    """Lightweight adapter providing QTabWidget-like page switching synced with FluentWindow sidebar."""

    currentChanged = Signal(int)

    def __init__(self, window: FluentWindow) -> None:
        super().__init__(window)
        self._window = window
        self._pages: list[tuple[QWidget, str]] = []
        window.stackedWidget.currentChanged.connect(self.currentChanged.emit)

    def register(self, widget: QWidget, title: str) -> None:
        self._pages.append((widget, title))

    def count(self) -> int:
        return len(self._pages)

    def tabText(self, index: int) -> str:
        if 0 <= index < len(self._pages):
            return self._pages[index][1]
        return ""

    def currentWidget(self) -> QWidget | None:
        return self._window.stackedWidget.currentWidget()

    def setCurrentWidget(self, widget: QWidget) -> None:
        self._window.switchTo(widget)

    def setCurrentIndex(self, index: int) -> None:
        if 0 <= index < len(self._pages):
            self._window.switchTo(self._pages[index][0])


class MainWindow(FluentWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self.prefs = AppPreferences(self._settings)
        apply_theme(self.prefs.theme())
        super().__init__()
        self.prefs.setParent(self)

        self.setWindowTitle(f"未转变者汉化 v{__version__}")
        icon = _app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1240, 800)
        self.setMinimumSize(820, 560)
        if saved_geom := self.prefs.window_geometry():
            self.restoreGeometry(saved_geom)

        # Keep solid Win11 4-layer shell colors (L0 sidebar/titlebar darker than L1 content canvas)
        self.setCustomBackgroundColor(QColor("#e8edf4"), QColor("#17171a"))
        self.setBackgroundColor(self._normalBackgroundColor())

        self.navigationInterface.setReturnButtonVisible(False)
        self.navigationInterface.setExpandWidth(196)
        self.navigationInterface.setMinimumExpandWidth(1000)
        # Instant tab switching without 300ms whole-page geometry animation (eliminates stutter on OpenGL/table pages)
        self.stackedWidget.setAnimationEnabled(False)
        self.tabs = _FluentNavAdapter(self)

        self.manual_page = ManualPage(settings=self._settings, preferences=self.prefs)
        self.workshop_page = WorkshopPage(settings=self._settings, preferences=self.prefs)
        self.comparison_page = ComparisonPage(settings=self._settings, preferences=self.prefs)
        self.map_locations_page = MapLocationsPage(settings=self._settings, preferences=self.prefs)
        self.asset_browser_page = AssetBrowserPage(settings=self._settings, preferences=self.prefs)
        self.settings_page = SettingsPage(settings=self._settings, preferences=self.prefs)

        # FluentWindow requires unique objectName on every sub-interface
        self.workshop_page.setObjectName("workshopPage")
        self.manual_page.setObjectName("manualPage")
        self.comparison_page.setObjectName("comparisonPage")
        self.map_locations_page.setObjectName("mapLocationsPage")
        self.asset_browser_page.setObjectName("assetBrowserPage")
        self.settings_page.setObjectName("settingsPage")

        nav_items = (
            (self.workshop_page, FluentIcon.FOLDER, "批量处理", NavigationItemPosition.TOP),
            (self.manual_page, FluentIcon.EDIT, "人工汉化", NavigationItemPosition.TOP),
            (self.comparison_page, FluentIcon.SYNC, "版本对照", NavigationItemPosition.TOP),
            (self.map_locations_page, FluentIcon.GLOBE, "地图地名汉化", NavigationItemPosition.TOP),
            (self.asset_browser_page, FluentIcon.TILES, "资产浏览器", NavigationItemPosition.TOP),
            (self.settings_page, FluentIcon.SETTING, "设置", NavigationItemPosition.BOTTOM),
        )
        for widget, nav_icon, title, pos in nav_items:
            self.addSubInterface(widget, nav_icon, title, position=pos)
            self.tabs.register(widget, title)

        self.update_popup = UpdateNoticePopup(self)
        self.update_popup.view_details_requested.connect(self._show_update_dialog)
        self.update_popup.ignore_requested.connect(self._ignore_update_version)
        self._startup_update_runner = BackgroundTaskRunner(self)
        self._shortcuts: dict[str, QShortcut] = {}

        self.prefs.theme_changed.connect(self._on_theme_changed)
        self.prefs.preview_changed.connect(self._on_preview_or_paths_changed)
        self.prefs.paths_changed.connect(self._on_preview_or_paths_changed)
        self.prefs.browser_prefs_changed.connect(self.asset_browser_page.apply_settings)
        self.prefs.shortcuts_changed.connect(self.reload_shortcuts)

        self.workshop_page.open_manual_requested.connect(self._open_manual_queue)
        self.comparison_page.open_manual_requested.connect(self._open_manual_queue)
        self.comparison_page.send_to_workshop_requested.connect(self._send_comparison_to_workshop)
        self.asset_browser_page.open_in_manual_requested.connect(self._open_asset_in_manual)
        self.manual_page.file_saved.connect(self.workshop_page.refresh_saved_file)
        self.manual_page.file_saved.connect(self.asset_browser_page.refresh_localization_for_file)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        for page in (
            self.workshop_page,
            self.manual_page,
            self.comparison_page,
            self.map_locations_page,
            self.asset_browser_page,
            self.settings_page,
        ):
            page.notify_requested.connect(self.show_toast)

        self.reload_shortcuts()
        self._sys_theme_listener: SystemThemeListener | None = None
        if QGuiApplication.platformName() != "offscreen":
            try:
                self._sys_theme_listener = SystemThemeListener(self)
                self._sys_theme_listener.systemThemeChanged.connect(self._on_system_theme_changed)
                self._sys_theme_listener.start()
            except Exception:  # noqa: BLE001
                self._sys_theme_listener = None
        if self.prefs.auto_check_updates_enabled() and QGuiApplication.platformName() != "offscreen":
            QTimer.singleShot(1800, self.check_updates_on_startup)

    def reload_shortcuts(self) -> None:
        """Bind or rebind all user-configured QShortcuts cleanly without ambiguity."""
        for sc in self._shortcuts.values():
            sc.setEnabled(False)
            sc.setParent(None)
            sc.deleteLater()
        self._shortcuts.clear()

        bindings = self.prefs.shortcuts()
        seq_to_actions: dict[str, list[str]] = {}
        for spec in SHORTCUT_SPECS:
            seq = bindings.get(spec.action_id, "").strip()
            if seq:
                seq_to_actions.setdefault(seq.casefold(), []).append(spec.action_id)

        for key_low, action_ids in seq_to_actions.items():
            raw_seq = bindings[action_ids[0]]
            shortcut = QShortcut(QKeySequence(raw_seq), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda aids=tuple(action_ids): self._dispatch_shortcuts(aids))
            self._shortcuts[key_low] = shortcut

        self.manual_page.apply_shortcut_hints(bindings)
        self.map_locations_page.apply_shortcut_hints(bindings)
        self.workshop_page.apply_shortcut_hints(bindings)
        self.comparison_page.apply_shortcut_hints(bindings)
        self.asset_browser_page.apply_shortcut_hints(bindings)

    def _dispatch_shortcuts(self, action_ids: tuple[str, ...]) -> None:
        if isinstance(QApplication.focusWidget(), QKeySequenceEdit):
            return
        if QApplication.activeModalWidget() is not None:
            return
        for aid in action_ids:
            if self._execute_shortcut_action(aid):
                return

    def _execute_shortcut_action(self, action_id: str) -> bool:
        cur = self.tabs.currentWidget()

        if action_id.startswith("global.tab_"):
            try:
                idx = int(action_id.rsplit("_", 1)[-1]) - 1
            except ValueError:
                return False
            if 0 <= idx < self.tabs.count():
                self.tabs.setCurrentIndex(idx)
                return True
            return False

        if action_id == "global.save":
            if cur is self.manual_page:
                self.manual_page.save_current()
                return True
            if cur is self.map_locations_page:
                self.map_locations_page.save_changes()
                return True
            return False

        if action_id == "global.scan_refresh":
            if cur is self.workshop_page:
                self.workshop_page.scan()
                return True
            if cur is self.manual_page:
                self.manual_page.reload_current()
                return True
            if cur is self.comparison_page:
                self.comparison_page.start_compare()
                return True
            if cur is self.map_locations_page:
                self.map_locations_page.scan()
                return True
            if cur is self.asset_browser_page:
                self.asset_browser_page.scan()
                return True
            return False

        if action_id == "global.focus_search":
            if cur is self.workshop_page:
                self.workshop_page.focus_search()
                return True
            if cur is self.comparison_page:
                self.comparison_page.focus_search()
                return True
            if cur is self.map_locations_page:
                self.map_locations_page.focus_search()
                return True
            if cur is self.asset_browser_page:
                self.asset_browser_page.focus_search()
                return True
            return False

        if action_id == "manual.save_next" and cur is self.manual_page:
            self.manual_page.save_and_next()
            return True
        if action_id == "manual.prev_file" and cur is self.manual_page:
            self.manual_page.prev_file()
            return True
        if action_id == "manual.next_file" and cur is self.manual_page:
            self.manual_page.next_file()
            return True
        if action_id == "manual.prev_entry" and cur is self.manual_page:
            self.manual_page.step_entry(-1)
            return True
        if action_id == "manual.next_entry" and cur is self.manual_page:
            self.manual_page.step_entry(1)
            return True
        if action_id == "manual.toggle_preview":
            if cur is self.manual_page:
                self.manual_page.toggle_preview_mode()
                return True
            if cur is self.asset_browser_page and self.asset_browser_page.is_detail_open:
                self.asset_browser_page.toggle_detail_preview_mode()
                return True
            return False

        if action_id == "pages.open_manual":
            if cur is self.workshop_page:
                self.workshop_page.open_in_manual()
                return True
            if cur is self.comparison_page:
                self.comparison_page.send_to_manual()
                return True
            return False

        if action_id == "map.open_radar" and cur is self.map_locations_page:
            self.map_locations_page.open_radar_preview()
            return True

        if action_id == "browser.toggle_filter" and cur is self.asset_browser_page:
            self.asset_browser_page.toggle_filter_drawer()
            return True

        if action_id == "browser.generate_icons" and cur is self.asset_browser_page:
            self.asset_browser_page.generate_icons_for_visible()
            return True

        return False

    def setMicaEffectEnabled(self, isEnabled: bool) -> None:
        """Disable Win11 DWM Mica so embedded QOpenGLWidget 3D previews never turn the backdrop solid black."""
        self._isMicaEnabled = False
        if hasattr(self, "setBackgroundColor"):
            self.setBackgroundColor(self._normalBackgroundColor())

    def _on_system_theme_changed(self) -> None:
        theme = self.prefs.theme()
        if theme.mode == "auto":
            apply_theme(theme)
            self._on_theme_changed()

    def _on_theme_changed(self) -> None:
        self.workshop_page.refresh_theme()
        self.manual_page.refresh_theme()
        self.comparison_page.refresh_theme()
        self.map_locations_page.refresh_theme()
        self.asset_browser_page.refresh_theme()
        self.settings_page.refresh_theme()
        self.update_popup.apply_theme_style()
        self._updateBackgroundColor()
        self.update()

    def _on_preview_or_paths_changed(self) -> None:
        self.manual_page.apply_preview_settings()
        self.asset_browser_page.apply_settings()

    def _open_manual_queue(self, items: list[ManualQueueItem], root_label: str, queue_title: str) -> None:
        if self.manual_page.open_queue(items, current_index=0, root_label=root_label, queue_title=queue_title):
            self.tabs.setCurrentWidget(self.manual_page)

    def _send_comparison_to_workshop(self, new_root: Path, differences: list, summary_note: str) -> None:
        if self.workshop_page.load_comparison_items(new_root, differences, summary_note=summary_note):
            self.tabs.setCurrentWidget(self.workshop_page)

    def _open_asset_in_manual(self, english_dat: Path) -> None:
        if not english_dat.is_file():
            return
        item = ManualQueueItem(english_dat, Path(english_dat.parent.name) / english_dat.name)
        self._open_manual_queue([item], str(english_dat.parent), "资产浏览器跳转")

    def _on_tab_changed(self, _index: int) -> None:
        if self.tabs.currentWidget() is self.asset_browser_page:
            self.asset_browser_page.refresh_open_detail_if_any()

    def check_updates_on_startup(self) -> None:
        if self._startup_update_runner.is_running:
            return

        def _work(_progress_cb, _cancel_check):
            return check_latest_release(__version__)

        def _done(info: UpdateInfo) -> None:
            if not info.has_update:
                return
            self.settings_page.set_detected_update_hint(info)
            ignored = self.prefs.ignored_update_version()
            if ignored and ignored == info.latest_version:
                return
            self.update_popup.show_update(info)

        # Silent on network/API failure during startup check
        self._startup_update_runner.start(_work, on_finished=_done)

    def _show_update_dialog(self, info: UpdateInfo) -> None:
        dialog = UpdateDetailDialog(self, info, preferences=self.prefs)
        dialog.exec()

    def _ignore_update_version(self, latest_version: str) -> None:
        self.prefs.set_ignored_update_version(latest_version)
        self.show_toast(f"已忽略版本 v{latest_version} 的启动提醒", "info")

    def show_toast(self, message: str, tone: str = "info") -> None:
        if not self.prefs.toast_enabled():
            return
        if not self.isVisible():
            return
        kwargs = dict(
            title="",
            content=message,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=2600,
            parent=self,
        )
        if tone == "success":
            InfoBar.success(**kwargs)
        elif tone == "warning":
            InfoBar.warning(**kwargs)
        elif tone == "error":
            InfoBar.error(**kwargs)
        else:
            InfoBar.info(**kwargs)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "update_popup"):
            self.update_popup.reposition()

    def closeEvent(self, event) -> None:
        if not self.manual_page.persist_before_close():
            event.ignore()
            return
        if not self.map_locations_page.persist_before_close():
            event.ignore()
            return
        if self._sys_theme_listener is not None:
            try:
                self._sys_theme_listener.terminate()
                self._sys_theme_listener.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            self._sys_theme_listener = None
        self._startup_update_runner.stop_and_wait(1500)
        self.settings_page.persist_before_close()
        self.workshop_page.persist_before_close()
        self.comparison_page.persist_before_close()
        self.asset_browser_page.persist_before_close()
        self.prefs.set_window_geometry(self.saveGeometry())
        super().closeEvent(event)


def _app_icon() -> QIcon:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    icon_file = base / "packaging" / "app.ico"
    return QIcon(str(icon_file)) if icon_file.is_file() else QIcon()


def _install_global_exception_hooks(window: MainWindow) -> None:
    """Capture unexpected uncaught exceptions into diagnostics log and show ErrorDetailDialog."""
    prev_sys_hook = sys.excepthook
    prev_thread_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            prev_sys_hook(exc_type, exc_value, exc_tb)
            return
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log_error("UncaughtException", str(exc_value) or exc_type.__name__, tb_text=tb_text)
        try:
            if QApplication.instance() is not None and QGuiApplication.platformName() != "offscreen":
                show_error_dialog(
                    window if window.isVisible() else None,
                    "程序遇到未预期错误",
                    f"{exc_type.__name__}：{exc_value}",
                    tb_text=tb_text,
                    area="UncaughtException",
                )
        except Exception:  # noqa: BLE001
            prev_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_hook(args) -> None:
        if issubclass(args.exc_type, SystemExit):
            return
        tb_text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        log_error(
            "ThreadException",
            f"后台线程 {getattr(args.thread, 'name', '')} 异常：{args.exc_value}",
            tb_text=tb_text,
        )
        if prev_thread_hook is not None:
            try:
                prev_thread_hook(args)
            except Exception:  # noqa: BLE001
                pass

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def main() -> int:
    init_logging()
    app = QApplication(sys.argv)
    icon = _app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = MainWindow()
    _install_global_exception_hooks(window)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
