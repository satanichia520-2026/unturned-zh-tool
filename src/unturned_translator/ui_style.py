"""Dynamic Light/Dark/Accent theme engine, lively widgets, and responsive FlowLayout."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QStyle,
    QWidget,
)


ACCENT_PRESETS: tuple[tuple[str, str], ...] = (
    ("经典海蓝", "#2563eb"),
    ("翡翠森绿", "#059669"),
    ("星辰靛紫", "#6366f1"),
    ("琥珀暖橙", "#d97706"),
    ("珊瑚玫红", "#e11d48"),
)

FONT_SIZE_CHOICES: tuple[tuple[str, int], ...] = (
    ("紧凑 (12px)", 12),
    ("标准 (13px)", 13),
    ("舒适 (14px)", 14),
)


@dataclass(frozen=True, slots=True)
class ThemeConfig:
    mode: str = "light"  # "light" | "dark"
    accent: str = "#2563eb"
    font_size: int = 13

    def normalized(self) -> "ThemeConfig":
        mode = "dark" if self.mode == "dark" else "light"
        color = QColor(self.accent)
        accent = color.name() if color.isValid() else "#2563eb"
        font_size = self.font_size if self.font_size in (12, 13, 14) else 13
        return ThemeConfig(mode=mode, accent=accent, font_size=font_size)


@dataclass(frozen=True, slots=True)
class ThemePalette:
    mode: str
    accent: str
    tint_success: str
    tint_warning: str
    tint_orange: str
    tint_danger: str
    tint_info: str
    tint_muted: str
    bar_success: str
    bar_warning: str
    bar_orange: str
    bar_danger: str
    bar_track: str
    bar_text: str


def _blend(base_hex: str, overlay_hex: str, ratio: float) -> str:
    base = QColor(base_hex)
    over = QColor(overlay_hex)
    inv = 1.0 - ratio
    r = int(round(base.red() * inv + over.red() * ratio))
    g = int(round(base.green() * inv + over.green() * ratio))
    b = int(round(base.blue() * inv + over.blue() * ratio))
    return QColor(r, g, b).name()


def _shade(hex_color: str, factor: int) -> str:
    c = QColor(hex_color)
    return (c.darker(factor) if factor >= 100 else c.lighter(int(10000 / max(factor, 1)))).name()


def make_palette(config: ThemeConfig) -> ThemePalette:
    cfg = config.normalized()
    if cfg.mode == "dark":
        return ThemePalette(
            mode="dark",
            accent=cfg.accent,
            tint_success="#14532d",
            tint_warning="#452707",
            tint_orange="#4c1d0b",
            tint_danger="#4c1118",
            tint_info=_blend("#1e293b", cfg.accent, 0.34),
            tint_muted="#263348",
            bar_success="#22c55e",
            bar_warning="#f59e0b",
            bar_orange="#fb923c",
            bar_danger="#f87171",
            bar_track="#334155",
            bar_text="#cbd5e1",
        )
    return ThemePalette(
        mode="light",
        accent=cfg.accent,
        tint_success="#dcfce7",
        tint_warning="#fef3c7",
        tint_orange="#ffedd5",
        tint_danger="#fee2e2",
        tint_info=_blend("#ffffff", cfg.accent, 0.16),
        tint_muted="#f1f5f9",
        bar_success="#16a34a",
        bar_warning="#f59e0b",
        bar_orange="#fb923c",
        bar_danger="#ef4444",
        bar_track="#e2e8f0",
        bar_text="#334155",
    )


_ACTIVE_CONFIG = ThemeConfig()
_ACTIVE_PALETTE = make_palette(_ACTIVE_CONFIG)


def get_active_theme() -> ThemeConfig:
    return _ACTIVE_CONFIG


def get_active_palette() -> ThemePalette:
    return _ACTIVE_PALETTE


def theme_brush(kind: str) -> QBrush:
    """Return a theme-aware QBrush for table/tree status highlights."""
    pal = _ACTIVE_PALETTE
    mapping = {
        "success": pal.tint_success,
        "warning": pal.tint_warning,
        "orange": pal.tint_orange,
        "danger": pal.tint_danger,
        "info": pal.tint_info,
        "muted": pal.tint_muted,
    }
    color_hex = mapping.get(kind)
    return QBrush(QColor(color_hex)) if color_hex else QBrush()


def build_stylesheet(config: ThemeConfig) -> str:
    cfg = config.normalized()
    is_dark = cfg.mode == "dark"
    accent = cfg.accent
    accent_hover = _shade(accent, 114) if not is_dark else _blend(accent, "#ffffff", 0.14)
    accent_pressed = _shade(accent, 128) if not is_dark else _shade(accent, 115)
    accent_text = "#ffffff"

    if is_dark:
        canvas = "#0f172a"
        pane_bg = "#131c31"
        card_bg = "#1e293b"
        card_border = "#334155"
        card_bottom = "#090f1d"
        input_bg = "#0f172a"
        readonly_bg = "#162033"
        alt_row = "#172033"
        header_bg = "#172338"
        text = "#e2e8f0"
        title_text = "#f8fafc"
        muted = "#94a3b8"
        border = "#334155"
        border_hover = "#475569"
        btn_bg = "#253349"
        btn_hover = "#2f405c"
        btn_pressed = "#1e293b"
        subtle_bg = "#182234"
        subtle_hover = "#24324a"
        pill_bg = "#172235"
        danger_bg = "#3b1319"
        danger_hover = "#521a23"
        danger_border = "#991b1b"
        danger_text = "#fca5a5"
        banner_bg = _blend("#1e293b", accent, 0.22)
        banner_border = _blend("#334155", accent, 0.55)
        review_bg = "#2e2412"
        review_border = "#854d0e"
        hover_row = _blend("#1e293b", accent, 0.16)
        sel_row = _blend("#1e293b", accent, 0.34)
        tab_hover = "#1e293b"
        scroll_handle = "#475569"
        scroll_hover = "#64748b"
    else:
        canvas = "#eaf0f7"
        pane_bg = "#f5f8fc"
        card_bg = "#ffffff"
        card_border = "#d9e2ec"
        card_bottom = "#c7d3e3"
        input_bg = "#ffffff"
        readonly_bg = "#f8fafc"
        alt_row = "#f8fafc"
        header_bg = "#eef3f9"
        text = "#1e293b"
        title_text = "#0f172a"
        muted = "#64748b"
        border = "#cbd5e1"
        border_hover = "#94a3b8"
        btn_bg = "#ffffff"
        btn_hover = "#f8fafc"
        btn_pressed = "#e2e8f0"
        subtle_bg = "#f4f7fb"
        subtle_hover = "#e8eff8"
        pill_bg = "#eef4fb"
        danger_bg = "#fff1f2"
        danger_hover = "#ffe4e6"
        danger_border = "#fca5a5"
        danger_text = "#dc2626"
        banner_bg = _blend("#ffffff", accent, 0.10)
        banner_border = _blend("#ffffff", accent, 0.36)
        review_bg = "#fffbeb"
        review_border = "#f5d061"
        hover_row = _blend("#ffffff", accent, 0.08)
        sel_row = _blend("#ffffff", accent, 0.18)
        tab_hover = "#dde6f2"
        scroll_handle = "#cbd5e1"
        scroll_hover = "#94a3b8"

    fs = cfg.font_size
    fs_small = max(11, fs - 1)
    fs_title = fs + 1
    fs_hero = fs + 5

    return f"""
QWidget {{
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: {fs}px;
    color: {text};
}}

QMainWindow, QDialog {{
    background: {canvas};
}}

QStatusBar {{
    background: {card_bg};
    border-top: 1px solid {card_border};
    color: {muted};
    padding: 4px 12px;
    font-size: {fs_small}px;
}}

QTabWidget::pane {{
    border: 1px solid {card_border};
    border-radius: 10px;
    background: {pane_bg};
    top: -1px;
}}

QTabBar::tab {{
    background: transparent;
    color: {muted};
    padding: 9px 20px;
    margin-right: 4px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    font-weight: 500;
}}

QTabBar::tab:hover {{
    background: {tab_hover};
    color: {title_text};
}}

QTabBar::tab:selected {{
    background: {card_bg};
    color: {accent};
    border: 1px solid {card_border};
    border-bottom: 3px solid {accent};
    font-weight: 700;
}}

QFrame#card {{
    background: {card_bg};
    border: 1px solid {card_border};
    border-bottom: 2px solid {card_bottom};
    border-radius: 9px;
}}

QFrame#bannerCard {{
    background: {banner_bg};
    border: 1px solid {banner_border};
    border-left: 4px solid {accent};
    border-radius: 8px;
}}

QFrame#reviewCard {{
    background: {review_bg};
    border: 1px solid {review_border};
    border-left: 4px solid #d97706;
    border-radius: 8px;
}}

QFrame#aboutHero {{
    background: {banner_bg};
    border: 1px solid {banner_border};
    border-radius: 10px;
}}

QWidget#loadingBanner {{
    background: {banner_bg};
    border: 1px solid {banner_border};
    border-left: 4px solid {accent};
    border-radius: 8px;
}}

QLabel#loadingText {{
    color: {title_text};
    font-weight: 600;
}}

QLabel#sectionTitle {{
    font-size: {fs_title}px;
    font-weight: 700;
    color: {title_text};
}}

QLabel#heroTitle {{
    font-size: {fs_hero}px;
    font-weight: 700;
    color: {title_text};
}}

QLabel#mutedHint {{
    color: {muted};
    font-size: {fs_small}px;
}}

QLabel#statusPill {{
    background: {pill_bg};
    border: 1px solid {card_border};
    border-radius: 7px;
    padding: 6px 12px;
    color: {text};
}}

QLabel#accentBadge {{
    background: {accent};
    color: {accent_text};
    border-radius: 10px;
    padding: 2px 10px;
    font-size: {fs_small}px;
    font-weight: 600;
}}

QGroupBox {{
    font-weight: 600;
    color: {title_text};
    border: 1px solid {card_border};
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 10px;
    background: {card_bg};
}}

QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}}

QPushButton {{
    background: {btn_bg};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 6px 14px;
    min-height: 20px;
    font-weight: 500;
}}

QPushButton:hover {{
    background: {btn_hover};
    border-color: {accent};
}}

QPushButton:pressed {{
    background: {btn_pressed};
}}

QPushButton:disabled {{
    background: {subtle_bg};
    color: {muted};
    border-color: {card_border};
}}

QPushButton[variant="primary"] {{
    background: {accent};
    color: {accent_text};
    border: 1px solid {accent};
    font-weight: 600;
}}

QPushButton[variant="primary"]:hover {{
    background: {accent_hover};
    border-color: {accent_hover};
}}

QPushButton[variant="primary"]:pressed {{
    background: {accent_pressed};
}}

QPushButton[variant="primary"]:disabled {{
    background: {subtle_bg};
    color: {muted};
    border-color: {card_border};
}}

QPushButton[variant="danger"] {{
    background: {danger_bg};
    color: {danger_text};
    border: 1px solid {danger_border};
}}

QPushButton[variant="danger"]:hover {{
    background: {danger_hover};
    border-color: {danger_text};
}}

QPushButton[variant="subtle"] {{
    background: {subtle_bg};
    color: {text};
    border: 1px solid {card_border};
    padding: 5px 11px;
}}

QPushButton[variant="subtle"]:hover {{
    background: {subtle_hover};
    border-color: {border_hover};
}}

QToolButton {{
    background: transparent;
    border: none;
    color: {text};
    font-weight: 600;
    padding: 3px 6px;
}}

QToolButton:hover {{
    color: {accent};
}}

QLineEdit, QComboBox, QPlainTextEdit {{
    background: {input_bg};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 5px 9px;
    selection-background-color: {sel_row};
    selection-color: {title_text};
}}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{
    border: 2px solid {accent};
    padding: 4px 8px;
}}

QPlainTextEdit[readOnly="true"] {{
    background: {readonly_bg};
    color: {text};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QComboBox QAbstractItemView {{
    background: {card_bg};
    color: {text};
    border: 1px solid {border};
    selection-background-color: {sel_row};
    selection-color: {title_text};
}}

QCheckBox, QRadioButton {{
    spacing: 7px;
    color: {text};
}}

QProgressBar {{
    background: {subtle_bg};
    border: 1px solid {card_border};
    border-radius: 8px;
    text-align: center;
    color: {title_text};
    font-size: {fs_small}px;
    font-weight: 600;
}}

QProgressBar::chunk {{
    background: {accent};
    border-radius: 7px;
}}

QTableWidget, QTreeWidget {{
    background: {card_bg};
    alternate-background-color: {alt_row};
    color: {text};
    border: 1px solid {card_border};
    border-radius: 7px;
    gridline-color: {card_border};
    selection-background-color: {sel_row};
    selection-color: {title_text};
    outline: 0;
}}

QTableWidget::item, QTreeWidget::item {{
    padding: 5px 7px;
}}

QTableWidget::item:hover, QTreeWidget::item:hover {{
    background: {hover_row};
}}

QTableWidget::item:selected, QTreeWidget::item:selected {{
    background: {sel_row};
    color: {title_text};
}}

QHeaderView::section {{
    background: {header_bg};
    color: {title_text};
    border: none;
    border-bottom: 1px solid {border};
    border-right: 1px solid {card_border};
    padding: 6px 8px;
    font-weight: 600;
}}

QSplitter::handle {{
    background: {card_border};
    border-radius: 2px;
}}

QSplitter::handle:horizontal {{
    width: 5px;
    margin: 4px 2px;
}}

QSplitter::handle:vertical {{
    height: 5px;
    margin: 2px 4px;
}}

QSplitter::handle:hover {{
    background: {accent};
}}

QScrollArea {{
    border: none;
    background: transparent;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 9px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background: {scroll_handle};
    border-radius: 4px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background: {scroll_hover};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    height: 0px;
    width: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 9px;
    margin: 2px;
}}

QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    border-radius: 4px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {scroll_hover};
}}

QFrame#toastBanner {{
    background: {card_bg};
    border: 1px solid {accent};
    border-left: 4px solid {accent};
    border-radius: 8px;
}}

QFrame#toastBanner[tone="success"] {{
    border-color: #16a34a;
    border-left: 4px solid #16a34a;
}}

QFrame#toastBanner[tone="warning"] {{
    border-color: #d97706;
    border-left: 4px solid #d97706;
}}
"""


APP_STYLESHEET = build_stylesheet(_ACTIVE_CONFIG)


def load_theme_config(settings: QSettings) -> ThemeConfig:
    mode = str(settings.value("theme/mode", "light"))
    accent = str(settings.value("theme/accent", "#2563eb"))
    try:
        font_size = int(settings.value("theme/font_size", 13))
    except (TypeError, ValueError):
        font_size = 13
    return ThemeConfig(mode=mode, accent=accent, font_size=font_size).normalized()


def save_theme_config(settings: QSettings, config: ThemeConfig) -> None:
    cfg = config.normalized()
    settings.setValue("theme/mode", cfg.mode)
    settings.setValue("theme/accent", cfg.accent)
    settings.setValue("theme/font_size", cfg.font_size)
    settings.sync()


def apply_theme(config: ThemeConfig) -> ThemePalette:
    global _ACTIVE_CONFIG, _ACTIVE_PALETTE
    cfg = config.normalized()
    _ACTIVE_CONFIG = cfg
    _ACTIVE_PALETTE = make_palette(cfg)
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet(build_stylesheet(cfg))
    return _ACTIVE_PALETTE


def make_button(label: str, handler, *, variant: str | None = None, tooltip: str = "") -> QPushButton:
    button = QPushButton(label)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if variant:
        button.setProperty("variant", variant)
    if tooltip:
        button.setToolTip(tooltip)
    button.clicked.connect(handler)
    return button


def make_card(object_name: str = "card") -> QFrame:
    frame = QFrame()
    frame.setObjectName(object_name)
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    return frame


class SegmentedProgressBar(QWidget):
    """Multi-segment horizontal progress indicator for translation status overview."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[tuple[int, str]] = []
        self._total = 0
        self._percent_text = ""
        self.setFixedHeight(18)
        self.setMinimumWidth(140)

    def set_counts(
        self,
        *,
        translated: int,
        partial: int,
        placeholder: int,
        needs_check: int,
        total: int,
    ) -> None:
        self._total = max(0, total)
        self._segments = [
            (max(0, translated), "success"),
            (max(0, partial), "warning"),
            (max(0, placeholder), "orange"),
            (max(0, needs_check), "danger"),
        ]
        if self._total > 0:
            pct = (translated / self._total) * 100.0
            self._percent_text = f"完成度 {pct:.1f}%"
        else:
            self._percent_text = ""
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = get_active_palette()

        text_width = 86 if self._percent_text else 0
        bar_rect = QRect(0, 4, max(20, self.width() - text_width - 4), 10)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal.bar_track))
        painter.drawRoundedRect(bar_rect, 5, 5)

        if self._total > 0:
            color_map = {
                "success": pal.bar_success,
                "warning": pal.bar_warning,
                "orange": pal.bar_orange,
                "danger": pal.bar_danger,
            }
            x = float(bar_rect.left())
            total_w = float(bar_rect.width())
            for count, kind in self._segments:
                if count <= 0:
                    continue
                seg_w = max(2.0, total_w * (count / self._total))
                right = min(float(bar_rect.right() + 1), x + seg_w)
                if right > x:
                    painter.setBrush(QColor(color_map[kind]))
                    painter.drawRoundedRect(QRect(int(x), bar_rect.top(), max(2, int(right - x)), bar_rect.height()), 4, 4)
                    x = right

        if self._percent_text:
            painter.setPen(QPen(QColor(pal.bar_text)))
            font = painter.font()
            font.setBold(True)
            painter.setFont(font)
            text_rect = QRect(bar_rect.right() + 8, 0, text_width, self.height())
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, self._percent_text)


class ToastBanner(QFrame):
    """Non-blocking auto-hiding toast banner anchored inside the main window."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("toastBanner")
        self.setProperty("tone", "info")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        self._label = QLabel("")
        self._label.setWordWrap(False)
        layout.addWidget(self._label)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, message: str, *, tone: str = "info", duration_ms: int = 2600) -> None:
        self._label.setText(message)
        self.setProperty("tone", tone)
        self.style().unpolish(self)
        self.style().polish(self)
        self.adjustSize()
        self.reposition()
        self.raise_()
        self.show()
        self._timer.start(duration_ms)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(16, parent.width() - self.width() - 22)
        y = max(16, parent.height() - self.height() - 38)
        self.move(x, y)


class FlowLayout(QLayout):
    """Responsive layout that wraps child widgets cleanly across lines when resized."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self.count():
            self.takeAt(0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def horizontalSpacing(self) -> int:
        if self._h_space >= 0:
            return self._h_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutHorizontalSpacing)

    def verticalSpacing(self) -> int:
        if self._v_space >= 0:
            return self._v_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutVerticalSpacing)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            space_x = self.horizontalSpacing()
            space_y = self.verticalSpacing()
            hint = item.sizeHint()
            next_x = x + hint.width() + space_x
            if next_x - space_x > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + space_y
                next_x = x + hint.width() + space_x
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + margins.bottom()

    def _smart_spacing(self, metric: QStyle.PixelMetric) -> int:
        parent = self.parent()
        if parent is None:
            return -1
        if parent.isWidgetType():
            return parent.style().pixelMetric(metric, None, parent)
        return parent.spacing()
