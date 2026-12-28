"""Windows 11 Fluent Design theme engine (PySide6-Fluent-Widgets) with crisp 4-layer elevation."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QStyle,
    QWidget,
)
from qfluentwidgets import (
    FluentIconBase,
    PrimaryPushButton,
    PushButton,
    SettingCard,
    SimpleCardWidget,
    SmoothMode,
    Theme,
    TransparentPushButton,
    isDarkTheme,
    setTheme,
    setThemeColor,
)


# Default Windows 11 system accent blue + curated FluentThemeColor presets
DEFAULT_ACCENT = "#0078d4"

ACCENT_PRESETS: tuple[tuple[str, str], ...] = (
    ("Win11 蓝", "#0078d4"),
    ("海洋青", "#0099bc"),
    ("薄荷绿", "#00b294"),
    ("森林绿", "#10893e"),
    ("星云紫", "#6b69d6"),
    ("鸢尾紫", "#8764b8"),
    ("暖琥珀", "#ca5010"),
    ("珊瑚红", "#e74856"),
    ("钛灰蓝", "#515c6b"),
)

FONT_SIZE_CHOICES: tuple[tuple[str, int], ...] = (
    ("紧凑 (12px)", 12),
    ("标准 (13px)", 13),
    ("舒适 (14px)", 14),
)


@dataclass(frozen=True, slots=True)
class ThemeConfig:
    mode: str = "auto"  # "auto" | "light" | "dark"
    accent: str = DEFAULT_ACCENT
    font_size: int = 13

    def normalized(self) -> "ThemeConfig":
        mode = self.mode if self.mode in ("auto", "light", "dark") else "auto"
        color = QColor(self.accent)
        accent = color.name() if color.isValid() else DEFAULT_ACCENT
        font_size = self.font_size if self.font_size in (12, 13, 14) else 13
        return ThemeConfig(mode=mode, accent=accent, font_size=font_size)


@dataclass(frozen=True, slots=True)
class ThemePalette:
    mode: str  # resolved "light" | "dark"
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


def resolve_effective_mode(mode: str) -> str:
    """Resolve 'auto' to the active Windows light/dark theme via qfluentwidgets."""
    if mode == "dark":
        return "dark"
    if mode == "light":
        return "light"
    return "dark" if isDarkTheme() else "light"


def is_dark_mode() -> bool:
    return resolve_effective_mode(_ACTIVE_CONFIG.mode) == "dark"


def make_palette(config: ThemeConfig) -> ThemePalette:
    cfg = config.normalized()
    effective = resolve_effective_mode(cfg.mode)
    if effective == "dark":
        return ThemePalette(
            mode="dark",
            accent=cfg.accent,
            tint_success="#14532d",
            tint_warning="#452707",
            tint_orange="#4c1d0b",
            tint_danger="#4c1118",
            tint_info=_blend("#242428", cfg.accent, 0.34),
            tint_muted="#2e2e33",
            bar_success="#22c55e",
            bar_warning="#f59e0b",
            bar_orange="#fb923c",
            bar_danger="#f87171",
            bar_track="#3a3a40",
            bar_text="#d4d4d8",
        )
    return ThemePalette(
        mode="light",
        accent=cfg.accent,
        tint_success="#dcfce7",
        tint_warning="#fef3c7",
        tint_orange="#ffedd5",
        tint_danger="#fee2e2",
        tint_info=_blend("#ffffff", cfg.accent, 0.14),
        tint_muted="#eef2f7",
        bar_success="#16a34a",
        bar_warning="#f59e0b",
        bar_orange="#fb923c",
        bar_danger="#ef4444",
        bar_track="#dce3ec",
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
    """Crisp 4-layer Win11 Fluent supplemental QSS complementing PySide6-Fluent-Widgets."""
    cfg = config.normalized()
    is_dark = resolve_effective_mode(cfg.mode) == "dark"
    accent = cfg.accent

    if is_dark:
        dialog_bg = "#202024"
        canvas_bg = "#202024"
        canvas_border = "#32323a"
        card_bg = "#2b2b30"
        card_border = "#3e3e46"
        view_border = "#42424c"
        header_bg = "#242429"
        text = "#f3f4f6"
        title_text = "#ffffff"
        muted = "#a1a1aa"
        pill_bg = "#26262b"
        banner_bg = _blend("#26262b", accent, 0.18)
        banner_border = _blend("#3e3e46", accent, 0.48)
        review_bg = "#332813"
        review_border = "#925e10"
        danger_bg = "#3b171b"
        danger_hover = "#4c1d24"
        danger_border = "#991b1b"
        danger_text = "#fca5a5"
        tab_bg = "#242429"
        tab_hover = "#303038"
        input_bg = "#1b1b1f"
        readonly_bg = "#232328"
        sel_bg = _blend("#2b2b30", accent, 0.34)
        splitter_bg = "#3a3a44"
        subtle_bg = "#323238"
        subtle_hover = "#3b3b44"
        subtle_border = "#45454f"
        view_bg = "#25252a"
        alt_row_bg = "#2b2b31"
        accent_hover = _blend(accent, "#ffffff", 0.12)
        accent_pressed = _blend(accent, "#000000", 0.14)
        disabled_bg = "#2a2a30"
        disabled_text = "#71717a"
    else:
        dialog_bg = "#f4f6fa"
        canvas_bg = "#f4f6fa"
        canvas_border = "#d0d8e4"
        card_bg = "#ffffff"
        card_border = "#cfd8e3"
        view_border = "#c7d2e0"
        header_bg = "#eef2f7"
        text = "#1e293b"
        title_text = "#0f172a"
        muted = "#5c6b7f"
        pill_bg = "#edf2f8"
        banner_bg = _blend("#ffffff", accent, 0.08)
        banner_border = _blend("#cfd8e3", accent, 0.42)
        review_bg = "#fffbeb"
        review_border = "#f5d061"
        danger_bg = "#fff1f2"
        danger_hover = "#ffe4e6"
        danger_border = "#fca5a5"
        danger_text = "#dc2626"
        tab_bg = "#f8fafc"
        tab_hover = "#eaeff6"
        input_bg = "#ffffff"
        readonly_bg = "#f6f8fb"
        sel_bg = _blend("#ffffff", accent, 0.18)
        splitter_bg = "#cbd5e1"
        subtle_bg = "#f1f5f9"
        subtle_hover = "#e5ecf5"
        subtle_border = "#cfd8e3"
        view_bg = "#ffffff"
        alt_row_bg = "#f8fafc"
        accent_hover = _blend(accent, "#000000", 0.08)
        accent_pressed = _blend(accent, "#000000", 0.18)
        disabled_bg = "#e2e8f0"
        disabled_text = "#94a3b8"

    fs = cfg.font_size
    fs_small = max(11, fs - 1)
    fs_title = fs + 1
    fs_hero = fs + 5

    return f"""
QDialog, QMessageBox, QWidget#popupWindow {{
    background: {dialog_bg};
    color: {text};
}}

QDialogButtonBox QPushButton, QMessageBox QPushButton {{
    background: {subtle_bg};
    color: {text};
    border: 1px solid {subtle_border};
    border-radius: 6px;
    padding: 6px 16px;
    min-width: 72px;
    font-weight: 500;
}}

QDialogButtonBox QPushButton:hover, QMessageBox QPushButton:hover {{
    background: {subtle_hover};
    border-color: {accent};
}}

QDialogButtonBox QPushButton:pressed, QMessageBox QPushButton:pressed {{
    background: {sel_bg};
}}

QDialogButtonBox QPushButton:disabled, QMessageBox QPushButton:disabled {{
    background: {disabled_bg};
    color: {disabled_text};
    border-color: {card_border};
}}

QDialogButtonBox QPushButton[variant="primary"] {{
    background: {accent};
    color: #ffffff;
    border: 1px solid {accent};
    font-weight: 600;
}}

QDialogButtonBox QPushButton[variant="primary"]:hover {{
    background: {accent_hover};
    border-color: {accent_hover};
}}

QDialogButtonBox QPushButton[variant="primary"]:pressed {{
    background: {accent_pressed};
    border-color: {accent_pressed};
}}

QDialogButtonBox QPushButton[variant="primary"]:disabled {{
    background: {disabled_bg};
    color: {disabled_text};
    border-color: {card_border};
}}

StackedWidget {{
    background: {canvas_bg};
    border-top: 1px solid {canvas_border};
    border-left: 1px solid {canvas_border};
    border-top-left-radius: 10px;
}}

QLabel {{
    color: {text};
    background: transparent;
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

QLabel#settingsGroupTitle {{
    font-size: {fs_hero}px;
    font-weight: 700;
    color: {title_text};
    padding: 2px 2px 4px 2px;
}}

QLabel#mutedHint {{
    color: {muted};
    font-size: {fs_small}px;
}}

QLabel#loadingText {{
    color: {title_text};
    font-weight: 600;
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
    color: #ffffff;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: {fs_small}px;
    font-weight: 600;
}}

QFrame#card {{
    background: {card_bg};
    border: 1px solid {card_border};
    border-radius: 10px;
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

PushButton[variant="danger"], QPushButton[variant="danger"] {{
    background: {danger_bg};
    color: {danger_text};
    border: 1px solid {danger_border};
    border-radius: 6px;
}}

PushButton[variant="danger"]:hover, QPushButton[variant="danger"]:hover {{
    background: {danger_hover};
    border-color: {danger_text};
}}

PushButton[variant="subtle"] {{
    background: {subtle_bg};
    border: 1px solid {subtle_border};
    border-radius: 6px;
}}

PushButton[variant="subtle"]:hover {{
    background: {subtle_hover};
    border-color: {accent};
}}

TableWidget, TreeWidget, TableView, QListView, QListWidget, ListWidget {{
    border: 1px solid {view_border};
    border-radius: 8px;
    alternate-background-color: {alt_row_bg};
}}

QListWidget {{
    background: {view_bg};
    color: {text};
    outline: 0;
}}

QListWidget::item {{
    padding: 5px 8px;
    border-radius: 5px;
}}

QListWidget::item:hover {{
    background: {tab_hover};
}}

QListWidget::item:selected {{
    background: {sel_bg};
    color: {title_text};
}}

QHeaderView::section {{
    background: {header_bg};
    border-bottom: 1px solid {view_border};
    border-right: 1px solid {card_border};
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

QTabWidget::pane {{
    border: 1px solid {card_border};
    border-radius: 8px;
    background: {tab_bg};
    top: -1px;
}}

QTabBar::tab {{
    background: transparent;
    color: {muted};
    padding: 7px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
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
    border-bottom: 2px solid {accent};
    font-weight: 600;
}}

QPlainTextEdit, QTextBrowser {{
    background: {input_bg};
    color: {text};
    border: 1px solid {view_border};
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: {sel_bg};
    selection-color: {title_text};
}}

QPlainTextEdit[readOnly="true"] {{
    background: {readonly_bg};
}}

QSplitter::handle {{
    background: transparent;
}}

QSplitter::handle:horizontal {{
    width: 6px;
}}

QSplitter::handle:vertical {{
    height: 6px;
}}

QSplitter::handle:hover {{
    background: {accent};
    border-radius: 2px;
}}

QScrollArea {{
    border: none;
    background: transparent;
}}

QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

QKeySequenceEdit {{
    background: transparent;
    border: none;
}}

QKeySequenceEdit QLineEdit {{
    background: {input_bg};
    color: {text};
    border: 1px solid {view_border};
    border-radius: 6px;
    padding: 4px 8px;
    selection-background-color: {sel_bg};
    selection-color: {title_text};
}}

QKeySequenceEdit QLineEdit:focus {{
    border-color: {accent};
}}
"""


APP_STYLESHEET = build_stylesheet(_ACTIVE_CONFIG)


def load_theme_config(settings: QSettings) -> ThemeConfig:
    mode = str(settings.value("theme/mode", "auto"))
    accent = str(settings.value("theme/accent", DEFAULT_ACCENT))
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

    if cfg.mode == "dark":
        setTheme(Theme.DARK)
    elif cfg.mode == "light":
        setTheme(Theme.LIGHT)
    else:
        setTheme(Theme.AUTO)

    setThemeColor(cfg.accent)
    _ACTIVE_PALETTE = make_palette(cfg)

    app = QApplication.instance()
    if app is not None:
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(cfg.font_size)
        app.setFont(font)
        app.setStyleSheet(build_stylesheet(cfg))
    return _ACTIVE_PALETTE


class FluentCard(SimpleCardWidget):
    """Crisp Win11 elevated card with unmistakable border definition in both Light & Dark themes."""

    def __init__(self, parent: QWidget | None = None, *, radius: int = 10) -> None:
        super().__init__(parent)
        self.setBorderRadius(radius)

    def paintEvent(self, _e) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.borderRadius
        rect = self.rect().adjusted(1, 1, -1, -1)
        if isDarkTheme():
            painter.setBrush(QColor("#2b2b30"))
            painter.setPen(QPen(QColor("#40404a"), 1.0))
        else:
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QPen(QColor("#cfd8e3"), 1.0))
        painter.drawRoundedRect(rect, r, r)


class FluentSettingCard(SettingCard):
    """Native SettingCard with crisp elevation border matching FluentCard."""

    def paintEvent(self, _e) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        if isDarkTheme():
            painter.setBrush(QColor("#2b2b30"))
            painter.setPen(QPen(QColor("#40404a"), 1.0))
        else:
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QPen(QColor("#cfd8e3"), 1.0))
        painter.drawRoundedRect(rect, 8, 8)


def make_button(
    label: str,
    handler,
    *,
    variant: str | None = None,
    icon: FluentIconBase | None = None,
    tooltip: str = "",
) -> QPushButton:
    """Create a native PySide6-Fluent-Widgets button with clear boundaries in both Light & Dark themes."""
    if variant == "primary":
        button: QPushButton = PrimaryPushButton(icon, label) if icon is not None else PrimaryPushButton(label)
    elif variant == "ghost":
        button = TransparentPushButton(icon, label) if icon is not None else TransparentPushButton(label)
    else:
        button = PushButton(icon, label) if icon is not None else PushButton(label)
        if variant:
            button.setProperty("variant", variant)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        button.setToolTip(tooltip)
    button.clicked.connect(handler)
    return button


def make_card(object_name: str = "card") -> QFrame:
    """Create a crisp Win11 FluentCard for standard panels or a themed QFrame for semantic banners."""
    if object_name == "card":
        return FluentCard(radius=10)
    frame = QFrame()
    frame.setObjectName(object_name)
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    return frame


def disable_smooth_scroll(widget: QWidget) -> None:
    """Keep sleek Fluent overlay scrollbars while restoring instant native mouse-wheel response."""
    delegate = getattr(widget, "scrollDelegate", None) or getattr(widget, "delegate", None)
    if delegate is None:
        return
    if hasattr(delegate, "useAni"):
        delegate.useAni = False
    for attr in ("verticalSmoothScroll", "horizonSmoothScroll"):
        scroller = getattr(delegate, attr, None)
        if scroller is not None and hasattr(scroller, "setSmoothMode"):
            scroller.setSmoothMode(SmoothMode.NO_SMOOTH)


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


def show_plain_warning(parent: QWidget | None, title: str, text: str) -> None:
    """Show a warning QMessageBox forcing PlainText so tags like <br> or <color=...> are never parsed as HTML."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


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
