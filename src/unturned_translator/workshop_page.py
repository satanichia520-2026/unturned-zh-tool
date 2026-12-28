"""Batch workspace with folder tree, translation filters, Excel export/import, and Schinese cleanup."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QTableWidgetItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    FluentIcon,
    LineEdit,
    RadioButton,
    SearchLineEdit,
    TableWidget,
    TreeWidget,
)

from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.comparison import FileDifference
from .core.diagnostics import (
    build_diagnostic_report,
    consume_last_background_traceback,
    default_export_log_filename,
    export_diagnostic_log,
    log_error,
)
from .core.excel import (
    EXCEL_COLUMNS,
    apply_xlsx_import,
    export_entries_to_xlsx,
    plan_xlsx_import,
)
from .core.json_io import export_entries_to_json, plan_json_import
from .error_dialog import show_error_dialog
from .core.workshop import (
    SchineseExportCollection,
    TranslationStatus,
    WorkshopEntry,
    collect_schinese_export_items,
    delete_schinese_files,
    export_schinese_pack,
    find_schinese_files,
    inspect_workshop_file,
    scan_workshop_entries,
)
from .manual_page import ManualQueueItem
from .ui_style import FlowLayout, SegmentedProgressBar, disable_smooth_scroll, make_button, make_card, theme_brush


_STATUS_FILTERS = (
    ("all", "全部状态"),
    ("untranslated_all", "未翻译（含英文占位）"),
    ("untranslated_missing", "未翻译（无中文文件）"),
    ("untranslated_placeholder", "未翻译（仅英文占位）"),
    ("partial", "部分翻译"),
    ("translated", "已翻译"),
    ("needs_check", "需核对"),
)


class ExcelExportDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        *,
        checked_count: int,
        visible_count: int,
        has_review_context: bool,
        default_format: str = "xlsx",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出译文文本（Excel / 分组 JSON）")
        self.resize(560, 530)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # Format picker (Excel for human review vs Grouped JSON for AI translation)
        fmt_box = QGroupBox("导出格式")
        fmt_layout = QVBoxLayout(fmt_box)
        self._fmt_group = QButtonGroup(self)
        self.fmt_excel = RadioButton("Excel 工作簿 (.xlsx) — 方便人工打开查看、WPS/Excel 表格编辑与校对")
        self.fmt_json = RadioButton("分组 JSON (.json) — 更适合直接丢给 AI（豆包 / DeepSeek / GPT 等）翻译")
        self._fmt_group.addButton(self.fmt_excel)
        self._fmt_group.addButton(self.fmt_json)
        if default_format == "json":
            self.fmt_json.setChecked(True)
        else:
            self.fmt_excel.setChecked(True)
        self.fmt_hint = QLabel("")
        self.fmt_hint.setWordWrap(True)
        self.fmt_hint.setObjectName("mutedHint")
        fmt_layout.addWidget(self.fmt_excel)
        fmt_layout.addWidget(self.fmt_json)
        fmt_layout.addWidget(self.fmt_hint)

        # Scope
        scope_box = QGroupBox("导出文件范围")
        scope_layout = QVBoxLayout(scope_box)
        self._scope_group = QButtonGroup(self)
        self.scope_checked = RadioButton(f"仅导出已勾选的文件（{checked_count} 个）")
        self.scope_visible = RadioButton(f"导出当前筛选列表全部文件（{visible_count} 个）")
        self._scope_group.addButton(self.scope_checked)
        self._scope_group.addButton(self.scope_visible)
        if checked_count > 0:
            self.scope_checked.setChecked(True)
        else:
            self.scope_checked.setEnabled(False)
            self.scope_visible.setChecked(True)
        scope_layout.addWidget(self.scope_checked)
        scope_layout.addWidget(self.scope_visible)

        # Row filter
        row_box = QGroupBox("导出条目内容")
        row_layout = QVBoxLayout(row_box)
        self.row_filter = ComboBox()
        self.row_filter.addItem("全部非空条目", userData="all")
        self.row_filter.addItem("仅未翻译条目", userData="untranslated")
        self.row_filter.addItem("仅已翻译条目", userData="translated")
        if has_review_context:
            self.row_filter.addItem("仅版本对照修改/新增条目", userData="changed_or_added")
        row_layout.addWidget(self.row_filter)

        # Excel column picker
        self.col_box = QGroupBox("选择 Excel 导出列（保留“相对路径、键名、中文译文”即可直接导回）")
        col_layout = QVBoxLayout(self.col_box)
        self.column_checks: dict[str, CheckBox] = {}
        default_checked = {"relative_path", "key", "english", "chinese", "entry_status"}
        if has_review_context:
            default_checked |= {"old_english", "old_chinese"}
        for code, label, _required in EXCEL_COLUMNS:
            if code in {"old_english", "old_chinese"} and not has_review_context:
                continue
            cb = CheckBox(label)
            cb.setChecked(code in default_checked)
            self.column_checks[code] = cb
            col_layout.addWidget(cb)

        # Grouped JSON options
        self.json_box = QGroupBox("分组 JSON 选项（专为直接丢给 AI 翻译优化）")
        json_layout = QVBoxLayout(self.json_box)
        split_row = QHBoxLayout()
        split_row.setContentsMargins(0, 0, 0, 0)
        split_row.addWidget(QLabel("自动分卷拆分："))
        self.json_split_combo = ComboBox()
        self.json_split_combo.addItem("不拆分（导出单个 .json）", userData=0)
        self.json_split_combo.addItem("每 100 条拆一卷（适合豆包等短上下文网页 AI）", userData=100)
        self.json_split_combo.addItem("每 200 条拆一卷（推荐，防 AI 输出截断）", userData=200)
        self.json_split_combo.addItem("每 300 条拆一卷", userData=300)
        self.json_split_combo.addItem("每 500 条拆一卷", userData=500)
        split_row.addWidget(self.json_split_combo, 1)
        json_layout.addLayout(split_row)

        self.json_rules_check = CheckBox("头部写入详细 AI 翻译规则说明（推荐，防豆包等 AI 改坏格式与标签）")
        self.json_rules_check.setChecked(True)
        self.json_item_id_check = CheckBox("附带物品 ID (item_id) 便于 AI 结合上下文识别同系列物品")
        self.json_item_id_check.setChecked(True)
        json_layout.addWidget(self.json_rules_check)
        json_layout.addWidget(self.json_item_id_check)

        self.json_review_check: CheckBox | None = None
        if has_review_context:
            self.json_review_check = CheckBox("附带旧版英文 / 旧版中文参考（old_en / old_zh）")
            self.json_review_check.setChecked(True)
            json_layout.addWidget(self.json_review_check)

        json_tip = QLabel("提示：同一 English.dat 不会跨卷拆断；翻译完成后点击“导入 Excel / JSON…”可一次多选全部分卷导回。")
        json_tip.setWordWrap(True)
        json_tip.setObjectName("mutedHint")
        json_layout.addWidget(json_tip)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("选择导出位置…")
        ok_btn.setProperty("variant", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(fmt_box)
        layout.addWidget(scope_box)
        layout.addWidget(row_box)
        layout.addWidget(self.col_box)
        layout.addWidget(self.json_box)
        layout.addWidget(buttons)

        self.fmt_excel.toggled.connect(self._sync_format_ui)
        self.fmt_json.toggled.connect(self._sync_format_ui)
        self._sync_format_ui()

    def _sync_format_ui(self) -> None:
        is_json = self.fmt_json.isChecked()
        self.col_box.setHidden(is_json)
        self.json_box.setHidden(not is_json)
        if is_json:
            self.fmt_hint.setText(
                "分组 JSON 按文件聚合同物品/NPC 的全部词条，省 Token 且保留完整上下文，头部自带详细规则防 AI 理解失误。"
            )
        else:
            self.fmt_hint.setText("Excel 表格方便人工筛选、检索与 WPS/Excel 审校，也适合团队协作填表。")

    def selected_format(self) -> str:
        return "json" if self.fmt_json.isChecked() else "xlsx"

    def selected_scope(self) -> str:
        return "checked" if self.scope_checked.isChecked() else "visible"

    def selected_row_filter(self) -> str:
        return str(self.row_filter.currentData())

    def selected_columns(self) -> list[str]:
        return [code for code, cb in self.column_checks.items() if cb.isChecked()]

    def selected_json_split(self) -> int:
        return int(self.json_split_combo.currentData() or 0)

    def include_json_rules(self) -> bool:
        return self.json_rules_check.isChecked()

    def include_json_item_id(self) -> bool:
        return self.json_item_id_check.isChecked()

    def include_json_review_context(self) -> bool:
        return self.json_review_check.isChecked() if self.json_review_check is not None else False


class ExcelImportPreviewDialog(QDialog):
    def __init__(self, parent: QWidget | None, root: Path, source_paths: Path | list[Path]) -> None:
        super().__init__(parent)
        self._root = root
        self._paths = [Path(source_paths)] if isinstance(source_paths, (str, Path)) else [Path(p) for p in source_paths]
        self._is_json = bool(self._paths) and all(p.suffix.lower() == ".json" for p in self._paths)
        fmt_label = "分组 JSON" if self._is_json else "Excel"
        self.setWindowTitle(f"从 {fmt_label} 导回 Schinese.dat")
        self.resize(600, 450)
        self.plan = None

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.overwrite_check = CheckBox("覆盖已有中文译文（不勾选则仅填充空白或英文占位项）")
        self.overwrite_check.setChecked(True)
        self.overwrite_check.toggled.connect(self._recompute)

        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setObjectName("statusPill")

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)

        self._last_error_text = ""

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("确认导入写入")
        self.ok_button.setProperty("variant", "primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        self.export_err_log_btn = make_button(
            "导出异常日志 (.log)…",
            self._export_error_log,
            variant="subtle",
            icon=FluentIcon.DOWNLOAD,
            tooltip="将全部异常明细与环境信息保存为 .log 文件，方便逐条排查或发给开发者",
        )
        self.export_err_log_btn.setHidden(True)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.addWidget(self.export_err_log_btn)
        bottom_row.addStretch(1)
        bottom_row.addWidget(self.buttons)

        if len(self._paths) == 1:
            src_text = f"源文件：{self._paths[0]}"
        else:
            names = "、".join(p.name for p in self._paths[:3])
            more = f" 等共 {len(self._paths)} 个文件" if len(self._paths) > 3 else f"（共 {len(self._paths)} 个分卷）"
            src_text = f"源文件：{names}{more}"
        src_lbl = QLabel(src_text)
        src_lbl.setWordWrap(True)

        layout.addWidget(src_lbl)
        layout.addWidget(self.overwrite_check)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.details, 1)
        layout.addLayout(bottom_row)
        self._recompute()

    def _export_error_log(self) -> None:
        default_dir = self._paths[0].parent if self._paths else Path.cwd()
        default_path = str(default_dir / default_export_log_filename("unturned-zh-import-errors"))
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出导入异常日志 (.log)",
            default_path,
            "日志文件 (*.log);;文本文件 (*.txt)",
        )
        if not save_path:
            return
        all_errors = (
            "\n".join(f"- {err}" for err in self.plan.errors)
            if self.plan is not None and self.plan.errors
            else self._last_error_text
        )
        report = build_diagnostic_report(
            title="译文导入预检异常报告",
            summary=self.summary_label.text(),
            detail=all_errors,
            context={
                "目标父文件夹": str(self._root),
                "源文件": "；".join(str(p) for p in self._paths),
                "格式": "分组 JSON" if self._is_json else "Excel (.xlsx)",
            },
            include_recent_logs=True,
            sanitize=True,
        )
        try:
            out = export_diagnostic_log(Path(save_path), report)
        except OSError as exc:
            show_error_dialog(self, "导出日志失败", str(exc), exc=exc, area="ImportPreview")
            return
        QMessageBox.information(self, "异常日志已导出", f"全部异常详情已保存至：\n{out}")

    def _recompute(self) -> None:
        self._last_error_text = ""
        try:
            if self._is_json:
                self.plan = plan_json_import(
                    self._root,
                    self._paths,
                    overwrite_existing_values=self.overwrite_check.isChecked(),
                )
            else:
                self.plan = plan_xlsx_import(
                    self._root,
                    self._paths[0],
                    overwrite_existing_values=self.overwrite_check.isChecked(),
                )
        except (OSError, ValueError) as exc:
            self.plan = None
            self._last_error_text = str(exc)
            log_error(
                "ImportPreview",
                f"预检失败：{exc}",
                exc=exc,
                context={"父文件夹": str(self._root), "文件数": len(self._paths)},
            )
            self.summary_label.setText(f"预检失败：{exc}")
            self.details.setPlainText(str(exc))
            self.ok_button.setEnabled(False)
            self.export_err_log_btn.setHidden(False)
            return

        new_files = sum(1 for f in self.plan.file_plans if not f.existing_target)
        update_files = sum(1 for f in self.plan.file_plans if f.existing_target)
        total_keys = sum(f.updated_key_count for f in self.plan.file_plans)
        self.summary_label.setText(
            f"预检结果：将新建 {new_files} 个、更新 {update_files} 个 Schinese.dat（共写入 {total_keys} 条译文，覆盖前自动 .bak 备份）；"
            f"跳过空白 {self.plan.skipped_blank_rows} 条、无变化 {self.plan.unchanged_rows} 条，异常 {len(self.plan.errors)} 条。"
        )
        lines: list[str] = []
        if self.plan.errors:
            lines.append("【异常条目（将跳过，不写入；点击左下角可导出全部异常日志）】")
            lines.extend(f"  - {err}" for err in self.plan.errors[:40])
            if len(self.plan.errors) > 40:
                lines.append(f"  ... 共 {len(self.plan.errors)} 条异常（导出 .log 可查看全部）")
            lines.append("")
        if self.plan.file_plans:
            lines.append("【待写入文件清单】")
            for item in self.plan.file_plans[:80]:
                tag = "更新" if item.existing_target else "新建"
                lines.append(f"  [{tag}] {item.relative_path}（变更 {item.updated_key_count} 键）")
            if len(self.plan.file_plans) > 80:
                lines.append(f"  ... 共 {len(self.plan.file_plans)} 个文件")
        else:
            lines.append("没有需要写入的文件。")
        self.details.setPlainText("\n".join(lines))
        self.ok_button.setEnabled(bool(self.plan.file_plans))
        self.export_err_log_btn.setHidden(not bool(self.plan.errors))


def _format_bytes(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


class SchinesePackExportDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        *,
        root: Path,
        current_subfolder: Path | None,
        checked_entries: list[WorkshopEntry],
        visible_entries: list[WorkshopEntry],
        all_entries: list[WorkshopEntry],
        comparison_mode: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出纯汉化包（仅 Schinese.dat）")
        self.resize(580, 520)
        self._root = Path(root)
        self._current_sub = current_subfolder
        self._checked_entries = checked_entries
        self._visible_entries = visible_entries
        self._status_by_source = {entry.source: entry.status for entry in all_entries}
        self.collection: SchineseExportCollection | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        hint = QLabel(
            "仅提取 Schinese.dat 文件并严格保持原目录结构（不复制 English.dat、贴图、模型或 Level.hierarchy 等地图结构文件），"
            "自动包含地图根目录 Schinese.dat 中的地名汉化，不影响联机文件校验，便于发布精简的手动覆盖汉化包。"
        )
        hint.setWordWrap(True)

        # Scope group
        scope_box = QGroupBox("导出范围")
        scope_layout = QVBoxLayout(scope_box)
        self._scope_group = QButtonGroup(self)
        root_display = self._root.name or str(self._root)
        self.radio_all = RadioButton(f"整个父文件夹（{root_display} 内全部 Schinese.dat）")
        has_sub = current_subfolder is not None and current_subfolder != Path(".")
        sub_text = str(current_subfolder) if has_sub else "未选中子目录"
        self.radio_sub = RadioButton(f"仅当前选中子目录：{sub_text}")
        self.radio_checked = RadioButton(f"仅已勾选项目（已勾选 {len(checked_entries)} 项）")
        self.radio_visible = RadioButton(f"仅当前筛选列表（当前显示 {len(visible_entries)} 项）")

        self.radio_sub.setEnabled(has_sub)
        self.radio_checked.setEnabled(bool(checked_entries))
        self.radio_visible.setEnabled(bool(visible_entries))

        for radio in (self.radio_all, self.radio_sub, self.radio_checked, self.radio_visible):
            self._scope_group.addButton(radio)
            scope_layout.addWidget(radio)

        if checked_entries:
            self.radio_checked.setChecked(True)
        elif comparison_mode and visible_entries:
            self.radio_visible.setChecked(True)
        else:
            self.radio_all.setChecked(True)

        # Filter & output options
        opt_box = QGroupBox("过滤与输出方式")
        opt_layout = QVBoxLayout(opt_box)
        self.skip_placeholder_check = CheckBox("跳过“仅英文占位”的未翻译 Schinese.dat（推荐）")
        self.skip_placeholder_check.setChecked(True)
        self.include_orphans_check = CheckBox("包含无同目录 English.dat 的独立 Schinese.dat")
        self.include_orphans_check.setChecked(True)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 2, 0, 2)
        mode_row.addWidget(QLabel("输出形式："))
        self._mode_group = QButtonGroup(self)
        self.mode_folder = RadioButton("导出为文件夹（保留目录结构）")
        self.mode_zip = RadioButton("打包为 .zip 压缩包")
        self.mode_folder.setChecked(True)
        self._mode_group.addButton(self.mode_folder)
        self._mode_group.addButton(self.mode_zip)
        mode_row.addWidget(self.mode_folder)
        mode_row.addWidget(self.mode_zip)
        mode_row.addStretch(1)

        self.wrap_root_check = CheckBox(f"在输出中保留顶层目录名（{root_display}/...）")
        self.wrap_root_check.setChecked(True)
        self.overwrite_check = CheckBox("目标文件夹已有同名 Schinese.dat 时直接覆盖")
        self.overwrite_check.setChecked(True)

        opt_layout.addWidget(self.skip_placeholder_check)
        opt_layout.addWidget(self.include_orphans_check)
        opt_layout.addLayout(mode_row)
        opt_layout.addWidget(self.wrap_root_check)
        opt_layout.addWidget(self.overwrite_check)

        # Live preview
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("statusPill")
        self.summary_label.setWordWrap(True)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("选择导出位置…")
        self.ok_button.setProperty("variant", "primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        for signal_source in (
            self.radio_all.toggled,
            self.radio_sub.toggled,
            self.radio_checked.toggled,
            self.radio_visible.toggled,
            self.skip_placeholder_check.toggled,
            self.include_orphans_check.toggled,
            self.mode_folder.toggled,
            self.mode_zip.toggled,
            self.wrap_root_check.toggled,
        ):
            signal_source.connect(self._refresh_preview)

        layout.addWidget(hint)
        layout.addWidget(scope_box)
        layout.addWidget(opt_box)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.buttons)
        self._refresh_preview()

    def selected_mode(self) -> str:
        return "zip" if self.mode_zip.isChecked() else "folder"

    def wrap_with_root_name(self) -> bool:
        return self.wrap_root_check.isChecked()

    def overwrite_existing(self) -> bool:
        return self.overwrite_check.isChecked()

    def _refresh_preview(self) -> None:
        is_entry_scope = self.radio_checked.isChecked() or self.radio_visible.isChecked()
        self.include_orphans_check.setEnabled(not is_entry_scope)
        self.overwrite_check.setEnabled(self.mode_folder.isChecked())

        try:
            if self.radio_checked.isChecked():
                collection = collect_schinese_export_items(
                    self._root,
                    scope="entries",
                    entries=self._checked_entries,
                    entry_status_by_source=self._status_by_source,
                    skip_placeholders=self.skip_placeholder_check.isChecked(),
                    include_orphans=False,
                )
            elif self.radio_visible.isChecked():
                collection = collect_schinese_export_items(
                    self._root,
                    scope="entries",
                    entries=self._visible_entries,
                    entry_status_by_source=self._status_by_source,
                    skip_placeholders=self.skip_placeholder_check.isChecked(),
                    include_orphans=False,
                )
            elif self.radio_sub.isChecked():
                collection = collect_schinese_export_items(
                    self._root,
                    scope="subfolder",
                    subfolder=self._current_sub,
                    entry_status_by_source=self._status_by_source,
                    skip_placeholders=self.skip_placeholder_check.isChecked(),
                    include_orphans=self.include_orphans_check.isChecked(),
                )
            else:
                collection = collect_schinese_export_items(
                    self._root,
                    scope="all",
                    entry_status_by_source=self._status_by_source,
                    skip_placeholders=self.skip_placeholder_check.isChecked(),
                    include_orphans=self.include_orphans_check.isChecked(),
                )
        except (OSError, ValueError) as exc:
            self.collection = None
            self.summary_label.setText(f"扫描失败：{exc}")
            self.preview.setPlainText("")
            self.ok_button.setEnabled(False)
            return

        self.collection = collection
        zh_count = len(collection.items)
        total_bytes = collection.total_bytes

        extras: list[str] = []
        if collection.skipped_placeholders:
            extras.append(f"已跳过 {collection.skipped_placeholders} 个仅英文占位")
        if collection.skipped_orphans:
            extras.append(f"已排除 {collection.skipped_orphans} 个独立中文文件")
        extra_note = f"（{'，'.join(extras)}）" if extras else ""

        root_name = self._root.name or "Schinese_Pack"
        prefix = f"{root_name}/" if self.wrap_with_root_name() else ""
        dest_tag = "<压缩包内>/" if self.selected_mode() == "zip" else "<目标目录>/"
        sample_rel = collection.items[0].relative_path.as_posix() if collection.items else ".../Schinese.dat"
        self.summary_label.setText(
            f"预计导出 {zh_count} 个 Schinese.dat，总体积约 {_format_bytes(total_bytes)}{extra_note}\n"
            f"结构示例：{dest_tag}{prefix}{sample_rel}"
        )

        lines: list[str] = []
        preview_limit = 80
        for item in collection.items[:preview_limit]:
            tags: list[str] = []
            if item.is_orphan:
                tags.append("独立")
            if item.is_placeholder:
                tags.append("仅英文占位")
            suffix = f"  [{' / '.join(tags)}]" if tags else ""
            lines.append(f"{prefix}{item.relative_path.as_posix()}{suffix}")
        if zh_count > preview_limit:
            lines.append(f"... 其余 {zh_count - preview_limit} 个 Schinese.dat 文件")
        self.preview.setPlainText("\n".join(lines) if lines else "当前范围内没有符合条件的导出文件。")
        self.ok_button.setEnabled(zh_count > 0)


class ClearChineseDialog(QDialog):
    def __init__(self, parent: QWidget | None, root: Path, current_subfolder: Path | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量清除 Schinese.dat 汉化文件")
        self.resize(520, 360)
        self._root = root
        self._current_sub = current_subfolder
        self.targets: list[Path] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        hint = QLabel("此操作仅删除目标目录下的 Schinese.dat 文件，绝不会修改或删除 English.dat 及其他资产文件。")
        hint.setWordWrap(True)

        scope_box = QGroupBox("选择清除范围")
        scope_layout = QVBoxLayout(scope_box)
        self.radio_sub = RadioButton(f"仅清除当前选中的目录：{current_subfolder if current_subfolder else '（根）'}")
        self.radio_all = RadioButton(f"清除整个父文件夹：{root}")
        if current_subfolder is not None and current_subfolder != Path("."):
            self.radio_sub.setChecked(True)
        else:
            self.radio_sub.setEnabled(False)
            self.radio_all.setChecked(True)
        self.radio_sub.toggled.connect(self._refresh_targets)
        self.radio_all.toggled.connect(self._refresh_targets)
        scope_layout.addWidget(self.radio_sub)
        scope_layout.addWidget(self.radio_all)

        self.count_label = QLabel("")
        self.count_label.setObjectName("statusPill")
        self.count_label.setWordWrap(True)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setProperty("variant", "danger")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout.addWidget(hint)
        layout.addWidget(scope_box)
        layout.addWidget(self.count_label)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.buttons)
        self._refresh_targets()

    def target_dir(self) -> Path:
        if self.radio_sub.isChecked() and self._current_sub is not None and self._current_sub != Path("."):
            return self._root / self._current_sub
        return self._root

    def _refresh_targets(self) -> None:
        folder = self.target_dir()
        try:
            self.targets = find_schinese_files(folder)
        except (OSError, ValueError) as exc:
            self.targets = []
            self.count_label.setText(f"扫描失败：{exc}")
            self.preview.setPlainText("")
            self.ok_button.setEnabled(False)
            return

        self.count_label.setText(f"将在 {folder} 下找到并永久删除 {len(self.targets)} 个 Schinese.dat 文件。")
        self.ok_button.setText(f"确认清除 {len(self.targets)} 个文件")
        self.ok_button.setEnabled(bool(self.targets))
        lines = [str(p.relative_to(self._root)) for p in self.targets[:60]]
        if len(self.targets) > 60:
            lines.append(f"... 其余 {len(self.targets) - 60} 个文件")
        self.preview.setPlainText("\n".join(lines) if lines else "该范围内没有 Schinese.dat 文件。")


class WorkshopPage(QWidget):
    notify_requested = Signal(str, str)

    def __init__(self, manual_page, tabs, settings: QSettings | None = None) -> None:
        super().__init__()
        self.manual_page = manual_page
        self.tabs = tabs
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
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

        if self.manual_page is not None:
            self.manual_page.file_saved.connect(self._on_manual_file_saved)

        # Top folder selector card
        path_card = make_card()
        path_layout = QHBoxLayout(path_card)
        path_layout.setContentsMargins(12, 10, 12, 10)
        path_layout.setSpacing(8)
        self.workshop_path = LineEdit()
        self.workshop_path.setPlaceholderText("选择 Unturned Workshop / Bundles 父文件夹…")
        last_folder = str(self._settings.value("workshop/root", ""))
        if last_folder:
            self.workshop_path.setText(last_folder)
        self.browse_btn = make_button("浏览…", self._browse_root, icon=FluentIcon.FOLDER)
        self.scan_btn = make_button("扫描刷新", self.scan, variant="primary", icon=FluentIcon.SYNC)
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
        self.search_input.setPlaceholderText("按路径关键词筛选…")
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
        # Interactive + generous defaults avoids Qt's O(N^2) ResizeToContents recalculation on repopulation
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
        saved = self._settings.value("workshop/splitter")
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

    def _auto_scan_enabled(self) -> bool:
        val = self._settings.value("prefs/auto_scan", True)
        return val if isinstance(val, bool) else str(val).strip().lower() in {"1", "true", "yes", "on"}

    def _set_busy(self, busy: bool) -> None:
        self.browse_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("扫描中…" if busy else "扫描刷新")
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
        start_dir = self.workshop_path.text().strip() or str(self._settings.value("paths/unturned_workshop", ""))
        selected = QFileDialog.getExistingDirectory(self, "选择父文件夹", start_dir)
        if selected:
            self.workshop_path.setText(selected)
            if self._auto_scan_enabled():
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
            self._settings.setValue("workshop/root", str(root))
            self._all_entries = entries
            self._checked_sources = set()
            self._selected_folder = Path(".")
            self._comparison_mode = False
            self._comparison_differences = {}
            self.banner_card.setHidden(True)
            self._rebuild_folder_tree()
            self._apply_filters()
            self.notify_requested.emit(f"扫描完成：共找到 {len(entries)} 个 English.dat", "success")

        def _fail(message: str) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "目录扫描失败",
                message,
                context={"目标父文件夹": str(root)},
                tb_text=consume_last_background_traceback(),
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

    def refresh_theme(self) -> None:
        self._apply_filters()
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

        # Compute (translated, total) per directory prefix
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
        # Leading-edge immediate response on single clicks; coalesce rapid multi-clicks so GUI never stalls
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

    @staticmethod
    def _status_tint(status: TranslationStatus) -> QBrush | None:
        if status is TranslationStatus.TRANSLATED:
            return theme_brush("success")
        if status is TranslationStatus.PARTIAL:
            return theme_brush("warning")
        if status is TranslationStatus.UNTRANSLATED_PLACEHOLDER:
            return theme_brush("orange")
        if status is TranslationStatus.NEEDS_CHECK:
            return theme_brush("danger")
        return None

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
        self._send_entries_to_manual([entry], title="批量处理单文件")

    def open_in_manual(self) -> None:
        if self.manual_page is None:
            return
        chosen = self._checked_entries()
        if not chosen:
            row = self.table.currentRow()
            if 0 <= row < len(self._visible_entries):
                chosen = [self._visible_entries[row]]
        if not chosen:
            QMessageBox.information(self, "请先选择项目", "请勾选一个或多个文件，或先选中表格中的一行。")
            return
        title = "版本对照批量队列" if self._comparison_mode else "批量处理队列"
        self._send_entries_to_manual(chosen, title=title)

    def _send_entries_to_manual(self, entries: list[WorkshopEntry], *, title: str) -> None:
        queue_items = [
            ManualQueueItem(
                source=entry.source,
                relative_path=entry.relative_path,
                difference=self._comparison_differences.get(entry.source),
            )
            for entry in entries
        ]
        opened = self.manual_page.open_queue(
            queue_items,
            current_index=0,
            root_label=str(self._root) if self._root else "",
            queue_title=title,
        )
        if opened and self.tabs is not None:
            self.tabs.setCurrentWidget(self.manual_page)

    def _on_manual_file_saved(self, source: Path) -> None:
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
        if not self._all_entries:
            QMessageBox.information(self, "请先扫描", "请先扫描父文件夹或从版本对照导入项目。")
            return
        checked = self._checked_entries()
        if not checked and not self._visible_entries:
            QMessageBox.information(self, "没有可导出项", "当前筛选列表为空，且没有勾选项目。")
            return

        last_fmt = str(self._settings.value("workshop/export_format", "json"))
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
        self._settings.setValue("workshop/export_format", fmt)
        self._settings.sync()
        target_entries = checked if dialog.selected_scope() == "checked" else self._visible_entries
        base_dir = self._root.parent if self._root else Path.cwd()
        stem = self._root.name if self._root and self._root.name else "unturned_localization"

        if fmt == "json":
            default_name = str(base_dir / f"{stem}_zh.json")
            save_path, _ = QFileDialog.getSaveFileName(self, "导出分组 JSON 文件（推荐给 AI 翻译）", default_name, "分组 JSON (*.json)")
            if not save_path:
                return
            try:
                jres = export_entries_to_json(
                    target_entries,
                    Path(save_path),
                    row_filter=dialog.selected_row_filter(),
                    differences=self._comparison_differences,
                    include_rules=dialog.include_json_rules(),
                    include_item_id=dialog.include_json_item_id(),
                    include_review_context=dialog.include_json_review_context(),
                    split_max_entries=dialog.selected_json_split(),
                )
            except (OSError, ValueError) as exc:
                show_error_dialog(
                    self,
                    "导出分组 JSON 失败",
                    str(exc),
                    context={"输出路径": save_path, "导出文件数": len(target_entries)},
                    exc=exc,
                    area="WorkshopExportJson",
                )
                return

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
            return

        columns = dialog.selected_columns()
        if not columns:
            QMessageBox.warning(self, "未选择列", "请至少勾选一个要导出的列。")
            return

        default_name = str(base_dir / f"{stem}.xlsx")
        save_path, _ = QFileDialog.getSaveFileName(self, "导出 Excel 文件", default_name, "Excel 工作簿 (*.xlsx)")
        if not save_path:
            return
        try:
            result = export_entries_to_xlsx(
                target_entries,
                Path(save_path),
                columns=columns,
                row_filter=dialog.selected_row_filter(),
                review_differences=self._comparison_differences,
            )
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "导出 Excel 失败",
                str(exc),
                context={"输出路径": save_path, "导出文件数": len(target_entries)},
                exc=exc,
                area="WorkshopExportExcel",
            )
            return

        msg = f"已导出 {result.file_count} 个文件、共 {result.row_count} 条记录到：\n{result.output_path}"
        if result.skipped_files:
            msg += f"\n\n跳过 {len(result.skipped_files)} 个异常文件：\n" + "\n".join(result.skipped_files[:5])
        QMessageBox.information(self, "导出完成", msg)

    def import_excel(self) -> None:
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

        written, failed = apply_xlsx_import(dialog.plan)
        self._refresh_current_entries()
        fmt_label = "JSON" if ".json" in exts else "Excel"
        note = f"{fmt_label} 导入完成：成功写入 {written} 个 Schinese.dat，失败 {len(failed)} 个。"
        if failed:
            note += "\n\n失败项：\n" + "\n".join(f"{p}: {e}" for p, e in failed[:5])
        QMessageBox.information(self, f"{fmt_label} 导入结果", note)

    def export_schinese_only(self) -> None:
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

        try:
            result = export_schinese_pack(
                self._root,
                dialog.collection.items,
                destination,
                mode=mode,
                wrap_with_root_name=dialog.wrap_with_root_name(),
                overwrite=overwrite,
            )
        except (OSError, ValueError) as exc:
            show_error_dialog(
                self,
                "导出纯汉化包失败",
                str(exc),
                context={"父文件夹": str(self._root), "目标路径": str(destination), "输出模式": mode},
                exc=exc,
                area="WorkshopExportPack",
            )
            return

        if mode == "zip":
            summary = (
                f"已打包导出 {result.exported_count} 个文件（原文件总计 {_format_bytes(result.total_bytes)}），"
                f"压缩包大小 {_format_bytes(result.output_path.stat().st_size)}：\n{result.output_path}"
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
                f"总计 {_format_bytes(result.total_bytes)}）到：\n{result.output_path}"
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

    def clear_chinese_files(self) -> None:
        if self._root is None or not self._root.is_dir():
            QMessageBox.information(self, "先选择父文件夹", "请先选择并扫描父文件夹。")
            return
        dialog = ClearChineseDialog(self, self._root, self._selected_folder)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.targets:
            return

        deleted, errors = delete_schinese_files(dialog.targets, allowed_root=dialog.target_dir())
        self._refresh_current_entries()
        msg = f"已清除 {deleted} 个 Schinese.dat 文件，失败 {len(errors)} 个。"
        if errors:
            msg += "\n\n失败项：\n" + "\n".join(f"{p}: {e}" for p, e in errors[:5])
        QMessageBox.information(self, "批量清除完成", msg)

    def _refresh_current_entries(self) -> None:
        if not self._all_entries:
            return
        if len(self._all_entries) >= 48:
            with ThreadPoolExecutor(max_workers=8) as pool:
                self._all_entries = list(pool.map(lambda e: inspect_workshop_file(e.source, e.relative_path), self._all_entries))
        else:
            self._all_entries = [inspect_workshop_file(e.source, e.relative_path) for e in self._all_entries]
        self._rebuild_folder_tree()
        self._apply_filters()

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

    def closeEvent(self, event) -> None:
        self._runner.stop_and_wait(2000)
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._runner.stop_and_wait(2000)
        self._settings.setValue("workshop/splitter", self.main_splitter.saveState())
        self._settings.sync()
