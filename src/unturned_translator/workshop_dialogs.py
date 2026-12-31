"""Modal dialogs isolated from WorkshopPage: Excel/JSON export, import preview, pure Schinese pack, and cleanup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, ComboBox, FluentIcon, RadioButton

from .core.diagnostics import build_diagnostic_report, log_error
from .core.excel import EXCEL_COLUMNS, plan_xlsx_import
from .core.json_io import plan_json_import
from .core.workshop import (
    SchineseExportCollection,
    WorkshopEntry,
    collect_schinese_export_items,
    find_schinese_files,
)
from .error_dialog import prompt_export_diagnostic_log
from .ui_style import make_button, monospace_font


def format_bytes(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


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
        self.details.setFont(monospace_font())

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
        prompt_export_diagnostic_log(
            self,
            report,
            prefix="unturned-zh-import-errors",
            dialog_title="导出导入异常日志 (.log)",
            done_title="异常日志已导出",
            done_body_template="全部异常详情已保存至：\n{path}\n\n可直接发给开发者逐条排查。",
        )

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
        self.preview.setFont(monospace_font())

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
            f"预计导出 {zh_count} 个 Schinese.dat，总体积约 {format_bytes(total_bytes)}{extra_note}\n"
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
        self.preview.setFont(monospace_font())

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
