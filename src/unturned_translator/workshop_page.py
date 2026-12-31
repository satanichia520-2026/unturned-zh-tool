"""Batch workspace with folder tree, translation filters, async Excel/JSON transfer, pure pack export, and Schinese cleanup."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSplitter,
    QTableWidgetItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    LineEdit,
    SearchLineEdit,
    TableWidget,
    TreeWidget,
)

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.comparison import FileDifference
from .core.excel import apply_xlsx_import, export_entries_to_xlsx
from .core.json_io import export_entries_to_json
from .core.workshop import (
    TranslationStatus,
    WorkshopEntry,
    delete_schinese_files,
    export_schinese_pack,
    inspect_workshop_file,
    refresh_workshop_entries,
    scan_workshop_entries,
)
from .error_dialog import show_error_dialog
from .manual_page import ManualQueueItem
from .preferences import AppPreferences
from .ui_style import (
    FlowLayout,
    SegmentedProgressBar,
    disable_smooth_scroll,
    make_button,
    make_card,
    theme_brush,
)
from .workshop_dialogs import (
    ClearChineseDialog,
    ExcelExportDialog,
    ExcelImportPreviewDialog,
    SchinesePackExportDialog,
    format_bytes,
)


_STATUS_FILTERS = (
    ("all", "全部状态"),
    ("untranslated_all", "未翻译（含英文占位）"),
    ("untranslated_missing", "未翻译（无中文文件）"),
    ("untranslated_placeholder", "未翻译（仅英文占位）"),
    ("partial", "部分翻译"),
    ("translated", "已翻译"),
    ("needs_check", "需核对"),
)


class WorkshopPage(QWidget):
    open_manual_requested = Signal(list, str, str)  # list[ManualQueueItem], root_label, queue_title
    notify_requested = Signal(str, str)

    def __init__(
        self,
        settings: QSettings | None = None,
        *,
        preferences: AppPreferences | None = None,
    ) -> None:
        super().__init__()
        self._prefs = preferences or AppPreferences(settings, self)
        self._settings = self._prefs.raw_settings
        self._runner = BackgroundTaskRunner(self)
        self._root: Path | None = None
        self._all_entries: list[WorkshopEntry] = []
        self._visible_entries: list[WorkshopEntry] = []
        self._checked_sources: set[Path] = set()
        self._selected_folder: Path | None = None
        self._comparison_mode = False
        self._comparison_differences: dict[Path, FileDifference] = {}
        self._last_folder_apply_ts = 0.0
        self._folder_debounce_timer = QTimer(self)
        self._folder_debounce_timer.setSingleShot(True)
        self._folder_debounce_timer.setInterval(55)
        self._folder_debounce_timer.timeout.connect(self._flush_folder_selection)
        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(90)
        self._search_debounce_timer.timeout.connect(self._apply_filters)

        # Top folder selector card
        path_card = make_card()
        path_layout = QHBoxLayout(path_card)
        path_layout.setContentsMargins(12, 10, 12, 10)
        path_layout.setSpacing(8)
        self.workshop_path = LineEdit()
        self.workshop_path.setPlaceholderText("选择 Unturned Workshop / Bundles 父文件夹…")
        last_folder = self._prefs.workshop_root()
        if last_folder:
            self.workshop_path.setText(last_folder)
        self.browse_btn = make_button("浏览…", self._browse_root, icon=FluentIcon.FOLDER)
        self.scan_btn = make_button("扫描刷新", self.scan, icon=FluentIcon.SYNC)
        path_layout.addWidget(QLabel("父文件夹"))
        path_layout.addWidget(self.workshop_path, 1)
        path_layout.addWidget(self.browse_btn)
        path_layout.addWidget(self.scan_btn)

        # Inline non-blocking async loading banner
        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._runner.cancel)

        # Comparison import banner (hidden unless fed from ComparisonPage)
        self.banner_card = make_card("bannerCard")
        banner_layout = QHBoxLayout(self.banner_card)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.restore_full_btn = make_button("恢复完整目录", self.scan, variant="subtle")
        banner_layout.addWidget(self.banner_label, 1)
        banner_layout.addWidget(self.restore_full_btn)
        self.banner_card.setHidden(True)

        # Responsive FlowLayout toolbar
        toolbar_card = make_card()
        toolbar_layout = FlowLayout(toolbar_card, margin=10, h_spacing=8, v_spacing=6)
        self.open_manual_btn = make_button(
            "打开人工汉化",
            self.open_in_manual,
            variant="primary",
            icon=FluentIcon.EDIT,
            tooltip="将已勾选项目（未勾选则用当前选中行）送入“人工汉化”页逐份编辑",
        )
        self.export_excel_btn = make_button(
            "导出 Excel / JSON…",
            self.export_excel,
            icon=FluentIcon.DOWNLOAD,
            tooltip="导出为 Excel（适合人工表格查看编辑）或分组 JSON（推荐直接丢给 AI 翻译，内置详细规则与分卷拆分）",
        )
        self.import_excel_btn = make_button(
            "导入 Excel / JSON…",
            self.import_excel,
            icon=FluentIcon.FOLDER_ADD,
            tooltip="支持导入 Excel (.xlsx) 或一次多选多个分组 JSON (.json) 分卷，校验后批量写回 Schinese.dat（覆盖前自动备份）",
        )
        self.export_pack_btn = make_button(
            "导出纯汉化包…",
            self.export_schinese_only,
            icon=FluentIcon.ZIP_FOLDER,
            tooltip="仅导出 Schinese.dat 并保持原目录结构（支持文件夹或 .zip），用于发布精简覆盖汉化包",
        )
        self.clear_zh_btn = make_button(
            "批量清除中文文件…",
            self.clear_chinese_files,
            variant="danger",
            icon=FluentIcon.DELETE,
            tooltip="批量删除当前目录或整个父文件夹下的 Schinese.dat（不触碰 English.dat）",
        )
        for btn in (
            self.open_manual_btn,
            self.export_excel_btn,
            self.import_excel_btn,
            self.export_pack_btn,
            self.clear_zh_btn,
        ):
            toolbar_layout.addWidget(btn)

        # Filter & selection bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.status_filter = ComboBox()
        self.status_filter.setMinimumWidth(168)
        for code, label in _STATUS_FILTERS:
            self.status_filter.addItem(label, userData=code)
        self.status_filter.currentIndexChanged.connect(self._apply_filters)

        self.search_input = SearchLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("按路径关键词筛选… (Ctrl+F)")
        self.search_input.textChanged.connect(lambda _t: self._search_debounce_timer.start())

        filter_bar.addWidget(QLabel("状态："))
        filter_bar.addWidget(self.status_filter)
        filter_bar.addWidget(self.search_input, 1)
        filter_bar.addWidget(make_button("全选当前", self.select_all_visible, variant="subtle"))
        filter_bar.addWidget(make_button("反选", self.invert_visible_selection, variant="subtle"))
        filter_bar.addWidget(make_button("清空勾选", self.clear_selection, variant="subtle"))

        self.summary = QLabel("请选择父文件夹后点击“扫描刷新”，或从“版本对照”页送入项目。")
        self.summary.setObjectName("statusPill")
        self.summary.setWordWrap(True)
        self.progress_bar = SegmentedProgressBar()
        self.progress_bar.setHidden(True)

        # Left pane: Folder Tree
        self.folder_tree = TreeWidget()
        self.folder_tree.setBorderVisible(True)
        self.folder_tree.setBorderRadius(8)
        disable_smooth_scroll(self.folder_tree)
        self.folder_tree.setHeaderLabels(("目录树（已译/总数）",))
        self.folder_tree.setAlternatingRowColors(False)
        self.folder_tree.currentItemChanged.connect(self._on_folder_selected)

        tree_card = make_card()
        tree_layout = QVBoxLayout(tree_card)
        tree_layout.setContentsMargins(10, 10, 10, 10)
        tree_layout.setSpacing(6)
        tree_title = QLabel("子目录导航")
        tree_title.setObjectName("sectionTitle")
        tree_layout.addWidget(tree_title)
        tree_layout.addWidget(self.folder_tree, 1)

        # Right pane: Checkable files table
        self.table = TableWidget()
        self.table.setColumnCount(4)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        disable_smooth_scroll(self.table)
        self.table.setHorizontalHeaderLabels(("选择", "English.dat 相对路径", "翻译状态", "进度"))
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 56)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 156)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(3, 86)
        self.table.itemChanged.connect(self._on_item_check_changed)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self.table.viewport().installEventFilter(self)

        table_card = make_card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(10, 10, 10, 10)
        table_layout.setSpacing(6)
        table_title = QLabel("项目列表（双击可直接进入人工汉化；点击首列勾选）")
        table_title.setObjectName("sectionTitle")
        table_layout.addWidget(table_title)
        table_layout.addWidget(self.table, 1)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(tree_card)
        self.main_splitter.addWidget(table_card)
        self.main_splitter.setStretchFactor(0, 2)
        self.main_splitter.setStretchFactor(1, 5)
        self.main_splitter.setSizes([250, 700])
        saved = self._prefs.splitter_state("workshop/splitter")
        if saved:
            self.main_splitter.restoreState(saved)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(path_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(self.banner_card)
        layout.addWidget(toolbar_card)
        layout.addLayout(filter_bar)
        layout.addWidget(self.summary)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.main_splitter, 1)

    @property
    def all_entries(self) -> list[WorkshopEntry]:
        return list(self._all_entries)

    @property
    def visible_entries(self) -> list[WorkshopEntry]:
        return list(self._visible_entries)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.table.viewport()
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            index = self.table.indexAt(event.position().toPoint())
            if index.isValid() and index.column() == 0 and 0 <= index.row() < len(self._visible_entries):
                cell = self.table.item(index.row(), 0)
                if cell is not None:
                    next_state = (
                        Qt.CheckState.Unchecked
                        if cell.checkState() == Qt.CheckState.Checked
                        else Qt.CheckState.Checked
                    )
                    cell.setCheckState(next_state)
                    return True
        return super().eventFilter(watched, event)

    def _set_busy(self, busy: bool, *, scan_label: str = "扫描中…") -> None:
        self.browse_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText(scan_label if busy else "扫描刷新")
        self.restore_full_btn.setEnabled(not busy)
        self.workshop_path.setEnabled(not busy)
        for btn in (
            self.open_manual_btn,
            self.export_excel_btn,
            self.import_excel_btn,
            self.export_pack_btn,
            self.clear_zh_btn,
        ):
            btn.setEnabled(not busy)

    def _browse_root(self) -> None:
        if self._runner.is_running:
            return
        start_dir = self.workshop_path.text().strip() or self._prefs.workshop_path_str()
        selected = QFileDialog.getExistingDirectory(self, "选择父文件夹", start_dir)
        if selected:
            self.workshop_path.setText(selected)
            if self._prefs.auto_scan_enabled():
                self.scan()

    def scan(self) -> None:
        if self._runner.is_running:
            return
        text = self.workshop_path.text().strip()
        if not text:
            QMessageBox.information(self, "选择文件夹", "请先选择父文件夹。")
            return
        root = Path(text)
        if not root.is_dir():
            QMessageBox.warning(self, "扫描失败", f"文件夹不存在：{root}")
            return

        self._set_busy(True)
        self.loading_banner.start(f"正在扫描：{root.name or root} …")

        def _work(progress_cb, cancel_check):
            return scan_workshop_entries(root, progress_cb=progress_cb, cancel_check=cancel_check)

        def _done(entries: list[WorkshopEntry]) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self._root = root
            self._prefs.set_workshop_root(str(root))
            self._all_entries = entries
            self._checked_sources = set()
            self._selected_folder = Path(".")
            self._comparison_mode = False
            self._comparison_differences = {}
            self.banner_card.setHidden(True)
            self._rebuild_folder_tree()
            self._apply_filters()
            self.notify_requested.emit(f"扫描完成：共找到 {len(entries)} 个 English.dat", "success")

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "目录扫描失败",
                message,
                context={"目标父文件夹": str(root)},
                tb_text=tb_text,
                area="WorkshopScan",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消目录扫描", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def wait_for_scan(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    def wait_for_task(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    def refresh_theme(self) -> None:
        """Update table status tints in-place without resetting selection or scroll offset."""
        tint_map = {
            TranslationStatus.TRANSLATED: theme_brush("success"),
            TranslationStatus.PARTIAL: theme_brush("warning"),
            TranslationStatus.UNTRANSLATED_PLACEHOLDER: theme_brush("orange"),
            TranslationStatus.NEEDS_CHECK: theme_brush("danger"),
        }
        self.table.blockSignals(True)
        try:
            for row, entry in enumerate(self._visible_entries):
                status_item = self.table.item(row, 2)
                if status_item is not None:
                    tint = tint_map.get(entry.status)
                    status_item.setBackground(tint if tint is not None else QBrush())
        finally:
            self.table.blockSignals(False)
        self.progress_bar.update()

    def load_comparison_items(
        self,
        new_root: Path,
        differences: list[FileDifference],
        *,
        summary_note: str = "",
    ) -> bool:
        """Load a subset of files forwarded from Version Comparison into the folder-tree workspace."""
        valid = [diff for diff in differences if diff.new_path is not None and diff.new_path.is_file()]
        if not valid:
            QMessageBox.information(self, "没有可导入项目", "所选版本对照结果中没有新版 English.dat。")
            return False

        self._root = Path(new_root)
        self.workshop_path.setText(str(self._root))
        self._all_entries = [inspect_workshop_file(diff.new_path, diff.relative_path) for diff in valid]
        self._checked_sources = {entry.source for entry in self._all_entries}
        self._selected_folder = Path(".")
        self._comparison_mode = True
        self._comparison_differences = {diff.new_path: diff for diff in valid}
        self.banner_label.setText(
            summary_note or f"当前视图：来自“版本对照”导入的 {len(self._all_entries)} 个项目（已默认全选，目录树仅展示相关子目录）。"
        )
        self.banner_card.setHidden(False)
        self.status_filter.setCurrentIndex(0)
        self.search_input.clear()
        self._rebuild_folder_tree()
        self._apply_filters()
        return True

    def _rebuild_folder_tree(self) -> None:
        self.folder_tree.blockSignals(True)
        self.folder_tree.clear()
        if self._root is None:
            self.folder_tree.blockSignals(False)
            return

        totals: Counter[Path] = Counter()
        translated: Counter[Path] = Counter()
        for entry in self._all_entries:
            folder = entry.relative_path.parent
            is_done = entry.status is TranslationStatus.TRANSLATED
            totals[Path(".")] += 1
            if is_done:
                translated[Path(".")] += 1
            current = Path(".")
            for part in folder.parts:
                current = current / part
                totals[current] += 1
                if is_done:
                    translated[current] += 1

        root_name = self._root.name or str(self._root)
        root_item = QTreeWidgetItem([f"{root_name} ({translated[Path('.')]}/{totals[Path('.')]})"])
        root_item.setData(0, Qt.ItemDataRole.UserRole, Path("."))
        self.folder_tree.addTopLevelItem(root_item)

        nodes: dict[Path, QTreeWidgetItem] = {Path("."): root_item}
        for folder_path in sorted((p for p in totals if p != Path(".")), key=lambda p: (len(p.parts), str(p).lower())):
            parent_item = nodes.get(folder_path.parent, root_item)
            label = f"{folder_path.name} ({translated[folder_path]}/{totals[folder_path]})"
            node = QTreeWidgetItem([label])
            node.setData(0, Qt.ItemDataRole.UserRole, folder_path)
            node.setToolTip(0, str(folder_path))
            parent_item.addChild(node)
            nodes[folder_path] = node

        root_item.setExpanded(True)
        for idx in range(root_item.childCount()):
            root_item.child(idx).setExpanded(True)

        target_node = nodes.get(self._selected_folder or Path("."), root_item)
        self.folder_tree.setCurrentItem(target_node)
        self.folder_tree.blockSignals(False)

    def _on_folder_selected(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current is None:
            return
        folder = current.data(0, Qt.ItemDataRole.UserRole)
        next_folder = folder if isinstance(folder, Path) else Path(".")
        if next_folder == self._selected_folder and not self._folder_debounce_timer.isActive():
            return
        self._selected_folder = next_folder
        now = time.monotonic()
        if not self._folder_debounce_timer.isActive() and (now - self._last_folder_apply_ts) >= 0.08:
            self._last_folder_apply_ts = now
            self._apply_filters()
        else:
            self._folder_debounce_timer.start()

    def _flush_folder_selection(self) -> None:
        self._last_folder_apply_ts = time.monotonic()
        self._apply_filters()

    def _apply_filters(self) -> None:
        self._folder_debounce_timer.stop()
        self._search_debounce_timer.stop()
        folder = self._selected_folder or Path(".")
        folder_parts = () if folder == Path(".") else folder.parts
        folder_depth = len(folder_parts)
        mode = self.status_filter.currentData()
        keyword = self.search_input.text().strip().casefold()

        visible: list[WorkshopEntry] = []
        for entry in self._all_entries:
            if folder_depth:
                eparts = entry.relative_path.parent.parts
                if len(eparts) < folder_depth or eparts[:folder_depth] != folder_parts:
                    continue
            if mode != "all":
                if mode == "untranslated_all" and not entry.is_untranslated:
                    continue
                elif mode == "untranslated_missing" and entry.status is not TranslationStatus.UNTRANSLATED:
                    continue
                elif mode == "untranslated_placeholder" and entry.status is not TranslationStatus.UNTRANSLATED_PLACEHOLDER:
                    continue
                elif mode == "partial" and entry.status is not TranslationStatus.PARTIAL:
                    continue
                elif mode == "translated" and entry.status is not TranslationStatus.TRANSLATED:
                    continue
                elif mode == "needs_check" and entry.status is not TranslationStatus.NEEDS_CHECK:
                    continue
            if keyword and keyword not in str(entry.relative_path).casefold():
                continue
            visible.append(entry)

        self._visible_entries = visible

        tint_map = {
            TranslationStatus.TRANSLATED: theme_brush("success"),
            TranslationStatus.PARTIAL: theme_brush("warning"),
            TranslationStatus.UNTRANSLATED_PLACEHOLDER: theme_brush("orange"),
            TranslationStatus.NEEDS_CHECK: theme_brush("danger"),
        }
        check_flags = (
            Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
        )
        checked_sources = self._checked_sources

        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(visible))
            for row, entry in enumerate(visible):
                check_item = QTableWidgetItem("")
                check_item.setFlags(check_flags)
                check_item.setCheckState(
                    Qt.CheckState.Checked if entry.source in checked_sources else Qt.CheckState.Unchecked
                )
                self.table.setItem(row, 0, check_item)

                path_item = QTableWidgetItem(str(entry.relative_path))
                path_item.setToolTip(str(entry.source))
                status_item = QTableWidgetItem(str(entry.status))
                progress_item = QTableWidgetItem(entry.progress_text)
                tint = tint_map.get(entry.status)
                if tint is not None:
                    status_item.setBackground(tint)
                self.table.setItem(row, 1, path_item)
                self.table.setItem(row, 2, status_item)
                self.table.setItem(row, 3, progress_item)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
        self._update_summary()

    def _on_item_check_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if not 0 <= row < len(self._visible_entries):
            return
        source = self._visible_entries[row].source
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_sources.add(source)
        else:
            self._checked_sources.discard(source)
        self._update_summary()

    def _update_summary(self) -> None:
        if not self._all_entries:
            self.summary.setText("当前目录没有找到 English.dat。")
            self.progress_bar.setHidden(True)
            return
        counts = Counter(e.status for e in self._all_entries)
        untranslated = counts[TranslationStatus.UNTRANSLATED] + counts[TranslationStatus.UNTRANSLATED_PLACEHOLDER]
        folder_text = "全部目录" if (self._selected_folder in (None, Path("."))) else str(self._selected_folder)
        self.summary.setText(
            f"目录 [{folder_text}] 显示 {len(self._visible_entries)} / {len(self._all_entries)} 项  ｜  "
            f"已勾选 {len(self._checked_sources)} 项  ｜  "
            f"总计：已译 {counts[TranslationStatus.TRANSLATED]}，部分 {counts[TranslationStatus.PARTIAL]}，"
            f"未译 {untranslated}，需核对 {counts[TranslationStatus.NEEDS_CHECK]}"
        )
        self.progress_bar.setHidden(False)
        self.progress_bar.set_counts(
            translated=counts[TranslationStatus.TRANSLATED],
            partial=counts[TranslationStatus.PARTIAL],
            placeholder=counts[TranslationStatus.UNTRANSLATED_PLACEHOLDER],
            needs_check=counts[TranslationStatus.NEEDS_CHECK],
            total=len(self._all_entries),
        )

    def select_all_visible(self) -> None:
        self.table.blockSignals(True)
        for row, entry in enumerate(self._visible_entries):
            self._checked_sources.add(entry.source)
            self.table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        self.table.blockSignals(False)
        self._update_summary()

    def invert_visible_selection(self) -> None:
        self.table.blockSignals(True)
        for row, entry in enumerate(self._visible_entries):
            cell = self.table.item(row, 0)
            if cell.checkState() == Qt.CheckState.Checked:
                self._checked_sources.discard(entry.source)
                cell.setCheckState(Qt.CheckState.Unchecked)
            else:
                self._checked_sources.add(entry.source)
                cell.setCheckState(Qt.CheckState.Checked)
        self.table.blockSignals(False)
        self._update_summary()

    def clear_selection(self) -> None:
        self._checked_sources.clear()
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._update_summary()

    def _checked_entries(self) -> list[WorkshopEntry]:
        return [entry for entry in self._all_entries if entry.source in self._checked_sources]

    def _on_row_double_clicked(self, row: int, column: int) -> None:
        if column == 0 or not 0 <= row < len(self._visible_entries):
            return
        entry = self._visible_entries[row]
        self._emit_open_manual([entry], title="批量处理单文件")

    def open_in_manual(self) -> None:
        chosen = self._checked_entries()
        if not chosen:
            row = self.table.currentRow()
            if 0 <= row < len(self._visible_entries):
                chosen = [self._visible_entries[row]]
        if not chosen:
            QMessageBox.information(self, "请先选择项目", "请勾选一个或多个文件，或先选中表格中的一行。")
            return
        title = "版本对照批量队列" if self._comparison_mode else "批量处理队列"
        self._emit_open_manual(chosen, title=title)

    def _emit_open_manual(self, entries: list[WorkshopEntry], *, title: str) -> None:
        queue_items = [
            ManualQueueItem(
                source=entry.source,
                relative_path=entry.relative_path,
                difference=self._comparison_differences.get(entry.source),
            )
            for entry in entries
        ]
        root_label = str(self._root) if self._root else ""
        self.open_manual_requested.emit(queue_items, root_label, title)

    def refresh_saved_file(self, source: Path) -> None:
        """Refresh a single entry's translation progress after ManualPage saves Schinese.dat."""
        if not self._all_entries:
            return
        updated = False
        for idx, entry in enumerate(self._all_entries):
            if entry.source == source:
                self._all_entries[idx] = inspect_workshop_file(entry.source, entry.relative_path)
                updated = True
                break
        if updated:
            self._rebuild_folder_tree()
            self._apply_filters()

    def export_excel(self) -> None:
        if self._runner.is_running:
            return
        if not self._all_entries:
            QMessageBox.information(self, "请先扫描", "请先扫描父文件夹或从版本对照导入项目。")
            return
        checked = self._checked_entries()
        if not checked and not self._visible_entries:
            QMessageBox.information(self, "没有可导出项", "当前筛选列表为空，且没有勾选项目。")
            return

        last_fmt = self._prefs.workshop_export_format()
        dialog = ExcelExportDialog(
            self,
            checked_count=len(checked),
            visible_count=len(self._visible_entries),
            has_review_context=bool(self._comparison_differences),
            default_format=last_fmt,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        fmt = dialog.selected_format()
        self._prefs.set_workshop_export_format(fmt)
        self._prefs.sync()
        target_entries = list(checked if dialog.selected_scope() == "checked" else self._visible_entries)
        row_filter = dialog.selected_row_filter()
        differences = dict(self._comparison_differences)
        base_dir = self._root.parent if self._root else Path.cwd()
        stem = self._root.name if self._root and self._root.name else "unturned_localization"

        if fmt == "json":
            default_name = str(base_dir / f"{stem}_zh.json")
            save_path, _ = QFileDialog.getSaveFileName(self, "导出分组 JSON 文件（推荐给 AI 翻译）", default_name, "分组 JSON (*.json)")
            if not save_path:
                return
            include_rules = dialog.include_json_rules()
            include_item_id = dialog.include_json_item_id()
            include_review = dialog.include_json_review_context()
            split_max = dialog.selected_json_split()

            self._set_busy(True, scan_label="导出中…")
            self.loading_banner.start(f"正在导出分组 JSON（共 {len(target_entries)} 个文件）…")

            def _work_json(_progress_cb, _cancel_check):
                return export_entries_to_json(
                    target_entries,
                    Path(save_path),
                    row_filter=row_filter,
                    differences=differences,
                    include_rules=include_rules,
                    include_item_id=include_item_id,
                    include_review_context=include_review,
                    split_max_entries=split_max,
                )

            def _done_json(jres) -> None:
                self.loading_banner.finish()
                self._set_busy(False)
                if len(jres.output_paths) == 1:
                    loc_text = str(jres.output_paths[0])
                else:
                    preview = "\n".join(str(p) for p in jres.output_paths[:6])
                    if len(jres.output_paths) > 6:
                        preview += f"\n... 共 {len(jres.output_paths)} 个分卷文件"
                    loc_text = f"共拆分 {len(jres.output_paths)} 卷：\n{preview}"
                msg = (
                    f"已导出分组 JSON：{jres.file_count} 个文件、共 {jres.entry_count} 条记录：\n{loc_text}\n\n"
                    f"提示：文件头部已内置详细翻译规则，可直接发送给豆包 / DeepSeek / ChatGPT / Gemini 等 AI 翻译；"
                    f"译完后点击“导入 Excel / JSON…”可一次多选全部分卷导回。"
                )
                QMessageBox.information(self, "导出完成", msg)

            def _fail_json(message: str, tb_text: str = "") -> None:
                self.loading_banner.finish()
                self._set_busy(False)
                show_error_dialog(
                    self,
                    "导出分组 JSON 失败",
                    message,
                    context={"输出路径": save_path, "导出文件数": len(target_entries)},
                    tb_text=tb_text,
                    area="WorkshopExportJson",
                )

            def _cancel_json() -> None:
                self.loading_banner.finish()
                self._set_busy(False)
                self.notify_requested.emit("已取消导出分组 JSON", "warning")

            self._runner.start(_work_json, on_finished=_done_json, on_failed=_fail_json, on_cancelled=_cancel_json)
            return

        columns = dialog.selected_columns()
        if not columns:
            QMessageBox.warning(self, "未选择列", "请至少勾选一个要导出的列。")
            return

        default_name = str(base_dir / f"{stem}.xlsx")
        save_path, _ = QFileDialog.getSaveFileName(self, "导出 Excel 文件", default_name, "Excel 工作簿 (*.xlsx)")
        if not save_path:
            return

        self._set_busy(True, scan_label="导出中…")
        self.loading_banner.start(f"正在导出 Excel 工作簿（共 {len(target_entries)} 个文件）…")

        def _work_xlsx(_progress_cb, _cancel_check):
            return export_entries_to_xlsx(
                target_entries,
                Path(save_path),
                columns=columns,
                row_filter=row_filter,
                review_differences=differences,
            )

        def _done_xlsx(result) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            msg = f"已导出 {result.file_count} 个文件、共 {result.row_count} 条记录到：\n{result.output_path}"
            if result.skipped_files:
                msg += f"\n\n跳过 {len(result.skipped_files)} 个异常文件：\n" + "\n".join(result.skipped_files[:5])
            QMessageBox.information(self, "导出完成", msg)

        def _fail_xlsx(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "导出 Excel 失败",
                message,
                context={"输出路径": save_path, "导出文件数": len(target_entries)},
                tb_text=tb_text,
                area="WorkshopExportExcel",
            )

        def _cancel_xlsx() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消导出 Excel", "warning")

        self._runner.start(_work_xlsx, on_finished=_done_xlsx, on_failed=_fail_xlsx, on_cancelled=_cancel_xlsx)

    def import_excel(self) -> None:
        if self._runner.is_running:
            return
        if self._root is None or not self._root.is_dir():
            QMessageBox.information(self, "先选择父文件夹", "请先选择并扫描目标父文件夹，再导入译文文件。")
            return
        file_paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要导回的译文文件（支持多选 JSON 分卷或单个 Excel）",
            str(self._root.parent),
            "支持的文件 (*.json *.xlsx);;分组 JSON 译文（可多选分卷） (*.json);;Excel 工作簿 (*.xlsx)",
        )
        if not file_paths:
            return
        selected = [Path(p) for p in file_paths]
        exts = {p.suffix.lower() for p in selected}
        if len(exts) > 1:
            QMessageBox.warning(self, "格式混选", "一次导入请仅选择同一种格式（全部选 .json 分卷，或选择单个 .xlsx）。")
            return
        if ".xlsx" in exts and len(selected) > 1:
            QMessageBox.warning(self, "不支持多选 Excel", "Excel 一次仅支持导入单个 .xlsx 文件；如需分卷批量导入请使用分组 JSON。")
            return

        dialog = ExcelImportPreviewDialog(self, self._root, selected)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.plan is None:
            return

        plan = dialog.plan
        fmt_label = "JSON" if ".json" in exts else "Excel"
        snapshot = list(self._all_entries)

        self._set_busy(True, scan_label="导入中…")
        self.loading_banner.start(f"正在写入 {len(plan.file_plans)} 个 Schinese.dat 并刷新状态…")

        def _work(progress_cb, cancel_check):
            written, failed = apply_xlsx_import(plan)
            refreshed = (
                refresh_workshop_entries(snapshot, progress_cb=progress_cb, cancel_check=cancel_check)
                if snapshot
                else []
            )
            return written, failed, refreshed

        def _done(payload) -> None:
            written, failed, refreshed = payload
            self.loading_banner.finish()
            self._set_busy(False)
            if refreshed:
                self._all_entries = refreshed
                self._rebuild_folder_tree()
                self._apply_filters()
            note = f"{fmt_label} 导入完成：成功写入 {written} 个 Schinese.dat，失败 {len(failed)} 个。"
            if failed:
                note += "\n\n失败项：\n" + "\n".join(f"{p}: {e}" for p, e in failed[:5])
            QMessageBox.information(self, f"{fmt_label} 导入结果", note)

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                f"{fmt_label} 导入失败",
                message,
                context={"目标父文件夹": str(self._root), "源文件数": len(selected)},
                tb_text=tb_text,
                area="WorkshopImport",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit(f"已取消 {fmt_label} 状态刷新", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def export_schinese_only(self) -> None:
        if self._runner.is_running:
            return
        if self._root is None or not self._root.is_dir():
            QMessageBox.information(self, "先选择父文件夹", "请先选择并扫描父文件夹，再导出纯汉化包。")
            return

        dialog = SchinesePackExportDialog(
            self,
            root=self._root,
            current_subfolder=self._selected_folder,
            checked_entries=self._checked_entries(),
            visible_entries=self._visible_entries,
            all_entries=self._all_entries,
            comparison_mode=self._comparison_mode,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.collection is None:
            return
        if not dialog.collection.items:
            return

        mode = dialog.selected_mode()
        root_name = self._root.name or "Schinese_Pack"
        if mode == "zip":
            default_zip = str(self._root.parent / f"{root_name}_Schinese.zip")
            chosen, _ = QFileDialog.getSaveFileName(self, "保存纯汉化包 (.zip)", default_zip, "ZIP 压缩包 (*.zip)")
            if not chosen:
                return
            destination = Path(chosen)
            overwrite = True
        else:
            chosen = QFileDialog.getExistingDirectory(self, "选择导出目标文件夹", str(self._root.parent))
            if not chosen:
                return
            destination = Path(chosen)
            overwrite = dialog.overwrite_existing()

        source_root = self._root
        pack_items = tuple(dialog.collection.items)
        wrap_root = dialog.wrap_with_root_name()

        self._set_busy(True, scan_label="导出中…")
        self.loading_banner.start(f"正在打包导出 {len(pack_items)} 个 Schinese.dat…")

        def _work(_progress_cb, _cancel_check):
            return export_schinese_pack(
                source_root,
                pack_items,
                destination,
                mode=mode,
                wrap_with_root_name=wrap_root,
                overwrite=overwrite,
            )

        def _done(result) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            if mode == "zip":
                summary = (
                    f"已打包导出 {result.exported_count} 个文件（原文件总计 {format_bytes(result.total_bytes)}），"
                    f"压缩包大小 {format_bytes(result.output_path.stat().st_size)}：\n{result.output_path}"
                )
                open_target = result.output_path.parent
            else:
                parts = [f"新增 {result.created_count} 个"]
                if result.overwritten_count:
                    parts.append(f"覆盖 {result.overwritten_count} 个")
                if result.skipped_existing_count:
                    parts.append(f"跳过已存在 {result.skipped_existing_count} 个")
                summary = (
                    f"已导出 {result.exported_count} 个文件（{'，'.join(parts)}，"
                    f"总计 {format_bytes(result.total_bytes)}）到：\n{result.output_path}"
                )
                open_target = result.output_path

            if result.errors:
                summary += f"\n\n失败 {len(result.errors)} 项：\n" + "\n".join(
                    f"{rel}: {err}" for rel, err in result.errors[:5]
                )

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("导出纯汉化包完成")
            box.setText(summary)
            open_btn = box.addButton("打开导出目录", QMessageBox.ButtonRole.ActionRole)
            box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
            box.exec()
            if box.clickedButton() is open_btn:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(open_target)))

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "导出纯汉化包失败",
                message,
                context={"父文件夹": str(source_root), "目标路径": str(destination), "输出模式": mode},
                tb_text=tb_text,
                area="WorkshopExportPack",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消导出纯汉化包", "warning")

        self._runner.start(_work, on_finished=_done, on_failed=_fail, on_cancelled=_cancelled)

    def clear_chinese_files(self) -> None:
        if self._runner.is_running:
            return
        if self._root is None or not self._root.is_dir():
            QMessageBox.information(self, "先选择父文件夹", "请先选择并扫描父文件夹。")
            return
        dialog = ClearChineseDialog(self, self._root, self._selected_folder)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.targets:
            return

        targets = list(dialog.targets)
        allowed_root = dialog.target_dir()
        snapshot = list(self._all_entries)

        self._set_busy(True, scan_label="清除中…")
        self.loading_banner.start(f"正在批量清除 {len(targets)} 个 Schinese.dat 并刷新状态…")

        def _work(progress_cb, cancel_check):
            deleted, errors = delete_schinese_files(targets, allowed_root=allowed_root)
            refreshed = (
                refresh_workshop_entries(snapshot, progress_cb=progress_cb, cancel_check=cancel_check)
                if snapshot
                else []
            )
            return deleted, errors, refreshed

        def _done(payload) -> None:
            deleted, errors, refreshed = payload
            self.loading_banner.finish()
            self._set_busy(False)
            if refreshed:
                self._all_entries = refreshed
                self._rebuild_folder_tree()
                self._apply_filters()
            msg = f"已清除 {deleted} 个 Schinese.dat 文件，失败 {len(errors)} 个。"
            if errors:
                msg += "\n\n失败项：\n" + "\n".join(f"{p}: {e}" for p, e in errors[:5])
            QMessageBox.information(self, "批量清除完成", msg)

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "批量清除中文文件失败",
                message,
                context={"清除目录": str(allowed_root), "目标文件数": len(targets)},
                tb_text=tb_text,
                area="WorkshopClear",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消清除后刷新", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def focus_search(self) -> None:
        self.search_input.setFocus()
        self.search_input.selectAll()

    def apply_shortcut_hints(self, bindings: dict[str, str]) -> None:
        from .shortcuts import display_sequence

        def _fmt(aid: str) -> str:
            s = display_sequence(bindings.get(aid, ""))
            return f" ({s})" if s else ""

        self.open_manual_btn.setToolTip(f"打开勾选或当前选中的条目进入人工汉化{_fmt('pages.open_manual')}")
        self.scan_btn.setToolTip(f"重新扫描当前父文件夹{_fmt('global.scan_refresh')}")
        self.search_input.setPlaceholderText(f"按路径关键词筛选…{_fmt('global.focus_search')}")

    def closeEvent(self, event) -> None:
        self._runner.stop_and_wait(2000)
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._runner.stop_and_wait(2000)
        self._prefs.set_splitter_state("workshop/splitter", self.main_splitter.saveState())
        self._prefs.sync()
