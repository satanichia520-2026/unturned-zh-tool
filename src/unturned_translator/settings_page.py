"""Settings page: theme/accent personalization, Unturned Steam path config, and About card."""

from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .core.steam import (
    detect_icons_path,
    detect_unturned_paths,
    validate_game_path,
    validate_icons_path,
    validate_workshop_path,
)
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
    FlowLayout,
    ThemeConfig,
    apply_theme,
    load_theme_config,
    make_button,
    make_card,
    save_theme_config,
)

REPO_URL = "https://github.com/satanichia520-2026/unturned-zh-tool"
RELEASES_URL = f"{REPO_URL}/releases"
DEVELOPER_NAME = "satanichia520-2026"


def _read_bool_setting(settings: QSettings, key: str, default: bool) -> bool:
    val = settings.value(key, default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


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
        self._swatch_buttons: dict[str, QPushButton] = {}
        self._shortcut_bindings: dict[str, str] = load_shortcuts(self._settings)
        self._shortcut_edits: dict[str, QKeySequenceEdit] = {}
        self._shortcut_reset_btns: dict[str, QPushButton] = {}
        self._updating_shortcuts = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 18)
        layout.setSpacing(12)

        layout.addWidget(self._build_appearance_card())
        layout.addWidget(self._build_preview_card())
        layout.addWidget(self._build_paths_card())
        layout.addWidget(self._build_shortcuts_card())
        layout.addWidget(self._build_about_card())
        layout.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self._init_paths()
        self._sync_swatch_styles()

    # --- Section 1: Appearance & Personalization ---
    def _build_appearance_card(self) -> QWidget:
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        title = QLabel("外观与个性化")
        title.setObjectName("sectionTitle")
        subtitle = QLabel("实时切换颜色模式、强调色与字号，配置将自动保存并在下次启动生效。")
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)

        # Color mode row
        mode_row = QHBoxLayout()
        mode_row.setSpacing(12)
        self._mode_group = QButtonGroup(self)
        self.light_radio = QRadioButton("浅色模式")
        self.dark_radio = QRadioButton("深色模式")
        self._mode_group.addButton(self.light_radio)
        self._mode_group.addButton(self.dark_radio)
        if self._theme.mode == "dark":
            self.dark_radio.setChecked(True)
        else:
            self.light_radio.setChecked(True)
        self.light_radio.toggled.connect(self._on_mode_toggled)
        mode_row.addWidget(QLabel("颜色模式："))
        mode_row.addWidget(self.light_radio)
        mode_row.addWidget(self.dark_radio)
        mode_row.addStretch(1)

        # Accent swatches row
        accent_wrap = QWidget()
        accent_flow = FlowLayout(accent_wrap, margin=0, h_spacing=8, v_spacing=6)
        accent_flow.addWidget(QLabel("主题强调色："))
        for label, hex_code in ACCENT_PRESETS:
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"切换强调色为 {label} ({hex_code})")
            btn.clicked.connect(lambda _checked=False, c=hex_code: self.set_accent_color(c))
            self._swatch_buttons[hex_code.lower()] = btn
            accent_flow.addWidget(btn)

        self.custom_color_btn = make_button(
            "自定义取色…",
            self._pick_custom_accent,
            variant="subtle",
            tooltip="打开系统取色器选择任意强调色",
        )
        self.accent_hex_label = QLabel(self._theme.accent.upper())
        self.accent_hex_label.setObjectName("mutedHint")
        accent_flow.addWidget(self.custom_color_btn)
        accent_flow.addWidget(self.accent_hex_label)

        # Font size + preferences
        font_row = QHBoxLayout()
        font_row.setSpacing(10)
        self.font_size_combo = QComboBox()
        for label, px in FONT_SIZE_CHOICES:
            self.font_size_combo.addItem(label, px)
        idx = self.font_size_combo.findData(self._theme.font_size)
        self.font_size_combo.setCurrentIndex(idx if idx >= 0 else 1)
        self.font_size_combo.currentIndexChanged.connect(self._on_font_size_changed)
        font_row.addWidget(QLabel("界面字号："))
        font_row.addWidget(self.font_size_combo)
        font_row.addStretch(1)
        font_row.addWidget(make_button("恢复默认外观", self.reset_appearance, variant="subtle"))

        self.auto_scan_check = QCheckBox("选择文件夹后自动在后台开始扫描加载（异步执行，不会卡顿）")
        self.auto_scan_check.setChecked(_read_bool_setting(self._settings, "prefs/auto_scan", True))
        self.auto_scan_check.toggled.connect(self._on_prefs_changed)

        self.toast_check = QCheckBox("保存、导出或切换主题时显示右下角轻量提示气泡")
        self.toast_check.setChecked(_read_bool_setting(self._settings, "prefs/toast_enabled", True))
        self.toast_check.toggled.connect(self._on_prefs_changed)

        vbox.addWidget(title)
        vbox.addWidget(subtitle)
        vbox.addLayout(mode_row)
        vbox.addWidget(accent_wrap)
        vbox.addLayout(font_row)
        vbox.addWidget(self.auto_scan_check)
        vbox.addWidget(self.toast_check)
        return card

    # --- Section 2: Manual Editor & Asset Browser Preview (3D + 2D Icons multi-select) ---
    def _build_preview_card(self) -> QWidget:
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        title = QLabel("物品预览与资产浏览器设置")
        title.setObjectName("sectionTitle")
        subtitle = QLabel(
            "同时作用于「人工汉化」与「资产浏览器」详情页：可自由多选启用 3D 资产模型预览与本地 2D 图片预览，并配置资产浏览器默认选项。"
        )
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)

        self.preview_3d_check = QCheckBox("启用 3D 资产模型预览（自动从 .masterbundle / .unity3d 解析 3D 模型并自动装配枪械默认配件）")
        self.preview_3d_check.setChecked(_read_bool_setting(self._settings, "prefs/preview_3d", True))
        self.preview_3d_check.toggled.connect(self._on_preview_toggled)

        self.preview_icons_check = QCheckBox("启用 2D 图标预览与后台自动流式生成（离屏渲染透明底 2D 图标，按 GUID 命名保存）")
        self.preview_icons_check.setChecked(_read_bool_setting(self._settings, "prefs/preview_icons", True))
        self.preview_icons_check.toggled.connect(self._on_preview_toggled)

        self.merge_vanilla_check = QCheckBox("资产浏览器默认合并游戏本体原版资产（用于解析配方中的原版材料如布料/废铁）")
        self.merge_vanilla_check.setChecked(_read_bool_setting(self._settings, "prefs/browser_merge_vanilla", True))
        self.merge_vanilla_check.toggled.connect(self._on_browser_prefs_changed)

        card_size_row = QHBoxLayout()
        card_size_row.setSpacing(10)
        self.browser_card_size_combo = QComboBox()
        self.browser_card_size_combo.addItem("紧凑 (小卡)", "small")
        self.browser_card_size_combo.addItem("标准 (中卡)", "medium")
        self.browser_card_size_combo.addItem("宽敞 (大卡)", "large")
        saved_sz = str(self._settings.value("prefs/browser_card_size", "medium"))
        sz_idx = self.browser_card_size_combo.findData(saved_sz)
        self.browser_card_size_combo.setCurrentIndex(sz_idx if sz_idx >= 0 else 1)
        self.browser_card_size_combo.currentIndexChanged.connect(self._on_browser_prefs_changed)
        card_size_row.addWidget(QLabel("图鉴默认卡片尺寸："))
        card_size_row.addWidget(self.browser_card_size_combo)
        card_size_row.addStretch(1)

        form = QFormLayout()
        form.setSpacing(8)
        self.icons_path_input = QLineEdit()
        self.icons_path_input.setPlaceholderText(r"默认自动新建在程序同级 Icons 目录（按 GUID 扁平命名，不冲突）")
        self.icons_path_input.textChanged.connect(self._on_icons_path_edited)

        icons_row = QHBoxLayout()
        icons_row.setContentsMargins(0, 0, 0, 0)
        icons_row.setSpacing(6)
        icons_row.addWidget(self.icons_path_input, 1)
        icons_row.addWidget(make_button("选择保存目录…", self._browse_icons_path))
        icons_row.addWidget(make_button("恢复默认", self._reset_icons_path, variant="subtle"))
        icons_row.addWidget(make_button("打开", lambda: self._open_dir(self.icons_path_input.text()), variant="subtle"))
        icons_wrap = QWidget()
        icons_wrap.setLayout(icons_row)

        self.icons_status_label = QLabel("")
        self.icons_status_label.setObjectName("mutedHint")
        self.icons_status_label.setWordWrap(True)

        form.addRow("图标保存目录 (Icons)：", icons_wrap)
        form.addRow("", self.icons_status_label)

        vbox.addWidget(title)
        vbox.addWidget(subtitle)
        vbox.addWidget(self.preview_3d_check)
        vbox.addWidget(self.preview_icons_check)
        vbox.addWidget(self.merge_vanilla_check)
        vbox.addLayout(card_size_row)
        vbox.addLayout(form)
        return card

    # --- Section 3: Unturned Game & Workshop Paths ---
    def _build_paths_card(self) -> QWidget:
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        title = QLabel("Unturned 路径配置")
        title.setObjectName("sectionTitle")
        subtitle = QLabel(
            "自动识别 Steam 安装库中的 Unturned 游戏本体与创意工坊（AppID 304930）路径，也可手动修改，供快速浏览及后续功能调用。"
        )
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)

        form = QFormLayout()
        form.setSpacing(8)

        # Game path
        self.game_path_input = QLineEdit()
        self.game_path_input.setPlaceholderText(r"例如：C:\Program Files (x86)\Steam\steamapps\common\Unturned")
        self.game_path_input.textChanged.connect(self._on_paths_edited)
        game_row = QHBoxLayout()
        game_row.setContentsMargins(0, 0, 0, 0)
        game_row.setSpacing(6)
        game_row.addWidget(self.game_path_input, 1)
        game_row.addWidget(make_button("浏览…", self._browse_game_path))
        game_row.addWidget(make_button("打开", lambda: self._open_dir(self.game_path_input.text()), variant="subtle"))
        game_wrap = QWidget()
        game_wrap.setLayout(game_row)

        self.game_status_label = QLabel("")
        self.game_status_label.setObjectName("mutedHint")
        self.game_status_label.setWordWrap(True)

        # Workshop path
        self.workshop_path_input = QLineEdit()
        self.workshop_path_input.setPlaceholderText(r"例如：C:\Program Files (x86)\Steam\steamapps\workshop\content\304930")
        self.workshop_path_input.textChanged.connect(self._on_paths_edited)
        ws_row = QHBoxLayout()
        ws_row.setContentsMargins(0, 0, 0, 0)
        ws_row.setSpacing(6)
        ws_row.addWidget(self.workshop_path_input, 1)
        ws_row.addWidget(make_button("浏览…", self._browse_workshop_path))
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
        actions.addWidget(make_button("一键自动识别", lambda: self.auto_detect_paths(notify=True), variant="primary"))
        actions.addWidget(make_button("清空路径", self._clear_paths, variant="subtle"))
        actions.addStretch(1)

        vbox.addWidget(title)
        vbox.addWidget(subtitle)
        vbox.addLayout(form)
        vbox.addLayout(actions)
        return card

    # --- Section 4: Customizable Keyboard Shortcuts ---
    def _build_shortcuts_card(self) -> QWidget:
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(10)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        title = QLabel("快捷键设置")
        title.setObjectName("sectionTitle")
        reset_all_btn = make_button(
            "恢复全部默认",
            self.reset_shortcuts,
            variant="subtle",
            tooltip="将全部快捷键恢复为出厂默认组合",
        )
        head_row.addWidget(title)
        head_row.addStretch(1)
        head_row.addWidget(reset_all_btn)

        subtitle = QLabel(
            "点击右侧按键框并按下组合键即可修改，修改后立即生效并自动保存；点击“清除”可禁用该快捷键。"
        )
        subtitle.setObjectName("mutedHint")
        subtitle.setWordWrap(True)

        vbox.addLayout(head_row)
        vbox.addWidget(subtitle)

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
            grid.setVerticalSpacing(6)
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
                clear_btn.setFixedWidth(54)

                reset_btn = make_button(
                    "默认",
                    lambda _c=False, aid=spec.action_id: self.set_shortcut(aid, SPEC_BY_ID[aid].default_key),
                    variant="subtle",
                    tooltip=f"恢复默认快捷键：{spec.default_key}",
                )
                reset_btn.setFixedWidth(54)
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

        return card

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

    # --- Section 5: About Tool ---
    def _build_about_card(self) -> QWidget:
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
            "Excel 导出回导、纯汉化覆盖包打包、人工逐项汉化、新旧版本对照迁移以及 GPS/纸质地图地名离线汉化于一体。"
        )
        desc.setWordWrap(True)

        hero_layout.addLayout(head_row)
        hero_layout.addWidget(desc)

        info = QFormLayout()
        info.setSpacing(6)
        info.addRow("开发者：", QLabel(DEVELOPER_NAME))
        info.addRow("开源协议：", QLabel("GNU General Public License v3.0（基于 PySide6 / Qt for Python 构建）"))

        repo_link = QLabel(f'<a href="{REPO_URL}">{REPO_URL}</a>')
        repo_link.setOpenExternalLinks(True)
        info.addRow("GitHub 仓库：", repo_link)

        link_buttons = QHBoxLayout()
        link_buttons.setSpacing(8)
        link_buttons.addWidget(
            make_button(
                "打开 GitHub 仓库",
                lambda: QDesktopServices.openUrl(QUrl(REPO_URL)),
                variant="primary",
            )
        )
        link_buttons.addWidget(
            make_button(
                "查看 Release 版本发布",
                lambda: QDesktopServices.openUrl(QUrl(RELEASES_URL)),
            )
        )
        link_buttons.addStretch(1)

        vbox.addWidget(hero)
        vbox.addLayout(info)
        vbox.addLayout(link_buttons)
        return card

    # --- Appearance logic ---
    def _sync_swatch_styles(self) -> None:
        active = self._theme.accent.lower()
        for hex_code, btn in self._swatch_buttons.items():
            selected = hex_code == active
            border = "2px solid #ffffff" if selected and self._theme.mode == "dark" else (
                "2px solid #0f172a" if selected else f"1px solid {hex_code}"
            )
            btn.setStyleSheet(
                f"QPushButton {{ background: {hex_code}; color: #ffffff; border: {border}; "
                f"border-radius: 7px; padding: 5px 11px; font-weight: {'700' if selected else '500'}; }}"
            )
        self.accent_hex_label.setText(self._theme.accent.upper())

    def _apply_and_persist_theme(self, new_config: ThemeConfig, *, toast: str = "") -> None:
        self._theme = new_config.normalized()
        save_theme_config(self._settings, self._theme)
        apply_theme(self._theme)
        self._sync_swatch_styles()
        self.theme_changed.emit()
        if toast:
            self.notify_requested.emit(toast, "info")

    def _on_mode_toggled(self, checked_light: bool) -> None:
        mode = "light" if checked_light else "dark"
        if mode == self._theme.mode:
            return
        label = "浅色模式" if mode == "light" else "深色模式"
        self._apply_and_persist_theme(
            ThemeConfig(mode=mode, accent=self._theme.accent, font_size=self._theme.font_size),
            toast=f"已切换为{label}",
        )

    def set_accent_color(self, hex_code: str) -> None:
        color = QColor(hex_code)
        if not color.isValid():
            return
        self._apply_and_persist_theme(
            ThemeConfig(mode=self._theme.mode, accent=color.name(), font_size=self._theme.font_size),
            toast=f"主题强调色已更新为 {color.name().upper()}",
        )

    def _pick_custom_accent(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._theme.accent), self, "选择自定义主题强调色")
        if chosen.isValid():
            self.set_accent_color(chosen.name())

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
        self.light_radio.blockSignals(True)
        self.dark_radio.blockSignals(True)
        self.font_size_combo.blockSignals(True)
        self.light_radio.setChecked(True)
        self.font_size_combo.setCurrentIndex(self.font_size_combo.findData(default.font_size))
        self.light_radio.blockSignals(False)
        self.dark_radio.blockSignals(False)
        self.font_size_combo.blockSignals(False)
        self._apply_and_persist_theme(default, toast="已恢复默认外观主题")

    def _on_prefs_changed(self) -> None:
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

    def _on_preview_toggled(self) -> None:
        self._settings.setValue("prefs/preview_3d", self.preview_3d_check.isChecked())
        self._settings.setValue("prefs/preview_icons", self.preview_icons_check.isChecked())
        self._settings.sync()
        self.preview_settings_changed.emit()

    def _on_browser_prefs_changed(self) -> None:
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

    def auto_scan_enabled(self) -> bool:
        return self.auto_scan_check.isChecked()

    def toast_enabled(self) -> bool:
        return self.toast_check.isChecked()
