"""Slide-up bottom sheet overlay for rich Unturned asset inspection (3D/2D, attributes, crafting tree, DAT, refs)."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTableWidgetItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    RadioButton,
    TableWidget,
    TogglePushButton,
    TransparentToolButton,
    TreeWidget,
)

from .async_worker import BackgroundTaskRunner
from .core.assets import (
    RARITY_LABELS,
    AssetCatalog,
    AssetRecord,
    BlueprintSpec,
    CraftingTreeNode,
    structured_attributes,
    unturned_richtext_to_html,
)
from .core.icons import detect_icon_category, find_icon_for_asset, icon_save_path, normalize_guid
from .core.unity_assets import resolve_asset_preview
from .icon_renderer import get_shared_icon_renderer, prepare_icon_render
from .manual_page import ImagePreview
from .model_viewer import Model3DPreviewPanel
from .ui_style import FlowLayout, disable_smooth_scroll, is_dark_mode, make_button, make_card, theme_brush


class AssetDetailSheet(QWidget):
    """Animated bottom-sheet overlay displaying complete asset details with history navigation."""

    open_in_manual_requested = Signal(Path)
    icon_generated = Signal(str, Path)
    record_localization_updated = Signal(object)
    notify_requested = Signal(str, str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._catalog: AssetCatalog | None = None
        self._record: AssetRecord | None = None
        self._history: list[str] = []
        self._history_index = -1
        self._expanded = False
        self._is_open = False
        self._closing = False

        self._preview_3d_enabled = True
        self._preview_icons_enabled = True
        self._preferred_preview_tab = "3d"
        self._icon_lookup: dict[int, Path] = {}
        self._icon_by_cat: dict[tuple[str, int], Path] = {}
        self._icon_by_guid: dict[str, Path] = {}
        self._icons_root: Path | None = None
        self._game_root: Path | None = None
        self._workshop_root: Path | None = None

        self._asset_runner = BackgroundTaskRunner(self)
        self._asset_req_seq = 0
        self._tab_dirty: list[bool] = [True, True, True, True]
        self._pix_cache: OrderedDict[Path, QPixmap] = OrderedDict()
        self._pending_3d_launch = None
        self._preview_debounce = QTimer(self)
        self._preview_debounce.setSingleShot(True)
        self._preview_debounce.timeout.connect(self._fire_pending_3d_launch)

        # Sheet panel that slides vertically inside this full-parent overlay
        self.sheet = QFrame(self)
        self.sheet.setObjectName("card")
        sheet_layout = QVBoxLayout(self.sheet)
        sheet_layout.setContentsMargins(0, 0, 0, 0)
        sheet_layout.setSpacing(0)

        # Top rarity stripe
        self.rarity_bar = QFrame()
        self.rarity_bar.setFixedHeight(5)
        sheet_layout.addWidget(self.rarity_bar)

        inner = QWidget()
        inner_layout = QVBoxLayout(inner)
        inner_layout.setContentsMargins(14, 10, 14, 12)
        inner_layout.setSpacing(10)
        sheet_layout.addWidget(inner, 1)

        # Header row: Back/Forward + Title + Badges + Expand + Close
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        self.back_btn = TransparentToolButton(FluentIcon.LEFT_ARROW, self)
        self.back_btn.setToolTip("返回上一个查看的资产")
        self.back_btn.clicked.connect(self._go_back)
        self.forward_btn = TransparentToolButton(FluentIcon.RIGHT_ARROW, self)
        self.forward_btn.setToolTip("前进到下一个资产")
        self.forward_btn.clicked.connect(self._go_forward)

        self.title_label = QLabel("资产详情")
        self.title_label.setObjectName("heroTitle")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("mutedHint")

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)

        self.id_badge = QLabel("")
        self.id_badge.setObjectName("accentBadge")
        self.type_badge = QLabel("")
        self.type_badge.setObjectName("statusPill")
        self.origin_badge = QLabel("")
        self.origin_badge.setObjectName("statusPill")

        self.expand_btn = make_button("展开", self._toggle_expand, variant="subtle", tooltip="切换半屏 / 全屏高度")
        self.close_btn = make_button("关闭", self.slide_close, variant="subtle", icon=FluentIcon.CLOSE, tooltip="收起详情面板 (Esc)")

        header_row.addWidget(self.back_btn)
        header_row.addWidget(self.forward_btn)
        header_row.addLayout(title_col, 1)
        header_row.addWidget(self.id_badge)
        header_row.addWidget(self.type_badge)
        header_row.addWidget(self.origin_badge)
        header_row.addWidget(self.expand_btn)
        header_row.addWidget(self.close_btn)
        inner_layout.addLayout(header_row)

        # Body splitter: Left (Preview + Description + Actions) | Right (4 structured tabs)
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.body_splitter.setChildrenCollapsible(False)

        # --- Left Pane ---
        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(8)

        # Preview card
        self.preview_card = make_card()
        pv_layout = QVBoxLayout(self.preview_card)
        pv_layout.setContentsMargins(10, 8, 10, 8)
        pv_layout.setSpacing(6)

        pv_head = QHBoxLayout()
        pv_head.setContentsMargins(0, 0, 0, 0)
        pv_head.setSpacing(6)
        self.preview_title = QLabel("外观预览")
        self.preview_title.setObjectName("sectionTitle")
        self.btn_3d = TogglePushButton("3D 模型")
        self.btn_3d.setChecked(True)
        self.btn_3d.clicked.connect(lambda: self._switch_preview("3d"))
        self.btn_2d = TogglePushButton("2D 图片")
        self.btn_2d.clicked.connect(lambda: self._switch_preview("2d"))
        pv_head.addWidget(self.preview_title, 1)
        pv_head.addWidget(self.btn_3d)
        pv_head.addWidget(self.btn_2d)

        self.model_viewer = Model3DPreviewPanel(self)
        self.image_preview = ImagePreview()
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.model_viewer)  # 0
        self.preview_stack.addWidget(self.image_preview)  # 1

        pv_layout.addLayout(pv_head)
        pv_layout.addWidget(self.preview_stack, 1)
        left_layout.addWidget(self.preview_card, 3)

        # Description card
        desc_card = make_card()
        desc_layout = QVBoxLayout(desc_card)
        desc_layout.setContentsMargins(10, 8, 10, 8)
        desc_layout.setSpacing(6)
        desc_head = QHBoxLayout()
        desc_head.setContentsMargins(0, 0, 0, 0)
        desc_title = QLabel("物品描述")
        desc_title.setObjectName("sectionTitle")
        self._desc_lang_group = QButtonGroup(self)
        self.desc_zh_radio = RadioButton("中文")
        self.desc_en_radio = RadioButton("英文")
        self._desc_lang_group.addButton(self.desc_zh_radio)
        self._desc_lang_group.addButton(self.desc_en_radio)
        self.desc_zh_radio.setChecked(True)
        self.desc_zh_radio.toggled.connect(self._render_description)
        desc_head.addWidget(desc_title, 1)
        desc_head.addWidget(self.desc_zh_radio)
        desc_head.addWidget(self.desc_en_radio)

        self.desc_label = QLabel("")
        self.desc_label.setWordWrap(True)
        self.desc_label.setTextFormat(Qt.TextFormat.RichText)
        self.desc_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.desc_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        desc_scroll = QScrollArea()
        desc_scroll.setWidgetResizable(True)
        desc_scroll.setWidget(self.desc_label)
        desc_scroll.setMinimumHeight(72)

        desc_layout.addLayout(desc_head)
        desc_layout.addWidget(desc_scroll, 1)
        left_layout.addWidget(desc_card, 2)

        # Quick action buttons (2x2 grid avoids FlowLayout vertical clipping at narrow widths)
        act_wrap = QWidget()
        act_grid = QGridLayout(act_wrap)
        act_grid.setContentsMargins(0, 0, 0, 0)
        act_grid.setHorizontalSpacing(6)
        act_grid.setVerticalSpacing(6)
        self.copy_id_btn = make_button("复制 ID", self._copy_id, variant="subtle", icon=FluentIcon.COPY)
        self.copy_guid_btn = make_button("复制 GUID", self._copy_guid, variant="subtle", icon=FluentIcon.COPY)
        self.open_dir_btn = make_button("打开目录", self._open_folder, variant="subtle", icon=FluentIcon.FOLDER)
        self.edit_manual_btn = make_button(
            "在人工汉化中编辑",
            self._open_in_manual,
            variant="primary",
            icon=FluentIcon.EDIT,
            tooltip="直接跳转到“人工汉化”页编辑此资产的中文译文",
        )
        act_grid.addWidget(self.edit_manual_btn, 0, 0)
        act_grid.addWidget(self.open_dir_btn, 0, 1)
        act_grid.addWidget(self.copy_id_btn, 1, 0)
        act_grid.addWidget(self.copy_guid_btn, 1, 1)
        left_layout.addWidget(act_wrap)

        # --- Right Pane: 4 Sub-tabs (lazy-populated on tab switch for instant <5ms clicks) ---
        self.detail_tabs = QTabWidget()

        # Tab 1: Structured Attributes (single reusable TableWidget -> zero widget churn per click)
        attr_tab = QWidget()
        attr_tab_layout = QVBoxLayout(attr_tab)
        attr_tab_layout.setContentsMargins(6, 6, 6, 6)
        attr_tab_layout.setSpacing(0)
        self.attr_table = TableWidget()
        self.attr_table.setColumnCount(2)
        self.attr_table.setBorderVisible(True)
        self.attr_table.setBorderRadius(8)
        disable_smooth_scroll(self.attr_table)
        self.attr_table.setHorizontalHeaderLabels(("属性", "数值"))
        self.attr_table.verticalHeader().setVisible(False)
        self.attr_table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.attr_table.setSelectionMode(TableWidget.SelectionMode.NoSelection)
        self.attr_table.setAlternatingRowColors(False)
        ah = self.attr_table.horizontalHeader()
        ah.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.attr_table.setColumnWidth(0, 178)
        ah.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        attr_tab_layout.addWidget(self.attr_table, 1)
        self.detail_tabs.addTab(attr_tab, "详细属性")

        # Tab 2: Recipes & Crafting Tree
        self.recipe_scroll = QScrollArea()
        self.recipe_scroll.setWidgetResizable(True)
        self.recipe_container = QWidget()
        self.recipe_layout = QVBoxLayout(self.recipe_container)
        self.recipe_layout.setContentsMargins(6, 6, 6, 6)
        self.recipe_layout.setSpacing(10)
        self.recipe_scroll.setWidget(self.recipe_container)
        self.detail_tabs.addTab(self.recipe_scroll, "合成与配方树")

        # Tab 3: Raw DAT
        raw_tab = QWidget()
        raw_layout = QVBoxLayout(raw_tab)
        raw_layout.setContentsMargins(6, 6, 6, 6)
        raw_layout.setSpacing(6)
        raw_bar = QHBoxLayout()
        self._raw_group = QButtonGroup(self)
        self.raw_asset_radio = RadioButton("资产 .dat")
        self.raw_en_radio = RadioButton("English.dat")
        self.raw_zh_radio = RadioButton("Schinese.dat")
        self.raw_text = QPlainTextEdit()
        self.raw_text.setReadOnly(True)
        for r in (self.raw_asset_radio, self.raw_en_radio, self.raw_zh_radio):
            self._raw_group.addButton(r)
            raw_bar.addWidget(r)
        self.raw_asset_radio.setChecked(True)
        for r in (self.raw_asset_radio, self.raw_en_radio, self.raw_zh_radio):
            r.toggled.connect(self._render_raw_dat)
        raw_bar.addStretch(1)
        raw_bar.addWidget(make_button("复制全文", self._copy_raw_dat, variant="subtle", icon=FluentIcon.COPY))
        raw_layout.addLayout(raw_bar)
        raw_layout.addWidget(self.raw_text, 1)
        self.detail_tabs.addTab(raw_tab, "原始 DAT")

        # Tab 4: Reverse References (Spawns / Vendors / Quests)
        ref_tab = QWidget()
        ref_layout = QVBoxLayout(ref_tab)
        ref_layout.setContentsMargins(6, 6, 6, 6)
        ref_layout.setSpacing(6)
        self.ref_hint = QLabel("显示引用了当前资产的刷新表、NPC 商店与任务（双击条目可直接跳转查看）：")
        self.ref_hint.setObjectName("mutedHint")
        self.ref_table = TableWidget()
        self.ref_table.setColumnCount(3)
        self.ref_table.setBorderVisible(True)
        self.ref_table.setBorderRadius(8)
        disable_smooth_scroll(self.ref_table)
        self.ref_table.setHorizontalHeaderLabels(("来源类型", "引用资产名称", "关联说明"))
        self.ref_table.verticalHeader().setVisible(False)
        self.ref_table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.ref_table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.ref_table.setAlternatingRowColors(False)
        rh = self.ref_table.horizontalHeader()
        rh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.ref_table.setColumnWidth(0, 110)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.ref_table.cellDoubleClicked.connect(self._on_ref_double_clicked)
        ref_layout.addWidget(self.ref_hint)
        ref_layout.addWidget(self.ref_table, 1)
        self.detail_tabs.addTab(ref_tab, "关联引用")
        self.detail_tabs.currentChanged.connect(self._ensure_tab_populated)

        self.body_splitter.addWidget(left_pane)
        self.body_splitter.addWidget(self.detail_tabs)
        self.body_splitter.setStretchFactor(0, 4)
        self.body_splitter.setStretchFactor(1, 7)
        self.body_splitter.setSizes([340, 620])
        inner_layout.addWidget(self.body_splitter, 1)

        # Slide animation (snappy 150ms; 3D upload deferred until slide finishes to avoid OpenGL DWM stutter)
        self._anim = QPropertyAnimation(self.sheet, b"geometry", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_anim_finished)

        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.activated.connect(self.slide_close)
        self.hide()

    # --- Public API ---
    def configure_preview(
        self,
        *,
        enable_3d: bool,
        enable_icons: bool,
        icon_lookup: dict[int, Path],
        game_root: Path | None,
        icon_by_cat: dict[tuple[str, int], Path] | None = None,
        icon_by_guid: dict[str, Path] | None = None,
        icons_root: Path | None = None,
        workshop_root: Path | None = None,
    ) -> None:
        self._preview_3d_enabled = enable_3d
        self._preview_icons_enabled = enable_icons
        self._icon_lookup = icon_lookup
        self._icon_by_cat = icon_by_cat if icon_by_cat is not None else {}
        self._icon_by_guid = icon_by_guid if icon_by_guid is not None else {}
        self._icons_root = icons_root
        self._game_root = game_root
        self._workshop_root = workshop_root
        self._apply_preview_visibility()
        if self._is_open and self._record is not None:
            self._load_preview_for(self._record)

    def refresh_theme(self) -> None:
        self.model_viewer.refresh_theme()
        self._tab_dirty[0] = True
        if self._is_open and self._record is not None and self.detail_tabs.currentIndex() == 0:
            self._ensure_tab_populated(0)
        self.update()

    def open_asset(self, catalog: AssetCatalog, record: AssetRecord, *, push_history: bool = True) -> None:
        self._catalog = catalog
        fresh = catalog.refresh_record_localization(record.key)
        if fresh is not None and fresh != record:
            record = fresh
            self.record_localization_updated.emit(fresh)
        if push_history:
            if self._history_index < len(self._history) - 1:
                self._history = self._history[: self._history_index + 1]
            if not self._history or self._history[-1] != record.key:
                self._history.append(record.key)
            self._history_index = len(self._history) - 1
        self._show_record(record)
        self.slide_open()

    def refresh_active_localization(self, updated_records: list[AssetRecord] | None = None) -> None:
        """Sync title, description, recipes, and raw DAT immediately when Schinese/English changes on disk."""
        if self._catalog is None or self._record is None:
            return
        cur_key = self._record.key
        fresh: AssetRecord | None = None
        if updated_records is not None:
            for r in updated_records:
                if r.key == cur_key:
                    fresh = r
                    break
            if fresh is None:
                # Even if another item was edited, its display name in recipes/references may have changed
                self._tab_dirty[1] = True
                self._tab_dirty[3] = True
                if self._is_open:
                    self._ensure_tab_populated(self.detail_tabs.currentIndex())
                return
        else:
            prev = self._record
            fresh = self._catalog.refresh_record_localization(cur_key)
            if fresh is None or fresh == prev:
                self._tab_dirty[2] = True
                if self._is_open and self.detail_tabs.currentIndex() == 2:
                    self._render_raw_dat()
                return
            self.record_localization_updated.emit(fresh)

        self._record = fresh
        self._refresh_header_and_description(fresh)
        self._update_tab_badges(fresh)
        self._tab_dirty = [True, True, True, True]
        if self._is_open:
            self._ensure_tab_populated(self.detail_tabs.currentIndex())

    def sync_geometry_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        if self._is_open and not self._closing and self._anim.state() != QPropertyAnimation.State.Running:
            self.sheet.setGeometry(self._target_sheet_rect())

    def _target_sheet_rect(self) -> QRect:
        w = self.width()
        h = self.height()
        ratio = 0.95 if self._expanded else 0.80
        sheet_h = max(360, int(h * ratio))
        margin_x = 12 if w > 820 else 4
        return QRect(margin_x, h - sheet_h, max(300, w - margin_x * 2), sheet_h)

    def _hidden_sheet_rect(self) -> QRect:
        target = self._target_sheet_rect()
        return QRect(target.x(), self.height() + 8, target.width(), target.height())

    def slide_open(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._closing = False
        already_open = self._is_open and self.isVisible()
        self._is_open = True
        self.raise_()
        self.show()
        target = self._target_sheet_rect()
        if already_open:
            self.sheet.setGeometry(target)
            return
        self._anim.stop()
        self.sheet.setGeometry(self._hidden_sheet_rect())
        self._anim.setStartValue(self._hidden_sheet_rect())
        self._anim.setEndValue(target)
        self._anim.start()

    def slide_close(self) -> None:
        if not self._is_open:
            return
        self._preview_debounce.stop()
        self._pending_3d_launch = None
        self._asset_req_seq += 1
        self._closing = True
        self._anim.stop()
        self._anim.setStartValue(self.sheet.geometry())
        self._anim.setEndValue(self._hidden_sheet_rect())
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._closing:
            self._closing = False
            self._is_open = False
            self.hide()
            self.model_viewer.show_message("未加载 3D 资产")
        elif self._pending_3d_launch is not None and not self._preview_debounce.isActive():
            self._fire_pending_3d_launch()

    def _toggle_expand(self) -> None:
        self._expanded = not self._expanded
        self.expand_btn.setText("还原" if self._expanded else "展开")
        self._anim.stop()
        self._anim.setStartValue(self.sheet.geometry())
        self._anim.setEndValue(self._target_sheet_rect())
        self._anim.start()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        alpha = 140 if is_dark_mode() else 95
        painter.fillRect(self.rect(), QColor(10, 15, 28, alpha))

    def mousePressEvent(self, event) -> None:
        if not self.sheet.geometry().contains(event.position().toPoint()):
            self.slide_close()
            event.accept()
            return
        super().mousePressEvent(event)

    def stop_workers(self) -> None:
        self._preview_debounce.stop()
        self._pending_3d_launch = None
        self._asset_runner.stop_and_wait(2000)

    # --- History navigation ---
    def _update_nav_buttons(self) -> None:
        self.back_btn.setEnabled(self._history_index > 0)
        self.forward_btn.setEnabled(0 <= self._history_index < len(self._history) - 1)

    def _go_back(self) -> None:
        if self._catalog is None or self._history_index <= 0:
            return
        self._history_index -= 1
        key = self._history[self._history_index]
        prev = self._catalog.by_key.get(key)
        rec = self._catalog.refresh_record_localization(key)
        if rec is not None:
            if prev is not None and rec != prev:
                self.record_localization_updated.emit(rec)
            self._show_record(rec)

    def _go_forward(self) -> None:
        if self._catalog is None or self._history_index >= len(self._history) - 1:
            return
        self._history_index += 1
        key = self._history[self._history_index]
        prev = self._catalog.by_key.get(key)
        rec = self._catalog.refresh_record_localization(key)
        if rec is not None:
            if prev is not None and rec != prev:
                self.record_localization_updated.emit(rec)
            self._show_record(rec)

    def _jump_to_key(self, asset_key: str) -> None:
        if self._catalog is None:
            return
        rec = self._catalog.by_key.get(asset_key)
        if rec is not None:
            self.open_asset(self._catalog, rec, push_history=True)

    def _jump_to_item_ref(self, item_id: int | None, item_guid: str | None = None) -> None:
        if self._catalog is None:
            return
        rec = self._catalog.resolve_item(item_id, item_guid)
        if rec is not None:
            self.open_asset(self._catalog, rec, push_history=True)
        else:
            self.notify_requested.emit(
                f"当前索引中未找到该物品（ID: {item_id or item_guid}），可尝试开启“合并游戏本体原版资产”",
                "warning",
            )

    def _refresh_header_and_description(self, rec: AssetRecord) -> None:
        self.rarity_bar.setStyleSheet(f"background: {rec.rarity_color}; border-top-left-radius: 9px; border-top-right-radius: 9px;")
        self.title_label.setText(rec.display_name)
        sub_parts: list[str] = []
        if rec.chinese_name and rec.english_name and rec.chinese_name != rec.english_name:
            sub_parts.append(rec.english_name)
        if rec.rarity:
            sub_parts.append(RARITY_LABELS.get(rec.rarity, rec.rarity))
        if rec.size_x and rec.size_y:
            sub_parts.append(f"占格 {rec.size_x}×{rec.size_y}")
        sub_parts.append(rec.relative_path.as_posix())
        self.subtitle_label.setText("  ·  ".join(sub_parts))

        self.id_badge.setText(f"ID {rec.asset_id}" if rec.asset_id is not None else "无数字 ID")
        self.type_badge.setText(rec.type_label)
        self.origin_badge.setText("游戏原版" if rec.origin == "vanilla" else (rec.source_label or "当前模组"))

        self.copy_id_btn.setEnabled(rec.asset_id is not None)
        self.copy_guid_btn.setEnabled(bool(rec.guid))
        self.edit_manual_btn.setEnabled(rec.english_dat is not None and rec.english_dat.is_file())

        # Description language default
        self.desc_zh_radio.blockSignals(True)
        self.desc_en_radio.blockSignals(True)
        if rec.chinese_desc:
            self.desc_zh_radio.setChecked(True)
        else:
            self.desc_en_radio.setChecked(True)
        self.desc_zh_radio.setEnabled(bool(rec.chinese_desc))
        self.desc_en_radio.setEnabled(bool(rec.english_desc))
        self.desc_zh_radio.blockSignals(False)
        self.desc_en_radio.blockSignals(False)
        self._render_description()

    def _update_tab_badges(self, rec: AssetRecord) -> None:
        catalog = self._catalog
        if catalog is None:
            self.detail_tabs.setTabText(1, "合成与配方树")
            self.detail_tabs.setTabText(3, "关联引用")
            return
        ext_cnt = sum(1 for owner, _bp in catalog.craft_producers.get(rec.key, []) if owner.key != rec.key)
        bp_count = len(rec.blueprints) + ext_cnt
        used_cnt = len(catalog.used_in_blueprints.get(rec.key, []))
        if bp_count and used_cnt:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({bp_count}配方/{used_cnt}用途)")
        elif bp_count:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({bp_count})")
        elif used_cnt:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({used_cnt}用途)")
        else:
            self.detail_tabs.setTabText(1, "合成与配方树")
        refs_cnt = len(catalog.references_to.get(rec.key, []))
        self.detail_tabs.setTabText(3, f"关联引用 ({refs_cnt})" if refs_cnt else "关联引用")

    def _ensure_tab_populated(self, index: int) -> None:
        rec = self._record
        if rec is None or not (0 <= index < len(self._tab_dirty)):
            return
        if not self._tab_dirty[index]:
            return
        self._tab_dirty[index] = False
        if index == 0:
            self._populate_attributes(rec)
        elif index == 1:
            self._populate_recipes(rec)
        elif index == 2:
            self._render_raw_dat()
        elif index == 3:
            self._populate_references(rec)

    # --- Record rendering ---
    def _show_record(self, rec: AssetRecord) -> None:
        self._record = rec
        self._update_nav_buttons()
        self._refresh_header_and_description(rec)
        self._update_tab_badges(rec)

        # Update raw DAT radio availability cheaply so toggling works immediately even before tab 2 is focused
        self.raw_en_radio.setEnabled(rec.english_dat is not None and rec.english_dat.is_file())
        self.raw_zh_radio.setEnabled(rec.schinese_dat is not None and rec.schinese_dat.is_file())

        self._apply_preview_visibility()
        self._load_preview_for(rec)
        self._tab_dirty = [True, True, True, True]
        self._ensure_tab_populated(self.detail_tabs.currentIndex())

    def _apply_preview_visibility(self) -> None:
        en_3d = self._preview_3d_enabled
        en_2d = self._preview_icons_enabled
        if not en_3d and not en_2d:
            self.preview_card.setHidden(True)
            return
        self.preview_card.setHidden(False)
        both = en_3d and en_2d
        self.btn_3d.setHidden(not both)
        self.btn_2d.setHidden(not both)
        if both:
            self.preview_stack.setCurrentIndex(1 if self._preferred_preview_tab == "2d" else 0)
            self._update_preview_btns()
        elif en_3d:
            self.preview_stack.setCurrentIndex(0)
        else:
            self.preview_stack.setCurrentIndex(1)

    def _switch_preview(self, tab: str) -> None:
        self._preferred_preview_tab = "2d" if tab == "2d" else "3d"
        self.preview_stack.setCurrentIndex(1 if self._preferred_preview_tab == "2d" else 0)
        self._update_preview_btns()

    def _update_preview_btns(self) -> None:
        is_3d = self.preview_stack.currentIndex() == 0
        self.btn_3d.setChecked(is_3d)
        self.btn_2d.setChecked(not is_3d)

    def _resolve_attachment_from_catalog(self, slot: str, ref: str) -> Path | None:
        cat = self._catalog
        if cat is None:
            return None
        rec = cat.resolve_item(int(ref), None) if ref.isdigit() else cat.resolve_item(None, ref)
        if rec is not None and rec.folder.is_dir():
            return rec.folder
        return None

    def _fire_pending_3d_launch(self) -> None:
        fn = self._pending_3d_launch
        self._pending_3d_launch = None
        if fn is not None and self._is_open and not self._closing:
            fn()

    def _get_cached_pixmap(self, path: Path) -> QPixmap:
        cached = self._pix_cache.get(path)
        if cached is not None:
            self._pix_cache.move_to_end(path)
            return cached
        pix = QPixmap(str(path))
        if not pix.isNull():
            self._pix_cache[path] = pix
            while len(self._pix_cache) > 64:
                self._pix_cache.popitem(last=False)
        return pix

    def _load_preview_for(self, rec: AssetRecord) -> None:
        category = detect_icon_category(
            rec.folder,
            game_root=self._game_root,
            workshop_root=self._workshop_root,
            origin=rec.origin,
        )

        # 2D Icons (check flat GUID save directory first, then legacy fallback)
        self.image_preview.set_source_pixmap(QPixmap())
        self.image_preview.setToolTip("")
        found_2d = False
        if self._preview_icons_enabled:
            icon_path: Path | None = None
            if self._icons_root is not None:
                icon_path = find_icon_for_asset(
                    self._icons_root,
                    asset_guid=rec.guid,
                    category=category,
                    asset_folder_name=rec.folder.name,
                    asset_id=rec.asset_id,
                    asset_path=rec.folder,
                    by_guid=self._icon_by_guid,
                    by_cat=self._icon_by_cat,
                    flat=self._icon_lookup,
                )
            elif rec.asset_id is not None:
                icon_path = self._icon_lookup.get(rec.asset_id)
            if icon_path and icon_path.is_file():
                pix = self._get_cached_pixmap(icon_path)
                if not pix.isNull():
                    self.image_preview.set_source_pixmap(pix)
                    self.image_preview.setToolTip(str(icon_path))
                    found_2d = True

        # 3D Asset async (debounced so rapid clicking across assets never queues wasted extractions/GL uploads)
        self._preview_debounce.stop()
        self._pending_3d_launch = None
        self._asset_req_seq += 1
        req_id = self._asset_req_seq
        need_render_2d = self._preview_icons_enabled and not found_2d and self._icons_root is not None
        if not self._preview_3d_enabled and not need_render_2d:
            self.model_viewer.show_message("已在设置中关闭 3D 模型预览")
            return

        anchor = rec.english_dat or rec.source_dat
        game_root = self._game_root
        icons_root = self._icons_root
        resolver = self._resolve_attachment_from_catalog
        if self._preview_3d_enabled:
            self.model_viewer.show_loading("正在加载 3D 资产…")
        else:
            self.model_viewer.show_message("已在设置中关闭 3D 模型预览")

        def _launch() -> None:
            if req_id != self._asset_req_seq or not self._is_open or self._closing:
                return

            def _work(_cb, _cancel):
                data = resolve_asset_preview(anchor, game_root=game_root, attachment_resolver=resolver)
                prepared = prepare_icon_render(data) if (need_render_2d and data is not None) else None
                return data, prepared

            def _done(payload) -> None:
                if req_id != self._asset_req_seq:
                    return
                data, prepared = payload
                if self._preview_3d_enabled:
                    self.model_viewer.set_asset(data)
                if need_render_2d and prepared is not None and icons_root is not None:
                    dest = icon_save_path(
                        icons_root,
                        asset_guid=rec.guid,
                        asset_folder_name=rec.folder.name,
                        asset_id=rec.asset_id,
                        asset_path=rec.folder,
                        category=category,
                    )
                    img = get_shared_icon_renderer().render_prepared_and_queue_save(prepared, dest)
                    if img is not None and not img.isNull():
                        pix = QPixmap.fromImage(img)
                        if not pix.isNull():
                            self._pix_cache[dest] = pix
                            self.image_preview.set_source_pixmap(pix)
                            self.image_preview.setToolTip(f"{dest}（离线自动生成）")
                        norm_guid = normalize_guid(rec.guid)
                        if norm_guid:
                            self._icon_by_guid[norm_guid] = dest
                        if rec.asset_id is not None and rec.asset_id > 0:
                            self._icon_by_cat[(category, rec.asset_id)] = dest
                        self.icon_generated.emit(rec.key, dest)

            def _fail(msg: str) -> None:
                if req_id != self._asset_req_seq:
                    return
                if self._preview_3d_enabled:
                    self.model_viewer.show_message(f"3D 资产加载失败：{msg}")

            if not self._asset_runner.start(_work, on_finished=_done, on_failed=_fail):
                QTimer.singleShot(100, _launch)

        self._pending_3d_launch = _launch
        delay_ms = 165 if not (self._is_open and self.isVisible()) else 120
        self._preview_debounce.start(delay_ms)

    def _render_description(self) -> None:
        if self._record is None:
            self.desc_label.setText("")
            return
        text = self._record.chinese_desc if self.desc_zh_radio.isChecked() and self._record.chinese_desc else (
            self._record.english_desc or self._record.chinese_desc
        )
        if not text:
            self.desc_label.setText('<span style="color:#94a3b8;">（该资产无描述文本）</span>')
        else:
            self.desc_label.setText(unturned_richtext_to_html(text))

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _populate_attributes(self, rec: AssetRecord) -> None:
        tbl = self.attr_table
        tbl.setUpdatesEnabled(False)
        try:
            tbl.clearSpans()
            tbl.setRowCount(0)
            groups = structured_attributes(rec)
            if not groups:
                tbl.setRowCount(1)
                tbl.setSpan(0, 0, 1, 2)
                tbl.setItem(0, 0, QTableWidgetItem("无可用属性字段。"))
                return

            total_rows = sum(1 + len(rows) for _, rows in groups)
            tbl.setRowCount(total_rows)
            hdr_font = QFont(tbl.font())
            hdr_font.setBold(True)
            hdr_brush = theme_brush("muted")
            row_idx = 0
            for group_title, rows in groups:
                hdr_item = QTableWidgetItem(group_title)
                hdr_item.setFont(hdr_font)
                hdr_item.setBackground(hdr_brush)
                tbl.setItem(row_idx, 0, hdr_item)
                tbl.setSpan(row_idx, 0, 1, 2)
                row_idx += 1
                for k_label, val_str, linked_id in rows:
                    tbl.setItem(row_idx, 0, QTableWidgetItem(k_label))
                    if linked_id is not None and self._catalog is not None:
                        linked_text = self._catalog.item_label(linked_id)
                        btn = make_button(
                            f"{linked_text}  ↗",
                            lambda _c=False, iid=linked_id: self._jump_to_item_ref(iid),
                            variant="subtle",
                        )
                        tbl.setCellWidget(row_idx, 1, btn)
                    else:
                        tbl.setItem(row_idx, 1, QTableWidgetItem(val_str))
                    row_idx += 1
        finally:
            tbl.setUpdatesEnabled(True)

    def _populate_recipes(self, rec: AssetRecord) -> None:
        self._clear_layout(self.recipe_layout)
        catalog = self._catalog
        if catalog is None:
            return

        # 1. Own Blueprints (Craft / Repair / Salvage)
        own_bps = list(rec.blueprints)
        # Also include external blueprints that produce this asset
        ext_producers = [(owner, bp) for owner, bp in catalog.craft_producers.get(rec.key, []) if owner.key != rec.key]
        used_in = catalog.used_in_blueprints.get(rec.key, [])

        bp_count = len(own_bps) + len(ext_producers)
        used_cnt = len(used_in)
        if bp_count and used_cnt:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({bp_count}配方/{used_cnt}用途)")
        elif bp_count:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({bp_count})")
        elif used_cnt:
            self.detail_tabs.setTabText(1, f"合成与配方树 ({used_cnt}用途)")
        else:
            self.detail_tabs.setTabText(1, "合成与配方树")

        if own_bps or ext_producers:
            sec1 = QLabel("一、本物品相关配方（点击任意材料可跳转查看）")
            sec1.setObjectName("sectionTitle")
            self.recipe_layout.addWidget(sec1)

            for bp in own_bps:
                self.recipe_layout.addWidget(self._make_blueprint_card(rec, bp))
            for owner, bp in ext_producers:
                self.recipe_layout.addWidget(self._make_blueprint_card(owner, bp, external_note=f"定义于 {owner.display_name}"))
        else:
            empty_lbl = QLabel("该资产自身没有定义合成/修理/拆解配方。")
            empty_lbl.setObjectName("mutedHint")
            self.recipe_layout.addWidget(empty_lbl)

        # 2. Recursive Crafting Tree + Base Materials Summary
        tree_root = catalog.build_crafting_tree(rec.key, max_depth=5)
        if tree_root is not None and tree_root.children:
            sec2 = QLabel("二、递归合成树与最底层基础原料汇总")
            sec2.setObjectName("sectionTitle")
            self.recipe_layout.addWidget(sec2)

            tree_card = make_card()
            tv = QVBoxLayout(tree_card)
            tv.setContentsMargins(10, 8, 10, 8)
            tv.setSpacing(6)

            tree_widget = TreeWidget()
            tree_widget.setBorderVisible(True)
            tree_widget.setBorderRadius(6)
            disable_smooth_scroll(tree_widget)
            tree_widget.setHeaderLabels(("物品 / 材料层级", "数量", "配方备注"))
            tree_widget.setAlternatingRowColors(False)
            tree_widget.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            tree_widget.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            tree_widget.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            tree_widget.setMinimumHeight(180)
            tree_widget.setMaximumHeight(280)

            def _add_tree_node(parent_item: QTreeWidgetItem | None, node: CraftingTreeNode) -> QTreeWidgetItem:
                note = "↻ 循环引用" if node.is_cycle else (
                    f"{node.blueprint.skill} Lv.{node.blueprint.skill_level}"
                    if node.blueprint and node.blueprint.skill
                    else ("可继续合成" if node.children else "基础原料")
                )
                item = QTreeWidgetItem([node.label, f"× {node.amount}", note])
                item.setData(0, Qt.ItemDataRole.UserRole, (node.asset_key, node.item_id, node.item_guid))
                if parent_item is None:
                    tree_widget.addTopLevelItem(item)
                else:
                    parent_item.addChild(item)
                for ch in node.children:
                    _add_tree_node(item, ch)
                return item

            root_item = _add_tree_node(None, tree_root)
            tree_widget.expandAll()
            tree_widget.itemDoubleClicked.connect(self._on_tree_item_activated)
            tv.addWidget(tree_widget)

            # Base material summary chips
            base_mats = catalog.aggregate_base_materials(tree_root)
            if base_mats:
                bm_title = QLabel("造 1 件共需最底层基础原料：")
                bm_title.setObjectName("mutedHint")
                tv.addWidget(bm_title)
                bm_wrap = QWidget()
                bm_flow = FlowLayout(bm_wrap, margin=0, h_spacing=6, v_spacing=6)
                for mat_rec, mat_id, mat_label, total_amt in base_mats:
                    btn = make_button(
                        f"{mat_label} ×{total_amt}",
                        lambda _c=False, k=(mat_rec.key if mat_rec else None), iid=mat_id: (
                            self._jump_to_key(k) if k else self._jump_to_item_ref(iid)
                        ),
                        variant="subtle",
                    )
                    bm_flow.addWidget(btn)
                tv.addWidget(bm_wrap)

            self.recipe_layout.addWidget(tree_card)

        # 3. Reverse Usage ("What can this item craft?")
        sec3 = QLabel(f"三、逆向用途：用它能合成 / 修理什么（共 {len(used_in)} 项）")
        sec3.setObjectName("sectionTitle")
        self.recipe_layout.addWidget(sec3)
        if used_in:
            use_card = make_card()
            uv = QVBoxLayout(use_card)
            uv.setContentsMargins(10, 8, 10, 8)
            uv.setSpacing(6)
            wrap = QWidget()
            flow = FlowLayout(wrap, margin=0, h_spacing=6, v_spacing=6)

            def _add_usage_chips(items: list) -> None:
                for target_rec, bp in items:
                    is_tool = (
                        (rec.asset_id is not None and bp.tool_id == rec.asset_id)
                        or (rec.guid and bp.tool_guid == rec.guid)
                        or any(
                            (rec.asset_id is not None and et.item_id == rec.asset_id)
                            or (rec.guid and et.item_guid == rec.guid)
                            for et in bp.extra_tools
                        )
                    )
                    role_tag = "工具" if is_tool else "材料"
                    kind_tag = "修理" if bp.is_repair else ("拆解" if bp.is_salvage else "合成")
                    btn = make_button(
                        f"{target_rec.display_name} ({kind_tag}·{role_tag}) ↗",
                        lambda _c=False, k=target_rec.key: self._jump_to_key(k),
                        variant="subtle",
                    )
                    flow.addWidget(btn)

            initial_limit = 24
            _add_usage_chips(used_in[:initial_limit])
            uv.addWidget(wrap)
            if len(used_in) > initial_limit:
                remain = used_in[initial_limit:120]
                more_btn = make_button(
                    f"展开其余 {len(remain)} 项" + (f"（共 {len(used_in)} 项）" if len(used_in) > 120 else ""),
                    lambda: None,
                    variant="subtle",
                )

                def _expand_more() -> None:
                    _add_usage_chips(remain)
                    more_btn.setHidden(True)
                    wrap.updateGeometry()

                more_btn.clicked.connect(_expand_more)
                uv.addWidget(more_btn, 0, Qt.AlignmentFlag.AlignLeft)
            self.recipe_layout.addWidget(use_card)
        else:
            no_use = QLabel("未在当前索引库中找到将此资产作为材料或工具的配方。")
            no_use.setObjectName("mutedHint")
            self.recipe_layout.addWidget(no_use)

        self.recipe_layout.addStretch(1)

    def _make_blueprint_card(self, owner: AssetRecord, bp: BlueprintSpec, *, external_note: str = "") -> QWidget:
        assert self._catalog is not None
        card = make_card()
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(10, 8, 10, 8)
        vbox.setSpacing(6)

        kind = "修理配方" if bp.is_repair else ("拆解配方" if bp.is_salvage else f"合成配方 ({bp.bp_type})")
        head = QHBoxLayout()
        tag = QLabel(kind)
        tag.setObjectName("accentBadge")
        head.addWidget(tag)
        if bp.skill:
            sk = QLabel(f"技能：{bp.skill}" + (f" Lv.{bp.skill_level}" if bp.skill_level else ""))
            sk.setObjectName("statusPill")
            head.addWidget(sk)
        if bp.requires_heat:
            ht = QLabel("需热源/篝火")
            ht.setObjectName("statusPill")
            head.addWidget(ht)
        if bp.map_name:
            mp = QLabel(f"地图限制：{bp.map_name}")
            mp.setObjectName("statusPill")
            head.addWidget(mp)
        if external_note:
            en = QLabel(external_note)
            en.setObjectName("mutedHint")
            head.addWidget(en)
        head.addStretch(1)
        vbox.addLayout(head)

        # Materials flow
        mat_wrap = QWidget()
        mat_flow = FlowLayout(mat_wrap, margin=0, h_spacing=6, v_spacing=5)
        mat_flow.addWidget(QLabel("材料："))
        if bp.supplies:
            for sup in bp.supplies:
                lbl = self._catalog.item_label(sup.item_id, sup.item_guid)
                btn = make_button(
                    f"{lbl} ×{sup.amount}",
                    lambda _c=False, iid=sup.item_id, g=sup.item_guid: self._jump_to_item_ref(iid, g),
                    variant="subtle",
                )
                mat_flow.addWidget(btn)
        else:
            mat_flow.addWidget(QLabel("（无消耗材料）"))

        if bp.tool_id is not None or bp.tool_guid or bp.extra_tools:
            mat_flow.addWidget(QLabel("  工具："))
            if bp.tool_id is not None or bp.tool_guid:
                tlbl = self._catalog.item_label(bp.tool_id, bp.tool_guid)
                crit = " [消耗]" if bp.tool_critical else ""
                tbtn = make_button(
                    f"{tlbl}{crit}",
                    lambda _c=False, iid=bp.tool_id, g=bp.tool_guid: self._jump_to_item_ref(iid, g),
                    variant="subtle",
                )
                mat_flow.addWidget(tbtn)
            for et in bp.extra_tools:
                etlbl = self._catalog.item_label(et.item_id, et.item_guid)
                etbtn = make_button(
                    etlbl,
                    lambda _c=False, iid=et.item_id, g=et.item_guid: self._jump_to_item_ref(iid, g),
                    variant="subtle",
                )
                mat_flow.addWidget(etbtn)
        vbox.addWidget(mat_wrap)

        # Outputs flow
        if not bp.is_repair and bp.outputs:
            out_wrap = QWidget()
            out_flow = FlowLayout(out_wrap, margin=0, h_spacing=6, v_spacing=5)
            out_flow.addWidget(QLabel("产出："))
            for out in bp.outputs:
                olbl = self._catalog.item_label(out.item_id, out.item_guid)
                obtn = make_button(
                    f"{olbl} ×{out.amount}",
                    lambda _c=False, iid=out.item_id, g=out.item_guid: self._jump_to_item_ref(iid, g),
                    variant="subtle",
                )
                out_flow.addWidget(obtn)
            vbox.addWidget(out_wrap)
        return card

    def _on_tree_item_activated(self, item: QTreeWidgetItem, _col: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        akey, iid, iguid = data
        if akey:
            self._jump_to_key(akey)
        else:
            self._jump_to_item_ref(iid, iguid)

    def _render_raw_dat(self) -> None:
        self._tab_dirty[2] = False
        rec = self._record
        if rec is None:
            self.raw_text.setPlainText("")
            return
        self.raw_en_radio.setEnabled(rec.english_dat is not None and rec.english_dat.is_file())
        self.raw_zh_radio.setEnabled(rec.schinese_dat is not None and rec.schinese_dat.is_file())

        target = rec.source_dat
        if self.raw_en_radio.isChecked() and rec.english_dat and rec.english_dat.is_file():
            target = rec.english_dat
        elif self.raw_zh_radio.isChecked() and rec.schinese_dat and rec.schinese_dat.is_file():
            target = rec.schinese_dat
        elif not self.raw_asset_radio.isChecked():
            self.raw_asset_radio.blockSignals(True)
            self.raw_asset_radio.setChecked(True)
            self.raw_asset_radio.blockSignals(False)

        try:
            self.raw_text.setPlainText(target.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            self.raw_text.setPlainText(f"读取失败：{exc}")

    def _populate_references(self, rec: AssetRecord) -> None:
        refs = self._catalog.references_to.get(rec.key, []) if self._catalog else []
        self.detail_tabs.setTabText(3, f"关联引用 ({len(refs)})" if refs else "关联引用")
        self.ref_table.setUpdatesEnabled(False)
        try:
            self.ref_table.setRowCount(0)
            self.ref_table.setRowCount(len(refs))
            for row, ref in enumerate(refs):
                c0 = QTableWidgetItem(ref.source_type)
                c0.setData(Qt.ItemDataRole.UserRole, ref.source_key)
                c1 = QTableWidgetItem(ref.source_name)
                c2 = QTableWidgetItem(ref.detail)
                self.ref_table.setItem(row, 0, c0)
                self.ref_table.setItem(row, 1, c1)
                self.ref_table.setItem(row, 2, c2)
        finally:
            self.ref_table.setUpdatesEnabled(True)

    def _on_ref_double_clicked(self, row: int, _col: int) -> None:
        item = self.ref_table.item(row, 0)
        if item is not None:
            key = item.data(Qt.ItemDataRole.UserRole)
            if key:
                self._jump_to_key(str(key))

    # --- Quick actions ---
    def _copy_id(self) -> None:
        if self._record and self._record.asset_id is not None:
            QGuiApplication.clipboard().setText(str(self._record.asset_id))
            self.notify_requested.emit(f"已复制资产 ID：{self._record.asset_id}", "success")

    def _copy_guid(self) -> None:
        if self._record and self._record.guid:
            QGuiApplication.clipboard().setText(self._record.guid)
            self.notify_requested.emit(f"已复制 GUID：{self._record.guid}", "success")

    def _copy_raw_dat(self) -> None:
        QGuiApplication.clipboard().setText(self.raw_text.toPlainText())
        self.notify_requested.emit("已复制原始 DAT 文本", "success")

    def _open_folder(self) -> None:
        if self._record and self._record.folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._record.folder)))

    def _open_in_manual(self) -> None:
        if self._record and self._record.english_dat and self._record.english_dat.is_file():
            self.slide_close()
            self.open_in_manual_requested.emit(self._record.english_dat)
