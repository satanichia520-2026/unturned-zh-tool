"""Detailed error dialog with plain-text rendering, troubleshooting tips, clipboard copy, and .log export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, FluentIcon

from .core.diagnostics import (
    build_diagnostic_report,
    default_export_log_filename,
    export_diagnostic_log,
    log_error,
    suggest_troubleshooting_hint,
)
from .ui_style import make_button, monospace_font


def prompt_export_diagnostic_log(
    parent: QWidget | None,
    report_text: str,
    *,
    prefix: str = "unturned-zh-error",
    dialog_title: str = "导出诊断日志 (.log)",
    done_title: str = "日志已导出",
    done_body_template: str = "诊断日志已保存至：\n{path}\n\n可直接将该文件发送给开发者协助排查。",
) -> Path | None:
    """Shared save-file + open-folder flow for exporting diagnostic .log reports."""
    default_dir = Path.home() / "Desktop"
    if not default_dir.is_dir():
        default_dir = Path.cwd()
    default_path = str(default_dir / default_export_log_filename(prefix))
    save_path, _ = QFileDialog.getSaveFileName(
        parent,
        dialog_title,
        default_path,
        "日志文件 (*.log);;文本文件 (*.txt)",
    )
    if not save_path:
        return None
    try:
        out = export_diagnostic_log(Path(save_path), report_text)
    except OSError as exc:
        QMessageBox.warning(parent, "导出日志失败", str(exc))
        return None

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(done_title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(done_body_template.format(path=out))
    open_btn = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
    box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    if box.clickedButton() is open_btn:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(out.parent)))
    return out


class ErrorDetailDialog(QDialog):
    """Fluent error dialog displaying clear location info, troubleshooting hints, and one-click .log export."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        title: str,
        summary: str,
        detail: str = "",
        context: dict[str, Any] | None = None,
        tb_text: str = "",
        hint: str = "",
        extra_action_text: str = "",
        extra_action_url: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title or "操作失败")
        self.resize(650, 490)
        self.setMinimumSize(500, 380)

        self._title = title
        self._summary = summary
        self._detail = detail
        self._context = dict(context) if context else {}
        self._tb_text = tb_text
        self._hint = hint or suggest_troubleshooting_hint(f"{summary}\n{detail}\n{tb_text}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # Header summary card (semantic red errorCard + PlainText so <br> / <color=...> are NEVER parsed as HTML)
        summary_card = QFrame()
        summary_card.setObjectName("errorCard")
        sc_layout = QVBoxLayout(summary_card)
        sc_layout.setContentsMargins(14, 10, 14, 10)
        sc_layout.setSpacing(6)

        title_lbl = QLabel(title or "操作失败")
        title_lbl.setObjectName("sectionTitle")
        title_lbl.setTextFormat(Qt.TextFormat.PlainText)

        summary_lbl = QLabel(summary)
        summary_lbl.setWordWrap(True)
        summary_lbl.setTextFormat(Qt.TextFormat.PlainText)
        summary_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        sc_layout.addWidget(title_lbl)
        sc_layout.addWidget(summary_lbl)
        layout.addWidget(summary_card)

        # Actionable troubleshooting hint
        if self._hint:
            hint_card = QFrame()
            hint_card.setObjectName("bannerCard")
            hc_layout = QVBoxLayout(hint_card)
            hc_layout.setContentsMargins(12, 8, 12, 8)
            hint_lbl = QLabel(self._hint)
            hint_lbl.setWordWrap(True)
            hint_lbl.setTextFormat(Qt.TextFormat.PlainText)
            hint_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            hc_layout.addWidget(hint_lbl)
            layout.addWidget(hint_card)

        # Technical detail & location panel (monospace for tracebacks & file paths)
        det_title = QLabel("错误详情与定位信息（可复制或导出 .log 文件发给开发者排查）")
        det_title.setObjectName("mutedHint")
        layout.addWidget(det_title)

        self.detail_edit = QPlainTextEdit()
        self.detail_edit.setReadOnly(True)
        self.detail_edit.setFont(monospace_font())
        layout.addWidget(self.detail_edit, 1)

        # Privacy mask toggle
        self.sanitize_check = CheckBox("复制 / 导出日志时自动脱敏本机用户名路径（推荐，保护隐私）")
        self.sanitize_check.setChecked(True)
        self.sanitize_check.toggled.connect(self._on_sanitize_toggled)
        layout.addWidget(self.sanitize_check)

        # Bottom action row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.copy_btn = make_button("复制报错信息", self._copy_report, icon=FluentIcon.COPY)
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(self._reset_copy_button)

        self.export_btn = make_button(
            "导出诊断日志 (.log)…",
            self._export_log,
            icon=FluentIcon.DOWNLOAD,
            tooltip="将本次报错详情、环境信息与最近运行日志保存为 .log 文件，可直接发给开发者排查",
        )
        btn_row.addWidget(self.copy_btn)
        btn_row.addWidget(self.export_btn)
        if extra_action_text and extra_action_url:
            extra_btn = make_button(
                extra_action_text,
                lambda: QDesktopServices.openUrl(QUrl(extra_action_url)),
                variant="subtle",
                icon=FluentIcon.LINK,
            )
            btn_row.addWidget(extra_btn)
        btn_row.addStretch(1)
        self.ok_btn = make_button("确定", self.accept, variant="primary")
        btn_row.addWidget(self.ok_btn)
        layout.addLayout(btn_row)

        self._refresh_detail_view()

    def build_report(self, *, include_recent_logs: bool = True) -> str:
        return build_diagnostic_report(
            title=self._title,
            summary=self._summary,
            detail=self._detail,
            hint=self._hint,
            context=self._context,
            tb_text=self._tb_text,
            include_recent_logs=include_recent_logs,
            sanitize=self.sanitize_check.isChecked(),
        )

    def _on_sanitize_toggled(self, _checked: bool) -> None:
        self._reset_copy_button()
        self._refresh_detail_view()

    def _refresh_detail_view(self) -> None:
        self.detail_edit.setPlainText(self.build_report(include_recent_logs=False))

    def _reset_copy_button(self) -> None:
        self._copy_reset_timer.stop()
        self.copy_btn.setText("复制报错信息")
        if hasattr(self.copy_btn, "setIcon"):
            self.copy_btn.setIcon(FluentIcon.COPY)

    def _copy_report(self) -> None:
        clip = QGuiApplication.clipboard()
        if clip is not None:
            clip.setText(self.build_report(include_recent_logs=True))
        self.copy_btn.setText("已复制")
        if hasattr(self.copy_btn, "setIcon"):
            self.copy_btn.setIcon(FluentIcon.ACCEPT)
        self._copy_reset_timer.start(2200)

    def _export_log(self) -> None:
        prompt_export_diagnostic_log(
            self,
            self.build_report(include_recent_logs=True),
            prefix="unturned-zh-error",
        )


def show_error_dialog(
    parent: QWidget | None,
    title: str,
    summary: str,
    *,
    detail: str = "",
    context: dict[str, Any] | None = None,
    exc: BaseException | None = None,
    tb_text: str = "",
    area: str = "UI",
    hint: str = "",
    extra_action_text: str = "",
    extra_action_url: str = "",
) -> None:
    """Log an error to the runtime diagnostics log and display ErrorDetailDialog."""
    logged_tb = log_error(area, f"{title}: {summary}", exc=exc, tb_text=tb_text, context=context)
    dlg = ErrorDetailDialog(
        parent,
        title=title,
        summary=summary,
        detail=detail,
        context=context,
        tb_text=logged_tb or tb_text,
        hint=hint,
        extra_action_text=extra_action_text,
        extra_action_url=extra_action_url,
    )
    dlg.exec()
