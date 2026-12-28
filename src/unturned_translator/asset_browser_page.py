"""Visual Unturned Asset Browser with card gallery, collapsible categories, slide-in filter drawer, and slide-up detail sheet."""

from __future__ import annotations

from collections import Counter, OrderedDict
import json
from pathlib import Path
import queue
import sys
import threading
import time

from PySide6.QtCore import (
    QAbstractTableModel,
    QEasingCurve,
    QModelIndex,
    QPropertyAnimation,
    QRect,
    QSettings,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    FluentIcon,
    LineEdit,
    ListWidget,
    SearchLineEdit,
    SegmentedWidget,
    TableView,
    TransparentToolButton,
    TreeWidget,
)

from .asset_detail_sheet import AssetDetailSheet
from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.diagnostics import consume_last_background_traceback
from .error_dialog import show_error_dialog
from .core.assets import (
    CATEGORY_TREE_SCHEMA,
    RARITY_LABELS,
    RARITY_ORDER,
    AssetCatalog,
    AssetRecord,
    _friendly_root_label,
    scan_asset_catalog,
)
from .core.icons import (
    detect_icon_category,
    find_icon_for_asset,
    icon_save_path,
    index_icons_by_guid,
    index_icons_categorized,
    normalize_guid,
)
from .core.steam import default_icons_save_dir
from .core.unity_assets import resolve_asset_preview
from .icon_renderer import PreparedIconRender, get_shared_icon_renderer, prepare_icon_render
from .ui_style import FlowLayout, disable_smooth_scroll, get_active_palette, is_dark_mode, make_button, make_card


_CARD_DIMENSIONS: dict[str, tuple[int, int]] = {
    "small": (138, 162),
    "medium": (162, 190),
    "large": (194, 224),
}


def _read_bool(settings: QSettings, key: str, default: bool) -> bool:
    val = settings.value(key, default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


class _AssetListModel(QAbstractTableModel):
    _HEADERS = ("ID", "名称", "英文原名", "类型", "稀有度", "来源", "配方")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._records: list[AssetRecord] = []

    def set_records(self, records: list[AssetRecord]) -> None:
        self.beginResetModel()
        self._records = records
        self.endResetModel()

    def update_records(self, updated: list[AssetRecord]) -> bool:
        if not updated or not self._records:
            return False
        by_key = {r.key: r for r in updated}
        changed_any = False
        last_col = len(self._HEADERS) - 1
        for row, rec in enumerate(self._records):
            fresh = by_key.get(rec.key)
            if fresh is not None:
                self._records[row] = fresh
                self.dataChanged.emit(self.index(row, 0), self.index(row, last_col))
                changed_any = True
        return changed_any

    def record_at(self, row: int) -> AssetRecord | None:
        if 0 <= row < len(self._records):
            return self._records[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._records)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self._HEADERS):
                return self._HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._records)):
            return None
        rec = self._records[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return rec
        if role == Qt.ItemDataRole.DisplayRole:
            col = index.column()
            if col == 0:
                return str(rec.asset_id) if rec.asset_id is not None else "—"
            if col == 1:
                return rec.display_name
            if col == 2:
                return rec.english_name
            if col == 3:
                return rec.type_label
            if col == 4:
                return RARITY_LABELS.get(rec.rarity, rec.rarity or "—")
            if col == 5:
                return rec.source_label or ("原版" if rec.origin == "vanilla" else "模组")
            if col == 6:
                return f"{len(rec.blueprints)} 条" if rec.blueprints else "—"
        if role == Qt.ItemDataRole.ToolTipRole:
            id_txt = f"ID: {rec.asset_id}" if rec.asset_id is not None else "无数字 ID"
            return f"{rec.display_name} ({rec.english_name})\n{id_txt} · {rec.type_label}\n{rec.relative_path}"
        return None


class _AssetCardDelegate(QStyledItemDelegate):
    """High-performance custom card painter with lazy LRU icon decoding."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._card_size = _CARD_DIMENSIONS["medium"]
        self._icon_lookup: dict[int, Path] = {}
        self._record_icons: dict[str, Path] = {}
        self._pix_cache: OrderedDict[tuple[str, int, int], QPixmap] = OrderedDict()
        self._max_cache = 450
        self._cached_font_key: tuple[str, int, int] | None = None
        self._ph_font = QFont()
        self._bp_font = QFont()
        self._name_font = QFont()
        self._sub_font = QFont()
        self._fm_name = QFontMetrics(self._name_font)
        self._fm_sub = QFontMetrics(self._sub_font)

    def _ensure_fonts(self, base_font: QFont) -> None:
        key = (base_font.family(), base_font.pixelSize(), base_font.pointSize())
        if key == self._cached_font_key:
            return
        self._cached_font_key = key
        self._name_font = QFont(base_font)
        self._name_font.setBold(True)
        self._sub_font = QFont(base_font)
        if base_font.pixelSize() > 0:
            self._sub_font.setPixelSize(max(10, base_font.pixelSize() - 1))
        else:
            self._sub_font.setPointSize(max(8, base_font.pointSize() - 1))
        self._ph_font = QFont(self._sub_font)
        self._ph_font.setBold(True)
        self._bp_font = QFont(base_font)
        self._bp_font.setPointSize(7)
        self._bp_font.setBold(True)
        self._fm_name = QFontMetrics(self._name_font)
        self._fm_sub = QFontMetrics(self._sub_font)

    def set_card_size_code(self, code: str) -> None:
        self._card_size = _CARD_DIMENSIONS.get(code, _CARD_DIMENSIONS["medium"])
        self._pix_cache.clear()

    def set_icon_lookup(self, lookup: dict[int, Path], record_icons: dict[str, Path] | None = None) -> None:
        self._icon_lookup = lookup
        self._record_icons = record_icons if record_icons is not None else {}
        self._pix_cache.clear()

    def update_record_icon(self, record_key: str, path: Path) -> None:
        self._record_icons[record_key] = path
        stale = [k for k in self._pix_cache if k[0] == record_key]
        for k in stale:
            self._pix_cache.pop(k, None)

    def update_record_pixmap(self, record_key: str, path: Path, img: QImage) -> None:
        """Immediately cache a freshly rendered QImage as a scaled QPixmap without waiting for disk I/O."""
        self._record_icons[record_key] = path
        stale = [k for k in self._pix_cache if k[0] == record_key]
        for k in stale:
            self._pix_cache.pop(k, None)
        if img.isNull():
            return
        card_w, card_h = self._card_size
        box_w = max(32, (card_w - 16) - 10)
        box_h = max(32, int(card_h * 0.54) - 10)
        pix = QPixmap.fromImage(img).scaled(
            box_w,
            box_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        cache_key = (record_key, box_w, box_h)
        self._pix_cache[cache_key] = pix
        while len(self._pix_cache) > self._max_cache:
            self._pix_cache.popitem(last=False)

    def _get_thumbnail(self, rec: AssetRecord, box_w: int, box_h: int) -> QPixmap | None:
        path = self._record_icons.get(rec.key)
        if path is None and rec.asset_id is not None:
            path = self._icon_lookup.get(rec.asset_id)
        if path is None:
            return None
        cache_key = (rec.key, box_w, box_h)
        cached = self._pix_cache.get(cache_key)
        if cached is not None:
            self._pix_cache.move_to_end(cache_key)
            return cached if not cached.isNull() else None

        if not path.is_file():
            return None
        pix = QPixmap(str(path))
        if not pix.isNull():
            pix = pix.scaled(
                box_w,
                box_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._pix_cache[cache_key] = pix
            while len(self._pix_cache) > self._max_cache:
                self._pix_cache.popitem(last=False)
            return pix
        return None

    def sizeHint(self, _option: QStyleOptionViewItem, _index: QModelIndex) -> QSize:
        return QSize(self._card_size[0] + 10, self._card_size[1] + 10)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        rec: AssetRecord | None = index.data(Qt.ItemDataRole.UserRole)
        if rec is None:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._ensure_fonts(option.font)

        is_dark = is_dark_mode()
        pal = get_active_palette()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)

        rect = option.rect.adjusted(5, 5, -5, -5)
        card_bg = QColor("#2b2b30" if is_dark else "#ffffff")
        thumb_bg = QColor("#202026" if is_dark else "#f1f5f9")
        border_col = QColor(pal.accent) if (selected or hovered) else QColor("#42424d" if is_dark else "#cbd5e1")
        text_main = QColor("#f3f4f6" if is_dark else "#0f172a")
        text_muted = QColor("#a1a1aa" if is_dark else "#5c6b7f")

        # Card surface
        painter.setPen(QPen(border_col, 2.0 if (selected or hovered) else 1.0))
        painter.setBrush(QBrush(card_bg))
        painter.drawRoundedRect(rect, 9, 9)

        # Rarity top stripe
        stripe_rect = QRect(rect.left() + 1, rect.top() + 1, rect.width() - 2, 4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(rec.rarity_color))
        painter.drawRoundedRect(stripe_rect, 2, 2)

        # Thumbnail box
        thumb_h = int(rect.height() * 0.54)
        thumb_rect = QRect(rect.left() + 8, rect.top() + 11, rect.width() - 16, thumb_h)
        painter.setBrush(thumb_bg)
        painter.drawRoundedRect(thumb_rect, 6, 6)

        pix = self._get_thumbnail(rec, max(32, thumb_rect.width() - 10), max(32, thumb_h - 10))
        if pix is not None:
            px = thumb_rect.left() + (thumb_rect.width() - pix.width()) // 2
            py = thumb_rect.top() + (thumb_rect.height() - pix.height()) // 2
            painter.drawPixmap(px, py, pix)
        else:
            # Clean themed monogram placeholder when no 2D icon exists
            badge_bg = QColor(rec.rarity_color)
            badge_bg.setAlpha(45 if is_dark else 28)
            pill = QRect(thumb_rect.center().x() - 36, thumb_rect.center().y() - 15, 72, 30)
            painter.setBrush(badge_bg)
            painter.drawRoundedRect(pill, 6, 6)
            painter.setFont(self._ph_font)
            painter.setPen(QColor(rec.rarity_color))
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, rec.type_label[:6])

        # Blueprint indicator dot at top-right of thumbnail
        if rec.blueprints:
            bp_rect = QRect(thumb_rect.right() - 34, thumb_rect.top() + 4, 30, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent))
            painter.drawRoundedRect(bp_rect, 4, 4)
            painter.setFont(self._bp_font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(bp_rect, Qt.AlignmentFlag.AlignCenter, "配方")

        # Title (Display Name)
        painter.setFont(self._name_font)
        painter.setPen(text_main)
        fm_name = self._fm_name
        name_rect = QRect(rect.left() + 9, thumb_rect.bottom() + 7, rect.width() - 18, fm_name.height() + 2)
        elided_name = fm_name.elidedText(rec.display_name, Qt.TextElideMode.ElideRight, name_rect.width())
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_name)

        # Secondary English subtitle (if translated) or type
        painter.setFont(self._sub_font)
        painter.setPen(text_muted)
        fm_sub = self._fm_sub
        sub_text = rec.english_name if (rec.chinese_name and rec.english_name != rec.chinese_name) else rec.type_label
        sub_rect = QRect(rect.left() + 9, name_rect.bottom() + 1, rect.width() - 18, fm_sub.height() + 1)
        painter.drawText(
            sub_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm_sub.elidedText(sub_text, Qt.TextElideMode.ElideRight, sub_rect.width()),
        )

        # Bottom metadata row (#ID + origin/type)
        foot_y = rect.bottom() - fm_sub.height() - 6
        foot_rect = QRect(rect.left() + 9, foot_y, rect.width() - 18, fm_sub.height() + 2)
        id_str = f"#{rec.asset_id}" if rec.asset_id is not None else "无ID"
        right_str = "原版" if rec.origin == "vanilla" else rec.type_label
        painter.setPen(QColor(pal.accent))
        painter.drawText(foot_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, id_str)
        painter.setPen(text_muted)
        painter.drawText(foot_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right_str)

        painter.restore()


class _FilterOptionsDrawer(QWidget):
    """Right-side slide-in drawer consolidating filters and quick browser preferences."""

    filters_changed = Signal()
    card_size_changed = Signal(str)
    merge_vanilla_changed = Signal(bool)
    preview_toggles_changed = Signal(bool, bool)

    def __init__(self, parent: QWidget, settings: QSettings) -> None:
        super().__init__(parent)
        self._settings = settings
        self._is_open = False
        self._closing = False

        self.panel = QFrame(self)
        self.panel.setObjectName("card")
        outer = QVBoxLayout(self.panel)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("筛选与浏览选项")
        title.setObjectName("sectionTitle")
        close_btn = TransparentToolButton(FluentIcon.CLOSE, self)
        close_btn.clicked.connect(self.slide_close)
        head.addWidget(title, 1)
        head.addWidget(close_btn)
        outer.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Origin filter
        layout.addWidget(QLabel("资产来源："))
        self.origin_combo = ComboBox()
        self.origin_combo.addItem("全部来源（模组 + 原版）", userData="all")
        self.origin_combo.addItem("仅当前模组 / 地图", userData="mod")
        self.origin_combo.addItem("仅游戏本体原版", userData="vanilla")
        self.origin_combo.currentIndexChanged.connect(lambda *_a: self.filters_changed.emit())
        layout.addWidget(self.origin_combo)

        # Rarity filter
        layout.addWidget(QLabel("稀有度筛选："))
        self.rarity_combo = ComboBox()
        self.rarity_combo.addItem("全部稀有度", userData="all")
        for r in RARITY_ORDER:
            self.rarity_combo.addItem(RARITY_LABELS[r], userData=r)
        self.rarity_combo.currentIndexChanged.connect(lambda *_a: self.filters_changed.emit())
        layout.addWidget(self.rarity_combo)

        # Feature checkboxes
        layout.addWidget(QLabel("特征筛选："))
        self.only_bp_check = CheckBox("仅显示含合成/修理/拆解配方")
        self.only_icon_check = CheckBox("仅显示有 2D 图标的资产")
        self.only_zh_check = CheckBox("仅显示已汉化中文名称")
        for cb in (self.only_bp_check, self.only_icon_check, self.only_zh_check):
            cb.toggled.connect(lambda *_a: self.filters_changed.emit())
            layout.addWidget(cb)

        # Divider
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(sep)

        # Card size
        layout.addWidget(QLabel("图鉴卡片尺寸："))
        self.size_combo = ComboBox()
        self.size_combo.addItem("紧凑 (小卡)", userData="small")
        self.size_combo.addItem("标准 (中卡)", userData="medium")
        self.size_combo.addItem("宽敞 (大卡)", userData="large")
        saved_size = str(self._settings.value("prefs/browser_card_size", "medium"))
        sidx = self.size_combo.findData(saved_size)
        self.size_combo.setCurrentIndex(sidx if sidx >= 0 else 1)
        self.size_combo.currentIndexChanged.connect(self._on_size_changed)
        layout.addWidget(self.size_combo)

        # Quick switches synced with Settings
        layout.addWidget(QLabel("快捷开关（与「设置」页同步）："))
        self.merge_vanilla_check = CheckBox("合并游戏本体原版资产（用于解析原版材料）")
        self.merge_vanilla_check.setChecked(_read_bool(self._settings, "prefs/browser_merge_vanilla", True))
        self.merge_vanilla_check.toggled.connect(self._on_merge_toggled)

        self.preview_3d_check = CheckBox("详情页启用 3D 模型预览")
        self.preview_3d_check.setChecked(_read_bool(self._settings, "prefs/preview_3d", True))
        self.preview_3d_check.toggled.connect(self._on_preview_toggled)

        self.preview_2d_check = CheckBox("详情页启用 2D 图片预览")
        self.preview_2d_check.setChecked(_read_bool(self._settings, "prefs/preview_icons", True))
        self.preview_2d_check.toggled.connect(self._on_preview_toggled)

        for cb in (self.merge_vanilla_check, self.preview_3d_check, self.preview_2d_check):
            layout.addWidget(cb)

        layout.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addWidget(make_button("重置筛选", self.reset_filters, variant="subtle"))
        footer.addStretch(1)
        footer.addWidget(make_button("完成", self.slide_close, variant="primary"))
        outer.addLayout(footer)

        self._anim = QPropertyAnimation(self.panel, b"geometry", self)
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_anim_done)

        self._esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc.activated.connect(self.slide_close)
        self.hide()

    def _on_size_changed(self) -> None:
        code = str(self.size_combo.currentData() or "medium")
        self._settings.setValue("prefs/browser_card_size", code)
        self._settings.sync()
        self.card_size_changed.emit(code)

    def _on_merge_toggled(self, checked: bool) -> None:
        self._settings.setValue("prefs/browser_merge_vanilla", checked)
        self._settings.sync()
        self.merge_vanilla_changed.emit(checked)

    def _on_preview_toggled(self) -> None:
        self.preview_toggles_changed.emit(self.preview_3d_check.isChecked(), self.preview_2d_check.isChecked())

    def sync_from_settings(self) -> None:
        for w in (self.merge_vanilla_check, self.preview_3d_check, self.preview_2d_check, self.size_combo):
            w.blockSignals(True)
        self.merge_vanilla_check.setChecked(_read_bool(self._settings, "prefs/browser_merge_vanilla", True))
        self.preview_3d_check.setChecked(_read_bool(self._settings, "prefs/preview_3d", True))
        self.preview_2d_check.setChecked(_read_bool(self._settings, "prefs/preview_icons", True))
        sidx = self.size_combo.findData(str(self._settings.value("prefs/browser_card_size", "medium")))
        if sidx >= 0:
            self.size_combo.setCurrentIndex(sidx)
        for w in (self.merge_vanilla_check, self.preview_3d_check, self.preview_2d_check, self.size_combo):
            w.blockSignals(False)

    def active_filter_count(self) -> int:
        cnt = 0
        if self.origin_combo.currentData() != "all":
            cnt += 1
        if self.rarity_combo.currentData() != "all":
            cnt += 1
        if self.only_bp_check.isChecked():
            cnt += 1
        if self.only_icon_check.isChecked():
            cnt += 1
        if self.only_zh_check.isChecked():
            cnt += 1
        return cnt

    def reset_filters(self) -> None:
        for w in (self.origin_combo, self.rarity_combo, self.only_bp_check, self.only_icon_check, self.only_zh_check):
            w.blockSignals(True)
        self.origin_combo.setCurrentIndex(0)
        self.rarity_combo.setCurrentIndex(0)
        self.only_bp_check.setChecked(False)
        self.only_icon_check.setChecked(False)
        self.only_zh_check.setChecked(False)
        for w in (self.origin_combo, self.rarity_combo, self.only_bp_check, self.only_icon_check, self.only_zh_check):
            w.blockSignals(False)
        self.filters_changed.emit()

    def _target_rect(self) -> QRect:
        pw = min(330, max(260, int(self.width() * 0.34)))
        return QRect(self.width() - pw - 8, 8, pw, max(200, self.height() - 16))

    def _hidden_rect(self) -> QRect:
        t = self._target_rect()
        return QRect(self.width() + 10, t.y(), t.width(), t.height())

    def sync_geometry_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        if self._is_open and not self._closing and self._anim.state() != QPropertyAnimation.State.Running:
            self.panel.setGeometry(self._target_rect())

    def slide_open(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._closing = False
        self._is_open = True
        self.raise_()
        self.show()
        self._anim.stop()
        self.panel.setGeometry(self._hidden_rect())
        self._anim.setStartValue(self._hidden_rect())
        self._anim.setEndValue(self._target_rect())
        self._anim.start()

    def slide_close(self) -> None:
        if not self._is_open:
            return
        self._closing = True
        self._anim.stop()
        self._anim.setStartValue(self.panel.geometry())
        self._anim.setEndValue(self._hidden_rect())
        self._anim.start()

    def _on_anim_done(self) -> None:
        if self._closing:
            self._closing = False
            self._is_open = False
            self.hide()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        alpha = 120 if is_dark_mode() else 75
        painter.fillRect(self.rect(), QColor(10, 15, 28, alpha))

    def mousePressEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.slide_close()
            event.accept()
            return
        super().mousePressEvent(event)


class MultiSourcePickerDialog(QDialog):
    """Searchable multi-select dialog to combine multiple Workshop mods, Maps, and custom folders."""

    def __init__(
        self,
        parent: QWidget,
        *,
        available_sources: list[tuple[str, Path]],
        selected_paths: list[Path],
        default_browse_dir: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择要联合索引的模组 / 地图（支持多选）")
        self.resize(620, 500)
        self._default_browse_dir = default_browse_dir
        self._seen_resolved: set[Path] = set()

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        hint = QLabel(
            "可同时勾选多个创意工坊模组、地图或本地目录，软件会将它们联合建立索引，"
            "以完整解析跨模组合成配方树、枪械默认配件与物品引用关系。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("mutedHint")

        self.search_input = SearchLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("筛选模组名、地图名或创意工坊 ID…")
        self.search_input.textChanged.connect(self._filter_list)

        self.list_widget = ListWidget()
        disable_smooth_scroll(self.list_widget)
        self.list_widget.setAlternatingRowColors(False)

        selected_resolved: set[Path] = set()
        for sp in selected_paths:
            try:
                selected_resolved.add(sp.resolve())
            except OSError:
                selected_resolved.add(sp)

        for label, path in available_sources:
            self._append_item(label, path, checked=(self._safe_resolve(path) in selected_resolved))

        for sp in selected_paths:
            if self._safe_resolve(sp) not in self._seen_resolved and sp.is_dir():
                self._append_item(f"[自定义] {_friendly_root_label(sp)}", sp, checked=True)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        action_row.addWidget(make_button("添加其他目录…", self._add_custom_folder))
        action_row.addWidget(make_button("全选当前", self._select_all_visible, variant="subtle"))
        action_row.addWidget(make_button("清空勾选", self._clear_all, variant="subtle"))
        action_row.addStretch(1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("statusPill")
        action_row.addWidget(self.count_label)

        self.list_widget.itemChanged.connect(lambda _it: self._update_count())

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("确定")
        ok_btn.setProperty("variant", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(hint)
        layout.addWidget(self.search_input)
        layout.addWidget(self.list_widget, 1)
        layout.addLayout(action_row)
        layout.addWidget(buttons)
        self._update_count()

    @staticmethod
    def _safe_resolve(p: Path) -> Path:
        try:
            return p.resolve()
        except OSError:
            return p

    def _append_item(self, label: str, path: Path, *, checked: bool) -> None:
        res = self._safe_resolve(path)
        if res in self._seen_resolved:
            return
        self._seen_resolved.add(res)
        item = QListWidgetItem(f"{label}  —  {path}")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, str(path))
        item.setToolTip(str(path))
        self.list_widget.addItem(item)

    def _add_custom_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "添加模组或地图文件夹", self._default_browse_dir)
        if not chosen:
            return
        p = Path(chosen)
        res = self._safe_resolve(p)
        if res in self._seen_resolved:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                if self._safe_resolve(Path(str(it.data(Qt.ItemDataRole.UserRole)))) == res:
                    it.setCheckState(Qt.CheckState.Checked)
                    self.list_widget.scrollToItem(it)
                    break
        else:
            self._append_item(f"[自定义] {_friendly_root_label(p)}", p, checked=True)
            self.list_widget.scrollToBottom()
        self._update_count()

    def _filter_list(self, text: str) -> None:
        kw = text.strip().casefold()
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            it.setHidden(bool(kw) and kw not in it.text().casefold())

    def _select_all_visible(self) -> None:
        self.list_widget.blockSignals(True)
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if not it.isHidden():
                it.setCheckState(Qt.CheckState.Checked)
        self.list_widget.blockSignals(False)
        self._update_count()

    def _clear_all(self) -> None:
        self.list_widget.blockSignals(True)
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setCheckState(Qt.CheckState.Unchecked)
        self.list_widget.blockSignals(False)
        self._update_count()

    def _update_count(self) -> None:
        cnt = len(self.selected_paths())
        self.count_label.setText(f"已选 {cnt} 个目录")

    def selected_paths(self) -> list[Path]:
        out: list[Path] = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                raw = str(it.data(Qt.ItemDataRole.UserRole) or "").strip()
                if raw:
                    out.append(Path(raw))
        return out


class AssetBrowserPage(QWidget):
    """Main Asset Browser tab with visual card gallery, category tree, side filter drawer, and slide-up detail sheet."""

    open_in_manual_requested = Signal(Path)
    preview_toggles_synced = Signal(bool, bool)
    browser_prefs_synced = Signal()
    icons_saved = Signal()
    notify_requested = Signal(str, str)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings or QSettings("UnturnedTranslator", "UnturnedTranslator")
        self._runner = BackgroundTaskRunner(self)

        # Non-blocking viewport-prioritized icon streaming state
        self._stream_lock = threading.Lock()
        self._stream_pending: list[tuple[AssetRecord, Path]] = []
        self._stream_pending_keys: set[str] = set()
        self._stream_cancel = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._stream_ready_q: queue.Queue[tuple[AssetRecord, Path, PreparedIconRender] | None] = queue.Queue(maxsize=24)
        self._stream_running = False
        self._stream_force_overwrite = False
        self._stream_total = 0
        self._stream_done = 0
        self._stream_saved = 0
        self._stream_last_btn_update = 0.0
        self._stream_timer = QTimer(self)
        self._stream_timer.setInterval(30)
        self._stream_timer.timeout.connect(self._drain_icon_stream)
        self._scroll_prio_timer = QTimer(self)
        self._scroll_prio_timer.setSingleShot(True)
        self._scroll_prio_timer.setInterval(90)
        self._scroll_prio_timer.timeout.connect(self._promote_visible_icons)

        self._catalog: AssetCatalog | None = None
        self._selected_roots: list[Path] = []
        self._icon_lookup: dict[int, Path] = {}
        self._icon_by_cat: dict[tuple[str, int], Path] = {}
        self._icon_by_guid: dict[str, Path] = {}
        self._record_icons: dict[str, Path] = {}
        self._selected_category: tuple[str, str] = ("all", "all")

        # --- Minimalist Top Bar ---
        top_card = make_card()
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(12, 9, 12, 9)
        top_layout.setSpacing(7)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.root_input = LineEdit()
        self.root_input.setPlaceholderText("选择或输入 Unturned 模组 / 地图目录（点击“选择模组/地图…”支持多选联合索引）…")
        self.root_input.textEdited.connect(self._on_root_input_edited)

        self.pick_sources_btn = make_button(
            "选择模组/地图…",
            self.open_source_picker,
            icon=FluentIcon.TILES,
            tooltip="从已安装的地图、创意工坊模组与自定义目录中多选联合索引（支持跨模组配方解析）",
        )
        self.browse_btn = make_button(
            "添加目录…",
            self._browse_root,
            icon=FluentIcon.FOLDER,
            tooltip="浏览文件夹并添加到当前待索引目录列表",
        )
        self.scan_btn = make_button("扫描索引", self.scan, variant="primary", icon=FluentIcon.SYNC)
        row1.addWidget(QLabel("资产目录"))
        row1.addWidget(self.root_input, 1)
        row1.addWidget(self.pick_sources_btn)
        row1.addWidget(self.browse_btn)
        row1.addWidget(self.scan_btn)

        # Compact chip bar shown when 2+ mod/map roots are selected
        self.sources_chip_bar = QWidget()
        self._sources_chip_layout = FlowLayout(self.sources_chip_bar, margin=0, h_spacing=6, v_spacing=4)
        self.sources_chip_bar.setHidden(True)

        # Restore persisted single or multi roots
        saved_roots_raw = str(self._settings.value("asset_browser/roots", "") or "").strip()
        restored_roots: list[Path] = []
        if saved_roots_raw:
            try:
                parsed = json.loads(saved_roots_raw)
                if isinstance(parsed, list):
                    restored_roots = [Path(p) for p in parsed if isinstance(p, str) and p.strip()]
            except ValueError:
                restored_roots = []
        if not restored_roots:
            saved_root = str(self._settings.value("asset_browser/root", "") or "").strip()
            if saved_root:
                restored_roots = [Path(saved_root)]
        self.set_selected_roots(restored_roots)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.toggle_cat_btn = make_button("隐藏分类", self._toggle_category_pane, variant="subtle")
        self.search_input = SearchLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("快速搜索：中文名 / 英文名 / 物品 ID / GUID …")
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_filters)
        self.search_input.textChanged.connect(lambda _t: self._search_timer.start())

        self.view_mode_seg = SegmentedWidget()
        self.view_mode_seg.addItem("grid", "网格图鉴", lambda: self._set_view_mode("grid"), icon=FluentIcon.TILES)
        self.view_mode_seg.addItem("list", "列表", lambda: self._set_view_mode("list"), icon=FluentIcon.VIEW)
        self.view_mode_seg.setCurrentItem("grid")
        self.gen_icons_btn = make_button(
            "生成 2D 图标",
            self.generate_icons_for_visible,
            variant="subtle",
            icon=FluentIcon.PHOTO,
            tooltip="扫描后将自动在后台流式生成缺失的 2D 图标（按 GUID 保存至同级 Icons 目录）；点击可随时停止或手动重新生成",
        )
        self.gen_icons_btn.setEnabled(False)
        self.filter_drawer_btn = make_button(
            "筛选与选项",
            self.open_filter_drawer,
            icon=FluentIcon.FILTER,
            tooltip="打开右侧筛选与浏览选项抽屉（稀有度、来源、卡片尺寸、3D/2D 开关）",
        )
        self.count_pill = QLabel("未加载资产")
        self.count_pill.setObjectName("statusPill")

        row2.addWidget(self.toggle_cat_btn)
        row2.addWidget(self.search_input, 1)
        row2.addWidget(self.view_mode_seg)
        row2.addWidget(self.gen_icons_btn)
        row2.addWidget(self.filter_drawer_btn)
        row2.addWidget(self.count_pill)

        top_layout.addLayout(row1)
        top_layout.addWidget(self.sources_chip_bar)
        top_layout.addLayout(row2)

        # Async loading banner
        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._cancel_active_task)

        # --- Main Spacious Canvas ---
        self.category_tree = TreeWidget()
        self.category_tree.setBorderVisible(True)
        self.category_tree.setBorderRadius(8)
        disable_smooth_scroll(self.category_tree)
        self.category_tree.setHeaderLabels(("分类浏览",))
        self.category_tree.setAlternatingRowColors(False)
        self.category_tree.currentItemChanged.connect(self._on_category_changed)

        self.cat_card = make_card()
        cat_layout = QVBoxLayout(self.cat_card)
        cat_layout.setContentsMargins(8, 8, 8, 8)
        cat_layout.addWidget(self.category_tree, 1)

        # Shared model for both Grid Gallery and Table List
        self.model = _AssetListModel(self)
        self.card_delegate = _AssetCardDelegate(self)
        self.card_delegate.set_card_size_code(str(self._settings.value("prefs/browser_card_size", "medium")))

        self.grid_view = QListView()
        self.grid_view.setModel(self.model)
        self.grid_view.setItemDelegate(self.card_delegate)
        self.grid_view.setViewMode(QListView.ViewMode.IconMode)
        self.grid_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid_view.setMovement(QListView.Movement.Static)
        self.grid_view.setUniformItemSizes(True)
        self.grid_view.setWrapping(True)
        self.grid_view.setSpacing(4)
        self.grid_view.setMouseTracking(True)
        self.grid_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.grid_view.clicked.connect(self._on_item_clicked)
        self.grid_view.verticalScrollBar().valueChanged.connect(lambda _v: self._scroll_prio_timer.start())

        self.table_view = TableView()
        self.table_view.setBorderVisible(True)
        self.table_view.setBorderRadius(8)
        disable_smooth_scroll(self.table_view)
        self.table_view.setModel(self.model)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.setAlternatingRowColors(False)
        self.table_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        th = self.table_view.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        th.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        th.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table_view.clicked.connect(self._on_item_clicked)

        self.empty_hint = QLabel(
            "选择模组/地图目录并点击“扫描索引”，即可用图鉴卡片墙快速浏览全部资产。\n"
            "点击任意卡片将从下方平滑滑出详情面板（含 3D/2D 预览、属性、递归合成树与关联引用）。"
        )
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setObjectName("mutedHint")
        self.empty_hint.setWordWrap(True)

        self.view_stack = QStackedWidget()
        self.view_stack.addWidget(self.grid_view)  # 0: grid
        self.view_stack.addWidget(self.table_view)  # 1: list
        self.view_stack.addWidget(self.empty_hint)  # 2: empty
        self.view_stack.setCurrentIndex(2)
        self._active_view_mode = "grid"

        gallery_card = make_card()
        g_layout = QVBoxLayout(gallery_card)
        g_layout.setContentsMargins(8, 8, 8, 8)
        g_layout.addWidget(self.view_stack, 1)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self.cat_card)
        self.main_splitter.addWidget(gallery_card)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 6)
        self.main_splitter.setSizes([195, 920])
        if saved_split := self._settings.value("asset_browser/splitter"):
            self.main_splitter.restoreState(saved_split)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(top_card)
        layout.addWidget(self.loading_banner)
        layout.addWidget(self.main_splitter, 1)

        # Overlay Drawers (Right Filter Drawer & Bottom Detail Sheet)
        self.filter_drawer = _FilterOptionsDrawer(self, self._settings)
        self.filter_drawer.filters_changed.connect(self._apply_filters)
        self.filter_drawer.card_size_changed.connect(self._on_card_size_changed)
        self.filter_drawer.merge_vanilla_changed.connect(self._on_merge_vanilla_changed)
        self.filter_drawer.preview_toggles_changed.connect(self._on_drawer_preview_toggled)

        self.detail_sheet = AssetDetailSheet(self)
        self.detail_sheet.open_in_manual_requested.connect(self.open_in_manual_requested.emit)
        self.detail_sheet.icon_generated.connect(self._on_single_icon_generated)
        self.detail_sheet.record_localization_updated.connect(self._on_detail_record_refreshed)
        self.detail_sheet.notify_requested.connect(self.notify_requested.emit)

        self.refresh_quick_sources()
        self.apply_settings()

    # --- Settings & Steam integration ---
    def _configured_icons_dir(self) -> str:
        configured = str(self._settings.value("paths/icons_dir", "") or self._settings.value("manual/icons", "")).strip()
        if configured:
            return configured
        base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        return str(default_icons_save_dir(app_dir=base_dir, create=True))

    def _reload_icon_index(self) -> None:
        icons_dir = self._configured_icons_dir()
        icons_root = Path(icons_dir) if icons_dir else None
        if icons_root is not None and icons_root.is_dir():
            self._icon_by_guid = index_icons_by_guid(icons_root)
            self._icon_by_cat, self._icon_lookup = index_icons_categorized(icons_root)
        else:
            self._icon_by_guid = {}
            self._icon_by_cat, self._icon_lookup = {}, {}
        self._rebuild_record_icon_map()

    def _rebuild_record_icon_map(self) -> None:
        self._record_icons = {}
        icons_dir = self._configured_icons_dir()
        icons_root = Path(icons_dir) if icons_dir else None
        has_legacy_index = bool(self._icon_by_cat or self._icon_lookup)
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        game_root = Path(game_text) if (has_legacy_index and game_text) else None
        ws_root = Path(ws_text) if (has_legacy_index and ws_text) else None
        if self._catalog is not None and icons_root is not None:
            by_guid = self._icon_by_guid
            # Fast O(N) pure-RAM lookup for GUID-named icons; avoid thousands of Path.resolve()/stat calls on GUI thread
            for rec in self._catalog.records:
                norm_guid = normalize_guid(rec.guid)
                hit: Path | None = by_guid.get(norm_guid) if norm_guid else None
                if hit is None and (has_legacy_index or not norm_guid):
                    cat = (
                        detect_icon_category(
                            rec.folder,
                            game_root=game_root,
                            workshop_root=ws_root,
                            origin=rec.origin,
                        )
                        if (has_legacy_index or not norm_guid)
                        else ""
                    )
                    hit = find_icon_for_asset(
                        icons_root,
                        asset_guid=rec.guid,
                        category=cat,
                        asset_folder_name=rec.folder.name,
                        asset_id=rec.asset_id,
                        asset_path=rec.folder,
                        by_guid=by_guid,
                        by_cat=self._icon_by_cat,
                        flat=self._icon_lookup,
                    )
                if hit is not None:
                    self._record_icons[rec.key] = hit
        self.card_delegate.set_icon_lookup(self._icon_lookup, self._record_icons)

    def _on_detail_record_refreshed(self, rec: AssetRecord) -> None:
        if self.model.update_records([rec]):
            self.grid_view.viewport().update()

    def refresh_localization_for_file(self, file_path: Path) -> None:
        """Immediately refresh asset localization in memory & UI when ManualPage saves a Schinese.dat."""
        if self._catalog is None:
            return
        folder = Path(file_path).parent if Path(file_path).suffix else Path(file_path)
        updated = self._catalog.refresh_folder_localization(folder)
        if not updated:
            return
        if self.filter_drawer.only_zh_check.isChecked():
            self._apply_filters()
        else:
            if self.model.update_records(updated):
                self.grid_view.viewport().update()
        self.detail_sheet.refresh_active_localization(updated)

    def refresh_open_detail_if_any(self) -> None:
        """Re-check disk localization for the currently open detail sheet when returning to this tab."""
        if self.detail_sheet._is_open:
            self.detail_sheet.refresh_active_localization(None)

    def _on_single_icon_generated(self, record_key: str, saved_path: Path) -> None:
        self._record_icons[record_key] = saved_path
        self.card_delegate.update_record_icon(record_key, saved_path)
        self.grid_view.viewport().update()
        self.icons_saved.emit()

    def _collect_available_sources(self) -> list[tuple[str, Path]]:
        sources: list[tuple[str, Path]] = []
        game = str(self._settings.value("paths/unturned_game", "")).strip()
        if game:
            gp = Path(game)
            if (gp / "Bundles").is_dir():
                sources.append(("[原版] Unturned 本体", gp / "Bundles"))
            maps_dir = gp / "Maps"
            if maps_dir.is_dir():
                for child in sorted(maps_dir.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_dir() and (child / "Bundles").is_dir():
                        sources.append((f"[地图] {child.name}", child / "Bundles"))
        ws = str(self._settings.value("paths/unturned_workshop", "")).strip()
        if ws and Path(ws).is_dir():
            mods = sorted(
                (p for p in Path(ws).iterdir() if p.is_dir()),
                key=lambda p: _friendly_root_label(p).casefold(),
            )
            for mod in mods:
                sources.append((f"[工坊] {_friendly_root_label(mod)}", mod))
        return sources

    def refresh_quick_sources(self) -> None:
        # Kept for cross-page compatibility when Settings updates Steam paths
        self._rebuild_source_chips()

    def selected_roots(self) -> list[Path]:
        if len(self._selected_roots) > 1:
            return list(self._selected_roots)
        text = self.root_input.text().strip()
        if text:
            return [Path(text)]
        return list(self._selected_roots)

    def set_selected_roots(self, roots: list[Path]) -> None:
        unique: list[Path] = []
        seen: set[Path] = set()
        for p in roots:
            try:
                key = p.resolve()
            except OSError:
                key = p
            if key not in seen:
                seen.add(key)
                unique.append(p)
        self._selected_roots = unique
        self.root_input.blockSignals(True)
        if not unique:
            self.root_input.setReadOnly(False)
            self.root_input.setText("")
        elif len(unique) == 1:
            self.root_input.setReadOnly(False)
            self.root_input.setText(str(unique[0]))
        else:
            labels = "、".join(_friendly_root_label(p) for p in unique[:4])
            if len(unique) > 4:
                labels += f" 等 {len(unique)} 个"
            self.root_input.setReadOnly(True)
            self.root_input.setText(f"已多选 {len(unique)} 个目录：{labels}")
        self.root_input.blockSignals(False)
        self._rebuild_source_chips()

    def _on_root_input_edited(self, text: str) -> None:
        cleaned = text.strip()
        self._selected_roots = [Path(cleaned)] if cleaned else []
        self._rebuild_source_chips()

    def _rebuild_source_chips(self) -> None:
        while self._sources_chip_layout.count():
            item = self._sources_chip_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        if len(self._selected_roots) <= 1:
            self.sources_chip_bar.setHidden(True)
            return
        self.sources_chip_bar.setHidden(False)
        for p in self._selected_roots:
            lbl = _friendly_root_label(p)
            chip = make_button(
                f"{lbl}  ✕",
                lambda _c=False, target=p: self._remove_selected_root(target),
                variant="subtle",
                tooltip=f"点击移除目录：{p}",
            )
            self._sources_chip_layout.addWidget(chip)
        clear_btn = make_button("清空多选", lambda: self.set_selected_roots([]), variant="subtle")
        self._sources_chip_layout.addWidget(clear_btn)

    def _remove_selected_root(self, target: Path) -> None:
        remaining = [p for p in self._selected_roots if p != target]
        self.set_selected_roots(remaining)

    def open_source_picker(self) -> None:
        if self._runner.is_running:
            return
        available = self._collect_available_sources()
        cur = self.selected_roots()
        default_dir = str(cur[0].parent) if cur else str(self._settings.value("paths/unturned_workshop", ""))
        dlg = MultiSourcePickerDialog(
            self,
            available_sources=available,
            selected_paths=cur,
            default_browse_dir=default_dir,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        picked = dlg.selected_paths()
        self.set_selected_roots(picked)
        if picked and _read_bool(self._settings, "prefs/auto_scan", True):
            self.scan()

    def apply_settings(self) -> None:
        self.filter_drawer.sync_from_settings()
        self._reload_icon_index()
        code = str(self._settings.value("prefs/browser_card_size", "medium"))
        self.card_delegate.set_card_size_code(code)
        self.grid_view.doItemsLayout()
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        icons_dir = self._configured_icons_dir()
        self.detail_sheet.configure_preview(
            enable_3d=_read_bool(self._settings, "prefs/preview_3d", True),
            enable_icons=_read_bool(self._settings, "prefs/preview_icons", True),
            icon_lookup=self._icon_lookup,
            icon_by_cat=self._icon_by_cat,
            icon_by_guid=self._icon_by_guid,
            icons_root=Path(icons_dir) if icons_dir else None,
            game_root=Path(game_text) if game_text else None,
            workshop_root=Path(ws_text) if ws_text else None,
        )
        self.refresh_quick_sources()

    def refresh_theme(self) -> None:
        self.grid_view.viewport().update()
        self.filter_drawer.update()
        self.detail_sheet.refresh_theme()

    def _on_card_size_changed(self, code: str) -> None:
        self.card_delegate.set_card_size_code(code)
        self.grid_view.doItemsLayout()
        self.browser_prefs_synced.emit()

    def _on_merge_vanilla_changed(self, checked: bool) -> None:
        self.browser_prefs_synced.emit()
        note = "已开启合并游戏本体原版资产，下次扫描生效" if checked else "已关闭合并游戏本体原版资产，下次扫描生效"
        self.notify_requested.emit(note, "info")

    def _on_drawer_preview_toggled(self, en_3d: bool, en_2d: bool) -> None:
        self._settings.setValue("prefs/preview_3d", en_3d)
        self._settings.setValue("prefs/preview_icons", en_2d)
        self._settings.sync()
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        icons_dir = self._configured_icons_dir()
        self.detail_sheet.configure_preview(
            enable_3d=en_3d,
            enable_icons=en_2d,
            icon_lookup=self._icon_lookup,
            icon_by_cat=self._icon_by_cat,
            icon_by_guid=self._icon_by_guid,
            icons_root=Path(icons_dir) if icons_dir else None,
            game_root=Path(game_text) if game_text else None,
            workshop_root=Path(ws_text) if ws_text else None,
        )
        self.preview_toggles_synced.emit(en_3d, en_2d)

    # --- UI actions ---
    def _toggle_category_pane(self) -> None:
        hidden = not self.cat_card.isHidden()
        self.cat_card.setHidden(hidden)
        self.toggle_cat_btn.setText("显示分类" if hidden else "隐藏分类")

    def _set_view_mode(self, mode: str) -> None:
        self._active_view_mode = "list" if mode == "list" else "grid"
        is_grid = self._active_view_mode == "grid"
        self.view_mode_seg.setCurrentItem(self._active_view_mode)
        if self._catalog is not None and self.model.rowCount() > 0:
            self.view_stack.setCurrentIndex(0 if is_grid else 1)

    def open_filter_drawer(self) -> None:
        self.filter_drawer.slide_open()

    def toggle_filter_drawer(self) -> None:
        if self.filter_drawer._is_open and not self.filter_drawer._closing:
            self.filter_drawer.slide_close()
        else:
            self.filter_drawer.slide_open()

    def focus_search(self) -> None:
        self.search_input.setFocus()
        self.search_input.selectAll()

    def toggle_detail_preview_mode(self) -> None:
        ds = self.detail_sheet
        if ds._is_open and ds.btn_3d.isVisible() and ds.btn_2d.isVisible():
            ds._switch_preview("2d" if ds._preferred_preview_tab == "3d" else "3d")

    def apply_shortcut_hints(self, bindings: dict[str, str]) -> None:
        from .shortcuts import display_sequence

        def _fmt(aid: str) -> str:
            s = display_sequence(bindings.get(aid, ""))
            return f" ({s})" if s else ""

        self.filter_drawer_btn.setToolTip(
            f"打开右侧筛选与浏览选项抽屉（稀有度、来源、卡片尺寸、3D/2D 开关）{_fmt('browser.toggle_filter')}"
        )
        self.gen_icons_btn.setToolTip(
            f"自动在后台流式生成缺失的 2D 图标（按 GUID 保存至同级 Icons 目录）；点击可停止或手动重新生成{_fmt('browser.generate_icons')}"
        )
        self.scan_btn.setToolTip(f"重新扫描建立资产索引{_fmt('global.scan_refresh')}")

    def _cancel_active_task(self) -> None:
        if self._runner.is_running:
            self._runner.cancel()
        if self._stream_running:
            self._stop_icon_stream(wait=False)

    def _set_busy(self, busy: bool) -> None:
        self.pick_sources_btn.setEnabled(not busy)
        self.browse_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("扫描中…" if busy else "扫描索引")
        self.gen_icons_btn.setEnabled(not busy and self._catalog is not None and self.model.rowCount() > 0)
        self.root_input.setEnabled(not busy)
        self.sources_chip_bar.setEnabled(not busy)

    # --- Viewport-prioritized non-blocking 3D->2D icon streaming ---
    def _visible_record_keys(self, buffer_rows: int = 18) -> list[str]:
        total = self.model.rowCount()
        if total <= 0:
            return []
        vp = self.grid_view.viewport().rect()
        top_idx = self.grid_view.indexAt(vp.topLeft())
        bot_idx = self.grid_view.indexAt(vp.bottomRight())
        start = max(0, (top_idx.row() if top_idx.isValid() else 0) - 4)
        end = min(total, (bot_idx.row() if bot_idx.isValid() else min(total, 24)) + buffer_rows + 1)
        if end <= start:
            end = min(total, start + 24)
        return [self.model._records[i].key for i in range(start, end)]

    def _promote_visible_icons(self) -> None:
        """Promote currently visible / filtered cards to the front of the background streaming queue."""
        if not self._stream_running:
            return
        vis_keys = self._visible_record_keys(buffer_rows=20)
        if not vis_keys:
            return
        vis_order = {k: i for i, k in enumerate(vis_keys)}
        with self._stream_lock:
            if not self._stream_pending:
                return
            front: list[tuple[int, tuple[AssetRecord, Path]]] = []
            rest: list[tuple[AssetRecord, Path]] = []
            for item in self._stream_pending:
                pos = vis_order.get(item[0].key)
                if pos is not None:
                    front.append((pos, item))
                else:
                    rest.append(item)
            if front:
                front.sort(key=lambda pair: pair[0])
                self._stream_pending = [item for _, item in front] + rest

    def _stop_icon_stream(self, *, wait: bool = False) -> None:
        self._stream_cancel.set()
        self._stream_timer.stop()
        # Unblock worker if waiting on full ready queue
        while True:
            try:
                self._stream_ready_q.get_nowait()
            except queue.Empty:
                break
        th = self._stream_thread
        if wait and th is not None and th.is_alive():
            th.join(timeout=2.0)
        self._stream_thread = None
        with self._stream_lock:
            self._stream_pending.clear()
            self._stream_pending_keys.clear()
        was_running = self._stream_running
        self._stream_running = False
        self.gen_icons_btn.setText("生成 2D 图标")
        self.gen_icons_btn.setEnabled(not self._runner.is_running and self._catalog is not None and self.model.rowCount() > 0)
        if was_running and self._stream_saved > 0:
            self.icons_saved.emit()

    def _start_icon_stream(
        self,
        candidates: list[AssetRecord],
        *,
        force_overwrite: bool = False,
        silent: bool = True,
    ) -> None:
        if self._catalog is None or not candidates:
            return
        if not get_shared_icon_renderer().is_available():
            return
        icons_dir = self._configured_icons_dir()
        if not icons_dir:
            return
        icons_root = Path(icons_dir)
        try:
            icons_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            return

        # Stop any previous streaming session cleanly (non-blocking)
        self._stop_icon_stream(wait=False)

        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        game_root = Path(game_text) if game_text else None
        ws_root = Path(ws_text) if ws_text else None

        visual_groups = {"items", "vehicles", "objects", "resources"}
        vis_keys = self._visible_record_keys(buffer_rows=24)
        vis_order = {k: i for i, k in enumerate(vis_keys)}
        filtered_keys = {r.key: i for i, r in enumerate(self.model._records)}

        pending: list[tuple[AssetRecord, Path]] = []
        seen_keys: set[str] = set()
        by_guid = self._icon_by_guid
        record_icons = self._record_icons
        for rec in candidates:
            if rec.group_code not in visual_groups or rec.key in seen_keys:
                continue
            seen_keys.add(rec.key)
            norm_guid = normalize_guid(rec.guid)
            if not force_overwrite:
                if rec.key in record_icons:
                    continue
                if norm_guid and norm_guid in by_guid:
                    record_icons[rec.key] = by_guid[norm_guid]
                    continue
            cat = (
                ""
                if norm_guid
                else detect_icon_category(rec.folder, game_root=game_root, workshop_root=ws_root, origin=rec.origin)
            )
            dest = icon_save_path(
                icons_root,
                asset_guid=norm_guid or rec.guid,
                asset_folder_name=rec.folder.name,
                asset_id=rec.asset_id,
                asset_path=rec.folder,
                category=cat,
            )
            if not force_overwrite and not norm_guid and dest.is_file():
                record_icons[rec.key] = dest
                continue
            pending.append((rec, dest))

        if not pending:
            return

        # Prioritize: (1) currently visible viewport cards, (2) currently filtered list, (3) mod before vanilla
        pending.sort(
            key=lambda pair: (
                0 if pair[0].key in vis_order else (1 if pair[0].key in filtered_keys else 2),
                vis_order.get(pair[0].key, filtered_keys.get(pair[0].key, 999999)),
                0 if pair[0].origin == "mod" else 1,
            )
        )

        self._stream_cancel = threading.Event()
        cancel_ev = self._stream_cancel
        ready_q: queue.Queue[tuple[AssetRecord, Path, PreparedIconRender] | None] = queue.Queue(maxsize=24)
        self._stream_ready_q = ready_q
        with self._stream_lock:
            self._stream_pending = list(pending)
            self._stream_pending_keys = {rec.key for rec, _ in pending}
        self._stream_running = True
        self._stream_force_overwrite = force_overwrite
        self._stream_total = len(pending)
        self._stream_done = 0
        self._stream_saved = 0
        self._stream_last_btn_update = 0.0

        catalog_ref = self._catalog

        def _resolver(_slot: str, ref: str) -> Path | None:
            hit = catalog_ref.resolve_item(int(ref), None) if ref.isdigit() else catalog_ref.resolve_item(None, ref)
            return hit.folder if (hit is not None and hit.folder.is_dir()) else None

        def _worker() -> None:
            try:
                while not cancel_ev.is_set():
                    with self._stream_lock:
                        if cancel_ev is not self._stream_cancel or not self._stream_pending:
                            break
                        rec, dest = self._stream_pending.pop(0)
                        self._stream_pending_keys.discard(rec.key)
                    if not force_overwrite and dest.is_file():
                        if cancel_ev is self._stream_cancel:
                            self._stream_done += 1
                        continue
                    anchor = rec.english_dat or rec.source_dat
                    try:
                        data = resolve_asset_preview(
                            anchor,
                            game_root=game_root,
                            attachment_resolver=_resolver,
                            meta=rec.field_map(),
                            for_icon_only=True,
                        )
                        prepared = prepare_icon_render(data) if data is not None else None
                    except Exception:  # noqa: BLE001
                        prepared = None
                    if cancel_ev.is_set():
                        break
                    if prepared is None:
                        if cancel_ev is self._stream_cancel:
                            self._stream_done += 1
                        continue
                    while not cancel_ev.is_set():
                        try:
                            ready_q.put((rec, dest, prepared), timeout=0.05)
                            break
                        except queue.Full:
                            continue
            finally:
                while not cancel_ev.is_set():
                    try:
                        ready_q.put(None, timeout=0.05)
                        break
                    except queue.Full:
                        continue

        self.gen_icons_btn.setEnabled(True)
        self.gen_icons_btn.setText(f"⏹ 停止生成 (0/{self._stream_total})")
        th = threading.Thread(target=_worker, name="AssetIconStreamer", daemon=True)
        self._stream_thread = th
        th.start()
        self._stream_timer.start()
        if not silent:
            self.notify_requested.emit(f"开始流式生成 {self._stream_total} 张 2D 图标（可视区优先）", "info")

    def _drain_icon_stream(self) -> None:
        if not self._stream_running:
            self._stream_timer.stop()
            return

        renderer = get_shared_icon_renderer()
        rendered_any = False
        finished = False
        batch: list[tuple[AssetRecord, Path, PreparedIconRender]] = []

        # Pull at most 2 ready icons per 30ms tick (~4.5ms GL budget) so mouse/scroll/clicks remain 60 FPS smooth
        while len(batch) < 2:
            try:
                item = self._stream_ready_q.get_nowait()
            except queue.Empty:
                break
            if item is None:
                finished = True
                break
            batch.append(item)

        if batch:
            images = renderer.render_prepared_batch([entry[2] for entry in batch])
            for (rec, dest, _prepared), img in zip(batch, images):
                self._stream_done += 1
                if img is not None and not img.isNull():
                    renderer.queue_save(img, dest)
                    self._stream_saved += 1
                    self._record_icons[rec.key] = dest
                    norm_guid = normalize_guid(rec.guid)
                    if norm_guid:
                        self._icon_by_guid[norm_guid] = dest
                    self.card_delegate.update_record_pixmap(rec.key, dest, img)
                    rendered_any = True

        if rendered_any:
            self.grid_view.viewport().update()

        now = time.perf_counter()
        if finished:
            self._stream_timer.stop()
            self._stream_running = False
            self._stream_thread = None
            self.gen_icons_btn.setText("生成 2D 图标")
            self.gen_icons_btn.setEnabled(not self._runner.is_running and self._catalog is not None and self.model.rowCount() > 0)
            self.grid_view.viewport().update()
            if self._stream_saved > 0:
                self.icons_saved.emit()
                self.notify_requested.emit(f"后台流式生成完成：新增 {self._stream_saved} 张 2D 图标", "success")
        elif now - self._stream_last_btn_update >= 0.18:
            self._stream_last_btn_update = now
            self.gen_icons_btn.setText(f"⏹ 停止生成 ({min(self._stream_done, self._stream_total)}/{self._stream_total})")

    def generate_icons_for_visible(self) -> None:
        if self._runner.is_running or self._catalog is None:
            return
        if self._stream_running:
            saved_so_far = self._stream_saved
            self._stop_icon_stream(wait=False)
            self.notify_requested.emit(f"已停止流式生成（本次已保存 {saved_so_far} 张 2D 图标）", "warning")
            return

        records = list(self.model._records)
        if not records:
            QMessageBox.information(self, "暂无可生成资产", "当前筛选列表中没有资产。")
            return
        if not get_shared_icon_renderer().is_available():
            QMessageBox.warning(self, "无法离屏渲染", "当前环境未启用 OpenGL，无法离线渲染 2D 图标。")
            return

        visual_groups = {"items", "vehicles", "objects", "resources"}
        candidates = [r for r in records if r.group_code in visual_groups]
        if not candidates:
            QMessageBox.information(self, "无可渲染资产", "当前列表不包含物品/载具/场景物体等 3D 可渲染资产。")
            return

        icons_root = Path(self._configured_icons_dir())
        missing = [
            r
            for r in candidates
            if not icon_save_path(icons_root, asset_guid=r.guid, asset_folder_name=r.folder.name, asset_id=r.asset_id, asset_path=r.folder).is_file()
        ]
        if missing:
            self._start_icon_stream(missing, force_overwrite=False, silent=False)
            return

        ans = QMessageBox.question(
            self,
            "图标已全部存在",
            f"当前筛选出的 {len(candidates)} 项可渲染资产均已有对应 GUID 图标。\n是否覆盖重新渲染？",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._start_icon_stream(candidates, force_overwrite=True, silent=False)

    def _browse_root(self) -> None:
        if self._runner.is_running:
            return
        cur = self.selected_roots()
        start = str(cur[-1]) if cur else str(self._settings.value("paths/unturned_workshop", ""))
        selected = QFileDialog.getExistingDirectory(self, "选择或添加模组/地图文件夹", start)
        if selected:
            new_roots = list(cur) + [Path(selected)]
            self.set_selected_roots(new_roots)
            if _read_bool(self._settings, "prefs/auto_scan", True):
                self.scan()

    def scan(self) -> None:
        if self._runner.is_running:
            return
        self._stop_icon_stream(wait=False)
        roots = self.selected_roots()
        if not roots:
            QMessageBox.information(self, "选择目录", "请先选择至少一个模组或地图文件夹（点击“选择模组/地图…”支持多选）。")
            return
        missing_dirs = [r for r in roots if not r.is_dir()]
        if missing_dirs:
            QMessageBox.warning(self, "扫描失败", f"以下目录不存在：\n" + "\n".join(str(p) for p in missing_dirs[:5]))
            return

        merge_vanilla = _read_bool(self._settings, "prefs/browser_merge_vanilla", True)
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        vanilla_root = Path(game_text) if (merge_vanilla and game_text and Path(game_text).is_dir()) else None

        banner_name = _friendly_root_label(roots[0]) if len(roots) == 1 else f"{len(roots)} 个模组/地图目录"
        self._set_busy(True)
        self.loading_banner.start(f"正在建立资产与配方索引：{banner_name} …")

        def _work(progress_cb, cancel_check):
            return scan_asset_catalog(
                roots,
                vanilla_root=vanilla_root,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )

        def _done(catalog: AssetCatalog) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self._catalog = catalog
            self._settings.setValue("asset_browser/root", str(roots[0]))
            self._settings.setValue("asset_browser/roots", json.dumps([str(r) for r in roots], ensure_ascii=False))
            self._reload_icon_index()
            ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
            icons_dir = self._configured_icons_dir()
            self.detail_sheet.configure_preview(
                enable_3d=_read_bool(self._settings, "prefs/preview_3d", True),
                enable_icons=_read_bool(self._settings, "prefs/preview_icons", True),
                icon_lookup=self._icon_lookup,
                icon_by_cat=self._icon_by_cat,
                icon_by_guid=self._icon_by_guid,
                icons_root=Path(icons_dir) if icons_dir else None,
                game_root=Path(game_text) if game_text else None,
                workshop_root=Path(ws_text) if ws_text else None,
            )
            self._rebuild_category_tree()
            self._apply_filters()
            mod_cnt = sum(1 for r in catalog.records if r.origin == "mod")
            van_cnt = len(catalog.records) - mod_cnt
            src_note = f"{len(roots)} 个目录共 {mod_cnt} 项" if len(roots) > 1 else f"模组 {mod_cnt} 项"
            note = f"资产索引完成：{src_note}" + (f"，原版参考 {van_cnt} 项" if van_cnt else "")
            self.notify_requested.emit(note, "success")
            # Auto-start viewport-prioritized non-blocking 3D->2D icon streaming after scan!
            if _read_bool(self._settings, "prefs/preview_icons", True):
                self._start_icon_stream(list(catalog.records), force_overwrite=False, silent=True)

        def _fail(message: str) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            show_error_dialog(
                self,
                "资产扫描失败",
                message,
                context={"扫描目录": "；".join(str(r) for r in roots), "合并原版": merge_vanilla},
                tb_text=consume_last_background_traceback(),
                area="AssetBrowserScan",
            )

        def _cancelled() -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self.notify_requested.emit("已取消资产扫描", "warning")

        self._runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=_done,
            on_failed=_fail,
            on_cancelled=_cancelled,
        )

    def wait_for_scan(self, timeout_ms: int = 10000) -> bool:
        return self._runner.wait_until_idle(timeout_ms)

    # --- Category tree & filtering ---
    def _rebuild_category_tree(self) -> None:
        self.category_tree.blockSignals(True)
        self.category_tree.clear()
        if self._catalog is None:
            self.category_tree.blockSignals(False)
            return

        group_counts: Counter[str] = Counter()
        sub_counts: Counter[tuple[str, str]] = Counter()
        for rec in self._catalog.records:
            group_counts[rec.group_code] += 1
            sub_counts[(rec.group_code, rec.sub_code)] += 1

        all_item = QTreeWidgetItem([f"全部资产 ({len(self._catalog.records)})"])
        all_item.setData(0, Qt.ItemDataRole.UserRole, ("all", "all"))
        self.category_tree.addTopLevelItem(all_item)

        for gcode, glabel, subs in CATEGORY_TREE_SCHEMA:
            gcnt = group_counts.get(gcode, 0)
            if gcnt == 0:
                continue
            gitem = QTreeWidgetItem([f"{glabel} ({gcnt})"])
            gitem.setData(0, Qt.ItemDataRole.UserRole, ("group", gcode))
            all_item.addChild(gitem)
            for scode, slabel in subs:
                scnt = sub_counts.get((gcode, scode), 0)
                if scnt == 0:
                    continue
                sitem = QTreeWidgetItem([f"{slabel} ({scnt})"])
                sitem.setData(0, Qt.ItemDataRole.UserRole, ("sub", f"{gcode}:{scode}"))
                gitem.addChild(sitem)
            # Keep items expanded and NPC/other folded by default
            if gcode == "items":
                gitem.setExpanded(True)

        all_item.setExpanded(True)
        self.category_tree.setCurrentItem(all_item)
        self._selected_category = ("all", "all")
        self.category_tree.blockSignals(False)

    def _on_category_changed(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        if current is None:
            return
        data = current.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self._selected_category = data
            self._apply_filters()

    def _apply_filters(self) -> None:
        active_cnt = self.filter_drawer.active_filter_count()
        self.filter_drawer_btn.setText(f"筛选与选项 ({active_cnt})" if active_cnt else "筛选与选项")

        if self._catalog is None:
            self.model.set_records([])
            self.count_pill.setText("未加载资产")
            self.view_stack.setCurrentIndex(2)
            return

        cat_kind, cat_val = self._selected_category
        origin_mode = str(self.filter_drawer.origin_combo.currentData() or "all")
        rarity_mode = str(self.filter_drawer.rarity_combo.currentData() or "all")
        only_bp = self.filter_drawer.only_bp_check.isChecked()
        only_icon = self.filter_drawer.only_icon_check.isChecked()
        only_zh = self.filter_drawer.only_zh_check.isChecked()
        keyword = self.search_input.text().strip().casefold()

        filtered: list[AssetRecord] = []
        for rec in self._catalog.records:
            if cat_kind == "group" and rec.group_code != cat_val:
                continue
            if cat_kind == "sub" and f"{rec.group_code}:{rec.sub_code}" != cat_val:
                continue
            if origin_mode != "all" and rec.origin != origin_mode:
                continue
            if rarity_mode != "all" and rec.rarity != rarity_mode:
                continue
            if only_bp and not (rec.blueprints or self._catalog.craft_producers.get(rec.key)):
                continue
            if only_icon and (rec.key not in self._record_icons and (rec.asset_id is None or rec.asset_id not in self._icon_lookup)):
                continue
            if only_zh and not rec.chinese_name:
                continue
            if keyword:
                id_str = str(rec.asset_id) if rec.asset_id is not None else ""
                if (
                    keyword not in rec.chinese_name.casefold()
                    and keyword not in rec.english_name.casefold()
                    and keyword not in id_str
                    and keyword not in rec.guid
                    and keyword not in rec.type_label.casefold()
                    and keyword not in rec.folder.name.casefold()
                ):
                    continue
            filtered.append(rec)

        self.model.set_records(filtered)
        self.gen_icons_btn.setEnabled(bool(filtered) and not self._runner.is_running)
        self.count_pill.setText(f"显示 {len(filtered)} / {len(self._catalog.records)} 项")
        if filtered:
            self.view_stack.setCurrentIndex(0 if self._active_view_mode == "grid" else 1)
            self._promote_visible_icons()
        else:
            self.empty_hint.setText("当前筛选条件下没有匹配的资产，可清空搜索词或调整右侧“筛选与选项”。")
            self.view_stack.setCurrentIndex(2)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        if self._catalog is None or not index.isValid():
            return
        rec = self.model.record_at(index.row())
        if rec is not None:
            self.detail_sheet.open_asset(self._catalog, rec, push_history=True)

    def hideEvent(self, event) -> None:
        # Pause main-thread OpenGL FBO readback while user is working on another tab
        if self._stream_timer.isActive():
            self._stream_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._stream_running and not self._stream_timer.isActive():
            self._stream_timer.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.filter_drawer.sync_geometry_to_parent()
        self.detail_sheet.sync_geometry_to_parent()

    def closeEvent(self, event) -> None:
        self._stop_icon_stream(wait=True)
        get_shared_icon_renderer().flush_saves(timeout=2.0)
        self._runner.stop_and_wait(2000)
        self.detail_sheet.stop_workers()
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._stop_icon_stream(wait=True)
        get_shared_icon_renderer().flush_saves(timeout=2.0)
        self._runner.stop_and_wait(2000)
        self.detail_sheet.stop_workers()
        self._settings.setValue("asset_browser/splitter", self.main_splitter.saveState())
        self._settings.sync()
