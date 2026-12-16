"""Dedicated tab for offline localization of Unturned GPS/Chart map location nodes."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.map_locations import (
    LocationCategory,
    MapLocationDocument,
    MapLocationNode,
    export_map_locations_to_xlsx,
    load_map_locations,
    read_map_locations_from_xlsx,
    save_map_locations,
)
from .map_preview_window import MapPreviewWindow
from .ui_style import FlowLayout, make_button, make_card, theme_brush


_CATEGORY_FILTERS = (
    ("all", "全部地名"),
    ("main", "仅主地图区域地名"),
    ("other", "仅其他地名（地图外 / 隐藏 / 旧版）"),
    ("modified", "仅待保存修改项"),
)


class MapLocationsPage(QWidget):
    notify_requested = Signal(str, str)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self._runner = BackgroundTaskRunner(self)
        self._doc: MapLocationDocument | None = None
        self._edits: dict[str, str] = {}
        self._visible_nodes: list[MapLocationNode] = []
        self._preview_window: MapPreviewWindow | None = None

        # Top map folder picker card
        path_card = make_card()
        path_layout = QHBoxLayout(path_card)
        path_layout.setContentsMargins(12, 10, 12, 10)
        path_layout.setSpacing(8)
        self.map_path = QLineEdit()
        self.map_path.setPlaceholderText("选择 Unturned 地图根目录（含 Level.hierarchy 或 Environment/Nodes.dat）…")
        last_map = str(self._settings.value("map_locations/root", ""))
        if last_map:
            self.map_path.setText(last_map)
        self.browse_btn = make_button("浏览…", self._browse_map)
        self.scan_btn = make_button("扫描读取", self.scan, variant="primary")
        path_layout.addWidget(QLabel("地图目录"))
        path_layout.addWidget(self.map_path, 1)
        path_layout.addWidget(self.browse_btn)
        path_layout.addWidget(self.scan_btn)

        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._runner.cancel)

        # Important multiplayer hash warning card
        warn_card = make_card("reviewCard")
        warn_layout = QHBoxLayout(warn_card)
        warn_layout.setContentsMargins(12, 8, 12, 8)
        warn_label = QLabel(
            "说明：GPS 与纸质地图地名保存在地图本体文件 Level.hierarchy（及旧版 Environment/Nodes.dat）中，"
            "保存前会自动生成 .bak 备份。修改地图节点文件会影响联机地图校验（Hash），仅建议用于单人游玩、自建服或发布独立汉化地图；"
            "标记为“其他地名”的节点多为地图外/副本/隐藏点，建议核对后再修改。"
        )
        warn_label.setWordWrap(True)
        warn_layout.addWidget(warn_label)

        # Toolbar card
        toolbar_card = make_card()
        toolbar_layout = FlowLayout(toolbar_card, margin=10, h_spacing=8, v_spacing=6)
        self.save_btn = make_button(
            "保存修改 (Ctrl+S)",
            self.save_changes,
            variant="primary",
            tooltip="将修改后的地名精准写回 Level.hierarchy（覆盖前自动 .bak 备份）",
        )
        self.radar_preview_btn = make_button(
            "地图雷达预览…",
            self.open_radar_preview,
            variant="primary",
            tooltip="弹出独立地图窗口预览 GPS 卫星图 / 纸质地图及地名实时显示效果",
        )
        self.export_xlsx_btn = make_button(
            "导出 Excel…",
            self.export_excel,
            tooltip="导出地图地名清单到 .xlsx，便于外部批量翻译",
        )
        self.import_xlsx_btn = make_button(
            "导入 Excel…",
            self.import_excel,
            tooltip="从编辑好的地图地名 .xlsx 读取中文译名并填入表格（核对后再点击保存）",
        )
        self.revert_selected_btn = make_button(
            "恢复选中项原名",
            self.revert_selected,
            variant="subtle",
            tooltip="将当前选中的地名恢复为文件内原名",
        )
        self.revert_all_btn = make_button(
            "撤销全部未保存修改",
            self.revert_all,
            variant="subtle",
            tooltip="放弃所有尚未保存的表格修改",
        )
        self.sync_nodes_check = QCheckBox("同步写入旧版 Environment/Nodes.dat")
        self.sync_nodes_check.setChecked(True)
        self.sync_nodes_check.setToolTip("若地图同时存在旧版 Environment/Nodes.dat，保存时同步更新对应地点名")
        for widget in (
            self.save_btn,
            self.radar_preview_btn,
            self.export_xlsx_btn,
            self.import_xlsx_btn,
            self.revert_selected_btn,
            self.revert_all_btn,
            self.sync_nodes_check,
        ):
            toolbar_layout.addWidget(widget)

        # Filter bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.category_filter = QComboBox()
        for code, label in _CATEGORY_FILTERS:
            self.category_filter.addItem(label, code)
        self.category_filter.currentIndexChanged.connect(self._apply_filters)

        self.search_input = QLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("按地名、节点 ID 或备注关键词筛选…")
        self.search_input.textChanged.connect(self._apply_filters)

        filter_bar.addWidget(QLabel("显示范围："))
        filter_bar.addWidget(self.category_filter)
        filter_bar.addWidget(self.search_input, 1)

        self.summary = QLabel("请选择地图根目录后点击“扫描读取”。")
        self.summary.setObjectName("statusPill")
        self.summary.setWordWrap(True)

        # Table card
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ("区域分类", "节点 ID", "文件内当前地名", "目标地名（双击直接编辑）", "地图可见", "坐标 (X, Z)", "分类说明")
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._on_cell_edited)
        self.table.currentCellChanged.connect(self._on_current_row_changed)

        table_card = make_card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(10, 10, 10, 10)
        table_layout.setSpacing(6)
        table_title = QLabel("地图地名节点列表（主地图区域已自动置顶；直接编辑“目标地名”列后按 Ctrl+S 保存）")
        table_title.setObjectName("sectionTitle")
        table_layout.addWidget(table_title)
        table_layout.addWidget(self.table, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(path_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(warn_card)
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
        self.scan_btn.setToolTip(f"重新读取地图目录中的地名节点{_fmt('global.scan_refresh')}")

    def _auto_scan_enabled(self) -> bool:
        val = self._settings.value("prefs/auto_scan", True)
        return val if isinstance(val, bool) else str(val).strip().lower() in {"1", "true", "yes", "on"}

    def _default_browse_dir(self) -> str:
        current = self.map_path.text().strip()
        if current:
            return current
        game = str(self._settings.value("paths/unturned_game", "")).strip()
        if game:
            maps_dir = Path(game) / "Maps"
            if maps_dir.is_dir():
                return str(maps_dir)
            return game
        return str(self._settings.value("paths/unturned_workshop", ""))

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
            self.revert_selected_btn.setEnabled(False)
            self.revert_all_btn.setEnabled(False)
        else:
            self._update_controls()

    def _browse_map(self) -> None:
        if self._runner.is_running:
            return
        selected = QFileDialog.getExistingDirectory(self, "选择地图根目录", self._default_browse_dir())
        if selected:
            self.map_path.setText(selected)
            if self._auto_scan_enabled():
                self.scan()

    def _dirty_changes(self) -> dict[str, str]:
        if self._doc is None:
            return {}
        return {
            node.node_id: self._edits[node.node_id]
            for node in self._doc.nodes
            if node.node_id in self._edits and self._edits[node.node_id] != node.name
        }

    def scan(self) -> None:
        if self._runner.is_running:
            return
        if self._dirty_changes():
            answer = QMessageBox.question(
                self,
                "未保存的地名修改",
                f"当前有 {len(self._dirty_changes())} 项地图地名尚未保存，重新扫描将丢弃未保存修改，确定继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        text = self.map_path.text().strip()
        if not text:
            QMessageBox.information(self, "选择地图目录", "请先选择包含 Level.hierarchy 或 Environment/Nodes.dat 的地图根目录。")
            return

        root = Path(text)
        self._set_busy(True)
        self.loading_banner.start(f"正在解析地图地名：{root.name or root} …")

        def _work(progress_cb, _cancel_check):
            progress_cb(0, 0, f"正在解析 {root.name or root} 的地图地名节点…")
            return load_map_locations(root)

        def _done(doc: MapLocationDocument) -> None:
            self.loading_banner.finish()
            self._doc = doc
            self._edits = {node.node_id: node.name for node in doc.nodes}
            self._settings.setValue("map_locations/root", str(root))
            self.sync_nodes_check.setEnabled(doc.nodes_dat_parsed)
            self.sync_nodes_check.setChecked(doc.nodes_dat_parsed)
            self._apply_filters()
            self._set_busy(False)
            self._sync_preview_window()
            self.notify_requested.emit(
                f"地图读取完成：主地图 {doc.main_count} 个，其他地名 {doc.other_count} 个", "success"
            )

        def _fail(message: str) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            QMessageBox.warning(self, "读取失败", message)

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
        self._apply_filters()

    def _matches_node(self, node: MapLocationNode) -> bool:
        mode = self.category_filter.currentData()
        if mode == "main" and node.category is not LocationCategory.MAIN_MAP:
            return False
        if mode == "other" and node.category is not LocationCategory.OTHER:
            return False
        if mode == "modified" and self._edits.get(node.node_id, node.name) == node.name:
            return False

        keyword = self.search_input.text().strip().casefold()
        if keyword:
            haystack = " ".join(
                (
                    node.name,
                    self._edits.get(node.node_id, node.name),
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
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._visible_nodes))

        ro_flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
        edit_flags = ro_flags | Qt.ItemFlag.ItemIsEditable

        for row, node in enumerate(self._visible_nodes):
            current_target = self._edits.get(node.node_id, node.name)
            is_dirty = current_target != node.name

            cat_item = QTableWidgetItem(str(node.category))
            cat_item.setFlags(ro_flags)
            cat_item.setBackground(
                theme_brush("success") if node.category is LocationCategory.MAIN_MAP else theme_brush("warning")
            )

            id_item = QTableWidgetItem(node.display_id)
            id_item.setFlags(ro_flags)
            id_item.setData(Qt.ItemDataRole.UserRole, node.node_id)

            orig_item = QTableWidgetItem(node.name)
            orig_item.setFlags(ro_flags)

            target_item = QTableWidgetItem(current_target)
            target_item.setFlags(edit_flags)
            self._style_target_cell(target_item, is_dirty)

            vis_item = QTableWidgetItem("显示" if node.is_visible_on_map else "隐藏")
            vis_item.setFlags(ro_flags)

            pos_item = QTableWidgetItem(node.position_xz_text)
            pos_item.setFlags(ro_flags)

            reason_item = QTableWidgetItem(node.category_reason)
            reason_item.setFlags(ro_flags)

            for col, item in enumerate((cat_item, id_item, orig_item, target_item, vis_item, pos_item, reason_item)):
                self.table.setItem(row, col, item)

        self.table.blockSignals(False)
        self._update_summary()

    @staticmethod
    def _style_target_cell(item: QTableWidgetItem, is_dirty: bool) -> None:
        font = QFont(item.font())
        font.setBold(is_dirty)
        item.setFont(font)
        item.setBackground(theme_brush("info") if is_dirty else QBrush())

    def _on_cell_edited(self, item: QTableWidgetItem) -> None:
        if item.column() != 3 or self._doc is None:
            return
        row = item.row()
        if not 0 <= row < len(self._visible_nodes):
            return
        node = self._visible_nodes[row]
        new_text = item.text().replace("\r", " ").replace("\n", " ")
        self._edits[node.node_id] = new_text
        self.table.blockSignals(True)
        if new_text != item.text():
            item.setText(new_text)
        self._style_target_cell(item, new_text != node.name)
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
        sources: list[str] = []
        if self._doc.hierarchy_path is not None:
            sources.append("Level.hierarchy")
        if self._doc.nodes_dat_path is not None:
            sources.append("Environment/Nodes.dat" + ("" if self._doc.nodes_dat_parsed else " (未解析)"))
        size_text = self._doc.map_size.label if self._doc.map_size else "未知尺寸"
        dirty = len(self._dirty_changes())
        self.summary.setText(
            f"地图尺寸：{size_text}  ｜  数据源：{' + '.join(sources)}  ｜  "
            f"主地图区域 {self._doc.main_count} 个，其他地名 {self._doc.other_count} 个  ｜  "
            f"当前显示 {len(self._visible_nodes)} 项  ｜  待保存修改 {dirty} 项"
        )

    def _update_controls(self) -> None:
        has_doc = self._doc is not None and bool(self._doc.nodes)
        dirty = bool(self._dirty_changes())
        self.save_btn.setEnabled(has_doc and dirty)
        self.radar_preview_btn.setEnabled(has_doc)
        self.export_xlsx_btn.setEnabled(has_doc)
        self.import_xlsx_btn.setEnabled(has_doc)
        self.revert_selected_btn.setEnabled(has_doc)
        self.revert_all_btn.setEnabled(has_doc and dirty)

    def revert_selected(self) -> None:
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
                self._edits[node.node_id] = node.name
                cell = self.table.item(row, 3)
                if cell is not None:
                    cell.setText(node.name)
                    self._style_target_cell(cell, False)
        self.table.blockSignals(False)
        self._update_summary()
        self._update_controls()
        self._sync_preview_window()

    def revert_all(self) -> None:
        if self._doc is None:
            return
        self._edits = {node.node_id: node.name for node in self._doc.nodes}
        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()

    def save_changes(self) -> bool:
        if self._doc is None:
            return False
        changes = self._dirty_changes()
        if not changes:
            QMessageBox.information(self, "无需保存", "当前没有修改过的地图地名。")
            return False

        try:
            result = save_map_locations(
                self._doc,
                changes,
                sync_nodes_dat=self.sync_nodes_check.isChecked(),
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return False

        # Reload cleanly so displayed original names match disk
        self._doc = load_map_locations(self._doc.map_root)
        self._edits = {node.node_id: node.name for node in self._doc.nodes}
        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()

        written_files: list[str] = []
        if result.hierarchy_written:
            written_files.append("Level.hierarchy")
        if result.nodes_dat_written:
            written_files.append("Environment/Nodes.dat")
        QMessageBox.information(
            self,
            "保存完成",
            f"已更新 {result.updated_count} 处地图地名并写入：{'、'.join(written_files)}\n"
            f"（覆盖前已自动创建 .bak 备份）",
        )
        self.notify_requested.emit(f"已保存 {result.updated_count} 处地图地名", "success")
        return True

    def export_excel(self) -> None:
        if self._doc is None or not self._doc.nodes:
            return
        only_main = self.category_filter.currentData() == "main"
        suffix = "_主地图地名.xlsx" if only_main else "_地图地名.xlsx"
        default_path = str(self._doc.map_root.parent / f"{self._doc.map_root.name}{suffix}")
        save_path, _ = QFileDialog.getSaveFileName(self, "导出地图地名 Excel", default_path, "Excel 工作簿 (*.xlsx)")
        if not save_path:
            return
        try:
            count, out = export_map_locations_to_xlsx(
                self._doc,
                Path(save_path),
                current_edits=self._edits,
                only_main_map=only_main,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {count} 条地图地名到：\n{out}")

    def import_excel(self) -> None:
        if self._doc is None or not self._doc.nodes:
            return
        xlsx_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要导入的地图地名 Excel",
            str(self._doc.map_root.parent),
            "Excel 工作簿 (*.xlsx)",
        )
        if not xlsx_path:
            return
        try:
            imported = read_map_locations_from_xlsx(Path(xlsx_path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "读取 Excel 失败", str(exc))
            return

        valid_ids = {node.node_id for node in self._doc.nodes}
        applied = 0
        for nid, target_name in imported.items():
            if nid in valid_ids and self._edits.get(nid) != target_name:
                self._edits[nid] = target_name
                applied += 1
        self._apply_filters()
        self._update_controls()
        self._sync_preview_window()
        QMessageBox.information(
            self,
            "Excel 导入完成",
            f"已将 {applied} 条地名译文填入表格（尚未写入地图文件）。\n请核对无误后点击“保存修改 (Ctrl+S)”写入。",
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
