"""Manual localization editor writing directly to Schinese.dat (Plan A partial save, draft-free)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Qt, QSettings, Signal
from PySide6.QtGui import QBrush, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, LineEdit, TableWidget, TogglePushButton

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.comparison import FileDifference
from .core.dat import read_dat
from .core.diagnostics import consume_last_background_traceback
from .core.export import preview_save, save_schinese
from .core.icons import (
    detect_icon_category,
    find_icon_for_asset,
    icon_save_path,
    index_icons_by_guid,
    index_icons_categorized,
    item_guid_for_localization,
    item_id_for_localization,
    normalize_guid,
)
from .core.key_comparison import KeyChange, KeyDifference, compare_keys
from .core.steam import default_icons_save_dir
from .core.unity_assets import resolve_asset_preview
from .core.workshop import scan_workshop_entries
from .error_dialog import show_error_dialog
from .icon_renderer import get_shared_icon_renderer, prepare_icon_render
from .model_viewer import Model3DPreviewPanel
from .ui_style import FlowLayout, disable_smooth_scroll, make_button, make_card, theme_brush


@dataclass(frozen=True, slots=True)
class ManualQueueItem:
    source: Path
    relative_path: Path
    difference: FileDifference | None = None


class ImagePreview(QLabel):
    def __init__(self) -> None:
        super().__init__("无图片")
        self._source_pixmap = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)

    def set_source_pixmap(self, pixmap: QPixmap) -> None:
        self._source_pixmap = pixmap
        self._fit_pixmap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_pixmap()

    def _fit_pixmap(self) -> None:
        if self._source_pixmap.isNull():
            self.setPixmap(QPixmap())
            self.setText("无图片")
        else:
            self.setText("")
            target = self.size()
            if target.width() > 8 and target.height() > 8:
                self.setPixmap(
                    self._source_pixmap.scaled(
                        target,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )


class ManualPage(QWidget):
    file_saved = Signal(Path)
    icons_saved = Signal()
    notify_requested = Signal(str, str)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self._runner = BackgroundTaskRunner(self)
        self._asset_runner = BackgroundTaskRunner(self)
        self._asset_request_seq = 0
        self._queue: list[ManualQueueItem] = []
        self._queue_index = -1
        self._queue_label = ""
        self._active_source: Path | None = None
        self._opened_digest: str | None = None
        self._active_review: dict[str, KeyDifference] = {}
        self._dirty = False
        self._loading_entry = False
        self._icon_cache_dir: str = ""
        self._icon_cache: dict[int, Path] = {}
        self._icon_cache_by_cat: dict[tuple[str, int], Path] = {}
        self._icon_cache_by_guid: dict[str, Path] = {}
        self._preferred_preview_tab = "3d"  # "3d" | "2d"

        # Collapsible path card (Icons path moved to Settings page)
        self.folder_path = LineEdit()
        self.folder_path.setReadOnly(True)
        self.folder_path.setPlaceholderText("从“批量处理”/“版本对照”导入，或点击下方“打开文件夹…”")
        self.english_path = LineEdit()
        self.english_path.setPlaceholderText("可单独选择某个 English.dat")

        path_form = QFormLayout()
        path_form.setContentsMargins(12, 10, 12, 10)
        path_form.setSpacing(8)
        path_form.addRow("当前工作目录", self.folder_path)
        path_form.addRow("English.dat", self._path_row(self.english_path, self._browse_english))

        self.path_settings = make_card()
        self.path_settings.setLayout(path_form)
        self.path_settings.setHidden(True)

        self.path_toggle = TogglePushButton("文件路径设置 ▸")
        self.path_toggle.setCheckable(True)
        self.path_toggle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.path_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.path_toggle.toggled.connect(self._toggle_paths)

        # Responsive FlowLayout toolbar
        toolbar_card = make_card()
        toolbar_layout = FlowLayout(toolbar_card, margin=10, h_spacing=8, v_spacing=6)
        self.open_folder_button = make_button("打开文件夹…", self._choose_folder, icon=FluentIcon.FOLDER, tooltip="按路径顺序打开目录内所有 English.dat")
        self.reload_button = make_button("重新载入", self._reload_current, icon=FluentIcon.SYNC, tooltip="重新读取当前 English.dat 和 Schinese.dat")
        self.prev_button = make_button("上一份", lambda: self._move_queue(-1), icon=FluentIcon.LEFT_ARROW)
        self.save_button = make_button(
            "保存 Schinese.dat",
            self.save_current,
            variant="primary",
            icon=FluentIcon.SAVE,
            tooltip="直接保存到同目录 Schinese.dat（支持半成品保存，仅写入已译键；Ctrl+S）",
        )
        self.next_button = make_button(
            "保存并下一份",
            lambda: self._move_queue(1),
            variant="primary",
            icon=FluentIcon.RIGHT_ARROW,
            tooltip="有修改时先保存，再自动切换到队列中的下一份文件",
        )
        for btn in (self.open_folder_button, self.reload_button, self.prev_button, self.save_button, self.next_button):
            toolbar_layout.addWidget(btn)

        # Status pills
        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._runner.cancel)
        self.queue_summary = QLabel("未打开队列：可从“批量处理”或“版本对照”跳入，或点击“打开文件夹…”。")
        self.queue_summary.setObjectName("statusPill")
        self.queue_summary.setWordWrap(True)
        self.summary = QLabel("提示：支持半成品保存（仅写入已填译文的键），允许使用 <br> 换行。")
        self.summary.setObjectName("mutedHint")
        self.summary.setWordWrap(True)

        # Left pane: entry keys + per-key status
        self.entries = TableWidget()
        self.entries.setColumnCount(4)
        self.entries.setBorderVisible(True)
        self.entries.setBorderRadius(8)
        disable_smooth_scroll(self.entries)
        self.entries.setHorizontalHeaderLabels(("条目键", "英文原文", "中文译文", "状态"))
        self.entries.setColumnHidden(1, True)
        self.entries.setColumnHidden(2, True)
        header = self.entries.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.entries.verticalHeader().setVisible(False)
        self.entries.setAlternatingRowColors(False)
        self.entries.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.entries.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.entries.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.entries.cellChanged.connect(self._on_table_cell_changed)
        self.entries.currentCellChanged.connect(self._show_selected_entry)

        left_card = make_card()
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(6)
        left_title = QLabel("条目列表")
        left_title.setObjectName("sectionTitle")
        left_layout.addWidget(left_title)
        left_layout.addWidget(self.entries, 1)

        # Center pane: comparison reference card + source/translation editor
        self.selected_key = QLabel("请选择左侧条目")
        self.selected_key.setObjectName("sectionTitle")

        self.review_status_label = QLabel("")
        self.review_status_label.setWordWrap(True)
        self.use_old_chinese_button = make_button("填入旧译微调", self._use_old_chinese, variant="subtle")
        self.use_old_chinese_button.setEnabled(False)
        self.use_new_chinese_button = make_button("填入新版现有中文", self._use_new_chinese, variant="subtle")
        self.use_new_chinese_button.setEnabled(False)
        self.use_new_chinese_button.setHidden(True)

        self.old_english_text = QPlainTextEdit()
        self.old_english_text.setReadOnly(True)
        self.old_english_text.setMaximumHeight(68)
        self.old_english_text.setPlaceholderText("无旧版英文")

        self.old_chinese_text = QPlainTextEdit()
        self.old_chinese_text.setReadOnly(True)
        self.old_chinese_text.setMaximumHeight(68)
        self.old_chinese_text.setPlaceholderText("无旧版中文")

        self.new_chinese_ref_text = QPlainTextEdit()
        self.new_chinese_ref_text.setReadOnly(True)
        self.new_chinese_ref_text.setMaximumHeight(68)
        self.new_chinese_ref_text.setPlaceholderText("新版无现有中文")
        self.new_chinese_ref_box = QWidget()
        new_ref_layout = QVBoxLayout(self.new_chinese_ref_box)
        new_ref_layout.setContentsMargins(0, 0, 0, 0)
        new_ref_layout.setSpacing(2)
        new_ref_layout.addWidget(QLabel("新版现有中文（参考）"))
        new_ref_layout.addWidget(self.new_chinese_ref_text)
        self.new_chinese_ref_box.setHidden(True)

        review_header = QHBoxLayout()
        review_header.setContentsMargins(0, 0, 0, 0)
        review_header.addWidget(self.review_status_label, 1)
        review_header.addWidget(self.use_old_chinese_button)
        review_header.addWidget(self.use_new_chinese_button)

        review_boxes = QHBoxLayout()
        review_boxes.setContentsMargins(0, 0, 0, 0)
        review_boxes.setSpacing(8)
        old_en_wrap = QWidget()
        old_en_layout = QVBoxLayout(old_en_wrap)
        old_en_layout.setContentsMargins(0, 0, 0, 0)
        old_en_layout.setSpacing(2)
        old_en_layout.addWidget(QLabel("旧版英文（参考）"))
        old_en_layout.addWidget(self.old_english_text)

        old_zh_wrap = QWidget()
        old_zh_layout = QVBoxLayout(old_zh_wrap)
        old_zh_layout.setContentsMargins(0, 0, 0, 0)
        old_zh_layout.setSpacing(2)
        old_zh_layout.addWidget(QLabel("旧版中文（参考）"))
        old_zh_layout.addWidget(self.old_chinese_text)

        review_boxes.addWidget(old_en_wrap, 1)
        review_boxes.addWidget(old_zh_wrap, 1)
        review_boxes.addWidget(self.new_chinese_ref_box, 1)

        self.review_panel = make_card("reviewCard")
        review_layout = QVBoxLayout(self.review_panel)
        review_layout.setContentsMargins(10, 8, 10, 8)
        review_layout.setSpacing(6)
        review_layout.addLayout(review_header)
        review_layout.addLayout(review_boxes)
        self.review_panel.setHidden(True)

        self.source_text = QPlainTextEdit()
        self.source_text.setReadOnly(True)
        self.source_text.setPlaceholderText("选择左侧条目后在此完整显示英文原文（可复制）")

        self.translation_text = QPlainTextEdit()
        self.translation_text.setPlaceholderText("输入中文译文；界面内自动换行，保存为 DAT 单行文本（可使用 <br> 控制游戏内换行）")
        self.translation_text.textChanged.connect(self._edit_translation)

        source_panel = QWidget()
        source_layout = QVBoxLayout(source_panel)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(4)
        source_label = QLabel("英文原文（只读，可复制）")
        source_label.setObjectName("sectionTitle")
        source_layout.addWidget(source_label)
        source_layout.addWidget(self.source_text, 1)

        translation_panel = QWidget()
        translation_layout = QVBoxLayout(translation_panel)
        translation_layout.setContentsMargins(0, 0, 0, 0)
        translation_layout.setSpacing(4)
        trans_label = QLabel("中文译文")
        trans_label.setObjectName("sectionTitle")
        translation_layout.addWidget(trans_label)
        translation_layout.addWidget(self.translation_text, 1)

        self.editor_splitter = QSplitter(Qt.Orientation.Vertical)
        self.editor_splitter.setChildrenCollapsible(False)
        self.editor_splitter.addWidget(source_panel)
        self.editor_splitter.addWidget(translation_panel)
        self.editor_splitter.setSizes([240, 240])

        center_card = make_card()
        center_layout = QVBoxLayout(center_card)
        center_layout.setContentsMargins(12, 10, 12, 10)
        center_layout.setSpacing(8)
        center_layout.addWidget(self.selected_key)
        center_layout.addWidget(self.review_panel)
        center_layout.addWidget(self.editor_splitter, 1)

        # Right pane: dual 3D model + 2D Icons preview card (configured in Settings)
        self.model_viewer = Model3DPreviewPanel(self)
        self.image = ImagePreview()
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.model_viewer)  # index 0: 3D
        self.preview_stack.addWidget(self.image)  # index 1: 2D Icons

        self.btn_mode_3d = TogglePushButton("3D 模型")
        self.btn_mode_3d.setChecked(True)
        self.btn_mode_3d.clicked.connect(lambda: self._switch_preview_tab("3d"))
        self.btn_mode_2d = TogglePushButton("2D 图片")
        self.btn_mode_2d.clicked.connect(lambda: self._switch_preview_tab("2d"))
        self.preview_switch_bar = QWidget()
        sw_layout = QHBoxLayout(self.preview_switch_bar)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        sw_layout.setSpacing(6)
        sw_layout.addWidget(self.btn_mode_3d, 1)
        sw_layout.addWidget(self.btn_mode_2d, 1)

        self.item_id_label = QLabel("物品 ID：—")
        self.item_id_label.setObjectName("mutedHint")
        self.item_id_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.right_card = make_card()
        self.right_card.setMinimumWidth(190)
        right_layout = QVBoxLayout(self.right_card)
        right_layout.setContentsMargins(10, 10, 10, 10)
        right_layout.setSpacing(8)
        self.preview_title = QLabel("物品预览")
        self.preview_title.setObjectName("sectionTitle")
        right_layout.addWidget(self.preview_title)
        right_layout.addWidget(self.preview_switch_bar)
        right_layout.addWidget(self.preview_stack, 1)
        right_layout.addWidget(self.item_id_label)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(left_card)
        self.main_splitter.addWidget(center_card)
        self.main_splitter.addWidget(self.right_card)
        self.main_splitter.setStretchFactor(0, 2)
        self.main_splitter.setStretchFactor(1, 5)
        self.main_splitter.setStretchFactor(2, 2)
        self.main_splitter.setSizes([210, 520, 240])

        for key, splitter in (
            ("manual/main_splitter", self.main_splitter),
            ("manual/editor_splitter", self.editor_splitter),
        ):
            saved = self._settings.value(key)
            if saved:
                splitter.restoreState(saved)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(self.path_toggle)
        layout.addWidget(self.path_settings)
        layout.addWidget(toolbar_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(self.queue_summary)
        layout.addWidget(self.summary)
        layout.addWidget(self.main_splitter, 1)

        self.apply_preview_settings()

    def step_entry(self, delta: int) -> None:
        count = self.entries.rowCount()
        if count <= 0:
            return
        cur = self.entries.currentRow()
        nxt = max(0, min(count - 1, (0 if cur < 0 else cur) + delta))
        if nxt != cur:
            self.entries.selectRow(nxt)
            self.translation_text.setFocus()

    def save_and_next(self) -> None:
        if self.save_current():
            self._move_queue(1)

    def toggle_preview_mode(self) -> None:
        if self.btn_mode_3d.isVisible() and self.btn_mode_2d.isVisible():
            self._switch_preview_tab("2d" if self._preferred_preview_tab == "3d" else "3d")

    def apply_shortcut_hints(self, bindings: dict[str, str]) -> None:
        from .shortcuts import display_sequence

        def _fmt(aid: str) -> str:
            s = display_sequence(bindings.get(aid, ""))
            return f" ({s})" if s else ""

        self.save_button.setText(f"保存 Schinese.dat{_fmt('global.save')}")
        self.next_button.setText(f"保存并下一份{_fmt('manual.save_next')}")
        self.prev_button.setToolTip(f"切换到上一份文件{_fmt('manual.prev_file')}")
        self.reload_button.setToolTip(f"重新读取当前 English.dat 和 Schinese.dat{_fmt('global.scan_refresh')}")
        toggle_hint = _fmt("manual.toggle_preview")
        self.btn_mode_3d.setToolTip(f"显示从 .masterbundle / .unity3d 解析的 3D 模型{toggle_hint}")
        self.btn_mode_2d.setToolTip(f"显示本地 Icons 目录中对应物品 ID 的 2D 图片{toggle_hint}")

    def _path_row(self, field: LineEdit, browse) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(field, 1)
        layout.addWidget(make_button("浏览…", browse))
        return widget

    def _toggle_paths(self, expanded: bool) -> None:
        self.path_settings.setHidden(not expanded)
        self.path_toggle.setText("文件路径设置 ▾" if expanded else "文件路径设置 ▸")

    def _read_bool_pref(self, key: str, default: bool) -> bool:
        val = self._settings.value(key, default)
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() in {"1", "true", "yes", "on"}

    def _configured_icons_dir(self) -> str:
        configured = str(self._settings.value("paths/icons_dir", "") or self._settings.value("manual/icons", "")).strip()
        if configured:
            return configured
        base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        return str(default_icons_save_dir(app_dir=base_dir, create=True))

    def _switch_preview_tab(self, tab: str) -> None:
        self._preferred_preview_tab = "2d" if tab == "2d" else "3d"
        self.preview_stack.setCurrentIndex(1 if self._preferred_preview_tab == "2d" else 0)
        self._update_preview_switch_styles()

    def _update_preview_switch_styles(self) -> None:
        is_3d = self.preview_stack.currentIndex() == 0
        self.btn_mode_3d.setChecked(is_3d)
        self.btn_mode_2d.setChecked(not is_3d)

    def apply_preview_settings(self) -> None:
        en_3d = self._read_bool_pref("prefs/preview_3d", True)
        en_2d = self._read_bool_pref("prefs/preview_icons", True)
        self._icon_cache_dir = ""
        self._icon_cache = {}
        self._icon_cache_by_cat = {}
        self._icon_cache_by_guid = {}

        if not en_3d and not en_2d:
            self.right_card.setHidden(True)
            return

        self.right_card.setHidden(False)
        both = en_3d and en_2d
        self.preview_switch_bar.setHidden(not both)
        if both:
            self.preview_title.setText("物品预览（3D / 图片）")
            self.preview_stack.setCurrentIndex(1 if self._preferred_preview_tab == "2d" else 0)
            self._update_preview_switch_styles()
        elif en_3d:
            self.preview_title.setText("物品 3D 模型预览")
            self.preview_stack.setCurrentIndex(0)
        else:
            self.preview_title.setText("物品图片预览")
            self.preview_stack.setCurrentIndex(1)

        if self._active_source is not None:
            self._update_item_preview(self._active_source)

    def _browse_english(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 English.dat", self.english_path.text(), "English.dat (English.dat)")
        if path:
            if not self._confirm_unsaved_before_switch():
                return
            source = Path(path)
            self._queue = [ManualQueueItem(source, Path(source.name))]
            self._queue_index = 0
            self._queue_label = "单文件"
            self.folder_path.setText(str(source.parent))
            self._load_queue_index(0)

    def _choose_folder(self) -> None:
        if self._runner.is_running:
            return
        start_dir = self.folder_path.text().strip() or str(self._settings.value("paths/unturned_workshop", ""))
        selected = QFileDialog.getExistingDirectory(self, "选择要顺序汉化的文件夹", start_dir)
        if not selected:
            return
        root = Path(selected)
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.setText("扫描中…")
        self.loading_banner.start(f"正在扫描文件夹：{root.name or root} …")

        def _work(progress_cb, cancel_check):
            return scan_workshop_entries(root, progress_cb=progress_cb, cancel_check=cancel_check)

        def _done(entries) -> None:
            self.loading_banner.finish()
            self.open_folder_button.setEnabled(True)
            self.open_folder_button.setText("打开文件夹…")
            if not entries:
                QMessageBox.information(self, "没有文件", "所选文件夹中没有找到 English.dat。")
                return
            items = [ManualQueueItem(entry.source, entry.relative_path) for entry in entries]
            self.open_queue(items, root_label=str(root), queue_title="文件夹队列")
            self.notify_requested.emit(f"已加载文件夹队列（共 {len(items)} 份）", "success")

        def _fail(message: str) -> None:
            self.loading_banner.finish()
            self.open_folder_button.setEnabled(True)
            self.open_folder_button.setText("打开文件夹…")
            show_error_dialog(
                self,
                "无法打开文件夹",
                message,
                context={"目标文件夹": str(root)},
                tb_text=consume_last_background_traceback(),
                area="ManualPage",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self.open_folder_button.setEnabled(True)
            self.open_folder_button.setText("打开文件夹…")
            self.notify_requested.emit("已取消扫描文件夹", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def refresh_theme(self) -> None:
        self.entries.blockSignals(True)
        for row in range(self.entries.rowCount()):
            key_item = self.entries.item(row, 0)
            en_item = self.entries.item(row, 1)
            zh_item = self.entries.item(row, 2)
            status_item = self.entries.item(row, 3)
            if not (key_item and en_item and zh_item and status_item):
                continue
            kdiff = self._active_review.get(key_item.text().casefold())
            _badge, tint, _tip = self._entry_badge(en_item.text(), zh_item.text(), kdiff)
            brush = tint if tint is not None else QBrush()
            key_item.setBackground(brush)
            status_item.setBackground(brush)
        self.entries.blockSignals(False)
        self.model_viewer.refresh_theme()

    def open_queue(
        self,
        items: list[ManualQueueItem],
        *,
        current_index: int = 0,
        root_label: str = "",
        queue_title: str = "队列",
    ) -> bool:
        """Open one or more English.dat files in manual editor (optionally with comparison context)."""
        if not items:
            QMessageBox.information(self, "没有可翻译文件", "列表中没有可打开的 English.dat。")
            return False
        if not self._confirm_unsaved_before_switch():
            return False
        self._queue = list(items)
        self._queue_label = queue_title
        self._queue_index = -1
        self.folder_path.setText(root_label or str(items[0].source.parent))
        index = current_index if 0 <= current_index < len(items) else 0
        return self._load_queue_index(index)

    def _reload_current(self) -> None:
        if self._queue_index < 0:
            text = self.english_path.text().strip()
            if text:
                source = Path(text)
                self.open_queue([ManualQueueItem(source, Path(source.name))], root_label=str(source.parent), queue_title="单文件")
            return
        if not self._confirm_unsaved_before_switch():
            return
        self._load_queue_index(self._queue_index)

    def _load_queue_index(self, index: int) -> bool:
        item = self._queue[index]
        source = item.source
        try:
            if source.name.lower() != "english.dat" or not source.is_file():
                raise ValueError(f"找不到有效的 English.dat：{source}")
            english = read_dat(source)
            if english.duplicate_keys:
                raise ValueError(f"英文文件含重复键（{', '.join(english.duplicate_keys)}），需先人工修复。")
            zh_path = source.with_name("Schinese.dat")
            chinese_doc = read_dat(zh_path) if zh_path.is_file() else None
            if chinese_doc and chinese_doc.duplicate_keys:
                raise ValueError(f"现有 Schinese.dat 含重复键（{', '.join(chinese_doc.duplicate_keys)}），需先人工修复。")
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "无法打开文件",
                f"{item.relative_path}\n{exc}",
                context={"相对路径": str(item.relative_path), "完整路径": str(source)},
                exc=exc,
                area="ManualPage",
            )
            return False

        review_map: dict[str, KeyDifference] = {}
        if item.difference is not None:
            try:
                rows = compare_keys(item.difference.old_path, item.difference.new_path)
                review_map = {row.key.casefold(): row for row in rows}
            except (OSError, ValueError):
                review_map = {}

        zh_map = chinese_doc.by_key() if chinese_doc else {}
        first_attention_row: int | None = None

        self.entries.blockSignals(True)
        self.entries.setRowCount(len(english.entries))
        for row, entry in enumerate(english.entries):
            folded = entry.key.casefold()
            kdiff = review_map.get(folded)
            existing_zh = zh_map.get(folded).value if folded in zh_map else ""

            # When opened from comparison and new Schinese.dat doesn't exist yet,
            # carry forward unchanged English keys' real old Chinese translation.
            initial_zh = existing_zh
            if not initial_zh and kdiff is not None and kdiff.change is KeyChange.UNCHANGED and kdiff.old_chinese:
                if kdiff.old_chinese.strip() != (kdiff.old_english or "").strip():
                    initial_zh = kdiff.old_chinese

            status_text, tint, tooltip = self._entry_badge(entry.value, initial_zh, kdiff)
            if first_attention_row is None and (
                (kdiff is not None and kdiff.change in {KeyChange.CHANGED, KeyChange.ADDED})
                or (entry.value.strip() and not initial_zh.strip())
            ):
                first_attention_row = row

            for col, val in enumerate((entry.key, entry.value, initial_zh, status_text)):
                cell = QTableWidgetItem(val)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if tint is not None and col in (0, 3):
                    cell.setBackground(tint)
                if tooltip and col in (0, 3):
                    cell.setToolTip(tooltip)
                self.entries.setItem(row, col, cell)
        self.entries.blockSignals(False)
        self.model_viewer.refresh_theme()

        self._active_source = source
        self._opened_digest = sha256(source.read_bytes()).hexdigest()
        self._active_review = review_map
        self._queue_index = index
        self._dirty = False
        self.english_path.setText(str(source))
        self._update_item_preview(source)

        if self.entries.rowCount():
            target_row = first_attention_row if first_attention_row is not None else 0
            self.entries.setCurrentCell(target_row, 0)
        self._show_selected_entry()
        self._update_queue_banner()
        self.summary.setText(
            f"已加载 {len(english.entries)} 个键"
            + ("（已加载现有 Schinese.dat）" if chinese_doc else "（尚无 Schinese.dat，保存后将新建）")
            + "。按 Ctrl+S 可随时保存半成品。"
        )
        return True

    @staticmethod
    def _entry_badge(english_val: str, zh_val: str, kdiff: KeyDifference | None) -> tuple[str, QBrush | None, str]:
        if not english_val.strip():
            return "空值", None, ""
        if kdiff is not None and kdiff.change is KeyChange.CHANGED:
            if zh_val.strip() and zh_val.strip() != english_val.strip():
                return "改·已填", theme_brush("warning"), "英文已修改，请核对译文"
            return "英文修改", theme_brush("warning"), "英文已修改，待更新译文"
        if kdiff is not None and kdiff.change is KeyChange.ADDED:
            if zh_val.strip() and zh_val.strip() != english_val.strip():
                return "增·已填", theme_brush("success"), "新增键（已填写译文）"
            return "新增键", theme_brush("success"), "新版新增键，待翻译"
        if not zh_val.strip():
            return "待译", None, "尚未填写中文译文"
        if zh_val.strip() == english_val.strip():
            return "同英文", theme_brush("muted"), "当前内容与英文原文一致"
        return "已译", None, ""

    def _update_item_preview(self, source: Path) -> None:
        en_3d = self._read_bool_pref("prefs/preview_3d", True)
        en_2d = self._read_bool_pref("prefs/preview_icons", True)
        item_id = item_id_for_localization(source)
        item_guid = item_guid_for_localization(source)
        self.item_id_label.setText(f"物品 ID：{item_id}" if item_id is not None else "物品 ID：未关联")

        game_dir_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_dir_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        game_root = Path(game_dir_text) if game_dir_text else None
        ws_root = Path(ws_dir_text) if ws_dir_text else None
        category = detect_icon_category(source, game_root=game_root, workshop_root=ws_root)

        # 1. 2D Icons preview (check flat GUID save dir first, auto-render on miss)
        self.image.set_source_pixmap(QPixmap())
        self.image.setToolTip("")
        icons_dir = self._configured_icons_dir()
        found_2d = False
        if en_2d and icons_dir:
            icons_root = Path(icons_dir)
            if icons_dir != self._icon_cache_dir:
                if icons_root.is_dir():
                    self._icon_cache_by_guid = index_icons_by_guid(icons_root)
                    self._icon_cache_by_cat, self._icon_cache = index_icons_categorized(icons_root)
                else:
                    self._icon_cache_by_guid = {}
                    self._icon_cache_by_cat, self._icon_cache = {}, {}
                self._icon_cache_dir = icons_dir
            icon_path = find_icon_for_asset(
                icons_root,
                asset_guid=item_guid,
                category=category,
                asset_folder_name=source.parent.name,
                asset_id=item_id,
                asset_path=source.parent,
                by_guid=self._icon_cache_by_guid,
                by_cat=self._icon_cache_by_cat,
                flat=self._icon_cache,
            )
            if icon_path and icon_path.is_file():
                pixmap = QPixmap(str(icon_path))
                if not pixmap.isNull():
                    self.image.set_source_pixmap(pixmap)
                    self.image.setToolTip(str(icon_path))
                    found_2d = True

        # 2. 3D Asset preview (and automatic offline 2D icon rendering when 2D icon is missing)
        self._asset_request_seq += 1
        req_id = self._asset_request_seq
        need_render_2d = en_2d and not found_2d and bool(icons_dir)
        if not en_3d and not need_render_2d:
            self.model_viewer.show_message("已在设置中关闭 3D 资产预览")
            return

        if en_3d:
            self.model_viewer.show_loading("正在加载 3D 资产…")
        else:
            self.model_viewer.show_message("已在设置中关闭 3D 资产预览")

        def _launch() -> None:
            if req_id != self._asset_request_seq:
                return

            def _work(_progress_cb, _cancel_check):
                data = resolve_asset_preview(source, game_root=game_root)
                prepared = prepare_icon_render(data) if (need_render_2d and data is not None) else None
                return data, prepared

            def _done(payload) -> None:
                if req_id != self._asset_request_seq:
                    return
                asset_data, prepared = payload
                if en_3d:
                    self.model_viewer.set_asset(asset_data)
                if need_render_2d and prepared is not None and icons_dir:
                    dest = icon_save_path(
                        Path(icons_dir),
                        asset_guid=item_guid,
                        asset_folder_name=source.parent.name,
                        asset_id=item_id,
                        asset_path=source.parent,
                        category=category,
                    )
                    img = get_shared_icon_renderer().render_prepared_and_queue_save(prepared, dest)
                    if img is not None and not img.isNull():
                        pix = QPixmap.fromImage(img)
                        if not pix.isNull():
                            self.image.set_source_pixmap(pix)
                            self.image.setToolTip(f"{dest}（离线自动生成）")
                        norm_guid = normalize_guid(item_guid)
                        if norm_guid:
                            self._icon_cache_by_guid[norm_guid] = dest
                        if item_id is not None and item_id > 0:
                            self._icon_cache_by_cat[(category, item_id)] = dest
                        self.icons_saved.emit()

            def _fail(msg: str) -> None:
                if req_id != self._asset_request_seq:
                    return
                if en_3d:
                    self.model_viewer.show_message(f"3D 资产加载失败：{msg}")

            if not self._asset_runner.start(_work, on_finished=_done, on_failed=_fail):
                # Previous extraction is still finishing (e.g. first MasterBundle load); retry shortly
                from PySide6.QtCore import QTimer

                QTimer.singleShot(120, _launch)

        _launch()

    def _update_queue_banner(self) -> None:
        if self._queue_index < 0 or not self._queue:
            self.queue_summary.setText("未打开队列：可从“批量处理”或“版本对照”跳入，或点击“打开文件夹…”。")
            return
        current = self._queue[self._queue_index]
        dirty_mark = "  ● 未保存" if self._dirty else ""
        self.queue_summary.setText(
            f"{self._queue_label}：第 {self._queue_index + 1} / {len(self._queue)} 份  ｜  "
            f"当前：{current.relative_path}{dirty_mark}"
        )
        self.queue_summary.setToolTip(str(current.source))

    def _show_selected_entry(self, row: int | None = None, *_args) -> None:
        if row is None:
            row = self.entries.currentRow()
        key_item = self.entries.item(row, 0) if 0 <= row < self.entries.rowCount() else None
        source_item = self.entries.item(row, 1) if key_item else None
        trans_item = self.entries.item(row, 2) if key_item else None
        self._loading_entry = True
        try:
            self.selected_key.setText(f"当前条目：{key_item.text()}" if key_item else "请选择左侧条目")
            self.source_text.setPlainText(source_item.text() if source_item else "")
            self.translation_text.setPlainText(trans_item.text() if trans_item else "")
            self.translation_text.setEnabled(trans_item is not None)
            self._update_review_reference(key_item.text() if key_item else None)
        finally:
            self._loading_entry = False

    def _update_review_reference(self, key_text: str | None) -> None:
        if not self._active_review or not key_text:
            self.review_panel.setHidden(True)
            self.use_old_chinese_button.setEnabled(False)
            self.use_new_chinese_button.setEnabled(False)
            return
        kdiff = self._active_review.get(key_text.casefold())
        if kdiff is None:
            self.review_panel.setHidden(True)
            return
        self.review_panel.setHidden(False)
        self.review_status_label.setText(f"版本对照：{kdiff.change} — {kdiff.review_status}")
        self.old_english_text.setPlainText(kdiff.old_english or "")
        self.old_chinese_text.setPlainText(kdiff.old_chinese or "")
        self.use_old_chinese_button.setEnabled(bool(kdiff.old_chinese))

        has_distinct_new = bool(kdiff.new_chinese and kdiff.new_chinese != kdiff.old_chinese)
        self.new_chinese_ref_box.setHidden(not has_distinct_new)
        self.use_new_chinese_button.setHidden(not has_distinct_new)
        self.use_new_chinese_button.setEnabled(has_distinct_new)
        if has_distinct_new:
            self.new_chinese_ref_text.setPlainText(kdiff.new_chinese or "")

    def _use_old_chinese(self) -> None:
        text = self.old_chinese_text.toPlainText()
        if text and self.translation_text.isEnabled():
            self.translation_text.setPlainText(text)
            self.translation_text.setFocus()

    def _use_new_chinese(self) -> None:
        text = self.new_chinese_ref_text.toPlainText()
        if text and self.translation_text.isEnabled():
            self.translation_text.setPlainText(text)
            self.translation_text.setFocus()

    def _edit_translation(self) -> None:
        if self._loading_entry:
            return
        row = self.entries.currentRow()
        item = self.entries.item(row, 2) if row >= 0 else None
        if item is None:
            return
        raw = self.translation_text.toPlainText()
        single_line = raw.replace("\r", " ").replace("\n", " ")
        if single_line != raw:
            cursor = self.translation_text.textCursor()
            pos = len(raw[: cursor.position()].replace("\r", " ").replace("\n", " "))
            self._loading_entry = True
            try:
                self.translation_text.setPlainText(single_line)
                cursor = self.translation_text.textCursor()
                cursor.setPosition(pos)
                self.translation_text.setTextCursor(cursor)
            finally:
                self._loading_entry = False
        if item.text() != single_line:
            item.setText(single_line)

    def _on_table_cell_changed(self, row: int, column: int) -> None:
        if column != 2 or self._active_source is None:
            return
        if row == self.entries.currentRow() and not self.translation_text.hasFocus():
            self._show_selected_entry()
        key_text = self.entries.item(row, 0).text()
        en_val = self.entries.item(row, 1).text()
        zh_val = self.entries.item(row, 2).text()
        status_text, tint, tooltip = self._entry_badge(en_val, zh_val, self._active_review.get(key_text.casefold()))
        self.entries.blockSignals(True)
        status_item = self.entries.item(row, 3)
        if status_item is not None:
            status_item.setText(status_text)
            status_item.setBackground(tint if tint is not None else QBrush())
            status_item.setToolTip(tooltip)
        self.entries.blockSignals(False)
        self._dirty = True
        self._update_queue_banner()
        self.summary.setText("有未保存的修改（按 Ctrl+S 或点击“保存 Schinese.dat”写入）。")

    def _translations(self) -> dict[str, str]:
        return {
            self.entries.item(row, 0).text().casefold(): self.entries.item(row, 2).text()
            for row in range(self.entries.rowCount())
        }

    def save_current(self) -> bool:
        """Directly save current translations (Plan A partial save) into sibling Schinese.dat."""
        if self._active_source is None:
            QMessageBox.information(self, "未打开文件", "请先打开一个 English.dat。")
            return False
        if sha256(self._active_source.read_bytes()).hexdigest() != self._opened_digest:
            QMessageBox.warning(self, "英文文件已变化", "当前 English.dat 在磁盘上已被修改，请先重新载入。")
            return False
        translations = self._translations()
        try:
            preview = preview_save(self._active_source, translations, allow_partial=True)
            save_schinese(
                self._active_source,
                translations,
                allow_partial=True,
                overwrite=True,
                keep_extra_keys=True,
            )
        except (OSError, ValueError) as exc:
            file_label = (
                str(self._queue[self._queue_index].relative_path)
                if 0 <= self._queue_index < len(self._queue)
                else str(self._active_source)
            )
            cur_row = self.entries.currentRow()
            cur_key = self.entries.item(cur_row, 0).text() if cur_row >= 0 and self.entries.item(cur_row, 0) else ""
            show_error_dialog(
                self,
                "无法保存 Schinese.dat",
                f"文件：{file_label}\n\n{exc}",
                context={
                    "相对路径": file_label,
                    "English.dat": str(self._active_source),
                    "目标文件": str(self._active_source.with_name("Schinese.dat")),
                    "当前选中键": cur_key,
                    "队列位置": f"{self._queue_index + 1}/{len(self._queue)}" if self._queue else "单文件",
                },
                exc=exc,
                area="ManualSave",
            )
            return False

        self._dirty = False
        self._update_queue_banner()
        extra_note = f"；已保留 {len(preview.extra_chinese_keys)} 个中文独有键" if preview.extra_chinese_keys else ""
        partial_note = f"（半成品：已译 {preview.translated_keys}，待译 {preview.untranslated_keys}）" if preview.is_partial else f"（全部 {preview.translated_keys} 键已完成）"
        self.summary.setText(f"已保存：{preview.destination}{partial_note}{extra_note}")
        self.file_saved.emit(self._active_source)
        self.notify_requested.emit(f"已保存 {preview.destination.name}（已译 {preview.translated_keys} 键）", "success")
        return True

    def _confirm_unsaved_before_switch(self) -> bool:
        if not self._dirty:
            return True
        file_label = (
            str(self._queue[self._queue_index].relative_path)
            if 0 <= self._queue_index < len(self._queue)
            else (self._active_source.name if self._active_source else "当前文件")
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("有未保存的修改")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"「{file_label}」的中文译文尚未写入 Schinese.dat，是否先保存？")
        save_btn = box.addButton("保存并继续", QMessageBox.ButtonRole.AcceptRole)
        discard_btn = box.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return self.save_current()
        return clicked is discard_btn

    def _move_queue(self, direction: int) -> None:
        if self._queue_index < 0 or not self._queue:
            QMessageBox.information(self, "未打开队列", "请先打开文件夹，或从“批量处理”/“版本对照”导入文件。")
            return
        if direction > 0 and self._dirty:
            if not self.save_current():
                return
        elif direction < 0 and not self._confirm_unsaved_before_switch():
            return
        next_index = self._queue_index + direction
        if not 0 <= next_index < len(self._queue):
            QMessageBox.information(self, "已到边界", "已经是第一份或最后一份文件。")
            return
        self._load_queue_index(next_index)

    def closeEvent(self, event) -> None:
        self._runner.stop_and_wait(2000)
        self._asset_runner.stop_and_wait(2000)
        super().closeEvent(event)

    def persist_before_close(self) -> bool:
        self._runner.stop_and_wait(2000)
        self._asset_runner.stop_and_wait(2000)
        if not self._confirm_unsaved_before_switch():
            return False
        self._settings.setValue("manual/main_splitter", self.main_splitter.saveState())
        self._settings.setValue("manual/editor_splitter", self.editor_splitter.saveState())
        self._settings.sync()
        return True
