"""Interactive Unturned GPS (Map.png) & Chart (Chart.png) radar preview popup window."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, FluentIcon, RadioButton, ToolButton

from .core.map_locations import (
    CartographyVolume,
    LocationCategory,
    MapLocationDocument,
    MapLocationNode,
    border_for_map_size,
)
from .ui_style import FlowLayout, get_active_palette, make_button, make_card, monospace_font


def _load_scaled_pixmap(path: Path, max_dim: int = 2048) -> QPixmap:
    if not path.is_file():
        return QPixmap()
    img = QImage(str(path))
    if img.isNull():
        return QPixmap()
    if max(img.width(), img.height()) > max_dim:
        img = img.scaled(
            max_dim,
            max_dim,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return QPixmap.fromImage(img)


class _MapRadarCanvas(QWidget):
    node_clicked = Signal(str)
    cursor_world_moved = Signal(str)
    zoom_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(420, 420)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("地图雷达画布")
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self._pixmap = QPixmap()
        self._map_size = 4096
        self._border = border_for_map_size(4096)
        self._cartography_volume: CartographyVolume | None = None
        self._nodes: tuple[MapLocationNode, ...] = ()
        self._edits: dict[str, str] = {}
        self._selected_node_id: str | None = None
        self._hover_node_id: str | None = None

        self._show_labels = True
        self._show_original_en = False
        self._show_other_nodes = False
        self._show_grid = True

        self._zoom = 1.0
        self._offset = QPointF(0.0, 0.0)  # screen-space top-left of map image
        self._drag_start: QPointF | None = None
        self._drag_origin_offset = QPointF(0.0, 0.0)
        self._dragged = False
        self._hit_rects: list[tuple[QRectF, str]] = []
        self._needs_initial_fit = True

    def set_map_image(
        self,
        pixmap: QPixmap,
        *,
        map_size: int,
        border: int | None = None,
        cartography_volume: CartographyVolume | None = None,
    ) -> None:
        self._pixmap = pixmap
        self._map_size = max(512, map_size)
        self._border = border if border is not None else border_for_map_size(self._map_size)
        self._cartography_volume = cartography_volume
        if self._needs_initial_fit:
            self.fit_to_view()
        else:
            self.update()

    def set_nodes_and_edits(
        self,
        nodes: tuple[MapLocationNode, ...],
        edits: dict[str, str],
        selected_node_id: str | None = None,
    ) -> None:
        self._nodes = nodes
        self._edits = dict(edits)
        if selected_node_id is not None:
            self._selected_node_id = selected_node_id
        self.update()

    def set_selected_node(self, node_id: str | None, *, center: bool = False) -> None:
        self._selected_node_id = node_id
        if center and node_id:
            target = next((n for n in self._nodes if n.node_id == node_id), None)
            if target is not None and not self._pixmap.isNull():
                u, v = self._world_to_uv(target.position[0], target.position[2], target.position[1])
                if -0.25 <= u <= 1.25 and -0.25 <= v <= 1.25:
                    w = self._pixmap.width() * self._zoom
                    h = self._pixmap.height() * self._zoom
                    self._offset = QPointF(self.width() * 0.5 - u * w, self.height() * 0.5 - v * h)
        self.update()

    def set_options(
        self,
        *,
        show_labels: bool,
        show_original_en: bool,
        show_other_nodes: bool,
        show_grid: bool,
    ) -> None:
        self._show_labels = show_labels
        self._show_original_en = show_original_en
        self._show_other_nodes = show_other_nodes
        self._show_grid = show_grid
        self.update()

    def _span(self) -> float:
        return float(max(1, self._map_size - self._border * 2))

    def _world_to_uv(self, x: float, z: float, y: float = 0.0) -> tuple[float, float]:
        if self._cartography_volume is not None:
            return self._cartography_volume.world_to_uv(x, y, z)
        span = self._span()
        return (x / span + 0.5, 0.5 - z / span)

    def _uv_to_screen(self, u: float, v: float) -> QPointF:
        w = self._pixmap.width() * self._zoom
        h = self._pixmap.height() * self._zoom
        return QPointF(self._offset.x() + u * w, self._offset.y() + v * h)

    def _screen_to_world(self, pos: QPointF) -> tuple[float, float] | None:
        if self._pixmap.isNull():
            return None
        w = self._pixmap.width() * self._zoom
        h = self._pixmap.height() * self._zoom
        if w <= 0 or h <= 0:
            return None
        u = (pos.x() - self._offset.x()) / w
        v = (pos.y() - self._offset.y()) / h
        if self._cartography_volume is not None:
            return self._cartography_volume.uv_to_world_xz(u, v)
        span = self._span()
        return ((u - 0.5) * span, (0.5 - v) * span)

    def fit_to_view(self) -> None:
        if self._pixmap.isNull() or not self.isVisible() or self.width() <= 10 or self.height() <= 10:
            self._needs_initial_fit = True
            return
        self._needs_initial_fit = False
        pad = 16.0
        zx = (self.width() - pad * 2) / max(1, self._pixmap.width())
        zy = (self.height() - pad * 2) / max(1, self._pixmap.height())
        self._zoom = max(0.1, min(zx, zy))
        w = self._pixmap.width() * self._zoom
        h = self._pixmap.height() * self._zoom
        self._offset = QPointF((self.width() - w) * 0.5, (self.height() - h) * 0.5)
        self.zoom_changed.emit(self._zoom)
        self.update()

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        if self._pixmap.isNull():
            return
        old_zoom = self._zoom
        new_zoom = max(0.12, min(6.0, old_zoom * factor))
        if abs(new_zoom - old_zoom) < 1e-5:
            return
        if anchor is None:
            anchor = QPointF(self.width() * 0.5, self.height() * 0.5)
        rel = anchor - self._offset
        scale = new_zoom / old_zoom
        self._zoom = new_zoom
        self._offset = anchor - rel * scale
        self.zoom_changed.emit(self._zoom)
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._needs_initial_fit:
            self.fit_to_view()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._needs_initial_fit:
            self.fit_to_view()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        painter.fillRect(self.rect(), QColor("#0d1520"))

        if self._pixmap.isNull():
            painter.setPen(QColor("#94a3b8"))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "当前地图目录未找到 Map.png 或 Chart.png，无法显示雷达底图。",
            )
            return

        draw_w = self._pixmap.width() * self._zoom
        draw_h = self._pixmap.height() * self._zoom
        map_rect = QRectF(self._offset.x(), self._offset.y(), draw_w, draw_h)

        # Subtle outer frame matching Unturned GPS tablet
        painter.setPen(QPen(QColor("#334155"), 2))
        painter.drawRect(map_rect.adjusted(-1, -1, 1, 1))
        painter.drawPixmap(map_rect, self._pixmap, QRectF(self._pixmap.rect()))

        # Subtle tactical radar grid (8x8 sectors)
        if self._show_grid:
            grid_pen = QPen(QColor(255, 255, 255, 38), 1)
            painter.setPen(grid_pen)
            sectors = 8
            for i in range(1, sectors):
                gx = map_rect.left() + draw_w * (i / sectors)
                gy = map_rect.top() + draw_h * (i / sectors)
                painter.drawLine(QPointF(gx, map_rect.top()), QPointF(gx, map_rect.bottom()))
                painter.drawLine(QPointF(map_rect.left(), gy), QPointF(map_rect.right(), gy))

        self._hit_rects = []
        if not self._show_labels:
            return

        # Unturned-style location labels
        font_pt = max(8, min(14, int(round(9 + self._zoom * 2.2))))
        main_font = QFont("Microsoft YaHei UI", font_pt, QFont.Weight.Bold)
        sub_font = QFont("Microsoft YaHei UI", max(7, font_pt - 2))
        fm_main = QFontMetrics(main_font)
        fm_sub = QFontMetrics(sub_font)
        accent_color = QColor(get_active_palette().accent)

        for node in self._nodes:
            is_other = node.category is not LocationCategory.MAIN_MAP
            if is_other and not self._show_other_nodes:
                continue

            u, v = self._world_to_uv(node.position[0], node.position[2], node.position[1])
            pt = self._uv_to_screen(u, v)

            # Skip wildly offscreen nodes
            if not (-200 <= pt.x() <= self.width() + 200 and -120 <= pt.y() <= self.height() + 120):
                continue

            edited = self._edits.get(node.node_id, node.translated_name).strip()
            display_name = edited or node.name
            is_dirty = edited != node.translated_name.strip()
            is_translated = bool(edited) and edited != node.name
            is_selected = node.node_id == self._selected_node_id
            is_hovered = node.node_id == self._hover_node_id

            # Selected / hovered reticle (GPS targeting ring)
            if is_selected or is_hovered:
                ring_color = accent_color if is_selected else QColor("#38bdf8")
                painter.setPen(QPen(ring_color, 2.2 if is_selected else 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                r = 16 if is_selected else 12
                painter.drawEllipse(pt, r, r)
                painter.drawLine(QPointF(pt.x() - r - 4, pt.y()), QPointF(pt.x() - r + 3, pt.y()))
                painter.drawLine(QPointF(pt.x() + r - 3, pt.y()), QPointF(pt.x() + r + 4, pt.y()))
                painter.drawLine(QPointF(pt.x(), pt.y() - r - 4), QPointF(pt.x(), pt.y() - r + 3))
                painter.drawLine(QPointF(pt.x(), pt.y() + r - 3), QPointF(pt.x(), pt.y() + r + 4))

            # Subtle center dot for dirty, translated, or other nodes (clean Unturned style)
            if is_selected or is_dirty or is_translated or is_other:
                dot_color = (
                    QColor("#fde047")
                    if is_dirty
                    else (QColor("#22c55e") if is_translated else (QColor("#f59e0b") if is_other else accent_color))
                )
                painter.setPen(QPen(QColor("#000000"), 1.2))
                painter.setBrush(QBrush(dot_color))
                painter.drawEllipse(pt, 3.5, 3.5)

            # Draw Unturned-style centered outlined label
            painter.setFont(main_font)
            tw = fm_main.horizontalAdvance(display_name)
            th = fm_main.height()
            tx = pt.x() - tw * 0.5
            ty = pt.y() + fm_main.ascent() * 0.35

            # Crisp 8-direction black shadow outline (just like Unturned's UI text shadow)
            painter.setPen(QColor(0, 0, 0, 220))
            for ox, oy in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1), (0, 2)):
                painter.drawText(QPointF(tx + ox, ty + oy), display_name)

            if is_selected:
                text_color = QColor("#7dd3fc")
            elif is_dirty:
                text_color = QColor("#fde047")
            elif is_translated:
                text_color = QColor("#86efac")
            elif is_other:
                text_color = QColor("#fdba74")
            else:
                text_color = QColor("#ffffff")
            painter.setPen(text_color)
            painter.drawText(QPointF(tx, ty), display_name)

            hit_rect = QRectF(tx - 6, pt.y() - th * 0.6, tw + 12, th + 6)

            # Optional English reference subtitle below Chinese label
            if self._show_original_en and display_name != node.name:
                painter.setFont(sub_font)
                sw = fm_sub.horizontalAdvance(node.name)
                sx = pt.x() - sw * 0.5
                sy = ty + fm_sub.height() - 1
                painter.setPen(QColor(0, 0, 0, 200))
                painter.drawText(QPointF(sx + 1, sy + 1), node.name)
                painter.setPen(QColor("#cbd5e1"))
                painter.drawText(QPointF(sx, sy), node.name)
                hit_rect = hit_rect.united(QRectF(sx - 4, ty, sw + 8, fm_sub.height() + 4))

            self._hit_rects.append((hit_rect, node.node_id))

    def _hit_test(self, pos: QPointF) -> str | None:
        for rect, node_id in reversed(self._hit_rects):
            if rect.contains(pos):
                return node_id
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position()
            self._drag_origin_offset = QPointF(self._offset)
            self._dragged = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        world = self._screen_to_world(pos)
        if world is not None:
            self.cursor_world_moved.emit(f"世界坐标  X: {world[0]:7.1f}   Z: {world[1]:7.1f}")
        if self._drag_start is not None:
            delta = pos - self._drag_start
            if math.hypot(delta.x(), delta.y()) > 4.0:
                self._dragged = True
            self._offset = self._drag_origin_offset + delta
            self.update()
            event.accept()
            return

        hovered = self._hit_test(pos)
        if hovered != self._hover_node_id:
            self._hover_node_id = hovered
            self.setCursor(Qt.CursorShape.PointingHandCursor if hovered else Qt.CursorShape.OpenHandCursor)
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragged = self._dragged
            self._drag_start = None
            self._dragged = False
            hovered = self._hit_test(event.position())
            self.setCursor(Qt.CursorShape.PointingHandCursor if hovered else Qt.CursorShape.OpenHandCursor)
            if not was_dragged and hovered is not None:
                self._selected_node_id = hovered
                self.node_clicked.emit(hovered)
                self.update()
            event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.fit_to_view()
        event.accept()

    def wheelEvent(self, event) -> None:
        factor = 1.18 if event.angleDelta().y() > 0 else 1.0 / 1.18
        self.zoom_by(factor, anchor=event.position())
        event.accept()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        step = 48.0
        if key == Qt.Key.Key_Left:
            self._offset = QPointF(self._offset.x() + step, self._offset.y())
        elif key == Qt.Key.Key_Right:
            self._offset = QPointF(self._offset.x() - step, self._offset.y())
        elif key == Qt.Key.Key_Up:
            self._offset = QPointF(self._offset.x(), self._offset.y() + step)
        elif key == Qt.Key.Key_Down:
            self._offset = QPointF(self._offset.x(), self._offset.y() - step)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_by(1.2)
            event.accept()
            return
        elif key == Qt.Key.Key_Minus:
            self.zoom_by(1.0 / 1.2)
            event.accept()
            return
        elif key in (Qt.Key.Key_0, Qt.Key.Key_R):
            self.fit_to_view()
            event.accept()
            return
        else:
            super().keyPressEvent(event)
            return
        self.update()
        event.accept()


class MapPreviewWindow(QWidget):
    """Independent popup window displaying Unturned GPS (Map.png) & Paper Chart (Chart.png) with live labels."""

    node_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("popupWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle("地图雷达预览（GPS / 纸质地图）")
        self.resize(900, 820)
        self.setMinimumSize(620, 520)

        self._map_root: Path | None = None
        self._gps_pixmap = QPixmap()
        self._chart_pixmap = QPixmap()
        self._map_size = 4096
        self._map_border = border_for_map_size(4096)
        self._cartography_volume: CartographyVolume | None = None

        # Top control bar (responsive FlowLayout so controls never clip at 620px width)
        bar_card = make_card()
        bar_layout = FlowLayout(bar_card, margin=10, h_spacing=10, v_spacing=6)

        self._mode_group = QButtonGroup(self)
        self.gps_radio = RadioButton("卫星地图 (GPS)")
        self.chart_radio = RadioButton("纸质地图 (Chart)")
        self._mode_group.addButton(self.gps_radio)
        self._mode_group.addButton(self.chart_radio)
        self.chart_radio.setChecked(True)
        self.gps_radio.toggled.connect(self._switch_layer)

        self.show_labels_check = CheckBox("地名标签")
        self.show_labels_check.setChecked(True)
        self.show_en_check = CheckBox("英文对照")
        self.show_en_check.setChecked(False)
        self.show_other_check = CheckBox("其他/隐藏点")
        self.show_other_check.setChecked(False)
        self.show_grid_check = CheckBox("网格")
        self.show_grid_check.setChecked(True)

        for cb in (self.show_labels_check, self.show_en_check, self.show_other_check, self.show_grid_check):
            cb.toggled.connect(self._sync_options)

        zoom_out_btn = ToolButton(FluentIcon.ZOOM_OUT, self)
        zoom_out_btn.setFixedSize(32, 30)
        zoom_out_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        zoom_out_btn.setToolTip("缩小视图 (-)")
        zoom_out_btn.setAccessibleName("缩小地图")
        zoom_out_btn.clicked.connect(lambda: self.canvas.zoom_by(1.0 / 1.25))

        zoom_in_btn = ToolButton(FluentIcon.ZOOM_IN, self)
        zoom_in_btn.setFixedSize(32, 30)
        zoom_in_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        zoom_in_btn.setToolTip("放大视图 (+)")
        zoom_in_btn.setAccessibleName("放大地图")
        zoom_in_btn.clicked.connect(lambda: self.canvas.zoom_by(1.25))
        fit_btn = make_button("适应窗口", lambda: self.canvas.fit_to_view(), variant="subtle", tooltip="适应窗口 (0 / R)")

        for w in (
            self.gps_radio,
            self.chart_radio,
            self.show_labels_check,
            self.show_en_check,
            self.show_other_check,
            self.show_grid_check,
            zoom_out_btn,
            zoom_in_btn,
            fit_btn,
        ):
            bar_layout.addWidget(w)

        self.canvas = _MapRadarCanvas(self)
        self.canvas.node_clicked.connect(self.node_clicked.emit)

        # Compact legend + radar HUD bar (wraps cleanly below 620px; monospace coordinates prevent jitter)
        legend_wrap = QWidget()
        legend_row = FlowLayout(legend_wrap, margin=2, h_spacing=12, v_spacing=2)
        legend_label = QLabel("图例：白=未译 · 绿=已译 · 黄=待保存 · 蓝=选中 · 橙=其他")
        legend_label.setObjectName("mutedHint")
        self.hint_label = QLabel("方向键/拖拽平移 · 滚轮/+-缩放 · 双击/R重置 · Esc关闭")
        self.hint_label.setObjectName("mutedHint")
        legend_row.addWidget(legend_label)
        legend_row.addWidget(self.hint_label)

        hud_row = QHBoxLayout()
        hud_row.setContentsMargins(4, 0, 4, 0)
        self.coord_label = QLabel("移动鼠标查看世界坐标")
        self.coord_label.setObjectName("mutedHint")
        self.coord_label.setFont(monospace_font())
        self.zoom_label = QLabel("缩放 100%")
        self.zoom_label.setObjectName("mutedHint")
        self.zoom_label.setFont(monospace_font())
        hud_row.addWidget(self.coord_label)
        hud_row.addStretch(1)
        hud_row.addWidget(self.zoom_label)

        self.canvas.cursor_world_moved.connect(self.coord_label.setText)
        self.canvas.zoom_changed.connect(lambda z: self.zoom_label.setText(f"缩放 {int(round(z * 100))}%"))

        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.activated.connect(self.close)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        layout.addWidget(bar_card)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(legend_wrap)
        layout.addLayout(hud_row)

    def load_document(self, doc: MapLocationDocument, edits: dict[str, str]) -> None:
        map_size = doc.map_size.size if doc.map_size is not None else 4096
        map_border = doc.map_size.border if doc.map_size is not None else border_for_map_size(map_size)
        self._map_size = map_size
        self._map_border = map_border
        self._cartography_volume = doc.cartography_volume
        if self._map_root != doc.map_root:
            self._map_root = doc.map_root
            self._gps_pixmap = _load_scaled_pixmap(doc.map_root / "Map.png")
            self._chart_pixmap = _load_scaled_pixmap(doc.map_root / "Chart.png")
            self.gps_radio.setEnabled(not self._gps_pixmap.isNull())
            self.chart_radio.setEnabled(not self._chart_pixmap.isNull())
            if self.chart_radio.isChecked() and self._chart_pixmap.isNull() and not self._gps_pixmap.isNull():
                self.gps_radio.setChecked(True)
            elif self.gps_radio.isChecked() and self._gps_pixmap.isNull() and not self._chart_pixmap.isNull():
                self.chart_radio.setChecked(True)
            size_part = doc.map_size.label if doc.map_size else ""
            if doc.cartography_volume is not None:
                vol_part = f"测绘区 {doc.cartography_volume.size_label}"
                size_part = f"{size_part} · {vol_part}" if size_part else vol_part
            title_suffix = f" ({size_part})" if size_part else ""
            self.setWindowTitle(f"地图雷达预览 — {doc.map_root.name}{title_suffix}")
            self._switch_layer()
            self.canvas.fit_to_view()
        else:
            self._switch_layer()

        self.canvas.set_nodes_and_edits(doc.nodes, edits)

    def update_edits(self, doc: MapLocationDocument, edits: dict[str, str]) -> None:
        if self._map_root != doc.map_root:
            self.load_document(doc, edits)
            return
        self.canvas.set_nodes_and_edits(doc.nodes, edits)

    def focus_node(self, node_id: str | None) -> None:
        self.canvas.set_selected_node(node_id, center=True)

    def refresh_theme(self) -> None:
        self.style().unpolish(self)
        self.style().polish(self)
        self.canvas.update()
        self.update()

    def _switch_layer(self) -> None:
        pix = self._gps_pixmap if self.gps_radio.isChecked() else self._chart_pixmap
        if pix.isNull():
            pix = self._chart_pixmap if not self._chart_pixmap.isNull() else self._gps_pixmap
        self.canvas.set_map_image(
            pix,
            map_size=self._map_size,
            border=self._map_border,
            cartography_volume=self._cartography_volume,
        )

    def _sync_options(self) -> None:
        self.canvas.set_options(
            show_labels=self.show_labels_check.isChecked(),
            show_original_en=self.show_en_check.isChecked(),
            show_other_nodes=self.show_other_check.isChecked(),
            show_grid=self.show_grid_check.isChecked(),
        )
