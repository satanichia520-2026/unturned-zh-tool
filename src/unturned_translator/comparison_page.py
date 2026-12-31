"""Streamlined version comparison screen: filter, copy unchanged old translations, and route to batch/manual."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSplitter,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    LineEdit,
    SearchLineEdit,
    TreeWidget,
)

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.comparison import (
    Change,
    ComparisonInspection,
    FileDifference,
    KeyChange,
    RecommendedAction,
    compare_and_inspect_files,
    compare_and_inspect_folders,
    compare_keys,
    copy_old_translation,
    direct_copy_candidates,
    inspect_differences,
)
from .error_dialog import show_error_dialog
from .manual_page import ManualQueueItem
from .preferences import AppPreferences
from .ui_style import FlowLayout, disable_smooth_scroll, make_button, make_card, theme_brush


_FILTER_OPTIONS = (
    ("all", "全部状态"),
    ("to_translate", "需翻译（修改+新增）"),
    ("modified", "仅修改"),
    ("added", "仅新增"),
    ("direct_copy", "可直接复制有效旧译"),
    ("old_placeholder", "旧译仅英文占位"),
    ("keep_new", "新版已有中文"),
    ("needs_check", "需人工核对"),
    ("unchanged", "仅未变"),
    ("deleted", "仅删除"),
)


class ComparisonPage(QWidget):
    open_manual_requested = Signal(list, str, str)  # list[ManualQueueItem], root_label, queue_title
    send_to_workshop_requested = Signal(object, list, str)  # new_root: Path, diffs: list[FileDifference], summary_note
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
        self._browse_buttons: list = []
        self._differences: list[FileDifference] = []
        self._inspections: list[ComparisonInspection] = []
        self._visible_inspections: list[ComparisonInspection] = []
        self._checked_relpaths: set[Path] = set()
        self._last_new_root: Path | None = None
        self._last_filter_ts = 0.0
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(90)
        self._search_timer.timeout.connect(self._apply_filter)

        # Top path card
        self.mode = ComboBox()
        self.mode.addItems(("整个文件夹", "单个 English.dat"))
        self.mode.currentIndexChanged.connect(self._clear_result)

        self.old_path = LineEdit()
        self.new_path = LineEdit()
        self.old_path.setPlaceholderText("选择旧版文件夹（含之前的汉化）")
        self.new_path.setPlaceholderText("选择新版文件夹（更新后的版本）")
        saved_old, saved_new = self._prefs.compare_paths()
        if saved_old:
            self.old_path.setText(saved_old)
        if saved_new:
            self.new_path.setText(saved_new)

        form = QFormLayout()
        form.setContentsMargins(12, 10, 12, 10)
        form.setSpacing(8)
        form.addRow("对照范围", self.mode)
        form.addRow("旧版路径", self._path_row(self.old_path))
        form.addRow("新版路径", self._path_row(self.new_path))

        path_card = make_card()
        path_card.setLayout(form)

        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._runner.cancel)

        # Responsive FlowLayout toolbar
        toolbar_card = make_card()
        toolbar_layout = FlowLayout(toolbar_card, margin=10, h_spacing=8, v_spacing=6)
        self.run_button = make_button("开始对照", self.start_compare, variant="primary", icon=FluentIcon.SYNC)
        self.copy_old_button = make_button(
            "复制旧译到新版…",
            self.copy_old_translations,
            icon=FluentIcon.COPY,
            tooltip="对新旧英文完全无变化的文件，直接把旧版有效 Schinese.dat 复制到新版目录",
        )
        self.send_batch_button = make_button(
            "所选项送入批量处理",
            self.send_to_workshop,
            icon=FluentIcon.FOLDER,
            tooltip="将已勾选项目（未勾选则用当前筛选结果）导入“批量处理”页的目录树视图，便于继续筛选或导出 Excel / JSON",
        )
        self.send_manual_button = make_button(
            "所选项送入人工汉化",
            self.send_to_manual,
            icon=FluentIcon.EDIT,
            tooltip="将已勾选项目（未勾选则用当前选中行）直接打开到“人工汉化”页，显示旧版英文/旧版中文参考",
        )
        for btn in (self.run_button, self.copy_old_button, self.send_batch_button, self.send_manual_button):
            toolbar_layout.addWidget(btn)

        self.summary = QLabel("选择旧版和新版的对应目录或 English.dat 后点击“开始对照”。")
        self.summary.setObjectName("statusPill")
        self.summary.setWordWrap(True)

        # Filter & selection bar
        self.filter_combo = ComboBox()
        self.filter_combo.setMinimumWidth(168)
        for code, label in _FILTER_OPTIONS:
            self.filter_combo.addItem(label, userData=code)
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)

        self.search_input = SearchLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("按相对路径关键词筛选… (Ctrl+F)")
        self.search_input.textChanged.connect(self._on_search_changed)

        self.filter_summary = QLabel("")
        self.filter_summary.setObjectName("mutedHint")

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        filter_bar.addWidget(QLabel("筛选："))
        filter_bar.addWidget(self.filter_combo)
        filter_bar.addWidget(self.search_input, 1)
        filter_bar.addWidget(make_button("全选当前", self.select_all_visible, variant="subtle"))
        filter_bar.addWidget(make_button("勾选可复制旧译", self.select_direct_copy, variant="subtle"))
        filter_bar.addWidget(make_button("清空勾选", self.clear_selection, variant="subtle"))
        filter_bar.addWidget(self.filter_summary)

        # Results tree
        self.results = TreeWidget()
        self.results.setBorderVisible(True)
        self.results.setBorderRadius(8)
        disable_smooth_scroll(self.results)
        self.results.setHeaderLabels(("选择", "状态", "相对路径", "旧版中文", "新版中文", "变更键", "建议操作"))
        self.results.setRootIsDecorated(False)
        self.results.setAlternatingRowColors(False)
        res_header = self.results.header()
        res_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.results.setColumnWidth(0, 52)
        self.results.setColumnWidth(1, 70)
        res_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.results.setColumnWidth(3, 82)
        self.results.setColumnWidth(4, 72)
        self.results.setColumnWidth(5, 110)
        self.results.setColumnWidth(6, 132)
        res_header.setStretchLastSection(False)
        self.results.currentItemChanged.connect(self._show_keys)
        self.results.itemChanged.connect(self._on_result_check_changed)
        self.results.itemDoubleClicked.connect(self._on_result_double_clicked)
        self.results.viewport().installEventFilter(self)

        results_card = make_card()
        results_layout = QVBoxLayout(results_card)
        results_layout.setContentsMargins(10, 10, 10, 10)
        results_layout.setSpacing(6)
        res_title = QLabel("文件对照结果（双击某行可直接进入人工汉化；点击首列勾选）")
        res_title.setObjectName("sectionTitle")
        results_layout.addWidget(res_title)
        results_layout.addWidget(self.results, 1)

        # Key diff panel
        self.key_summary = QLabel("点击上方文件查看逐键英文/中文差异。")
        self.key_summary.setObjectName("sectionTitle")
        self.keys = TreeWidget()
        self.keys.setBorderVisible(True)
        self.keys.setBorderRadius(8)
        disable_smooth_scroll(self.keys)
        self.keys.setHeaderLabels(("英文变化", "审核提示", "键", "旧版英文", "新版英文", "旧版中文", "新版中文"))
        self.keys.setRootIsDecorated(False)
        self.keys.setAlternatingRowColors(False)

        keys_card = make_card()
        keys_layout = QVBoxLayout(keys_card)
        keys_layout.setContentsMargins(10, 10, 10, 10)
        keys_layout.setSpacing(6)
        keys_layout.addWidget(self.key_summary)
        keys_layout.addWidget(self.keys, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(results_card)
        self.splitter.addWidget(keys_card)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([340, 210])
        if saved_split := self._prefs.splitter_state("compare/splitter"):
            self.splitter.restoreState(saved_split)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(path_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(toolbar_card)
        layout.addWidget(self.summary)
        layout.addLayout(filter_bar)
        layout.addWidget(self.splitter, 1)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.results.viewport()
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            index = self.results.indexAt(event.position().toPoint())
            if index.isValid() and index.column() == 0:
                item = self.results.topLevelItem(index.row())
                if item is not None and (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    next_state = (
                        Qt.CheckState.Unchecked
                        if item.checkState(0) == Qt.CheckState.Checked
                        else Qt.CheckState.Checked
                    )
                    item.setCheckState(0, next_state)
                    return True
        return super().eventFilter(watched, event)

    def _path_row(self, target: LineEdit) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(target, 1)
        btn = make_button("浏览…", lambda: self._browse(target), icon=FluentIcon.FOLDER)
        self._browse_buttons.append(btn)
        layout.addWidget(btn)
        return row

    def _browse(self, target: LineEdit) -> None:
        if self._runner.is_running:
            return
        start_dir = target.text().strip() or self._prefs.workshop_path_str()
        if self.mode.currentIndex() == 0:
            selected = QFileDialog.getExistingDirectory(self, "选择版本文件夹", start_dir)
        else:
            selected, _ = QFileDialog.getOpenFileName(
                self, "选择 English.dat", start_dir, "English.dat (English.dat)"
            )
        if selected:
            target.setText(selected)

    def _set_busy(self, busy: bool, *, action_label: str = "对照中…") -> None:
        self.mode.setEnabled(not busy)
        self.old_path.setEnabled(not busy)
        self.new_path.setEnabled(not busy)
        for btn in self._browse_buttons:
            btn.setEnabled(not busy)
        self.run_button.setEnabled(not busy)
        self.run_button.setText(action_label if busy else "开始对照")
        self.copy_old_button.setEnabled(not busy)
        self.send_batch_button.setEnabled(not busy)
        self.send_manual_button.setEnabled(not busy)

    def _clear_result(self) -> None:
        if self._runner.is_running:
            return
        self._differences = []
        self._inspections = []
        self._visible_inspections = []
        self._checked_relpaths.clear()
        self._last_new_root = None
        self.results.clear()
        self.keys.clear()
        self.filter_summary.setText("")
        self.key_summary.setText("点击上方文件查看逐键英文/中文差异。")
        self.summary.setText("选择旧版和新版的对应目录或 English.dat 后点击“开始对照”。")
        self.old_path.setPlaceholderText("选择旧版文件夹" if self.mode.currentIndex() == 0 else "选择旧版 English.dat")
        self.new_path.setPlaceholderText("选择新版文件夹" if self.mode.currentIndex() == 0 else "选择新版 English.dat")

    def start_compare(self) -> None:
        if self._runner.is_running:
            return
        if not self.old_path.text().strip() or not self.new_path.text().strip():
            QMessageBox.warning(self, "无法对照", "请先选择旧版和新版路径。")
            return
        old, new = Path(self.old_path.text().strip()), Path(self.new_path.text().strip())
        folder_mode = self.mode.currentIndex() == 0

        self._differences = []
        self._inspections = []
        self._visible_inspections = []
        self._checked_relpaths.clear()
        self._last_new_root = None
        self.results.clear()
        self.keys.clear()
        self._set_busy(True)
        self.loading_banner.start("正在扫描并对照新旧版本…")

        def _work(progress_cb, cancel_check):
            if folder_mode:
                inspections = compare_and_inspect_folders(old, new, progress_cb=progress_cb, cancel_check=cancel_check)
                new_root = new
            else:
                inspections = [compare_and_inspect_files(old, new)]
                new_root = new.parent
            diffs = [item.difference for item in inspections]
            return diffs, inspections, new_root

        def _done(payload) -> None:
            diffs, inspections, new_root = payload
            self.loading_banner.finish()
            self._set_busy(False)
            self._prefs.set_compare_paths(str(old), str(new))
            self._last_new_root = new_root
            self._differences = diffs
            self._apply_inspections(inspections)
            self.notify_requested.emit(f"版本对照完成：共比对 {len(diffs)} 个文件", "success")

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "版本对照失败",
                message,
                context={"旧版路径": str(old), "新版路径": str(new), "对照模式": self.mode.currentText()},
                tb_text=tb_text,
                area="Comparison",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消版本对照", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def wait_for_compare(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    def wait_for_task(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    def refresh_theme(self) -> None:
        """Update status tints in-place without clearing selection, scroll offset, or the key-diff panel."""
        danger_brush = theme_brush("danger")
        warning_brush = theme_brush("warning")
        success_brush = theme_brush("success")
        orange_brush = theme_brush("orange")
        info_brush = theme_brush("info")
        clear_brush = QBrush()

        self.results.blockSignals(True)
        try:
            for idx in range(self.results.topLevelItemCount()):
                row = self.results.topLevelItem(idx)
                inspection = row.data(1, Qt.ItemDataRole.UserRole)
                if inspection is None:
                    continue
                diff = inspection.difference
                tint = clear_brush
                if inspection.action is RecommendedAction.NEEDS_CHECK:
                    tint = danger_brush
                elif diff.change is Change.MODIFIED:
                    tint = warning_brush
                elif inspection.can_direct_copy:
                    tint = success_brush
                elif inspection.action is RecommendedAction.OLD_UNTRANSLATED:
                    tint = orange_brush
                elif diff.change is Change.ADDED:
                    tint = info_brush
                row.setBackground(1, tint)
                row.setBackground(6, tint)
        finally:
            self.results.blockSignals(False)

        self.keys.blockSignals(True)
        try:
            for idx in range(self.keys.topLevelItemCount()):
                krow = self.keys.topLevelItem(idx)
                kchange = krow.data(0, Qt.ItemDataRole.UserRole)
                ktint = self._key_change_tint(kchange)
                krow.setBackground(0, ktint if ktint is not None else clear_brush)
        finally:
            self.keys.blockSignals(False)

    @staticmethod
    def _key_change_tint(change: KeyChange | None) -> QBrush | None:
        if change is KeyChange.CHANGED:
            return theme_brush("warning")
        if change is KeyChange.ADDED:
            return theme_brush("info")
        if change is KeyChange.DELETED:
            return theme_brush("danger")
        return None

    def _refresh_inspections(self) -> None:
        self._apply_inspections(inspect_differences(self._differences))

    def _apply_inspections(self, inspections: list[ComparisonInspection]) -> None:
        self._inspections = inspections
        counts = Counter(item.change for item in self._differences)
        direct_copy = sum(1 for item in self._inspections if item.can_direct_copy)
        placeholders = sum(1 for item in self._inspections if item.action is RecommendedAction.OLD_UNTRANSLATED)
        to_translate = sum(
            1 for item in self._inspections
            if item.action in {RecommendedAction.TRANSLATE_MODIFIED, RecommendedAction.TRANSLATE_ADDED}
        )
        needs_check = sum(1 for item in self._inspections if item.action is RecommendedAction.NEEDS_CHECK)
        parts = [
            f"共 {len(self._differences)} 个文件：未变 {counts[Change.UNCHANGED]}，修改 {counts[Change.MODIFIED]}，"
            f"新增 {counts[Change.ADDED]}，删除 {counts[Change.DELETED]}",
            f"可复制有效旧译 {direct_copy}，需翻译 {to_translate}",
        ]
        if placeholders:
            parts.append(f"旧译英文占位 {placeholders}")
        if needs_check:
            parts.append(f"需核对 {needs_check}")
        self.summary.setText("  ｜  ".join(parts))
        self._apply_filter()

    def _matches_filter(self, item: ComparisonInspection) -> bool:
        mode = self.filter_combo.currentData()
        if mode == "to_translate":
            if item.action not in {RecommendedAction.TRANSLATE_MODIFIED, RecommendedAction.TRANSLATE_ADDED}:
                return False
        elif mode == "modified" and item.difference.change is not Change.MODIFIED:
            return False
        elif mode == "added" and item.difference.change is not Change.ADDED:
            return False
        elif mode == "direct_copy" and not item.can_direct_copy:
            return False
        elif mode == "old_placeholder" and item.action is not RecommendedAction.OLD_UNTRANSLATED:
            return False
        elif mode == "keep_new" and item.action is not RecommendedAction.KEEP_NEW_CHINESE:
            return False
        elif mode == "needs_check" and item.action is not RecommendedAction.NEEDS_CHECK:
            return False
        elif mode == "unchanged" and item.difference.change is not Change.UNCHANGED:
            return False
        elif mode == "deleted" and item.difference.change is not Change.DELETED:
            return False

        keyword = self.search_input.text().strip().casefold()
        if keyword and keyword not in str(item.difference.relative_path).casefold():
            return False
        return True

    def _on_search_changed(self, _text: str) -> None:
        now = time.monotonic()
        if not self._search_timer.isActive() and (now - self._last_filter_ts) >= 0.08:
            self._apply_filter()
        else:
            self._search_timer.start()

    def _apply_filter(self) -> None:
        self._search_timer.stop()
        self._last_filter_ts = time.monotonic()
        self.results.setUpdatesEnabled(False)
        self.results.blockSignals(True)
        try:
            self.results.clear()
            self.keys.clear()
            if not self._inspections:
                self.filter_summary.setText("")
                return

            self._visible_inspections = [item for item in self._inspections if self._matches_filter(item)]
            rows: list[QTreeWidgetItem] = []
            danger_brush = theme_brush("danger")
            warning_brush = theme_brush("warning")
            success_brush = theme_brush("success")
            orange_brush = theme_brush("orange")
            info_brush = theme_brush("info")

            for inspection in self._visible_inspections:
                diff = inspection.difference
                old_zh_label = "有" if inspection.old_chinese_translated else ("英文占位" if inspection.has_old_chinese else "无")
                new_zh_label = "有" if inspection.has_new_chinese else "无"
                values = (
                    "",
                    str(diff.change),
                    str(diff.relative_path),
                    old_zh_label,
                    new_zh_label,
                    inspection.key_change_summary,
                    str(inspection.action),
                )
                row = QTreeWidgetItem(values)
                row.setData(0, Qt.ItemDataRole.UserRole, diff)
                row.setData(1, Qt.ItemDataRole.UserRole, inspection)
                if diff.new_path is not None:
                    row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    row.setCheckState(
                        0,
                        Qt.CheckState.Checked if diff.relative_path in self._checked_relpaths else Qt.CheckState.Unchecked,
                    )
                tooltip = f"旧版：{diff.old_path or '无'}\n新版：{diff.new_path or '无'}"
                if inspection.issue:
                    tooltip += f"\n提示：{inspection.issue}"
                row.setToolTip(2, tooltip)
                row.setToolTip(5, inspection.key_change_summary)
                row.setToolTip(6, str(inspection.action))

                tint: QBrush | None = None
                if inspection.action is RecommendedAction.NEEDS_CHECK:
                    tint = danger_brush
                elif diff.change is Change.MODIFIED:
                    tint = warning_brush
                elif inspection.can_direct_copy:
                    tint = success_brush
                elif inspection.action is RecommendedAction.OLD_UNTRANSLATED:
                    tint = orange_brush
                elif diff.change is Change.ADDED:
                    tint = info_brush
                if tint is not None:
                    row.setBackground(1, tint)
                    row.setBackground(6, tint)
                rows.append(row)

            if rows:
                self.results.addTopLevelItems(rows)
        finally:
            self.results.blockSignals(False)
            self.results.setUpdatesEnabled(True)
        self._update_filter_summary()

    def _on_result_check_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        diff: FileDifference | None = item.data(0, Qt.ItemDataRole.UserRole)
        if diff is None:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._checked_relpaths.add(diff.relative_path)
        else:
            self._checked_relpaths.discard(diff.relative_path)
        self._update_filter_summary()

    def _update_filter_summary(self) -> None:
        self.filter_summary.setText(
            f"显示 {len(self._visible_inspections)} / {len(self._inspections)} 项（已勾 {len(self._checked_relpaths)}）"
        )

    def select_all_visible(self) -> None:
        self.results.blockSignals(True)
        for row in range(self.results.topLevelItemCount()):
            item = self.results.topLevelItem(row)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                diff = item.data(0, Qt.ItemDataRole.UserRole)
                self._checked_relpaths.add(diff.relative_path)
                item.setCheckState(0, Qt.CheckState.Checked)
        self.results.blockSignals(False)
        self._update_filter_summary()

    def select_direct_copy(self) -> None:
        self._checked_relpaths = {item.difference.relative_path for item in self._inspections if item.can_direct_copy}
        self._apply_filter()

    def clear_selection(self) -> None:
        self._checked_relpaths.clear()
        self.results.blockSignals(True)
        for row in range(self.results.topLevelItemCount()):
            item = self.results.topLevelItem(row)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(0, Qt.CheckState.Unchecked)
        self.results.blockSignals(False)
        self._update_filter_summary()

    def _checked_inspections(self) -> list[ComparisonInspection]:
        return [item for item in self._inspections if item.difference.relative_path in self._checked_relpaths]

    def _show_keys(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        self.keys.clear()
        if current is None:
            return
        file_difference = current.data(0, Qt.ItemDataRole.UserRole)
        try:
            rows = compare_keys(file_difference.old_path, file_difference.new_path)
        except (OSError, ValueError) as exc:
            self.key_summary.setText(f"此文件需要人工检查：{exc}")
            return
        changed = sum(row.change is not KeyChange.UNCHANGED for row in rows)
        self.key_summary.setText(f"{file_difference.relative_path}：{len(rows)} 个键，{changed} 个英文键差异。")
        for entry in rows:
            values = (
                str(entry.change), entry.review_status, entry.key,
                entry.old_english or "", entry.new_english or "",
                entry.old_chinese or "", entry.new_chinese or "",
            )
            row = QTreeWidgetItem(values)
            row.setData(0, Qt.ItemDataRole.UserRole, entry.change)
            ktint = self._key_change_tint(entry.change)
            if ktint is not None:
                row.setBackground(0, ktint)
            for column, value in enumerate(values):
                row.setToolTip(column, value)
            self.keys.addTopLevelItem(row)
        for col in (0, 1, 2):
            self.keys.resizeColumnToContents(col)

    def copy_old_translations(self) -> None:
        if self._runner.is_running:
            return
        if not self._differences:
            QMessageBox.information(self, "先进行对照", "请先完成版本对照。")
            return

        checked = self._checked_inspections()
        if checked:
            eligible = [
                item for item in checked
                if item.difference.change is Change.UNCHANGED and item.old_chinese_translated and item.issue is None
            ]
            skipped_checked = len(checked) - len(eligible)
            if not eligible:
                QMessageBox.information(
                    self,
                    "无可复制旧译",
                    "已勾选项目中没有“新旧英文无变化且旧版含有效中文译文”的文件。",
                )
                return
            overwrites = sum(1 for item in eligible if item.has_new_chinese)
            new_copies = len(eligible) - overwrites
            msg = f"将从已勾选中复制 {len(eligible)} 个英文未变文件的旧版 Schinese.dat 到新版目录："
            msg += f"\n• 新建：{new_copies} 个"
            if overwrites:
                msg += f"\n• 覆盖已有新版中文：{overwrites} 个（覆盖前自动生成 .bak 备份）"
            if skipped_checked:
                msg += f"\n• 已跳过 {skipped_checked} 个不符合条件的勾选项（英文有变化、仅英文占位或需核对）"
            msg += "\n\n确认执行复制？"
            if QMessageBox.question(self, "复制所选旧译", msg) != QMessageBox.StandardButton.Yes:
                return
            targets = [(item.difference, item.has_new_chinese) for item in eligible]
        else:
            candidates = direct_copy_candidates(self._inspections)
            if not candidates:
                QMessageBox.information(
                    self,
                    "没有可直接复制的候选",
                    "当前没有“英文未变 + 旧版含有效中文 + 新版尚无 Schinese.dat”的文件。\n"
                    "如需用旧译覆盖新版已有中文，请先勾选对应文件再点击本按钮。",
                )
                return
            msg = (
                f"找到 {len(candidates)} 个安全候选（英文完全未变、旧版有有效中文、新版尚无 Schinese.dat）。\n"
                "将原样复制旧版 Schinese.dat 到对应新版目录，不覆盖任何已有文件。\n\n确认复制？"
            )
            if QMessageBox.question(self, "复制未变旧译", msg) != QMessageBox.StandardButton.Yes:
                return
            targets = [(diff, False) for diff in candidates]

        diffs_snapshot = list(self._differences)
        self._set_busy(True, action_label="复制中…")
        self.loading_banner.start(f"正在复制 {len(targets)} 个旧版 Schinese.dat 到新版目录…")

        def _work(progress_cb, cancel_check):
            success = 0
            errors: list[str] = []
            total = len(targets)
            for idx, (diff, allow_overwrite) in enumerate(targets, 1):
                if cancel_check():
                    break
                try:
                    copy_old_translation(diff, overwrite=allow_overwrite)
                    success += 1
                except (OSError, ValueError) as exc:
                    errors.append(f"{diff.relative_path}: {exc}")
                if idx == total or idx % 20 == 0:
                    progress_cb(idx, total, f"正在复制旧译：{idx} / {total}")
            refreshed = inspect_differences(diffs_snapshot, progress_cb=progress_cb, cancel_check=cancel_check)
            return success, errors, refreshed

        def _done(payload) -> None:
            success, errors, refreshed = payload
            self.loading_banner.finish()
            self._set_busy(False)
            self._apply_inspections(refreshed)
            self.summary.setText(
                f"旧译复制完成：成功 {success}，失败 {len(errors)}。"
                + (" 前几个失败项：" + "; ".join(errors[:3]) if errors else "")
            )
            self.notify_requested.emit(f"旧译复制完成：成功 {success} 个", "success")

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "复制旧译失败",
                message,
                context={"目标文件数": len(targets)},
                tb_text=tb_text,
                area="ComparisonCopy",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self._refresh_inspections()
            self.notify_requested.emit("已停止旧译复制", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def _on_result_double_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if column == 0 or item is None:
            return
        diff: FileDifference | None = item.data(0, Qt.ItemDataRole.UserRole)
        if diff is None:
            return
        self._emit_open_manual([diff])

    def send_to_manual(self) -> None:
        checked = [item.difference for item in self._checked_inspections() if item.difference.new_path is not None]
        if not checked:
            current = self.results.currentItem()
            if current is not None:
                diff: FileDifference = current.data(0, Qt.ItemDataRole.UserRole)
                if diff.new_path is not None:
                    checked = [diff]
        if not checked:
            QMessageBox.information(self, "请选择项目", "请勾选一个或多个新版文件，或先选中结果中的一行。")
            return
        self._emit_open_manual(checked)

    def _emit_open_manual(self, diffs: list[FileDifference]) -> None:
        valid = [d for d in diffs if d.new_path is not None]
        if not valid:
            QMessageBox.information(self, "无法跳转", "已删除文件没有新版 English.dat。")
            return
        items = [ManualQueueItem(d.new_path, d.relative_path, d) for d in valid]
        root_label = str(self._last_new_root or valid[0].new_path.parent)
        self.open_manual_requested.emit(items, root_label, "版本对照队列")

    def send_to_workshop(self) -> None:
        if not self._inspections:
            QMessageBox.information(self, "先进行对照", "请先完成版本对照。")
            return
        checked = [item.difference for item in self._checked_inspections() if item.difference.new_path is not None]
        if checked:
            targets = checked
            source_desc = f"已勾选的 {len(targets)} 个版本对照项目"
        else:
            targets = [item.difference for item in self._visible_inspections if item.difference.new_path is not None]
            source_desc = f"当前筛选结果的 {len(targets)} 个版本对照项目"
        if not targets:
            QMessageBox.information(self, "没有可送入项目", "勾选或筛选结果中没有包含新版 English.dat 的文件。")
            return
        new_root = self._last_new_root or targets[0].new_path.parent
        summary_note = f"当前视图：来自“版本对照”导入的{source_desc}（左侧目录树仅展示相关目录）。"
        self.send_to_workshop_requested.emit(new_root, targets, summary_note)

    def focus_search(self) -> None:
        self.search_input.setFocus()
        self.search_input.selectAll()

    def apply_shortcut_hints(self, bindings: dict[str, str]) -> None:
        from .shortcuts import display_sequence

        def _fmt(aid: str) -> str:
            s = display_sequence(bindings.get(aid, ""))
            return f" ({s})" if s else ""

        self.send_manual_button.setToolTip(f"将勾选或当前选中的条目送入人工汉化{_fmt('pages.open_manual')}")
        self.run_button.setToolTip(f"执行新旧版本对照{_fmt('global.scan_refresh')}")
        self.search_input.setPlaceholderText(f"按相对路径关键词筛选…{_fmt('global.focus_search')}")

    def closeEvent(self, event) -> None:
        self._runner.stop_and_wait(2000)
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._runner.stop_and_wait(2000)
        self._prefs.set_splitter_state("compare/splitter", self.splitter.saveState())
        self._prefs.sync()
