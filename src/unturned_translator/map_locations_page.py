"""Dedicated tab for non-invasive Schinese.dat localization of Unturned GPS/Chart map locations."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    LineEdit,
    SearchLineEdit,
    TableWidget,
)

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.map_locations import (
    LocationCategory,
    MapLocationDocument,
    MapLocationNode,
    export_map_locations_to_json,
    export_map_locations_to_xlsx,
    load_map_locations,
    location_dat_key,
    read_map_locations_from_json,
    read_map_locations_from_xlsx,
    save_map_locations,
)
from .error_dialog import show_error_dialog
from .map_preview_window import MapPreviewWindow
from .preferences import AppPreferences
from .ui_style import FlowLayout, disable_smooth_scroll, make_button, make_card, monospace_font, theme_brush


_CATEGORY_FILTERS = (
    ("all", "全部地名"),
    ("main", "仅主地图区域地名"),
    ("untranslated_main", "仅主地图未翻译"),
    ("translated", "仅已翻译"),
    ("other", "仅其他地名（地图外 / 隐藏 / 旧版）"),
    ("modified", "仅待保存修改项"),
)


class MapLocationsPage(QWidget):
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
        self._doc: MapLocationDocument | None = None
        # node_id -> current Chinese translation text ("" means untranslated / fallback to English)
        self._edits: dict[str, str] = {}
        self._visible_nodes: list[MapLocationNode] = []
        self._preview_window: MapPreviewWindow | None = None

        # Top map folder picker card
        path_card = make_card()
        path_layout = QHBoxLayout(path_card)
        path_layout.setContentsMargins(12, 10, 12, 10)
        path_layout.setSpacing(8)
        self.map_path = LineEdit()
        self.map_path.setPlaceholderText("选择 Unturned 地图根目录（含 Level.hierarchy 或 Environment/Nodes.dat）…")
        last_map = self._prefs.map_locations_root()
        if last_map:
            self.map_path.setText(last_map)
        self.browse_btn = make_button("浏览…", self._browse_map, icon=FluentIcon.FOLDER)
        self.scan_btn = make_button("扫描读取", self.scan, icon=FluentIcon.SYNC)
        path_layout.addWidget(QLabel("地图目录"))
        path_layout.addWidget(self.map_path, 1)
        path_layout.addWidget(self.browse_btn)
        path_layout.addWidget(self.scan_btn)

        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._runner.cancel)

        # Toolbar card
        toolbar_card = make_card()
        toolbar_layout = FlowLayout(toolbar_card, margin=10, h_spacing=8, v_spacing=6)
        self.save_btn = make_button(
            "保存修改 (Ctrl+S)",
            self.save_changes,
            variant="primary",
            icon=FluentIcon.SAVE,
            tooltip="将地名译文写入地图根目录的 Schinese.dat（保留其他词条，覆盖前自动 .bak 备份，不改动地图本体）",
        )
        self.radar_preview_btn = make_button(
            "地图雷达预览…",
            self.open_radar_preview,
            icon=FluentIcon.GLOBE,
            tooltip="弹出独立地图窗口预览 GPS 卫星图 / 纸质地图及地名实时显示效果",
        )
        self.export_xlsx_btn = make_button(
            "导出 Excel / JSON…",
            self.export_excel,
            icon=FluentIcon.DOWNLOAD,
            tooltip="导出地图地名到 Excel（适合人工表格编辑）或分组 JSON（推荐直接发给 AI 翻译，内置防误解规则头）",
        )
        self.import_xlsx_btn = make_button(
            "导入 Excel / JSON…",
            self.import_excel,
            icon=FluentIcon.FOLDER_ADD,
            tooltip="从编辑或 AI 翻译好的 .xlsx / .json 读取中文译名并填入表格（核对后再点击保存）",
        )
        self.clear_selected_btn = make_button(
            "清空选中译文",
            self.clear_selected,
            variant="subtle",
            icon=FluentIcon.ERASE_TOOL,
            tooltip="清空选中行的中文译名（保存后将从 Schinese.dat 移除对应地名键，回退显示英文原名）",
        )
        self.revert_all_btn = make_button(
            "撤销全部未保存修改",
            lambda: self.revert_all(confirm=True),
            variant="subtle",
            icon=FluentIcon.CANCEL,
            tooltip="放弃所有尚未保存的表格修改，恢复到上次保存的状态",
        )
        for widget in (
            self.save_btn,
            self.radar_preview_btn,
            self.export_xlsx_btn,
            self.import_xlsx_btn,
            self.clear_selected_btn,
            self.revert_all_btn,
        ):
            toolbar_layout.addWidget(widget)

        # Filter bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.category_filter = ComboBox()
        self.category_filter.setMinimumWidth(168)
        for code, label in _CATEGORY_FILTERS:
            self.category_filter.addItem(label, userData=code)
        self.category_filter.currentIndexChanged.connect(self._apply_filters)

        self.search_input = SearchLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("按英文原名、中文译名、键名或备注关键词筛选… (Ctrl+F)")
        self.search_input.textChanged.connect(self._apply_filters)

        filter_bar.addWidget(QLabel("显示范围："))
        filter_bar.addWidget(self.category_filter)
        filter_bar.addWidget(self.search_input, 1)

        self.summary = QLabel("请选择地图根目录后点击“扫描读取”。")
        self.summary.setObjectName("statusPill")
        self.summary.setWordWrap(True)

        # Table card
        self.table = TableWidget()
        self.table.setColumnCount(7)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        disable_smooth_scroll(self.table)
        self.table.setHorizontalHeaderLabels(
            (
                "区域分类",
                "Schinese.dat 键名",
                "英文原名（只读）",
                "中文译名（双击编辑）",
                "地图可见",
                "坐标 (X, Z)",
                "分类说明",
            )
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 112)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(4, 76)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(5, 160)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._on_cell_edited)
        self.table.currentCellChanged.connect(self._on_current_row_changed)

        table_card = make_card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(10, 10, 10, 10)
        table_layout.setSpacing(6)
        table_title = QLabel("地图地名列表（主地图区域已自动置顶；直接编辑“中文译名”列后保存至 Schinese.dat）")
        table_title.setObjectName("sectionTitle")
        table_layout.addWidget(table_title)
        table_layout.addWidget(self.table, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(path_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(toolbar_card)
        layout.addLayout(filter_bar)
        layout.addWidget(self.summary)
        layout.addWidget(table_card, 1)

        self._update_controls()

    def focus_search(self) -> None:
        self.search_input.setFocus()
        self.search_input.selectAll()

    def apply_shortcut_hints(self, bindings: dict[str, str]) -> None:
        from .shortcuts import display_sequence

        def _fmt(aid: str) -> str:
            s = display_sequence(bindings.get(aid, ""))
            return f" ({s})" if s else ""

        self.save_btn.setText(f"保存修改{_fmt('global.save')}")
        self.radar_preview_btn.setToolTip(
            f"弹出独立地图窗口预览 GPS 卫星图 / 纸质地图及地名实时显示效果{_fmt('map.open_radar')}"
        )
        self.scan_btn.setToolTip(f"重新读取地图目录中的地名节点与 Schinese.dat{_fmt('global.scan_refresh')}")
        self.search_input.setPlaceholderText(f"按英文原名、中文译名、键名或备注关键词筛选…{_fmt('global.focus_search')}")

    def _default_browse_dir(self) -> str:
        current = self.map_path.text().strip()
        if current:
            return current
        gp = self._prefs.game_path()
        if gp is not None:
            maps_dir = gp / "Maps"
            if maps_dir.is_dir():
                return str(maps_dir)
            return str(gp)
        return self._prefs.workshop_path_str()

    def _set_busy(self, busy: bool) -> None:
        self.browse_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("读取中…" if busy else "扫描读取")
        self.map_path.setEnabled(not busy)
        if busy:
            self.save_btn.setEnabled(False)
            self.radar_preview_btn.setEnabled(False)
            self.export_xlsx_btn.setEnabled(False)
            self.import_xlsx_btn.setEnabled(False)
            self.clear_selected_btn.setEnabled(False)
            self.revert_all_btn.setEnabled(False)
        else:
            self._update_controls()

    def _browse_map(self) -> None:
        if self._runner.is_running:
            return
        selected = QFileDialog.getExistingDirectory(self, "选择地图根目录", self._default_browse_dir())
        if not selected:
            return
        if self._prefs.auto_scan_enabled():
            if not self._confirm_discard_dirty_before_rescan():
                return
            self.map_path.setText(selected)
            self.scan(_skip_dirty_confirm=True)
        else:
            self.map_path.setText(selected)

    def _confirm_discard_dirty_before_rescan(self) -> bool:
        dirty = self._dirty_changes()
        if not dirty:
            return True
        answer = QMessageBox.question(
            self,
            "未保存的地名修改",
            f"当前有 {len(dirty)} 项地图地名尚未保存，重新扫描将丢弃未保存修改，确定继续吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _dirty_changes(self) -> dict[str, str]:
        if self._doc is None:
            return {}
        changes: dict[str, str] = {}
        for node in self._doc.nodes:
            edited = self._edits.get(node.node_id, node.translated_name).strip()
            if edited != node.translated_name.strip():
                changes[node.node_id] = edited
        return changes

    def scan(self, *, _skip_dirty_confirm: bool = False) -> None:
        if self._runner.is_running:
            return
        if not _skip_dirty_confirm and not self._confirm_discard_dirty_before_rescan():
            return

        text = self.map_path.text().strip()
        if not text:
            QMessageBox.information(self, "选择地图目录", "请先选择包含 Level.hierarchy 或 Environment/Nodes.dat 的地图根目录。")
            return

        root = Path(text)
        self._set_busy(True)
        self.loading_banner.start(f"正在解析地图地名：{root.name or root} …")

        def _work(progress_cb, _cancel_check):
            progress_cb(0, 0, f"正在解析 {root.name or root} 的地图地名节点与 Schinese.dat…")
            return load_map_locations(root)

        def _done(doc: MapLocationDocument) -> None:
            self.loading_banner.finish()
            self._doc = doc
            self._edits = {node.node_id: node.translated_name for node in doc.nodes}
            self._prefs.set_map_locations_root(str(root))
            self._apply_filters()
            self._set_busy(False)
            self._sync_preview_window()
            self.notify_requested.emit(
                f"地图读取完成：主地图 {doc.main_translated_count}/{doc.main_count} 已译，其他地名 {doc.other_count} 个",
                "success",
            )

        def _fail(message: str, tb_text: str = "") -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "读取地图地名失败",
                message,
                context={"地图目录": str(root)},
                tb_text=tb_text,
                area="MapLocationsScan",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消地图地名读取", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def wait_for_scan(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    def refresh_theme(self) -> None:
        """Update table brushes in-place without clearing selection, scroll offset, or active cell edits."""
        main_brush = theme_brush("success")
        other_brush = theme_brush("warning")
        mono = monospace_font()
        self.table.blockSignals(True)
        try:
            for row, node in enumerate(self._visible_nodes):
                cat_item = self.table.item(row, 0)
                if cat_item is not None:
                    cat_item.setBackground(main_brush if node.category is LocationCategory.MAIN_MAP else other_brush)
                target_item = self.table.item(row, 3)
                if target_item is not None:
                    current_target = self._edits.get(node.node_id, node.translated_name)
                    self._style_target_cell(
                        target_item,
                        is_dirty=current_target.strip() != node.translated_name.strip(),
                        is_translated=bool(current_target.strip()),
                    )
                pos_item = self.table.item(row, 5)
                if pos_item is not None:
                    pos_item.setFont(mono)
        finally:
            self.table.blockSignals(False)
        if self._preview_window is not None:
            self._preview_window.refresh_theme()

    def _matches_node(self, node: MapLocationNode) -> bool:
        mode = self.category_filter.currentData()
        edited = self._edits.get(node.node_id, node.translated_name).strip()
        if mode == "main" and node.category is not LocationCategory.MAIN_MAP:
            return False
        if mode == "untranslated_main" and (node.category is not LocationCategory.MAIN_MAP or bool(edited)):
            return False
        if mode == "translated" and not edited:
            return False
        if mode == "other" and node.category is not LocationCategory.OTHER:
            return False
        if mode == "modified" and edited == node.translated_name.strip():
            return False

        keyword = self.search_input.text().strip().casefold()
        if keyword:
            haystack = " ".join(
                (
                    node.name,
                    node.dat_key,
                    edited,
                    node.display_id,
                    node.category_reason,
                )
            ).casefold()
            if keyword not in haystack:
                return False
        return True

    def _apply_filters(self) -> None:
        if self._doc is None:
            self._visible_nodes = []
            self.table.setRowCount(0)
            self._update_summary()
            return

        self._visible_nodes = [node for node in self._doc.nodes if self._matches_node(node)]
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(self._visible_nodes))

            ro_flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
            edit_flags = ro_flags | Qt.ItemFlag.ItemIsEditable
            main_brush = theme_brush("success")
            other_brush = theme_brush("warning")

            for row, node in enumerate(self._visible_nodes):
                current_target = self._edits.get(node.node_id, node.translated_name)
                is_dirty = current_target.strip() != node.translated_name.strip()
                is_translated = bool(current_target.strip())

                cat_item = QTableWidgetItem(str(node.category))
                cat_item.setFlags(ro_flags)
                cat_item.setBackground(main_brush if node.category is LocationCategory.MAIN_MAP else other_brush)

                key_item = QTableWidgetItem(node.dat_key)
                key_item.setFlags(ro_flags)
                key_item.setData(Qt.ItemDataRole.UserRole, node.node_id)
                key_item.setToolTip(f"节点 ID：{node.display_id}\n写入 Schinese.dat 的键名：{node.dat_key}")

                orig_item = QTableWidgetItem(node.name)
                orig_item.setFlags(ro_flags)
                orig_item.setToolTip(node.name)

                target_item = QTableWidgetItem(current_target)
                target_item.setFlags(edit_flags)
                target_item.setToolTip(current_target or "双击编辑中文译名（留空将回退英文原名）")
                self._style_target_cell(target_item, is_dirty=is_dirty, is_translated=is_translated)

                vis_item = QTableWidgetItem("显示" if node.is_visible_on_map else "隐藏")
                vis_item.setFlags(ro_flags)

                pos_item = QTableWidgetItem(node.position_xz_text)
                pos_item.setFlags(ro_flags)
                pos_item.setFont(monospace_font())

                reason_item = QTableWidgetItem(node.category_reason)
                reason_item.setFlags(ro_flags)
                reason_item.setToolTip(node.category_reason)

                for col, item in enumerate((cat_item, key_item, orig_item, target_item, vis_item, pos_item, reason_item)):
                    self.table.setItem(row, col, item)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
        self._update_summary()

    @staticmethod
    def _style_target_cell(item: QTableWidgetItem, *, is_dirty: bool, is_translated: bool) -> None:
        font = QFont(item.font())
        font.setBold(is_dirty)
        item.setFont(font)
        if is_dirty:
            item.setBackground(theme_brush("info"))
        elif is_translated:
            item.setBackground(theme_brush("success"))
        else:
            item.setBackground(QBrush())

    def _propagate_shared_key_edit(self, folded_key: str, new_text: str) -> None:
        """Keep nodes sharing the exact same Schinese.dat key synchronized."""
        if self._doc is None:
            return
        for other in self._doc.nodes:
            if other.dat_key.casefold() == folded_key:
                self._edits[other.node_id] = new_text
        for vis_row, vis_node in enumerate(self._visible_nodes):
            if vis_node.dat_key.casefold() == folded_key:
                cell = self.table.item(vis_row, 3)
                if cell is not None:
                    if cell.text() != new_text:
                        cell.setText(new_text)
                    self._style_target_cell(
                        cell,
                        is_dirty=new_text.strip() != vis_node.translated_name.strip(),
                        is_translated=bool(new_text.strip()),
                    )

    def _on_cell_edited(self, item: QTableWidgetItem) -> None:
        if item.column() != 3 or self._doc is None:
            return
        row = item.row()
        if not 0 <= row < len(self._visible_nodes):
            return
        node = self._visible_nodes[row]
        new_text = item.text().replace("\r", " ").replace("\n", " ")
        self.table.blockSignals(True)
        self._propagate_shared_key_edit(node.dat_key.casefold(), new_text)
        self.table.blockSignals(False)
        self._update_summary()
        self._update_controls()
        self._sync_preview_window()

    def _on_current_row_changed(self, row: int, *_args) -> None:
        if self._preview_window is None or not self._preview_window.isVisible():
            return
        if 0 <= row < len(self._visible_nodes):
            self._preview_window.focus_node(self._visible_nodes[row].node_id)

    def _sync_preview_window(self) -> None:
        if self._doc is None or self._preview_window is None or not self._preview_window.isVisible():
            return
        self._preview_window.update_edits(self._doc, self._edits)

    def open_radar_preview(self) -> None:
        if self._doc is None:
            QMessageBox.information(self, "请先读取地图", "请先选择地图根目录并点击“扫描读取”。")
            return
        if self._preview_window is None:
            self._preview_window = MapPreviewWindow(self)
            self._preview_window.node_clicked.connect(self._select_node_by_id)
        self._preview_window.load_document(self._doc, self._edits)
        row = self.table.currentRow()
        if 0 <= row < len(self._visible_nodes):
            self._preview_window.focus_node(self._visible_nodes[row].node_id)
        self._preview_window.show()
        self._preview_window.raise_()
        self._preview_window.activateWindow()

    def _select_node_by_id(self, node_id: str) -> None:
        if self._doc is None:
            return
        if not any(n.node_id == node_id for n in self._visible_nodes):
            self.category_filter.setCurrentIndex(0)
            self.search_input.clear()
        for row, node in enumerate(self._visible_nodes):
            if node.node_id == node_id:
                self.table.setCurrentCell(row, 3)
                self.table.scrollToItem(self.table.item(row, 3))
                self.raise_()
                break

    def _update_summary(self) -> None:
        if self._doc is None:
            self.summary.setText("请选择地图根目录后点击“扫描读取”。")
            return
        size_text = self._doc.map_size.label if self._doc.map_size else "未知尺寸"
        if self._doc.cartography_volume is not None:
            size_text += f" · 测绘区 {self._doc.cartography_volume.size_label}"
        zh_state = "已存在" if self._doc.schinese_exists else "保存时新建"
        main_tr = sum(
            1
            for n in self._doc.nodes
            if n.category is LocationCategory.MAIN_MAP and bool(self._edits.get(n.node_id, n.translated_name).strip())
        )
        other_tr = sum(
            1
            for n in self._doc.nodes
            if n.category is LocationCategory.OTHER and bool(self._edits.get(n.node_id, n.translated_name).strip())
        )
        dirty = len(self._dirty_changes())
        self.summary.setText(
            f"地图尺寸：{size_text}  ｜  写入目标：{self._doc.schinese_path.name}（{zh_state}）  ｜  "
            f"主地图已译 {main_tr}/{self._doc.main_count}，其他已译 {other_tr}/{self._doc.other_count}  ｜  "
            f"当前显示 {len(self._visible_nodes)} 项  ｜  待保存修改 {dirty} 项"
        )

    def _update_controls(self) -> None:
        has_doc = self._doc is not None and bool(self._doc.nodes)
        dirty = bool(self._dirty_changes())
        self.save_btn.setEnabled(has_doc and dirty)
        self.radar_preview_btn.setEnabled(has_doc)
        self.export_xlsx_btn.setEnabled(has_doc)
        self.import_xlsx_btn.setEnabled(has_doc)
        self.clear_selected_btn.setEnabled(has_doc)
        self.revert_all_btn.setEnabled(has_doc and dirty)

    def clear_selected(self) -> None:
        if self._doc is None:
            return
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        if not rows:
            row = self.table.currentRow()
            if 0 <= row < len(self._visible_nodes):
                rows = [row]
        if not rows:
            return
        self.table.blockSignals(True)
        for row in rows:
            if 0 <= row < len(self._visible_nodes):
                node = self._visible_nodes[row]
                self._propagate_shared_key_edit(node.dat_key.casefold(), "")
        self.table.blockSignals(False)
        self._update_summary()
        self._update_controls()
        self._sync_preview_window()

    def revert_all(self, *, confirm: bool = False) -> None:
        if self._doc is None:
            return
        dirty = self._dirty_changes()
        if confirm and dirty:
            ans = QMessageBox.question(
                self,
                "确认撤销全部未保存修改",
                f"确定放弃全部 {len(dirty)} 项未保存的地图地名修改，并恢复到上次保存的状态吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._edits = {node.node_id: node.translated_name for node in self._doc.nodes}
        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()

    def save_changes(self) -> bool:
        if self._doc is None:
            return False
        changes = self._dirty_changes()
        if not changes:
            QMessageBox.information(self, "无需保存", "当前没有修改过的地图地名译文。")
            return False

        try:
            result = save_map_locations(self._doc, changes)
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "保存地图地名失败",
                str(exc),
                context={"地图目录": str(self._doc.map_root), "目标文件": str(self._doc.schinese_path)},
                exc=exc,
                area="MapLocationsSave",
            )
            return False

        self._doc = load_map_locations(self._doc.map_root)
        self._edits = {node.node_id: node.translated_name for node in self._doc.nodes}
        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()

        detail_parts: list[str] = []
        if result.updated_count:
            detail_parts.append(f"写入/更新 {result.updated_count} 处地名译文")
        if result.removed_count:
            detail_parts.append(f"移除 {result.removed_count} 处清空的地名键")
        backup_note = "（已新建文件）" if result.created else "（覆盖前已自动创建 .bak 备份）"
        QMessageBox.information(
            self,
            "保存完成",
            f"已{'、'.join(detail_parts)}至：{result.schinese_path.name}{backup_note}\n"
            f"未改动任何地图结构文件（Level.hierarchy / Nodes.dat）。\n"
            f"提示：游戏在主菜单会缓存地图本地化文件，若游戏正在运行请重启游戏查看效果。",
        )
        self.notify_requested.emit(f"已保存 {result.total_changes} 处地图地名到 {result.schinese_path.name}", "success")
        return True

    def export_excel(self) -> None:
        if self._doc is None or not self._doc.nodes:
            return
        only_main = self.category_filter.currentData() in {"main", "untranslated_main"}
        stem_suffix = "_主地图地名" if only_main else "_地图地名"
        default_path = str(self._doc.map_root.parent / f"{self._doc.map_root.name}{stem_suffix}.json")
        save_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出地图地名（JSON 适合 AI 翻译 / Excel 适合人工查看）",
            default_path,
            "AI 友好 JSON（推荐丢给 AI 翻译） (*.json);;Excel 工作簿（适合人工查看编辑） (*.xlsx)",
        )
        if not save_path:
            return
        out_path = Path(save_path)
        use_json = out_path.suffix.lower() == ".json" or (
            out_path.suffix.lower() != ".xlsx" and "json" in selected_filter.lower()
        )
        try:
            if use_json:
                count, out = export_map_locations_to_json(
                    self._doc,
                    out_path,
                    current_edits=self._edits,
                    only_main_map=only_main,
                    include_rules=True,
                )
            else:
                count, out = export_map_locations_to_xlsx(
                    self._doc,
                    out_path,
                    current_edits=self._edits,
                    only_main_map=only_main,
                )
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "导出地图地名失败",
                str(exc),
                context={"地图目录": str(self._doc.map_root), "输出路径": save_path},
                exc=exc,
                area="MapLocationsExport",
            )
            return
        extra = "\n提示：JSON 头部已内置详细翻译规则说明，可直接上传给豆包 / DeepSeek / ChatGPT 等 AI 翻译。" if use_json else ""
        QMessageBox.information(self, "导出完成", f"已导出 {count} 条地图地名到：\n{out}{extra}")

    def import_excel(self) -> None:
        if self._doc is None or not self._doc.nodes:
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要导入的地图地名文件（JSON 或 Excel）",
            str(self._doc.map_root.parent),
            "支持的文件 (*.json *.xlsx);;AI 译文 JSON (*.json);;Excel 工作簿 (*.xlsx)",
        )
        if not file_path:
            return
        src = Path(file_path)
        try:
            if src.suffix.lower() == ".json":
                imported = read_map_locations_from_json(src)
            else:
                imported = read_map_locations_from_xlsx(src)
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "读取地图地名译文失败",
                str(exc),
                context={"导入文件": str(src), "地图目录": str(self._doc.map_root)},
                exc=exc,
                area="MapLocationsImport",
            )
            return

        by_id = {node.node_id: node for node in self._doc.nodes}
        by_key: dict[str, list[MapLocationNode]] = {}
        for node in self._doc.nodes:
            by_key.setdefault(node.dat_key.casefold(), []).append(node)

        applied = 0
        for raw_key, target_name in imported.items():
            matched_nodes: list[MapLocationNode] = []
            if raw_key in by_id:
                matched_nodes = by_key.get(by_id[raw_key].dat_key.casefold(), [by_id[raw_key]])
            else:
                folded = location_dat_key(raw_key).casefold()
                matched_nodes = by_key.get(folded, [])
            if not matched_nodes:
                continue
            changed_any = False
            for node in matched_nodes:
                if self._edits.get(node.node_id, "") != target_name:
                    self._edits[node.node_id] = target_name
                    changed_any = True
            if changed_any:
                applied += 1

        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()
        QMessageBox.information(
            self,
            "导入完成",
            f"已将 {applied} 条地名译文填入表格（尚未写入 Schinese.dat）。\n请核对无误后点击“保存修改 (Ctrl+S)”写入。",
        )

    def closeEvent(self, event) -> None:
        self._runner.stop_and_wait(2000)
        if self._preview_window is not None:
            self._preview_window.close()
        super().closeEvent(event)

    def persist_before_close(self) -> bool:
        self._runner.stop_and_wait(2000)
        changes = self._dirty_changes()
        if not changes:
            if self._preview_window is not None:
                self._preview_window.close()
            return True
        answer = QMessageBox.question(
            self,
            "未保存的地图地名修改",
            f"“地图地名汉化”页有 {len(changes)} 处修改尚未保存，关闭前是否先保存？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Yes:
            saved = self.save_changes()
            if saved and self._preview_window is not None:
                self._preview_window.close()
            return saved
        if self._preview_window is not None:
            self._preview_window.close()
        return True
