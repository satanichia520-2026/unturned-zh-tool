"""Windows 11 Fluent Settings page using SettingCardGroup, SwitchButton, SegmentedWidget, and ColorDialog."""

from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ColorDialog,
    ComboBox,
    FluentIcon,
    FluentIconBase,
    LineEdit,
    SegmentedWidget,
    SmoothScrollArea,
    SwitchButton,
)

from . import __version__
from .async_worker import BackgroundTaskRunner
from .core.diagnostics import (
    build_diagnostic_report,
    consume_last_background_traceback,
    default_export_log_filename,
    export_diagnostic_log,
)
from .core.steam import (
    detect_unturned_paths,
    validate_game_path,
    validate_icons_path,
    validate_workshop_path,
)
from .core.updater import UpdateInfo, check_latest_release
from .error_dialog import show_error_dialog
from .shortcuts import (
    SHORTCUT_GROUPS,
    SHORTCUT_SPECS,
    SPEC_BY_ID,
    display_sequence,
    find_conflict,
    load_shortcuts,
    normalize_sequence,
    reset_all_shortcuts,
    save_shortcut,
)
from .ui_style import (
    ACCENT_PRESETS,
    FONT_SIZE_CHOICES,
    FluentSettingCard,
    ThemeConfig,
    apply_theme,
    disable_smooth_scroll,
    is_dark_mode,
    load_theme_config,
    make_button,
    make_card,
    save_theme_config,
)
from .update_ui import UpdateDetailDialog

REPO_URL = "https://github.com/satanichia520-2026/unturned-zh-tool"
RELEASES_URL = f"{REPO_URL}/releases"
DEVELOPER_NAME = "satanichia520-2026"


def _read_bool_setting(settings: QSettings, key: str, default: bool) -> bool:
    val = settings.value(key, default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


class _ColorSwatchDot(QPushButton):
    """Circular Win11 accent swatch button with clean outer selection ring and checkmark."""

    def __init__(self, label: str, hex_code: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label_name = label
        self.hex_code = hex_code.lower()
        self._selected = False
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{label} ({hex_code.upper()})")
        self.setFlat(True)

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2.0
        cy = self.height() / 2.0

        # Outer selection ring
        if self._selected:
            ring_color = QColor("#ffffff") if is_dark_mode() else QColor("#0f172a")
            painter.setPen(QPen(ring_color, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(2, 2, self.width() - 4, self.height() - 4)
            inset = 5
        else:
            border = QColor(255, 255, 255, 45) if is_dark_mode() else QColor(15, 23, 42, 35)
            painter.setPen(QPen(border, 1.0))
            inset = 4

        painter.setBrush(QColor(self.hex_code))
        if self._selected:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(inset, inset, self.width() - inset * 2, self.height() - inset * 2)

        if self._selected:
            painter.setPen(QPen(QColor("#ffffff"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(int(cx - 4), int(cy), int(cx - 1), int(cy + 3))
            painter.drawLine(int(cx - 1), int(cy + 3), int(cx + 5), int(cy - 3))


class _SettingSection(QWidget):
    """Win11 Fluent settings section using standard QVBoxLayout so variable-height cards never stretch or crush."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self.titleLabel = QLabel(title, self)
        self.titleLabel.setObjectName("settingsGroupTitle")
        self._layout.addWidget(self.titleLabel)
        self._layout.addSpacing(2)

    def addSettingCard(self, card: QWidget) -> None:
        self._layout.addWidget(card)


def _make_switch_card(
    icon: FluentIconBase,
    title: str,
    content: str,
    *,
    checked: bool,
    on_toggled,
) -> tuple[FluentSettingCard, SwitchButton]:
    card = FluentSettingCard(icon, title, content)
    sw = SwitchButton(card)
    sw.setOnText("开")
    sw.setOffText("关")
    sw.setChecked(checked)
    sw.checkedChanged.connect(on_toggled)
    card.hBoxLayout.addWidget(sw, 0, Qt.AlignmentFlag.AlignRight)
    card.hBoxLayout.addSpacing(16)
    return card, sw


class SettingsPage(QWidget):
    theme_changed = Signal()
    paths_changed = Signal()
    preview_settings_changed = Signal()
    shortcuts_changed = Signal()
    notify_requested = Signal(str, str)  # (message, tone)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self._theme = load_theme_config(self._settings)
        self._swatch_dots: dict[str, _ColorSwatchDot] = {}
        self._shortcut_bindings: dict[str, str] = load_shortcuts(self._settings)
        self._shortcut_edits: dict[str, QKeySequenceEdit] = {}
        self._shortcut_reset_btns: dict[str, QPushButton] = {}
        self._updating_shortcuts = False
        self._update_runner = BackgroundTaskRunner(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        disable_smooth_scroll(scroll)
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 18, 24, 26)
        layout.setSpacing(18)

        page_title = QLabel("设置")
        page_title.setObjectName("heroTitle")
        layout.addWidget(page_title)

        layout.addWidget(self._build_appearance_group())
        layout.addWidget(self._build_preview_group())
        layout.addWidget(self._build_paths_group())
        layout.addWidget(self._build_shortcuts_group())
        layout.addWidget(self._build_about_group())
        layout.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self._init_paths()
        self._sync_swatch_styles()

    # --- Group 1: Appearance & Personalization ---
    def _build_appearance_group(self) -> _SettingSection:
        group = _SettingSection("外观与个性化", self)

        # 1. Color mode (Follow Windows / Light / Dark) with SegmentedWidget
        mode_card = FluentSettingCard(
            FluentIcon.BRIGHTNESS,
            "颜色模式",
            "默认跟随 Windows 系统浅色 / 深色主题自动切换，也可手动固定",
        )
        self.mode_segmented = SegmentedWidget(mode_card)
        self.mode_segmented.addItem("auto", "跟随系统", lambda: self.set_theme_mode("auto"))
        self.mode_segmented.addItem("light", "浅色", lambda: self.set_theme_mode("light"))
        self.mode_segmented.addItem("dark", "深色", lambda: self.set_theme_mode("dark"))
        self.mode_segmented.setCurrentItem(self._theme.mode)
        mode_card.hBoxLayout.addWidget(self.mode_segmented, 0, Qt.AlignmentFlag.AlignRight)
        mode_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(mode_card)

        # 2. Accent color with circular Win11 FluentThemeColor swatches + native ColorDialog
        self._accent_card = FluentSettingCard(
            FluentIcon.PALETTE,
            "主题强调色",
            f"当前：{self._accent_display_name(self._theme.accent)}",
        )
        swatch_row = QHBoxLayout()
        swatch_row.setContentsMargins(0, 0, 0, 0)
        swatch_row.setSpacing(6)
        for label, hex_code in ACCENT_PRESETS:
            dot = _ColorSwatchDot(label, hex_code, self._accent_card)
            dot.clicked.connect(lambda _c=False, c=hex_code: self.set_accent_color(c))
            self._swatch_dots[hex_code.lower()] = dot
            swatch_row.addWidget(dot)

        self.custom_color_btn = make_button(
            "自定义…",
            self._pick_custom_accent,
            icon=FluentIcon.PALETTE,
            tooltip="打开 Fluent 调色盘选择任意强调色",
        )
        swatch_row.addSpacing(6)
        swatch_row.addWidget(self.custom_color_btn)
        swatch_wrap = QWidget(self._accent_card)
        swatch_wrap.setLayout(swatch_row)
        self._accent_card.hBoxLayout.addWidget(swatch_wrap, 0, Qt.AlignmentFlag.AlignRight)
        self._accent_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(self._accent_card)

        # 3. Font size + reset
        font_card = FluentSettingCard(
            FluentIcon.FONT_SIZE,
            "界面字号与默认外观",
            "调整全局文字尺寸，或一键恢复 Windows 11 默认外观配置",
        )
        self.font_size_combo = ComboBox(font_card)
        self.font_size_combo.setMinimumWidth(132)
        for label, px in FONT_SIZE_CHOICES:
            self.font_size_combo.addItem(label, userData=px)
        idx = self.font_size_combo.findData(self._theme.font_size)
        self.font_size_combo.setCurrentIndex(idx if idx >= 0 else 1)
        self.font_size_combo.currentIndexChanged.connect(self._on_font_size_changed)

        reset_theme_btn = make_button("恢复默认", self.reset_appearance, icon=FluentIcon.SYNC)
        font_card.hBoxLayout.addWidget(self.font_size_combo, 0, Qt.AlignmentFlag.AlignRight)
        font_card.hBoxLayout.addSpacing(8)
        font_card.hBoxLayout.addWidget(reset_theme_btn, 0, Qt.AlignmentFlag.AlignRight)
        font_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(font_card)

        # 4. Auto scan switch
        auto_scan_card, self.auto_scan_check = _make_switch_card(
            FluentIcon.SYNC,
            "选择文件夹后自动扫描",
            "浏览选定目录后立即在后台异步加载，无需额外点击刷新",
            checked=_read_bool_setting(self._settings, "prefs/auto_scan", True),
            on_toggled=self._on_prefs_changed,
        )
        group.addSettingCard(auto_scan_card)

        # 5. Toast InfoBar switch
        toast_card, self.toast_check = _make_switch_card(
            FluentIcon.INFO,
            "右下角操作提示条",
            "保存、导出或切换主题时显示 Fluent 轻量通知条",
            checked=_read_bool_setting(self._settings, "prefs/toast_enabled", True),
            on_toggled=self._on_prefs_changed,
        )
        group.addSettingCard(toast_card)
        return group

    # --- Group 2: Preview & Asset Browser ---
    def _build_preview_group(self) -> _SettingSection:
        group = _SettingSection("物品预览与资产浏览器", self)

        c_3d, self.preview_3d_check = _make_switch_card(
            FluentIcon.VIEW,
            "启用 3D 资产模型预览",
            "从 .masterbundle / .unity3d 解析 3D 模型并自动装配枪械默认配件",
            checked=_read_bool_setting(self._settings, "prefs/preview_3d", True),
            on_toggled=self._on_preview_toggled,
        )
        group.addSettingCard(c_3d)

        c_2d, self.preview_icons_check = _make_switch_card(
            FluentIcon.PHOTO,
            "启用 2D 图标预览与后台流式生成",
            "离屏渲染透明底 2D 图标，按 GUID 扁平命名保存至 Icons 目录",
            checked=_read_bool_setting(self._settings, "prefs/preview_icons", True),
            on_toggled=self._on_preview_toggled,
        )
        group.addSettingCard(c_2d)

        c_van, self.merge_vanilla_check = _make_switch_card(
            FluentIcon.TILES,
            "默认合并游戏本体原版资产",
            "解析模组合成配方树时自动挂载原版材料（如原木、布料、废铁）",
            checked=_read_bool_setting(self._settings, "prefs/browser_merge_vanilla", True),
            on_toggled=self._on_browser_prefs_changed,
        )
        group.addSettingCard(c_van)

        size_card = FluentSettingCard(
            FluentIcon.LAYOUT,
            "图鉴默认卡片尺寸",
            "控制资产浏览器网格视图中每张卡片的紧凑度",
        )
        self.browser_card_size_combo = ComboBox(size_card)
        self.browser_card_size_combo.setMinimumWidth(140)
        self.browser_card_size_combo.addItem("紧凑 (小卡)", userData="small")
        self.browser_card_size_combo.addItem("标准 (中卡)", userData="medium")
        self.browser_card_size_combo.addItem("宽敞 (大卡)", userData="large")
        saved_sz = str(self._settings.value("prefs/browser_card_size", "medium"))
        sz_idx = self.browser_card_size_combo.findData(saved_sz)
        self.browser_card_size_combo.setCurrentIndex(sz_idx if sz_idx >= 0 else 1)
        self.browser_card_size_combo.currentIndexChanged.connect(self._on_browser_prefs_changed)
        size_card.hBoxLayout.addWidget(self.browser_card_size_combo, 0, Qt.AlignmentFlag.AlignRight)
        size_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(size_card)

        # Icons directory card
        icons_card = make_card()
        iv = QVBoxLayout(icons_card)
        iv.setContentsMargins(16, 12, 16, 12)
        iv.setSpacing(6)
        lbl = QLabel("图标保存目录 (Icons)")
        lbl.setStyleSheet("font-weight: 600;")
        self.icons_path_input = LineEdit()
        self.icons_path_input.setPlaceholderText("默认自动新建在程序同级 Icons 目录（按 GUID 扁平命名）")
        self.icons_path_input.textChanged.connect(self._on_icons_path_edited)

        icons_row = QHBoxLayout()
        icons_row.setContentsMargins(0, 0, 0, 0)
        icons_row.setSpacing(8)
        icons_row.addWidget(self.icons_path_input, 1)
        icons_row.addWidget(make_button("选择目录…", self._browse_icons_path, icon=FluentIcon.FOLDER))
        icons_row.addWidget(make_button("恢复默认", self._reset_icons_path, variant="subtle"))
        icons_row.addWidget(make_button("打开", lambda: self._open_dir(self.icons_path_input.text()), variant="subtle"))

        self.icons_status_label = QLabel("")
        self.icons_status_label.setObjectName("mutedHint")
        self.icons_status_label.setWordWrap(True)

        iv.addWidget(lbl)
        iv.addLayout(icons_row)
        iv.addWidget(self.icons_status_label)
        group.addSettingCard(icons_card)
        return group

    # --- Group 3: Unturned Steam Paths ---
    def _build_paths_group(self) -> _SettingSection:
        group = _SettingSection("Unturned 路径配置", self)
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        subtitle = QLabel("自动识别 Steam 安装库中的游戏本体与创意工坊（AppID 304930）路径，也可手动指定。")
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)

        form = QFormLayout()
        form.setSpacing(8)

        self.game_path_input = LineEdit()
        self.game_path_input.setPlaceholderText(r"例如：C:\Program Files (x86)\Steam\steamapps\common\Unturned")
        self.game_path_input.textChanged.connect(self._on_paths_edited)
        game_row = QHBoxLayout()
        game_row.setContentsMargins(0, 0, 0, 0)
        game_row.setSpacing(8)
        game_row.addWidget(self.game_path_input, 1)
        game_row.addWidget(make_button("浏览…", self._browse_game_path, icon=FluentIcon.FOLDER))
        game_row.addWidget(make_button("打开", lambda: self._open_dir(self.game_path_input.text()), variant="subtle"))
        game_wrap = QWidget()
        game_wrap.setLayout(game_row)

        self.game_status_label = QLabel("")
        self.game_status_label.setObjectName("mutedHint")
        self.game_status_label.setWordWrap(True)

        self.workshop_path_input = LineEdit()
        self.workshop_path_input.setPlaceholderText(r"例如：C:\Program Files (x86)\Steam\steamapps\workshop\content\304930")
        self.workshop_path_input.textChanged.connect(self._on_paths_edited)
        ws_row = QHBoxLayout()
        ws_row.setContentsMargins(0, 0, 0, 0)
        ws_row.setSpacing(8)
        ws_row.addWidget(self.workshop_path_input, 1)
        ws_row.addWidget(make_button("浏览…", self._browse_workshop_path, icon=FluentIcon.FOLDER))
        ws_row.addWidget(make_button("打开", lambda: self._open_dir(self.workshop_path_input.text()), variant="subtle"))
        ws_wrap = QWidget()
        ws_wrap.setLayout(ws_row)

        self.workshop_status_label = QLabel("")
        self.workshop_status_label.setObjectName("mutedHint")
        self.workshop_status_label.setWordWrap(True)

        form.addRow("游戏本体路径：", game_wrap)
        form.addRow("", self.game_status_label)
        form.addRow("创意工坊路径：", ws_wrap)
        form.addRow("", self.workshop_status_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(make_button("一键自动识别", lambda: self.auto_detect_paths(notify=True), variant="primary", icon=FluentIcon.SEARCH))
        actions.addWidget(make_button("清空路径", self._clear_paths, variant="subtle"))
        actions.addStretch(1)

        vbox.addWidget(subtitle)
        vbox.addLayout(form)
        vbox.addLayout(actions)
        group.addSettingCard(card)
        return group

    # --- Group 4: Customizable Keyboard Shortcuts ---
    def _build_shortcuts_group(self) -> _SettingSection:
        group = _SettingSection("快捷键设置", self)
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        subtitle = QLabel("点击右侧按键框并按下组合键即可修改，修改后立即生效并自动保存；点击“清除”可禁用该快捷键。")
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)
        reset_all_btn = make_button(
            "恢复全部默认",
            self.reset_shortcuts,
            variant="subtle",
            icon=FluentIcon.SYNC,
            tooltip="将全部快捷键恢复为出厂默认组合",
        )
        head_row.addWidget(subtitle, 1)
        head_row.addWidget(reset_all_btn)
        vbox.addLayout(head_row)

        for group_key, group_title in SHORTCUT_GROUPS:
            group_specs = [s for s in SHORTCUT_SPECS if s.group == group_key]
            if not group_specs:
                continue
            g_lbl = QLabel(group_title)
            g_lbl.setStyleSheet("font-weight: 700; margin-top: 6px;")
            vbox.addWidget(g_lbl)

            grid = QGridLayout()
            grid.setContentsMargins(4, 2, 4, 4)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(8)
            grid.setColumnStretch(0, 2)
            grid.setColumnStretch(1, 0)
            grid.setColumnStretch(2, 0)
            grid.setColumnStretch(3, 0)
            grid.setColumnStretch(4, 3)

            for row_idx, spec in enumerate(group_specs):
                name_lbl = QLabel(spec.label)
                name_lbl.setToolTip(spec.description)

                edit = QKeySequenceEdit()
                if hasattr(edit, "setMaximumSequenceLength"):
                    edit.setMaximumSequenceLength(1)
                edit.setFixedWidth(160)
                edit.setMinimumHeight(30)
                edit.setToolTip(f"默认：{spec.default_key}｜点击后按下新的组合键")
                current_seq = self._shortcut_bindings.get(spec.action_id, spec.default_key)
                if current_seq:
                    edit.setKeySequence(QKeySequence(current_seq))
                edit.keySequenceChanged.connect(
                    lambda seq, aid=spec.action_id: self._on_shortcut_edited(aid, seq)
                )

                clear_btn = make_button(
                    "清除",
                    lambda _c=False, aid=spec.action_id: self.set_shortcut(aid, ""),
                    variant="subtle",
                    tooltip="清空并禁用此快捷键",
                )
                clear_btn.setFixedWidth(64)

                reset_btn = make_button(
                    "默认",
                    lambda _c=False, aid=spec.action_id: self.set_shortcut(aid, SPEC_BY_ID[aid].default_key),
                    variant="subtle",
                    tooltip=f"恢复默认快捷键：{spec.default_key}",
                )
                reset_btn.setFixedWidth(64)
                reset_btn.setEnabled(normalize_sequence(current_seq) != normalize_sequence(spec.default_key))

                desc_lbl = QLabel(spec.description)
                desc_lbl.setObjectName("mutedHint")
                desc_lbl.setWordWrap(True)

                self._shortcut_edits[spec.action_id] = edit
                self._shortcut_reset_btns[spec.action_id] = reset_btn

                grid.addWidget(name_lbl, row_idx, 0)
                grid.addWidget(edit, row_idx, 1)
                grid.addWidget(clear_btn, row_idx, 2)
                grid.addWidget(reset_btn, row_idx, 3)
                grid.addWidget(desc_lbl, row_idx, 4)

            vbox.addLayout(grid)

        group.addSettingCard(card)
        return group

    def _sync_shortcut_widgets(self) -> None:
        self._updating_shortcuts = True
        try:
            for spec in SHORTCUT_SPECS:
                seq = self._shortcut_bindings.get(spec.action_id, "")
                edit = self._shortcut_edits.get(spec.action_id)
                if edit is not None:
                    edit.blockSignals(True)
                    edit.setKeySequence(QKeySequence(seq) if seq else QKeySequence())
                    edit.blockSignals(False)
                btn = self._shortcut_reset_btns.get(spec.action_id)
                if btn is not None:
                    btn.setEnabled(normalize_sequence(seq) != normalize_sequence(spec.default_key))
        finally:
            self._updating_shortcuts = False

    def _on_shortcut_edited(self, action_id: str, seq: QKeySequence) -> None:
        if self._updating_shortcuts:
            return
        self.set_shortcut(action_id, normalize_sequence(seq))

    def set_shortcut(self, action_id: str, sequence: str, *, allow_override: bool = False) -> bool:
        spec = SPEC_BY_ID.get(action_id)
        if spec is None:
            return False
        norm = normalize_sequence(sequence)
        if norm == self._shortcut_bindings.get(action_id, ""):
            self._sync_shortcut_widgets()
            return True

        conflict = find_conflict(self._shortcut_bindings, action_id, norm) if norm else None
        if conflict is not None and not allow_override:
            ans = QMessageBox.question(
                self,
                "快捷键冲突",
                f"快捷键 {display_sequence(norm)} 已被「{conflict.label}」占用。\n"
                f"是否将其改绑为「{spec.label}」（并清空原绑定）？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                self._sync_shortcut_widgets()
                return False
            self._shortcut_bindings[conflict.action_id] = save_shortcut(self._settings, conflict.action_id, "")
        elif conflict is not None and allow_override:
            self._shortcut_bindings[conflict.action_id] = save_shortcut(self._settings, conflict.action_id, "")

        self._shortcut_bindings[action_id] = save_shortcut(self._settings, action_id, norm)
        self._sync_shortcut_widgets()
        self.shortcuts_changed.emit()
        if norm:
            self.notify_requested.emit(f"快捷键「{spec.label}」已更新为 {display_sequence(norm)}", "info")
        else:
            self.notify_requested.emit(f"已清除快捷键「{spec.label}」", "info")
        return True

    def reset_shortcuts(self) -> None:
        self._shortcut_bindings = reset_all_shortcuts(self._settings)
        self._sync_shortcut_widgets()
        self.shortcuts_changed.emit()
        self.notify_requested.emit("已恢复全部默认快捷键", "success")

    def shortcuts(self) -> dict[str, str]:
        return dict(self._shortcut_bindings)

    # --- Group 5: About & Updates ---
    def _build_about_group(self) -> _SettingSection:
        group = _SettingSection("关于与更新", self)

        upd_card, self.auto_check_updates_check = _make_switch_card(
            FluentIcon.UPDATE,
            "启动时自动检查新版本",
            "检测到新版本时将在右下角轻量弹窗提示，断网静默不打扰",
            checked=_read_bool_setting(self._settings, "prefs/auto_check_updates", True),
            on_toggled=self._on_auto_update_toggled,
        )
        group.addSettingCard(upd_card)

        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        hero = make_card("aboutHero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(14, 12, 14, 12)
        hero_layout.setSpacing(6)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        app_title = QLabel("未转变者汉化（unturned-zh-tool）")
        app_title.setObjectName("heroTitle")
        ver_badge = QLabel(f"v{__version__}")
        ver_badge.setObjectName("accentBadge")
        lic_badge = QLabel("GNU GPLv3")
        lic_badge.setObjectName("statusPill")
        head_row.addWidget(app_title)
        head_row.addWidget(ver_badge)
        head_row.addWidget(lic_badge)
        head_row.addStretch(1)

        desc = QLabel(
            "面向 Unturned（未转变者）创意工坊模组与地图的桌面汉化工具，集批量目录树处理、"
            "Excel 导出回导、纯汉化覆盖包打包、人工逐项汉化、新旧版本对照迁移、3D 资产浏览器以及 GPS/纸质地图地名汉化于一体。"
        )
        desc.setWordWrap(True)

        hero_layout.addLayout(head_row)
        hero_layout.addWidget(desc)

        info = QFormLayout()
        info.setSpacing(6)
        info.addRow("开发者：", QLabel(DEVELOPER_NAME))
        info.addRow("开源协议：", QLabel("GNU General Public License v3.0（基于 PySide6 & PySide6-Fluent-Widgets 构建）"))

        repo_link = QLabel(f'<a href="{REPO_URL}">{REPO_URL}</a>')
        repo_link.setOpenExternalLinks(True)
        info.addRow("GitHub 仓库：", repo_link)

        self.update_status_label = QLabel("")
        self.update_status_label.setObjectName("mutedHint")
        self.update_status_label.setWordWrap(True)
        self.update_status_label.setHidden(True)

        link_buttons = QHBoxLayout()
        link_buttons.setSpacing(8)
        self.check_update_btn = make_button(
            "检查新版本",
            self.check_for_updates,
            variant="primary",
            icon=FluentIcon.UPDATE,
            tooltip="从 GitHub Releases 检查是否有新版本，并查看更新日志与下载入口",
        )
        link_buttons.addWidget(self.check_update_btn)
        link_buttons.addWidget(
            make_button(
                "打开 GitHub 仓库",
                lambda: QDesktopServices.openUrl(QUrl(REPO_URL)),
                icon=FluentIcon.GITHUB,
            )
        )
        link_buttons.addWidget(
            make_button(
                "查看 Release 版本发布",
                lambda: QDesktopServices.openUrl(QUrl(RELEASES_URL)),
                variant="subtle",
                icon=FluentIcon.LINK,
            )
        )
        self.export_log_btn = make_button(
            "导出诊断日志…",
            self.export_diagnostics_log,
            variant="subtle",
            icon=FluentIcon.DOCUMENT,
            tooltip="导出软件环境信息与最近运行日志 (.log)，反馈问题时可直接发给开发者",
        )
        link_buttons.addWidget(self.export_log_btn)
        link_buttons.addStretch(1)

        vbox.addWidget(hero)
        vbox.addLayout(info)
        vbox.addWidget(self.update_status_label)
        vbox.addLayout(link_buttons)
        group.addSettingCard(card)
        return group

    # --- Appearance logic ---
    @staticmethod
    def _accent_display_name(hex_code: str) -> str:
        low = hex_code.lower()
        for label, code in ACCENT_PRESETS:
            if code.lower() == low:
                return f"{label} ({code.upper()})"
        return f"自定义 ({hex_code.upper()})"

    def _sync_swatch_styles(self) -> None:
        active = self._theme.accent.lower()
        for hex_code, dot in self._swatch_dots.items():
            dot.set_selected(hex_code == active)
        self._accent_card.setContent(f"当前：{self._accent_display_name(self._theme.accent)}")

    def _apply_and_persist_theme(self, new_config: ThemeConfig, *, toast: str = "") -> None:
        self._theme = new_config.normalized()
        save_theme_config(self._settings, self._theme)
        apply_theme(self._theme)
        self._sync_swatch_styles()
        self.theme_changed.emit()
        if toast:
            self.notify_requested.emit(toast, "info")

    def set_theme_mode(self, mode: str) -> None:
        norm_mode = mode if mode in ("auto", "light", "dark") else "auto"
        if norm_mode == self._theme.mode:
            return
        self.mode_segmented.setCurrentItem(norm_mode)
        labels = {"auto": "跟随 Windows 系统", "light": "浅色模式", "dark": "深色模式"}
        self._apply_and_persist_theme(
            ThemeConfig(mode=norm_mode, accent=self._theme.accent, font_size=self._theme.font_size),
            toast=f"颜色模式已切换为{labels[norm_mode]}",
        )

    def set_accent_color(self, hex_code: str) -> None:
        color = QColor(hex_code)
        if not color.isValid():
            return
        self._apply_and_persist_theme(
            ThemeConfig(mode=self._theme.mode, accent=color.name(), font_size=self._theme.font_size),
            toast=f"主题强调色已更新为 {self._accent_display_name(color.name())}",
        )

    def _pick_custom_accent(self) -> None:
        dlg = ColorDialog(QColor(self._theme.accent), "选择自定义主题强调色", self.window(), enableAlpha=False)
        if dlg.exec():
            self.set_accent_color(dlg.color.name())

    def _on_font_size_changed(self) -> None:
        px = int(self.font_size_combo.currentData() or 13)
        if px == self._theme.font_size:
            return
        self._apply_and_persist_theme(
            ThemeConfig(mode=self._theme.mode, accent=self._theme.accent, font_size=px),
            toast=f"界面字号已切换为 {px}px",
        )

    def reset_appearance(self) -> None:
        default = ThemeConfig()
        self.mode_segmented.setCurrentItem(default.mode)
        self.font_size_combo.blockSignals(True)
        self.font_size_combo.setCurrentIndex(self.font_size_combo.findData(default.font_size))
        self.font_size_combo.blockSignals(False)
        self._apply_and_persist_theme(default, toast="已恢复 Windows 11 默认外观主题")

    def _on_prefs_changed(self, *_args) -> None:
        self._settings.setValue("prefs/auto_scan", self.auto_scan_check.isChecked())
        self._settings.setValue("prefs/toast_enabled", self.toast_check.isChecked())
        self._settings.sync()

    # --- Steam & Icons path logic ---
    @staticmethod
    def _app_base_dir() -> Path:
        return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()

    def _init_paths(self) -> None:
        saved_game = str(self._settings.value("paths/unturned_game", ""))
        saved_ws = str(self._settings.value("paths/unturned_workshop", ""))
        saved_icons = str(
            self._settings.value("paths/icons_dir", "") or self._settings.value("manual/icons", "")
        )
        auto_done = _read_bool_setting(self._settings, "paths/auto_detected_once", False)

        self.game_path_input.blockSignals(True)
        self.workshop_path_input.blockSignals(True)
        self.icons_path_input.blockSignals(True)
        self.game_path_input.setText(saved_game)
        self.workshop_path_input.setText(saved_ws)
        self.icons_path_input.setText(saved_icons)
        self.game_path_input.blockSignals(False)
        self.workshop_path_input.blockSignals(False)
        self.icons_path_input.blockSignals(False)

        if not saved_game and not saved_ws and not auto_done:
            self._settings.setValue("paths/auto_detected_once", True)
            self.auto_detect_paths(notify=False)
        else:
            if not saved_icons:
                default_icons = self._app_base_dir() / "Icons"
                try:
                    default_icons.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
                self.icons_path_input.blockSignals(True)
                self.icons_path_input.setText(str(default_icons))
                self.icons_path_input.blockSignals(False)
                self._settings.setValue("paths/icons_dir", str(default_icons))
            else:
                try:
                    Path(saved_icons).mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            self._refresh_path_status()

    def auto_detect_paths(self, *, notify: bool = True) -> None:
        detected = detect_unturned_paths()
        self.game_path_input.blockSignals(True)
        self.workshop_path_input.blockSignals(True)
        self.icons_path_input.blockSignals(True)
        if detected.game_path is not None:
            self.game_path_input.setText(str(detected.game_path))
        if detected.workshop_path is not None:
            self.workshop_path_input.setText(str(detected.workshop_path))
        if not self.icons_path_input.text().strip():
            default_icons = self._app_base_dir() / "Icons"
            try:
                default_icons.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            self.icons_path_input.setText(str(default_icons))
        self.game_path_input.blockSignals(False)
        self.workshop_path_input.blockSignals(False)
        self.icons_path_input.blockSignals(False)

        self._on_paths_edited()
        self._on_icons_path_edited()
        if notify:
            found_parts: list[str] = []
            if detected.game_path:
                found_parts.append("游戏本体")
            if detected.workshop_path:
                found_parts.append("创意工坊")
            if found_parts:
                self.notify_requested.emit(f"已自动识别 {'、'.join(found_parts)}路径", "success")
            else:
                self.notify_requested.emit("未自动检测到 Steam / Unturned 路径，请手动浏览指定", "warning")

    def _browse_game_path(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择 Unturned 游戏本体目录", self.game_path_input.text())
        if selected:
            self.game_path_input.setText(selected)

    def _browse_workshop_path(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "选择 Unturned 创意工坊目录 (304930)", self.workshop_path_input.text()
        )
        if selected:
            self.workshop_path_input.setText(selected)

    def _browse_icons_path(self) -> None:
        start_dir = self.icons_path_input.text().strip() or str(self._app_base_dir())
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择 2D 图标保存目录（图标将按 GUID 扁平命名保存）",
            start_dir,
        )
        if selected:
            self.icons_path_input.setText(selected)

    def _reset_icons_path(self) -> None:
        default_icons = self._app_base_dir() / "Icons"
        try:
            default_icons.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.icons_path_input.setText(str(default_icons))
        self.notify_requested.emit(f"图标保存目录已恢复为程序同级目录：{default_icons}", "info")

    def _clear_paths(self) -> None:
        self.game_path_input.clear()
        self.workshop_path_input.clear()
        self._on_paths_edited()

    def _open_dir(self, path_text: str) -> None:
        path = Path(path_text.strip()) if path_text.strip() else None
        if path is None or not path.is_dir():
            QMessageBox.information(self, "无法打开", "路径为空或目录不存在。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _on_preview_toggled(self, *_args) -> None:
        self._settings.setValue("prefs/preview_3d", self.preview_3d_check.isChecked())
        self._settings.setValue("prefs/preview_icons", self.preview_icons_check.isChecked())
        self._settings.sync()
        self.preview_settings_changed.emit()

    def _on_browser_prefs_changed(self, *_args) -> None:
        self._settings.setValue("prefs/browser_merge_vanilla", self.merge_vanilla_check.isChecked())
        self._settings.setValue("prefs/browser_card_size", str(self.browser_card_size_combo.currentData() or "medium"))
        self._settings.sync()
        self.preview_settings_changed.emit()

    def sync_external_preview_toggles(self, en_3d: bool, en_2d: bool) -> None:
        self.preview_3d_check.blockSignals(True)
        self.preview_icons_check.blockSignals(True)
        self.preview_3d_check.setChecked(en_3d)
        self.preview_icons_check.setChecked(en_2d)
        self.preview_3d_check.blockSignals(False)
        self.preview_icons_check.blockSignals(False)

    def sync_external_browser_prefs(self) -> None:
        self.merge_vanilla_check.blockSignals(True)
        self.browser_card_size_combo.blockSignals(True)
        self.merge_vanilla_check.setChecked(_read_bool_setting(self._settings, "prefs/browser_merge_vanilla", True))
        sz = str(self._settings.value("prefs/browser_card_size", "medium"))
        idx = self.browser_card_size_combo.findData(sz)
        if idx >= 0:
            self.browser_card_size_combo.setCurrentIndex(idx)
        self.merge_vanilla_check.blockSignals(False)
        self.browser_card_size_combo.blockSignals(False)

    def _on_icons_path_edited(self) -> None:
        text = self.icons_path_input.text().strip()
        self._settings.setValue("paths/icons_dir", text)
        self._settings.setValue("manual/icons", text)
        self._settings.sync()
        self._refresh_path_status()
        self.preview_settings_changed.emit()

    def _on_paths_edited(self) -> None:
        self._settings.setValue("paths/unturned_game", self.game_path_input.text().strip())
        self._settings.setValue("paths/unturned_workshop", self.workshop_path_input.text().strip())
        self._settings.sync()
        self._refresh_path_status()
        self.paths_changed.emit()

    def _refresh_path_status(self) -> None:
        gv = validate_game_path(self.game_path_input.text())
        wv = validate_workshop_path(self.workshop_path_input.text())
        iv = validate_icons_path(self.icons_path_input.text())
        self.game_status_label.setText(f"{'✔ ' if gv.valid else 'ℹ '}{gv.message}")
        self.workshop_status_label.setText(f"{'✔ ' if wv.valid else 'ℹ '}{wv.message}")
        self.icons_status_label.setText(f"{'✔ ' if iv.valid else 'ℹ '}{iv.message}")

    # --- Public accessors for other pages ---
    def game_path(self) -> str:
        return self.game_path_input.text().strip()

    def workshop_path(self) -> str:
        return self.workshop_path_input.text().strip()

    def icons_path(self) -> str:
        return self.icons_path_input.text().strip()

    def preview_3d_enabled(self) -> bool:
        return self.preview_3d_check.isChecked()

    def preview_icons_enabled(self) -> bool:
        return self.preview_icons_check.isChecked()

    def _on_auto_update_toggled(self, checked: bool) -> None:
        self._settings.setValue("prefs/auto_check_updates", checked)
        self._settings.sync()

    def set_detected_update_hint(self, info: UpdateInfo) -> None:
        if info.has_update:
            date_part = f"（发布于 {info.published_at}）" if info.published_at else ""
            self.update_status_label.setText(f"检测到新版本：{info.tag_name}{date_part}，可点击“检查新版本”查看详情并前往下载。")
            self.update_status_label.setHidden(False)

    def check_for_updates(self) -> None:
        if self._update_runner.is_running:
            return
        self.check_update_btn.setEnabled(False)
        self.check_update_btn.setText("检查中…")
        self.update_status_label.setText("正在连接 GitHub Releases 检查最新版本…")
        self.update_status_label.setHidden(False)

        def _work(_progress_cb, _cancel_check):
            return check_latest_release(__version__)

        def _done(info: UpdateInfo) -> None:
            self.check_update_btn.setEnabled(True)
            self.check_update_btn.setText("检查新版本")
            if info.has_update:
                date_part = f"（{info.published_at}）" if info.published_at else ""
                self.update_status_label.setText(f"发现新版本：{info.tag_name}{date_part}")
                dialog = UpdateDetailDialog(self, info, self._settings)
                dialog.exec()
            else:
                self.update_status_label.setText(f"当前已是最新版本（v{info.current_version}）")
                QMessageBox.information(
                    self,
                    "检查新版本",
                    f"当前已是最新版本（v{info.current_version}）。",
                )

        def _fail(message: str) -> None:
            self.check_update_btn.setEnabled(True)
            self.check_update_btn.setText("检查新版本")
            self.update_status_label.setText(f"检查失败：{message}")
            show_error_dialog(
                self,
                "检查新版本失败",
                message,
                context={"目标地址": RELEASES_URL},
                tb_text=consume_last_background_traceback(),
                area="UpdateCheck",
                extra_action_text="打开 Release 页面",
                extra_action_url=RELEASES_URL,
            )

        self._update_runner.start(_work, on_finished=_done, on_failed=_fail)

    def export_diagnostics_log(self) -> None:
        default_dir = Path.home() / "Desktop"
        if not default_dir.is_dir():
            default_dir = Path.cwd()
        default_path = str(default_dir / default_export_log_filename("unturned-zh-diagnostics"))
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出软件诊断日志 (.log)",
            default_path,
            "日志文件 (*.log);;文本文件 (*.txt)",
        )
        if not save_path:
            return
        report = build_diagnostic_report(
            title="用户手动导出的软件诊断日志",
            summary="包含软件运行环境、当前路径配置概览与最近运行日志（已自动脱敏本机用户名路径）。",
            context={
                "外观模式": self._theme.mode,
                "游戏本体路径": self.game_path() or "未配置",
                "创意工坊路径": self.workshop_path() or "未配置",
                "图标保存目录": self.icons_path() or "默认",
                "3D 预览开关": self.preview_3d_enabled(),
                "2D 图标开关": self.preview_icons_enabled(),
            },
            include_recent_logs=True,
            sanitize=True,
        )
        try:
            out = export_diagnostic_log(Path(save_path), report)
        except OSError as exc:
            show_error_dialog(self, "导出诊断日志失败", str(exc), exc=exc, area="Settings")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("诊断日志已导出")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"已导出诊断日志至：\n{out}\n\n反馈问题时可直接将该 .log 文件发给开发者。")
        open_btn = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
        box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(out.parent)))

    def wait_for_update_check(self, timeout_ms: int = 5000) -> bool:
        return self._update_runner.wait_until_idle(timeout_ms)

    def auto_scan_enabled(self) -> bool:
        return self.auto_scan_check.isChecked()

    def auto_check_updates_enabled(self) -> bool:
        return self.auto_check_updates_check.isChecked()

    def toast_enabled(self) -> bool:
        return self.toast_check.isChecked()

    def closeEvent(self, event) -> None:
        self._update_runner.stop_and_wait(1500)
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._update_runner.stop_and_wait(1500)
