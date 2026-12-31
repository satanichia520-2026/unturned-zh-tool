"""Update notification bottom-right popup and full release notes dialog."""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from .core.updater import RELEASES_PAGE_URL, UpdateInfo
from .preferences import AppPreferences
from .ui_style import get_active_palette, make_button


class UpdateDetailDialog(QDialog):
    """Modal dialog showing new version info, rendered Release Notes, and download page jump."""

    version_ignored = Signal(str)

    def __init__(
        self,
        parent: QWidget | None,
        info: UpdateInfo,
        settings: QSettings | None = None,
        *,
        preferences: AppPreferences | None = None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._prefs = preferences or (AppPreferences(settings, self) if settings is not None else None)
        self.setWindowTitle(f"发现新版本 {info.tag_name}")
        self.resize(560, 440)
        self.setMinimumSize(460, 340)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QFrame()
        header.setObjectName("aboutHero")
        h_layout = QVBoxLayout(header)
        h_layout.setContentsMargins(14, 12, 14, 12)
        h_layout.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_lbl = QLabel(info.release_name or f"未转变者汉化 {info.tag_name}")
        title_lbl.setObjectName("heroTitle")
        new_badge = QLabel(info.tag_name)
        new_badge.setObjectName("tintedBadge")
        title_row.addWidget(title_lbl, 1)
        title_row.addWidget(new_badge)

        meta_parts = [f"当前版本：v{info.current_version}", f"最新版本：{info.tag_name}"]
        if info.published_at:
            meta_parts.append(f"发布日期：{info.published_at}")
        meta_lbl = QLabel("  ｜  ".join(meta_parts))
        meta_lbl.setObjectName("mutedHint")

        h_layout.addLayout(title_row)
        h_layout.addWidget(meta_lbl)
        layout.addWidget(header)

        notes_title = QLabel("更新内容")
        notes_title.setObjectName("sectionTitle")
        layout.addWidget(notes_title)

        pal = get_active_palette()
        self.notes_browser = QTextBrowser()
        self.notes_browser.setOpenExternalLinks(True)
        self.notes_browser.document().setDefaultStyleSheet(
            f"a {{ color: {pal.link_color}; text-decoration: underline; }}"
        )
        notes_md = info.release_notes or "该版本暂未填写详细更新说明，可点击下方按钮前往 GitHub Release 页面查看。"
        self.notes_browser.setMarkdown(notes_md)
        layout.addWidget(self.notes_browser, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.ignore_btn = make_button(
            "忽略此版本",
            self._ignore_version,
            variant="subtle",
            tooltip="启动自动检测将不再提示此版本（手动检查仍可查看）",
        )
        self.close_btn = make_button("稍后提醒", self.reject, variant="subtle")
        self.release_btn = make_button(
            "前往下载页",
            self._open_release_page,
            variant="primary",
            icon=FluentIcon.LINK,
            tooltip=f"在浏览器中打开 {info.html_url}",
        )
        btn_row.addWidget(self.ignore_btn)
        btn_row.addStretch(1)
        if info.download_url and info.download_url != info.html_url:
            self.direct_btn = make_button(
                "直接下载 .exe",
                self._open_direct_download,
                icon=FluentIcon.DOWNLOAD,
                tooltip=f"在浏览器中直接下载安装包：{info.download_url}",
            )
            btn_row.addWidget(self.direct_btn)
        btn_row.addWidget(self.release_btn)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

    def _open_release_page(self) -> None:
        QDesktopServices.openUrl(QUrl(self._info.html_url or RELEASES_PAGE_URL))
        self.accept()

    def _open_direct_download(self) -> None:
        QDesktopServices.openUrl(QUrl(self._info.download_url))
        self.accept()

    def _ignore_version(self) -> None:
        if self._prefs is not None:
            self._prefs.set_ignored_update_version(self._info.latest_version)
        self.version_ignored.emit(self._info.latest_version)
        self.reject()


class UpdateNoticePopup(QFrame):
    """Non-blocking bottom-right small popup card for startup new-version notifications."""

    view_details_requested = Signal(object)  # UpdateInfo
    ignore_requested = Signal(str)  # latest_version

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._info: UpdateInfo | None = None
        self.setObjectName("updatePopup")
        self.setMinimumWidth(364)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.badge = QLabel("NEW")
        self.badge.setObjectName("tintedBadge")
        self.title_label = QLabel("发现新版本")
        self.title_label.setObjectName("sectionTitle")
        self.close_btn = TransparentToolButton(FluentIcon.CLOSE, self)
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setToolTip("关闭提示 (Esc)")
        self.close_btn.setAccessibleName("关闭更新提示")
        self.close_btn.clicked.connect(self.dismiss)
        head.addWidget(self.badge)
        head.addWidget(self.title_label, 1)
        head.addWidget(self.close_btn)

        self.desc_label = QLabel("")
        self.desc_label.setWordWrap(True)
        self.desc_label.setObjectName("mutedHint")

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.view_btn = make_button("查看更新", self._on_view, variant="primary", icon=FluentIcon.UPDATE)
        self.download_btn = make_button("前往下载", self._on_download, icon=FluentIcon.LINK)
        self.ignore_btn = make_button("忽略此版", self._on_ignore, variant="subtle")
        actions.addWidget(self.view_btn)
        actions.addWidget(self.download_btn)
        actions.addStretch(1)
        actions.addWidget(self.ignore_btn)

        layout.addLayout(head)
        layout.addWidget(self.desc_label)
        layout.addLayout(actions)

        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._esc_shortcut.setEnabled(False)
        self._esc_shortcut.activated.connect(self.dismiss)

        self.apply_theme_style()
        self.hide()

    def apply_theme_style(self) -> None:
        pal = get_active_palette()
        self.setStyleSheet(
            f"QFrame#updatePopup {{ background: {pal.card_bg}; color: {pal.text}; "
            f"border: 1.5px solid {pal.accent}; border-radius: 10px; }}"
        )

    def show_update(self, info: UpdateInfo) -> None:
        self._info = info
        self.apply_theme_style()
        self.title_label.setText(f"发现新版本 {info.tag_name}")
        date_part = f"（{info.published_at}）" if info.published_at else ""
        self.desc_label.setText(f"当前 v{info.current_version} → 最新 {info.tag_name}{date_part}")
        self.adjustSize()
        self.reposition()
        self._esc_shortcut.setEnabled(True)
        self.show()
        self.raise_()

    def dismiss(self) -> None:
        self._esc_shortcut.setEnabled(False)
        self.hide()

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        margin_x = 18
        # Offset above the standard bottom-right InfoBar toast area so the two never overlap
        margin_y = 76
        x = max(12, parent.width() - self.width() - margin_x)
        y = max(12, parent.height() - self.height() - margin_y)
        self.move(x, y)

    def _on_view(self) -> None:
        info = self._info
        self.dismiss()
        if info is not None:
            self.view_details_requested.emit(info)

    def _on_download(self) -> None:
        info = self._info
        self.dismiss()
        if info is not None:
            QDesktopServices.openUrl(QUrl(info.html_url or RELEASES_PAGE_URL))

    def _on_ignore(self) -> None:
        info = self._info
        self.dismiss()
        if info is not None:
            self.ignore_requested.emit(info.latest_version)
