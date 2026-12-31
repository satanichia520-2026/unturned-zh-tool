"""Centralized App Preferences module owning all QSettings keys, defaults, migrations, and change signals."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QSettings, Signal

from .core.steam import default_icons_save_dir, detect_unturned_paths
from .shortcuts import load_shortcuts, reset_all_shortcuts, save_shortcut
from .ui_style import ThemeConfig, load_theme_config, save_theme_config


def coerce_bool(val: Any, default: bool) -> bool:
    """Coerce QSettings bool values consistently across platforms and INI backends."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    text = str(val).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    return default


class AppPreferences(QObject):
    """Single source of truth for all persisted application preferences, paths, and layout states."""

    theme_changed = Signal()
    paths_changed = Signal()
    preview_changed = Signal()
    browser_prefs_changed = Signal()
    shortcuts_changed = Signal()
    icons_saved = Signal()

    def __init__(self, settings: QSettings | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")

    @property
    def raw_settings(self) -> QSettings:
        return self._settings

    # --- Theme ---
    def theme(self) -> ThemeConfig:
        return load_theme_config(self._settings)

    def set_theme(self, config: ThemeConfig, *, emit: bool = True) -> ThemeConfig:
        normalized = config.normalized()
        save_theme_config(self._settings, normalized)
        if emit:
            self.theme_changed.emit()
        return normalized

    # --- General UI behavior ---
    def auto_scan_enabled(self) -> bool:
        return coerce_bool(self._settings.value("prefs/auto_scan", True), True)

    def set_auto_scan_enabled(self, enabled: bool) -> None:
        self._settings.setValue("prefs/auto_scan", bool(enabled))
        self._settings.sync()

    def toast_enabled(self) -> bool:
        return coerce_bool(self._settings.value("prefs/toast_enabled", True), True)

    def set_toast_enabled(self, enabled: bool) -> None:
        self._settings.setValue("prefs/toast_enabled", bool(enabled))
        self._settings.sync()

    def auto_check_updates_enabled(self) -> bool:
        return coerce_bool(self._settings.value("prefs/auto_check_updates", True), True)

    def set_auto_check_updates_enabled(self, enabled: bool) -> None:
        self._settings.setValue("prefs/auto_check_updates", bool(enabled))
        self._settings.sync()

    def ignored_update_version(self) -> str:
        return str(self._settings.value("updates/ignored_version", "") or "").strip()

    def set_ignored_update_version(self, version: str) -> None:
        self._settings.setValue("updates/ignored_version", version.strip())
        self._settings.sync()

    # --- Steam & Icon Paths ---
    def game_path_str(self) -> str:
        return str(self._settings.value("paths/unturned_game", "") or "").strip()

    def workshop_path_str(self) -> str:
        return str(self._settings.value("paths/unturned_workshop", "") or "").strip()

    def game_path(self) -> Path | None:
        text = self.game_path_str()
        return Path(text) if text else None

    def workshop_path(self) -> Path | None:
        text = self.workshop_path_str()
        return Path(text) if text else None

    def set_steam_paths(self, game_path: str, workshop_path: str, *, emit: bool = True) -> None:
        self._settings.setValue("paths/unturned_game", game_path.strip())
        self._settings.setValue("paths/unturned_workshop", workshop_path.strip())
        self._settings.sync()
        if emit:
            self.paths_changed.emit()

    def configured_icons_dir_str(self) -> str:
        """Read paths/icons_dir with one-way legacy fallback to manual/icons."""
        primary = str(self._settings.value("paths/icons_dir", "") or "").strip()
        if primary:
            return primary
        legacy = str(self._settings.value("manual/icons", "") or "").strip()
        if legacy:
            self._settings.setValue("paths/icons_dir", legacy)
            self._settings.sync()
        return legacy

    def icons_dir(self, *, create: bool = False, app_dir: Path | None = None) -> Path:
        """Resolve the active flat-GUID Icons save directory, creating it on request."""
        configured = self.configured_icons_dir_str()
        if configured:
            target = Path(configured)
            if create:
                try:
                    target.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            return target
        return default_icons_save_dir(app_dir=app_dir, create=create)

    def set_icons_dir(self, path_text: str, *, emit: bool = True) -> None:
        cleaned = path_text.strip()
        self._settings.setValue("paths/icons_dir", cleaned)
        self._settings.setValue("manual/icons", cleaned)
        self._settings.sync()
        if emit:
            self.preview_changed.emit()
            self.paths_changed.emit()

    def reset_icons_dir(self, *, app_dir: Path | None = None, emit: bool = True) -> Path:
        target = default_icons_save_dir(app_dir=app_dir, create=True)
        self.set_icons_dir(str(target), emit=emit)
        return target

    def auto_detected_once(self) -> bool:
        return coerce_bool(self._settings.value("paths/auto_detected_once", False), False)

    def ensure_initial_paths(self, *, app_dir: Path | None = None) -> tuple[str, str, str]:
        """Run one-time Steam auto-detection and default Icons/ provisioning on first launch."""
        saved_game = self.game_path_str()
        saved_ws = self.workshop_path_str()
        saved_icons = self.configured_icons_dir_str()

        if not saved_game and not saved_ws and not self.auto_detected_once():
            self._settings.setValue("paths/auto_detected_once", True)
            detected = detect_unturned_paths()
            if detected.game_path is not None:
                saved_game = str(detected.game_path)
            if detected.workshop_path is not None:
                saved_ws = str(detected.workshop_path)
            self.set_steam_paths(saved_game, saved_ws, emit=False)

        if not saved_icons:
            default_icons = default_icons_save_dir(app_dir=app_dir, create=True)
            saved_icons = str(default_icons)
            self.set_icons_dir(saved_icons, emit=False)
        else:
            try:
                Path(saved_icons).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        self._settings.sync()
        return saved_game, saved_ws, saved_icons

    def notify_icons_saved(self) -> None:
        self.icons_saved.emit()

    # --- Preview & Asset Browser Preferences ---
    def preview_3d_enabled(self) -> bool:
        return coerce_bool(self._settings.value("prefs/preview_3d", True), True)

    def preview_icons_enabled(self) -> bool:
        return coerce_bool(self._settings.value("prefs/preview_icons", True), True)

    def set_preview_toggles(self, en_3d: bool, en_2d: bool, *, emit: bool = True) -> None:
        self._settings.setValue("prefs/preview_3d", bool(en_3d))
        self._settings.setValue("prefs/preview_icons", bool(en_2d))
        self._settings.sync()
        if emit:
            self.preview_changed.emit()

    def browser_merge_vanilla(self) -> bool:
        return coerce_bool(self._settings.value("prefs/browser_merge_vanilla", True), True)

    def set_browser_merge_vanilla(self, enabled: bool, *, emit: bool = True) -> None:
        self._settings.setValue("prefs/browser_merge_vanilla", bool(enabled))
        self._settings.sync()
        if emit:
            self.browser_prefs_changed.emit()

    def browser_card_size(self) -> str:
        size = str(self._settings.value("prefs/browser_card_size", "medium") or "medium").strip()
        return size if size in ("small", "medium", "large") else "medium"

    def set_browser_card_size(self, code: str, *, emit: bool = True) -> None:
        norm = code if code in ("small", "medium", "large") else "medium"
        self._settings.setValue("prefs/browser_card_size", norm)
        self._settings.sync()
        if emit:
            self.browser_prefs_changed.emit()

    # --- Shortcuts ---
    def shortcuts(self) -> dict[str, str]:
        return load_shortcuts(self._settings)

    def set_shortcut(self, action_id: str, sequence: str, *, emit: bool = True) -> str:
        saved = save_shortcut(self._settings, action_id, sequence)
        if emit:
            self.shortcuts_changed.emit()
        return saved

    def reset_shortcuts(self, *, emit: bool = True) -> dict[str, str]:
        defaults = reset_all_shortcuts(self._settings)
        if emit:
            self.shortcuts_changed.emit()
        return defaults

    # --- Workspace Session Paths & UI Geometry ---
    def workshop_root(self) -> str:
        return str(self._settings.value("workshop/root", "") or "").strip()

    def set_workshop_root(self, path_text: str) -> None:
        self._settings.setValue("workshop/root", path_text.strip())

    def workshop_export_format(self) -> str:
        fmt = str(self._settings.value("workshop/export_format", "json") or "json").strip().lower()
        return fmt if fmt in ("json", "xlsx") else "json"

    def set_workshop_export_format(self, fmt: str) -> None:
        norm = "xlsx" if fmt == "xlsx" else "json"
        self._settings.setValue("workshop/export_format", norm)

    def compare_paths(self) -> tuple[str, str]:
        return (
            str(self._settings.value("compare/old_path", "") or "").strip(),
            str(self._settings.value("compare/new_path", "") or "").strip(),
        )

    def set_compare_paths(self, old_path: str, new_path: str) -> None:
        self._settings.setValue("compare/old_path", old_path.strip())
        self._settings.setValue("compare/new_path", new_path.strip())

    def map_locations_root(self) -> str:
        return str(self._settings.value("map_locations/root", "") or "").strip()

    def set_map_locations_root(self, path_text: str) -> None:
        self._settings.setValue("map_locations/root", path_text.strip())

    def asset_browser_roots(self) -> list[Path]:
        raw = str(self._settings.value("asset_browser/roots", "") or "").strip()
        roots: list[Path] = []
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    for item in parsed:
                        p = Path(str(item))
                        if p.is_dir():
                            roots.append(p)
            except (ValueError, TypeError):
                roots = []
        if not roots:
            single = str(self._settings.value("asset_browser/root", "") or "").strip()
            if single and Path(single).is_dir():
                roots = [Path(single)]
        return roots

    def set_asset_browser_roots(self, roots: list[Path]) -> None:
        if not roots:
            self._settings.setValue("asset_browser/root", "")
            self._settings.setValue("asset_browser/roots", "[]")
            return
        self._settings.setValue("asset_browser/root", str(roots[0]))
        self._settings.setValue("asset_browser/roots", json.dumps([str(r) for r in roots], ensure_ascii=False))

    def window_geometry(self) -> QByteArray | None:
        val = self._settings.value("window/geometry")
        return val if isinstance(val, QByteArray) else None

    def set_window_geometry(self, geometry: QByteArray) -> None:
        self._settings.setValue("window/geometry", geometry)
        self._settings.sync()

    def splitter_state(self, key: str) -> QByteArray | None:
        val = self._settings.value(key)
        return val if isinstance(val, QByteArray) else None

    def set_splitter_state(self, key: str, state: QByteArray) -> None:
        self._settings.setValue(key, state)

    def sync(self) -> None:
        self._settings.sync()
