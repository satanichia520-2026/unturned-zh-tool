"""Visual Unturned Asset Browser with card gallery, collapsible categories, slide-in filter drawer, and slide-up detail sheet."""

from __future__ import annotations

from collections import Counter, OrderedDict
from pathlib import Path
import queue
import sys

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
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .asset_detail_sheet import AssetDetailSheet
from .async_worker import BackgroundTaskRunner, LoadingBanner
from .core.assets import (
    CATEGORY_TREE_SCHEMA,
    RARITY_LABELS,
    RARITY_ORDER,
    AssetCatalog,
    AssetRecord,
    scan_asset_catalog,
)
from .core.icons import (
    detect_icon_category,
    find_icon_for_asset,
    icon_save_path,
    index_icons_categorized,
)
from .core.steam import default_icons_save_dir
from .core.unity_assets import resolve_asset_preview
from .icon_renderer import get_shared_icon_renderer
from .ui_style import get_active_palette, get_active_theme, make_button, make_card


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
                return "原版" if rec.origin == "vanilla" else "模组"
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

        pix = QPixmap(str(path)) if path.is_file() else QPixmap()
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
        return pix if not pix.isNull() else None

    def sizeHint(self, _option: QStyleOptionViewItem, _index: QModelIndex) -> QSize:
        return QSize(self._card_size[0] + 10, self._card_size[1] + 10)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        rec: AssetRecord | None = index.data(Qt.ItemDataRole.UserRole)
        if rec is None:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        is_dark = get_active_theme().mode == "dark"
        pal = get_active_palette()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)

        rect = option.rect.adjusted(5, 5, -5, -5)
        card_bg = QColor("#1e293b" if is_dark else "#ffffff")
        thumb_bg = QColor("#131c31" if is_dark else "#f1f5f9")
        border_col = QColor(pal.accent) if (selected or hovered) else QColor("#334155" if is_dark else "#d9e2ec")
        text_main = QColor("#f1f5f9" if is_dark else "#0f172a")
        text_muted = QColor("#94a3b8" if is_dark else "#64748b")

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
            ph_font = QFont(option.font)
            ph_font.setBold(True)
            ph_font.setPointSize(max(8, ph_font.pointSize() - 1))
            painter.setFont(ph_font)
            painter.setPen(QColor(rec.rarity_color))
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, rec.type_label[:6])

        # Blueprint indicator dot at top-right of thumbnail
        if rec.blueprints:
            bp_rect = QRect(thumb_rect.right() - 34, thumb_rect.top() + 4, 30, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.accent))
            painter.drawRoundedRect(bp_rect, 4, 4)
            bp_font = QFont(option.font)
            bp_font.setPointSize(7)
            bp_font.setBold(True)
            painter.setFont(bp_font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(bp_rect, Qt.AlignmentFlag.AlignCenter, "配方")

        # Title (Display Name)
        name_font = QFont(option.font)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(text_main)
        fm_name = QFontMetrics(name_font)
        name_rect = QRect(rect.left() + 9, thumb_rect.bottom() + 7, rect.width() - 18, fm_name.height() + 2)
        elided_name = fm_name.elidedText(rec.display_name, Qt.TextElideMode.ElideRight, name_rect.width())
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_name)

        # Secondary English subtitle (if translated) or type
        sub_font = QFont(option.font)
        sub_font.setPointSize(max(8, sub_font.pointSize() - 1))
        painter.setFont(sub_font)
        painter.setPen(text_muted)
        fm_sub = QFontMetrics(sub_font)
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
        head.addWidget(title, 1)
        head.addWidget(make_button("✕", self.slide_close, variant="subtle"))
        outer.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Origin filter
        layout.addWidget(QLabel("资产来源："))
        self.origin_combo = QComboBox()
        self.origin_combo.addItem("全部来源（模组 + 原版）", "all")
        self.origin_combo.addItem("仅当前模组 / 地图", "mod")
        self.origin_combo.addItem("仅游戏本体原版", "vanilla")
        self.origin_combo.currentIndexChanged.connect(lambda *_a: self.filters_changed.emit())
        layout.addWidget(self.origin_combo)

        # Rarity filter
        layout.addWidget(QLabel("稀有度筛选："))
        self.rarity_combo = QComboBox()
        self.rarity_combo.addItem("全部稀有度", "all")
        for r in RARITY_ORDER:
            self.rarity_combo.addItem(RARITY_LABELS[r], r)
        self.rarity_combo.currentIndexChanged.connect(lambda *_a: self.filters_changed.emit())
        layout.addWidget(self.rarity_combo)

        # Feature checkboxes
        layout.addWidget(QLabel("特征筛选："))
        self.only_bp_check = QCheckBox("仅显示含合成/修理/拆解配方")
        self.only_icon_check = QCheckBox("仅显示有 2D 图标的资产")
        self.only_zh_check = QCheckBox("仅显示已汉化中文名称")
        for cb in (self.only_bp_check, self.only_icon_check, self.only_zh_check):
            cb.toggled.connect(lambda *_a: self.filters_changed.emit())
            layout.addWidget(cb)

        # Divider
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(sep)

        # Card size
        layout.addWidget(QLabel("图鉴卡片尺寸："))
        self.size_combo = QComboBox()
        self.size_combo.addItem("紧凑 (小卡)", "small")
        self.size_combo.addItem("标准 (中卡)", "medium")
        self.size_combo.addItem("宽敞 (大卡)", "large")
        saved_size = str(self._settings.value("prefs/browser_card_size", "medium"))
        sidx = self.size_combo.findData(saved_size)
        self.size_combo.setCurrentIndex(sidx if sidx >= 0 else 1)
        self.size_combo.currentIndexChanged.connect(self._on_size_changed)
        layout.addWidget(self.size_combo)

        # Quick switches synced with Settings
        layout.addWidget(QLabel("快捷开关（与「设置」页同步）："))
        self.merge_vanilla_check = QCheckBox("合并游戏本体原版资产（用于解析原版材料）")
        self.merge_vanilla_check.setChecked(_read_bool(self._settings, "prefs/browser_merge_vanilla", True))
        self.merge_vanilla_check.toggled.connect(self._on_merge_toggled)

        self.preview_3d_check = QCheckBox("详情页启用 3D 模型预览")
        self.preview_3d_check.setChecked(_read_bool(self._settings, "prefs/preview_3d", True))
        self.preview_3d_check.toggled.connect(self._on_preview_toggled)

        self.preview_2d_check = QCheckBox("详情页启用 2D 图片预览")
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
        alpha = 120 if get_active_theme().mode == "dark" else 75
        painter.fillRect(self.rect(), QColor(10, 15, 28, alpha))

    def mousePressEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.slide_close()
            event.accept()
            return
        super().mousePressEvent(event)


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
        self._icon_gen_runner = BackgroundTaskRunner(self)
        self._icon_gen_queue: queue.Queue[tuple[AssetRecord, Path, str, object]] = queue.Queue()
        self._icon_gen_timer = QTimer(self)
        self._icon_gen_timer.setInterval(15)
        self._icon_gen_timer.timeout.connect(self._drain_icon_gen_queue)
        self._icon_gen_saved_count = 0
        self._catalog: AssetCatalog | None = None
        self._icon_lookup: dict[int, Path] = {}
        self._icon_by_cat: dict[tuple[str, int], Path] = {}
        self._record_icons: dict[str, Path] = {}
        self._selected_category: tuple[str, str] = ("all", "all")

        # --- Minimalist Top Bar ---
        top_card = make_card()
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(12, 9, 12, 9)
        top_layout.setSpacing(7)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.root_input = QLineEdit()
        self.root_input.setPlaceholderText("选择 Unturned 模组 / 地图目录（支持含 Bundles 的任意目录）…")
        if saved_root := str(self._settings.value("asset_browser/root", "")):
            self.root_input.setText(saved_root)

        self.quick_combo = QComboBox()
        self.quick_combo.setMinimumWidth(145)
        self.quick_combo.setMaximumWidth(210)
        self.quick_combo.setToolTip("快速选择已安装的 Unturned 地图或创意工坊模组")
        self.quick_combo.activated.connect(self._on_quick_selected)

        self.browse_btn = make_button("浏览…", self._browse_root)
        self.scan_btn = make_button("扫描索引", self.scan, variant="primary")
        row1.addWidget(QLabel("资产目录"))
        row1.addWidget(self.root_input, 1)
        row1.addWidget(self.quick_combo)
        row1.addWidget(self.browse_btn)
        row1.addWidget(self.scan_btn)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.toggle_cat_btn = make_button("隐藏分类", self._toggle_category_pane, variant="subtle")
        self.search_input = QLineEdit()
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("🔍 快速搜索：中文名 / 英文名 / 物品 ID / GUID …")
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_filters)
        self.search_input.textChanged.connect(lambda _t: self._search_timer.start())

        self.view_grid_btn = make_button("网格图鉴", lambda: self._set_view_mode("grid"), variant="primary")
        self.view_list_btn = make_button("列表", lambda: self._set_view_mode("list"), variant="subtle")
        self.gen_icons_btn = make_button(
            "生成 2D 图标",
            self.generate_icons_for_visible,
            variant="subtle",
            tooltip="离线渲染当前列表资产的透明底 2D 图标，按创意工坊 ID / 原版分类保存到设置中的 Icons 目录",
        )
        self.gen_icons_btn.setEnabled(False)
        self.filter_drawer_btn = make_button(
            "⚙ 筛选与选项",
            self.open_filter_drawer,
            tooltip="打开右侧筛选与浏览选项抽屉（稀有度、来源、卡片尺寸、3D/2D 开关）",
        )
        self.count_pill = QLabel("未加载资产")
        self.count_pill.setObjectName("statusPill")

        row2.addWidget(self.toggle_cat_btn)
        row2.addWidget(self.search_input, 1)
        row2.addWidget(self.view_grid_btn)
        row2.addWidget(self.view_list_btn)
        row2.addWidget(self.gen_icons_btn)
        row2.addWidget(self.filter_drawer_btn)
        row2.addWidget(self.count_pill)

        top_layout.addLayout(row1)
        top_layout.addLayout(row2)

        # Async loading banner
        self.loading_banner = LoadingBanner(self)
        self.loading_banner.cancel_requested.connect(self._cancel_active_task)

        # --- Main Spacious Canvas ---
        self.category_tree = QTreeWidget()
        self.category_tree.setHeaderLabels(("分类浏览",))
        self.category_tree.setAlternatingRowColors(True)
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

        self.table_view = QTableView()
        self.table_view.setModel(self.model)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.setAlternatingRowColors(True)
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
        self.detail_sheet.notify_requested.connect(self.notify_requested.emit)

        self.refresh_quick_sources()
        self.apply_settings()

    # --- Settings & Steam integration ---
    def _configured_icons_dir(self) -> str:
        configured = str(self._settings.value("paths/icons_dir", "") or self._settings.value("manual/icons", "")).strip()
        if configured:
            return configured
        base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        return str(default_icons_save_dir(app_dir=base_dir))

    def _reload_icon_index(self) -> None:
        icons_dir = self._configured_icons_dir()
        icons_root = Path(icons_dir) if icons_dir else None
        if icons_root is not None and icons_root.is_dir():
            self._icon_by_cat, self._icon_lookup = index_icons_categorized(icons_root)
        else:
            self._icon_by_cat, self._icon_lookup = {}, {}
        self._rebuild_record_icon_map()

    def _rebuild_record_icon_map(self) -> None:
        self._record_icons = {}
        icons_dir = self._configured_icons_dir()
        icons_root = Path(icons_dir) if icons_dir else None
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        game_root = Path(game_text) if game_text else None
        ws_root = Path(ws_text) if ws_text else None
        if self._catalog is not None and icons_root is not None:
            for rec in self._catalog.records:
                cat = detect_icon_category(
                    rec.folder,
                    game_root=game_root,
                    workshop_root=ws_root,
                    origin=rec.origin,
                )
                hit = find_icon_for_asset(
                    icons_root,
                    category=cat,
                    asset_folder_name=rec.folder.name,
                    asset_id=rec.asset_id,
                    by_cat=self._icon_by_cat,
                    flat=self._icon_lookup,
                )
                if hit is not None:
                    self._record_icons[rec.key] = hit
        self.card_delegate.set_icon_lookup(self._icon_lookup, self._record_icons)

    def _on_single_icon_generated(self, record_key: str, saved_path: Path) -> None:
        self._record_icons[record_key] = saved_path
        self.card_delegate.update_record_icon(record_key, saved_path)
        self.grid_view.viewport().update()
        self.icons_saved.emit()

    def refresh_quick_sources(self) -> None:
        self.quick_combo.blockSignals(True)
        self.quick_combo.clear()
        self.quick_combo.addItem("快捷选地图/模组…", "")
        game = str(self._settings.value("paths/unturned_game", "")).strip()
        if game:
            gp = Path(game)
            if (gp / "Bundles").is_dir():
                self.quick_combo.addItem("[原版] Unturned 本体", str(gp / "Bundles"))
            maps_dir = gp / "Maps"
            if maps_dir.is_dir():
                for child in sorted(maps_dir.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_dir() and (child / "Bundles").is_dir():
                        self.quick_combo.addItem(f"[地图] {child.name}", str(child / "Bundles"))
        ws = str(self._settings.value("paths/unturned_workshop", "")).strip()
        if ws and Path(ws).is_dir():
            mods = sorted(
                (p for p in Path(ws).iterdir() if p.is_dir()),
                key=lambda p: p.name.lower(),
            )
            for mod in mods[:40]:
                self.quick_combo.addItem(f"[工坊] {mod.name}", str(mod))
        self.quick_combo.blockSignals(False)

    def _on_quick_selected(self, index: int) -> None:
        path = str(self.quick_combo.itemData(index) or "").strip()
        if not path:
            return
        self.root_input.setText(path)
        if _read_bool(self._settings, "prefs/auto_scan", True):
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
        self.view_grid_btn.setProperty("variant", "primary" if is_grid else "subtle")
        self.view_list_btn.setProperty("variant", "primary" if not is_grid else "subtle")
        for btn in (self.view_grid_btn, self.view_list_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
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
            f"离线渲染当前列表资产的透明底 2D 图标，按创意工坊 ID / 原版分类保存到设置中的 Icons 目录{_fmt('browser.generate_icons')}"
        )
        self.scan_btn.setToolTip(f"重新扫描建立资产索引{_fmt('global.scan_refresh')}")

    def _cancel_active_task(self) -> None:
        if self._runner.is_running:
            self._runner.cancel()
        if self._icon_gen_runner.is_running:
            self._icon_gen_runner.cancel()

    def _set_busy(self, busy: bool) -> None:
        self.browse_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.scan_btn.setText("扫描中…" if busy else "扫描索引")
        self.gen_icons_btn.setEnabled(not busy and self._catalog is not None and self.model.rowCount() > 0)
        self.root_input.setEnabled(not busy)
        self.quick_combo.setEnabled(not busy)

    def _drain_icon_gen_queue(self) -> None:
        renderer = get_shared_icon_renderer()
        processed = 0
        while processed < 3:
            try:
                rec, dest, category, data = self._icon_gen_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            saved = renderer.render_and_save(data, dest)
            if saved is not None and saved.is_file():
                self._icon_gen_saved_count += 1
                self._record_icons[rec.key] = saved
                if rec.asset_id is not None and rec.asset_id > 0:
                    self._icon_by_cat[(category, rec.asset_id)] = saved
                self.card_delegate.update_record_icon(rec.key, saved)
        if processed > 0:
            self.grid_view.viewport().update()

    def generate_icons_for_visible(self) -> None:
        if self._runner.is_running or self._icon_gen_runner.is_running or self._catalog is None:
            return
        records = list(self.model._records)
        if not records:
            QMessageBox.information(self, "暂无可生成资产", "当前筛选列表中没有资产。")
            return
        icons_dir = self._configured_icons_dir()
        if not icons_dir:
            QMessageBox.warning(self, "未配置保存目录", "请先在「设置」页配置图标保存目录 (Icons)。")
            return
        if not get_shared_icon_renderer().is_available():
            QMessageBox.warning(self, "无法离屏渲染", "当前环境未启用 OpenGL，无法离线渲染 2D 图标。")
            return

        icons_root = Path(icons_dir)
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
        game_root = Path(game_text) if game_text else None
        ws_root = Path(ws_text) if ws_text else None

        # Only process visual asset groups (items, vehicles, objects, resources)
        visual_groups = {"items", "vehicles", "objects", "resources"}
        candidates = [r for r in records if r.group_code in visual_groups]
        if not candidates:
            QMessageBox.information(self, "无可渲染资产", "当前列表不包含物品/载具/场景物体等 3D 可渲染资产。")
            return

        pending: list[tuple[AssetRecord, Path, str]] = []
        for rec in candidates:
            cat = detect_icon_category(rec.folder, game_root=game_root, workshop_root=ws_root, origin=rec.origin)
            dest = icon_save_path(icons_root, category=cat, asset_folder_name=rec.folder.name, asset_id=rec.asset_id)
            if not dest.is_file():
                pending.append((rec, dest, cat))

        if not pending:
            ans = QMessageBox.question(
                self,
                "图标已全部存在",
                f"当前筛选出的 {len(candidates)} 项可渲染资产均已有对应 2D 图标。\n是否覆盖重新渲染？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            pending = [
                (
                    rec,
                    icon_save_path(
                        icons_root,
                        category=detect_icon_category(rec.folder, game_root=game_root, workshop_root=ws_root, origin=rec.origin),
                        asset_folder_name=rec.folder.name,
                        asset_id=rec.asset_id,
                    ),
                    detect_icon_category(rec.folder, game_root=game_root, workshop_root=ws_root, origin=rec.origin),
                )
                for rec in candidates
            ]

        cat_preview = sorted({c for _, _, c in pending})
        cat_desc = "、".join(cat_preview[:3]) + (" 等" if len(cat_preview) > 3 else "")
        catalog_ref = self._catalog

        def _resolver(_slot: str, ref: str) -> Path | None:
            hit = catalog_ref.resolve_item(int(ref), None) if ref.isdigit() else catalog_ref.resolve_item(None, ref)
            return hit.folder if (hit is not None and hit.folder.is_dir()) else None

        while not self._icon_gen_queue.empty():
            try:
                self._icon_gen_queue.get_nowait()
            except queue.Empty:
                break

        self._icon_gen_saved_count = 0
        self._set_busy(True)
        self.gen_icons_btn.setText("生成中…")
        self.loading_banner.start(f"正在离线渲染 2D 图标（共 {len(pending)} 项 → {cat_desc}）…")
        self._icon_gen_timer.start()

        def _work(progress_cb, cancel_check):
            total = len(pending)
            extracted = 0
            for idx, (rec, dest, cat) in enumerate(pending, start=1):
                if cancel_check():
                    from .core import OperationCancelled

                    raise OperationCancelled()
                anchor = rec.english_dat or rec.source_dat
                data = resolve_asset_preview(anchor, game_root=game_root, attachment_resolver=_resolver)
                if data is not None:
                    self._icon_gen_queue.put((rec, dest, cat, data))
                    extracted += 1
                if idx == 1 or idx % 5 == 0 or idx == total:
                    progress_cb(idx, total, f"正在解析并渲染 2D 图标：{idx} / {total}（{rec.display_name}）")
            return extracted

        def _finish_common(cancelled: bool = False) -> None:
            # Flush any remaining items in queue on GUI thread
            while not self._icon_gen_queue.empty():
                self._drain_icon_gen_queue()
            self._icon_gen_timer.stop()
            self.loading_banner.finish()
            self.gen_icons_btn.setText("生成 2D 图标")
            self._set_busy(False)
            self.grid_view.viewport().update()
            self.icons_saved.emit()
            if cancelled:
                self.notify_requested.emit(
                    f"已取消生成，已保存 {self._icon_gen_saved_count} 张 2D 图标至 {icons_root}",
                    "warning",
                )
            else:
                self.notify_requested.emit(
                    f"2D 图标生成完成：共保存 {self._icon_gen_saved_count} 张（分类：{cat_desc}）",
                    "success",
                )

        def _fail(msg: str) -> None:
            self._icon_gen_timer.stop()
            self.loading_banner.finish()
            self.gen_icons_btn.setText("生成 2D 图标")
            self._set_busy(False)
            QMessageBox.warning(self, "生成 2D 图标失败", msg)

        self._icon_gen_runner.start(
            _work,
            on_progress=self.loading_banner.update_progress,
            on_finished=lambda _n: _finish_common(False),
            on_failed=_fail,
            on_cancelled=lambda: _finish_common(True),
        )

    def _browse_root(self) -> None:
        if self._runner.is_running:
            return
        start = self.root_input.text().strip() or str(self._settings.value("paths/unturned_workshop", ""))
        selected = QFileDialog.getExistingDirectory(self, "选择要浏览的模组或地图文件夹", start)
        if selected:
            self.root_input.setText(selected)
            if _read_bool(self._settings, "prefs/auto_scan", True):
                self.scan()

    def scan(self) -> None:
        if self._runner.is_running:
            return
        text = self.root_input.text().strip()
        if not text:
            QMessageBox.information(self, "选择目录", "请先选择模组或地图文件夹。")
            return
        root = Path(text)
        if not root.is_dir():
            QMessageBox.warning(self, "扫描失败", f"目录不存在：{root}")
            return

        merge_vanilla = _read_bool(self._settings, "prefs/browser_merge_vanilla", True)
        game_text = str(self._settings.value("paths/unturned_game", "")).strip()
        vanilla_root = Path(game_text) if (merge_vanilla and game_text and Path(game_text).is_dir()) else None

        self._set_busy(True)
        self.loading_banner.start(f"正在建立资产与配方索引：{root.name or root} …")

        def _work(progress_cb, cancel_check):
            return scan_asset_catalog(
                root,
                vanilla_root=vanilla_root,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )

        def _done(catalog: AssetCatalog) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            self._catalog = catalog
            self._settings.setValue("asset_browser/root", str(root))
            self._reload_icon_index()
            ws_text = str(self._settings.value("paths/unturned_workshop", "")).strip()
            icons_dir = self._configured_icons_dir()
            self.detail_sheet.configure_preview(
                enable_3d=_read_bool(self._settings, "prefs/preview_3d", True),
                enable_icons=_read_bool(self._settings, "prefs/preview_icons", True),
                icon_lookup=self._icon_lookup,
                icon_by_cat=self._icon_by_cat,
                icons_root=Path(icons_dir) if icons_dir else None,
                game_root=Path(game_text) if game_text else None,
                workshop_root=Path(ws_text) if ws_text else None,
            )
            self._rebuild_category_tree()
            self._apply_filters()
            mod_cnt = sum(1 for r in catalog.records if r.origin == "mod")
            van_cnt = len(catalog.records) - mod_cnt
            note = f"资产索引完成：模组 {mod_cnt} 项" + (f"，原版参考 {van_cnt} 项" if van_cnt else "")
            self.notify_requested.emit(note, "success")

        def _fail(message: str) -> None:
            self.loading_banner.finish()
            self._set_busy(False)
            QMessageBox.warning(self, "资产扫描失败", message)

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
        self.filter_drawer_btn.setText(f"⚙ 筛选与选项 ({active_cnt})" if active_cnt else "⚙ 筛选与选项")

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
            if only_bp and not rec.blueprints:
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
        self.gen_icons_btn.setEnabled(bool(filtered) and not self._runner.is_running and not self._icon_gen_runner.is_running)
        self.count_pill.setText(f"显示 {len(filtered)} / {len(self._catalog.records)} 项")
        if filtered:
            self.view_stack.setCurrentIndex(0 if self._active_view_mode == "grid" else 1)
        else:
            self.empty_hint.setText("当前筛选条件下没有匹配的资产，可清空搜索词或调整右侧“筛选与选项”。")
            self.view_stack.setCurrentIndex(2)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        if self._catalog is None or not index.isValid():
            return
        rec = self.model.record_at(index.row())
        if rec is not None:
            self.detail_sheet.open_asset(self._catalog, rec, push_history=True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.filter_drawer.sync_geometry_to_parent()
        self.detail_sheet.sync_geometry_to_parent()

    def closeEvent(self, event) -> None:
        self._icon_gen_timer.stop()
        self._icon_gen_runner.stop_and_wait(2000)
        self._runner.stop_and_wait(2000)
        self.detail_sheet.stop_workers()
        super().closeEvent(event)

    def persist_before_close(self) -> None:
        self._icon_gen_timer.stop()
        self._icon_gen_runner.stop_and_wait(2000)
        self._runner.stop_and_wait(2000)
        self.detail_sheet.stop_workers()
        self._settings.setValue("asset_browser/splitter", self.main_splitter.saveState())
        self._settings.sync()
